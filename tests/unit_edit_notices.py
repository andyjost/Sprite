'''Loaded modules and REPL commands give no edited-source warning.'''
import cytest
import curry
from curry.interpreter import import_ as importer
from curry.objects.handle import getHandle
from curry.tools.repl import commands
from curry.tools.repl.repl import REPL
import contextlib
import importlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import warnings

STEPS = 'curry.reset()'

class NoticeCase(cytest.TestCase):
  def setUp(self):
    super().setUp()
    curry.reset(jit='off')
    self.directory = tempfile.TemporaryDirectory(prefix='edit-notices-')
    self.root = Path(self.directory.name)
    curry.path.insert(0, str(self.root))
    self.name = 'NoticeTile_' + self._testMethodName
    self.write(1)
    self.module = curry.import_(self.name)

  def tearDown(self):
    try:
      super().tearDown()
    finally:
      self.directory.cleanup()

  def write(self, value):
    path = self.root / (self.name + '.curry')
    text = 'module %s where\nside :: Int\nside = %d\n' % (self.name, value)
    text += 'square :: Int -> Int\nsquare x = x * x\n' if value > 1 else ''
    self.write_file(path, text)

  def write_file(self, path, text):
    # Whole seconds well in the past are representable on coarse clocks.
    stamps = self.__dict__.setdefault('_fixture_stamps', {})
    stamp = stamps.get(path, 1000000000) + 2
    stamps[path] = stamp
    path.write_text(text, encoding='ascii')
    os.utime(path, (stamp, stamp))
    self.assertEqual(path.stat().st_mtime, stamp)

  def value(self):
    return curry.eval(self.module.side).one()


class TestLoadedSource(NoticeCase):
  @contextlib.contextmanager
  def silent(self):
    with warnings.catch_warnings(record=True) as caught, self.assertNoLogs('curry', level='WARNING'):
      warnings.simplefilter('always', curry.CurryWarning)
      yield
    self.assertEqual([w for w in caught if issubclass(w.category, curry.CurryWarning)], [])

  def check_import(self, route):
    self.write(2)
    with self.silent():
      self.assertIs(route(), self.module)
      self.assertEqual(self.value(), 1)

  def test_module_name(self):
    self.check_import(lambda: curry.import_(self.name))

  def test_filename(self):
    self.check_import(lambda: curry.import_(str(self.root / (self.name + '.curry'))))

  def test_pathlike(self):
    self.check_import(lambda: curry.import_(self.root / (self.name + '.curry')))

  def test_from_hook(self):
    def route():
      from curry.lib import NoticeTile_test_from_hook
      return NoticeTile_test_from_hook
    self.check_import(route)

  def test_import_hook(self):
    def route():
      import curry.lib.NoticeTile_test_import_hook
      return curry.lib.NoticeTile_test_import_hook
    self.check_import(route)

  def test_text_module(self):
    self.module = curry.compile('side :: Int\nside = 7\n')
    path = Path(self.module.__file__)
    self.write_file(path, path.read_text().replace('side = 7', 'side = 8'))
    with self.silent():
      self.assertIs(curry.import_(self.module.__name__), self.module)
      self.assertEqual(self.value(), 7)

  def test_indirect_import(self):
    self.write_file(self.root / 'NoticeUser.curry',
        'module NoticeUser where\nimport %s\nanswer :: Int\nanswer = side\n' % self.name)
    self.write(2)
    with self.silent():
      user = curry.import_('NoticeUser')
      self.assertIs(curry.modules[self.name], self.module)
      self.assertEqual(curry.eval(user.answer).one(), 1)

  def check_evaluation(self, evaluate):
    self.write(2)
    with mock.patch.object(os, 'stat', wraps=os.stat) as stat:
      with self.silent():
        evaluate()
    source = str(self.root / (self.name + '.curry'))
    self.assertEqual([call for call in stat.call_args_list
        if os.fspath(call.args[0]) == source], [])

  def test_evaluation_does_not_stat_source(self):
    goal = self.module.side
    self.check_evaluation(lambda: self.assertEqual(curry.eval(goal).one(), 1))

  def test_solve_does_not_stat_source(self):
    goal = self.module.side
    self.check_evaluation(lambda: self.assertEqual(curry.solve(goal).one().value, 1))

  def test_stream_does_not_stat_source(self):
    action = curry.parse('return () :: IO ()')
    self.check_evaluation(lambda: list(curry.stream(action)))

  def test_python_hook(self):
    module = importlib.import_module('curry.lib.' + self.name)
    self.assertIs(module, self.module)
    with self.assertRaisesRegex(ImportError, r'curry.reset\(\).*import again'):
      importlib.reload(module)
    lib = importlib.import_module('curry.lib')
    self.assertIs(importlib.reload(lib), lib)
    self.assertIs(importlib.reload(curry), curry)
    self.assertEqual(curry.eval(1).one(), 1)

  def test_missing_symbol(self):
    for lookup in (lambda: self.module.square,
                   lambda: getHandle(self.module).getsymbol('square')):
      with self.assertRaises(curry.SymbolLookupError) as error:
        lookup()
      self.assertNotIn(STEPS, str(error.exception))
    self.write(2)
    # A successful lookup never probes the source file.
    with mock.patch.object(importer.os, 'stat', side_effect=AssertionError('stat')):
      self.module.side
      getHandle(self.module).getsymbol('side')
    for lookup in (lambda: self.module.square,
                   lambda: getHandle(self.module).getsymbol('square')):
      with self.assertRaises(curry.SymbolLookupError) as error:
        lookup()
      self.assertIn('has no symbol', str(error.exception))
      self.assertIn('source changed', str(error.exception))
      self.assertIn(STEPS, str(error.exception))
      self.assertIn('import again', str(error.exception))

  def test_repl_add_loaded_edit_is_silent(self):
    session = REPL([])
    self.write(2)
    with self.silent():
      session.args = [self.name]
      commands.cmdAdd(session)
    self.assertIs(session.added[0], self.module)
    self.assertEqual(self.value(), 1)

  def test_repl_load_edit_is_silent(self):
    self.addCleanup(curry.reset, **dict(curry.flags))
    # The one-object rule forbids mapping both fixture versions in one process.
    # Under interpret:off new interprets the edited source instead of compiling it.
    curry.reset(interpret='new', jit='off')
    session = REPL([':load', str(self.root / (self.name + '.curry'))])
    self.write(2)
    with self.silent():
      commands.load(session, str(self.root / (self.name + '.curry')))


if __name__ == '__main__':
  unittest.main()
