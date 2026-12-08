'''Issues #379 and #380: native completion snapshots survive fork and reuse.'''
import cytest # from ./lib; must be first
from cytest.buildtools import runtime_test_command, runtime_test_environment
from curry import config
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class TestHotCompletion(cytest.TestCase):
  def harness(self, scenario, defect=None):
    root = Path(__file__).resolve().parents[1]
    source = (root / 'src/curryrt/icurry.cpp').read_text(encoding='ascii')
    # Compile the actual implementation in this test's translation unit so
    # its private snapshot type is visible. Only allocation is substituted:
    # a single slot makes reuse deterministic, without allocator timing.
    for old, new in (('new ForkWork,', 'allocate_activity(),'),
                     ('delete activity;', 'release_activity(activity);')):
      self.assertEqual(source.count(old), 1)
      source = source.replace(old, new)
    if defect == 'fork':
      old = 'g_hot_process->store(false);'
      self.assertEqual(source.count(old), 1)
      source = source.replace(old, '')
    elif defect == 'reuse':
      old = 'g_hot_pending->insert_or_assign('
      self.assertEqual(source.count(old), 1)
      source = source.replace(old, 'g_hot_pending->emplace(')
    with tempfile.TemporaryDirectory() as directory:
      directory = Path(directory)
      (directory / 'icurry-under-test.cpp').write_text(source, encoding='ascii')
      program = directory / 'completion.cpp'
      program.write_text((root / 'tests/data/cxx_harness/hot_completion.cpp').read_text(
          encoding='ascii'), encoding='ascii')
      executable = str(directory / ('completion.exe' if os.name == 'nt' else 'completion'))
      if os.name == 'nt':
        command = runtime_test_command(str(program), executable)
      else:
        library = config.installed_path('lib')
        command = [config.cxx_tool(), '-std=c++17', '-O0', '-fno-strict-aliasing',
            '-I' + config.installed_path('include'), str(program), '-o', executable,
            '-L' + library, '-lcurryrt', '-Wl,-rpath,' + library, '-pthread']
      result = subprocess.run(command, capture_output=True, text=True, timeout=120)
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      return subprocess.run([executable, scenario], capture_output=True,
          text=True, timeout=120, env=runtime_test_environment())

  @unittest.skipUnless(hasattr(os, 'fork'), 'POSIX fork inheritance requires os.fork')
  def test_fork_invalidates_inherited_snapshot(self):
    result = self.harness('fork')
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    self.assertEqual(result.stdout, 'ok\n')

  def test_reused_activity_address_has_independent_completion(self):
    result = self.harness('reuse')
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    self.assertEqual(result.stdout, 'ok\n')

  @unittest.skipUnless(hasattr(os, 'fork'), 'POSIX fork inheritance requires os.fork')
  def test_fork_check_rejects_missing_invalidation(self):
    result = self.harness('fork', defect='fork')
    self.assertNotEqual(result.returncode, 0)
    self.assertIn('child inherited a valid completion', result.stdout + result.stderr)

  def test_reuse_check_rejects_retained_table_entry(self):
    result = self.harness('reuse', defect='reuse')
    self.assertNotEqual(result.returncode, 0)
    self.assertIn('new activity is not pending', result.stdout + result.stderr)


if __name__ == '__main__':
  unittest.main()
