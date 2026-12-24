'''Work counts for session registries; no elapsed-time assertions.'''
import cytest # from ./lib; must be first
import curry
import gc
import io
import os
import sys
import tempfile
from pathlib import Path
from collections import UserDict, defaultdict
from unittest import mock
from curry.interpreter import conversions
from curry.toolchain import _interfaceview


class TestExpressionIndex(cytest.TestCase):
  def test_scalar_parse_does_not_index_history(self):
    curry.import_('Prelude')
    counts = []
    with mock.patch.object(conversions, '_expression_symbols',
                           wraps=conversions._expression_symbols) as index:
      for n in range(1, 17):
        self.assertEqual(curry.eval(curry.parse('1 :: Int')).one(), 1)
        if n in (8, 16):
          counts.append(index.call_count)
    self.assertEqual(counts, [0, 0])

  def test_constructor_still_resolves(self):
    module = curry.compile('data Box = Box Int\nvalue = Box 7')
    value = curry.eval(module.value).one()
    self.assertEqual(curry.show(value), 'Box 7')


class TestModuleRegistry(cytest.TestCase):
  def test_publication_work_and_temporary_bytes(self):
    # Isolate accounting from other test processes sharing the temporary root.
    # Cold C++/LLVM jobs are not the interface-cache space measured here.
    curry.reset(jit='off')
    with tempfile.TemporaryDirectory() as directory, \
         mock.patch.object(tempfile, 'tempdir', directory):
      try:
        self._publication_work_and_temporary_bytes(directory)
      finally:
        curry.reset()
        _interfaceview._views.clear()
        gc.collect()

  def _publication_work_and_temporary_bytes(self, directory):
    # A cache hit can bypass the front end and its interface views entirely.
    from curry import cache
    curry.import_('Prelude')
    _interfaceview._views.clear()
    gc.collect()
    def size():
      return sum(path.stat().st_size for path in Path(directory).rglob('*')
                 if path.is_file())
    baseline = size()
    count = 0
    def profile(frame, event, arg):
      nonlocal count
      name = frame.f_code.co_name
      if event == 'c_call' and name == '_private_modules' and getattr(arg, '__name__', '') == 'copy':
        count += len(frame.f_locals['self'].modules)
      elif event == 'return' and name == '_module_scope' and isinstance(arg, dict):
        count += len(arg)
    work, space = [], []
    previous = sys.getprofile()
    with mock.patch.dict(os.environ, SPRITE_CACHE_FILE=''):
      cache.reset()
      try:
        sys.setprofile(profile)
        for n in range(1, 17):
          module = curry.compile('value :: Int\nvalue = 1',
                                 name='Session%02d.A.B.Leaf' % n)
          self.assertEqual(curry.eval(module.value).one(), 1)
          if n in (8, 16):
            work.append(count)
            space.append(size() - baseline)
      finally:
        sys.setprofile(previous)
        cache.reset()
    print('session modules=8,16 registry_entries=%r temporary_bytes=%r' % (work, space))
    self.assertGreater(work[0], 0)
    self.assertLessEqual(work[1], 2 * work[0] + 16)
    # Two interface views of the fixed library, plus at most 128 KiB per
    # constant-size module (sources, products and both interface copies).
    for n, used in zip((8, 16), space):
      self.assertLessEqual(used, 8 * 1024**2 + n * 128 * 1024)
    self.assertLessEqual(space[1] - space[0], 8 * 128 * 1024)

  def test_failed_publication_stays_private(self):
    from curry.interpreter.import_ import load
    interp = cytest.raw.interp()
    curry.import_('Prelude')
    with mock.patch.object(load, 'loadSymbols', side_effect=ValueError('load failed')):
      with self.assertRaisesRegex(ValueError, '^load failed$'):
        curry.compile('value :: Int\nvalue = 1', name='FailedSession.A.Leaf')
    self.assertNotIn('FailedSession.A.Leaf', interp.modules)
    parent = interp.modules.get('FailedSession.A')
    if parent is not None:
      self.assertNotIn('Leaf', vars(parent))

  def test_eviction_keeps_active_view(self):
    from curry import config
    _interfaceview._views.clear()
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      product = root / '.curry' / config.intermediate_subdir() / 'Fixture.fint'
      product.parent.mkdir(parents=True)
      product.write_text('first', encoding='ascii')
      original = config.installed_path
      def installed(*parts):
        return str(root) if parts == ('curry', 'lib') else original(*parts)
      with mock.patch.object(config, 'syslibs', return_value=['Fixture']), \
           mock.patch.object(config, 'installed_path', installed):
        with _interfaceview.interface_view('.curry') as first:
          for n in range(4):
            product.write_text('version%d' % n, encoding='ascii')
            with _interfaceview.interface_view('.curry') as current:
              self.assertEqual((Path(current) / 'Fixture.fint').read_text(), 'version%d' % n)
          self.assertEqual((Path(first) / 'Fixture.fint').read_text(), 'first')
        self.assertFalse(Path(first).exists())


class _CountedRegistry(UserDict):
  def __init__(self, data):
    self.work = 0
    super().__init__(data)
    self.work = 0

  def __getitem__(self, key):
    self.work += 1
    return super().__getitem__(key)

  def __delitem__(self, key):
    self.work += 1
    return super().__delitem__(key)

  def __iter__(self):
    for key in self.data:
      self.work += 1
      yield key


class TestStreamRegistry(cytest.TestCase):
  def test_close_visits_only_own_command_tokens(self):
    from curry.backends.cxx import curryrtbindings as rt
    counts = []
    for n in (24, 48):
      streams = _CountedRegistry({i: io.StringIO('x') for i in range(3, n + 3)})
      processes = set()
      owners = {}
      for first in range(3, n + 3, 3):
        process = mock.Mock()
        process._command_tokens = tuple(range(first, first + 3))
        processes.add(process)
        owners.update((token, process) for token in process._command_tokens)
      owners = _CountedRegistry(owners)
      pending = set()
      handles = list(streams.data.values())
      with mock.patch.object(rt, '_command_streams', streams), \
           mock.patch.object(rt, '_command_owners', owners), \
           mock.patch.object(rt, '_command_processes', processes), \
           mock.patch.object(rt, '_command_pending', pending), \
           mock.patch.object(rt, '_reap_commands'), \
           mock.patch.object(rt, '_close_command_stream', side_effect=lambda p, s: s.close()):
        for token in range(3, n + 3):
          self.assertEqual(rt._standard_stream(token, 'prim_hClose', '', 0), '')
        counts.append(streams.work + owners.work)
        self.assertFalse(streams)
        self.assertFalse(owners)
        self.assertEqual(pending, processes)
        self.assertTrue(all(stream.closed for stream in handles))
        self.assertEqual(rt._standard_stream(3, 'release', '', 0), '')
    print('close handles=24,48 registry_work=%r' % counts)
    self.assertEqual(counts[1], 2 * counts[0])
    self.assertLessEqual(counts[1], 12 * 48)

  def test_reads_and_waits_use_direct_lookup(self):
    from curry.backends.cxx import curryrtbindings as rt
    counts = []
    for n in (16, 32):
      streams = _CountedRegistry({i: io.StringIO('x') for i in range(3, n + 3)})
      with mock.patch.object(rt, '_command_streams', streams), \
           mock.patch.object(rt, '_command_owners', {}), \
           mock.patch.object(rt, '_stream_lookahead', defaultdict(lambda: None)), \
           mock.patch.object(rt, '_stream_recovered', defaultdict(lambda: None)):
        for token in range(3, n + 3):
          self.assertEqual(rt._standard_stream(token, 'prim_hIsReadable', '', 0), '1')
          self.assertEqual(rt._standard_stream(token, 'prim_hGetChar', '', 0), 'x')
        self.assertEqual(rt._standard_stream(0, 'waits',
            ','.join(map(str, range(3, n + 3))), 0), '0')
        counts.append(streams.work)
        streams.data[3].close()
        with self.assertRaisesRegex(ValueError, '^stream does not exist \\(closed handle\\)$'):
          rt._standard_stream(3, 'prim_hGetChar', '', 0)
        with self.assertRaises(KeyError) as error:
          rt._standard_stream(-1, 'prim_hGetChar', '', 0)
        self.assertEqual(error.exception.args, (-1,))
    print('read/wait handles=16,32 registry_work=%r' % counts)
    self.assertEqual(counts, [48, 96])
    with mock.patch.object(sys, 'stdin', io.StringIO('new')) as stream:
      self.assertIs(rt._lookup_stream(0), stream)


if __name__ == '__main__':
  import unittest
  unittest.main()
