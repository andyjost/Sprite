'''
Tests for the build steps of the C++ backend.

The compile of a generated module spends most of its time on the runtime
header, so the toolchain precompiles that header once (see
curry.backends.cxx.toolchain.PrecompiledHeader).  These tests put the header
under a temporary root through SPRITE_CXX_PCH_ROOT, so they touch nothing in
the installation.  The modules come from hand-written ICurry, so no
Curry front end runs.

The generated C++ carries a format stamp.  A cached file with another stamp,
or none, is written again from the module image instead of being compiled
against a runtime it was not written for.

Each compiled object carries an ABI stamp beside it: the digest of the
runtime headers the generated code includes (the include closure of
curryrt/curryrt.hpp; a header outside it belongs to the runtime library alone)
and of the flags of its flavor, and the real path of the installation as
text.  An object whose digest differs, or whose text names another
installation, is compiled again; the age of the runtime library does not
count.

The tests compile their modules in a temporary directory, which the product
cache leaves out (curry.toolchain._productcache.excluded), so a compile here
is a compile, and nothing is stored in the cache of the user.
unit_product_cache.py tests the cache.

Generated code comes in two flavors.  The release flavor has no assertions,
no stack protector, and no procedure linkage table.  The debug flavor keeps
the assertions.  A module follows the flavor of the installed runtime unless
the interpreter flag ``debug`` is set.
'''
import cytest # from ./lib; must be first
import sys, unittest
if sys.platform == 'win32':
  raise unittest.SkipTest('POSIX shell fixtures and ELF object inspection')
if sys.platform == 'darwin':
  raise unittest.SkipTest(
      'reads ELF objects with readelf and objdump, which macOS has no form of'
    )
from cytest.logging import capture_log
from curry import config, exceptions
from curry.backends.cxx import compiler, elf, loader, toolchain
from curry.objects.handle import getHandle
from curry.toolchain import plans, _findcurry, _interfaces, makecurry
from curry.utility import curryname
from curry.utility.binding import binding, del_
from unittest import mock
import contextlib, curry, gc, importlib, io, itertools, json, logging, os, re
import shutil, subprocess, tempfile, time, types, unittest

# A module with one goal that returns an integer.
MODULE_JSON = (
    '{"__class__":"IProg","name":"%(name)s","imports":["Prelude"],"types":[]'
    ',"functions":[{"__class__":"IFunction","name":"%(name)s.goal","arity":0'
    ',"vis":{"__class__":"Public"},"needed":[],"body":{"__class__":"IFuncBody"'
    ',"block":{"__class__":"IBlock","vardecls":[],"assigns":[],"stmt":'
    '{"__class__":"IReturn","expr":{"__class__":"ILit","lit":{"__class__":'
    '"IInt","value":%(value)d}}}}}}],"aliases":[]}'
  )

class ToolchainTestCase(cytest.TestCase):
  '''A temporary source directory of hand-written ICurry modules.'''
  # The C++ runtime keeps one entry per module name, so every module compiled
  # in this process gets a new name.
  counter = itertools.count()

  def setUp(self):
    super().setUp()
    # These tests drive the compile steps.  Under the default of the flag
    # ``interpret`` (new) the plan of an import ends at the image and the
    # module is interpreted, so the flag is off here; tearDown restores the
    # default.  A test that reloads with flags of its own passes the flag
    # as well.  The Prelude is imported now: a new interpreter loads it on
    # first use, and a test that fakes a step of the toolchain (a format
    # stamp that misreads, a missing compiler) must not plan the installed
    # Prelude under the fake.
    curry.reset(**{'interpret': 'off'})
    curry.import_('Prelude')
    self.tmpdir = tempfile.mkdtemp(prefix='sprite-toolchain-')
    self.srcdir = os.path.join(self.tmpdir, 'src')
    self.subdir = os.path.join(
        self.srcdir, '.curry', config.intermediate_subdir()
      )
    os.makedirs(self.subdir)

  def tearDown(self):
    super().tearDown()
    importlib.reload(curry)
    gc.collect()
    shutil.rmtree(self.tmpdir, ignore_errors=True)

  def write_image(self, value):
    '''Writes the image of a module whose goal returns ``value``.  Returns its name.'''
    name = 'ToolchainTest%d' % next(self.counter)
    text = MODULE_JSON % {'name': name, 'value': value}
    cytest.write_module_image(self.cached_file(name, '.img'), text)
    return name

  def cached_file(self, name, suffix):
    '''The file of the module ``name`` with the given suffix in the cache.'''
    return os.path.join(self.subdir, name + suffix)

  def import_module(self, name):
    return curry.import_(name, path=[self.srcdir] + curry.path)

  def check_value(self, module, value):
    self.assertEqual(
        list(curry.eval(module.goal)), [value]
      )

  def import_stamp(self, sofile):
    cppfile = sofile[:-3] + '.cpp'
    record = json.loads(_interfaces.encode(toolchain.source_interfaces(cppfile)))
    record['input'] = toolchain.source_record(cppfile)
    return json.dumps(record, sort_keys=True) + '\n'

  def compile_module(self, value):
    '''Compiles a module whose goal returns ``value`` and checks the value.'''
    module = self.import_module(self.write_image(value))
    self.check_value(module, value)
    return module

class TestCompilerDiagnostics(ToolchainTestCase):
  def test_compile_child_receives_captured_environment(self):
    from curry.backends.cxx import msvc
    env = dict(os.environ, SPRITE_TEST_COMPILER_ENV='captured')
    real_pexec = toolchain._system.pexec
    with mock.patch.object(msvc, 'environment', return_value=env), \
         mock.patch.object(toolchain._system, 'pexec', wraps=real_pexec) as pexec:
      self.compile_module(42)
    compiles = [call for call in pexec.call_args_list if call.kwargs.get('env') == env]
    self.assertTrue(compiles)

  def test_failed_compiler_preserves_both_streams(self):
    from curry.tools import make
    stub = os.path.join(self.tmpdir, 'compiler.py')
    with open(stub, 'w') as stream:
      stream.write('import sys\n'
                   'print("linker diagnostic on stdout")\n'
                   'print("compiler diagnostic on stderr", file=sys.stderr)\n'
                   'sys.exit(1)\n')
    command = [sys.executable, stub]
    with self.assertRaises(exceptions.CompileError) as cm:
      toolchain._system.pexec(command)
    err = cm.exception
    self.assertEqual(err.command, command)
    self.assertEqual(err.returncode, 1)
    self.assertEqual(err.stdout, 'linker diagnostic on stdout\n')
    self.assertEqual(err.stderr, 'compiler diagnostic on stderr\n')
    for text in [str(err), err.report]:
      self.assertIn(err.stdout.strip(), text)
      self.assertIn(err.stderr.strip(), text)

    # Exercise the actual Cpp2So failure and sprite-make's error handler.
    name = self.write_image(1)
    with mock.patch.object(toolchain.Cpp2So, '_compileCommand', return_value=command), \
         binding(os.environ, 'CURRYPATH', self.srcdir):
      with contextlib.redirect_stderr(io.StringIO()) as output:
        with self.assertRaises(SystemExit) as cm:
          make.main('sprite-make', ['--so', name])
    self.assertEqual(cm.exception.code, 1)
    self.assertIn(err.stdout.strip(), output.getvalue())
    self.assertIn(err.stderr.strip(), output.getvalue())

class TestPrecompiledHeader(ToolchainTestCase):
  def setUp(self):
    super().setUp()
    self.root = os.path.join(self.tmpdir, 'pch')
    os.mkdir(self.root)
    self.env = binding(os.environ, 'SPRITE_CXX_PCH_ROOT', self.root)
    self.env.__enter__()

  def tearDown(self):
    self.env.__exit__(None, None, None)
    os.chmod(self.root, 0o700)
    super().tearDown()

  @property
  def gch_dir(self):
    return os.path.join(self.root, 'curryrt', 'curryrt.hpp.gch')

  def members(self):
    '''The names of the precompiled headers under the temporary root.'''
    if os.path.isdir(self.gch_dir):
      return sorted(os.listdir(self.gch_dir))
    return []

  def compile_command(self, module):
    '''The g++ command for ``module``, as the toolchain would run it.'''
    cpp = self.cached_file(module.__name__, '.cpp')
    self.assertTrue(os.path.exists(cpp))
    out = os.path.join(self.tmpdir, 'probe.so')
    cpp2so = toolchain.Cpp2So(cytest.raw.interp())
    return list(cpp2so._compileCommand(cpp, out))

  def test_builds_once_and_reuses(self):
    '''
    The first compile builds the header.  Later compiles reuse it.  The
    member is named for the flavor of the installed runtime.
    '''
    self.compile_module(1)
    members = self.members()
    self.assertEqual(len(members), 1)
    prefix = 'O3-' if config.cxx_flavor() == 'release' else 'O0g-'
    self.assertTrue(members[0].startswith(prefix), members[0])
    self.assertTrue(members[0].endswith('.gch'), members[0])
    path = os.path.join(self.gch_dir, members[0])
    self.assertGreater(os.path.getsize(path), 1 << 20)
    stamp = os.path.getmtime(path)
    self.compile_module(2)
    self.assertEqual(self.members(), members)
    self.assertEqual(os.path.getmtime(path), stamp)
    # No temporary file remains beside the directory.
    self.assertEqual(os.listdir(os.path.join(self.root, 'curryrt')), ['curryrt.hpp.gch'])

  def test_compiler_uses_the_header(self):
    '''g++ finds the header through the include flag for the root.'''
    module = self.compile_module(3)
    cmd = self.compile_command(module)
    root_flag = '-I' + self.root
    # The include flag of the installation is spelled by its real path, so
    # that the flavor of the header does not follow the spelling of
    # SPRITE_HOME.
    install_flag = '-I' + os.path.realpath(config.installed_path('include'))
    self.assertIn(root_flag, cmd)
    self.assertLess(cmd.index(root_flag), cmd.index(install_flag))
    # With -H, g++ marks a precompiled header it loads with a '!'.
    proc = subprocess.run(
        cmd[:1] + ['-H'] + cmd[1:], capture_output=True, text=True
      )
    self.assertEqual(proc.returncode, 0, proc.stderr)
    member, = self.members()
    self.assertIn('! ' + os.path.join(self.gch_dir, member), proc.stderr.splitlines())

  def test_removed_member_falls_back_at_compiler_launch(self):
    self.compile_module(1)
    member, = self.members()
    selected = os.path.join(self.gch_dir, member)
    execute = toolchain._system.pexec
    commands = []
    def remove_before_launch(cmd, **kwds):
      if '-shared' in cmd:
        commands.append(cmd)
        if len(commands) == 1:
          self.assertIn(selected[:-len('.gch')], cmd)
          os.unlink(selected)
      return execute(cmd, **kwds)
    with mock.patch.object(toolchain._system, 'pexec', side_effect=remove_before_launch):
      self.compile_module(42)
    self.assertEqual(len(commands), 2)
    self.assertNotIn(selected[:-len('.gch')], commands[1])
    self.assertIn('cstddef', commands[1])
    self.assertFalse(os.path.exists(selected))

  def test_stale_member_is_rebuilt(self):
    '''
    A member older than a header is built again.  The age of libcurryrt.so does
    not count: a relink of the library keeps the member.
    '''
    self.compile_module(4)
    member, = self.members()
    path = os.path.join(self.gch_dir, member)
    pch = toolchain.PrecompiledHeader(
        self.root, config.cxx_tool()
      , toolchain.Cpp2So(cytest.raw.interp())._cxxflags()
      )
    self.assertEqual(pch.filename, path)
    headers = list(pch.header_files())
    self.assertTrue(headers)
    newest_header = max(os.path.getmtime(f) for f in headers)
    # Older than the library, but not older than any header: current.
    before_library = os.path.getmtime(config.curryrt_lib()) - 1
    if before_library >= newest_header:
      os.utime(path, (before_library, before_library))
      self.assertTrue(pch.is_current())
    # Older than a header: stale.
    old = newest_header - 100
    os.utime(path, (old, old))
    self.assertFalse(pch.is_current())
    self.compile_module(5)
    self.assertEqual(self.members(), [member])
    self.assertGreater(os.path.getmtime(path), old)
    self.assertTrue(pch.is_current())

  def test_stale_members_are_removed(self):
    '''
    A compile removes the members of other flavors that are older than a
    header, and keeps the current ones.  g++ takes the first member of the
    directory whose options agree with the compilation, so a stale member
    of an earlier runtime could serve a flavor whose own member g++ rejects
    (a macro defined on the command line that the member was built
    without).
    '''
    self.compile_module(7)
    member, = self.members()
    pch = toolchain.PrecompiledHeader(
        self.root, config.cxx_tool()
      , toolchain.Cpp2So(cytest.raw.interp())._cxxflags()
      )
    newest_header = max(os.path.getmtime(f) for f in pch.header_files())
    stale = os.path.join(self.gch_dir, 'O3-000000000001.gch')
    current = os.path.join(self.gch_dir, 'O0g-000000000002.gch')
    for path, stamp in (stale, newest_header - 100), (current, time.time() + 5):
      with open(path, 'w') as stream:
        stream.write('not a precompiled header\n')
      os.utime(path, (stamp, stamp))
    self.compile_module(8)
    self.assertEqual(
        self.members(), sorted([member, os.path.basename(current)])
      )
    self.assertTrue(pch.is_current())

  def test_disabled(self):
    '''An empty SPRITE_CXX_PCH_ROOT compiles without the header.'''
    with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', ''):
      self.assertIsNone(config.cxx_pch_root())
      module = self.compile_module(6)
      cmd = self.compile_command(module)
    self.assertEqual(self.members(), [])
    self.assertNotIn('-I' + self.root, cmd)
    # The default root is the installed include directory.  The toolchain
    # adds no second include flag for it.
    with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', del_):
      self.assertEqual(config.cxx_pch_root(), config.installed_path('include'))

  @unittest.skipIf(
      hasattr(os, 'geteuid') and os.geteuid() == 0
    , 'a read-only directory does not stop the superuser'
    )
  def test_unwritable_root(self):
    '''A root that cannot be written gives one warning, and compiles work.'''
    os.chmod(self.root, 0o500)
    with capture_log('curry.backends.cxx.toolchain') as log:
      self.compile_module(7)
      self.compile_module(8)
    log.checkMessages(self, warning='cannot build the precompiled header')
    self.assertEqual(len(log.data[logging.WARNING]), 1)
    self.assertEqual(self.members(), [])

  def test_header_build_failure(self):
    '''
    A failed build of the header gives one warning and leaves no partial
    file, and the modules compile without the header.  The compiler is
    made to fail on the header and to leave its output behind, as g++ may.
    '''
    real_pexec = toolchain._system.pexec
    header_builds = []
    def pexec(cmd, *args, **kwds):
      if 'c++-header' in cmd:
        header_builds.append(cmd)
        open(cmd[cmd.index('-o') + 1], 'w').close()
        raise exceptions.CompileError('the header build failed')
      return real_pexec(cmd, *args, **kwds)
    with mock.patch.object(toolchain._system, 'pexec', pexec):
      with capture_log('curry.backends.cxx.toolchain') as log:
        self.compile_module(10)
        self.compile_module(11)
    self.assertEqual(len(header_builds), 1)
    log.checkMessages(self, warning='cannot build the precompiled header')
    self.assertEqual(len(log.data[logging.WARNING]), 1)
    self.assertIn('the header build failed', log.data[logging.WARNING][0])
    self.assertEqual(self.members(), [])
    self.assertEqual(os.listdir(os.path.join(self.root, 'curryrt')), ['curryrt.hpp.gch'])

  @cytest.with_flags(backend='cxx', debug=True, interpret='off')
  def test_debug_flavor(self):
    '''The debug build gets a member of its own.'''
    module = self.compile_module(9)
    member, = self.members()
    self.assertTrue(member.startswith('O0g-'), member)
    cmd = self.compile_command(module)
    self.assertIn('-O0', cmd)
    self.assertIn('-g', cmd)
    self.assertNotIn('-O3', cmd)

  def test_flavor_names(self):
    '''The member name follows the flags.  Equal flags share a member.'''
    cxx = config.cxx_tool()
    a = toolchain.PrecompiledHeader(self.root, cxx, ['-O3', '-std=c++17'])
    b = toolchain.PrecompiledHeader(self.root, cxx, ['-O0', '-g'])
    c = toolchain.PrecompiledHeader(self.root, cxx, iter(['-O3', '-std=c++17']))
    self.assertEqual(a.directory, self.gch_dir)
    self.assertEqual(a.filename, c.filename)
    self.assertNotEqual(a.filename, b.filename)
    self.assertTrue(a.flavor.startswith('O3-'))
    self.assertTrue(b.flavor.startswith('O0g-'))
    self.assertFalse(a.is_current())
    headers = list(a.header_files())
    self.assertIn(config.installed_path('include', 'curryrt', 'curryrt.hpp'), headers)

class TestFormatStamp(ToolchainTestCase):
  '''
  The emitter stamps every generated file with its format.  A cached file
  with another stamp, or none, is not compiled; the plan starts again from
  the module image.  An audit finding: a cache written before the layout of the
  static data changed was compiled against the new runtime, which then read
  the data of a literal case out of bounds.
  '''
  STALE = '#error this file is stale\n'
  IMPORTS = '// IMPORTS: Prelude\n'
  MODULE = '// MODULE: Fake\n'

  def write_cpp(self, name, lines):
    '''Writes a cached .cpp file for ``name``, newer than its module image.'''
    path = self.cached_file(name, '.cpp')
    with open(path, 'w') as stream:
      stream.write('// INPUT: ' + json.dumps(toolchain.input_record(
          cytest.raw.interp(), None), sort_keys=True) + '\n')
      stream.write('// INTERFACES: ' + _interfaces.encode(
          _interfaces.object_snapshot(['Prelude'], curry.path)) + '\n')
      stream.write(''.join(lines))
    return path

  def stamp(self, version):
    return '// FORMAT: %d\n' % version

  def test_stamp_is_written(self):
    module = self.compile_module(1)
    path = self.cached_file(module.__name__, '.cpp')
    with open(path) as stream:
      head = [next(stream) for _ in range(7)]
    # The stamp follows the import list; the module name follows the stamp,
    # before the first include.
    i = head.index(self.IMPORTS)
    self.assertEqual(head[i + 1], self.stamp(compiler.FORMAT_VERSION))
    self.assertEqual(head[i + 2], '// MODULE: %s\n' % module.__name__)
    self.assertTrue(any(line.startswith('#include') for line in head[i + 3:]))
    cpp2so = toolchain.Cpp2So(cytest.raw.interp())
    self.assertEqual(cpp2so.format_version(path), compiler.FORMAT_VERSION)
    self.assertFalse(cpp2so.is_stale(path))

  def test_other_stamp_is_regenerated(self):
    '''A file of another format is written again from the module image.'''
    for offset in (-1, 1):
      with self.subTest(offset=offset):
        name = self.write_image(2)
        path = self.write_cpp(name, [self.IMPORTS,
            self.stamp(compiler.FORMAT_VERSION + offset), self.STALE])
        cpp2so = toolchain.Cpp2So(cytest.raw.interp())
        self.assertTrue(cpp2so.is_stale(path))
        self.check_value(self.import_module(name), 2)
        text = cytest.readfile(path)
        self.assertIn(self.stamp(compiler.FORMAT_VERSION), text)
        self.assertNotIn('#error', text)

  def test_missing_stamp_is_regenerated(self):
    '''A file from before the stamp has format 1, and is written again.'''
    name = self.write_image(3)
    path = self.write_cpp(name, [self.IMPORTS, self.STALE])
    cpp2so = toolchain.Cpp2So(cytest.raw.interp())
    self.assertEqual(cpp2so.format_version(path), 1)
    self.assertTrue(cpp2so.is_stale(path))
    self.check_value(self.import_module(name), 3)
    self.assertNotIn('#error', cytest.readfile(path))

  def test_current_stamp_is_compiled(self):
    '''A file with the current stamp is the prerequisite, as before.'''
    name = self.write_image(4)
    self.write_cpp(
        name
      , [self.IMPORTS, self.stamp(compiler.FORMAT_VERSION), self.MODULE, self.STALE]
      )
    with self.assertRaises(exceptions.CompileError) as cm:
      self.import_module(name)
    self.assertIn('this file is stale', str(cm.exception))
    # A file of the current format without the module line, from which the
    # compile step forms the SONAME of the object, is a prerequisite error.
    self.write_cpp(
        name, [self.IMPORTS, self.stamp(compiler.FORMAT_VERSION), self.STALE]
      )
    with self.assertRaises(exceptions.PrerequisiteError) as cm:
      self.import_module(name)
    self.assertIn('MODULE', str(cm.exception))

  def test_object_of_a_stale_file_is_dropped(self):
    '''
    The object built from a stale file goes with it, even when it is newer
    than the runtime library.  The plan then starts from the module image.
    '''
    module = self.compile_module(5)
    name = module.__name__
    plan = plans.makeplan(cytest.raw.interp(), plans.MAKE_ALL)
    prereq = _findcurry.currentfile(plan, name, [self.srcdir])
    self.assertEqual(prereq, self.cached_file(name, '.so'))
    self.write_cpp(name, [self.IMPORTS, self.stamp(1), self.STALE])
    with self.assertRaisesRegex(ValueError, 'changed since it was loaded; reset the interpreter and import again'):
      _findcurry.currentfile(plan, name, [self.srcdir])

  def test_source_only_plan_refuses_a_stale_file(self):
    '''
    Under the plan of sprite-make --cxx, which ends at the .cpp file, the
    step that writes the file answers for it: a file of another format is
    written again, although no compile step is in the plan.  A current file
    is kept.
    '''
    name = self.write_image(8)
    path = self.write_cpp(name, [self.IMPORTS, self.stamp(1), self.STALE])
    plan = plans.makeplan(
        cytest.raw.interp()
      , plans.MAKE_ICURRY | plans.MAKE_IMAGE | plans.MAKE_TARGET_SOURCE

      )
    self.assertEqual(plan.suffixes[-1], '.cpp')
    self.assertTrue(plan.is_stale(path))
    self.assertFalse(plan.is_stale(self.cached_file(name, '.img')))
    self.assertEqual(
        _findcurry.currentfile(plan, name, [self.srcdir])
      , self.cached_file(name, '.img')
      )
    self.assertEqual(makecurry(plan, name, [self.srcdir]), path)
    self.assertFalse(plan.is_stale(path))
    text = cytest.readfile(path)
    self.assertIn(self.stamp(compiler.FORMAT_VERSION), text)
    self.assertNotIn('#error', text)
    written = os.stat(path).st_mtime_ns
    self.assertEqual(makecurry(plan, name, [self.srcdir]), path)
    self.assertEqual(os.stat(path).st_mtime_ns, written)
    self.assertFalse(os.path.exists(self.cached_file(name, '.so')))

  def test_unreadable_stamp_is_an_error(self):
    '''
    The stamp the emitter writes must read back.  Otherwise the plan would
    refuse every cached .cpp file, and every process would write and compile
    every module again.  The compile step checks its input and stops with an
    error instead.  Here the reader (toolchain.format_version, which both
    steps use) is made to misread every stamp.
    '''
    name = self.write_image(6)
    with mock.patch.object(
        toolchain, 'format_version'
      , lambda filename: compiler.FORMAT_VERSION + 1
      ):
      with self.assertRaises(exceptions.CompileError) as cm:
        self.import_module(name)
    self.assertIn('format stamp', str(cm.exception))
    # The emitter did write the stamp; no object was compiled.
    text = cytest.readfile(self.cached_file(name, '.cpp'))
    self.assertIn(self.stamp(compiler.FORMAT_VERSION), text)
    self.assertFalse(os.path.exists(self.cached_file(name, '.so')))

  def test_stamp_reads_back(self):
    '''
    The reader finds the stamp of a generated file, which begins with a
    section comment and the import list, and of a file without section
    comments.
    '''
    module = self.compile_module(7)
    cpp2so = toolchain.Cpp2So(cytest.raw.interp())
    path = self.cached_file(module.__name__, '.cpp')
    with open(path) as stream:
      head = [next(stream) for _ in range(3)]
    self.assertTrue(head[0].startswith('/* SECTION: '), head[0])
    self.assertEqual(head[2], self.stamp(compiler.FORMAT_VERSION))
    self.assertFalse(cpp2so.is_stale(path))
    bare = self.write_cpp(
        'Bare', [self.IMPORTS, self.stamp(compiler.FORMAT_VERSION)]
      )
    self.assertFalse(cpp2so.is_stale(bare))
    # The stamp of a cached file is read once per import, not per line of
    # the file: a long file costs nothing more.
    long = self.write_cpp(
        'Long', [self.IMPORTS, self.stamp(compiler.FORMAT_VERSION)]
                + ['// filler\n'] * 10000
      )
    self.assertFalse(cpp2so.is_stale(long))

def conditional_includes(headers, include):
  '''
  The paths of the headers that a quoted include inside an #if block of one
  of ``headers`` names, resolved as the scan of the toolchain resolves them
  (against the directory of the including header, then against the include
  directory ``include``).  The runtime headers use #pragma once, so every
  #if is a condition, not a guard.
  '''
  found = set()
  for header in headers:
    depth = 0
    with open(header, 'rb') as stream:
      for line in stream:
        words = line.split()
        if not words or not words[0].startswith(b'#'):
          continue
        directive = words[0]
        if directive == b'#' and len(words) > 1:
          directive += words[1]
        if directive.startswith(b'#if'):
          depth += 1
        elif directive.startswith(b'#endif'):
          depth -= 1
        elif directive.startswith(b'#include') and depth > 0:
          m = re.search(rb'"([^"]+)"', line)
          if m is None:
            continue
          parts = m.group(1).decode('utf-8').split('/')
          for base in os.path.dirname(header), include:
            target = os.path.join(base, *parts)
            if os.path.exists(target):
              found.add(os.path.normpath(target))
              break
  return found

class TestAbiStamp(ToolchainTestCase):
  '''
  Each shared object gets an ABI stamp: the digest of the runtime headers
  the generated code includes (the include closure of curryrt/curryrt.hpp;
  test_closure) and of the flags of its flavor.  An object
  whose stamp is missing or differs from the digest of the installation is
  compiled again (TestFlavor covers the flavors).  An object with the
  same stamp is kept, whatever the time stamps of the runtime library and the
  object say.  Before this, an object older than libcurryrt.so was compiled
  again, so every make stage that relinked the library invalidated every
  object, and the first import after it compiled the Prelude again.
  '''
  def setUp(self):
    super().setUp()
    self.plan = plans.makeplan(
        cytest.raw.interp(), plans.MAKE_ALL
      )
    self.cpp2so = toolchain.Cpp2So(cytest.raw.interp())

  def prerequisite(self, name):
    return _findcurry.currentfile(self.plan, name, [self.srcdir])

  def build(self, value):
    '''
    Builds the object of a module whose goal returns ``value`` without
    loading it, so that the object can be compiled again in this process.
    Returns the module name.
    '''
    name = self.write_image(value)
    sofile = makecurry(self.plan, name, [self.srcdir])
    self.assertEqual(sofile, self.cached_file(name, '.so'))
    return name

  def test_stamp_is_written(self):
    '''The compile step writes the stamp beside the object.'''
    module = self.compile_module(1)
    sofile = self.cached_file(module.__name__, '.so')
    stamp = self.cpp2so.stampfile(sofile)
    self.assertEqual(stamp, sofile + '.abi')
    digest = self.cpp2so.digest()
    self.assertEqual(digest, toolchain.object_digest(config.cxx_flavor()))
    self.assertNotEqual(digest, toolchain.runtime_digest())
    # Three lines: runtime, installation, and import/input provenance.
    installation = toolchain.installation_path()
    self.assertEqual(installation, os.path.realpath(config.prefix()))
    self.assertEqual(cytest.readfile(stamp), '%s\n%s\n%s\n' % (
        digest, installation, self.import_stamp(sofile).rstrip('\n')))
    self.assertEqual(self.cpp2so.read_stamp(sofile), digest)
    self.assertEqual(self.cpp2so.read_stamp_lines(sofile), (digest, installation))
    self.assertTrue(self.cpp2so.stamp_is_current(sofile))
    self.assertFalse(self.cpp2so.is_stale(sofile))
    self.assertFalse(self.plan.is_stale(sofile))
    self.assertEqual(self.prerequisite(module.__name__), sofile)
    # No temporary file remains; the lock file of the compile stays
    # (toolchain._productlock).
    names = sorted(os.listdir(self.subdir))
    self.assertEqual(
        names, sorted(
            module.__name__ + suffix
            for suffix in ['.icy', '.icy.imports', '.img', '.cpp', '.lock', '.so', '.so.abi']
          )
      )

  def test_object_older_than_the_library_is_kept(self):
    '''
    The age of the object against libcurryrt.so does not matter.  The chain of
    the module is set older than the library, in its own order, so the
    object stays its newest file.
    '''
    name = self.build(2)
    sofile = self.cached_file(name, '.so')
    old = os.path.getmtime(config.curryrt_lib()) - 100
    for i, suffix in enumerate(['.img', '.cpp', '.so', '.so.abi']):
      path = self.cached_file(name, suffix)
      os.utime(path, (old + i, old + i))
    self.assertLess(
        os.path.getmtime(sofile), os.path.getmtime(config.curryrt_lib())
      )
    self.assertFalse(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), sofile)
    self.check_value(self.import_module(name), 2)

  def test_other_stamp_is_recompiled(self):
    '''
    An object compiled against other headers goes.  The .cpp file stays and
    is compiled again, and the new object gets the current stamp.
    '''
    name = self.build(3)
    sofile = self.cached_file(name, '.so')
    cppfile = self.cached_file(name, '.cpp')
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('0123456789abcdef\n')
    self.assertTrue(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), cppfile)
    before = os.stat(cppfile).st_mtime_ns, os.stat(sofile).st_mtime_ns
    with capture_log('curry.backends.cxx.toolchain') as log:
      self.assertEqual(makecurry(self.plan, name, [self.srcdir]), sofile)
    log.checkMessages(self, info='Compiling %r' % sofile)
    self.assertEqual(os.stat(cppfile).st_mtime_ns, before[0])
    self.assertNotEqual(os.stat(sofile).st_mtime_ns, before[1])
    self.assertEqual(self.cpp2so.read_stamp(sofile), self.cpp2so.digest())
    self.assertEqual(self.prerequisite(name), sofile)
    self.check_value(self.import_module(name), 3)

  def test_missing_stamp_is_recompiled(self):
    '''An object without a stamp, as an older cache holds, is compiled again.'''
    name = self.build(4)
    sofile = self.cached_file(name, '.so')
    os.unlink(self.cpp2so.stampfile(sofile))
    self.assertIsNone(self.cpp2so.read_stamp(sofile))
    self.assertTrue(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), self.cached_file(name, '.cpp'))
    self.check_value(self.import_module(name), 4)
    self.assertEqual(self.cpp2so.read_stamp(sofile), self.cpp2so.digest())

  def test_failed_compile_keeps_the_published_object_and_stamp(self):
    '''
    A failed producer leaves the previous object and stamp intact. Here
    its old digest is stale, so the next plan still compiles it again.
    '''
    class Interrupted(Exception):
      pass
    name = self.build(6)
    sofile = self.cached_file(name, '.so')
    cppfile = self.cached_file(name, '.cpp')
    # Another digest forces the compile, which stops after the compiler.
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('0123456789abcdef\n')
    real_pexec = toolchain._system.pexec
    def interrupted_pexec(cmd, *args, **kwds):
      real_pexec(cmd, *args, **kwds)
      raise Interrupted()
    with mock.patch.object(toolchain._system, 'pexec', interrupted_pexec):
      with self.assertRaises(Interrupted):
        makecurry(self.plan, name, [self.srcdir])
    self.assertTrue(os.path.isfile(sofile))
    self.assertEqual(self.cpp2so.read_stamp(sofile), '0123456789abcdef')
    self.assertTrue(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), cppfile)
    # The next compile completes and stamps the object.
    self.assertEqual(makecurry(self.plan, name, [self.srcdir]), sofile)
    self.assertEqual(self.cpp2so.read_stamp(sofile), self.cpp2so.digest())
    self.assertEqual(self.prerequisite(name), sofile)
    self.check_value(self.import_module(name), 6)

  def test_stamp_names_the_captured_cpp(self):
    '''Publication records the compiled input, even if its live name changed.'''
    name = self.build(6)
    cppfile, sofile = self.cached_file(name, '.cpp'), self.cached_file(name, '.so')
    original = toolchain.source_interfaces(cppfile)
    original_input = toolchain.source_record(cppfile)
    replacement = dict(original, Prelude='0' * 64)
    replacement_input = dict(original_input, route=-1)
    source = cytest.readfile(cppfile)
    stamp = os.stat(cppfile)
    real_pexec = toolchain._system.pexec
    def changed_pexec(cmd, *args, **kwds):
      result = real_pexec(cmd, *args, **kwds)
      if '-shared' in cmd:
        with open(cppfile, 'w') as stream:
          stream.write(source.replace(_interfaces.encode(original),
              _interfaces.encode(replacement)).replace(
                  json.dumps(original_input, sort_keys=True),
                  json.dumps(replacement_input, sort_keys=True)))
        os.utime(cppfile, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
      return result
    with mock.patch.object(toolchain._system, 'pexec', changed_pexec):
      self.cpp2so(cppfile, [self.srcdir])
    self.assertEqual(toolchain.source_interfaces(cppfile), replacement)
    self.assertEqual(self.cpp2so.read_import_stamp(sofile), original)
    receipt = json.loads(cytest.readfile(self.cpp2so.stampfile(sofile)).splitlines()[2])
    self.assertEqual(receipt['input'], original_input)

  def test_stamp_lines(self):
    '''
    The reader of the stamp.  A missing stamp reads as two Nones; a stamp
    of one line, written before the installation joined it, has no path;
    blank space around a line does not count.
    '''
    name = self.build(9)
    sofile = self.cached_file(name, '.so')
    stamp = self.cpp2so.stampfile(sofile)
    digest = self.cpp2so.digest()
    installation = toolchain.installation_path()
    self.assertEqual(self.cpp2so.read_stamp_lines(sofile), (digest, installation))
    os.unlink(stamp)
    self.assertEqual(self.cpp2so.read_stamp_lines(sofile), (None, None))
    self.assertIsNone(self.cpp2so.read_stamp(sofile))
    for text, lines in [
        (digest + '\n', (digest, None))
      , (digest, (digest, None))
      , ('  %s \n %s  \n' % (digest, installation), (digest, installation))
      , ('%s\n%s\nmore\n' % (digest, installation), (digest, installation))
      , ('\n', (None, None))
      , ('', (None, None))
      ]:
      with open(stamp, 'w') as stream:
        stream.write(text)
      self.assertEqual(self.cpp2so.read_stamp_lines(sofile), lines, repr(text))
      self.assertEqual(
          self.cpp2so.stamp_is_current(sofile), False
        , repr(text)
        )

  def test_relocated_object_is_kept(self):
    '''
    A relocated package.  The build of a package writes the stamp of an
    object with the installation of the build; the package manager lists
    the stamp among the text files that hold the prefix (conda:
    info/has_prefix) and writes the prefix of the environment into it at
    install time.  So the text names this installation, the digest is the
    one of the runtime, and the object is kept: no compile.
    '''
    name = self.build(10)
    sofile = self.cached_file(name, '.so')
    cppfile = self.cached_file(name, '.cpp')
    digest = self.cpp2so.digest()
    build_prefix = os.path.join(self.tmpdir, 'bld', 'opt', 'sprite')
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('%s\n%s\n' % (digest, build_prefix) + self.import_stamp(sofile))
    self.assertFalse(self.cpp2so.stamp_is_current(sofile))
    self.assertTrue(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), cppfile)
    # The rewrite of the manager: the prefix of the environment in place of
    # the prefix of the build, in the text.
    text = cytest.readfile(self.cpp2so.stampfile(sofile))
    text = text.replace(build_prefix, toolchain.installation_path())
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write(text)
    self.assertEqual(
        self.cpp2so.read_stamp_lines(sofile), (digest, toolchain.installation_path())
      )
    self.assertTrue(self.cpp2so.stamp_is_current(sofile))
    self.assertFalse(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), sofile)
    # The manager may spell the prefix through a link; the real paths are
    # compared.
    link = os.path.join(self.tmpdir, 'env-link')
    os.symlink(toolchain.installation_path(), link)
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('%s\n%s\n' % (digest, link) + self.import_stamp(sofile))
    self.assertTrue(self.cpp2so.stamp_is_current(sofile))
    self.assertFalse(self.cpp2so.is_stale(sofile))
    before = os.stat(sofile).st_mtime_ns
    with mock.patch.object(
        toolchain._system, 'pexec', side_effect=AssertionError('a compiler ran')
      ):
      self.assertEqual(makecurry(self.plan, name, [self.srcdir]), sofile)
      self.check_value(self.import_module(name), 10)
    self.assertEqual(os.stat(sofile).st_mtime_ns, before)

  def test_package_stamp_installation_identity(self):
    name = self.build(10)
    sofile = self.cached_file(name, '.so')
    digest = self.cpp2so.digest()
    imports = self.import_stamp(sofile)
    link = os.path.join(self.tmpdir, 'identity-link')
    try:
      os.symlink(toolchain.installation_path(), link)
    except (OSError, NotImplementedError):
      self.skipTest('directory symbolic links are unavailable')
    other = os.path.join(self.tmpdir, 'other-installation')
    os.mkdir(other)
    missing = os.path.join(self.tmpdir, 'missing-installation')
    with mock.patch.object(os.path, 'realpath', side_effect=os.path.abspath):
      for path, expected in ((link, True), (other, False), (missing, False)):
        with self.subTest(current=expected, path=os.path.basename(path)):
          with open(self.cpp2so.stampfile(sofile), 'w') as stream:
            stream.write('%s\n%s\n' % (digest, path) + imports)
          self.assertEqual(self.cpp2so.stamp_is_current(sofile), expected)

  def test_relative_package_stamp(self):
    """A wheel keeps its objects after pip installs it at another prefix."""
    name = self.build(10)
    sofile = self.cached_file(name, '.so')
    relative = os.path.relpath(toolchain.installation_path(), os.path.dirname(sofile))
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('%s\n%s\n' % (self.cpp2so.digest(), relative) + self.import_stamp(sofile))
    # Resolution is against the stamp, regardless of the process directory.
    with tempfile.TemporaryDirectory() as directory, mock.patch.object(os, 'getcwd', return_value=directory):
      self.assertTrue(self.cpp2so.stamp_is_current(sofile))
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('%s\n%s\n' % ('0' * 16, relative))
    self.assertFalse(self.cpp2so.stamp_is_current(sofile))

  def test_hand_copy_is_stale(self):
    '''
    An installation copied by hand.  The copied stamp holds the right
    digest, and its text names the original installation, whose shared
    objects the copied object links against.  The object is stale and is
    compiled again, with a stamp of this installation.
    '''
    name = self.build(11)
    sofile = self.cached_file(name, '.so')
    cppfile = self.cached_file(name, '.cpp')
    digest = self.cpp2so.digest()
    original = os.path.join(self.tmpdir, 'original-install')
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('%s\n%s\n' % (digest, original))
    self.assertEqual(self.cpp2so.read_stamp(sofile), digest)
    self.assertIn(digest, self.cpp2so.accepted_digests())
    self.assertFalse(self.cpp2so.stamp_is_current(sofile))
    self.assertTrue(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), cppfile)
    with capture_log('curry.backends.cxx.toolchain') as log:
      self.assertEqual(makecurry(self.plan, name, [self.srcdir]), sofile)
    log.checkMessages(self, info='Compiling %r' % sofile)
    self.assertEqual(
        self.cpp2so.read_stamp_lines(sofile), (digest, toolchain.installation_path())
      )
    self.assertFalse(self.cpp2so.is_stale(sofile))
    self.check_value(self.import_module(name), 11)

  def test_header_tree_problems(self):
    '''
    A header that cannot be read (a staged link into a source tree that is
    gone) is an error that names the installation. A tree without headers
    gives no runtime digest; a missing provenance stamp remains stale.
    '''
    broken = os.path.join(self.tmpdir, 'broken')
    os.makedirs(os.path.join(broken, 'curryrt'))
    os.symlink(
        os.path.join(self.tmpdir, 'gone.hpp')
      , os.path.join(broken, 'curryrt', 'curryrt.hpp')
      )
    with self.assertRaises(exceptions.PrerequisiteError) as cm:
      toolchain.runtime_digest(broken)
    self.assertIn(broken, str(cm.exception))
    self.assertIn('curryrt.hpp', str(cm.exception))
    empty = os.path.join(self.tmpdir, 'empty')
    os.makedirs(os.path.join(empty, 'curryrt'))
    self.assertIsNone(toolchain.runtime_digest(empty))
    name = self.build(7)
    sofile = self.cached_file(name, '.so')
    os.unlink(self.cpp2so.stampfile(sofile))
    self.assertTrue(self.cpp2so.is_stale(sofile))
    with mock.patch.object(
        toolchain, 'runtime_digest', lambda include_dir=None: None
      ):
      self.assertTrue(self.cpp2so.is_stale(sofile))
      self.assertEqual(self.prerequisite(name), self.cached_file(name, '.cpp'))
      # Without a digest no stamp is written.
      self.cpp2so.write_stamp(sofile)
      self.assertIsNone(self.cpp2so.read_stamp(sofile))
    self.assertTrue(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), self.cached_file(name, '.cpp'))
    # A header of the closure that cannot be read, under a root that reads:
    # the same error, with the name of the header.  An include whose target
    # does not exist is skipped: the compiler would find the file on its own
    # search path, or fail itself.
    copy = os.path.join(self.tmpdir, 'copy')
    shutil.copytree(
        config.installed_path('include', 'curryrt'), os.path.join(copy, 'curryrt')
      , ignore=shutil.ignore_patterns('*.gch')
      )
    node = os.path.join(copy, 'curryrt', 'graph', 'node.hpp')
    os.unlink(node)
    os.symlink(os.path.join(self.tmpdir, 'gone.hpp'), node)
    with self.assertRaises(exceptions.PrerequisiteError) as cm:
      toolchain.runtime_digest(copy)
    self.assertIn(copy, str(cm.exception))
    self.assertIn('node.hpp', str(cm.exception))
    os.unlink(node)
    toolchain.runtime_digest.cache_clear()
    self.assertRegex(toolchain.runtime_digest(copy), r'^[0-9a-f]{16}$')
    self.assertNotIn(node, toolchain.runtime_headers(copy))
    self.assertIn(
        os.path.join(copy, 'curryrt', 'curryrt.hpp'), toolchain.runtime_headers(copy)
      )

  def test_digest(self):
    '''
    The digest follows the names and the contents of the headers, not their
    time stamps, and not the precompiled header.
    '''
    digest = toolchain.runtime_digest()
    self.assertRegex(digest, r'^[0-9a-f]{16}$')
    self.assertEqual(
        digest, toolchain.runtime_digest(config.installed_path('include'))
      )
    headers = list(toolchain.runtime_headers())
    self.assertEqual(headers, list(toolchain.runtime_headers()))
    self.assertIn(config.installed_path('include', 'curryrt', 'curryrt.hpp'), headers)
    # A copy of the headers with new time stamps gives the same digest.
    root = os.path.join(self.tmpdir, 'include')
    shutil.copytree(
        config.installed_path('include', 'curryrt'), os.path.join(root, 'curryrt')
      , ignore=shutil.ignore_patterns('*.gch')
      )
    copies = list(toolchain.runtime_headers(root))
    self.assertEqual(len(copies), len(headers))
    now = time.time()
    for path in copies:
      os.utime(path, (now, now))
    self.assertEqual(toolchain.runtime_digest(root), digest)
    # A precompiled header in the tree does not count.
    gch = os.path.join(root, 'curryrt', 'curryrt.hpp.gch')
    os.mkdir(gch)
    open(os.path.join(gch, 'O3-0123456789ab.gch'), 'w').close()
    toolchain.runtime_digest.cache_clear()
    self.assertEqual(toolchain.runtime_digest(root), digest)
    # A change to any header gives another digest.
    with open(copies[-1], 'a') as stream:
      stream.write('// one more line\n')
    toolchain.runtime_digest.cache_clear()
    changed = toolchain.runtime_digest(root)
    self.assertNotEqual(changed, digest)
    self.assertRegex(changed, r'^[0-9a-f]{16}$')
    # So does the name of a header.
    os.rename(copies[-1], copies[-1] + '.renamed.hpp')
    toolchain.runtime_digest.cache_clear()
    self.assertNotEqual(toolchain.runtime_digest(root), changed)
    self.assertEqual(toolchain.runtime_digest(), digest)

  @contextlib.contextmanager
  def installed_include(self, root):
    '''
    Routes the include directory of the installation
    (config.installed_path('include')) to ``root``, and clears the cache of
    the digest around it.
    '''
    real = config.installed_path
    def patched(*parts):
      if parts and parts[0] == 'include':
        return os.path.join(root, *parts[1:])
      return real(*parts)
    toolchain.runtime_digest.cache_clear()
    try:
      with mock.patch.object(config, 'installed_path', patched):
        yield
    finally:
      toolchain.runtime_digest.cache_clear()

  def test_pch_unreadable_header(self):
    '''
    A header of the closure that cannot be read makes the precompiled
    header stale, removes no member, and fails the build with the one
    warning.  No PrerequisiteError leaves prepare().
    '''
    copy = os.path.join(self.tmpdir, 'pch_copy')
    shutil.copytree(
        config.installed_path('include', 'curryrt'), os.path.join(copy, 'curryrt')
      , ignore=shutil.ignore_patterns('*.gch')
      )
    node = os.path.join(copy, 'curryrt', 'graph', 'node.hpp')
    os.unlink(node)
    os.symlink(os.path.join(self.tmpdir, 'gone.hpp'), node)
    root = os.path.join(self.tmpdir, 'pch_root')
    pch = toolchain.PrecompiledHeader(
        root, config.cxx_tool(), toolchain.flavor_flags('release')
      )
    os.makedirs(pch.directory)
    other = os.path.join(pch.directory, 'O0g-000000000003.gch')
    for path in pch.filename, other:
      with open(path, 'w') as stream:
        stream.write('not a precompiled header\n')
      os.utime(path, (1, 1))
    with self.installed_include(copy):
      with self.assertRaises(exceptions.PrerequisiteError):
        pch.header_files()
      self.assertFalse(pch.is_current())
      self.assertIsNone(pch.remove_stale_members())
      self.assertTrue(os.path.exists(other))
      with capture_log('curry.backends.cxx.toolchain') as log:
        self.assertFalse(pch.prepare())
      log.checkMessages(self, warning='cannot build the precompiled header')
      self.assertIn(root, toolchain.PrecompiledHeader._failed)
    toolchain.PrecompiledHeader._failed.discard(root)

  def test_closure(self):
    '''
    The digest covers the headers the generated code includes and no other:
    the include closure of curryrt/curryrt.hpp.  An edit to a header outside it,
    one the runtime library alone uses (the equality of graphs, the walks,
    the bytecode of the interpreter), leaves the digest as it is, so no
    module is compiled again.  An edit to a header inside it (the node
    layout, the info table, the status protocol of the scheduler) gives
    another digest, and an object stamped with the old one is stale.
    '''
    include = config.installed_path('include')
    root = os.path.join(self.tmpdir, 'include')
    shutil.copytree(
        os.path.join(include, 'curryrt'), os.path.join(root, 'curryrt')
      , ignore=shutil.ignore_patterns('*.gch')
      )
    def relative(paths, base):
      return [os.path.relpath(path, base) for path in paths]
    inside = relative(toolchain.runtime_headers(root), root)
    self.assertEqual(inside, relative(toolchain.runtime_headers(), include))
    self.assertEqual(inside, sorted(inside))
    every = sorted(
        os.path.relpath(os.path.join(dirpath, name), root)
        for dirpath, _, filenames in os.walk(os.path.join(root, 'curryrt'))
        for name in filenames if name.endswith(('.hpp', '.hxx'))
      )
    outside = sorted(set(every) - set(inside))
    layout = [
        'curryrt/graph/node.hpp', 'curryrt/graph/infotable.hpp', 'curryrt/state/rts.hpp'
      , 'curryrt/module.hpp'
      ]
    for name in ['curryrt/curryrt.hpp'] + layout:
      self.assertIn(name, inside)
    # The headers of the runtime's own.  The issue (#44) names the split; a
    # header that joins the closure again widens every rebuild.
    for name in [
        'curryrt/graph/equality.hpp', 'curryrt/graph/walk.hpp', 'curryrt/icurry.hpp'
      , 'curryrt/inspect.hpp', 'curryrt/utf8.hpp'
      ]:
      self.assertIn(name, outside)
    digest = toolchain.runtime_digest(root)
    self.assertEqual(digest, toolchain.runtime_digest())
    # An edit to every header outside the closure, and a new header that
    # nothing includes: the same list and the same digest.
    for name in outside:
      with open(os.path.join(root, name), 'a') as stream:
        stream.write('// an edit outside the closure\n')
    internal = os.path.join(root, 'curryrt', 'graph', 'internal.hpp')
    with open(internal, 'w') as stream:
      stream.write('#pragma once\n')
    toolchain.runtime_digest.cache_clear()
    self.assertEqual(toolchain.runtime_digest(root), digest)
    self.assertEqual(relative(toolchain.runtime_headers(root), root), inside)
    # An edit to each header of the layout: another digest each time, and
    # an object stamped with the old digest is stale under an installation
    # whose include directory holds the edited headers.
    name = self.build(9)
    sofile = self.cached_file(name, '.so')
    old = self.cpp2so.read_stamp(sofile)
    self.assertEqual(old, toolchain.object_digest(self.cpp2so.flavor, root))
    seen = {digest}
    for header in layout:
      with open(os.path.join(root, header), 'a') as stream:
        stream.write('// an edit inside the closure\n')
      toolchain.runtime_digest.cache_clear()
      changed = toolchain.runtime_digest(root)
      self.assertNotIn(changed, seen)
      seen.add(changed)
      with self.installed_include(root):
        self.assertEqual(toolchain.runtime_digest(), changed)
        self.assertNotEqual(self.cpp2so.digest(), old)
        self.assertNotIn(old, self.cpp2so.accepted_digests())
        self.assertTrue(self.cpp2so.is_stale(sofile))
        self.assertEqual(self.prerequisite(name), self.cached_file(name, '.cpp'))
      self.assertEqual(self.cpp2so.digest(), old)
    self.assertFalse(self.cpp2so.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), sofile)

  def test_compiler_lists_no_other_header(self):
    '''
    The cross-check of the scan: the headers the compiler reads for the
    includes of a generated module, under the flags of each flavor (g++
    -MM), are all in runtime_headers.  So a header the scan would miss
    fails here, not at a user whose stale module loads.  A header the scan
    lists and the compiler does not is included under a condition (#ifdef),
    which the scan counts and the compiler, without the macro, does not.
    The generated file includes the roots of the scan and no other header
    of the runtime, and the precompiled header is the first root.
    '''
    name = self.build(3)
    with open(self.cached_file(name, '.cpp')) as stream:
      includes = re.findall(
          r'^#include "(curryrt/[^"]+)"', stream.read(), re.MULTILINE
        )
    self.assertEqual(includes, list(compiler.RUNTIME_INCLUDES))
    self.assertEqual(
        toolchain.PrecompiledHeader.HEADER.replace(os.sep, '/'), includes[0]
      )
    include = os.path.normpath(config.installed_path('include'))
    def relative(path):
      return os.path.relpath(os.path.normpath(path), include)
    headers = toolchain.runtime_headers()
    scanned = set(map(relative, headers))
    conditional = set(map(relative, conditional_includes(headers, include)))
    for flavor in 'release', 'debug':
      flags = ['-I' + include, '-fPIC', '-std=c++17']
      flags += toolchain.flavor_flags(flavor) + toolchain.gc_flags()
      listed = set()
      for root in compiler.RUNTIME_INCLUDES:
        header = os.path.join(include, *root.split('/'))
        cmd = [config.cxx_tool(), '-MM', '-x', 'c++'] + flags + [header]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for token in proc.stdout.replace('\\\n', ' ').split():
          if token.endswith(':'):
            continue
          path = relative(token)
          if not path.startswith('..'):
            listed.add(path)
      for name in [
          'curryrt/curryrt.hpp', 'curryrt/graph/node.hpp', 'curryrt/graph/infotable.hpp'
        , 'curryrt/state/rts.hpp'
        ]:
        self.assertIn(name, listed, flavor)
      self.assertEqual(
          sorted(listed - scanned), []
        , 'the scan misses headers the compiler reads (%s)' % flavor
        )
      self.assertLessEqual(
          scanned - listed, conditional
        , 'the scan lists headers the compiler does not read and no '
          'condition explains (%s)' % flavor
        )

  def test_second_process_compiles_nothing(self):
    '''
    A process that imports a module compiled by an earlier process runs no
    compiler: not for the module, not for the Prelude, not for the header.
    '''
    module = self.compile_module(5)
    code = '\n'.join([
        'import cytest, curry, json'
      , 'from curry.toolchain import _system'
      , 'commands = []'
      , 'pexec = _system.pexec'
      , 'def counting_pexec(cmd, *args, **kwds):'
      , '  commands.append(cmd)'
      , '  return pexec(cmd, *args, **kwds)'
      , '_system.pexec = counting_pexec'
      , 'module = curry.import_(%r, path=%r)'
            % (module.__name__, [self.srcdir] + curry.path)
      , 'value = list(curry.eval(module.goal))'
      , 'print(json.dumps([commands, value]))'
      ])
    proc = cytest.run_in_subprocess(code, timeout=300)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    commands, value = json.loads(proc.stdout.strip().splitlines()[-1])
    self.assertEqual(commands, [])
    self.assertEqual(value, [5])

def undefined_symbols(path):
  '''The undefined dynamic symbols of a shared object, without versions.'''
  proc = subprocess.run(
      ['nm', '-D', '-u', path], capture_output=True, text=True, check=True
    )
  return set(
      line.split()[-1].split('@')[0]
      for line in proc.stdout.splitlines() if line.strip()
    )

# A synthetic ICurry description with two public functions: ``goal`` returns
# the integer ``value``, and ``uses`` calls ``callee`` with ``args`` (JSON
# expressions, comma-separated) and is never evaluated.  The call keeps a
# symbol of the module of the callee in the object, so the object binds to
# that module when it loads.  The linker records every import among the
# needed libraries whether or not a symbol is taken (toolchain.LINK_FLAGS
# pins --no-as-needed).  A callee that is ``uses`` itself, or a recursive
# function of the Prelude, is not inlined away.
CALLING_JSON = (
    '{"__class__":"IProg","name":"%(name)s","imports":[%(imports)s]'
    ',"types":[],"functions":[{"__class__":"IFunction","name":"%(name)s.goal"'
    ',"arity":0,"vis":{"__class__":"Public"},"needed":[],"body":{"__class__":'
    '"IFuncBody","block":{"__class__":"IBlock","vardecls":[],"assigns":[]'
    ',"stmt":{"__class__":"IReturn","expr":{"__class__":"ILit","lit":'
    '{"__class__":"IInt","value":%(value)d}}}}}}'
    ',{"__class__":"IFunction","name":"%(name)s.uses"'
    ',"arity":0,"vis":{"__class__":"Public"},"needed":[],"body":{"__class__":'
    '"IFuncBody","block":{"__class__":"IBlock","vardecls":[],"assigns":[]'
    ',"stmt":{"__class__":"IReturn","expr":{"__class__":"IFCall"'
    ',"name":"%(callee)s","exprs":[%(args)s]}}}}}],"aliases":[]}'
  )
INT_LITERAL = '{"__class__":"ILit","lit":{"__class__":"IInt","value":%d}}'

# A child process that imports a module from a directory with the compiler
# of the toolchain counted, and prints the commands, the value, the source
# file and the object of the module, and the compile seconds, as JSON.
COUNTING_IMPORT = '\n'.join([
    'import cytest, curry, json, os'
  , 'from curry.objects.handle import getHandle'
  , 'from curry.toolchain import _system'
  , 'commands = []'
  , 'pexec = _system.pexec'
  , 'def counting_pexec(cmd, *args, **kwds):'
  , '  commands.append(cmd)'
  , '  return pexec(cmd, *args, **kwds)'
  , '_system.pexec = counting_pexec'
  , 'module = curry.import_(%(name)r, path=%(currypath)r)'
  , 'value = list(curry.eval(module.goal))'
  , 'print(json.dumps(['
  , '    commands, value, module.__file__, getHandle(module).sofilename'
  , '  , curry.stats()["compile"]'
  , '  ]))'
  ])

def dynamic_names(dynamic):
  '''Every name of a dynamic section: the NEEDED entries, the SONAME and the paths.'''
  names = list(dynamic.needed)
  names += [n for n in (dynamic.soname, dynamic.rpath, dynamic.runpath) if n]
  return names

class TestPortableObjects(ToolchainTestCase):
  '''
  A compiled object names no path, so it serves any tree (format 13 of the
  generated code).  The object has a SONAME, "sprite-<module>.so.<format>"
  (toolchain.soname), and names the objects of its imports by their
  SONAMEs; the loader imports those modules before it opens the object, so
  the dynamic linker finds each name mapped.  The record names a source
  outside the installation relative to the directory of the object.  So a
  copy of a tree with its products loads them at another path, and the
  product cache serves a second tree (unit_product_cache.py).
  '''
  def setUp(self):
    super().setUp()
    self.plan = plans.makeplan(
        cytest.raw.interp(), plans.MAKE_ALL
      )
    self.cpp2so = toolchain.Cpp2So(cytest.raw.interp())

  def write_calling_json(self, value, imported=None, callee=None, args=()):
    '''
    The JSON of a module whose ``uses`` calls ``callee`` (see CALLING_JSON);
    by default itself.  With ``imported`` the module imports that module
    besides the Prelude.  Returns the name of the module.
    '''
    name = 'ToolchainTest%d' % next(self.counter)
    imports = ['Prelude'] + ([imported] if imported else [])
    text = CALLING_JSON % {
        'name': name, 'value': value
      , 'imports': ', '.join('"%s"' % i for i in imports)
      , 'callee': callee or name + '.uses'
      , 'args': ', '.join(INT_LITERAL % a for a in args)
      }
    cytest.write_module_image(self.cached_file(name, '.img'), text)
    return name

  def on_curry_path(self, directory):
    '''
    Puts ``directory`` on curry.path for the test: the compile step imports
    the imports of a module from there.
    '''
    curry.path.insert(0, directory)
    def remove():
      if directory in curry.path:
        curry.path.remove(directory)
    self.addCleanup(remove)

  def counting_import(self, name, currypath, env=None):
    '''Imports ``name`` in a child process; see COUNTING_IMPORT.'''
    code = COUNTING_IMPORT % {'name': name, 'currypath': currypath}
    with mock.patch.dict(os.environ, env or {}):
      proc = cytest.run_in_subprocess(code, timeout=300)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    return json.loads(proc.stdout.strip().splitlines()[-1])

  def test_soname_form(self):
    '''The form of the SONAME, and the names that are not one.'''
    self.assertEqual(
        toolchain.soname('Data.List')
      , 'sprite-Data.List.so.%d' % compiler.FORMAT_VERSION
      )
    self.assertEqual(toolchain.soname('Prelude', 12), 'sprite-Prelude.so.12')
    self.assertEqual(toolchain.module_of_soname('sprite-Data.List.so.13'), 'Data.List')
    self.assertEqual(toolchain.module_of_soname('sprite-intmath065.so.13'), 'intmath065')
    self.assertEqual(toolchain.module_of_soname('sprite-Data.so.so.13'), 'Data.so')
    for name in [
        'libcurryrt.so', 'libstdc++.so.6', 'libgcc_s.so.1', 'libc.so.6', 'libm.so.6'
      , 'Prelude.so.13', 'sprite-.so.13', 'sprite-X.so.1a', 'sprite-X.so'
      , 'sprite-a/b.so.13', 'sprite-a-b.so.13', ''
      ]:
      self.assertIsNone(toolchain.module_of_soname(name), name)

  def test_object_names_no_path(self):
    '''
    The SONAME of the object and its NEEDED entries, read from the dynamic
    section and checked against readelf when it is installed; the header
    of the generated file; and the record of the source, relative to the
    object.  No absolute path in either file.
    '''
    name = self.write_calling_json(21, callee='Prelude.foldr', args=(1, 2, 3))
    module = self.import_module(name)
    self.check_value(module, 21)
    sofile = self.cached_file(name, '.so')
    cppfile = self.cached_file(name, '.cpp')
    dynamic = elf.read_dynamic(sofile)
    self.assertEqual(dynamic.soname, toolchain.soname(name))
    self.assertIn(toolchain.soname('Prelude'), dynamic.needed)
    self.assertIn('libcurryrt.so', dynamic.needed)
    self.assertIsNone(dynamic.rpath)
    self.assertIsNone(dynamic.runpath)
    for entry in dynamic_names(dynamic):
      self.assertNotIn(os.sep, entry)
    self.assertEqual(loader.needed_modules(sofile), ['Prelude'])
    if shutil.which('readelf') is not None:
      out = subprocess.run(
          ['readelf', '-d', sofile], capture_output=True, text=True, check=True
        ).stdout
      def entries(tag):
        return [
            line.split('[', 1)[1].rstrip().rstrip(']')
            for line in out.splitlines() if '(%s)' % tag in line
          ]
      self.assertEqual(entries('NEEDED'), dynamic.needed)
      self.assertEqual(entries('SONAME'), [dynamic.soname])
      self.assertEqual(entries('RPATH') + entries('RUNPATH'), [])
    # The header and the record of the generated file.
    text = cytest.readfile(cppfile)
    self.assertIn('// MODULE: %s\n' % name, text)
    self.assertIn('/*filename */ "../../%s.curry"' % name, text)
    self.assertNotIn(self.tmpdir, text)
    self.assertNotIn(os.path.realpath(self.tmpdir), text)
    self.assertNotIn(config.prefix(), text)
    # The loader resolves the record from the object: the module names the
    # source beside the product directory.
    self.assertEqual(module.__file__, os.path.join(self.srcdir, name + '.curry'))
    self.assertEqual(getHandle(module).sofilename, sofile)
    self.assertEqual(
        getHandle(module).icurry.metadata['cxx.shlib'].bom.filename
      , '../../%s.curry' % name
      )

  def test_record_forms(self):
    '''The two forms of the record and their resolution.'''
    source_file_name = compiler._source_file_name
    installed = config.installed_path('curry', 'lib', 'Prelude.curry')
    self.assertEqual(
        source_file_name(installed), os.path.join('curry', 'lib', 'Prelude.curry')
      )
    outside = os.path.join(self.srcdir, 'M.curry')
    self.assertEqual(source_file_name(outside), os.path.join('..', '..', 'M.curry'))
    packaged = os.path.join(self.srcdir, 'Pkg', 'M.curry')
    self.assertEqual(source_file_name(packaged), os.path.join('..', '..', 'M.curry'))
    sofile = os.path.join(self.subdir, 'M.so')
    self.assertEqual(loader.source_file('../../M.curry', sofile), outside)
    self.assertEqual(
        loader.source_file('./M.curry', sofile), os.path.join(self.subdir, 'M.curry')
      )
    self.assertEqual(
        loader.source_file(os.path.join('curry', 'lib', 'Prelude.curry'), sofile), installed
      )
    self.assertEqual(loader.source_file(outside, sofile), outside)
    self.assertIsNone(loader.source_file('', sofile))
    self.assertIsNone(loader.source_file(None, sofile))
    # An object outside a product directory: an object-relative record
    # names no file of the module, and the module has no source file.
    elsewhere = os.path.join(self.tmpdir, 'out', 'M.so')
    self.assertIsNone(loader.source_file('../../M.curry', elsewhere))
    self.assertIsNone(loader.source_file('./M.curry', elsewhere))
    self.assertEqual(
        loader.source_file(os.path.join('curry', 'lib', 'Prelude.curry'), elsewhere)
      , installed
      )
    self.assertEqual(loader.source_file(outside, elsewhere), outside)
    # A file given by a relative path: the record is relative to the object
    # of that file, under the same directory.
    self.assertEqual(source_file_name('M.curry'), os.path.join('..', '..', 'M.curry'))

  def test_installed_library_names_no_path(self):
    '''
    Every object of the installed library has the SONAME of its module and
    names its imports by their SONAMEs: no path in any entry.  The test
    reads the objects that are current for this installation.
    '''
    library = config.system_curry_path()
    objects = []
    for dirpath, dirnames, filenames in os.walk(library):
      if os.path.basename(dirpath) != config.intermediate_subdir():
        continue
      for filename in filenames:
        if filename.endswith('.so'):
          objects.append(os.path.join(dirpath, filename))
    objects = [so for so in objects if self.cpp2so.stamp_is_current(so)]
    if not objects:
      self.skipTest('the installed library has no current object')
    for sofile in sorted(objects):
      dynamic = elf.read_dynamic(sofile)
      modulename = toolchain.module_of_soname(dynamic.soname or '')
      self.assertIsNotNone(modulename, sofile)
      self.assertEqual(
          modulename.rsplit('.', 1)[-1], os.path.basename(sofile)[:-3], sofile
        )
      self.assertEqual(dynamic.soname, toolchain.soname(modulename))
      for entry in dynamic_names(dynamic):
        self.assertNotIn(os.sep, entry, sofile)
      for imported in loader.needed_modules(sofile):
        self.assertTrue(curryname.isLegalModulename(imported), imported)
      # The NEEDED entries are the imports of the module, in the order of
      # the IMPORTS line of the generated file (toolchain.LINK_FLAGS).
      cppfile = sofile[:-3] + '.cpp'
      if os.path.isfile(cppfile):
        self.assertEqual(
            loader.needed_modules(sofile), self.cpp2so._importedModules(cppfile)
          , sofile
          )
      if modulename == 'Data.List':
        self.assertIn(toolchain.soname('Prelude'), dynamic.needed)
        self.assertIn('Prelude', loader.needed_modules(sofile))

  def test_loads_from_a_copy_of_the_tree(self):
    '''
    A copy of the tree with its products at another path: the object loads
    from the copy, nothing is compiled, and the module names the source of
    the copy.  The stamp of the copy is rewritten through a build prefix
    first, as a package manager rewrites the stamps of a relocated package,
    and names this installation again.
    '''
    module = self.compile_module(22)
    name = module.__name__
    copy = os.path.join(self.tmpdir, 'copy', 'src')
    shutil.copytree(self.srcdir, copy)
    subdir = os.path.join(copy, '.curry', config.intermediate_subdir())
    sofile = os.path.join(subdir, name + '.so')
    for suffix in ['.img', '.cpp', '.so', '.so.abi']:
      self.assertTrue(os.path.isfile(os.path.join(subdir, name + suffix)))
    # The rewrite of the manager.
    digest = self.cpp2so.digest()
    build_prefix = os.path.join(self.tmpdir, 'bld', 'opt', 'sprite')
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('%s\n%s\n' % (digest, build_prefix) + self.import_stamp(sofile))
    self.assertTrue(self.cpp2so.is_stale(sofile))
    text = cytest.readfile(self.cpp2so.stampfile(sofile))
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write(text.replace(build_prefix, toolchain.installation_path()))
    self.assertFalse(self.cpp2so.is_stale(sofile))
    # This interpreter retains the original generation under the loaded name.
    self.assertEqual(_findcurry.currentfile(self.plan, name, [copy]),
                     self.cached_file(name, '.so'))
    # The import in a child: the runtime of this process holds the library
    # of the module under its first path.
    before = os.stat(sofile).st_mtime_ns
    commands, value, source, loaded, seconds = self.counting_import(
        name, [copy] + curry.path
      , env={'SPRITE_INTERPRETER_FLAGS': 'backend:cxx,interpret:off'}
      )
    self.assertEqual(commands, [])
    self.assertEqual(value, [22])
    self.assertEqual(source, os.path.join(copy, name + '.curry'))
    self.assertEqual(loaded, sofile)
    self.assertEqual(seconds, 0)
    self.assertEqual(os.stat(sofile).st_mtime_ns, before)

  def test_load_imports_the_needed_modules_first(self):
    '''
    curry.load of an object: the modules its NEEDED entries name are
    imported first, each from its object, and then the object opens; the
    dynamic linker finds each name mapped.  An import that runs without an
    object is an error of the loader, not a message of the dynamic linker.
    The child runs under interpret:new, so an import without an object is
    interpreted, not compiled.
    '''
    first = self.write_calling_json(23)
    second = self.write_calling_json(24, imported=first, callee=first + '.uses')
    self.on_curry_path(self.srcdir)
    sofile = makecurry(self.plan, second, [self.srcdir])
    self.assertEqual(sofile, self.cached_file(second, '.so'))
    # The linker records every import, in the order of the IMPORTS line
    # (toolchain.LINK_FLAGS).
    self.assertEqual(loader.needed_modules(sofile), ['Prelude', first])
    self.assertTrue(os.path.isfile(self.cached_file(first, '.so')))
    code = '\n'.join([
        'import cytest, curry, json, os, sys'
      , 'from curry.objects.handle import getHandle'
      , 'curry.path.insert(0, %r)' % self.srcdir
      , 'M = curry.load(%r)' % sofile
      , 'value = list(curry.eval(M.goal))'
      , 'first = curry.modules[%r]' % first
      , 'print(json.dumps([value, getHandle(first).sofilename, getHandle(M).sofilename]))'
      , 'curry.reset()'
      , 'curry.path.insert(0, %r)' % self.srcdir
      # Without its object and its generated file the first module is
      # interpreted from its image under new (with the file, new compiles
      # it again; section 4 of tests/README).
      , 'os.unlink(%r)' % self.cached_file(first, '.so')
      , 'os.unlink(%r)' % self.cpp2so.stampfile(self.cached_file(first, '.so'))
      , 'os.unlink(%r)' % self.cached_file(first, '.cpp')
      , 'try:'
      , '  curry.load(%r)' % sofile
      , 'except curry.exceptions.LoadError as exc:'
      , '  print(json.dumps(str(exc)))'
      , 'else:'
      , '  print(json.dumps("no error"))'
      ])
    with mock.patch.dict(
        os.environ, {'SPRITE_INTERPRETER_FLAGS': 'backend:cxx,interpret:new'}
      ):
      proc = cytest.run_in_subprocess(code, timeout=300)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    lines = proc.stdout.strip().splitlines()
    value, first_object, second_object = json.loads(lines[-2])
    self.assertEqual(value, [24])
    self.assertEqual(first_object, self.cached_file(first, '.so'))
    self.assertEqual(second_object, sofile)
    message = json.loads(lines[-1])
    self.assertIn('runs without a compiled object', message)
    self.assertIn(first, message)
    self.assertNotIn('cannot open shared object file', proc.stderr)

  def test_needed_entries_are_the_imports(self):
    '''
    The NEEDED entries name every import, whether or not the object takes
    a symbol from it: the link line pins --no-as-needed
    (toolchain.LINK_FLAGS), so the form does not depend on the default of
    the toolchain.  The module here imports a module and never calls it.
    '''
    first = self.write_calling_json(31)
    second = self.write_calling_json(32, imported=first)
    self.on_curry_path(self.srcdir)
    sofile = makecurry(self.plan, second, [self.srcdir])
    self.assertEqual(
        self.cpp2so._importedModules(self.cached_file(second, '.cpp'))
      , ['Prelude', first]
      )
    self.assertEqual(loader.needed_modules(sofile), ['Prelude', first])
    self.assertIn('-Wl,--no-as-needed', toolchain.LINK_FLAGS)
    self.assertIn(
        '-Wl,--no-as-needed'
      , list(self.cpp2so._compileCommand(self.cached_file(second, '.cpp'), sofile))
      )

  def test_object_without_its_generated_file(self):
    '''
    An object without its generated file (sprite-make --tidy removes the
    file).  The plan reads the imports of the object from its NEEDED
    entries: with the stamps in place the module and its import load from
    their objects, and nothing is compiled; when the stamp of the import
    is gone, under interpret:new the import is interpreted, and so is the
    importer (Cpp2So.import_lacks_an_object), with no error.  Before, the
    plan trusted an object without its file, and the loader raised
    LoadError for the interpreted import.
    '''
    first = self.write_calling_json(33)
    second = self.write_calling_json(34, imported=first, callee=first + '.uses')
    self.on_curry_path(self.srcdir)
    sofile = makecurry(self.plan, second, [self.srcdir])
    first_sofile = self.cached_file(first, '.so')
    for name in [first, second]:
      os.unlink(self.cached_file(name, '.cpp'))
    self.assertFalse(self.cpp2so.import_lacks_an_object(sofile))
    # The child imports the import through curry.path (the plan imports
    # the imports of an object from there), so the directory goes on it.
    env = {
        'SPRITE_INTERPRETER_FLAGS': 'backend:cxx,interpret:new'
      , 'CURRYPATH': os.pathsep.join(
            [self.srcdir] + os.environ.get('CURRYPATH', '').split(os.pathsep)
          )
      }
    commands, value, source, loaded, seconds = self.counting_import(
        second, [self.srcdir] + curry.path, env=env
      )
    self.assertEqual(commands, [])
    self.assertEqual(value, [34])
    self.assertEqual(loaded, sofile)
    self.assertEqual(seconds, 0)
    # The import loses its stamp.
    os.unlink(self.cpp2so.stampfile(first_sofile))
    code = '\n'.join([
        'import cytest, curry, json'
      , 'from curry.objects.handle import getHandle'
      , 'M = curry.import_(%r, path=%r)' % (second, [self.srcdir])
      , 'value = list(curry.eval(M.goal))'
      , 'first = curry.modules[%r]' % first
      , 'print(json.dumps(['
      , '    value, getHandle(first).sofilename, getHandle(M).sofilename'
      , '  ]))'
      ])
    with mock.patch.dict(os.environ, env):
      proc = cytest.run_in_subprocess(code, timeout=300)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    value, first_object, second_object = json.loads(
        proc.stdout.strip().splitlines()[-1]
      )
    self.assertEqual(value, [34])
    self.assertIsNone(first_object)
    self.assertIsNone(second_object)
    self.assertNotIn('runs without a compiled object', proc.stderr)
    self.assertNotIn('cannot open shared object file', proc.stderr)
    # The objects stay for a later plan.
    self.assertTrue(os.path.isfile(sofile))
    self.assertTrue(os.path.isfile(first_sofile))

  def test_elf_reader(self):
    '''
    elf.read_dynamic finds the dynamic section through the program headers,
    as the dynamic linker does: an object whose section headers were
    stripped reads the same.  A file without program headers, or one that
    is not an ELF file, is a ValueError, not an empty result.
    '''
    module = self.compile_module(35)
    sofile = self.cached_file(module.__name__, '.so')
    dynamic = elf.read_dynamic(sofile)
    self.assertEqual(dynamic.soname, toolchain.soname(module.__name__))
    self.assertIn('libcurryrt.so', dynamic.needed)
    strip = shutil.which('strip')
    if strip is not None:
      helptext = subprocess.run(
          [strip, '--help'], capture_output=True, text=True
        ).stdout
      if '--strip-section-headers' in helptext:
        stripped = os.path.join(self.tmpdir, 'stripped.so')
        shutil.copy(sofile, stripped)
        subprocess.run(
            [strip, '--strip-section-headers', stripped], check=True
          )
        self.assertEqual(repr(elf.read_dynamic(stripped)), repr(dynamic))
    header = os.path.join(self.tmpdir, 'header.elf')
    with open(header, 'wb') as stream:
      stream.write(b'\x7fELF\x02\x01\x01' + bytes(57))
    with self.assertRaisesRegex(ValueError, 'no program headers'):
      elf.read_dynamic(header)
    with self.assertRaisesRegex(ValueError, 'not an ELF file'):
      elf.read_dynamic(self.cached_file(module.__name__, '.cpp'))
    with self.assertRaisesRegex(ValueError, 'not a 64-bit ELF file'):
      elf.read_dynamic(self.write_bytes('short.elf', b'\x7fELF\x01'))
    with self.assertRaises(OSError):
      elf.read_dynamic(os.path.join(self.tmpdir, 'missing.so'))

  def write_bytes(self, name, data):
    '''Writes ``data`` to a file of the test directory; returns its path.'''
    filename = os.path.join(self.tmpdir, name)
    with open(filename, 'wb') as stream:
      stream.write(data)
    return filename

  def test_object_compiled_elsewhere_has_no_source(self):
    '''
    A generated file compiled outside the product directory of its source
    (a file of curry.save compiled in another directory): the object
    loads, and the module has no source file, because the object-relative
    record names no file of the module (loader.source_file).  Before, the
    module named a file that does not exist.  The product cache is off in
    the child: the step keys its products by the source of the file, which
    an object outside a product directory has not.
    '''
    name = self.write_calling_json(36, callee='Prelude.foldr', args=(1, 2, 3))
    makecurry(self.plan, name, [self.srcdir])
    out = os.path.join(self.tmpdir, 'out')
    os.makedirs(out)
    cppfile = os.path.join(out, name + '.cpp')
    shutil.copy(self.cached_file(name, '.cpp'), cppfile)
    code = '\n'.join([
        'import cytest, curry, json'
      , 'from curry.backends.cxx import toolchain'
      , 'from curry.objects.handle import getHandle'
      , 'sofile = toolchain.Cpp2So(cytest.raw.interp())(%r, curry.path)' % cppfile
      , 'M = curry.load(sofile)'
      , 'value = list(curry.eval(M.goal))'
      , 'print(json.dumps([sofile, value, M.__file__, getHandle(M).sofilename]))'
      ])
    env = {
        'SPRITE_INTERPRETER_FLAGS': 'backend:cxx,interpret:off'
      , 'SPRITE_PRODUCT_CACHE': ''
      }
    with mock.patch.dict(os.environ, env):
      proc = cytest.run_in_subprocess(code, timeout=300)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    sofile, value, source, loaded = json.loads(
        proc.stdout.strip().splitlines()[-1]
      )
    self.assertEqual(sofile, os.path.join(out, name + '.so'))
    self.assertEqual(value, [36])
    self.assertIsNone(source)
    self.assertEqual(loaded, sofile)

@unittest.skipIf(shutil.which('nm') is None, 'nm is not installed')
class TestFlavor(ToolchainTestCase):
  '''
  Generated code comes in two flavors.  The release flavor drops the
  assertions, the stack protector, and the procedure linkage table.  The
  debug flavor keeps the assertions.  A module follows the flavor of the
  installed runtime unless the interpreter flag ``debug`` is set.  The stamp
  of an object names its flavor.  Before this, the optimized build kept its
  assertions: neither Make.config nor the toolchain said -DNDEBUG.
  '''
  ASSERT = '__assert_fail'
  STACK_CHECK = '__stack_chk_fail'
  RELEASE_FLAGS = [
      '-O3', '-DNDEBUG', '-fno-stack-protector', '-fno-plt'
    , '-Wl,-Bsymbolic-functions'
    ]

  def setUp(self):
    super().setUp()
    self.plan = plans.makeplan(
        cytest.raw.interp(), plans.MAKE_ALL
      )
    self.cpp2so = toolchain.Cpp2So(cytest.raw.interp())

  def prerequisite(self, name):
    return _findcurry.currentfile(self.plan, name, [self.srcdir])

  def compile_command(self, cpp2so, name):
    cpp = self.cached_file(name, '.cpp')
    out = os.path.join(self.tmpdir, 'probe.so')
    return list(cpp2so._compileCommand(cpp, out))

  def build(self, value):
    '''Builds the object of a module without loading it.  Returns its name.'''
    name = self.write_image(value)
    sofile = makecurry(self.plan, name, [self.srcdir])
    self.assertEqual(sofile, self.cached_file(name, '.so'))
    return name

  def test_installed_runtime(self):
    '''
    The installation names its flavor.  The runtime library and the Prelude
    the stage compiled are of that flavor: no assertion and no stack check
    in a release build, assertions in a debug build.
    '''
    flavor = config.cxx_flavor()
    self.assertIn(flavor, config.CXX_FLAVORS)
    filename = config.installed_path('sysconfig', 'cxx_flavor')
    self.assertEqual(cytest.readfile(filename).strip(), flavor)
    prelude = self.cpp2so._sofilename('Prelude')
    self.assertEqual(
        self.cpp2so.read_stamp(prelude), toolchain.object_digest(flavor)
      )
    for path in config.curryrt_lib(), prelude:
      symbols = undefined_symbols(path)
      if flavor == 'release':
        self.assertNotIn(self.ASSERT, symbols, path)
        self.assertNotIn(self.STACK_CHECK, symbols, path)
      else:
        self.assertIn(self.ASSERT, symbols, path)

  def test_installed_flavor_file(self):
    '''
    The file sysconfig/cxx_flavor decides.  An installation without the
    file, one staged before the flavors existed, is a release build.
    '''
    root = os.path.join(self.tmpdir, 'install')
    os.makedirs(os.path.join(root, 'sysconfig'))
    variable = config._cxx_flavor
    saved = variable.value
    try:
      with mock.patch.object(
          config, 'installed_path', lambda *parts: os.path.join(root, *parts)
        ):
        variable.value = None
        self.assertEqual(config.cxx_flavor(), 'release')
        cases = [
            ('debug\n', 'debug'), ('release\n', 'release'), ('\n', 'release')
          , ('fast\n', 'release')
          ]
        filename = os.path.join(root, 'sysconfig', 'cxx_flavor')
        for text, flavor in cases:
          with open(filename, 'w') as stream:
            stream.write(text)
          variable.value = None
          self.assertEqual(config.cxx_flavor(), flavor, text)
    finally:
      variable.value = saved

  def test_digest(self):
    '''
    The digest of an object follows the headers and the flavor.  The flavor
    of the installation is the default.  Another installed flavor, after a
    stage of the other build, makes an object stale.
    '''
    release = toolchain.object_digest('release')
    debug = toolchain.object_digest('debug')
    for digest in release, debug:
      self.assertRegex(digest, r'^[0-9a-f]{16}$')
    self.assertNotEqual(release, debug)
    self.assertNotEqual(release, toolchain.runtime_digest())
    self.assertNotEqual(debug, toolchain.runtime_digest())
    self.assertEqual(
        toolchain.object_digest(), toolchain.object_digest(config.cxx_flavor())
      )
    self.assertEqual(
        toolchain.object_digest('release', config.installed_path('include'))
      , release
      )
    self.assertRaises(KeyError, toolchain.object_digest, 'fast')
    self.assertEqual(toolchain.flavor_flags('debug'), ['-O0', '-g'])
    for flag in self.RELEASE_FLAGS[:-1]:
      self.assertIn(flag, toolchain.flavor_flags('release'))
    name = self.build(1)
    sofile = self.cached_file(name, '.so')
    self.assertEqual(self.cpp2so.read_stamp(sofile), self.cpp2so.digest())
    self.assertFalse(self.cpp2so.is_stale(sofile))
    other = 'debug' if config.cxx_flavor() == 'release' else 'release'
    with mock.patch.object(config, 'cxx_flavor', lambda: other):
      self.assertEqual(
          toolchain.object_digest(), toolchain.object_digest(other)
        )
      if not curry.flags['debug']:
        self.assertEqual(self.cpp2so.flavor, other)
        self.assertTrue(self.cpp2so.is_stale(sofile))
        self.assertEqual(
            self.prerequisite(name), self.cached_file(name, '.cpp')
          )
    self.assertFalse(self.cpp2so.is_stale(sofile))
    # The digest does not name the installation: two installations of one
    # runtime give one digest, so the product cache can serve both and a
    # relocated package keeps its objects.  The installation is the second
    # line of the stamp, as text, and that line decides (TestAbiStamp).
    installation = toolchain.installation_path()
    self.assertEqual(installation, os.path.realpath(config.prefix()))
    elsewhere = os.path.join(self.tmpdir, 'elsewhere')
    include = config.installed_path('include')
    with mock.patch.object(config, 'prefix', lambda: elsewhere):
      self.assertEqual(toolchain.object_digest('release', include), release)
      self.assertEqual(toolchain.object_digest('debug', include), debug)
      self.assertEqual(toolchain.installation_path(), os.path.realpath(elsewhere))
    self.assertRaises(TypeError, toolchain.object_digest, prefix=elsewhere)
    # The compiler of the build and the format of the generated code are
    # in the digest (the decision of issue #100).  The compiler is the
    # record of the build (sysconfig/cxx_compiler), one line: a version
    # and a target.
    recorded = config.cxx_compiler()
    self.assertIsInstance(recorded, str)
    if config.cxx_tool() is not None:
      self.assertRegex(recorded, r'^\S+ \S+$')
    with mock.patch.object(config, 'cxx_compiler', lambda: 'other 1.0'):
      self.assertNotEqual(toolchain.object_digest('release'), release)
      self.assertNotEqual(toolchain.object_digest('debug'), debug)
    with mock.patch.object(compiler, 'FORMAT_VERSION', compiler.FORMAT_VERSION + 1):
      self.assertNotEqual(toolchain.object_digest('release'), release)
    self.assertEqual(toolchain.object_digest('release'), release)
    link = os.path.join(self.tmpdir, 'install-link')
    os.symlink(installation, link)
    with mock.patch.object(config, 'prefix', lambda: link):
      self.assertEqual(toolchain.installation_path(), installation)
    # The text: the right digest with another installation is a hand copy,
    # stale; the digest alone, a stamp of the old form, is stale; the stamp
    # this step writes is current.
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write('%s\n%s\n' % (self.cpp2so.digest(), elsewhere))
    self.assertEqual(self.cpp2so.read_stamp(sofile), self.cpp2so.digest())
    self.assertTrue(self.cpp2so.is_stale(sofile))
    with open(self.cpp2so.stampfile(sofile), 'w') as stream:
      stream.write(self.cpp2so.digest() + '\n')
    self.assertTrue(self.cpp2so.is_stale(sofile))
    self.cpp2so.write_stamp(sofile)
    self.assertEqual(
        self.cpp2so.read_stamp_lines(sofile), (self.cpp2so.digest(), installation)
      )
    self.assertFalse(self.cpp2so.is_stale(sofile))

  @unittest.skipIf(
      config.cxx_flavor() != 'release' or curry.flags['debug']
    , 'needs a release installation and a session without the debug flag'
    )
  def test_release_flavor(self):
    '''
    Without the flag a module gets the release flags, imports no assertion
    and no stack check, and carries the release stamp.
    '''
    module = self.compile_module(2)
    self.assertEqual(self.cpp2so.flavor, 'release')
    cmd = self.compile_command(self.cpp2so, module.__name__)
    for flag in self.RELEASE_FLAGS:
      self.assertIn(flag, cmd)
    self.assertNotIn('-O0', cmd)
    self.assertNotIn('-g', cmd)
    sofile = self.cached_file(module.__name__, '.so')
    symbols = undefined_symbols(sofile)
    self.assertNotIn(self.ASSERT, symbols)
    self.assertNotIn(self.STACK_CHECK, symbols)
    self.assertEqual(
        self.cpp2so.read_stamp(sofile), toolchain.object_digest('release')
      )
    self.assertEqual(
        self.cpp2so.accepted_digests(), {toolchain.object_digest('release')}
      )

  @cytest.with_flags(backend='cxx', debug=True, interpret='off')
  def test_debug_flag(self):
    '''
    Under the flag a module gets the debug flags and keeps its assertions,
    and its stamp names the debug flavor.  The objects of the installation
    are kept: the Prelude is not compiled again.
    '''
    cpp2so = toolchain.Cpp2So(cytest.raw.interp())
    self.assertEqual(cpp2so.flavor, 'debug')
    self.assertEqual(cpp2so.digest(), toolchain.object_digest('debug'))
    self.assertEqual(
        cpp2so.accepted_digests()
      , {toolchain.object_digest(), toolchain.object_digest('debug')}
      )
    prelude = cpp2so._sofilename('Prelude')
    self.assertFalse(cpp2so.is_stale(prelude))
    module = self.compile_module(3)
    cmd = self.compile_command(cpp2so, module.__name__)
    self.assertIn('-O0', cmd)
    self.assertIn('-g', cmd)
    self.assertIn('-Wl,-Bsymbolic-functions', cmd)
    for flag in '-O3', '-DNDEBUG', '-fno-stack-protector':
      self.assertNotIn(flag, cmd)
    sofile = self.cached_file(module.__name__, '.so')
    self.assertIn(self.ASSERT, undefined_symbols(sofile))
    self.assertEqual(
        cpp2so.read_stamp(sofile), toolchain.object_digest('debug')
      )

  @unittest.skipIf(
      config.cxx_flavor() != 'release' or curry.flags['debug']
    , 'needs a release installation and a session without the debug flag'
    )
  def test_debug_object_is_compiled_again_without_the_flag(self):
    '''
    A session without the flag compiles an object of the debug flavor again,
    once.  A session with the flag keeps it, and keeps a release object too.
    '''
    name = self.build(4)
    sofile = self.cached_file(name, '.so')
    cppfile = self.cached_file(name, '.cpp')
    release = self.cpp2so
    # A step of the debug flavor on the interpreter of the session: the
    # staleness check imports the imports of a module (import_lacks_an_object).
    debug = toolchain.Cpp2So(types.SimpleNamespace(
        flags={'debug': True}, _import_=cytest.raw.interp()._import_
      , path=cytest.raw.interp().path
      ))
    self.assertEqual(release.flavor, 'release')
    self.assertEqual(debug.flavor, 'debug')
    # A release object serves both sessions.
    self.assertFalse(release.is_stale(sofile))
    self.assertFalse(debug.is_stale(sofile))
    # A debug object serves the debug session only.
    debug.write_stamp(sofile)
    self.assertEqual(
        release.read_stamp(sofile), toolchain.object_digest('debug')
      )
    self.assertFalse(debug.is_stale(sofile))
    self.assertTrue(release.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), cppfile)
    with capture_log('curry.backends.cxx.toolchain') as log:
      self.assertEqual(makecurry(self.plan, name, [self.srcdir]), sofile)
    log.checkMessages(self, info='Compiling %r' % sofile)
    self.assertEqual(
        release.read_stamp(sofile), toolchain.object_digest('release')
      )
    self.assertFalse(release.is_stale(sofile))
    self.assertEqual(self.prerequisite(name), sofile)
    self.check_value(self.import_module(name), 4)

class TestMissingCompiler(ToolchainTestCase):
  '''
  An installation without a C++ compiler (tools/cxx does not resolve) loads
  the objects that make stage compiled.  A module that needs a compile fails
  with an error that names the missing compiler.
  '''
  def test_compile_without_compiler(self):
    name = self.write_image(12)
    with mock.patch.object(config, 'cxx_tool', lambda cached=None: None):
      with self.assertRaises(exceptions.CompileError) as cm:
        self.import_module(name)
    self.assertIn('no C++ compiler', str(cm.exception))
    self.assertTrue(os.path.exists(self.cached_file(name, '.cpp')))
    self.assertFalse(os.path.exists(self.cached_file(name, '.so')))

  def test_prebuilt_object_loads_without_compiler(self):
    '''
    A new process without a compiler imports a module compiled by an earlier
    process, the Prelude included, and runs no command.
    '''
    module = self.compile_module(13)
    code = '\n'.join([
        'import cytest, curry, json'
      , 'from curry import config'
      , 'from curry.toolchain import _system'
      , 'config.cxx_tool = lambda cached=None: None'
      # The JIT backend is selected when the interpreter starts: the reset
      # selects it again without a compiler, as a process of an
      # installation without one does (interpret:all leaves the module
      # interpreted; no background compile is queued then).  The other
      # flags of the environment stay.
      , 'curry.reset(jit_backend="auto")'
      , 'def no_pexec(cmd, *args, **kwds):'
      , '  raise AssertionError("a command ran: %r" % (cmd,))'
      , '_system.pexec = no_pexec'
      , 'module = curry.import_(%r, path=%r)'
            % (module.__name__, [self.srcdir] + curry.path)
      , 'print(json.dumps(list(curry.eval(module.goal))))'
      ])
    proc = cytest.run_in_subprocess(code, timeout=300)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(json.loads(proc.stdout.strip().splitlines()[-1]), [13])


class TestCompileFlags(cytest.TestCase):
  def test_strict_aliasing_is_off(self):
    '''
    The generated code compiles with -fno-strict-aliasing: the node graph is
    read through the pointer union NodeU, and a rewritten node is overlaid
    with another struct (Node::forward_to), accesses the aliasing rules of
    C++ call unrelated.  GCC 14 for riscv64 kept a stale info tag without
    the flag (issue #170).
    '''
    flags = list(toolchain.Cpp2So(cytest.raw.interp())._cxxflags())
    self.assertIn('-fno-strict-aliasing', flags)
