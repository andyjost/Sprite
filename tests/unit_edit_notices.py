'''Loaded modules keep their program silently; the REPL explains edited loads.'''
import cytest
import curry
from curry.interpreter import import_ as importer
from curry.objects.handle import getHandle
from curry.tools.repl import commands
from curry.tools.repl.repl import REPL
from curry.tools.utility import program_warnings
import contextlib
import importlib
import io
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
    self.write(1)
    self.module = curry.import_('NoticeTile')

  def tearDown(self):
    try:
      super().tearDown()
    finally:
      self.directory.cleanup()

  def write(self, value):
    path = self.root / 'NoticeTile.curry'
    text = 'module NoticeTile where\nside :: Int\nside = %d\n' % value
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
    self.check_import(lambda: curry.import_('NoticeTile'))

  def test_filename(self):
    self.check_import(lambda: curry.import_(str(self.root / 'NoticeTile.curry')))

  def test_pathlike(self):
    self.check_import(lambda: curry.import_(self.root / 'NoticeTile.curry'))

  def test_from_hook(self):
    def route():
      from curry.lib import NoticeTile
      return NoticeTile
    self.check_import(route)

  def test_import_hook(self):
    def route():
      import curry.lib.NoticeTile
      return curry.lib.NoticeTile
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
        'module NoticeUser where\nimport NoticeTile\nanswer :: Int\nanswer = side\n')
    self.write(2)
    with self.silent():
      user = curry.import_('NoticeUser')
      self.assertIs(curry.modules['NoticeTile'], self.module)
      self.assertEqual(curry.eval(user.answer).one(), 1)

  def check_evaluation(self, evaluate):
    self.write(2)
    with mock.patch.object(os, 'stat', wraps=os.stat) as stat:
      with self.silent():
        evaluate()
    source = str(self.root / 'NoticeTile.curry')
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
    module = importlib.import_module('curry.lib.NoticeTile')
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

  def repl_command(self, command, edited=True, count=1, fresh=False):
    session = REPL([])
    if fresh:
      curry.reset(jit='off')
    if edited:
      self.write(2)
    expected = ("module 'NoticeTile' was not read again: its source %s "
        "changed after it was loaded; :reload reads the edited file" %
        (self.root / 'NoticeTile.curry'))
    with warnings.catch_warnings(record=True) as caught:
      warnings.simplefilter('default', curry.CurryWarning)
      for _ in range(count):
        if command == ':load':
          commands.load(session, str(self.root / 'NoticeTile.curry'))
        else:
          session.args = ['NoticeTile']
          commands.cmdAdd(session)
    notices = [str(w.message) for w in caught if issubclass(w.category, curry.CurryWarning)]
    self.assertEqual(notices, [expected] * count if edited and not fresh else [])

  def test_snapshot_copies_before_iteration(self):
    interp = curry._interpreter_
    module = self.module
    class ChangingRegistry(dict):
      def __iter__(self):
        raise AssertionError('live iteration')
      def __getitem__(self, name):
        raise AssertionError('live item access')
      def values(self):
        raise AssertionError('live values')
      def copy(self):
        return {'NoticeTile': module}
    with mock.patch.object(interp, '_modules', ChangingRegistry()):
      snapshot = commands._loaded_modules()
    self.assertEqual(snapshot, (module,))
    self.assertEqual(snapshot[0].__name__, 'NoticeTile')

  def test_repl_load(self):
    self.repl_command(':load')

  def test_repl_warning_display(self):
    session = REPL([])
    self.write(2)
    output = io.StringIO()
    with warnings.catch_warnings(), program_warnings(), contextlib.redirect_stderr(output):
      warnings.simplefilter('default', curry.CurryWarning)
      for _ in range(2):
        commands.load(session, str(self.root / 'NoticeTile.curry'))
    self.assertEqual(output.getvalue().splitlines(), [
        "WARNING: module 'NoticeTile' was not read again: its source "
        "NoticeTile.curry changed after it was loaded; :reload reads the edited file"
    ] * 2)

  def test_repl_add(self):
    self.repl_command(':add')

  def test_repl_two_loads(self):
    self.repl_command(':load', count=2)

  def test_repl_two_adds(self):
    self.repl_command(':add', count=2)

  def test_repl_unchanged_load(self):
    self.repl_command(':load', edited=False)

  def test_repl_unchanged_add(self):
    self.repl_command(':add', edited=False)

  def test_repl_fresh_load(self):
    self.repl_command(':load', fresh=True)

  def test_repl_fresh_add(self):
    self.repl_command(':add', fresh=True)


if __name__ == '__main__':
  unittest.main()
