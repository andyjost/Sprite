import cytest # from ./lib; must be first
import curry
from curry import config, icurry, interpreter, toolchain, utility
from curry.interpreter import flags as _flags
from curry.toolchain import plans
from curry.tools import make
from curry.toolchain import _productlock, _system
from curry.utility.binding import binding
from curry.utility.strings import ensure_str
from unittest import mock
import argparse, contextlib, errno, glob, io, itertools, json, os
import shutil, subprocess, sys, tempfile, threading, time, unittest

try:
  import fcntl
except ImportError:
  fcntl = None

OBJECT_SUFFIX = config.module_object_suffix()
SUBDIR = os.path.join('.curry', config.intermediate_subdir())

class TestMake(cytest.TestCase):
  '''Tests for the make-like features to generate ICurry and images.'''

  def test_make_one_keeps_plans_image(self):
    # The plan owns image validation, including accepting a compiled
    # product whose image has a different inline budget.
    args = argparse.Namespace(rewrite_flat=False, image=True)
    plan = object()
    with mock.patch.object(toolchain, 'makecurry', return_value='M.so') as build, \
         mock.patch('curry.backends.cxx.image.ensure') as ensure:
      make._make_one('sprite-make', plan, 'M', args, {})
    build.assert_called_once_with(plan, 'M', config.currypath(), is_sourcefile=False)
    ensure.assert_not_called()

  def test_filename_funcs(self):
    '''Checks derivation of intermediate file names.'''
    prefixes = ['', os.path.join('path', 'to'), os.path.join('a', 'b'), '.', '..']
    for prefix in prefixes:
      curry_file = os.path.join(prefix, 'foo.curry')
      icy_file   = os.path.join(prefix, SUBDIR, 'foo.icy')
      image_file  = os.path.join(prefix, SUBDIR, 'foo.img')
      py_file    = os.path.join(prefix, SUBDIR, 'foo.py')
      cpp_file   = os.path.join(prefix, SUBDIR, 'foo.cpp')
      so_file    = os.path.join(prefix, SUBDIR, 'foo' + OBJECT_SUFFIX)
      files = [
          curry_file, icy_file, image_file, py_file, cpp_file, so_file
        ]
      for file_ in files:
        self.assertEqual(toolchain.curryfilename(file_), curry_file)
        self.assertEqual(toolchain.icurryfilename(file_), icy_file)

  def test_make_icurry_and_image(self):
    '''Test the conversion from .curry to .icy.'''
    for input_file in glob.glob('data/importer/*.curry'):
      dirname, filename = os.path.split(input_file)
      stem = filename[:-6]
      with tempfile.TemporaryDirectory() as tmpdir:
        shutil.copy(input_file, tmpdir)
        curry_file = os.path.join(tmpdir, filename)
        # Build .icy.
        ret = toolchain.curry2icurry(curry_file, currypath=[], quiet=True)
        file_out = os.path.join(tmpdir, SUBDIR, stem + '.icy')
        self.assertTrue(os.path.exists(file_out))
        self.assertEqual(ret, file_out)
        # Repeat -- no exception.
        ret = toolchain.curry2icurry(curry_file, currypath=[], quiet=True)
        self.assertEqual(ret, file_out)

        from curry.backends.cxx import image
        product, _ = image.ensure(cytest.raw.interp(), file_out, [tmpdir])
        self.assertEqual(image.read(product)['name'], stem)

  def test_makecurry(self):
    '''Test the makecurry function.'''
    for input_file in glob.glob('data/importer/*.curry'):
      dirname, filename = os.path.split(input_file)
      stem = filename[:-6]
      plan_icy = plans.makeplan(
          cytest.raw.interp(), plans.MAKE_ICURRY
        )
      plan_image = plans.makeplan(
          cytest.raw.interp(), plans.MAKE_ICURRY | plans.MAKE_IMAGE
        )
      with tempfile.TemporaryDirectory() as tmpdir:
        shutil.copy(input_file, tmpdir)
        icy_file = os.path.join(tmpdir, SUBDIR, stem + '.icy')
        image_file = os.path.join(tmpdir, SUBDIR, stem + '.img')
        curry_file = os.path.join(tmpdir, filename)
        # Make .icy.
        ret = toolchain.makecurry(plan_icy, curry_file, is_sourcefile=True)
        self.assertTrue(os.path.exists(icy_file))
        self.assertTrue(ret.endswith('.icy'))
        # Repeat
        ret = toolchain.makecurry(plan_icy, curry_file, is_sourcefile=True)
        self.assertTrue(os.path.exists(icy_file))
        self.assertTrue(ret.endswith('.icy'))

        # Make .img.  Returns the module image name.
        ret = toolchain.makecurry(plan_image, curry_file, is_sourcefile=True)
        self.assertTrue(os.path.exists(image_file))
        self.assertEqual(ret, image_file)
        # Repeat
        ret = toolchain.makecurry(plan_image, curry_file, is_sourcefile=True)
        self.assertTrue(os.path.exists(image_file))
        self.assertEqual(ret, image_file)

  def test_explicit_namespace_directory(self):
    with tempfile.TemporaryDirectory() as directory:
      namespace = os.path.join(directory, 'Data')
      os.mkdir(namespace)
      code = "import os; os.environ['CURRYPATH'] = %r\n" % directory
      code += "from curry.tools import make\nmake.main('sprite-make', ['--icy', 'Data'])\n"
      child = cytest.run_in_subprocess(code, timeout=120)
      self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
      self.assertEqual(os.listdir(directory), ['Data'])
      self.assertEqual(os.listdir(namespace), [])

  def test_convert_icy(self):
    from curry.backends.cxx import image
    with tempfile.TemporaryDirectory() as directory:
      source = os.path.join(directory, 'hello.curry')
      shutil.copy('data/curry/hello.curry', source)
      icy = toolchain.curry2icurry(source, [])
      standalone = os.path.join(directory, 'hello.icy')
      shutil.copy(icy, standalone)
      shutil.copy(icy + '.imports', standalone + '.imports')
      for suffix in ('.fint', '.icurry'):
        shutil.copy(icy[:-4] + suffix, standalone[:-4] + suffix)
      icy = standalone
      make.main('sprite-make', ['--image', icy])
      self.assertEqual(image.read(icy[:-4] + '.img')['name'], 'hello')

  def test_sprite_make(self):
    '''Test the sprite-make program.'''
    makeprg = os.path.join(os.environ['SPRITE_HOME'], 'bin', 'sprite-make')
    def sprite_make(*args):
      return ensure_str(subprocess.check_output(tuple(cytest.tool_command([makeprg])) + args))

    self.assertEqual(sprite_make('--subdir'), SUBDIR)
    self.assertEqual(sprite_make('-S'), SUBDIR)

    maninfo = sprite_make('--man')
    self.assertEqual(sprite_make('-M'), maninfo)
    self.assertGreater(len(maninfo), 100)
    self.assertIn('Examples', maninfo)
    self.assertIn('CURRYPATH', maninfo)
    self.assertIn('SPRITE_LOG_LEVEL', maninfo)

    for input_file in glob.glob('data/importer/*.curry'):
      dirname, filename = os.path.split(input_file)
      stem = filename[:-6]
      with tempfile.TemporaryDirectory() as tmpdir:
        shutil.copy(input_file, tmpdir)
        curry_file = os.path.join(tmpdir, filename)
        icy_file = os.path.join(tmpdir, SUBDIR, stem + '.icy')
        image_file = os.path.join(tmpdir, SUBDIR, stem + '.img')

        sprite_make('--image', '-t', curry_file)
        self.assertTrue(os.path.exists(icy_file))
        self.assertTrue(os.path.exists(image_file))
        os.unlink(image_file)
        sprite_make(curry_file)
        self.assertTrue(os.path.exists(image_file))
        for option in ['--json', '-j', '-z', '-c']:
          with self.assertRaises(subprocess.CalledProcessError):
            sprite_make(option, curry_file)

  def test_sprite_make_so(self):
    '''
    --so runs the plan of the C++ backend to the shared object, and implies
    --cxx.  A second run compiles nothing.  The removed --py option is refused.
    The module comes from hand-written ICurry, so no front end runs.
    '''
    if config.cxx_tool() is None:
      self.skipTest('no C++ compiler is installed')
    name = 'MakeSoTest'
    with tempfile.TemporaryDirectory() as tmpdir:
      subdir = os.path.join(tmpdir, SUBDIR)
      os.makedirs(subdir)
      cytest.write_module_image(os.path.join(subdir, name + '.img'), cytest.json_module(name, 5))
      with binding(os.environ, 'CURRYPATH', tmpdir):
        make.main('sprite-make', ['--so', name])
        for suffix in ['.cpp', OBJECT_SUFFIX, OBJECT_SUFFIX + '.abi']:
          self.assertTrue(
              os.path.isfile(os.path.join(subdir, name + suffix)), suffix
            )
        # The object is current, so the second run calls no compiler.
        with mock.patch.object(
            _system, 'pexec', side_effect=AssertionError('a compiler ran')
          ):
          make.main('sprite-make', ['--so', name])
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
          with self.assertRaises(SystemExit):
            make.main('sprite-make', ['--so', '--py', name])
        self.assertIn('unrecognized arguments: --py', stderr.getvalue())

class TestJobs(cytest.TestCase):
  '''
  The --jobs option: the modules are made by child processes, the imports of
  a module before the module, and a module whose files are current gets no
  child.  The modules come from hand-written ICurry, so no Curry front
  end runs.  The target is the one of the backend under test.
  '''
  # The C++ runtime keeps one entry per module name, so every module built in
  # this process gets a new name.
  counter = itertools.count()

  def setUp(self):
    super().setUp()
    if config.cxx_tool() is None:
      self.skipTest('no C++ compiler is installed')
    self.tmpdir = tempfile.mkdtemp(prefix='sprite-jobs-')
    self.addCleanup(shutil.rmtree, self.tmpdir, True)
    self.subdir = os.path.join(self.tmpdir, SUBDIR)
    os.makedirs(self.subdir)
    self.target = '--so'
    self.suffix = cytest.raw.interp().backend.object_file_extension
    # This execution plan reaches objects for the graph fixtures. The command
    # itself uses an image-only interpreter and an explicit disk plan.
    self.plan = plans.makeplan(
        interpreter.Interpreter(
            flags=_flags.getflags(
                {'backend': curry.flags['backend'], 'interpret': 'off'}
              )
          )
      , plans.MAKE_ALL
      )

  def new_name(self):
    return 'JobsTest%d' % next(self.counter)

  def write_module(self, value, imports=(), name=None, text=None):
    '''
    Writes the image of a module whose goal returns ``value`` and that imports
    the named modules after the Prelude.  ``text`` replaces the description (an
    unreadable file, say).  Returns the module name.
    '''
    if name is None:
      name = self.new_name()
    if text is None:
      text = cytest.json_module(name, value).replace(
          '"imports":["Prelude"]'
        , '"imports":%s' % json.dumps(['Prelude'] + list(imports))
        )
    cytest.write_module_image(os.path.join(self.subdir, name + '.img'), text, translate=False)
    return name

  def product(self, name):
    return os.path.join(self.subdir, name + self.suffix)

  @contextlib.contextmanager
  def currypath(self):
    '''Binds CURRYPATH to the temporary directory, for this process and its children.'''
    try:
      with binding(os.environ, 'CURRYPATH', self.tmpdir):
        config.currypath(reset=True)
        yield
    finally:
      config.currypath(reset=True)

  def sprite_make(self, *args):
    '''
    Runs sprite-make in this process and returns the commands of the
    children it started, in the order they started.
    '''
    module = config.python_package_name() + '.tools.make'
    with self.currypath():
      with mock.patch.object(subprocess, 'Popen', wraps=subprocess.Popen) as popen:
        make.main('sprite-make', list(args))
    return [
        call.args[0] for call in popen.call_args_list
                     if call.args[0][1:3] == ['-m', module]
      ]

  def test_jobs_option(self):
    '''--jobs takes a positive count or auto.'''
    self.assertEqual(make.parse_jobs('1'), 1)
    self.assertEqual(make.parse_jobs('12'), 12)
    self.assertEqual(make.parse_jobs('auto'), utility.cpu_count())
    for text in ['0', '-2', 'x', '']:
      self.assertIsNone(make.parse_jobs(text), text)
    with contextlib.redirect_stderr(io.StringIO()) as stderr:
      with self.assertRaises(SystemExit) as cm:
        make.main('sprite-make', ['--image', '--jobs', '0', 'Prelude'])
    self.assertEqual(cm.exception.code, 1)
    self.assertIn('--jobs should be a count or auto', stderr.getvalue())
    man = ensure_str(subprocess.check_output(cytest.tool_command([
        os.path.join(os.environ['SPRITE_HOME'], 'bin', 'sprite-make'), '--man'
      ])))
    self.assertIn('--jobs', man)
    # The order covers the files this program writes; the interface files
    # of the front end are named as the exception.
    self.assertIn('interface files of the Curry front end', man)
    self.assertIn('--jobs 1', man)

  def test_relay_sums_count_lines_with_either_line_ending(self):
    '''
    The count lines of a child (the product cache, the pre-rewrite pairs) are
    taken out of its output and summed, whether the child ended them with LF
    or, as on Windows, with CRLF; the other lines are relayed as they came.
    '''
    for eol in ['\n', '\r\n']:
      job = make.Job('M', None)
      job.stdout = tempfile.TemporaryFile()
      job.stderr = tempfile.TemporaryFile()
      job.stdout.write((
          'sprite-make: product cache: 2 restored, 1 stored' + eol
        + 'kept line' + eol
        + 'sprite-make: pre-rewrite pairs: 3 translated again, 4 from the ICurry cache' + eol
        ).encode('utf-8'))
      job.stderr.write(('an error line' + eol).encode('utf-8'))
      counts = {'restored': 10, 'stored': 20}
      out, err = io.StringIO(), io.StringIO()
      with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        make._relay(job, counts)
      self.assertEqual(
          counts, {'restored': 12, 'stored': 21, 'refreshed': 3, 'served': 4}, repr(eol))
      self.assertEqual(out.getvalue(), 'kept line' + eol, repr(eol))
      self.assertEqual(err.getvalue(), 'an error line' + eol, repr(eol))

  def test_child_command(self):
    '''A child runs this program on one module with the options of the parent, less --jobs.'''
    args = argparse.Namespace(
        cxx=True, so=True, icy=True, image=True, keep_going=True
      , quiet=True, tidy=False, curry2icurry='frontend'
      , goal=None
      )
    cmd = make.child_command(args, make.Job('Data.Maybe', '/x/Data/Maybe.curry'))
    self.assertEqual(
        cmd[:3], [sys.executable, '-m', config.python_package_name() + '.tools.make']
      )
    self.assertEqual(cmd[-1], '/x/Data/Maybe.curry')
    for flag in [ '--cxx', '--so', '--icy', '--image', '--keep-going'
                , '--quiet' ]:
      self.assertIn(flag, cmd)
    for flag in ['--tidy', '--py', '--jobs', '--goal']:
      self.assertNotIn(flag, cmd)
    self.assertEqual(cmd[cmd.index('--curry2icurry') + 1], 'frontend')
    args.goal = 'main'
    args.curry2icurry = None
    cmd = make.child_command(args, make.Job('A', '/x/A.curry'))
    self.assertEqual(cmd[cmd.index('--goal') + 1], 'main')
    self.assertNotIn('--curry2icurry', cmd)
    # The child finds this package first.
    with binding(os.environ, 'PYTHON_GIL', '1'):
      env = make.child_environment()
    self.assertEqual(env['PYTHON_GIL'], '1')
    root = os.path.dirname(os.path.dirname(os.path.abspath(curry.__file__)))
    self.assertEqual(env['PYTHONPATH'].split(os.pathsep)[0], root)

  def test_imports_of(self):
    '''
    The imports of a module come from its source, with the implicit Prelude,
    else from its module image; an unreadable or missing file gives none.
    '''
    src = os.path.join(self.tmpdir, 'Src.curry')
    with open(src, 'w') as stream:
      stream.write(
          'module Src where\nimport Data.Maybe\nimport qualified Data.List as L\n'
          '-- import Not.Here\nmain = 1\n'
        )
    # The shared header tokenizer ignores declarations inside comments.
    self.assertEqual(
        make.imports_of(src), ['Prelude', 'Data.Maybe', 'Data.List']
      )
    prelude = os.path.join(self.tmpdir, 'Prelude.curry')
    with open(prelude, 'w') as stream:
      stream.write('module Prelude where\n')
    self.assertEqual(make.imports_of(prelude), [])
    name = self.write_module(1, imports=['Data.Char'])
    self.assertEqual(
        make.imports_of(os.path.join(self.tmpdir, name + '.curry'))
      , ['Prelude', 'Data.Char']
      )
    name = self.write_module(0, text='not a module')
    self.assertEqual(make.imports_of(os.path.join(self.tmpdir, name + '.curry')), [])
    self.assertEqual(make.imports_of(os.path.join(self.tmpdir, 'Missing.curry')), [])

  def test_graph(self):
    '''
    The job graph holds the stale modules of the closure, a module after its
    imports; a current module adds no job but passes the jobs of its imports
    on; a cycle adds no edge.
    '''
    c = self.write_module(1)
    b = self.write_module(2, imports=[c])
    a = self.write_module(3, imports=[b, c])
    currypath = [self.tmpdir] + curry.path
    graph = make.JobGraph(self.plan, currypath)
    job, currentfile = graph.add(a)
    self.assertEqual(job.arg, a)
    self.assertEqual(currentfile, os.path.join(self.subdir, a + '.icy'))
    self.assertEqual([j.arg for j in graph.jobs], [c, b, a])
    jobs = {j.arg: j for j in graph.jobs}
    self.assertEqual(jobs[c].imports, [])
    self.assertEqual(jobs[b].imports, [jobs[c]])
    self.assertEqual(jobs[a].imports, [jobs[b], jobs[c]])
    # The Prelude is current, so the closure of a module that imports it alone
    # is the module itself.  A second add of a visited module adds nothing.
    self.assertEqual(graph.add(c), (jobs[c], os.path.join(self.subdir, c + '.icy')))
    self.assertEqual(len(graph.jobs), 3)
    # The Prelude of the installation is current: no job, and no edge.
    graph = make.JobGraph(self.plan, currypath)
    self.assertEqual(graph.add('Prelude')[0], None)
    self.assertEqual(graph.jobs, [])
    # A cycle.
    p, q = self.new_name(), self.new_name()
    self.write_module(4, imports=[q], name=p)
    self.write_module(5, imports=[p], name=q)
    graph = make.JobGraph(self.plan, currypath)
    graph.add(p)
    self.assertEqual([j.arg for j in graph.jobs], [q, p])
    self.assertEqual(graph.jobs[0].imports, [])
    self.assertEqual(graph.jobs[1].imports, [graph.jobs[0]])

  def test_image_plan_of_complete_library_imports_nothing(self):
    from curry.backends.cxx import image
    plan = plans.makeplan(self.plan.interp,
        plans.MAKE_ICURRY | plans.MAKE_IMAGE)
    graph = make.JobGraph(plan, config.currypath())
    with mock.patch.object(plan.interp, 'import_',
        side_effect=AssertionError('planner imported a module')):
      for name in config.supported_syslibs():
        graph.add(name)
    self.assertEqual(graph.jobs, [])
    # A read-only installation does not queue missing images for repair.
    graph = make.JobGraph(plan, config.currypath())
    with mock.patch.object(image, 'writable', return_value=False):
      graph.add('Prelude')
    self.assertEqual(graph.jobs, [])
    self.assertEqual(self.sprite_make('--image', '--jobs', '3', 'Prelude'), [])

  def test_imports_are_made_first(self):
    '''
    One child per stale module of the closure, a module after its imports,
    although only the top module is named.  A second run finds every file
    current and starts no child.
    '''
    c = self.write_module(1)
    b = self.write_module(2, imports=[c])
    a = self.write_module(3, imports=[b, c])
    commands = self.sprite_make(self.target, '--jobs', '3', a)
    self.assertEqual([os.path.basename(cmd[-1]).split('.')[0] for cmd in commands], [c, b, a])
    for cmd in commands:
      self.assertIn(self.target, cmd)
      self.assertNotIn('--zip', cmd)
      self.assertNotIn('--jobs', cmd)
    for name in [a, b, c]:
      self.assertTrue(os.path.isfile(self.product(name)), name)
    self.assertEqual(self.sprite_make(self.target, '--jobs', '3', a, b, c), [])
    # The imports of a module are found through the path of the interpreter.
    curry.path.insert(0, self.tmpdir)
    self.addCleanup(
        lambda: self.tmpdir in curry.path and curry.path.remove(self.tmpdir)
      )
    module = curry.import_(a)
    self.assertEqual(list(curry.eval(module.goal)), [3])

  def test_width(self):
    '''At most N children run at once; independent modules run together.'''
    names = [self.write_module(i) for i in range(4)]
    running = []
    peak = []
    real_popen = subprocess.Popen
    def counting_popen(*args, **kwds):
      proc = real_popen(*args, **kwds)
      running.append(proc)
      alive = [p for p in running if p.poll() is None]
      peak.append(len(alive))
      return proc
    with self.currypath():
      with mock.patch.object(subprocess, 'Popen', counting_popen):
        make.main('sprite-make', [self.target, '--jobs', '2'] + names)
    self.assertEqual(len(running), 4)
    self.assertLessEqual(max(peak), 2)
    for name in names:
      self.assertTrue(os.path.isfile(self.product(name)), name)

  def test_serial_run_starts_no_child(self):
    '''Without --jobs, and with --jobs 1, the modules are made in this process.'''
    a = self.write_module(7)
    b = self.write_module(8)
    with self.currypath():
      with mock.patch.object(make, 'run_jobs', side_effect=AssertionError('a child started')):
        make.main('sprite-make', [self.target, a])
        make.main('sprite-make', [self.target, '--jobs', '1', b])
    self.assertTrue(os.path.isfile(self.product(a)))
    self.assertTrue(os.path.isfile(self.product(b)))

  def test_failed_import_stops_its_importers(self):
    '''
    A module whose child failed stops the modules that import it; with -k
    the others are still made.  The exit status is 1 either way.
    '''
    x = self.new_name()
    self.write_module(0, name=x,
        text='(IProg "%s" ["Prelude"] [] [invalid])' % x)
    y = self.write_module(1, imports=[x])
    z = self.write_module(2)
    with contextlib.redirect_stderr(io.StringIO()) as stderr:
      with self.assertRaises(SystemExit) as cm:
        self.sprite_make(self.target, '-k', '--jobs', '3', x, y, z)
    self.assertEqual(cm.exception.code, 1)
    self.assertIn('%s was not made because an import failed' % y, stderr.getvalue())
    self.assertFalse(os.path.exists(self.product(y)))
    self.assertTrue(os.path.isfile(self.product(z)))
    w = self.write_module(3, imports=[x])
    with contextlib.redirect_stderr(io.StringIO()) as stderr:
      with self.assertRaises(SystemExit) as cm:
        self.sprite_make(self.target, '--jobs', '3', x, w)
    self.assertEqual(cm.exception.code, 1)
    self.assertIn('sprite-make:', stderr.getvalue())
    self.assertFalse(os.path.exists(self.product(w)))

  def test_output_is_made_here(self):
    '''
    With -o the named module is made in this process after its imports, so
    the output is copied as a serial run copies it.
    '''
    b = self.write_module(5)
    a = self.write_module(6, imports=[b])
    out = os.path.join(self.tmpdir, 'out' + self.suffix)
    commands = self.sprite_make(self.target, '--jobs', '2', '-o', out, a)
    self.assertEqual([os.path.basename(cmd[-1]).split('.')[0] for cmd in commands], [b])
    self.assertTrue(os.path.isfile(out))
    self.assertTrue(os.path.isfile(self.product(a)))

  def test_plan_error_is_reported(self):
    '''
    An error while the plan is built gets the one-line report and the exit
    status 1 of every other error, with and without -k, instead of a
    traceback.
    '''
    a = self.write_module(11)
    for extra in [], ['-k']:
      with mock.patch.object(plans, 'makeplan', side_effect=RuntimeError('no plan today')):
        with self.currypath():
          with contextlib.redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as cm:
              make.main('sprite-make', [self.target] + extra + [a])
      self.assertEqual(cm.exception.code, 1, extra)
      self.assertEqual(stderr.getvalue(), 'sprite-make: no plan today\n', extra)
    self.assertFalse(os.path.exists(self.product(a)))

  @unittest.skipIf(sys.platform == 'win32', 'Windows compiles without a PCH')
  def test_header_is_built_before_the_children(self):
    '''
    A missing precompiled header is built once, in this process, before the
    first child starts, so the children find it instead of each building
    it.  The header lives in a directory of its own here, so the
    installation is not touched.
    '''
    from curry.backends.cxx import toolchain as cxx_toolchain
    root = os.path.join(self.tmpdir, 'pch')
    gchdir = os.path.join(root, cxx_toolchain.PrecompiledHeader.HEADER + '.gch')
    names = [self.write_module(i) for i in range(3)]
    builds = []
    real_build = cxx_toolchain.PrecompiledHeader.build
    def counting_build(pch):
      builds.append(pch.filename)
      return real_build(pch)
    module = config.python_package_name() + '.tools.make'
    members_at_start = []
    real_popen = subprocess.Popen
    def observing_popen(*args, **kwds):
      if args[0][1:3] == ['-m', module]:
        members_at_start.append(
            sorted(os.listdir(gchdir)) if os.path.isdir(gchdir) else []
          )
      return real_popen(*args, **kwds)
    with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', root), self.currypath():
      with mock.patch.object(cxx_toolchain.PrecompiledHeader, 'build', counting_build):
        with mock.patch.object(subprocess, 'Popen', observing_popen):
          make.main('sprite-make', ['--so', '--jobs', '3'] + names)
    self.assertEqual(len(builds), 1, builds)
    member = os.path.basename(builds[0])
    self.assertTrue(os.path.isfile(os.path.join(gchdir, member)))
    self.assertEqual(members_at_start, [[member]] * 3)
    for name in names:
      self.assertTrue(os.path.isfile(self.product(name)), name)
    # The header is current: a second run over a new module builds nothing.
    b = self.write_module(12)
    with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', root), self.currypath():
      with mock.patch.object(cxx_toolchain.PrecompiledHeader, 'build', counting_build):
        make.main('sprite-make', ['--so', '--jobs', '2', b])
    self.assertEqual(len(builds), 1)
    self.assertTrue(os.path.isfile(self.product(b)))
    # A textual standard header blocks implicit PCH selection when disabled.
    with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', ''):
      step = cxx_toolchain.Cpp2So(cytest.raw.interp())
      self.assertFalse(step.prepare_header())
      self.assertEqual(list(step._pchflags()), ['-include', 'cstddef'])



# A child that holds the lock of a module until it reads a line.
HOLDER = r'''
import sys
from curry.toolchain import _productlock
with _productlock.locked(sys.argv[1]) as waited:
  print('held', waited, flush=True)
  sys.stdin.readline()
print('released', flush=True)
'''

@unittest.skipUnless(fcntl is not None, 'POSIX advisory-lock semantics')
class TestProductLock(cytest.TestCase):
  '''
  The lock of the products of a module (curry.toolchain._productlock): two
  processes that compile one module into one product directory take turns,
  and the second compiles nothing when the first wrote a current object.
  '''
  TIMEOUT = 300

  def setUp(self):
    super().setUp()
    self.tmpdir = tempfile.mkdtemp(prefix='sprite-lock-')
    self.addCleanup(shutil.rmtree, self.tmpdir, True)
    self.name = 'LockedModule'
    self.curryfile = os.path.join(self.tmpdir, self.name + '.curry')
    self.lock = os.path.join(self.tmpdir, SUBDIR, self.name + '.lock')

  def held(self):
    '''Whether another open file description holds the lock.'''
    fd = os.open(self.lock, os.O_RDWR)
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      return True
    else:
      return False
    finally:
      os.close(fd)

  def test_lockfile(self):
    subdir = os.path.join(self.tmpdir, SUBDIR)
    for filename in [
        self.curryfile
      , os.path.join(subdir, self.name + '.icy')
      , os.path.join(subdir, self.name + '.img')
      , os.path.join(subdir, self.name + '.cpp')
      , os.path.join(subdir, self.name + OBJECT_SUFFIX)
      ]:
      self.assertEqual(_productlock.lockfile(filename), self.lock, filename)

  def test_free_lock(self):
    # The lock file and its directory are made; the lock is held for the
    # duration of the context, once per process (re-entrant), and released
    # with it.
    self.assertFalse(os.path.exists(self.lock))
    with _productlock.locked(self.curryfile) as waited:
      self.assertFalse(waited)
      self.assertTrue(os.path.isfile(self.lock))
      self.assertTrue(self.held())
      with _productlock.locked(self.curryfile) as again:
        self.assertFalse(again)
        self.assertTrue(self.held())
      self.assertTrue(self.held())
    self.assertFalse(self.held())
    self.assertTrue(os.path.isfile(self.lock))

  def test_waits_for_another_process(self):
    # A child holds the lock; a thread of this process waits for it and
    # says so.  The thread does not return before the child releases.
    child = subprocess.Popen(
        [sys.executable, '-B', '-c', HOLDER, self.curryfile]
      , stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
      , env=dict(os.environ, PYTHONIOENCODING='utf-8')
      )
    try:
      self.assertEqual(child.stdout.readline().split(), ['held', 'False'])
      self.assertTrue(self.held())
      result = {}
      def take():
        with _productlock.locked(self.curryfile) as waited:
          result['waited'] = waited
          result['held_by_child'] = child.poll() is None
      thread = threading.Thread(target=take)
      thread.start()
      thread.join(1.0)
      self.assertTrue(thread.is_alive(), 'the lock was not waited for')
      child.stdin.write('go\n')
      child.stdin.close()
      thread.join(self.TIMEOUT)
      self.assertFalse(thread.is_alive())
      self.assertIs(result['waited'], True)
      self.assertEqual(child.wait(self.TIMEOUT), 0)
      self.assertEqual(child.stdout.readline().strip(), 'released')
    finally:
      if child.poll() is None:
        child.kill()
        child.wait()
      child.stdout.close()
      if not child.stdin.closed:
        child.stdin.close()

  def test_lock_refused_in_an_unwritable_directory(self):
    # Exclusion cannot be established, so publication must not begin.
    if os.geteuid() == 0:
      self.skipTest('root writes anywhere')
    os.chmod(self.tmpdir, 0o500)
    self.addCleanup(os.chmod, self.tmpdir, 0o700)
    with self.assertRaises(OSError):
      with _productlock.locked(self.curryfile):
        self.fail('publication entered without a lock')
    self.assertFalse(os.path.exists(os.path.join(self.tmpdir, '.curry')))

  def test_lock_refused_without_flock(self):
    # An unavailable process lock refuses publication even in a writable tree.
    subdir = os.path.join(self.tmpdir, SUBDIR)
    os.makedirs(subdir)
    shutil.copy(
        os.path.join('data', 'curry', SUBDIR, 'hello.icy'), subdir
      )
    from curry.toolchain import _interfaces
    _interfaces.write(os.path.join(subdir, 'hello.icy'), [self.tmpdir] + curry.path)
    lock = os.path.join(subdir, 'hello.lock')
    error = OSError(errno.ENOLCK, 'No locks available')
    with mock.patch.object(_productlock.fcntl, 'flock', side_effect=error):
      with self.assertRaises(OSError):
        with _productlock.locked(self.curryfile):
          self.fail('publication entered without exclusion')
      self.assertTrue(os.path.isfile(self.lock))
      self.assertNotIn(self.lock, getattr(_productlock._local, 'held', {}))
      plan = plans.makeplan(
          cytest.raw.interp(), plans.MAKE_ICURRY | plans.MAKE_IMAGE
        )
      with self.assertRaises(OSError):
        toolchain.makecurry(plan, 'hello', [self.tmpdir])
    self.assertFalse(os.path.exists(os.path.join(subdir, 'hello.img')))
    self.assertTrue(os.path.isfile(lock))
    self.assertFalse(self.held())

  @unittest.skipIf(
      config.cxx_tool() is None
    , 'the compile needs the C++ backend and its compiler'
    )
  @cytest.skipIfInterpreted('the test reads the object it compiled')
  def test_two_compiles_write_one_object(self):
    '''
    Two sprite-make --so of one module at once: both end well, one of them
    compiles, and the object, its stamp and the generated file are whole.
    The lock is held here while the two start, so both find it taken and
    both wait; the first to get it compiles, and the second finds the
    object current and compiles nothing.  Without the lock both wrote the
    generated file and the object in place at once (the Quickstart told
    the reader to wait for the background compile).
    '''
    from curry.backends.cxx.toolchain import Cpp2So
    subdir = os.path.join(self.tmpdir, SUBDIR)
    os.makedirs(subdir)
    cytest.write_module_image(os.path.join(subdir, self.name + '.img'), cytest.json_module(self.name, 7))
    env = dict(
        os.environ, CURRYPATH=self.tmpdir
      , SPRITE_PRODUCT_CACHE=''
      )
    code = """
import sys, unittest
from curry.tools import make
with unittest.TestCase().assertLogs('curry', level='INFO') as log:
  make.main('sprite-make', sys.argv[1:])
for record in log.output:
  print(record, file=sys.stderr)
"""
    cmd = cytest.limit_prefix(2 << 30, self.TIMEOUT) + [
        sys.executable, '-c', code, '--so', self.name
      ]
    with _productlock.locked(self.curryfile):
      children = [
          subprocess.Popen(
              cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            , text=True
            )
          for _ in range(2)
        ]
      # Both children reach the lock while it is held here.
      time.sleep(2.0)
    outputs = [child.communicate(timeout=self.TIMEOUT) for child in children]
    for child, (out, err) in zip(children, outputs):
      self.assertEqual(child.returncode, 0, out + err)
    sofile = os.path.join(subdir, self.name + OBJECT_SUFFIX)
    cppfile = os.path.join(subdir, self.name + '.cpp')
    self.assertTrue(os.path.isfile(sofile))
    self.assertTrue(os.path.isfile(cppfile))
    cpp2so = Cpp2So(cytest.raw.interp())
    self.assertTrue(cpp2so.stamp_is_current(sofile))
    self.assertFalse(cpp2so.is_stale(sofile))
    self.assertFalse(cpp2so.is_stale(cppfile))
    logs = [err for _, err in outputs]
    compiled = sum(
        line.count('Compiling ') for log in logs for line in log.splitlines()
        if self.name + (OBJECT_SUFFIX + "'") in line
      )
    self.assertEqual(compiled, 1, logs)
    waited = sum(
        'Waiting for another process that compiles' in log for log in logs
      )
    self.assertGreaterEqual(waited, 1, logs)
    # The object is whole: it loads and runs.
    M = curry.load(sofile)
    self.assertEqual(
        list(curry.eval(M.goal)), [7]
      )


class TestProgramDirectory(cytest.TestCase):
  '''
  A program given as a file has its directory searched first, as PAKCS
  searches (toolchain._findcurry.program_path): sprite-make --so
  Second.curry beside Smoke.curry failed with "Curry module 'Smoke' not
  found" unless CURRYPATH named the directory (the environment test of the
  conda lane, 2026-10-08).  The two modules here live in a directory that
  no CURRYPATH names, and the tools run from another directory.
  '''
  TIMEOUT = 300

  @classmethod
  def setUpClass(cls):
    super().setUpClass()
    if config.curry_frontend() is None:
      raise unittest.SkipTest('the Curry front end is not configured')

  def setUp(self):
    super().setUp()
    self.tmpdir = tempfile.mkdtemp(prefix='sprite-progdir-')
    self.addCleanup(shutil.rmtree, self.tmpdir, True)
    self.progdir = os.path.join(self.tmpdir, 'prog')
    self.cwd = os.path.join(self.tmpdir, 'elsewhere')
    os.makedirs(self.progdir)
    os.makedirs(self.cwd)
    with open(os.path.join(self.progdir, 'ProgDirLib.curry'), 'w') as stream:
      stream.write('module ProgDirLib where\n\ntwice :: Int -> Int\ntwice x = x + x\n')
    self.program = os.path.join(self.progdir, 'ProgDirMain.curry')
    with open(self.program, 'w') as stream:
      stream.write(
          'module ProgDirMain where\nimport ProgDirLib\n\n'
          'main :: Int\nmain = twice 4\n'
        )
    self.env = dict(os.environ)
    self.env.pop('CURRYPATH', None)
    self.env['SPRITE_INTERPRETER_FLAGS'] = 'backend:cxx,interpret:new,jit:off'

  def run_tool(self, tool, *args):
    cmd = cytest.limit_prefix(2 << 30, self.TIMEOUT) + [
        sys.executable, '-m', {'sprite-make': 'curry.tools.make', 'sprite-exec': 'curry'}[tool]
      ] + list(args)
    return subprocess.run(
        cmd, env=self.env, cwd=self.cwd, capture_output=True, text=True
      )

  def sofile(self, name):
    return os.path.join(self.progdir, SUBDIR, name + OBJECT_SUFFIX)

  def test_sprite_exec(self):
    proc = self.run_tool('sprite-exec', self.program)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.split(), ['8'])

  @unittest.skipIf(
      config.cxx_tool() is None
    , 'the compile needs the C++ backend and its compiler'
    )
  def test_sprite_make_so(self):
    # The compile, a run from the objects, and a second compile that finds
    # them current (the plan imports the import to judge the object).
    proc = self.run_tool('sprite-make', '--so', self.program)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertTrue(os.path.isfile(self.sofile('ProgDirMain')))
    self.assertTrue(os.path.isfile(self.sofile('ProgDirLib')))
    proc = self.run_tool('sprite-exec', self.program)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.split(), ['8'])
    stamp = os.stat(self.sofile('ProgDirMain')).st_mtime_ns
    proc = self.run_tool('sprite-make', '--so', self.program)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(os.stat(self.sofile('ProgDirMain')).st_mtime_ns, stamp)
    # curry.load of the object imports the import from beside the source.
    code = (
        'import cytest, curry\nM = curry.load(%r)\nprint(list(curry.eval(M.main)))\n'
      ) % self.sofile('ProgDirMain')
    proc = subprocess.run(
        [sys.executable, '-B', '-c', code], env=self.env, cwd=self.cwd
      , capture_output=True, text=True
      )
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.strip(), '[8]')

  def test_import_by_name_with_a_path(self):
    # A module given by name with an explicit currypath is found on that
    # path alone, and its imports are searched on the path of the
    # interpreter, as before: the import beside it is not found.  The
    # directory of a program comes first for a program given as a file
    # (test_import_of_a_path), not for a name.
    code = (
        'import cytest, curry\n'
        'from curry.exceptions import ModuleLookupError, CompileError\n'
        'try:\n'
        '  curry.import_("ProgDirMain", path=[%r])\n'
        'except (ModuleLookupError, CompileError) as exc:\n'
        '  print("missing import", "ProgDirLib" in str(exc))\n'
      ) % self.progdir
    proc = subprocess.run(
        [sys.executable, '-B', '-c', code], env=self.env, cwd=self.cwd
      , capture_output=True, text=True
      )
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.split(), ['missing', 'import', 'True'])

  def test_import_of_a_path(self):
    # curry.import_ of a path, with the directory on no search path.
    code = (
        'import cytest, curry\nM = curry.import_(%r)\nprint(list(curry.eval(M.main)))\nprint(curry.import_(%r) is M)\n'
      ) % (self.program, 'ProgDirMain')
    proc = subprocess.run(
        [sys.executable, '-B', '-c', code], env=self.env, cwd=self.cwd
      , capture_output=True, text=True
      )
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.split(), ['[8]', 'True'])
    if config.cxx_tool() is not None:
      # The compile on first use (interpret:off) imports the import from
      # beside the program as well.
      env = dict(self.env, SPRITE_INTERPRETER_FLAGS='backend:cxx,interpret:off')
      proc = subprocess.run(
          [sys.executable, '-B', '-c', code], env=env, cwd=self.cwd
        , capture_output=True, text=True
        )
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      self.assertEqual(proc.stdout.split(), ['[8]', 'True'])

class TestDiskPlan(cytest.TestCase):
  def test_disk_plan_does_not_change_execution_plan(self):
    from curry.backends.cxx.toolchain import Cpp2So
    interp = interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    disk = plans.makeplan(interp, plans.MAKE_ALL, disk=True)
    execute = plans.makeplan(interp, plans.MAKE_ALL)
    self.assertEqual(execute.suffixes[-1], '.img')
    self.assertEqual(disk.suffixes[-1], OBJECT_SUFFIX)
    self.assertTrue(disk.disk)
    step = disk.stages[-2].step
    self.assertIsInstance(step, Cpp2So)
    self.assertFalse(step.import_lacks_an_object('missing' + OBJECT_SUFFIX))
    self.assertIsNone(Cpp2So(interp).build)

  def test_completed_object_survives_reset_but_not_replacement(self):
    from curry.backends.cxx.toolchain import Cpp2So, DiskBuild
    from curry import exceptions
    interp = interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    build = DiskBuild(interp)
    compiler = Cpp2So(interp, build=build)
    with tempfile.TemporaryDirectory() as directory:
      product = os.path.join(directory, SUBDIR, 'Completed333' + OBJECT_SUFFIX)
      os.makedirs(os.path.dirname(product))
      for path in (product, product + '.abi'):
        with open(path, 'wb') as stream:
          stream.write(b'original')
      build.remember(product)
      interp.reset()
      with mock.patch.object(compiler, 'stamp_is_current', return_value=True):
        self.assertEqual(build.object('Completed333', compiler, []), product)
        for path in (product, product + '.abi'):
          with open(path, 'wb') as stream:
            stream.write(b'outside replacement')
          with self.assertRaisesRegex(exceptions.CompileError, 'outside this batch'):
            build.object('Completed333', compiler, [])
          with open(path, 'wb') as stream:
            stream.write(b'original')
      with mock.patch.object(compiler, 'stamp_is_current', return_value=False):
        self.assertIsNone(build.object('Completed333', compiler, []))
