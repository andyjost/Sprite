"""The bundled containers modules, products and path precedence."""
import cytest # from ./lib; must be first
import curry
from curry import config
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
BUNDLE = Path(config.installed_path('curry', 'containers'))


class TestContainers(cytest.TestCase):
  def child(self, code, directory, **settings):
    env = dict(os.environ, SPRITE_CPM_PATH='0', SPRITE_CACHE_FILE='',
               SPRITE_INTERPRETER_FLAGS='interpret:all,jit:off')
    env.pop('CURRYPATH', None)
    env.update(settings)
    result = subprocess.run([sys.executable, '-c', code], cwd=directory,
                            env=env, text=True, capture_output=True, timeout=120)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    return result.stdout

  def test_fresh_imports_and_goals(self):
    code = '''
import curry
from curry import config
from pathlib import Path
from unittest.mock import patch
from curry.backends.cxx import image
from curry.backends.cxx.toolchain import Cpp2So
from curry.objects.handle import getHandle
patch.object(image, '_encode', side_effect=AssertionError('bundled image rebuilt')).start()
patch.object(Cpp2So, '__call__', side_effect=AssertionError('bundled object rebuilt')).start()
M = curry.import_('Data.Map')
S = curry.import_('Data.Set')
Maybe = curry.import_('Data.Maybe')
root = Path(config.installed_path('curry', 'containers', 'src'))
assert Path(M.__file__).resolve() == (root / 'Data/Map.curry').resolve()
assert Path(S.__file__).resolve() == (root / 'Data/Set.curry').resolve()
if curry.flags['interpret'] == 'off':
    for module in (M, S):
        shlib = getHandle(module).icurry.metadata.get('cxx.shlib')
        assert shlib is not None
        assert Path(shlib.sofilename()).is_relative_to(root)
assert curry.path.index(config.system_curry_path()) < curry.path.index(str(root))
m = M.insert(2, 20, M.insert(1, 10, M.empty))
assert curry.eval(M.toList(m)).one() == [(1, 10), (2, 20)]
assert curry.eval(Maybe.fromJust(M.lookup(2, m))).one() == 20
assert curry.eval(Maybe.isNothing(M.lookup(3, m))).one() is True
s = S.union(S.insert(1, S.singleton(2)), S.fromList([2, 3]))
assert curry.eval(S.toList(s)).one() == [1, 2, 3]
assert curry.eval(S.member(3, s)).one() is True
assert curry.eval(S.member(4, s)).one() is False
print('containers goals passed')
'''
    for mode in ('all', 'off'):
      with self.subTest(interpret=mode), tempfile.TemporaryDirectory() as directory:
        output = self.child(code, directory,
            SPRITE_INTERPRETER_FLAGS='interpret:%s,jit:off' % mode)
        self.assertEqual(output.strip(), 'containers goals passed')

  @unittest.skipIf(config.curry_frontend() is None, 'a source override needs a front end')
  def test_currypath_override(self):
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'override/Data/Map.curry'
      source.parent.mkdir(parents=True)
      source.write_text('module Data.Map where\nanswer :: Int\nanswer = 42\n', encoding='ascii')
      code = '''
import curry, os
M = curry.import_('Data.Map')
assert os.path.samefile(M.__file__, 'override/Data/Map.curry')
assert curry.eval(M.answer).one() == 42
'''
      self.child(code, directory, CURRYPATH=str(source.parent.parent))

  def test_private_image_reuses_unchanged_snapshot(self):
    code = '''
import curry
from curry.backends.cxx import image
from curry.toolchain import _filenames, _findcurry

for name, parts in (
        ('Data.Maybe', ('lib',)),
        ('Data.Map', ('containers', 'src')),
        ('Data.Set', ('containers', 'src'))):
    source = curry.config.installed_path('curry', *parts, 'Data',
                                        name.split('.')[-1] + '.curry')
    with _findcurry.loader_inputs():
        first = image._private_path(curry._interpreter_, source)
        second = image._private_path(curry._interpreter_, source)
        assert first == second, name + ': unchanged private generation was discarded'
        assert _findcurry.is_loader_snapshot(name, _filenames.curryfilename(first))
        assert image._path(curry._interpreter_, source) == first
'''
    with tempfile.TemporaryDirectory() as directory:
      self.child(code, directory)

  @unittest.skipIf(config.curry_frontend() is None, 'a CPM source copy needs a front end')
  def test_cpm_copy_wins_module_by_module(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      (root / 'package.json').write_text('{"name": "example", "version": "1.0.0"}\n')
      package = root / '.cpm/packages/containers-3.0.0'
      source = package / 'src/Data/Map.curry'
      source.parent.mkdir(parents=True)
      shutil.copyfile(BUNDLE / 'package.json', package / 'package.json')
      shutil.copyfile(BUNDLE / 'src/Data/Map.curry', source)
      text = source.read_text(encoding='utf-8')
      text = text.replace('module Data.Map (', 'module Data.Map (bundleAnswer,', 1)
      source.write_text(text + '\nbundleAnswer :: Int\nbundleAnswer = 42\n',
                        encoding='utf-8')
      consumer = root / 'src/UseMap.curry'
      consumer.parent.mkdir()
      consumer.write_text('module UseMap where\nimport Data.Map\n'
                          'answer :: Int\nanswer = bundleAnswer\n', encoding='ascii')
      code = '''
import curry, os
from pathlib import Path
from curry.objects.handle import getHandle
from curry.toolchain import _filenames, _interfaces

bundled_set = curry.config.installed_path('curry', 'containers', 'src', 'Data', 'Set.curry')
old_imports = _interfaces.read(_filenames.icurryfilename(bundled_set) + '.imports')
M = curry.import_('Data.Map')
S = curry.import_('Data.Set')
U = curry.import_('UseMap')
assert os.path.samefile(M.__file__, '.cpm/packages/containers-3.0.0/src/Data/Map.curry')
assert not os.path.samefile(S.__file__, bundled_set)
assert Path(S.__file__).read_bytes() == Path(bundled_set).read_bytes()
generation = getHandle(S).icurry._loaded_generation
rebuilt_imports = _interfaces.decode(generation.texts['.icy.imports'].decode('utf-8'))
replacement = _interfaces.digest('Data.Map', [str(Path(M.__file__).parents[1])])
assert replacement != old_imports['Data.Map']
assert rebuilt_imports['Data.Map'] == replacement
assert curry.eval(U.answer).one() == 42
assert curry.eval(M.toList(M.insert(1, 10, M.empty))).one() == [(1, 10)]
assert curry.eval(S.toList(S.singleton(2))).one() == [2]
'''
      self.child(code, directory, SPRITE_CPM_PATH='1')

  @unittest.skipIf(config.curry_frontend() is None, 'a source override needs a front end')
  def test_independent_set_override(self):
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'Data/Set.curry'
      source.parent.mkdir()
      source.write_text('module Data.Set where\nanswer :: Int\nanswer = 37\n',
                        encoding='ascii')
      code = '''
import curry, os
S = curry.import_('Data.Set')
assert os.path.samefile(S.__file__, 'Data/Set.curry')
assert curry.eval(S.answer).one() == 37
assert 'Data.Map' not in curry._interpreter_.modules
'''
      self.child(code, directory, CURRYPATH=directory)

  def test_installed_products_and_notices(self):
    for name in ('LICENSE', 'NOTICE', 'README.md', 'package.json'):
      self.assertEqual((BUNDLE / name).read_bytes(),
                       (ROOT / 'curry/containers' / name).read_bytes())
    self.assertFalse((BUNDLE / 'test').exists())
    for name in ('Map', 'Set'):
      source = BUNDLE / 'src/Data' / (name + '.curry')
      self.assertEqual(source.read_bytes(),
          (ROOT / 'curry/containers/src/Data' / source.name).read_bytes())
      stem = source.parent / '.curry' / config.intermediate_subdir() / name
      for suffix in ('.icy', '.fint', '.icurry', '.icy.imports', '.icy.source', '.img',
                     config.module_object_suffix(), config.module_object_suffix() + '.abi'):
        self.assertTrue(stem.with_suffix(suffix).is_file(), name + suffix)
      self.assertEqual(stem.with_suffix('.icy.source').read_text().strip(),
                       hashlib.sha256(source.read_bytes()).hexdigest())
      for suffix in ('.fcy', '.fint', '.acy', '.source'):
        self.assertTrue((BUNDLE / 'src/.curry' / config.analysis_subdir() /
                        'Data' / (name + suffix)).is_file(), name + suffix)
      if config.frontend_version() == '3.1.0':
        pinned = ROOT / 'curry/containers/src/Data/.curry/sprite-pakcs-3.10.0' / name
        for suffix in ('.icy', '.fint', '.icurry', '.icy.imports', '.icy.source'):
          self.assertEqual(stem.with_suffix(suffix).read_bytes(),
                           pinned.with_suffix(suffix).read_bytes(), name + suffix)

  def test_stock_reader_products(self):
    code = '''
from curry.toolchain._analysisproducts import shipped_request
from curry import config
assert shipped_request(['--flat', '--acy', '-o', '.curry/' + config.analysis_subdir(),
                        'Data.Map', 'Data.Set'])
'''
    with tempfile.TemporaryDirectory() as directory:
      self.child(code, directory)

  def test_pins_regenerate_identically(self):
    if config.frontend_version() != '3.1.0':
      self.skipTest('pins belong to the current pair')
    from curry.toolchain import flat2icurry as f2i
    finder = f2i.InterfaceFinder(config.installed_curry_paths(),
        [config.frontend_subdir(), config.intermediate_subdir()])
    for name in ('Map', 'Set'):
      flat = BUNDLE / 'src/.curry' / config.frontend_subdir() / 'Data' / (name + '.fcy')
      if not flat.is_file():
        flat = BUNDLE / 'src/.curry' / config.analysis_subdir() / 'Data' / (name + '.fcy')
      pinned = ROOT / 'curry/containers/src/Data/.curry/sprite-pakcs-3.10.0' / (name + '.icy')
      result = f2i.showterm(f2i.translate_file(str(flat), finder, icurry_compat=False))
      self.assertEqual(result.encode(), pinned.read_bytes(), name)
