'''Curry search directories retain the platform's meaning of link/.. .'''
import cytest # from ./lib; must be first
import os, pathlib, subprocess, sys, unittest, warnings
import curry
from curry.toolchain import _filenames
from curry.utility import curryname
from unit_issue367 import PathCase


class TestCurryPath(PathCase):
  def setUp(self):
    super().setUp()
    self.name = 'Path376_' + self._testMethodName

  def check_entry(self, entry):
    self.link()
    source = self.write()
    # Windows names the file beside the link. Test both platforms without
    # skipping the Windows rule or changing the path object's semantics.
    if os.name == 'nt':
      source = self.root / 'work' / (self.name + '.curry')
      source.write_text('module %s where\nanswer :: Int\nanswer = 7\n' % self.name,
          encoding='ascii')
    directory = os.path.join('link', '..')
    expected = (os.path.abspath(source.parent) if os.name == 'nt'
        else os.path.realpath(source.parent))
    self.assertEqual(curryname.makeCurryPath([directory]), [expected])
    if entry == 'environment':
      script = '''import curry, os, warnings
from curry.toolchain import _filenames
assert curry.path[0] == os.environ['EXPECTED_PATH']
m = curry.import_(%r)
assert curry.eval(m.answer).one() == 7
icy = _filenames.icurryfilename(m.__file__)
assert os.path.isfile(icy) and os.path.isfile(icy[:-4] + '.img')
with warnings.catch_warnings(record=True) as caught:
  warnings.simplefilter('always')
  assert curry.import_(%r, path=[os.environ['EXPECTED_PATH']]) is m
  assert not caught
print('answer: 7; identity and products: pass')
''' % (self.name, self.name)
      process = subprocess.run([sys.executable, '-c', script], text=True,
          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
          env=dict(os.environ, CURRYPATH=directory, EXPECTED_PATH=expected))
      self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
      self.assertIn('answer: 7', process.stdout)
    else:
      if entry == 'session':
        saved_path = list(curry.path)
        self.addCleanup(setattr, curry, 'path', saved_path)
        curry.path.insert(0, directory)
        module = curry.import_(self.name)
        self.assertEqual(curry.path[0], directory)
      else:
        module = curry.import_(self.name, path=[directory] + list(curry.path))
      self.assertEqual(curry.eval(module.answer).one(), 7)
      self.assertEqual(module.__file__, os.path.join(expected, self.name + '.curry'))
      with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', curry.CurryWarning)
        self.assertIs(curry.import_(self.name, path=[str(source.parent)]), module)
        self.assertEqual(caught, [])
    icy = pathlib.Path(_filenames.icurryfilename(str(source)))
    self.assertTrue(icy.is_file())
    self.assertTrue(icy.with_suffix('.img').is_file())
    if os.name != 'nt':
      self.assertFalse((self.root / 'work' / '.curry').exists())

  def test_environment(self):
    self.check_entry('environment')

  def test_session_path(self):
    self.check_entry('session')

  def test_import_path(self):
    self.check_entry('argument')

  def test_working_entry(self):
    self.link('alias', os.path.join('..', 'target'))
    self.write()
    expected = os.path.abspath('alias')
    self.assertEqual(curryname.makeCurryPath(['alias']), [expected])
    module = curry.import_(self.name, path=['alias'] + list(curry.path))
    self.assertEqual(module.__file__, os.path.join(expected, self.name + '.curry'))
    self.assertEqual(curry.eval(module.answer).one(), 7)
    icy = pathlib.Path(_filenames.icurryfilename(module.__file__))
    self.assertEqual(str(icy.parent.parent.parent), expected)
    self.assertTrue(icy.is_file())
    with warnings.catch_warnings(record=True) as caught:
      warnings.simplefilter('always', curry.CurryWarning)
      self.assertIs(curry.import_(self.name, path=[str(self.root / 'target')]), module)
      self.assertEqual(caught, [])


if __name__ == '__main__':
  unittest.main()
