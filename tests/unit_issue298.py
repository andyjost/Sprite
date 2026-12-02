'''Issue #298: overlapping rules carry their implicit Prelude dependency.'''
import cytest # from ./lib; must be first
from curry import config
import unittest

# interpret:off, sprite-make and curry.save compile a module.
HAS_CXX = config.cxx_tool() is not None
NO_CXX = 'no C++ compiler is installed'


SETUP = '''
import os
from pathlib import Path
import shutil
import tempfile
flags = %r
if flags:
    os.environ['SPRITE_INTERPRETER_FLAGS'] = ','.join(
        [os.environ.get('SPRITE_INTERPRETER_FLAGS', '')] +
        [key + ':' + value for key, value in flags.items()]).strip(',')
import curry
assert 'Prelude' not in curry.modules
directory = tempfile.TemporaryDirectory()
source = Path(directory.name, %r + '.curry')
shutil.copyfile(Path('data/curry/issue298', source.name), source)
curry.path.insert(0, directory.name)
'''


class TestIssue298(cytest.TestCase):
  def run_child(self, code):
    child = cytest.run_in_subprocess(code, timeout=120,
                                    address_space=2000000000)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    return child.stdout

  def test_import(self):
    for name in ('Pick', 'OwnChoice'):
      for mode in (None, 'all', 'off'):
        with self.subTest(module=name, interpret=mode):
          if mode == 'off' and not HAS_CXX:
            self.skipTest(NO_CXX)
          flags = {} if mode is None else {'interpret': mode}
          output = self.run_child(SETUP % (flags, name) + '''
module = curry.import_(source.stem)
from curry.objects.handle import getHandle
assert 'Prelude' in getHandle(module).icurry.imports
from curry import icurry, toolchain
from curry.icurry import readcurry, visit
raw = readcurry.load(toolchain.icurryfilename(str(source)))
# The current front end writes no import for this module; the legacy one
# writes the Prelude, and the module then never had the defect.
assert raw.imports in ((), ('Prelude',)), raw.imports
if source.stem == 'OwnChoice':
    calls = []
    visit.visit(lambda node: calls.append(node.symbolname)
        if isinstance(node, icurry.ICall) else None, raw.functions['pick'])
    assert calls == ['OwnChoice.?'], calls
values = sorted(curry.eval(module.pick(1, 2)))
assert values == [1, 2], values
print(values)
''')
          self.assertEqual(output, '[1, 2]\n')

  def test_sprite_exec(self):
    output = self.run_child(SETUP % ({}, 'Pick') + '''
import subprocess
import sys
# The module form of sprite-exec runs on every platform.
result = subprocess.run([sys.executable, '-m', 'curry',
    str(source), '-g', 'pick 1 2'], text=True, capture_output=True, timeout=100)
assert result.returncode == 0, result.stdout + result.stderr
values = sorted(int(line) for line in result.stdout.splitlines())
assert values == [1, 2], values
print(values)
''')
    self.assertEqual(output, '[1, 2]\n')

  def test_neighbours(self):
    for name, check in (
        ('Free298', "assert module.freeValue is not None"),
        ('Apply298', "assert list(curry.eval(module.applyTo(module.identity, 1))) == [1]"),
        ('Case298', "assert list(curry.eval(module.onlyA(module.B))) == []"),
        ('External298', '''
try:
    list(curry.eval(module.missing(1)))
except curry.EvaluationError as exc:
    assert 'not implemented' in str(exc), str(exc)
else:
    raise AssertionError('missing external succeeded')
''')):
      for mode in ('all', 'off'):
        with self.subTest(module=name, interpret=mode):
          if mode == 'off' and not HAS_CXX:
            self.skipTest(NO_CXX)
          self.run_child(SETUP % ({'interpret': mode}, name) +
                         'module = curry.import_(source.stem)\n' + check)

  @unittest.skipIf(not HAS_CXX, NO_CXX)
  def test_sprite_make(self):
    self.run_child(SETUP % ({}, 'Pick') + '''
import subprocess
import sys
# The module form of sprite-make runs on every platform.
result = subprocess.run([sys.executable, '-m', 'curry.tools.make', str(source)],
    text=True, capture_output=True, timeout=100)
assert result.returncode == 0, result.stdout + result.stderr
module = curry.import_('Pick')
assert sorted(curry.eval(module.pick(1, 2))) == [1, 2]
''')

  @unittest.skipIf(not HAS_CXX, NO_CXX)
  def test_save_only(self):
    self.run_child(SETUP % ({}, 'Pick') + '''
from curry import config
module = curry.import_('Pick')
saved = Path(directory.name, 'saved' + config.module_object_suffix())
curry.save(module, saved)
assert saved.is_file(), 'save did not create an object'
assert saved.stat().st_size > 0, 'save wrote an empty object'
''')

  @unittest.skipIf(not HAS_CXX, NO_CXX)
  @cytest.skipUnlessObjectsLoad('curry.load opens a compiled object')
  def test_save(self):
    self.run_child(SETUP % ({}, 'Pick') + '''
import subprocess
import sys
from curry import config
module = curry.import_('Pick')
saved = Path(directory.name, 'saved' + config.module_object_suffix())
curry.save(module, saved)
code = ("import curry; module = curry.load(%r); "
        "assert sorted(curry.eval(module.pick(1, 2))) == [1, 2]" % str(saved))
result = subprocess.run([sys.executable, '-c', code],
    text=True, capture_output=True, timeout=100)
assert result.returncode == 0, result.stdout + result.stderr
''')


if __name__ == '__main__':
  unittest.main()
