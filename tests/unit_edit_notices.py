'''Notices for source edits keep the loaded program and name the next steps.'''
import cytest
import curry
from curry.interpreter import import_ as importer
from curry.objects.handle import getHandle
from curry.tools.repl.repl import REPL
from cytest.logging import capture_log
import importlib
import logging
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import warnings

LOGGER = 'curry.interpreter.import_'
STEPS = 'curry.reset()'

class NoticeCase(cytest.TestCase):
  def setUp(self):
    super().setUp()
    curry.reset(interpret='all', jit='off')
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


class TestEditNotices(NoticeCase):
  def test_import_warning_text_once_per_edit(self):
    with warnings.catch_warnings(record=True) as caught, capture_log(LOGGER) as log:
      warnings.simplefilter('always', curry.CurryWarning)
      curry.import_('NoticeTile')
      self.assertEqual(len(caught), 0)
      for value in (2, 3):
        self.write(value)
        self.assertIs(curry.import_('NoticeTile'), self.module)
        self.assertIs(curry.import_('NoticeTile'), self.module)
        self.assertEqual(len(caught), value - 1)
      self.assertEqual(len(log.data[logging.WARNING]), 2)
      self.assertIn(STEPS, str(caught[0].message))
      self.assertIn(':reload', str(caught[0].message))
      self.assertIn('a new process reads the edited file', str(caught[0].message))
      self.assertEqual(self.value(), 1)

  def test_reset_and_import(self):
    self.write(2)
    curry.reset(interpret='all', jit='off')
    self.module = curry.import_('NoticeTile')
    with capture_log(LOGGER) as log:
      self.assertEqual(self.value(), 2)
    self.assertEqual(log.data[logging.WARNING], [])

  def test_text_module(self):
    module = curry.compile('side :: Int\nside = 7\n')
    path = Path(module.__file__)
    self.write_file(path, path.read_text().replace('side = 7', 'side = 8'))
    with capture_log(LOGGER) as log:
      importer.warn_edited(module)
      self.assertEqual(curry.eval(module.side).one(), 7)
    self.assertEqual(log.data[logging.WARNING], [])

  def test_threads_share_warning_record(self):
    ready = [threading.Event(), threading.Event()]
    start = threading.Event()
    errors = []
    values = []
    def run(i):
      ready[i].set()
      if not start.wait(30):
        errors.append('start event timed out')
        return
      try:
        importer.warn_edited(self.module)
        values.append(self.value())
      except BaseException as error:
        errors.append(error)
    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    with capture_log(LOGGER) as log:
      for thread in threads:
        thread.start()
      try:
        for event in ready:
          self.assertTrue(event.wait(30))
        self.write(2)
      finally:
        start.set()
        for thread in threads:
          thread.join(30)
      self.assertTrue(all(not thread.is_alive() for thread in threads))
    self.assertEqual(errors, [])
    self.assertEqual(values, [1, 1])
    self.assertEqual(len(log.data[logging.WARNING]), 1)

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

  def test_repl_load(self):
    session = REPL([':load', str(self.root / 'NoticeTile.curry')])
    self.write(2)
    with mock.patch('sys.stderr') as stderr:
      session.command, session.args = ':load', [str(self.root / 'NoticeTile.curry')]
      session.eval()
    text = ''.join(call.args[0] for call in stderr.write.call_args_list)
    self.assertIn(STEPS, text)
    self.assertIn(':reload', text)


class TestEvaluationNotices(NoticeCase):
  def due(self):
    # Also works against the old source for the before-change run.
    interp = curry._interpreter_
    lock = getattr(interp, '_edit_notice_lock', threading.Lock())
    with lock:
      interp._edit_notice_next_scan = 0.0

  def test_evaluation_once_per_edit(self):
    goal = self.module.side
    with warnings.catch_warnings(record=True) as caught, capture_log(LOGGER) as log:
      warnings.simplefilter('always', curry.CurryWarning)
      self.due()
      self.assertEqual(curry.eval(goal).one(), 1)
      self.assertEqual(len(caught), 0)
      for value in (2, 3):
        self.write(value)
        self.due()
        self.assertEqual(curry.eval(goal).one(), 1)
        self.due()
        self.assertEqual(curry.eval(goal).one(), 1)
        self.assertEqual(len(caught), value - 1)
      self.assertEqual(len(log.data[logging.WARNING]), 2)
      self.assertIn(STEPS, str(caught[0].message))
      self.assertIn(':reload', str(caught[0].message))

  def test_import_and_evaluation_share_record(self):
    with capture_log(LOGGER) as log:
      self.write(2)
      curry.import_('NoticeTile')
      self.due()
      self.value()
      self.assertEqual(len(log.data[logging.WARNING]), 1)
      self.write(3)
      self.due()
      self.value()
      self.assertEqual(len(log.data[logging.WARNING]), 2)
      curry.import_('NoticeTile')
      self.assertEqual(len(log.data[logging.WARNING]), 2)

  def test_reset_and_import(self):
    self.write(2)
    curry.reset(interpret='all', jit='off')
    self.module = curry.import_('NoticeTile')
    with capture_log(LOGGER) as log:
      self.due()
      self.assertEqual(self.value(), 2)
    self.assertEqual(log.data[logging.WARNING], [])

  def test_text_module(self):
    module = curry.compile('side :: Int\nside = 7\n')
    self.assertIsNone(getHandle(module).source_mtime)
    with capture_log(LOGGER) as log:
      self.due()
      self.assertEqual(curry.eval(module.side).one(), 7)
    self.assertEqual(log.data[logging.WARNING], [])

  def test_interval_and_one_stat_per_module(self):
    self.due()
    real_stat = os.stat
    sources = [getHandle(m) for m in curry.modules.values()
        if getHandle(m).source_mtime is not None]
    with mock.patch.object(importer.time, 'monotonic', return_value=100), \
         mock.patch.object(importer.os, 'stat', wraps=real_stat) as stat:
      importer.warn_edited_modules(curry._interpreter_)
      self.assertEqual(stat.call_count, len(sources))
      stat.reset_mock()
      self.value()
      self.value()
      stat.assert_not_called()
      with mock.patch.object(importer.os, 'stat', real_stat):
        self.write(2)
      self.value()
      self.assertIsNone(getHandle(self.module).warned_mtime)
      self.due()
      with capture_log(LOGGER) as log:
        self.value()
      self.assertEqual(len(log.data[logging.WARNING]), 1)

  def test_threads_warn_once(self):
    ready = [threading.Event(), threading.Event()]
    start = threading.Event()
    errors = []
    values = []
    def run(i):
      ready[i].set()
      if not start.wait(30):
        errors.append('start event timed out')
        return
      try:
        values.append(self.value())
      except BaseException as error:
        errors.append(error)
    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    with capture_log(LOGGER) as log:
      for thread in threads:
        thread.start()
      try:
        for event in ready:
          self.assertTrue(event.wait(30))
        self.write(2)
        self.due()
      finally:
        start.set()
        for thread in threads:
          thread.join(30)
      self.assertTrue(all(not thread.is_alive() for thread in threads))
    self.assertEqual(errors, [])
    self.assertEqual(values, [1, 1])
    self.assertEqual(len(log.data[logging.WARNING]), 1)

  def test_solve(self):
    self.write(2)
    self.due()
    with capture_log(LOGGER) as log:
      self.assertEqual(curry.solve(self.module.side).one().value, 1)
    self.assertEqual(len(log.data[logging.WARNING]), 1)

  def test_stream(self):
    action = curry.parse('return () :: IO ()')
    self.write(2)
    self.due()
    with capture_log(LOGGER) as log:
      curry.stream(action)
    self.assertEqual(len(log.data[logging.WARNING]), 1)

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

  def test_repl_load(self):
    session = REPL([':load', str(self.root / 'NoticeTile.curry')])
    self.write(2)
    with mock.patch('sys.stderr') as stderr:
      session.command, session.args = ':load', [str(self.root / 'NoticeTile.curry')]
      session.eval()
    text = ''.join(call.args[0] for call in stderr.write.call_args_list)
    self.assertIn(STEPS, text)
    self.assertIn(':reload', text)

  def test_fast_path_does_not_lock(self):
    interp = curry._interpreter_
    with mock.patch.object(importer.time, 'monotonic', return_value=100):
      interp._edit_notice_next_scan = 101
      with mock.patch.object(interp, '_edit_notice_lock') as lock:
        importer.warn_edited_modules(interp)
      lock.__enter__.assert_not_called()

  def test_callback_reentry_skips_scan(self):
    from curry.utility import locking
    interp = curry._interpreter_
    self.due()
    original = interp._edit_notice_lock
    errors, callbacks, recursive_attempts = [], [], []
    local = threading.local()
    class CallbackLock:
      def __enter__(self):
        # Guard the old plain mutex against hanging the regression process.
        if getattr(local, 'inside', False):
          recursive_attempts.append('recursive acquisition')
          raise RuntimeError('notice mutex recursively acquired')
        original.__enter__()
        local.inside = True
        try:
          callbacks.append('callback')
          importer.warn_edited_modules(interp)
        except Exception as error:
          errors.append(error)
        return self
      def __exit__(self, *exc):
        local.inside = False
        return original.__exit__(*exc)
    # The callback runs after acquisition and before deadline publication.
    with mock.patch.object(interp, '_edit_notice_lock', CallbackLock()):
      self.assertEqual(self.value(), 1)
    self.assertEqual(errors, [])
    self.assertEqual(recursive_attempts, [])
    self.assertTrue(callbacks)
    self.assertIsInstance(original, locking.Lock)

  def test_snapshot_copies_before_iteration(self):
    interp = curry._interpreter_
    class ChangingRegistry(dict):
      def values(self):
        raise RuntimeError('dictionary changed size during iteration')
    # The scan must succeed on the copy, not only leave the evaluation alone:
    # an edit made before it is warned about.
    self.write(2)
    self.due()
    with capture_log(LOGGER) as log:
      with mock.patch.object(interp, '_modules', ChangingRegistry(interp.modules)):
        self.assertEqual(self.value(), 1)
    self.assertEqual(len(log.data[logging.WARNING]), 1)

  def test_snapshot_failure_is_advisory(self):
    interp = curry._interpreter_
    class BrokenRegistry(dict):
      def copy(self):
        raise ValueError('snapshot unavailable')
      def values(self):
        raise ValueError('snapshot unavailable')
    self.due()
    with mock.patch.object(interp, '_modules', BrokenRegistry(interp.modules)):
      self.assertEqual(self.value(), 1)

  def test_scan_preserves_interrupt_and_exit(self):
    for error in (KeyboardInterrupt, SystemExit):
      self.due()
      with mock.patch.object(importer, 'warn_edited', side_effect=error):
        with self.assertRaises(error):
          self.value()

  def test_successive_observations_are_serialized(self):
    interp = curry._interpreter_
    lock = interp._edit_notice_lock
    first_read, second_attempt = threading.Event(), threading.Event()
    errors = []
    original = importer._source_change
    first_stamp = getHandle(self.module).source_mtime + 2000000000
    second_stamp = first_stamp + 2000000000
    def observe(module):
      if module is not self.module:
        return original(module)
      if threading.current_thread() is first:
        first_read.set()
        if not second_attempt.wait(30):
          raise AssertionError('second observation did not start')
        return ('NoticeTile.curry', first_stamp)
      return ('NoticeTile.curry', second_stamp)
    class OrderedLock:
      def __enter__(self):
        if threading.current_thread() is second:
          # On the old code B has already read T2 and owns the mutex
          # before A can record T1. On the fix B waits behind A's read.
          if lock.acquire(False):
            second_attempt.set()
            return self
          second_attempt.set()
        lock.acquire()
        return self
      def __exit__(self, *exc):
        lock.release()
    def run():
      try:
        importer.warn_edited(self.module)
      except BaseException as error:
        errors.append(error)
    first = threading.Thread(target=run)
    second = threading.Thread(target=run)
    with mock.patch.object(importer, '_source_change', side_effect=observe), \
         mock.patch.object(interp, '_edit_notice_lock', OrderedLock()), \
         capture_log(LOGGER) as log:
      first.start()
      try:
        self.assertTrue(first_read.wait(30))
        second.start()
      finally:
        if second.ident is None:
          second_attempt.set()
        first.join(30)
        if second.ident is not None:
          second.join(30)
      self.assertFalse(first.is_alive())
      self.assertFalse(second.is_alive())
      importer.warn_edited(self.module)
    self.assertEqual(errors, [])
    self.assertEqual(getHandle(self.module).warned_mtime, second_stamp)
    self.assertEqual(len(log.data[logging.WARNING]), 2)

  def test_warning_error_does_not_fail_evaluation(self):
    self.write(2)
    self.due()
    with warnings.catch_warnings(), capture_log(LOGGER) as log:
      warnings.simplefilter('error', curry.CurryWarning)
      self.assertEqual(self.value(), 1)
    self.assertEqual(len(log.data[logging.WARNING]), 1)

  def test_log_error_does_not_fail_evaluation(self):
    self.write(2)
    self.due()
    with mock.patch.object(importer.logger, 'warning', side_effect=ValueError):
      self.assertEqual(self.value(), 1)

if __name__ == '__main__':
  unittest.main()
