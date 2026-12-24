'''Scaling regressions for loaded interfaces and image resolution.'''
import cytest # from ./lib; must be first
import curry
from curry import cache, config, icurry
from curry.backends.cxx import image
from curry.toolchain import _findcurry, _interfaceview
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import hashlib
import os
import sys
import tempfile


class TestFixToola(cytest.TestCase):
  def setUp(self):
    # Always exercise translation, including on a warm runner cache.
    env = mock.patch.dict(os.environ, SPRITE_CACHE_FILE='')
    env.start()
    cache.reset()
    self.addCleanup(cache.reset)
    self.addCleanup(env.stop)

  def test_interface_reproducer(self):
    counts = []
    count = 0
    def profile(frame, event, arg):
      nonlocal count
      if event == 'call' and frame.f_code.co_name == 'write_bytes':
        parent = frame.f_back
        if parent.f_code.co_name == '_view' and parent.f_locals.get('name', '').startswith('Views'):
          count += len(frame.f_locals['data'])
    for n in (1024, 2048, 4096):
      curry.reset(interpret='new')
      count = 0
      modules = []
      sys.setprofile(profile)
      try:
        for k in range(n // 128):
          source = '\n'.join(f'f{j} :: Int\nf{j} = {j}' for j in range(128))
          modules.append(curry.compile(source, name=f'Views{n}M{k}'))
      finally:
        sys.setprofile(None)
      counts.append(count)
      # The final module has not yet been needed by a subsequent view.
      expected = sum(len(data) for module in modules[:-1]
          for suffix, data in _findcurry.loaded_generation(
              module.__name__, cytest.raw.interp()).texts.items()
          if suffix in ('.fint', '.icurry') and data is not None)
      self.assertEqual(count, expected)
      for module in modules:
        self.assertEqual(curry.eval(module.f0).one(), 0)
        self.assertEqual(curry.eval(module.f127).one(), 127)
      print(n, 'interface_bytes_written', count, flush=True)
    print('counts', counts, flush=True)
    self.assertGreater(counts[0], 0)
    for small, large in zip(counts, counts[1:]):
      self.assertLess(large, 2.3 * small)

  def test_interface_sources_and_nested_products(self):
    # Exercise the external translator's source view and both interface
    # locations without depending on an optional external translator.
    for size in (4, 8):
      with self.subTest(size=size), tempfile.TemporaryDirectory() as directory:
        _interfaceview._views.clear()
        generations = {}
        interp = SimpleNamespace(modules={})
        written = []
        write_bytes = Path.write_bytes
        def write(path, data):
          if 'sprite-interfaces-' in str(path):
            written.append(len(data))
          return write_bytes(path, data)
        outdir = Path('.curry', config.frontend_subdir())
        previous = []
        with _findcurry.resolving(interp), \
             mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
             mock.patch.object(config, 'syslibs', return_value=[]), \
             mock.patch.object(Path, 'write_bytes', write):
          for index in range(size):
            name = 'ViewSource%d' % index
            data = ('module %s where\n' % name).encode('ascii')
            source = Path(directory, name + '.curry')
            source.write_bytes(data)
            generations[name] = SimpleNamespace(source=str(source),
                source_info=SimpleNamespace(digest=hashlib.sha256(data).hexdigest()),
                texts={'.fint': b'interface', '.icurry': b'declarations'})
            interp.modules[name] = None
            with _interfaceview.interface_view(outdir, sources=True) as library, \
                 _interfaceview.loaded_interface_view(outdir, [], sources=True) as loaded:
              self.assertEqual(library, loaded)
              root = Path(library)
              self.assertEqual((root / (name + '.curry')).read_bytes(), data)
              self.assertEqual((root / (name + '.curry')).stat().st_mtime, 0)
              for suffix, text in generations[name].texts.items():
                self.assertEqual((root / (name + suffix)).read_bytes(), text)
                self.assertEqual((root / outdir / (name + suffix)).read_bytes(), text)
              previous.append(root)
          self.assertEqual(len(written), 3 * size)
          self.assertFalse((previous[0] / (name + '.fint')).exists())
          source.write_bytes(b'changed')
          message = ('the source of module %s changed since it was loaded; '
                     'reset the interpreter and import again' % name)
          with self.assertRaises(ValueError) as error:
            with _interfaceview.interface_view(outdir, sources=True):
              pass
          self.assertEqual(str(error.exception), message)

  def test_resolver_reproducer(self):
    counts = []
    totals = []
    count = 0
    total = 0
    def profile(frame, event, arg):
      nonlocal count, total
      if event == 'call' and frame.f_code.co_name == 'name':
        parent = frame.f_back
        if parent.f_code is image.Resolver.__init__.__code__:
          total += 1
          if parent.f_locals.get('fullname', '').startswith('Resolver'):
            count += 1
    for n in (1024, 2048, 4096):
      curry.reset(interpret='new')
      count = 0
      total = 0
      modules = []
      sys.setprofile(profile)
      try:
        for k in range(n // 128):
          source = '\n'.join(f'f{j} :: Int\nf{j} = {j}' for j in range(128))
          modules.append(curry.compile(source, name=f'Resolver{n}M{k}'))
      finally:
        sys.setprofile(None)
      counts.append(count)
      totals.append(total)
      for module in modules:
        self.assertEqual(curry.eval(module.f0).one(), 0)
        self.assertEqual(curry.eval(module.f127).one(), 127)
      print(n, 'resolver_symbol_visits', count, flush=True)
    print('counts', counts, flush=True)
    print('all resolver symbol visits', totals, flush=True)
    self.assertEqual(counts, [0, 0, 0])
    self.assertGreater(totals[0], 0)
    for small, large in zip(totals, totals[1:]):
      self.assertLessEqual(large, 2.1 * small)

  def test_resolver_dependency_closure(self):
    for size in (4, 8):
      with self.subTest(size=size):
        lookups = []
        visits = []
        class Registry(dict):
          def get(self, name, default=None):
            lookups.append(name)
            return super().get(name, default)
          def copy(self):
            raise AssertionError('resolver copied unrelated registry entries')
        class Symbols(dict):
          def items(self):
            for name, symbol in super().items():
              visits.append(symbol.icurry.fullname)
              yield name, symbol
        modules = Registry()
        for index in range(size):
          name = 'Dep%d' % index
          # A cycle and overlapping paths ensure that the closure memo
          # bounds both registry lookups and symbol enumeration.
          imports = ['Dep%d' % ((index + 1) % size),
                     'Dep%d' % ((index + 2) % size)]
          ctor = icurry.IConstructor(name + '.Ctor', 0)
          raw = icurry.IModule(name, imports,
              [icurry.IDataType(name + '.Type', [ctor])], [])
          symbol = SimpleNamespace(icurry=ctor, name='Ctor',
                                   info=SimpleNamespace(tag=7))
          modules[name] = SimpleNamespace(icurry=raw,
              symbols=Symbols(Ctor=symbol, Alias=symbol))
        # Text imports may differ from the retained generation's imports.
        raw._loaded_generation = SimpleNamespace(
            imports=tuple((name, None) for name in raw.imports))
        raw.imports = ('Unrelated',)
        modules['Unrelated'] = SimpleNamespace(icurry=icurry.IModule(
            'Unrelated', [], [], []), symbols=Symbols(Bad=symbol))
        modules['Package'] = SimpleNamespace(icurry=icurry.IPackage('Package'))
        ctor = icurry.IConstructor('Local.Here', 0)
        local = icurry.IModule('Local', ['Dep0', 'Package', 'Missing'],
            [icurry.IDataType('Local.Type', [ctor])], [])
        with mock.patch.object(image, 'getHandle', lambda value: value):
          resolver = image.Resolver(SimpleNamespace(modules=modules), local)
        self.assertEqual(len(lookups), size + 2)
        self.assertEqual(len(visits), 2 * size)
        self.assertEqual(set(resolver.inputs), {'Dep%d' % i for i in range(size)})
        for index in range(size):
          name = 'Dep%d' % index
          self.assertIs(resolver.inputs[name], modules[name].icurry)
          self.assertEqual(resolver.symbol(name + '.Alias'), ('R', name, 'Ctor'))
          self.assertEqual(resolver.tag(name + '.Alias'), 7)
          self.assertEqual(resolver.datatype(name + '.Ctor'), ('T', name, 'Ctor'))
        self.assertEqual(resolver.symbol('Local.Here'), ('R', 'Local', 'Here'))
        self.assertEqual(resolver.tag('Local.Here'), 0)
        with self.assertRaises(KeyError) as error:
          resolver.symbol('Missing.symbol')
        self.assertEqual(str(error.exception), "'Missing.symbol'")
