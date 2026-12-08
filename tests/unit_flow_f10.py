'''
F10: acceptance of the recommended Python API.

Trace: alt.py and alt.{cxx,py}.out.3; line numbers include the
recorded command header when present. Each row names its flip lane.
  test_import_by_name_and_file: alt.py 13-14; output 1; lane 5.
  test_compile_text: alt.py 15-16; output 2; lane 5.
  test_parse_in_module_scope: alt.py 17; output 3; lane 4.
  test_duplicate_module_name: alt.py 18; output 4; lane 5.
  test_cached_import_after_edit: alt.py 19-22; output 5-7; lane 5.
  test_reset_file_and_old_term: alt.py 23-24; output 8-9 (py: 8-9); lane 5.
  test_wait_for_compile: alt.py appendix 5860-5866; output decision (c); lane 5.
  test_reset_and_import_hook: alt.py 25-30; output 10-13; lane 5.
  test_save_and_load: alt.py 31-34; output 14-16 (py: 14-16); lane 5.
  test_missing_module: alt.py 35; output 17; lane 1.

Left out: Omit the timestamp, path and exact byte counts in outputs 6 and 14. They are
process details, not values of the API. No timing-dependent background-compile
observation is asserted. The fixture Peano is byte-identical to the existing root
fixture and is not copied.

Departures and rules: Decisions (c)-(d), Appendix A 5802-5819 and 5860-5866: wait names
compile completion, independent of timing. The reset edit loop follows the
owner's decision of 2026-12-05. The save/load
approximation in the facade README is replaced by Appendix A 5848-5857: a name loaded
from another file raises LoadError on both backends. This departs from py output 15;
listed as an open point. amended 2026-12-06: an import of a loaded name gives no warning (the owner's decision).

Lanes refer to the Python API implementation plan. Tests import curry,
the package. Missing proposed names are only used inside test methods.
'''
import cytest # from ./lib; must be first
import curry
import unittest
import os
import shutil
import tempfile

FLOW_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'curry', 'flows')


def setUpModule():
  curry.path.insert(0, FLOW_PATH)


class TestFlowF10(cytest.TestCase):

  def setUp(self):
    if FLOW_PATH not in curry.path:
      curry.path.insert(0, FLOW_PATH)
    work = tempfile.TemporaryDirectory()
    self.addCleanup(work.cleanup)
    self.work = work.name
    self.fixture = ('Peano_' + self._testMethodName if self._testMethodName in (
        'test_import_by_name_and_file', 'test_parse_in_module_scope',
        'test_reset_and_import_hook') else 'Peano')
    self.source = os.path.join(self.work, self.fixture + '.curry')
    with open(os.path.join(FLOW_PATH, '..', 'Peano.curry')) as stream:
      text = stream.read().replace('module Peano', 'module ' + self.fixture)
    with open(self.source, 'w') as stream:
      stream.write(text)
    curry.path.insert(0, self.work)

  def edit_source(self):
    before = os.stat(self.source).st_mtime_ns
    with open(self.source, encoding='utf-8') as stream:
      text = stream.read()
    with open(self.source, 'w', encoding='utf-8') as stream:
      stream.write(text.replace('main = add (S O) (S O)', 'main = S O'))
    stat = os.stat(self.source)
    if stat.st_mtime_ns <= before:
      os.utime(self.source, ns=(stat.st_atime_ns, before + 1))

  def test_import_by_name_and_file(self):
    M = curry.import_(self.fixture)
    self.assertIs(curry.import_(self.source), M)

  def test_compile_text(self):
    N = curry.compile('f :: Int\nf = 1', name='Same')
    self.assertEqual(curry.eval(N.f).one(), 1)
    self.assertIs(curry.modules['Same'], N)

  def test_parse_in_module_scope(self):
    M = curry.import_(self.fixture)
    self.assertEqual(str(curry.eval(curry.parse('add (S O) O', imports=[M])).one()), 'S O')

  def test_duplicate_module_name(self):
    N = curry.compile('f :: Int\nf = 1', name='SameDuplicate')
    with self.assertRaises(curry.ModuleExistsError):
      curry.compile('f :: Int\nf = 2', name='SameDuplicate')
    self.assertIs(curry.modules['SameDuplicate'], N)

  def test_cached_import_after_edit(self):
    import warnings
    M = curry.import_('Peano')
    self.assertEqual(str(curry.eval(M.main).one()), 'S (S O)')
    self.edit_source()
    with warnings.catch_warnings(record=True) as seen:
      warnings.simplefilter('always', curry.CurryWarning)
      self.assertIs(curry.import_('Peano'), M)
    self.assertEqual(seen, [])
    self.assertEqual(str(curry.eval(M.main).one()), 'S (S O)')

  def test_reset_file_and_old_term(self):
    curry.reset(interpret='all', jit='off')
    M = curry.import_('Peano'); old = M.main
    self.edit_source()
    curry.reset()
    M = curry.import_('Peano')
    self.assertEqual(str(curry.eval(M.main).one()), 'S O')
    with self.assertRaisesRegex(curry.StaleError, 'reset'):
      curry.eval(old).one()

  def test_wait_for_compile(self):
    M = curry.import_('Peano')
    self.assertIsNone(curry.wait(M))
    self.assertIsNone(curry.wait(module=None))
    self.assertEqual(str(curry.eval(M.main).one()), 'S (S O)')

  def test_reset_and_import_hook(self):
    M = curry.import_(self.fixture); self.edit_source()
    saved_path = list(curry.path)
    curry.reset()
    self.assertEqual(curry.path, saved_path)
    self.assertEqual(sorted(curry.modules), ['Prelude'])
    with self.assertRaises(curry.StaleError):
      curry.eval(M.main).one()
    import importlib
    if curry.flags['interpret'] == 'off':
      with self.assertRaisesRegex(curry.LoadError, "module '%s'.*Start a new process" % self.fixture):
        importlib.import_module('curry.lib.' + self.fixture)
      return
    M3 = importlib.import_module('curry.lib.' + self.fixture)
    self.assertIsNot(M3, M)
    self.assertEqual(str(curry.eval(M3.main).one()), 'S O')
    self.assertIs(curry.import_(self.fixture), M3)

  @cytest.skipUnlessObjectsLoad('curry.load opens a compiled object')
  def test_save_and_load(self):
    self.edit_source()
    M = curry.import_('Peano')
    ext = '.so' if curry.flags['backend'] == 'cxx' else '.py'
    product = os.path.join(self.work, 'Peano' + ext)
    self.assertIsNone(curry.save(M, product))
    self.assertGreater(os.path.getsize(product), 0)
    with self.assertRaises(curry.LoadError):
      curry.load(product)
    self.assertIs(curry.modules['Peano'], M)
    self.assertEqual(str(curry.eval(M.main).one()), 'S O')

  def test_missing_module(self):
    with self.assertRaises(curry.ModuleLookupError) as caught:
      curry.import_('Nosuch')
    self.assertIsInstance(caught.exception, ImportError)
    self.assertIsInstance(caught.exception, curry.CurryError)
    self.assertIn('curry.path', str(caught.exception))


if __name__ == '__main__':
  unittest.main()
