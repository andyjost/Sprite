'''POSIX file arguments follow directory links before stepping to a parent.'''
import cytest # from ./lib; must be first
import os, pathlib, shutil, subprocess, sys, tempfile, unittest, warnings
from unittest import mock
import curry
from curry import config, toolchain
from curry.toolchain import _destination, _filenames, _frontend, _makecurry, plans
from curry.tools.repl.repl import REPL
from curry.utility import filesys


class PathCase(cytest.TestCase):
  def setUp(self):
    self.name = {
        'test_native_file_selection': 'PathNative',
        'test_absolute_import': 'PathAbsolute',
        'test_direct_then_link': 'PathDirect',
        'test_literate': 'PathLiterate',
        'test_relative_import': 'PathRelative',
        'test_same_module_after_edit': 'PathSame',
        'test_save_and_load': 'PathSaved',
        'test_suffixless': 'PathSuffixless',
        'test_repl_load_reload': 'PathRepl',
    }.get(self._testMethodName, 'Program')
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.root = pathlib.Path(self.directory.name)
    self.cwd = os.getcwd()
    self.addCleanup(os.chdir, self.cwd)
    (self.root / 'target' / 'sub').mkdir(parents=True)
    (self.root / 'work').mkdir()
    os.chdir(self.root / 'work')

  def link(self, name='link', target=None):
    if target is None:
      target = os.path.join('..', 'target', 'sub')
    try:
      os.symlink(target, name, target_is_directory=True)
    except (OSError, NotImplementedError) as error:
      self.skipTest('directory symlinks unavailable: %s' % error)

  def write(self, suffix='.curry', value=7, dependency=False):
    text = 'module %s where\n' % self.name
    if dependency:
      helper = self.name + 'Helper'
      text += 'import %s\n' % helper
      (self.root / 'target' / (helper + '.curry')).write_text(
          'module %s where\nvalue :: Int\nvalue = 7\n' % helper, encoding='ascii')
    text += 'answer :: Int\nanswer = %s\n' % ('value' if dependency else value)
    if suffix == '.lcurry':
      text = ''.join('> ' + line + '\n' for line in text.splitlines())
    source = self.root / 'target' / (self.name + suffix)
    source.write_text(text, encoding='ascii')
    # Fixed past times make edit notices independent of clock resolution.
    stamp = 1000000000 + value * 2
    os.utime(source, (stamp, stamp))
    return source

  def argument(self, suffix='.curry'):
    return os.path.join('link', '..', self.name + suffix)

  def cli(self, entry, *args):
    # Use the installed console entry point with the same Python on Windows.
    process = subprocess.run([sys.executable, '-c',
        'from curry.tools.entrypoints import %s; %s()' % (entry, entry),
        *args], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=120)
    self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
    return process.stdout


@cytest.posix_only("Windows resolves 'link\\..' by the text of the path")
class TestSourcePaths(PathCase):
  def check_import(self, absolute=False):
    self.link()
    source = self.write(dependency=True)
    path = self.argument()
    if absolute:
      # abspath would erase the very step this test exercises.
      path = os.path.join(os.getcwd(), path)
    self.assertTrue(source.is_file())
    module = curry.import_(path)
    self.assertEqual(curry.eval(module.answer).one(), 7)
    self.assertEqual(os.path.realpath(module.__file__), os.path.realpath(source))
    products = pathlib.Path(_filenames.icurryfilename(str(source)))
    self.assertTrue(products.is_file())
    self.assertTrue(products.with_suffix('.img').is_file())
    self.assertFalse((self.root / 'work' / '.curry').exists())

  def test_relative_import(self):
    self.check_import()

  def test_absolute_import(self):
    self.check_import(absolute=True)

  def test_same_module_after_edit(self):
    self.link()
    source = self.write()
    module = curry.import_(self.argument())
    with warnings.catch_warnings(record=True) as caught:
      warnings.simplefilter('always', curry.CurryWarning)
      self.assertIs(curry.import_(source), module)
      self.assertEqual(caught, [])
      self.write(value=8)
      self.assertIs(curry.import_(self.argument()), module)
      self.assertEqual(caught, [])

  def test_direct_then_link(self):
    self.link()
    module = curry.import_(self.write())
    with warnings.catch_warnings(record=True) as caught:
      warnings.simplefilter('always', curry.CurryWarning)
      self.assertIs(curry.import_(self.argument()), module)
      self.assertEqual(caught, [])

  def check_text_source(self, suffix):
    self.link()
    source = self.write(suffix, dependency=True)
    module = curry.import_(self.argument(suffix))
    self.assertEqual(curry.eval(module.answer).one(), 7)
    self.assertEqual(getattr(module, '.source_file'), os.path.realpath(source))
    with warnings.catch_warnings(record=True) as caught:
      warnings.simplefilter('always', curry.CurryWarning)
      self.assertIs(curry.import_(source), module)
      self.assertEqual(caught, [])
      self.write(suffix, value=8)
      self.assertIs(curry.import_(self.argument(suffix)), module)
      self.assertEqual(caught, [])

  def test_suffixless(self):
    self.check_text_source('')

  def test_literate(self):
    self.check_text_source('.lcurry')

  def test_repl_load_reload(self):
    self.link()
    self.write()
    # :reload intentionally refuses interpret:off; test its supported mode.
    self.addCleanup(curry.reset, **dict(curry.flags))
    # The one-object rule forbids mapping both PathRepl versions in one process.
    # Under interpret:off new interprets the edited source instead of compiling it.
    curry.reset(interpret='new', jit='off')
    repl = REPL([':load', self.argument()])
    self.assertEqual(curry.eval(repl.module.answer).one(), 7)
    self.write(value=8)
    os.chdir(self.root)
    repl.command, repl.args = ':reload', []
    repl.eval()
    self.assertEqual(curry.eval(repl.module.answer).one(), 8)
    self.assertIn(os.path.realpath(self.root / 'target'), curry.path)

  def test_sprite_exec(self):
    self.link()
    self.write(dependency=True)
    self.assertEqual(self.cli('execute', '-g', 'answer', self.argument()).strip(), '7')

  @unittest.skipUnless(config.cxx_tool() is not None,
      'the shared object needs the C++ compiler of the installation')
  def test_sprite_make_products(self):
    self.link()
    source = self.write()
    self.cli('make', '--so', self.argument())
    icy = pathlib.Path(_filenames.icurryfilename(str(source)))
    for suffix in ('.icy', '.img', '.cpp', config.module_object_suffix()):
      self.assertTrue(icy.with_suffix(suffix).is_file(), suffix)
    self.assertFalse((self.root / 'work' / '.curry').exists())

  @unittest.skipUnless(config.cxx_tool() is not None,
      'the shared object needs the C++ compiler of the installation')
  def test_save_and_load(self):
    self.link()
    # Loading an object intentionally refuses interpret:all.
    self.addCleanup(curry.reset, **dict(curry.flags))
    # The one-object rule allows PathSaved's saved object after an interpreted import.
    # Under interpret:off new interprets PathSaved first; load then maps its saved object.
    curry.reset(interpret='new', jit='off')
    module = curry.import_(self.write())
    path = os.path.join('link', '..', 'Saved' + config.module_object_suffix())
    # Save by its direct spelling; this test exercises the loader's argument.
    curry.save(module, self.root / 'target' / os.path.basename(path))
    self.assertTrue((self.root / 'target' / os.path.basename(path)).is_file())
    curry.reset()
    loaded = curry.load(path)
    self.assertEqual(curry.eval(loaded.answer).one(), 7)
    self.assertIs(curry.load(self.root / 'target' / os.path.basename(path)), loaded)

  def test_standalone_image_input(self):
    self.link()
    source = self.write()
    self.cli('make', '--icy', str(source))
    icy = self.root / 'target' / 'Program.icy'
    product = pathlib.Path(_filenames.icurryfilename(str(source)))
    shutil.copyfile(product, icy)
    shutil.copyfile(str(product) + '.imports', str(icy) + '.imports')
    for suffix in ('.fint', '.icurry'):
      shutil.copyfile(product.with_suffix(suffix), icy.with_suffix(suffix))
    self.cli('make', '--image', self.argument('.icy'))
    self.assertTrue(icy.with_suffix('.img').is_file())
    self.assertFalse((self.root / 'work' / 'Program.img').exists())

  def test_source_output(self):
    self.link()
    source = self.write()
    self.cli('make', '--icy', str(source), '-o',
        os.path.join('link', '..', 'Saved.icy'))
    saved = self.root / 'target' / 'Saved.icy'
    self.assertEqual(saved.read_bytes(),
        pathlib.Path(_filenames.icurryfilename(str(source))).read_bytes())
    self.assertFalse((self.root / 'work' / 'Saved.icy').exists())

  def test_standalone_output(self):
    self.link()
    source = self.write()
    self.cli('make', '--icy', str(source))
    # These names compare equal under abspath but name different files.
    shutil.copyfile(_filenames.icurryfilename(str(source)), 'Program.icy')
    self.cli('make', '--icy', 'Program.icy', '-o', self.argument('.icy'))
    self.assertEqual((self.root / 'target' / 'Program.icy').read_bytes(),
        pathlib.Path('Program.icy').read_bytes())

  def test_currentfile(self):
    self.link()
    source = self.write()
    plan = plans.makeplan(curry._interpreter_, plans.MAKE_ICURRY)
    self.assertEqual(toolchain.currentfile(plan, self.argument(), curry.path,
        is_sourcefile=True), os.path.realpath(source))

  def test_frontend(self):
    self.link()
    source = self.write(dependency=True)
    product = _frontend.curry2flat(self.argument(), curry.path)
    self.assertEqual(product, _frontend.flatcurryfile(os.path.realpath(source)))
    self.assertTrue(os.path.isfile(product))

  def test_curry2icurry(self):
    self.link()
    source = self.write(dependency=True)
    product = toolchain.curry2icurry(self.argument(), curry.path)
    self.assertEqual(product, _filenames.icurryfilename(os.path.realpath(source)))
    self.assertTrue(os.path.isfile(product))


class TestContextOutput(PathCase):
  def test_exit_working_directory(self):
    source = self.root / 'Input.icy'
    source.write_bytes(b'context output')
    context = _makecurry.ToolchainContext(str(source), output='Saved.icy')
    with context:
      os.chdir(self.root / 'target')
    self.assertEqual((self.root / 'target' / 'Saved.icy').read_bytes(),
        source.read_bytes())
    self.assertFalse((self.root / 'work' / 'Saved.icy').exists())

  def test_ordinary_output_keeps_stamp(self):
    source = self.root / 'Input.icy'
    source.write_bytes(b'context output')
    products = self.root / 'work' / '.curry' / config.intermediate_subdir()
    products.mkdir(parents=True)
    os.chdir(products)
    output = 'Saved' + config.module_object_suffix()
    stamp = pathlib.Path(output + '.abi')
    stamp.write_bytes(b'existing stamp')
    with mock.patch.object(_makecurry._productlock, 'locked',
        wraps=_makecurry._productlock.locked) as locked:
      with _makecurry.ToolchainContext(str(source), output=output):
        pass
    self.assertEqual(pathlib.Path(output).read_bytes(), source.read_bytes())
    self.assertTrue(stamp.is_file())
    self.assertEqual(stamp.read_bytes(), b'existing stamp')
    locked.assert_not_called()


class TestAbsolutePath(PathCase):
  def test_source_root_keeps_input_spelling(self):
    pathlib.Path('Program.curry').write_text('module Program where\n',
        encoding='ascii')
    with mock.patch.object(_filenames, 'module_name',
        wraps=_filenames.module_name) as module_name:
      self.assertEqual(_frontend.source_root('./Program.curry'), os.getcwd())
    module_name.assert_called_once_with('./Program.curry')

  @cytest.posix_only('POSIX trailing separators on a file alias')
  def test_product_alias_spelling(self):
    pathlib.Path('Target.icy').write_text('unused', encoding='ascii')
    self.link('Alias.icy', 'Target.icy')
    self.assertEqual(_destination.canonical('Alias.icy' + os.sep),
        os.path.abspath('Alias.icy'))
    self.assertEqual(_destination.canonical('Alias.icy'),
        os.path.realpath('Target.icy'))

  def test_abspath_table(self):
    root = pathlib.Path(os.getcwd()).anchor
    for path in ('plain/Program.curry', './a/./b', 'a' + os.sep,
        os.path.join('a', '..', 'b'), os.sep * 2 + 'a/b',
        os.path.join(root, '..', '..', 'b'), 'missing/child', '',
        pathlib.Path('a') / '..' / 'b', 'a/../Program.curry.',
        'a/../Program.curry ', 'a/../NUL', b'plain'):
      with self.subTest(path=path):
        self.assertEqual(filesys.absolute_path(path), os.path.abspath(path))

  def test_windows_rule(self):
    paths = [self.argument(), pathlib.Path(self.argument()), '',
        'a/../Program.curry.', 'a/../Program.curry ', 'a/../NUL']
    expected = [os.path.abspath(path) for path in paths]
    # Exercise the native branch on every platform without requiring
    # permission to create a link or permitting any component walk.
    with mock.patch.object(filesys.os, 'name', 'nt'), \
        mock.patch.object(filesys.os.path, 'islink',
            side_effect=AssertionError('Windows must not walk components')):
      for path, result in zip(paths, expected):
        with self.subTest(path=path):
          self.assertEqual(filesys.absolute_path(path), result)

  def test_native_file_selection(self):
    self.link()
    target = self.write()
    beside_link = self.root / 'work' / (self.name + '.curry')
    beside_link.write_text('module %s where\nanswer :: Int\nanswer = 9\n' % self.name,
        encoding='ascii')
    expected = beside_link if os.name == 'nt' else target
    self.assertEqual(pathlib.Path(self.argument()).read_bytes(), expected.read_bytes())
    module = curry.import_(self.argument())
    self.assertEqual(curry.eval(module.answer).one(), 9 if os.name == 'nt' else 7)
    self.assertEqual(module.__file__,
        os.path.abspath(expected) if os.name == 'nt' else os.path.realpath(expected))

  def test_links_without_directory_targets(self):
    self.link('dangling', os.path.join('..', 'target', 'missing'))
    self.link('loop_a', 'loop_b')
    self.link('loop_b', 'loop_a')
    for name in ('dangling', 'loop_a'):
      path = os.path.join(name, '..', 'Program.curry')
      with self.subTest(path=path):
        self.assertEqual(filesys.absolute_path(path), os.path.abspath(path))

  def test_no_link(self):
    for path in ('', '.', '../target/./sub/../Program.curry',
        str(self.root / 'target' / 'Program.curry')):
      with self.subTest(path=path):
        self.assertEqual(filesys.absolute_path(path), os.path.abspath(path))

  def test_link_without_parent(self):
    self.link()
    path = os.path.join('link', '.', 'Program.curry')
    self.assertEqual(filesys.absolute_path(path), os.path.abspath(path))

  @cytest.posix_only("Windows resolves 'link\\..' by the text of the path")
  def test_link_parent(self):
    self.link()
    self.assertEqual(filesys.absolute_path(self.argument()),
        os.path.realpath(self.root / 'target' / 'Program.curry'))

  @cytest.posix_only("Windows resolves 'link\\..' by the text of the path")
  def test_two_links(self):
    self.link()
    self.link('second', 'link')
    self.assertEqual(filesys.absolute_path(os.path.join('second', '..', 'Program.curry')),
        os.path.realpath(self.root / 'target' / 'Program.curry'))

  @cytest.posix_only("Windows resolves 'link\\..' by the text of the path")
  def test_nested_parent(self):
    self.link()
    (self.root / 'target' / 'sub' / 'child').mkdir()
    path = os.path.join('link', 'child', '..', '..', 'Program.curry')
    self.assertEqual(filesys.absolute_path(path),
        os.path.realpath(self.root / 'target' / 'Program.curry'))

  def test_above_root(self):
    for root in (pathlib.Path(os.getcwd()).anchor, os.sep):
      path = os.path.join(root, '..', '..', 'Program.curry')
      self.assertEqual(filesys.absolute_path(path), os.path.abspath(path))

  def test_missing_path(self):
    path = os.path.join('missing', '..', 'Program.curry')
    self.assertEqual(filesys.absolute_path(path), os.path.abspath(path))


if __name__ == '__main__':
  unittest.main()
