'''Tests for the prebuilt Curry library and its compiled objects.'''
import cytest # from ./lib; must be first
from cytest.logging import capture_log
from curry import config
from curry.toolchain import plans, makecurry
from curry.tools import make
from curry.utility.binding import binding
from unittest import mock
import curry, importlib.machinery, importlib.util, itertools, json, logging
import os, re, runpy, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unit_modules_review import copytree_excluding_pch

SUBDIR = os.path.join('.curry', config.intermediate_subdir())

# The source tree, which holds the Makefile of the Curry library.
SOURCE_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
  )

def installed_file(name, suffix):
  '''The file of system module ``name`` with ``suffix`` in the installation.'''
  parts = name.split('.')
  return os.path.join(
      config.system_curry_path(), *parts[:-1], SUBDIR, parts[-1] + suffix
    )

class TestStagedLibrary(cytest.TestCase):
  '''The products that make stage leaves in the installation.'''

  def test_supported_filter(self):
    self.assertEqual(config.unsupported_syslibs(), [])
    self.assertEqual(config.supported_syslibs(), config.syslibs())
    with mock.patch.object(config, 'unsupported_syslibs', return_value=['System.IO']):
      self.assertEqual(config.supported_syslibs(),
          [name for name in config.syslibs() if name != 'System.IO'])

  def test_pinned_products_match_selected_grammar(self):
    """The current stage installs runtime-route pins and their provenance."""
    pins = sorted((Path(SOURCE_ROOT) / 'curry/lib').rglob('*.icy'))
    self.assertEqual(len(pins), len(config.syslibs()))
    for pinned in pins:
      rel = pinned.relative_to(Path(SOURCE_ROOT) / 'curry/lib')
      name = '.'.join((*rel.parts[:-3], rel.stem))
      installed = Path(installed_file(name, '.icy')).read_bytes()
      if config.frontend_version() == '3.1.0':
        self.assertEqual(installed, pinned.read_bytes(), name)
        for suffix in ('.fint', '.icurry', '.icy.imports', '.icy.source'):
          self.assertEqual(Path(installed_file(name, suffix)).read_bytes(),
              pinned.with_suffix(suffix).read_bytes(), name + suffix)
      elif name == 'Prelude':
        self.assertNotEqual(installed, pinned.read_bytes(), name)

  def test_pins_regenerate_identically(self):
    '''Every shipped current-pair pin is the runtime route's output.'''
    if config.frontend_version() != '3.1.0' or config.curry_frontend() is None:
      self.skipTest('regeneration needs current-pair FlatCurry')
    from curry.toolchain import flat2icurry as f2i
    from frontend_compat import library_icy_form
    root = Path(SOURCE_ROOT) / 'curry/lib'
    finder = f2i.InterfaceFinder([config.system_curry_path()],
        [config.frontend_subdir(), config.intermediate_subdir()])
    for source in sorted(root.rglob('*.curry')):
      if '.curry' in source.relative_to(root).parts:
        continue
      rel = source.relative_to(root)
      flat = (Path(config.system_curry_path()) / '.curry' /
              config.frontend_subdir() / rel.with_suffix('.fcy'))
      if not flat.is_file():
        # A stage made from pins has stock-reader FlatCurry in the analysis
        # directory, even when a front end becomes available at test time.
        flat = (Path(config.system_curry_path()) / '.curry' /
                config.analysis_subdir() / rel.with_suffix('.fcy'))
      expected = source.parent / '.curry/sprite-pakcs-3.10.0' / (source.stem + '.icy')
      result = f2i.showterm(f2i.translate_file(str(flat), finder, icurry_compat=False))
      # cau-placc/curry-frontend#154: only unpatched Prelude.pi differs.
      name = '.'.join(rel.with_suffix('').parts)
      form = library_icy_form(name, expected.read_bytes(), result.encode())
      if name == 'Prelude':
        print('Regenerated Prelude comparison: ' + form)

  def test_pinned_image_is_derived_from_icurry(self):
    from curry.backends.cxx import image
    for name in config.syslibs():
      if name not in config.unsupported_syslibs():
        path = installed_file(name, '.img')
        self.assertEqual(image.read(path)['source'], image.digest(installed_file(name, '.icy')))

  def test_intermediates_are_staged(self):
    '''
    Every system module has its ICurry; supported modules have module images.
    The library has no generated Python products.
    '''
    for name in config.syslibs():
      self.assertTrue(os.path.isfile(installed_file(name, '.icy')), name)
      if name not in config.unsupported_syslibs():
        self.assertTrue(os.path.isfile(installed_file(name, '.img')), name)
    supported = config.supported_syslibs()
    self.assertEqual(supported[0], 'Prelude')
    self.assertFalse(set(supported) & set(config.unsupported_syslibs()))
    for name in supported:
      self.assertFalse(os.path.exists(installed_file(name, '.py')), name)

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_cxx_objects_are_staged(self):
    '''
    Every system module has its object with the current ABI stamp.
    '''
    from curry.backends.cxx import toolchain as cxx_toolchain
    # The stamp is the digest of the headers and of the installed flavor.
    digest = cxx_toolchain.object_digest()
    for name in config.supported_syslibs():
      sofile = installed_file(name, config.module_object_suffix())
      self.assertTrue(os.path.isfile(sofile), sofile)
      self.assertTrue(os.path.isfile(installed_file(name, '.cpp')), name)
      self.assertEqual(cxx_toolchain.Cpp2So.read_stamp(sofile), digest, sofile)
      self.assertTrue(cxx_toolchain.Cpp2So(cytest.raw.interp()).stamp_is_current(sofile), sofile)

  @cytest.posix_only('clang-cl compiles without the GCC/Clang precompiled header')
  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_precompiled_header_is_staged(self):
    '''The precompiled header of the default flavor exists and is current.'''
    from curry.backends.cxx import toolchain as cxx_toolchain
    # The member name follows the compiler flags.  make stage does not pass
    # CXXFLAGS on, so a test run with CXXFLAGS set would look for another
    # member.
    # No header where the platform compiles without one (config.cxx_pch_root).
    if config.cxx_pch_root() is not None and not os.environ.get('CXXFLAGS') \
        and not curry.flags['debug']:
      cpp2so = cxx_toolchain.Cpp2So(cytest.raw.interp())
      pch = cxx_toolchain.PrecompiledHeader(
          config.installed_path('include'), config.cxx_tool()
        , cpp2so._cxxflags()
        )
      self.assertTrue(os.path.isfile(pch.filename), pch.filename)
      self.assertTrue(pch.is_current())

  def test_first_import_compiles_nothing(self):
    '''
    A new process imports every supported system module on the current
    backend without a compiler command and without compiling a generated
    Python file.
    '''
    if config.cxx_tool() is None:
      self.skipTest('no C++ compiler is installed')
    code = '\n'.join([
        'import cytest, curry, json, os'
      , 'from curry import config'
      , 'from curry.toolchain import _system'
      , 'import importlib.machinery as machinery'
      , 'commands, compiled = [], []'
      , 'pexec = _system.pexec'
      , 'def counting_pexec(cmd, *args, **kwds):'
      , '  commands.append(cmd)'
      , '  return pexec(cmd, *args, **kwds)'
      , '_system.pexec = counting_pexec'
      , 'source_to_code = machinery.SourceFileLoader.source_to_code'
      , 'def counting_source_to_code(self, data, path, *args, **kwds):'
      , '  if os.sep + ".curry" + os.sep in path:'
      , '    compiled.append(path)'
      , '  return source_to_code(self, data, path, *args, **kwds)'
      , 'machinery.SourceFileLoader.source_to_code = counting_source_to_code'
      , 'for name in config.supported_syslibs():'
      , '  curry.import_(name)'
      , 'print(json.dumps([commands, compiled, sorted(curry.modules)]))'
      ])
    proc = cytest.run_in_subprocess(code, timeout=300)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    commands, compiled, modules = json.loads(
        proc.stdout.strip().splitlines()[-1]
      )
    self.assertEqual(commands, [])
    self.assertEqual(compiled, [])
    for name in config.supported_syslibs():
      self.assertIn(name, modules)

  def test_prebuild_uses_its_own_environment(self):
    """
    The Python prebuild step clears ambient runtime settings.  Its PYTHONPATH
    names the package of the stage first and keeps the caller's path after
    it: in the isolated build of pip (the sdist) that path names the site of
    the build environment, where an explicitly selected front-end console
    script finds its module.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location('build_package',
        os.path.join(SOURCE_ROOT, 'scripts', 'build-package.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ambient = {
        'SPRITE_HOME': '/other', 'CURRYPATH': '/other',
        'SPRITE_INTERPRETER_FLAGS': 'backend:cxx,interpret:all', 'CXXFLAGS': '-bad',
        'SPRITE_PRODUCT_CACHE': '/products', 'SPRITE_STAGE_LIBRARY': '1'}
    for pythonpath, expected in [
        (None, str(Path('/stage') / 'python')), ('', str(Path('/stage') / 'python')),
        ('/build-env/site', str(Path('/stage') / 'python') + os.pathsep + '/build-env/site')]:
      with self.subTest(pythonpath=pythonpath):
        with mock.patch.dict(os.environ, ambient):
          if pythonpath is None:
            os.environ.pop('PYTHONPATH', None)
          else:
            os.environ['PYTHONPATH'] = pythonpath
          env = module.build_environment('/stage')
        self.assertEqual(env['SPRITE_HOME'], '/stage')
        self.assertEqual(env['PYTHONPATH'], expected)
        self.assertEqual(env['SPRITE_PRODUCT_CACHE'], '/products')
        for name in ['CURRYPATH', 'CXXFLAGS', 'SPRITE_INTERPRETER_FLAGS',
                     'SPRITE_STAGE_LIBRARY']:
          self.assertNotIn(name, env)

  def test_stage_authorization_is_carried_by_compile_job(self):
    import argparse
    from curry.toolchain import _destination
    args = argparse.Namespace(cxx=True, so=True, icy=True, image=True,
        keep_going=False, quiet=True, tidy=False, curry2icurry=None, goal=None)
    source = os.path.join(config.system_curry_path(), 'Prelude.curry')
    with mock.patch.dict(os.environ, SPRITE_STAGE_LIBRARY='1'):
      self.assertFalse(_destination.staging())
      ordinary = make.Job('Prelude', source)
      with _destination.stage_library():
        staged = make.Job('Prelude', source)
        self.assertTrue(_destination.staging())
      self.assertFalse(_destination.staging())
    self.assertNotIn('--stage-library', make.child_command(args, ordinary))
    self.assertIn('--stage-library', make.child_command(args, staged))

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  @unittest.skipIf(config.curry_frontend() is None, 'interface changes need the front end')
  def test_stage_rebuilds_dependents_of_changed_interface(self):
    '''The actual prebuild step keeps B's source but replaces its old object.'''
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      source, prefix = root / 'source', root / 'prefix'
      copytree_excluding_pch(config.prefix(), prefix, symlinks=True)
      (source / 'src').mkdir(parents=True)
      for name in ('python', 'curryrt', 'export'):
        (source / 'src' / name).symlink_to(Path(SOURCE_ROOT) / 'src' / name,
            target_is_directory=True)
      lib = source / 'curry/lib'
      lib.mkdir(parents=True)
      for name in ('Prelude.curry', 'LICENSE', 'NOTICE'):
        shutil.copy2(Path(SOURCE_ROOT) / 'curry/lib' / name, lib / name)
      shutil.copytree(Path(SOURCE_ROOT) / 'curry/lib/.curry', lib / '.curry')
      # The stage also builds containers, whose sources need Data.Maybe.
      (lib / 'Data').mkdir()
      shutil.copy2(Path(SOURCE_ROOT) / 'curry/lib/Data/Maybe.curry', lib / 'Data/Maybe.curry')
      pins = lib / 'Data/.curry/sprite-pakcs-3.10.0'
      pins.mkdir(parents=True)
      for product in (Path(SOURCE_ROOT) / 'curry/lib/Data/.curry/sprite-pakcs-3.10.0').glob('Maybe.*'):
        shutil.copy2(product, pins / product.name)
      shutil.copytree(Path(SOURCE_ROOT) / 'curry/containers', source / 'curry/containers')
      (lib / 'A.curry').write_text(
          'module A where\nf :: Int\nf = 1\noldExport :: Int\noldExport = 0\n')
      (lib / 'B.curry').write_text('module B where\nimport A\nmain :: Int\nmain = f\n')
      (prefix / 'sysconfig/currylib_module_names').write_text('Prelude Data.Maybe A B\n')
      (prefix / 'sysconfig/currylib_unsupported_modules').write_text('')
      # Start with no library products, including in the build's own prefix.
      # An incremental stage can hide private publication of missing objects.
      shutil.rmtree(prefix / 'curry')
      command = [sys.executable,
          str(Path(SOURCE_ROOT) / 'scripts/build-package.py'),
          '--source', str(source), '--prefix', str(prefix), '--jobs', '2',
          '--frontend', config.curry_frontend(), '--cxx', config.cxx_tool()]
      def stage():
        result = subprocess.run(command, text=True, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      stage()
      for name in ('Prelude', 'A', 'B'):
        for suffix in ('.img', '.cpp', config.module_object_suffix(),
                       config.module_object_suffix() + '.abi'):
          self.assertTrue((prefix / 'curry/lib' / SUBDIR / (name + suffix)).is_file(),
              name + suffix)
      # Run a captured job after the parent leaves its stage context. Its
      # child must stage the missing imported image rather than isolate it.
      (prefix / 'curry/lib' / SUBDIR / 'A.img').unlink()
      child_code = '''
import argparse, os, sys
from curry.tools import make
from curry.toolchain import _destination
source = os.path.join(os.environ['SPRITE_HOME'], 'curry', 'lib', 'B.curry')
args = argparse.Namespace(cxx=False, so=False, icy=True, image=True,
    keep_going=False, quiet=True, tidy=False, curry2icurry=None, goal=None)
with _destination.stage_library(sys.argv[1] == 'stage'):
  job = make.Job('B', source)
assert not _destination.staging()
errors = make.handle_program_errors('stage-child', exit_status=None)
make.run_jobs('stage-child', [job], 2, args, errors)
assert errors.nerrors == 0
'''
      env = dict(os.environ, SPRITE_HOME=str(prefix),
          PYTHONPATH=str(prefix / 'python'), CURRYPATH=str(prefix / 'curry/lib'),
          SPRITE_INTERPRETER_FLAGS='backend:cxx,interpret:all,jit:off',
          SPRITE_STAGE_LIBRARY='1')
      for operation in ('ordinary', 'stage'):
        result = subprocess.run([sys.executable, '-c', child_code, operation], env=env,
            text=True, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((prefix / 'curry/lib' / SUBDIR / 'A.img').is_file(),
            operation == 'stage')
      products = [prefix / 'curry/lib' / SUBDIR / ('B' + suffix)
          for suffix in ('.icy', '.cpp', config.module_object_suffix(), config.module_object_suffix() + '.abi')]
      self.assertTrue(all(p.is_file() for p in products))
      # Establish an unchanged pinned B, as in an incremental library stage.
      pinned = lib / SUBDIR / 'B.icy'
      pinned.parent.mkdir(parents=True, exist_ok=True)
      for suffix in ('.icy', '.fint', '.icurry', '.icy.source', '.icy.imports'):
        shutil.copy2(products[0].with_suffix(suffix), pinned.with_suffix(suffix))
      for suffix in ('.fcy', '.acy'):
        shutil.copy2(prefix / 'curry/lib/.curry' / config.analysis_subdir() /
                     ('B' + suffix), pinned.with_suffix(suffix))
      stage()
      before = [p.stat().st_mtime_ns for p in products]
      text = (lib / 'B.curry').read_bytes()
      (lib / 'A.curry').write_text(
          'module A where\nadded :: Int\nadded = 0\nf :: Int\nf = 2\n')
      # Restore missing provenance from the pin, whose recorded A is old;
      # relabelling the old B with A's new interface would hide its staleness.
      products[0].with_suffix('.icy.imports').unlink()
      stage()
      self.assertEqual((lib / 'B.curry').read_bytes(), text)
      self.assertTrue(all(p.stat().st_mtime_ns != old
          for p, old in zip(products, before)))
      # An unchanged pinned input must not overwrite B's valid retranslation.
      current = [p.stat().st_mtime_ns for p in products]
      stage()
      self.assertEqual([p.stat().st_mtime_ns for p in products], current)


class TestDefaultToolsPrebuild(unittest.TestCase):
  def test_legacy_tools_stage_precedes_shards(self):
    with open(os.path.join(SOURCE_ROOT, '.github/workflows/ci.yml')) as stream:
      ci = stream.read()
    job = ci.split('  legacy-tools:\n', 1)[1].split('  python-versions:\n', 1)[0]
    stage = job.index('          make stage\n')
    overlay = job.index('        run: make overlay\n')
    unit = job.index("run-tests.sh cxx 'unit_*.py'")
    functional = job.index("run-tests.sh cxx 'func_*.py'")
    self.assertLess(stage, overlay)
    self.assertLess(overlay, unit)
    self.assertLess(overlay, functional)
    self.assertIn('continue-on-error: true', job)
    self.assertIn("PAKCS_VERSION: '3.4.1'", job)
    self.assertIn('-DWITH_ICURRY=\"$HOME/.cpm/bin/icurry\"', job)


class JsonModuleTestCase(cytest.TestCase):
  '''A temporary source directory of hand-written ICurry modules.'''
  # The C++ runtime keeps one entry per module name, so every module built in
  # this process gets a new name.
  counter = itertools.count()

  def setUp(self):
    super().setUp()
    self.tmpdir = tempfile.mkdtemp(prefix='sprite-prebuild-')
    self.srcdir = os.path.join(self.tmpdir, 'src')
    self.subdir = os.path.join(self.srcdir, SUBDIR)
    os.makedirs(self.subdir)
    self.plan = plans.makeplan(
        cytest.raw.interp(), plans.MAKE_ALL
      )

  def tearDown(self):
    super().tearDown()
    os.chmod(self.subdir, 0o700)
    shutil.rmtree(self.tmpdir, ignore_errors=True)

  def write_image(self, value, package=None):
    '''
    Writes the image of a module whose goal returns ``value``, inside
    ``package`` if one is named.  Returns the full name of the module.
    '''
    name = 'PrebuildTest%d' % next(self.counter)
    if package is not None:
      name = package + '.' + name
    path = self.cached_file(name, '.img')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = cytest.json_module(name, value)
    cytest.write_module_image(path, text)
    return name

  def cached_file(self, name, suffix):
    '''The file of the module ``name`` with the given suffix in the cache.'''
    parts = name.split('.')
    return os.path.join(self.srcdir, *parts[:-1], SUBDIR, parts[-1] + suffix)

  def build(self, value):
    '''
    Builds the target file of a module whose goal returns ``value`` without
    loading the module.  Returns the module name.
    '''
    name = self.write_image(value)
    suffix = cytest.raw.interp().backend.object_file_extension
    target = makecurry(self.plan, name, [self.srcdir])
    self.assertEqual(target, self.cached_file(name, suffix))
    return name

  def import_module(self, name):
    return curry.import_(name, path=[self.srcdir] + curry.path)

  def check_value(self, module, value):
    self.assertEqual(
        list(curry.eval(module.goal)), [value]
      )

class TestPackagedModule(JsonModuleTestCase):
  @cytest.with_flags(interpret='off')
  def test_packaged_products_ignore_extraction_order(self):
    """pip's extraction times do not force an unchanged library to compile."""
    from curry.toolchain import _curry2icurry, _findcurry, _interfaces
    from curry.backends.cxx import toolchain
    # The plan is made here, under the flag the test sets: the plan of setUp
    # ends at the image under interpret:all (toolchain.extend_plan_skeleton).
    self.plan = plans.makeplan(
        cytest.raw.interp(), plans.MAKE_ALL
      )
    name = self.build(6)
    target = self.cached_file(name, cytest.raw.interp().backend.object_file_extension)
    source = os.path.join(self.srcdir, name + '.curry')
    with open(source, 'w') as stream:
      stream.write('main :: Int\nmain = 6\n')
    icy = self.cached_file(name, '.icy')
    for suffix in ['.fint', '.icurry']:
      with open(self.cached_file(name, suffix), 'w') as stream:
        stream.write('')
    _interfaces.write(icy, [self.srcdir])
    with open(icy + '.source', 'w') as stream:
      stream.write(_curry2icurry.source_digest(source))
    # This fixture starts with image-only products and then supplies their
    # packaged source. Supply the matching compiled input receipt as well.
    cpp = self.cached_file(name, '.cpp')
    record = toolchain.input_record(cytest.raw.interp(), source)
    text = cytest.readfile(cpp)
    # A function, not a template: re.sub would halve the backslashes that
    # json.dumps doubles in a Windows path.
    line = '// INPUT: ' + json.dumps(record, sort_keys=True)
    text = re.sub(r'^// INPUT: .*$', lambda match: line, text, flags=re.MULTILINE)
    with open(cpp, 'w') as stream:
      stream.write(text)
    toolchain.Cpp2So(cytest.raw.interp()).write_stamp(target)
    future = os.stat(target).st_mtime + 120
    os.utime(source, (future, future))
    def current():
      return _findcurry.currentfile(self.plan, source, [self.srcdir], is_sourcefile=True)
    with mock.patch.object(_curry2icurry, 'in_system_library', return_value=True):
      self.assertEqual(current(), target)
      with open(source, 'a') as stream:
        stream.write('-- changed\n')
      # A content change invalidates the products even with an older time.
      os.utime(source, (1000000000, 1000000000))
      self.assertEqual(current(), source)

  @cytest.with_flags(interpret='off')
  def test_module_in_a_package(self):
    '''
    The step that writes the target source imports the package of the module
    before the module itself.  An import by name does this through the name
    prefixes; the import of the ICurry object did not, so sprite-make --so
    Data.Maybe failed with KeyError.  The step runs with the flag
    ``interpret`` off: under its default (new) the C++ backend ends the
    plan at the image.
    '''
    plan = plans.makeplan(
        cytest.raw.interp(), plans.MAKE_ALL
      )
    package = 'PrebuildPkg%d' % next(self.counter)
    name = self.write_image(6, package=package)
    suffix = cytest.raw.interp().backend.object_file_extension
    target = makecurry(plan, name, [self.srcdir])
    self.assertEqual(target, self.cached_file(name, suffix))
    self.assertNotIn(package, curry.modules)
    self.assertNotIn(name, curry.modules)
    self.check_value(self.import_module(name), 6)
