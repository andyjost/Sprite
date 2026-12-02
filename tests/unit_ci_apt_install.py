'''CI apt retries, candidate checks, repair, options and sudo with fake tools.'''
import cytest # from ./lib; must be first
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import sys
import unittest


HELPER = Path(__file__).resolve().parent.parent / '.github/scripts/apt-install.sh'


@cytest.posix_only('executes a CI shell script with fake system tools')
@unittest.skipUnless(shutil.which('sh') and shutil.which('python3'),
                     'requires sh and python3')
class TestAptInstall(cytest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory(prefix='sprite-apt-')
    self.addCleanup(directory.cleanup)
    self.work = Path(directory.name)
    binary = self.work / 'bin'
    binary.mkdir()
    fake = '''#!/usr/bin/env python3
import os
from pathlib import Path
import sys
work = Path(os.environ['APT_TEST_WORK'])
name = Path(sys.argv[0]).name
with (work / 'calls').open('a') as log:
    log.write(name + ' ' + ' '.join(sys.argv[1:]) + '\\n')
if name == 'id':
    print(os.environ.get('APT_TEST_UID', '0'))
elif name == 'sudo':
    clean = {'PATH': str(work / 'bin') + os.pathsep + os.defpath,
             'APT_TEST_WORK': str(work),
             'APT_TEST_CASE': os.environ['APT_TEST_CASE'], 'APT_TEST_UID': '0'}
    os.execvpe(sys.argv[1], sys.argv[1:], clean)
elif name == 'apt-get':
    call = 'update' if 'update' in sys.argv else 'install'
    counter = work / call
    count = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(count))
    case = os.environ['APT_TEST_CASE']
    if call == 'update' and case == 'retry' and count < 3:
        sys.exit(100)
    if call == 'update' and case == 'unrelated':
        if 'APT::Update::Error-Mode=any' in sys.argv:
            sys.exit(100)
    if call == 'install' and case in ('repair', 'repair-fails'):
        if '--fix-broken' in sys.argv:
            sys.exit(100 if case == 'repair-fails' else 0)
        if count == 1:
            sys.exit(100)
    if call == 'install' and case == 'exhaust':
        sys.exit(100)
elif name == 'dpkg':
    if os.environ['APT_TEST_CASE'] in ('repair', 'repair-fails'):
        sys.exit(1)
elif name == 'apt-cache':
    if os.environ['APT_TEST_CASE'] == 'unknown':
        sys.exit(0)
    missing = (os.environ['APT_TEST_CASE'] == 'candidate'
               and (work / 'update').read_text() == '1'
               and sys.argv[-1] == 'ccache')
    print('  Candidate: ' + ('(none)' if missing else '1.0'))
'''
    for name in ('id', 'sudo', 'apt-get', 'apt-cache', 'dpkg'):
      path = binary / name
      path.write_text(fake.replace('#!/usr/bin/env python3', '#!' + sys.executable))
      path.chmod(0o755)
    self.process = None
    self.addCleanup(self.cleanup_processes)
    self.env = dict(os.environ, APT_TEST_WORK=str(self.work),
                    PATH=str(binary) + os.pathsep + os.environ['PATH'],
                    APT_ATTEMPTS='3', APT_PAUSE='0', APT_LIMIT='60',
                    APT_GRACE='1')

  def cleanup_processes(self):
    if self.process is not None and self.process.poll() is None:
      try:
        os.killpg(self.process.pid, signal.SIGKILL)
      except ProcessLookupError:
        pass
      self.process.wait(timeout=10)  # timing-ok: cleanup guard

  def run_helper(self, case):
    self.process = subprocess.Popen(['sh', str(HELPER), 'swi-prolog-nox', 'ccache'],
        env=dict(self.env, APT_TEST_CASE=case), start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stdout, stderr = self.process.communicate(timeout=180)
    result = subprocess.CompletedProcess(self.process.args, self.process.returncode,
                                         stdout, stderr)
    calls = (self.work / 'calls').read_text().splitlines()
    apt = [line for line in calls if line.startswith('apt-get ')]
    sequence = ['update' if ' update' in line else 'install' for line in apt]
    for index, line in enumerate(apt):
      self.assertIn('Acquire::http::Timeout=' + self.env.get('APT_NETWORK_TIMEOUT', '20'), line)
      self.assertIn('Acquire::https::Timeout=' + self.env.get('APT_NETWORK_TIMEOUT', '20'), line)
      self.assertIn('Acquire::Retries=' + self.env.get('APT_NETWORK_RETRIES', '2'), line)
      self.assertIn('Dpkg::Use-Pty=0', line)
      if ' update' in line:
        updates = [entry for entry in apt[:index + 1]
                   if ' update' in entry]
        self.assertEqual('APT::Update::Error-Mode=any' in line,
                         len(updates) < int(self.env['APT_ATTEMPTS']))
      if ' install' in line and '--fix-broken' not in line:
        self.assertTrue(line.endswith(
            'install -y --no-install-recommends swi-prolog-nox ccache'))
    return result, sequence, calls

  def test_success(self):
    result, sequence, calls = self.run_helper('success')
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(sequence, ['update', 'install'])
    self.assertIn('apt-cache policy ccache', calls)

  def test_update_retries(self):
    result, sequence, _ = self.run_helper('retry')
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(sequence, ['update'] * 3 + ['install'])
    self.assertIn('update attempt 2/3 ended with status 100', result.stdout)

  def test_configuration_failure_repairs_dependencies(self):
    result, sequence, calls = self.run_helper('repair')
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(sequence, ['update', 'install', 'install', 'install'])
    self.assertEqual(calls.count('dpkg --configure -a'), 1)
    self.assertEqual(sum('--fix-broken install' in line for line in calls), 1)

  def test_failed_repair_fails_attempt(self):
    result, _, calls = self.run_helper('repair-fails')
    self.assertNotEqual(result.returncode, 0)
    self.assertEqual(sum('--fix-broken install' in line for line in calls), 2)

  def test_last_update_allows_unrelated_list_failure(self):
    result, sequence, _ = self.run_helper('unrelated')
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(sequence, ['update'] * 3 + ['install'])

  def test_unknown_package_fails_update(self):
    result, sequence, _ = self.run_helper('unknown')
    self.assertNotEqual(result.returncode, 0)
    self.assertEqual(sequence, ['update'] * 3)
    self.assertIn('No installation candidate:', result.stderr)

  def test_missing_candidate_retries_update(self):
    result, sequence, _ = self.run_helper('candidate')
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(sequence, ['update', 'update', 'install'])
    self.assertIn('No installation candidate: ccache', result.stderr)

  def test_install_exhausted(self):
    result, sequence, calls = self.run_helper('exhaust')
    self.assertNotEqual(result.returncode, 0)
    self.assertEqual(sequence, ['update'] + ['install'] * 3)
    self.assertEqual(calls.count('dpkg --configure -a'), 2)
    self.assertEqual(result.stderr.splitlines()[-1],
                     'apt-install: install failed after 3 attempts')

  def test_nonroot_uses_sudo(self):
    self.env.update(APT_TEST_UID='1000', APT_NETWORK_TIMEOUT='17',
                    APT_NETWORK_RETRIES='1', APT_ATTEMPTS='4')
    result, sequence, calls = self.run_helper('unrelated')
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(sequence, ['update'] * 4 + ['install'])
    self.assertEqual(sum(line.startswith('sudo env ') for line in calls), 1)
