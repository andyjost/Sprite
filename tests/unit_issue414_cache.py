'''Issue 414: rejected ICurry cache rows are replaced on the first compilation.'''
import cytest # from ./lib; must be first
import curry
from curry import cache
from curry.toolchain import _curry2icurry, _filenames, _frontend, _interfaces
from curry.utility import locking
from pathlib import Path
from unittest import mock
from unit_cache import cache_file
import contextlib
import logging
import os
import sqlite3
import tempfile


class TestIssue414Cache(cytest.TestCase):
  def setUp(self):
    self.stack = contextlib.ExitStack()
    self.addCleanup(self.stack.close)
    self.directory = self.stack.enter_context(tempfile.TemporaryDirectory())
    self.database = self.stack.enter_context(cache_file())
    self.search = [self.directory] + list(cytest.raw.interp().path)
    self.addCleanup(_curry2icurry.reset_counts)

  def source(self, name, text):
    source = Path(self.directory) / (name + '.curry')
    source.write_text('module %s where\n%s' % (name, text), encoding='ascii')
    return str(source)

  def slot(self, source):
    return cache.Curry2ICurryCache.Slot(
        source, _filenames.icurryfilename(source), self.search)

  def convert(self, source):
    return _curry2icurry.curry2icurry(source, self.search)

  def recover(self, source, expected):
    before = dict(cache.Curry2ICurryCache.stats)
    icy = _filenames.icurryfilename(source)
    _curry2icurry.reset_counts()
    _curry2icurry.stale_pairs.add(os.path.abspath(icy))
    # Logging handlers are user callbacks; even the refusal warning must be
    # delivered after the converter releases the product and cache locks.
    held = []
    class Observer(logging.Handler):
      def emit(self, record):
        if record.levelno >= logging.WARNING:
          held.append(locking._held())
    handler = Observer()
    cache.logger.addHandler(handler)
    try:
      with self.assertLogs(cache.logger, level='WARNING') as logged:
        # assertLogs replaces existing handlers, so attach the observer inside.
        cache.logger.addHandler(handler)
        self.convert(source)
    finally:
      cache.logger.removeHandler(handler)
    self.assertEqual(held, [False])
    self.assertEqual(len(logged.output), 1)
    self.assertIn(Path(source).stem, logged.output[0])
    self.assertIn(expected, logged.output[0])
    self.assertIn(icy + '.imports', logged.output[0])
    self.assertEqual(cache.Curry2ICurryCache.stats,
        {'hit': before['hit'], 'miss': before['miss'] + 1})
    self.assertEqual(_curry2icurry.pairs_served(), 0)
    self.assertEqual(_curry2icurry.pairs_refreshed(), 1)
    self.assertFalse(_curry2icurry.icurry_is_stale(icy, self.search))
    self.convert(source)
    self.assertEqual(cache.Curry2ICurryCache.stats,
        {'hit': before['hit'] + 1, 'miss': before['miss'] + 1})
    self.assertEqual(_curry2icurry.pairs_served(), 1)
    return icy

  def test_missing_record_is_replaced(self):
    source = self.source('Issue414MissingRecord', 'x :: Int\nx = 1\n')
    slot = self.slot(source)
    _frontend.curry2icurry(source, slot.file_out, self.search)
    self.assertFalse(Path(slot.file_out + '.imports').exists())
    slot.update() # A bypassing caller omits the outer converter's publication.
    self.recover(source, 'missing or invalid record')

  def test_planted_record_is_replaced(self):
    source = self.source('Issue414PlantedRecord', 'x :: Int\nx = 1+2\n')
    self.convert(source)
    db = cache._getdb()
    db.execute('UPDATE [%s] SET imports=?' % cache.Curry2ICurryCache.TABLE,
        (_interfaces.encode({'Prelude': 'invalid'}),))
    db.commit()
    self.recover(source, 'changed: Prelude')

  def different_views(self, prefix):
    name = prefix + 'B'
    dependency = self.source(name, 'value :: Int\nvalue = 1\n')
    _curry2icurry.curry2icurry(dependency, self.search, use_cache=False)
    original, stamp = Path(dependency).read_bytes(), os.stat(dependency)
    self.source(name, 'value :: Bool\nvalue = True\n')
    Path(_frontend.flatcurryfile(dependency)).unlink()
    _frontend.curry2flat(dependency, self.search)
    Path(dependency).write_bytes(original)
    os.utime(dependency, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    source = self.source(prefix + 'M', 'import %s\nx = %s.value\n' % (name, name))
    paths = _interfaces.search_path(source, self.search)
    self.assertNotEqual(_interfaces.digest(name, paths),
        _interfaces.digest(name, paths, frontend=True))
    return dependency, source

  def test_interface_view_row_is_replaced(self):
    dependency, source = self.different_views('Issue414ReaderView')
    # Reproduce an old producer with the public Slot contract: no SQL row is
    # planted. Its record was made from the other interface view. The producer
    # repair is disabled here only so that old rows remain a reader regression.
    with mock.patch.object(cache.Curry2ICurryCache.Slot, '_record_matches_key',
        return_value=True, create=True):
      icy = self.convert(source)
    self.assertFalse(_interfaces.is_current(icy, self.search))
    # A reader loads dependencies before checking a module's ICurry. The loaded
    # Int generation is also the view used by its corrective conversion.
    curry.import_(Path(dependency).stem, path=self.search)
    from curry.toolchain import _findcurry
    with _findcurry.resolving(cytest.raw.interp()):
      self.recover(source, 'changed: Issue414ReaderViewB')
    module = curry.import_(Path(source).stem, path=self.search)
    self.assertEqual(curry.eval(module.x).one(), 1)

  def test_producer_does_not_store_a_different_view(self):
    dependency, source = self.different_views('Issue414ProducerView')
    icy = self.convert(source)
    self.assertFalse(_interfaces.is_current(icy, self.search))
    rows = cache._getdb().execute(
        'SELECT name FROM [%s]' % cache.Curry2ICurryCache.TABLE).fetchall()
    self.assertEqual(rows, [])
    from curry.backends.cxx import image
    image.ensure(cytest.raw.interp(), icy, currypath=self.search)
    module = curry.import_(Path(source).stem, path=self.search)
    self.assertEqual(curry.eval(module.x).one(), 1)
    from curry.toolchain import _findcurry
    with _findcurry.resolving(cytest.raw.interp()):
      self.assertTrue(self.slot(source))

  def test_refusal_keeps_a_concurrent_replacement(self):
    source = self.source('Issue414Concurrent', 'x :: Int\nx = 1\n')
    icy = self.convert(source)
    good = Path(icy + '.imports').read_text(encoding='utf-8')
    db = cache._getdb()
    db.execute('UPDATE [%s] SET imports=NULL' % cache.Curry2ICurryCache.TABLE)
    db.commit()
    original_write = cache.Curry2ICurryCache.Slot._write
    def replaced(slot, *args):
      original_write(slot, *args)
      # A separate connection stands for a writer replacing the row after the
      # reader selected its old contents, before it judges the restored files.
      with contextlib.closing(sqlite3.connect(self.database)) as other:
        other.execute('UPDATE [%s] SET imports=?' % cache.Curry2ICurryCache.TABLE,
            (good,))
        other.commit()
    with mock.patch.object(cache.Curry2ICurryCache.Slot, '_write', replaced):
      with self.assertLogs(cache.logger, level='WARNING'):
        self.assertFalse(self.slot(source))
    self.assertTrue(self.slot(source))

  def test_unreadable_restored_record_is_a_miss(self):
    source = self.source('Issue414UnreadableRecord', 'x :: Int\nx = 1\n')
    icy = self.convert(source)
    original_open = open
    def denied(path, mode='r', *args, **kwds):
      if str(path) == icy + '.imports' and 'r' in mode:
        raise PermissionError('mock record read denial')
      return original_open(path, mode, *args, **kwds)
    # Refuse only validation reads, after restoration has finished its receipt.
    original_write = cache.Curry2ICurryCache.Slot._write
    with contextlib.ExitStack() as reads:
      def restored(slot, *args):
        original_write(slot, *args)
        reads.enter_context(mock.patch('builtins.open', side_effect=denied))
      with mock.patch.object(cache.Curry2ICurryCache.Slot, '_write', restored):
        with self.assertLogs(cache.logger, level='WARNING'):
          self.assertFalse(self.slot(source))



if __name__ == '__main__':
  import unittest
  unittest.main()
