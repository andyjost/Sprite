'''Scaling regressions for loaded interfaces and image resolution.'''
import cytest # from ./lib; must be first
import curry
from curry import cache, config, icurry
from curry.backends.cxx import bytecode, image
from curry.toolchain import _findcurry, _interfaceview
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest import mock
import hashlib
import errno
import os
import stat
import sys
import tempfile
import unittest


@contextmanager
def _view_installation(*syslibs, library=None):
  # The bundled containers are looked up independently of syslibs. Give
  # them a private root so only the fixture's products enter the counts.
  installed_path = config.installed_path
  with tempfile.TemporaryDirectory() as directory:
    containers = Path(directory, 'curry', 'containers', 'src')
    containers.mkdir(parents=True)
    def installed(*parts):
      if parts == ('curry', 'containers', 'src'):
        return str(containers)
      if library is not None and parts == ('curry', 'lib'):
        return str(library)
      return installed_path(*parts)
    with mock.patch.object(config, 'syslibs', return_value=list(syslibs)), \
         mock.patch.object(config, 'installed_path', installed):
      yield


class TestFixToola(cytest.TestCase):
  def setUp(self):
    # Always exercise translation, including on a warm runner cache.
    env = mock.patch.dict(os.environ, SPRITE_CACHE_FILE='')
    env.start()
    cache.reset()
    self.addCleanup(cache.reset)
    self.addCleanup(env.stop)

  def test_a_link_exhaustion(self):
    # Model the documented per-file link limit without needing Windows or
    # a special filesystem. Keep A fixed while B changes on every pair.
    _interfaceview._views.clear()
    generations = {}
    interp = SimpleNamespace(modules={'A': None, 'B': None})
    link = os.link
    def limited(source, target):
      if Path(source).stat().st_nlink >= 1024:
        raise OSError(errno.EMLINK, 'simulated hard-link limit')
      link(source, target)
    generations['A'] = SimpleNamespace(texts={'.fint': b'A', '.icurry': b'A'})
    generations['Library'] = SimpleNamespace(texts={'.fint': b'library'})
    completed = 0
    try:
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation('Library'), \
           mock.patch.object(os, 'link', limited):
        for number in range(257):
          generations['B'] = SimpleNamespace(texts={
              '.fint': str(number).encode('ascii'), '.icurry': b'B'})
          with _interfaceview.interface_view('.curry/frontend') as library, \
               _interfaceview.loaded_interface_view('.curry/frontend', []) as loaded:
            for root in (library, loaded):
              self.assertEqual((Path(root) / 'A.fint').read_bytes(), b'A')
              self.assertEqual((Path(root) / 'B.fint').read_bytes(),
                               str(number).encode('ascii'))
          completed += 1
    finally:
      print('F2 completed view pairs', completed, flush=True)

  def test_a_links_unsupported(self):
    _interfaceview._views.clear()
    generation = SimpleNamespace(texts={'.fint': b'interface'})
    interp = SimpleNamespace(modules={'Unsupported': None})
    with _findcurry.resolving(interp), \
         mock.patch.object(_findcurry, 'loaded_generation', {'Unsupported': generation}.get), \
         _view_installation(), \
         mock.patch.object(os, 'link', side_effect=OSError(errno.EPERM, 'links unsupported')):
      with _interfaceview.interface_view('.curry/frontend') as library:
        self.assertEqual((Path(library) / 'Unsupported.fint').read_bytes(), b'interface')
        self.assertEqual((Path(library) / '.curry/frontend/Unsupported.fint').read_bytes(),
                         b'interface')

  def test_a_cross_drive_view_work(self):
    for size in (8, 16):
      with self.subTest(size=size), tempfile.TemporaryDirectory() as directory:
        _interfaceview._views.clear()
        products = Path(directory, '.curry', config.intermediate_subdir())
        products.mkdir(parents=True)
        interp = SimpleNamespace(modules={'Drive%d' % n: None for n in range(size)})
        for name in interp.modules:
          (products / (name + '.fint')).write_bytes(name.encode('ascii'))
        with _findcurry.resolving(interp), _view_installation(library=directory), \
             mock.patch.object(os.path, 'relpath', side_effect=ValueError('different drives')), \
             mock.patch.object(_interfaceview, '_path_key', wraps=_interfaceview._path_key) as keys, \
             mock.patch.object(_interfaceview.shutil, 'copy2', wraps=_interfaceview.shutil.copy2) as copies:
          with _interfaceview.interface_view('out') as library:
            for name in interp.modules:
              for root in (Path(library), Path(library, 'out')):
                self.assertEqual((root / (name + '.fint')).read_bytes(), name.encode('ascii'))
          interp.modules.clear()
          with _interfaceview.interface_view('out') as empty:
            self.assertEqual(list(Path(empty).iterdir()), [])
        self.assertEqual(keys.call_count, 6 * size) # conflict, record, removal for both paths
        self.assertEqual(copies.call_count, 2 * size)
        for call in copies.call_args_list:
          self.assertIsInstance(call.args[1], str)
    path = PureWindowsPath('D:/out/M.fint')
    self.assertEqual(_interfaceview._path_key(path, PureWindowsPath('C:/view')),
                     (str(path), str(path).casefold()))

  def test_a_deep_view_path_work(self):
    root = Path('/view')
    parents = type(root.parents)
    get_parent = parents.__getitem__
    normpath = os.path.normpath
    for depth in (128, 256):
      with self.subTest(depth=depth):
        path = root.joinpath(*(['a'] * (depth - 1)), 'M.fint')
        expected = ('a' + os.sep) * (depth - 1) + 'M.fint'
        work = 0
        def parent(paths, index):
          nonlocal work
          ancestor = get_parent(paths, index)
          # Each ancestor copies its entire prefix, not just one component.
          work += len(ancestor.parts) - bool(ancestor.anchor)
          return ancestor
        def normalize(value):
          nonlocal work
          work += len(os.fspath(value))
          return normpath(value)
        with mock.patch.object(parents, '__getitem__', parent), \
             mock.patch.object(os.path, 'normpath', normalize):
          key = _interfaceview._path_key(path, root)
        self.assertEqual(key, (expected, expected.casefold()))
        self.assertLessEqual(len(expected), work)
        self.assertLessEqual(work, 2 * len(expected))

  @unittest.expectedFailure # F1: no registry delta or source-validation decision.
  def test_b_interface_metadata_growth(self):
    counts = []
    class Registry(dict):
      visits = 0
      def copy(self):
        self.visits += len(self)
        return super().copy()
    for size in (64, 128):
      _interfaceview._views.clear()
      generations = {}
      interp = SimpleNamespace(modules=Registry())
      hashed = 0
      operations = 0
      sha256 = hashlib.sha256
      link = os.link
      def digest(data):
        nonlocal hashed
        hashed += len(data)
        return sha256(data)
      def linked(source, target):
        nonlocal operations
        operations += 1
        return link(source, target)
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation(), \
           mock.patch.object(hashlib, 'sha256', digest), \
           mock.patch.object(os, 'link', linked):
        for number in range(size):
          name = 'Growth%d' % number
          generations[name] = SimpleNamespace(
              texts={'.fint': b'f' * 32, '.icurry': b'i' * 32})
          interp.modules[name] = None
          with _interfaceview.interface_view('.curry/frontend') as library, \
               _interfaceview.loaded_interface_view('.curry/frontend', []) as loaded:
            self.assertEqual((Path(library) / (name + '.fint')).read_bytes(), b'f' * 32)
            self.assertEqual((Path(loaded) / (name + '.icurry')).read_bytes(), b'i' * 32)
      roots = {entry[1] for entry in _interfaceview._views.values()}
      entries = sum(sum(1 for _ in Path(root).rglob('*')) for root in roots)
      rows = sum(len(entry[0]) for entry in _interfaceview._views.values())
      counts.append((hashed, operations, entries, rows, interp.modules.visits))
      print('F1', size, 'hashed, links, retained entries, rows, registry visits', counts[-1], flush=True)
    for small, large in zip(*counts):
      self.assertLessEqual(large, 2.1 * small)

  def test_b_interface_version_retention(self):
    counts = []
    for size in (64, 128):
      _interfaceview._views.clear()
      generations = {}
      interp = SimpleNamespace(modules={'Versioned': None})
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation():
        for number in range(size):
          text = str(number).encode('ascii')
          generations['Versioned'] = SimpleNamespace(texts={'.fint': text, '.icurry': text})
          with _interfaceview.interface_view('.curry/frontend') as library:
            self.assertEqual((Path(library) / 'Versioned.fint').read_bytes(), text)
      counts.append(sum(len(entry[0]) for entry in _interfaceview._views.values()))
      print('F1', size, 'retained product versions', counts[-1], flush=True)
    self.assertEqual(counts, [2, 2])

  def test_a_interface_copy_work(self):
    counts = []
    for size in (64, 128):
      _interfaceview._views.clear()
      generations = {}
      interp = SimpleNamespace(modules={})
      written = 0
      operations = 0
      write_bytes = Path.write_bytes
      copy2 = _interfaceview.shutil.copy2
      mkdir = Path.mkdir
      rename = Path.rename
      unlink = Path.unlink
      def write(path, data):
        nonlocal written
        written += len(data)
        return write_bytes(path, data)
      def copy(source, target):
        nonlocal written
        written += Path(source).stat().st_size
        return copy2(source, target)
      def directory(path, *args, **kwds):
        nonlocal operations
        operations += 1
        return mkdir(path, *args, **kwds)
      def moved(path, target):
        nonlocal operations
        operations += 1
        return rename(path, target)
      def removed(path, *args, **kwds):
        nonlocal operations
        operations += 1
        return unlink(path, *args, **kwds)
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation(), \
           mock.patch.object(os, 'link', side_effect=OSError(errno.EPERM, 'links unsupported')), \
           mock.patch.object(Path, 'write_bytes', write), \
           mock.patch.object(Path, 'mkdir', directory), \
           mock.patch.object(Path, 'rename', moved), \
           mock.patch.object(Path, 'unlink', removed), \
           mock.patch.object(_interfaceview.shutil, 'copy2', copy):
        for number in range(size):
          name = 'Copies%d' % number
          generations[name] = SimpleNamespace(texts={'.fint': b'f' * 32, '.icurry': b'i' * 32})
          interp.modules[name] = None
          with _interfaceview.interface_view('.curry/frontend') as library, \
               _interfaceview.loaded_interface_view('.curry/frontend', []) as loaded:
            for root in (library, loaded):
              self.assertEqual((Path(root) / (name + '.fint')).read_bytes(), b'f' * 32)
              self.assertEqual((Path(root) / '.curry/frontend' / (name + '.icurry')).read_bytes(), b'i' * 32)
      entries = sum(sum(1 for _ in Path(entry[1]).rglob('*'))
                    for entry in _interfaceview._views.values())
      counts.append((written, operations, entries))
      print('F2', size, 'bytes copied, mkdir/rename/unlink calls, retained entries', counts[-1], flush=True)
    self.assertEqual([count[0] for count in counts], [128 * 64, 128 * 128])
    for small, large in zip(*counts):
      self.assertLessEqual(large, 2.1 * small)

  def test_a_active_views_and_retirement(self):
    _interfaceview._views.clear()
    generations = {'Nested.A': SimpleNamespace(texts={'.fint': b'first'})}
    interp = SimpleNamespace(modules={'Nested.A': None})
    with _findcurry.resolving(interp), \
         mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
         _view_installation():
      with _interfaceview.interface_view('.curry/frontend') as first:
        generations['Nested.A'] = SimpleNamespace(texts={'.fint': b'second'})
        with _interfaceview.interface_view('.curry/frontend') as second:
          self.assertNotEqual(first, second)
          self.assertEqual((Path(first) / 'Nested/A.fint').read_bytes(), b'first')
          self.assertEqual((Path(second) / 'Nested/A.fint').read_bytes(), b'second')
        self.assertTrue(Path(first).is_dir())
      self.assertFalse(Path(first).exists())
      # Retirement removes both copies and empty package directories.
      del generations['Nested.A']
      interp.modules.clear()
      with _interfaceview.interface_view('.curry/frontend') as empty:
        self.assertNotEqual(empty, second)
        self.assertFalse(Path(second).exists())
        self.assertEqual(list(Path(empty).rglob('*')), [])
    _interfaceview._views.clear()
    self.assertFalse(Path(empty).exists())

  def test_a_retired_product_work(self):
    counts = []
    for size in (64, 128):
      _interfaceview._views.clear()
      generations = {'Delete.P%d.M' % n: SimpleNamespace(
          texts={'.fint': b'f', '.icurry': b'i'}) for n in range(size)}
      interp = SimpleNamespace(modules=dict.fromkeys(generations))
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation():
        with _interfaceview.interface_view('.curry/frontend'):
          pass
        interp.modules.clear()
        unlinks = 0
        directories = 0
        renames = 0
        unlink, rmdir, rename = Path.unlink, Path.rmdir, Path.rename
        def removed(path, *args, **kwds):
          nonlocal unlinks
          unlinks += 1
          return unlink(path, *args, **kwds)
        def directory(path):
          nonlocal directories
          directories += 1
          return rmdir(path)
        def moved(path, target):
          nonlocal renames
          renames += 1
          return rename(path, target)
        with mock.patch.object(Path, 'unlink', removed), \
             mock.patch.object(Path, 'rmdir', directory), \
             mock.patch.object(Path, 'rename', moved):
          with _interfaceview.interface_view('.curry/frontend') as empty:
            self.assertEqual(list(Path(empty).rglob('*')), [])
      counts.append((unlinks, directories, renames))
      print('F2', size, 'unlink, rmdir, rename calls', counts[-1], flush=True)
    self.assertEqual([count[0] for count in counts], [4 * 64, 4 * 128])
    self.assertEqual([count[2] for count in counts], [1, 1])
    for small, large in zip(*counts):
      self.assertLessEqual(large, 2.1 * small)

  def test_a_alias_write_precedence(self):
    counts = []
    for size in (8, 16):
      _interfaceview._views.clear()
      generations = {}
      for number in range(size):
        generations['ALIAS%d' % number] = SimpleNamespace(texts={'.fint': b'e'})
        generations['Alias%d' % number] = SimpleNamespace(texts={'.fint': b'l'})
      interp = SimpleNamespace(modules=dict.fromkeys(generations))
      paths = _interfaceview._paths
      write_bytes = Path.write_bytes
      writes = 0
      keys = 0
      def folded(library, outdir, name, suffix):
        # Model a case-insensitive filesystem using real ordinary files,
        # so the test also runs on case-sensitive systems.
        return paths(library, outdir, name.casefold(), suffix)
      def write(path, data):
        nonlocal writes
        writes += 1
        return write_bytes(path, data)
      def profile(frame, event, arg):
        nonlocal keys
        if event == 'call' and frame.f_code.co_name == '_path_key':
          keys += 1
      sys.setprofile(profile)
      try:
        with _findcurry.resolving(interp), \
             mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
             _view_installation(), \
             mock.patch.object(_interfaceview, '_paths', folded), \
             mock.patch.object(Path, 'write_bytes', write):
          for phase in ('initial', 'update', 'remove'):
            if phase == 'update':
              for number in range(size):
                generations['ALIAS%d' % number] = SimpleNamespace(texts={'.fint': b'x'})
            elif phase == 'remove':
              for number in range(size):
                del interp.modules['Alias%d' % number]
            with _interfaceview.interface_view('.curry/frontend') as library:
              for number in range(size):
                for root in (Path(library), Path(library) / '.curry/frontend'):
                  self.assertEqual((root / ('alias%d.fint' % number)).read_bytes(),
                                   b'x' if phase == 'remove' else b'l')
      finally:
        sys.setprofile(None)
      counts.append((writes, keys))
      print('F2', size, 'alias pairs: writes, path keys', counts[-1], flush=True)
    self.assertEqual(counts, [(40, 176), (80, 352)])

  def test_a_casefold_collision_work(self):
    counts = []
    for size in (64, 128):
      _interfaceview._views.clear()
      names = ['A' + ''.join('b' if number & (1 << bit) else 'B'
                            for bit in range(7)) for number in range(size)]
      generations = {name: SimpleNamespace(texts={'.fint': name.encode('ascii')})
                     for name in names}
      interp = SimpleNamespace(modules=dict.fromkeys(names))
      paths, path_key = _interfaceview._paths, _interfaceview._path_key
      samefile, stat_path = Path.samefile, Path.stat
      identities = dict(zip(names, range(size)))
      work = [0, 0]
      def distinct(library, outdir, name, suffix):
        # Model distinct files even on a case-insensitive filesystem.
        return paths(library, outdir, 'entry%d' % identities[name], suffix)
      def collision(path, root):
        relative, key = path_key(path, root)
        return relative, str(Path(key).parent / 'abbbbbbb.fint')
      def compared(path, other):
        work[0] += 1
        return samefile(path, other)
      def inspected(path, *args, **kwds):
        work[1] += 1
        return stat_path(path, *args, **kwds)
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation(), \
           mock.patch.object(_interfaceview, '_paths', distinct), \
           mock.patch.object(_interfaceview, '_path_key', collision), \
           mock.patch.object(Path, 'samefile', compared), \
           mock.patch.object(Path, 'stat', inspected):
        with _interfaceview.interface_view('.curry/frontend') as library:
          for name in names:
            for path in distinct(Path(library), Path('.curry/frontend'), name, '.fint'):
              self.assertEqual(path.read_bytes(), name.encode('ascii'))
      counts.append(tuple(work))
      print('F5', size, 'distinct casefold collisions: samefile, stat calls', counts[-1], flush=True)
    self.assertLessEqual(counts[0][0], 4 * 64)
    self.assertLessEqual(counts[1][0], 4 * 128)
    self.assertLessEqual(counts[1][1], 2.1 * counts[0][1])

  def test_a_alias_group_work(self):
    counts = []
    for size in (64, 128):
      _interfaceview._views.clear()
      comparisons = 0
      class Name(str):
        def __gt__(self, other):
          nonlocal comparisons
          comparisons += 1
          return str.__gt__(self, other)
        def __ge__(self, other):
          nonlocal comparisons
          comparisons += 1
          return str.__ge__(self, other)
      names = sorted(Name('A' + ''.join('b' if number & (1 << bit) else 'B'
                                      for bit in range(7))) for number in range(size))
      generations = {name: SimpleNamespace(texts={'.fint': name.encode('ascii')})
                     for name in names}
      interp = SimpleNamespace(modules=dict.fromkeys(names))
      paths = _interfaceview._paths
      samefile, stat_path = Path.samefile, Path.stat
      work = [0, 0]
      def folded(library, outdir, name, suffix):
        return paths(library, outdir, name.casefold(), suffix)
      def compared(path, other):
        work[0] += 1
        return samefile(path, other)
      def inspected(path, *args, **kwds):
        work[1] += 1
        return stat_path(path, *args, **kwds)
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation(), \
           mock.patch.object(_interfaceview, '_paths', folded), \
           mock.patch.object(Path, 'samefile', compared), \
           mock.patch.object(Path, 'stat', inspected):
        for phase in ('initial', 'update', 'remove-last', 'remove-half', 'empty'):
          if phase == 'update':
            generations[names[0]] = SimpleNamespace(texts={'.fint': b'changed'})
          elif phase == 'remove-last':
            del interp.modules[names[-1]]
          elif phase == 'remove-half':
            for name in names[size // 2:-1]:
              del interp.modules[name]
          elif phase == 'empty':
            interp.modules.clear()
          with _interfaceview.interface_view('.curry/frontend') as library:
            for path in folded(Path(library), Path('.curry/frontend'), names[0], '.fint'):
              if interp.modules:
                self.assertEqual(path.read_bytes(), generations[max(interp.modules, key=str)].texts['.fint'])
              else:
                self.assertFalse(path.exists())
            state = next(entry[2] for entry in _interfaceview._views.values()
                         if entry[1] == library)
            # Live writers only: neither heap tombstones nor old inode keys.
            self.assertEqual(len(state.writers), 2 if interp.modules else 0)
            for group in state.writers.values():
              self.assertEqual(len(group.rows), len(interp.modules))
              self.assertEqual(set(group.positions), set(group.rows))
              self.assertEqual(group.rows[0], (max(interp.modules, key=str), '.fint'))
              for index, row in enumerate(group.rows):
                self.assertEqual(group.positions[row], index)
      counts.append((*work, comparisons))
      print('F5', size, 'one alias group: samefile, stat calls, order comparisons', counts[-1], flush=True)
    self.assertEqual([count[0] for count in counts], [0, 0])
    self.assertLessEqual(counts[1][1], 2.1 * counts[0][1])
    self.assertLessEqual(counts[1][2], 2.5 * counts[0][2])
    for size, count in zip((64, 128), counts):
      self.assertLessEqual(count[2], 16 * size * size.bit_length())

  def test_a_alias_mixed_update_work(self):
    counts = []
    # Four names give the review's ABB/ABb/AbB/Abb reproducer. Larger
    # groups pin the work of each mixed update independently of setup.
    for size in (4, 64, 128):
      _interfaceview._views.clear()
      work = [0, 0, 0, 0]
      class Name(str):
        def __gt__(self, other):
          work[2] += 1
          return str.__gt__(self, other)
        def __ge__(self, other):
          work[2] += 1
          return str.__ge__(self, other)
      names = sorted(Name('A' + ''.join('b' if number & (1 << bit) else 'B'
                                      for bit in range((size - 1).bit_length())))
                     for number in range(size))
      generations = {name: SimpleNamespace(texts={'.fint': name.encode('ascii')})
                     for name in names}
      interp = SimpleNamespace(modules=dict.fromkeys(names[1:]))
      paths, path_key = _interfaceview._paths, _interfaceview._path_key
      stat_path, add = Path.stat, _interfaceview._Writers.add
      def folded(library, outdir, name, suffix):
        return paths(library, outdir, name.casefold(), suffix)
      def inspected(path, *args, **kwds):
        work[0] += 1
        return stat_path(path, *args, **kwds)
      def keyed(path, root):
        work[1] += 1
        return path_key(path, root)
      def added(group, row):
        work[3] += 1
        return add(group, row)
      phases = []
      with _findcurry.resolving(interp), \
           mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
           _view_installation(), \
           mock.patch.object(_interfaceview, '_paths', folded), \
           mock.patch.object(_interfaceview, '_path_key', keyed), \
           mock.patch.object(_interfaceview._Writers, 'add', added), \
           mock.patch.object(Path, 'stat', inspected):
        for phase in ('initial', 'mixed', 'remove-winner', 'empty'):
          if phase == 'mixed':
            del interp.modules[names[-2]]
            interp.modules[names[0]] = None
          elif phase == 'remove-winner':
            del interp.modules[names[-1]]
          elif phase == 'empty':
            interp.modules.clear()
          before = work[:]
          with _interfaceview.interface_view('.curry/frontend') as library:
            phases.append(tuple(value - old for value, old in zip(work, before)))
            state = next(entry[2] for entry in _interfaceview._views.values()
                         if entry[1] == library)
            expected = {(str(name), '.fint') for name in interp.modules}
            # subTest keeps all sizes and phases visible on the broken
            # baseline; checking just the maximum misses the mixed phase.
            with self.subTest(size=size, phase=phase):
              for path in folded(Path(library), Path('.curry/frontend'), names[0], '.fint'):
                if expected:
                  self.assertEqual(path.read_bytes(), max(expected)[0].encode('ascii'))
                else:
                  self.assertFalse(path.exists())
              self.assertEqual(set(state.locations), expected)
              self.assertEqual(len(state.writers), 2 if expected else 0)
              for identity, group in state.writers.items():
                self.assertEqual(group.identity, identity)
                self.assertEqual(set(group.rows), expected)
                self.assertEqual(set(group.positions), expected)
                for index, row in enumerate(group.rows):
                  self.assertEqual(group.positions[row], index)
                  self.assertIn(group, state.locations[row].values())
      counts.append(phases)
      print('F6', size, 'initial/mixed/remove-winner/empty: stat, keys, comparisons, adds',
            phases, flush=True)
      with self.subTest(size=size, cost=True):
        for phase in phases[1:3]:
          self.assertLessEqual(phase[0], 24)
          self.assertLessEqual(phase[1], 16)
          self.assertLessEqual(phase[2], 16 * size.bit_length())
          self.assertLessEqual(phase[3], 4)
    for index in (0, 3):
      self.assertLessEqual(counts[2][index][0], 2.1 * counts[1][index][0])
      # Removal order is a set's iteration order; bound the heap work at
      # each size instead of comparing two particular removal orders.
      for size, phases in zip((4, 64, 128), counts):
        self.assertLessEqual(phases[index][2], 16 * size * size.bit_length())

  def test_a_readonly_products(self):
    _interfaceview._views.clear()
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      source = root / '.curry' / config.intermediate_subdir() / 'Readonly.fint'
      source.parent.mkdir(parents=True)
      source.write_bytes(b'old')
      source.chmod(stat.S_IRUSR)
      generations = {}
      interp = SimpleNamespace(modules={'Readonly': None})
      unlink = Path.unlink
      denied = []
      def windows_unlink(path, *args, **kwds):
        if path.is_file() and not path.stat().st_mode & stat.S_IWUSR:
          denied.append(path)
          raise PermissionError('simulated Windows read-only deletion')
        return unlink(path, *args, **kwds)
      try:
        with _findcurry.resolving(interp), \
             mock.patch.object(_findcurry, 'loaded_generation', generations.get), \
             _view_installation('Readonly', library=root), \
             mock.patch.object(Path, 'unlink', windows_unlink):
          with _interfaceview.interface_view('.curry/frontend') as first:
            self.assertEqual((Path(first) / 'Readonly.fint').read_bytes(), b'old')
          generations['Readonly'] = SimpleNamespace(texts={'.fint': b'new'})
          with _interfaceview.interface_view('.curry/frontend') as second:
            for base in (Path(second), Path(second) / '.curry/frontend'):
              self.assertEqual((base / 'Readonly.fint').read_bytes(), b'new')
          self.assertEqual(len(denied), 2)
      finally:
        source.chmod(stat.S_IRUSR | stat.S_IWUSR)

  def test_c_local_constructor_tags(self):
    counts = []
    for size in (64, 128):
      constructors = [icurry.IConstructor('Local.C%d' % n, 0) for n in range(size)]
      branches = [icurry.IConsBranch(ctor.fullname, 0,
          icurry.IBlock([], [], icurry.IExempt())) for ctor in constructors]
      function = icurry.IFunction('Local.f', 1, body=icurry.IBody(icurry.IBlock(
          [icurry.IVarDecl(1)], [icurry.IVarAssign(1, icurry.IVarAccess(0, [0]))],
          icurry.ICaseCons(1, branches))))
      module = icurry.IModule('Local', [],
          [icurry.IDataType('Local.T', constructors)], [function])
      visits = {'refresh': 0, 'tag': 0}
      name = icurry.IConstructor.name.fget
      def counted(ctor):
        parent = sys._getframe(1).f_code.co_name
        if parent in visits:
          visits[parent] += 1
        # Comprehensions in refresh have a frame on older supported Python.
        elif parent == '<setcomp>' and sys._getframe(2).f_code.co_name == 'refresh':
          visits['refresh'] += 1
        return name(ctor)
      with mock.patch.object(icurry.IConstructor, 'name', property(counted)):
        resolver = image.Resolver(SimpleNamespace(modules={}), module)
        code = bytecode.compile_function(function, resolver)
      counts.append(visits.copy())
      print('F3', size, 'constructor name reads', visits, flush=True)
      case = code.code.index(bytecode.OP['CASE_CONS'])
      self.assertEqual(code.code[case + 3], size)
      self.assertEqual(code.code[case + 4:case + 4 + size],
                       list(range(case + 4 + size, case + 4 + 2 * size)))
      self.assertEqual([resolver.tag(ctor.fullname) for ctor in constructors], list(range(size)))
    self.assertEqual([count['tag'] for count in counts], [0, 0])
    self.assertEqual([count['refresh'] for count in counts], [64, 128])

  def test_c_local_tag_refresh_and_errors(self):
    constructors = [icurry.IConstructor('Local.' + name, 0) for name in ('A', 'B')]
    datatype = icurry.IDataType('Local.T', constructors)
    function = icurry.IFunction('Local.f', 0, body=icurry.IExternal('Local.f'))
    module = icurry.IModule('Local', [], [datatype], [function])
    resolver = image.Resolver(SimpleNamespace(modules={}), module)
    resolver.references['Other.Alias'] = ('R', 'Local', 'B')
    resolver.tags['Other.Alias'] = 7
    self.assertEqual(resolver.tag('Other.Alias'), 1)
    self.assertEqual(resolver.symbol('Local.A'), ('R', 'Local', 'A'))
    self.assertEqual(resolver.datatype('Local.B'), ('T', 'Local', 'B'))
    # Existing scans choose the first matching constructor, including a
    # duplicate name in hand-built ICurry, and consult captured tags last.
    duplicate = icurry.IDataType('Local.U', [icurry.IConstructor('Local.B', 0)])
    duplicate.modulename = 'Local'
    module.types['U'] = duplicate
    resolver.refresh()
    self.assertEqual(resolver.tag('Local.B'), 1)
    datatype.constructors.reverse()
    resolver.refresh()
    self.assertEqual(resolver.tag('Other.Alias'), 0)
    module.types.clear()
    resolver.refresh()
    self.assertEqual(resolver.tag('Other.Alias'), 7)
    for missing in ('Local.A', 'Local.f', 'Missing.C'):
      with self.subTest(missing=missing), self.assertRaises(KeyError) as error:
        resolver.tag(missing)
      self.assertEqual(str(error.exception), repr(missing))

  def test_interface_reproducer(self):
    mode = cytest.interpret_mode()
    print('interface reproducer mode', mode, flush=True)
    counts = []
    count = 0
    def profile(frame, event, arg):
      nonlocal count
      if event == 'call' and frame.f_code.co_name == 'write_bytes':
        parent = frame.f_back
        if parent.f_code.co_name == '_view' and parent.f_locals.get('name', '').startswith('Views'):
          count += len(frame.f_locals['data'])
    for n in (1024, 2048, 4096):
      curry.reset()
      self.assertEqual(cytest.interpret_mode(), mode)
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
      # The library and loaded-only views each retain their own regular
      # copy; their nested copies are covered by test_a_interface_copy_work.
      self.assertEqual(count, 2 * expected)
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
             _view_installation(), \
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
          # Exited views are retired; the active-view test pins isolation
          # while a translation still holds an earlier view.
          self.assertFalse(previous[0].exists())
          source.write_bytes(b'changed')
          message = ('the source of module %s changed since it was loaded; '
                     'reset the interpreter and import again' % name)
          with self.assertRaises(ValueError) as error:
            with _interfaceview.interface_view(outdir, sources=True):
              pass
          self.assertEqual(str(error.exception), message)

  def test_resolver_reproducer(self):
    mode = cytest.interpret_mode()
    print('resolver reproducer mode', mode, flush=True)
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
      curry.reset()
      self.assertEqual(cytest.interpret_mode(), mode)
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
