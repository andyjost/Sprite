'''Notices for source edits keep the loaded program and name the next steps.'''
import cytest
import curry
from curry.interpreter import import_ as importer
from curry.objects.handle import getHandle
from curry.tools.repl.repl import REPL
from cytest.logging import capture_log
import importlib
import logging
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
import warnings

LOGGER = 'curry.interpreter.import_'
STEPS = 'curry.reset()'

class TestEditNotices(cytest.TestCase):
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
    before = path.stat().st_mtime_ns if path.exists() else None
    deadline = time.monotonic() + 30
    while True:
      path.write_text(text, encoding='ascii')
      if before is None or path.stat().st_mtime_ns > before:
        return
      if time.monotonic() >= deadline:  # timing-ok: filesystem tick guard
        self.fail('source modification time did not advance')
      time.sleep(0.01)

  def value(self):
    return curry.eval(self.module.side).one()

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

if __name__ == '__main__':
  unittest.main()
