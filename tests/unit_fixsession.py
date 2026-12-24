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


class TestConstructorPackages(cytest.TestCase):
  def test_symbol_map_package_work_and_order(self):
    from curry import objects
    from curry.objects.handle import Handle
    from curry.typecheck import builder
    import types
    interp = cytest.raw.interp()
    counts, pops = [], []
    for depth in (64, 128):
      registry = {}
      parent = None
      # Synthetic namespaces isolate this walk from front-end/path limits.
      for k in range(depth):
        package = types.ModuleType.__new__(objects.CurryPackage)
        types.ModuleType.__init__(package, 'Package%d' % k)
        registry[package.__name__] = package
        if parent is not None:
          parent.child = package
        parent = package
      shared_info, other_info = object(), object()
      first = types.SimpleNamespace(info=shared_info)
      second = types.SimpleNamespace(info=shared_info)
      other = types.SimpleNamespace(info=other_info)
      for name, symbols in [('Second', {'second': second}),
                            ('First', {'first': first, 'other': other})]:
        module = types.ModuleType.__new__(objects.CurryModule)
        types.ModuleType.__init__(module, name)
        setattr(module, '.symbols', symbols)
        registry[name] = module
        setattr(parent, name, module)
      # Package attributes visit First/Second; registry roots end Second/First.
      # Skipping duplicate modules in forward order would choose Second.
      token = interp._module_view.set(registry)
      visits = 0
      popped = 0
      original = Handle.itervalues
      def children(handle):
        nonlocal visits
        for child in original(handle):
          visits += 1
          yield child
      def profile(frame, event, arg):
        nonlocal popped
        if (event == 'c_call' and frame.f_code.co_name == 'symbol_map'
            and getattr(arg, '__name__', '') == 'pop'):
          popped += 1
      try:
        interp.__dict__.pop('_info_symbols', None)
        # Reference master's first-insertion/last-value dictionary order.
        expected = {}
        for module in registry.values():
          for mod in Handle(module).itermodules():
            for symbol in getattr(mod, '.symbols').values():
              expected[id(symbol.info)] = symbol
        previous = sys.getprofile()
        try:
          sys.setprofile(profile)
          with mock.patch.object(Handle, 'itervalues', children):
            actual = builder.symbol_map(interp)
        finally:
          sys.setprofile(previous)
        self.assertEqual(list(actual.items()), list(expected.items()))
        for key, symbol in expected.items():
          self.assertIs(actual[key], symbol)
        counts.append(visits)
        pops.append(popped)
      finally:
        interp._module_view.reset(token)
        interp.__dict__.pop('_info_symbols', None)
    print('constructor packages=64,128 child_visits=%r stack_pops=%r' % (counts, pops))
    self.assertLessEqual(counts[1], 2 * counts[0] + 4)
    self.assertLessEqual(counts[1], 4 * 128)
    self.assertGreater(pops[0], 0)
    self.assertLessEqual(pops[1], 2 * pops[0] + 4)
    self.assertLessEqual(pops[1], 8 * 128)

  def test_symbol_map_deep_packages(self):
    from curry import objects
    from curry.typecheck import builder
    import types
    interp = cytest.raw.interp()
    parent = root = types.ModuleType.__new__(objects.CurryPackage)
    types.ModuleType.__init__(root, 'Root')
    for _ in range(1100):
      child = types.ModuleType.__new__(objects.CurryPackage)
      types.ModuleType.__init__(child, 'Child')
      parent.child = child
      parent = child
    module = types.ModuleType.__new__(objects.CurryModule)
    types.ModuleType.__init__(module, 'Leaf')
    symbol = types.SimpleNamespace(info=object())
    setattr(module, '.symbols', {'C': symbol})
    parent.leaf = module
    token = interp._module_view.set({'Root': root})
    try:
      interp.__dict__.pop('_info_symbols', None)
      self.assertIs(builder.symbol_map(interp)[id(symbol.info)], symbol)
    finally:
      interp._module_view.reset(token)
      interp.__dict__.pop('_info_symbols', None)


class TestModuleRegistry(cytest.TestCase):
  def test_bootstrap_uses_loaded_generation_imports(self):
    from curry import icurry as I
    from curry.backends.cxx.toolchain import ICurry2Cpp
    interp = cytest.raw.interp()
    interp._import_(I.IModule('SessionDependency', [], [
        I.IDataType('SessionDependency.T', [
            I.IConstructor('SessionDependency.C', 0)])], []))
    function = I.IFunction('SessionLoaded.f', 0,
        body=I.IBody(I.IReturn(I.ICCall('SessionDependency.C', []))))
    interp._import_(I.IModule('SessionLoaded', ['SessionDependency'], [], [function]))
    replacement = I.IModule('SessionLoaded', [], [], [])
    _, _, text = ICurry2Cpp(interp)._bootstrap(
        'SessionLoaded.icy', [], replacement, interp._session, {})
    self.assertIn('SessionDependency', text)
    # Master's full snapshot emits this exact loaded generation.
    with mock.patch.object(interp, '_module_scope', side_effect=lambda _: interp.modules.copy()):
      _, _, expected = ICurry2Cpp(interp)._bootstrap(
          'SessionLoaded.icy', [], replacement, interp._session, {})
    self.assertEqual(text, expected)

  def test_bootstrap_native_lookup_work(self):
    from curry import icurry as I
    from curry.backends.cxx import curryrtbindings as rt, image
    from curry.backends.cxx.toolchain import ICurry2Cpp
    from curry.objects.handle import getHandle
    class Header(dict):
      pass
    interp = cytest.raw.interp()
    compiler = ICurry2Cpp(interp)
    copied, counts, lookups = 0, [], []
    original = rt.Module.getall
    def getall(*args):
      nonlocal copied
      result = original(*args)
      copied += len(result)
      return result
    # Isolate validation from generation: native ownership is real, but the
    # emitted source is irrelevant to counting registry entries inspected.
    with mock.patch.object(rt.Module, 'getall', getall), \
         mock.patch.object(rt.Module, 'find', wraps=rt.Module.find) as find, \
         mock.patch.object(rt, 'load_image', return_value=None), \
         mock.patch.object(compiler, '_generate', return_value=('', '', '')):
      for n in range(1, 33):
        raw = I.IModule('SessionNative%d' % n, [], [], [])
        interp._import_(raw)
        compiler._bootstrap(raw.fullname + '.icy', [], raw, interp._session, {})
        header = Header(name=raw.fullname)
        header.session = interp._session
        header.inputs = {raw.fullname: raw}
        owner, _ = image._bind(interp, 'unused.img', header)
        self.assertIs(owner, getHandle(interp.modules[raw.fullname]).backend_handle)
        if n in (16, 32):
          counts.append(copied)
          lookups.append(find.call_count)
    print('native bootstrap modules=16,32 copied_entries=%r lookups=%r' % (counts, lookups))
    self.assertEqual(counts, [0, 0])
    self.assertEqual(lookups, [32, 64])

  def test_scope_does_not_build_missing_prefixes(self):
    from curry import icurry as I
    from curry.utility import curryname
    interp = cytest.raw.interp()
    counts = []
    original = curryname.prefixes
    for depth in (256, 512):
      characters = 0
      def prefixes(*args, **kwds):
        nonlocal characters
        for prefix in original(*args, **kwds):
          characters += len(prefix)
          yield prefix
      raw = I.IModule('.'.join(['MissingNamespace'] * depth), [], [], [])
      with mock.patch.object(curryname, 'prefixes', prefixes):
        self.assertEqual(interp._module_scope(raw), {})
      counts.append(characters)
    print('missing namespace depth=256,512 prefix_characters=%r' % counts)
    self.assertEqual(counts, [0, 0])

  def test_loaded_namespace_work(self):
    from curry import icurry as I, objects
    from curry.utility import curryname
    import types
    interp = cytest.raw.interp()
    counts, characters = [], []
    for depth in (256, 512):
      registry, parent = {}, None
      for level in range(1, depth + 1):
        name = '.'.join(['P'] * level)
        package = types.ModuleType.__new__(objects.CurryPackage, name)
        types.ModuleType.__init__(package, name)
        setattr(package, '.icurry', I.IPackage(name))
        registry[name] = package
        if parent is not None:
          parent.P = package
        parent = package
      registry = _CountedRegistry(registry)
      raw = I.IModule(name + '.Leaf', [], [], [])
      constructed = 0
      original = curryname.prefixes
      def prefixes(*args):
        nonlocal constructed
        for prefix in original(*args):
          constructed += len(prefix)
          yield prefix
      token = interp._module_view.set(registry)
      try:
        with mock.patch.object(curryname, 'prefixes', prefixes):
          captured = interp._module_scope(raw)
          module, local = interp._qualified_name(name + '.C')
          self.assertIs(module, parent)
          self.assertEqual(local, 'C')
        self.assertEqual(len(captured), depth)
        counts.append(registry.work)
        characters.append(constructed)
      finally:
        interp._module_view.reset(token)
    print('loaded namespace depth=256,512 lookups=%r prefix_characters=%r' %
          (counts, characters))
    self.assertEqual(characters, [0, 0])
    self.assertLessEqual(counts[1], 2 * counts[0] + 2)
    self.assertLessEqual(counts[1], 4 * 512)

  def test_scope_visits_shared_cycles_once(self):
    from curry import icurry as I
    interp = cytest.raw.interp()
    counts = []
    for n in (32, 64):
      registry = _CountedRegistry({
          'Dependency%d' % k: I.IModule('Dependency%d' % k,
              ['Dependency%d' % ((k + 1) % n), 'Dependency0'], [], [])
          for k in range(n)})
      old = I.IModule('ScopeRoot', ['Dependency0'], [], [])
      registry.data['ScopeRoot'] = old
      incoming = I.IModule('ScopeRoot', ['Dependency1'], [], [])
      token = interp._module_view.set(registry)
      try:
        captured = interp._module_scope(incoming)
        counts.append(registry.work)
        self.assertEqual(set(captured), set(registry.data))
        # The closure is rebuilt on each call, including an existing root's
        # changed imports; there is no retained dependency cache.
        registry.data['Extra'] = I.IModule('Extra', [], [], [])
        old.imports += ('Extra',)
        self.assertIn('Extra', interp._module_scope(incoming))
      finally:
        interp._module_view.reset(token)
    print('cyclic dependency modules=32,64 registry_work=%r' % counts)
    self.assertLessEqual(counts[1], 2 * counts[0] + 2)
    self.assertLessEqual(counts[1], 5 * 64)

  def test_prepare_parent_directory_work(self):
    from curry import icurry as I
    from curry.interpreter.import_ import ImportEx
    interp = cytest.raw.interp()
    importer = ImportEx(interp, interp.path)
    counts = []
    for depth in (32, 64):
      raw = I.IModule('.'.join(['Namespace'] * depth), [], [], [])
      with mock.patch.object(importer, '_finish_package') as finish, \
           mock.patch('os.path.dirname', wraps=os.path.dirname) as dirname:
        importer._prepare_module(raw, interp._session)
        counts.append(dirname.call_count)
        self.assertEqual(finish.call_count, depth - 1)
        self.assertTrue(all(call.args[0].filename == '' for call in finish.call_args_list))
    print('prepare namespace depth=32,64 dirname_calls=%r' % counts)
    self.assertLessEqual(counts[1], 2 * counts[0] + 1)
    self.assertLessEqual(counts[1], 64)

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

  def __setitem__(self, key, value):
    self.work += 1
    return super().__setitem__(key, value)

  def __delitem__(self, key):
    self.work += 1
    return super().__delitem__(key)

  def __iter__(self):
    for key in self.data:
      self.work += 1
      yield key


class TestStreamRegistry(cytest.TestCase):
  def test_launch_records_allocated_tokens(self):
    from curry.backends.cxx import curryrtbindings as rt
    from contextlib import ExitStack
    # Re-enter at the exact publication boundary. This forces the same
    # interleaving as a concurrent launch, without relying on a scheduler.
    later = []
    class Process:
      def __init__(self, first=False):
        self.first = first
        self.stdin, self.stdout, self.stderr = (io.StringIO() for _ in range(3))
      def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if name == '_command_tokens' and self.first:
          later.extend(map(int, rt._standard_stream(0, 'exec', 'second', 0).split()))
    first, second = Process(True), Process()
    with ExitStack() as stack:
      for name, value in (('_command_streams', {}), ('_command_owners', {}),
                          ('_command_processes', set()), ('_command_pending', set()),
                          ('_next_command_stream', 3)):
        stack.enter_context(mock.patch.object(rt, name, value))
      stack.enter_context(mock.patch.object(rt, '_reap_commands'))
      stack.enter_context(mock.patch('subprocess.Popen', side_effect=[first, second]))
      # Mock the platform launch adapters as well; this test starts no child.
      if sys.platform == 'win32':
        stack.enter_context(mock.patch('curry.utility.windowsjob.WindowsJob'))
        dll = stack.enter_context(mock.patch('ctypes.WinDLL'))
        dll.return_value.NtResumeProcess.return_value = 0
        first._handle = second._handle = 1
      tokens = list(map(int, rt._standard_stream(0, 'exec', 'first', 0).split()))
      self.assertEqual(first._command_tokens, tuple(tokens))
      self.assertEqual(second._command_tokens, tuple(later))
      rt._retire_command(tokens[0])
      self.assertNotIn(first, rt._command_pending)
      self.assertIs(rt._command_owners[tokens[1]], first)
    counts = []
    for n in (8, 16):
      streams, owners = _CountedRegistry({}), _CountedRegistry({})
      processes = [Process() for _ in range(n)]
      with ExitStack() as stack:
        for name, value in (('_command_streams', streams), ('_command_owners', owners),
                            ('_command_processes', set()), ('_command_pending', set()),
                            ('_next_command_stream', 3)):
          stack.enter_context(mock.patch.object(rt, name, value))
        stack.enter_context(mock.patch.object(rt, '_reap_commands'))
        stack.enter_context(mock.patch('subprocess.Popen', side_effect=processes))
        if sys.platform == 'win32':
          stack.enter_context(mock.patch('curry.utility.windowsjob.WindowsJob'))
          dll = stack.enter_context(mock.patch('ctypes.WinDLL'))
          dll.return_value.NtResumeProcess.return_value = 0
          for process in processes:
            process._handle = 1
        for process in processes:
          tokens = tuple(map(int, rt._standard_stream(0, 'exec', 'command', 0).split()))
          self.assertEqual(process._command_tokens, tokens)
          self.assertEqual(len(tokens), 3)
        counts.append(streams.work + owners.work)
    print('launch commands=8,16 registry_writes=%r' % counts)
    self.assertEqual(counts, [48, 96])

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
