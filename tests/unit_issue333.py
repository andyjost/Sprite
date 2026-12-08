'''Issue #333: explicit builds read images without mapping module objects.'''
import cytest # from ./lib; must be first
from curry import config
from curry.utility.binding import binding
import json
import os
from pathlib import Path
import tempfile
import textwrap


# Loaded by each compiler child too, including --jobs and the hot-tier command.
PROBE = r'''
import atexit, json, os, sys
from pathlib import Path
background = os.environ.get('_SPRITE_BACKGROUND_MODULE')
if os.environ.get('OBJMAKE_LIBRARY'):
    from curry import config
    library = Path(os.environ['OBJMAKE_LIBRARY'])
    installed = config.installed_path
    def installation(*parts):
        parts = Path(*parts).parts
        if parts[:2] == ('curry', 'lib'):
            return str(library.joinpath(*parts[2:]))
        return installed(*parts)
    config.installed_path = installation
    config.system_curry_path = lambda: str(library)
    syslibs = config.syslibs
    config.syslibs = lambda: list(syslibs()) + [name for name in ('Dep333', 'Lib333')
        if (library / (name + '.curry')).is_file()]
    config.currypath(reset=True)
    import curry
    curry.path[:] = config.currypath()
from curry.backends.cxx.toolchain import Cpp2So
from curry.toolchain import _filenames
compiled = []
compile_object = Cpp2So.__call__
def compile(compiler, *args, **kwds):
    result = compile_object(compiler, *args, **kwds)
    compiled.append(dict(name=_filenames.module_name(result), object=result,
        stamp=Cpp2So.stampfile(result), stamped=Path(Cpp2So.stampfile(result)).is_file()))
    return result
Cpp2So.__call__ = compile
from curry.backends.cxx import curryrtbindings as rt
counts = {'ordinary': 0, 'adopt': 0}
original = rt.SharedCurryModule
adopt = rt.tiered_adopt
def shared(*args, **kwds):
    if record is None:
        return original(*args, **kwds)
    counts['ordinary'] += 1
    raise AssertionError('a build mapped a compiled Curry object')
shared.find_sofilename = original.find_sofilename
def tiered(*args, **kwds):
    if record is None:
        return adopt(*args, **kwds)
    counts['adopt'] += 1
    raise AssertionError('a build adopted a compiled Curry object')
rt.SharedCurryModule = shared
rt.tiered_adopt = tiered
# Record at the caller, even when the child loses this probe from PYTHONPATH.
import contextlib, shlex, subprocess, threading, uuid
popen = subprocess.Popen.__init__
launch_state = threading.local()
os_launches = {name: getattr(os, name) for name in (
    'spawnl', 'spawnle', 'spawnlp', 'spawnlpe',
    'spawnv', 'spawnve', 'spawnvp', 'spawnvpe',
    'execl', 'execle', 'execlp', 'execlpe',
    'execv', 'execve', 'execvp', 'execvpe',
    'posix_spawn', 'posix_spawnp', 'system', 'popen') if hasattr(os, name)}

def make_command(args):
    if isinstance(args, (str, bytes)):
        try:
            argv = shlex.split(os.fsdecode(args), posix=os.name != 'nt')
        except ValueError:
            return False
    else:
        argv = [os.fsdecode(arg) for arg in args]
    argv = [arg.strip('"') for arg in argv]
    return any(argv[i:i+2] == ['-m', 'curry.tools.make']
        for i in range(len(argv))) or any(
        Path(arg).name in ('sprite-make', 'sprite-make.exe') for arg in argv)

def launched(argv, api):
    token = uuid.uuid4().hex
    directory = Path(os.environ['OBJMAKE_COUNTS'], 'launches')
    directory.mkdir(exist_ok=True)
    command = os.fsdecode(argv) if isinstance(argv, (str, bytes)) else [os.fsdecode(a) for a in argv]
    (directory / (token + '.json')).write_text(json.dumps(
        dict(command=command, api=api, token=token)))
    return token

@contextlib.contextmanager
def launching(args, api, env=None):
    # os's convenience functions call other wrapped APIs, and os.popen calls
    # Popen. These are one launch, with the name of the outermost API.
    if getattr(launch_state, 'active', False) or not make_command(args):
        yield None
        return
    token = launched(args, api)
    child_env = dict(os.environ if env is None else env)
    key = b'OBJMAKE_LAUNCH' if child_env and isinstance(next(iter(child_env)), bytes) else 'OBJMAKE_LAUNCH'
    child_env[key] = token.encode() if isinstance(key, bytes) else token
    launch_state.active = True
    try:
        yield child_env
    finally:
        launch_state.active = False

def native_dispatch(dispatch):
    def submit(state, name, argv, envp, *args, **kwds):
        # Log at the Python-to-native handoff, before the worker can spawn it.
        token = launched(argv, dispatch.__name__)
        envp = [entry for entry in envp if not entry.startswith('OBJMAKE_LAUNCH=')]
        return dispatch(state, name, argv, envp + ['OBJMAKE_LAUNCH=' + token], *args, **kwds)
    return submit
rt.cxx_arm = native_dispatch(rt.cxx_arm)
rt.tiered_submit = native_dispatch(rt.tiered_submit)

def launch(self, args, *positional, **kwds):
    with launching(args, 'subprocess.Popen', kwds.get('env')) as env:
        if env is not None:
            kwds['env'] = env
        return popen(self, args, *positional, **kwds)
subprocess.Popen.__init__ = launch

def spawn_exec(name):
    original = os_launches[name]
    family = 'spawn' if name.startswith('spawn') else 'exec'
    suffix = name[len(family):]
    def invoke(*args):
        offset = 1 if family == 'spawn' else 0
        path = args[offset]
        tail = args[offset + 1:]
        env = tail[-1] if suffix.endswith('e') else None
        if suffix.endswith('e'):
            tail = tail[:-1]
        argv = tail if suffix.startswith('l') else tail[0]
        with launching(argv, 'os.' + name, env) as child_env:
            if child_env is None:
                return original(*args)
            # Use the corresponding vector/env form so inherited-environment
            # APIs pass the token without changing this process's environment.
            target = family + ('vpe' if 'p' in suffix else 've')
            return os_launches[target](*args[:offset], path, argv, child_env)
    return invoke

def posix_spawn(name):
    original = os_launches[name]
    def invoke(path, argv, env, **kwds):
        with launching(argv, 'os.' + name, env) as child_env:
            return original(path, argv, env if child_env is None else child_env, **kwds)
    return invoke

def shell_launch(name):
    original = os_launches[name]
    def invoke(command, *args, **kwds):
        with launching(command, 'os.' + name) as env:
            if env is None:
                return original(command, *args, **kwds)
            # Shell APIs have no env argument. Keep the token in the command,
            # including for popen's internal Popen, without mutating os.environ.
            token = env['OBJMAKE_LAUNCH']
            prefix = ('set "OBJMAKE_LAUNCH=' + token + '" && ' if os.name == 'nt'
                else 'OBJMAKE_LAUNCH=' + token + '; export OBJMAKE_LAUNCH; ')
            if isinstance(command, bytes):
                prefix = prefix.encode()
            return original(prefix + command, *args, **kwds)
    return invoke

for name in os_launches:
    wrapper = (posix_spawn if name.startswith('posix_spawn') else
        shell_launch if name in ('system', 'popen') else spawn_exec)
    setattr(os, name, wrapper(name))
record = None
launch_token = os.environ.pop('OBJMAKE_LAUNCH', None)
def entered(frame, event, arg):
    global record
    # argv at site startup cannot identify a -m module, and unrelated Python
    # front ends inherit this file too. Activate on the actual make entry.
    module = frame.f_globals.get('__name__')
    spec = frame.f_globals.get('__spec__')
    if event != 'call' or frame.f_code.co_name != 'main' or not (
            module == 'curry.tools.make' or getattr(spec, 'name', None) == 'curry.tools.make'):
        return
    sys.setprofile(None)
    role = 'parent' if sys.argv[0] == '-c' else 'make'
    if '--child' in sys.argv:
        role = 'job:' + Path(sys.argv[-1]).stem
    elif background:
        role = 'hot:' + background
    record = Path(os.environ['OBJMAKE_COUNTS'], str(os.getpid()) + '.json')
    def report(completed):
        record.write_text(json.dumps(dict(role=role, completed=completed,
            counts=counts, compiled=compiled, launch=launch_token)))
    report(False)
    atexit.register(report, True)
sys.setprofile(entered)
'''


# Product observations for the source-only table. The native/launch probe above
# is unchanged. These wrappers also see temporary products before cleanup.
CXX_PRODUCTS = r"""
if os.environ.get('OBJMAKE_CXX_PRODUCTS'):
    from curry import config
    from curry.backends.cxx.toolchain import ICurry2Cpp, Cpp2So
    from curry.toolchain import _filenames
    generated = []
    emit_cpp = ICurry2Cpp.__call__
    def emit(emitter, *args, **kwds):
        result = emit_cpp(emitter, *args, **kwds)
        generated.append(result)
        return result
    def forbidden(*args, **kwds):
        raise AssertionError('C++-only build tried to compile an object or write a stamp')
    ICurry2Cpp.__call__ = emit
    Cpp2So.__call__ = Cpp2So.write_stamp = forbidden
    @atexit.register
    def report_products():
        Path(os.environ['OBJMAKE_CXX_PRODUCTS'], str(os.getpid()) + '.json').write_text(json.dumps(generated))
"""


class TestBuildImages(cytest.TestCase):
  def build(self, body, *, roles, extra_probe=''):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      (root / 'Dep333.curry').write_text('module Dep333 where\nvalue = True\n')
      (root / 'Main333.curry').write_text(
          'module Main333 where\nimport Dep333\nmain = value\n')
      probe = root / 'probe'
      probe.mkdir()
      (probe / 'sitecustomize.py').write_text(PROBE + extra_probe)
      counts = root / 'counts'
      counts.mkdir()
      setup = '''
          import hashlib, json, os, pathlib, subprocess, sys
          from curry import config
          from curry.tools import make
          from curry.toolchain import _filenames
          os.environ['SPRITE_PRODUCT_CACHE'] = ''
          os.environ['SPRITE_CPM_PATH'] = '0'
          os.environ['CURRYPATH'] = root
          config.currypath(reset=True)
          def run(*args):
              make.main('sprite-make', list(args))
          def products():
              return {str(p.relative_to(pathlib.Path(root))):
                      (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                      for p in pathlib.Path(root).rglob('*')
                      if p.is_file() and '.curry' in p.parts}
          main = root + '/Main333.curry'
          dep = root + '/Dep333.curry'
          '''
      code = 'root = %r\n' % directory + textwrap.dedent(setup) + textwrap.dedent(body)
      with binding(os.environ, 'PYTHONPATH',
          str(probe) + os.pathsep + os.environ.get('PYTHONPATH', '')), \
          binding(os.environ, 'OBJMAKE_COUNTS', str(counts)):
        result = cytest.run_in_subprocess(code, timeout=300, address_space=3000000000)
      totals = {'ordinary': 0, 'adopt': 0}
      records = list(counts.glob('*.json'))
      observed = []
      completed_launches = set()
      for record in records:
        data = json.loads(record.read_text())
        self.assertTrue(data['completed'], data)
        observed.append(data['role'])
        if data['role'] != 'parent':
          self.assertIsNotNone(data.get('launch'), 'compiler child has no launch token: ' + repr(data))
        completed_launches.add(data.get('launch'))
        for name, value in data['counts'].items():
          totals[name] += value
      print(self._testMethodName, 'roles', sorted(observed), 'native entries', totals)
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      for launch in (counts / 'launches').glob('*.json'):
        data = json.loads(launch.read_text())
        self.assertIn(data['token'], completed_launches,
            'compiler launch has no completed probe record: ' + data['api'] + ' ' + repr(data['command']))
      if roles is not None:
        self.assertCountEqual(observed, roles, 'missing or unexpected compiler probe records')
      self.assertEqual(totals, {'ordinary': 0, 'adopt': 0})

  def test_one_target_and_idle_products(self):
    self.build('''
        run('--so', main)
        before = products()
        assert any(p.endswith(config.module_object_suffix()) for p in before)
        run('--so', main)
        assert products() == before, 'an idle build changed bytes or timestamps'
        ''', roles=('parent',))

  def test_batch_dependency_after_reset(self):
    self.build('''
        run('--so', dep, main)
        pathlib.Path(dep).write_text('module Dep333 where\\nvalue = False\\n')
        run('--so', dep, main)
        from curry.backends.cxx.toolchain import Cpp2So
        from curry.interpreter import Interpreter
        checker = Cpp2So(Interpreter(flags={'interpret': 'all', 'jit': 'off'}))
        for source in (dep, main):
            assert checker.stamp_is_current(
                _filenames.replacesuffix(source, config.module_object_suffix()), [root])
        ''', roles=('parent',))

  def test_output_and_tidy(self):
    self.build('''
        output = root + '/output' + config.module_object_suffix()
        run('--so', '--tidy', '--output', output, main)
        assert pathlib.Path(output).is_file()
        for source in (main, dep):
            for suffix in ('.icy', '.fint', '.icurry', '.icy.imports', '.icy.source', '.img'):
                assert pathlib.Path(_filenames.replacesuffix(source, suffix)).is_file(), (source, suffix)
            assert not pathlib.Path(_filenames.replacesuffix(source, '.cpp')).exists()
        assert not pathlib.Path(_filenames.replacesuffix(main, config.module_object_suffix())).exists()
        assert pathlib.Path(_filenames.replacesuffix(dep, config.module_object_suffix())).is_file()
        # The stamp is retained by the existing tidy contract, even after its object moves.
        for source in (main, dep):
            assert pathlib.Path(_filenames.replacesuffix(source, config.module_object_suffix()) + '.abi').is_file()
        ''', roles=('parent',))

  def test_standalone_icy(self):
    self.build('''
        import shutil
        run('--so', dep)
        run('--icy', main)
        standalone = pathlib.Path(root, 'standalone')
        standalone.mkdir()
        icy = _filenames.icurryfilename(main)
        for suffix in ('.icy', '.fint', '.icurry', '.icy.imports'):
            shutil.copyfile(icy[:-4] + suffix, standalone / ('Main333' + suffix))
        for suffix in (config.module_object_suffix(), config.module_object_suffix() + '.abi'):
            pathlib.Path(_filenames.replacesuffix(dep, suffix)).unlink()
        run('--so', str(standalone / 'Main333.icy'))
        assert list(standalone.rglob('*' + config.module_object_suffix()))
        ''', roles=('parent',))

  def test_product_cache(self):
    self.build('''
        os.environ['SPRITE_PRODUCT_CACHE'] = root + '/cache'
        from curry.toolchain import _productcache
        _productcache.excluded = lambda source: False
        run('--so', main)
        assert _productcache.counts['stored'] > 0
        for source in (dep, main):
            for suffix in ('.cpp', config.module_object_suffix(), config.module_object_suffix() + '.abi'):
                pathlib.Path(_filenames.replacesuffix(source, suffix)).unlink()
        run('--so', main)
        assert _productcache.counts['restored'] > 0
        ''', roles=('parent',))

  def test_jobs_parent_children_and_header(self):
    self.build('''
        os.environ['SPRITE_CXX_PCH_ROOT'] = root + '/headers'
        run('--so', '--jobs', '2', dep, main)
        if sys.platform != 'win32':
            assert any(p.is_file() for p in pathlib.Path(root, 'headers').rglob('*.gch'))
        assert pathlib.Path(_filenames.replacesuffix(main, config.module_object_suffix())).is_file()
        ''', roles=('parent', 'job:Dep333', 'job:Main333'))

  def test_stage_library_entry(self):
    self.build('''
        # The full copied-library stage is measured separately.
        run('--stage-library', '--so', dep, main)
        ''', roles=('parent',))

  def test_private_dependency_keeps_importer_private(self):
    self.build('''
        from unittest import mock
        from curry.toolchain import _destination, _findcurry
        from curry.backends.cxx.toolchain import Cpp2So
        writable = _destination.writable
        installed = _findcurry._installed_library_file
        compile_object = Cpp2So.__call__
        completed = {}
        def capture(compiler, *args, **kwds):
            result = compile_object(compiler, *args, **kwds)
            completed[_filenames.module_name(result)] = result
            return result
        def can_write(path):
            return False if path.startswith(root) and 'Dep333' in path else writable(path)
        def in_installation(path):
            return bool(path and path.startswith(root) and 'Main333' in path) or installed(path)
        with mock.patch.object(_destination, 'writable', can_write), \
             mock.patch.object(_findcurry, '_installed_library_file', in_installation), \
             mock.patch.object(Cpp2So, '__call__', capture):
            run('--so', dep, main)
        assert 'Dep333' in completed and 'Main333' in completed, completed
        assert not completed['Dep333'].startswith(root), completed
        assert not completed['Main333'].startswith(root), completed
        assert not pathlib.Path(_filenames.replacesuffix(main, config.module_object_suffix())).exists()
        ''', roles=('parent',))

  def test_retirement_rejects_outside_replacement(self):
    self.build('''
        from unittest import mock
        from curry import interpreter, toolchain
        from curry.backends.cxx.toolchain import ICurry2Cpp
        from curry.toolchain import _findcurry
        run('--so', dep)
        interp = interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
        plan = make._buildplan(interp, icy=True, image=True, cxx=True, so=True)
        generate = ICurry2Cpp._generate
        changed = []
        def outside(compiler, *args, **kwds):
            product = generate(compiler, *args, **kwds)
            generation = _findcurry.loaded_generation('Dep333', compiler.interp)
            path = pathlib.Path(generation.image)
            original = path.read_bytes()
            changed.append((path, original))
            path.write_bytes(original + b'outside replacement')
            return product
        try:
            with mock.patch.object(ICurry2Cpp, '_generate', outside):
                toolchain.makecurry(plan, main, [root], is_sourcefile=True)
        except ValueError as exc:
            assert 'products of module Dep333 changed' in str(exc), str(exc)
        else:
            raise AssertionError('compiler retirement hid an outside replacement')
        finally:
            for path, original in reversed(changed):
                path.write_bytes(original)
        ''', roles=('parent',))

  def test_prepare_command(self):
    self.build('''
        from testrunner.prepare import command
        child = subprocess.run(command(os.environ['SPRITE_HOME'], 'cxx', [dep, main]),
            timeout=240, capture_output=True, text=True)
        assert child.returncode == 0, child.stdout + child.stderr
        ''', roles=('make',))

  def test_hot_tier_child(self):
    self.build('''
        import curry, sitecustomize
        from curry.backends.cxx import curryrtbindings as rt, tiered
        # Execution in this parent may map objects; only its compiler children
        # retain the failing entry points installed by sitecustomize.
        rt.SharedCurryModule = sitecustomize.original
        rt.tiered_adopt = sitecustomize.adopt
        results = rt.tiered_results
        def diagnosed_results():
            batch = results()
            for result in batch:
                if not result['ok']:
                    print(result['error'], result['output'], flush=True)
                    from curry.toolchain import _findcurry, _interfaces
                    from curry.backends.cxx import image, toolchain
                    key = (result['registry_id'], result['module'])
                    product = tiered._state.pending.get(key)
                    generation = _findcurry.loaded_generation(result['module'], curry._interpreter_)
                    with _findcurry.resolving(curry._interpreter_):
                        expected = _interfaces.object_snapshot(
                            [name for name, _ in generation.imports], curry.path)
                    print('expected', expected, 'actual',
                        toolchain.Cpp2So.read_import_stamp(product), flush=True)
                    for path in pathlib.Path(tiered._tmpdir()).rglob('*.img'):
                        header = image.read(str(path))
                        print('image', header['name'], header['budget'], image.digest(str(path)),
                            header['imports'], flush=True)
            return batch
        rt.tiered_results = diagnosed_results
        os.environ['SPRITE_JIT_THRESHOLD'] = '1'
        curry.reset(interpret='new', jit='hot', jit_backend='cxx', inline_budget=0)
        curry.path[:] = [root] + list(config.currypath())
        module = curry.import_('Main333')
        assert curry.eval(module.main).one() is True
        assert tiered.wait(240, curry._interpreter_), 'compiler did not finish'
        status = tiered.status()
        if status['failed_modules']:
            for log in pathlib.Path(tiered._tmpdir()).glob('compile*.log'):
                print(log.read_text(), flush=True)
        assert status['failed_modules'] == 0, status
        assert status['swapped_modules'] > 0, status
        ''', roles=('hot:Main333', 'hot:Dep333'))

  def test_background_compiler_child_entry(self):
    self.build('''
        os.environ['_SPRITE_BACKGROUND_MODULE'] = 'Main333'
        child = subprocess.run([sys.executable, '-m', 'curry.tools.make',
            '--so', '-q', main], timeout=240, capture_output=True, text=True)
        assert child.returncode == 0, child.stdout + child.stderr
        ''', roles=('hot:Main333',))


  def test_mixed_source_first(self):
    self.mixed(False)

  def test_mixed_icy_first(self):
    self.mixed(True)

  def mixed(self, reverse):
    self.build('''
        other = pathlib.Path(root, 'Other333.curry')
        other.write_text('module Other333 where\\nmain = True\\n')
        run('--cxx', str(other))
        icy = _filenames.icurryfilename(str(other))
        names = [main, icy]
        if REVERSE:
            names.reverse()
        run('--so', *names)
        for source in (dep, main):
            assert pathlib.Path(_filenames.replacesuffix(source, config.module_object_suffix())).exists()
        '''.replace('REVERSE', repr(reverse)), roles=('parent',))

  def test_destinations_single(self):
    self.destinations('single')

  def test_destinations_output(self):
    self.destinations('output')

  def test_destinations_batch(self):
    self.destinations('batch')

  def test_destinations_jobs_one(self):
    self.destinations('jobs-one')

  def test_destinations_jobs_two(self):
    self.destinations('jobs-two')

  def test_destinations_rewrite(self):
    self.destinations('rewrite')

  def test_destinations_icy(self):
    self.destinations('icy')

  def test_destinations_mixed(self):
    self.destinations('mixed')

  def test_destinations_prepare(self):
    self.destinations('prepare')

  def test_destinations_stage(self):
    self.destinations('stage')

  def destinations(self, form):
    self.build(r'''
        import shutil
        from collections import Counter
        form = FORM
        run('--so', dep)
        library = pathlib.Path(root, 'library')
        shutil.copytree(config.system_curry_path(), library)
        shutil.copy2(dep, library / 'Dep333.curry')
        stem = _filenames.icurryfilename(dep)[:-4]
        target = _filenames.icurryfilename(str(library / 'Dep333.curry'))[:-4]
        for product in pathlib.Path(stem).parent.glob('Dep333.*'):
            shutil.copy2(product, pathlib.Path(target).parent / product.name)
            product.unlink()
        pathlib.Path(dep).unlink()
        user = pathlib.Path(root, 'User333.curry')
        user.write_text('module User333 where\nimport Dep333\nvalue2 = value\n')
        pathlib.Path(main).write_text('module Main333 where\nimport User333\nmain = value2\n')
        other = pathlib.Path(root, 'Other333.curry')
        other.write_text('module Other333 where\nimport Dep333\nmain = value\n')
        os.environ['OBJMAKE_LIBRARY'] = str(library)
        os.environ['SPRITE_FRONTEND_WARNINGS'] = '0'
        cmd = [sys.executable, '-m', 'curry.tools.make']
        icy = None
        if form in ('icy', 'mixed'):
            source = main if form == 'icy' else str(other)
            child = subprocess.run(cmd + ['--icy', source], timeout=240,
                capture_output=True, text=True)
            assert child.returncode == 0, child.stdout + child.stderr
            original = _filenames.icurryfilename(source)
            standalone = pathlib.Path(root, 'standalone')
            standalone.mkdir()
            icy = standalone / (pathlib.Path(source).stem + '.icy')
            for suffix in ('.icy', '.fint', '.icurry', '.icy.imports'):
                shutil.copy2(original[:-4] + suffix, icy.with_suffix(suffix))
        pathlib.Path(target + config.module_object_suffix() + '.abi').unlink()
        args = {
            'single': ['--so', main],
            'output': ['--so', '--output', root + '/output' + config.module_object_suffix(), main],
            'batch': ['--so', main, str(other)],
            'jobs-one': ['--so', '--jobs', '2', main],
            'jobs-two': ['--so', '--jobs', '2', main, str(other)],
            'rewrite': ['--rewrite-flat', '--cxx', main],
            'icy': ['--so', str(icy)],
            'mixed': ['--so', main, str(icy)],
            'prepare': ['-k', '--so', main, str(other)],
            'stage': ['--stage-library', '--so', '--jobs', '2', main, str(other)],
        }[form]
        if form == 'stage':
            child = subprocess.run(cmd + ['--icy', main, str(other)], timeout=240,
                capture_output=True, text=True)
            assert child.returncode == 0, child.stdout + child.stderr
            shutil.copytree(pathlib.Path(root, '.curry'), library / '.curry', dirs_exist_ok=True)
            for source in (pathlib.Path(main), user, other):
                shutil.copy2(source, library / source.name)
                source.unlink()
            os.environ['CURRYPATH'] = str(library)
            args[-2:] = [str(library / 'Main333.curry'), str(library / 'Other333.curry')]
        if form == 'prepare':
            from testrunner.prepare import command
            invocation = command(os.environ['SPRITE_HOME'], 'cxx', [main, str(other)])
        else:
            invocation = cmd + args
        graph = form in ('batch', 'jobs-one', 'jobs-two', 'prepare', 'stage')
        expected = dict(Dep333='installation' if graph else 'private',
            User333='installation' if form == 'stage' else 'user')
        if form != 'rewrite':
            expected['Main333'] = 'installation' if form == 'stage' else 'user'
        if form in ('batch', 'jobs-two', 'mixed', 'prepare', 'stage'):
            expected['Other333'] = 'installation' if form == 'stage' else 'user'
        if form == 'rewrite':
            expected = {}
        countdir = pathlib.Path(os.environ['OBJMAKE_COUNTS'])
        for iteration in (1, 2):
            before = set(countdir.glob('*.json'))
            child = subprocess.run(invocation, timeout=240, capture_output=True, text=True)
            assert child.returncode == 0, child.stdout + child.stderr
            records = [json.loads(p.read_text()) for p in set(countdir.glob('*.json')) - before]
            events = [event for record in records for event in record.get('compiled', [])]
            wanted = expected if iteration == 1 else {} if graph else {'Dep333': 'private'}
            if form == 'rewrite':
                wanted = {}
            if iteration == 2 and form in ('icy', 'mixed'):
                wanted['Main333' if form == 'icy' else 'Other333'] = 'user'
            observed = Counter(event['name'] for event in events)
            assert observed == Counter({name: 1 for name in wanted}), (form, iteration, observed, wanted)
            for event in events:
                assert event['stamped'], event
                for key in ('object', 'stamp'):
                    path = pathlib.Path(event[key])
                    destination = 'installation' if path.is_relative_to(library) else 'user' if path.is_relative_to(root) else 'private'
                    assert destination == wanted[event['name']], (form, event, wanted)
        '''.replace('FORM', repr(form)), roles=None)

  def test_installed_import_private(self):
    self.installed_import(False)

  def test_installed_import_private_output(self):
    self.installed_import(True)

  def installed_import(self, output):
    self.build('''
        import shutil
        from unittest import mock
        from curry.backends.cxx.toolchain import Cpp2So
        run('--so', dep)
        library = pathlib.Path(root, 'library')
        shutil.copytree(config.system_curry_path(), library)
        shutil.copy2(dep, library / 'Dep333.curry')
        stem = _filenames.icurryfilename(dep)[:-4]
        target = _filenames.icurryfilename(str(library / 'Dep333.curry'))[:-4]
        for product in pathlib.Path(stem).parent.glob('Dep333.*'):
            shutil.copy2(product, pathlib.Path(target).parent / product.name)
            product.unlink()
        pathlib.Path(dep).unlink()
        installed = config.installed_path
        def installation(*parts):
            if parts[:2] == ('curry', 'lib'):
                return str(library.joinpath(*parts[2:]))
            return installed(*parts)
        prelude = _filenames.replacesuffix(str(library / 'Dep333.curry'), config.module_object_suffix())
        pathlib.Path(Cpp2So.stampfile(prelude)).unlink()
        before = {str(p): p.read_bytes() for p in library.rglob('*') if p.is_file()}
        completed = {}
        compile_object = Cpp2So.__call__
        def capture(compiler, *args, **kwds):
            result = compile_object(compiler, *args, **kwds)
            completed[_filenames.module_name(result)] = result
            return result
        with mock.patch.object(config, 'installed_path', installation), \
             mock.patch.object(config, 'system_curry_path', lambda: str(library)), \
             mock.patch.object(Cpp2So, '__call__', capture):
            config.currypath(reset=True)
            run('--so', *(['--output', root + '/output' + config.module_object_suffix()] if OUTPUT else []), main)
        after = {str(p): p.read_bytes() for p in library.rglob('*') if p.is_file()}
        assert before == after, 'an unnamed import changed the installation'
        assert 'Dep333' in completed, completed
        assert not completed['Dep333'].startswith(str(library)), completed
        assert completed['Main333'].startswith(root), completed
        '''.replace('OUTPUT', repr(output)), roles=('parent',))

  def test_standalone_future_object(self):
    self.standalone_update(False)

  def test_standalone_equal_timestamps(self):
    self.standalone_update(True)

  def standalone_update(self, equal):
    self.build('''
        import shutil
        from unittest import mock
        from curry.backends.cxx import image
        source = pathlib.Path(root, 'Alone333.curry')
        source.write_text('module Alone333 where\\nmain = True\\n')
        run('--cxx', str(source))
        standalone = pathlib.Path(root, 'standalone')
        standalone.mkdir()
        icy = standalone / 'Alone333.icy'
        original = _filenames.icurryfilename(str(source))
        for suffix in ('.icy', '.fint', '.icurry', '.icy.imports'):
            shutil.copyfile(original[:-4] + suffix, icy.with_suffix(suffix))
        run('--so', str(icy))
        obj = icy.with_suffix(config.module_object_suffix())
        text = icy.read_text()
        assert 'True' in text
        icy.write_text(text.replace('True', 'False'))
        ensure = image.ensure
        def dated(*args, **kwds):
            result = ensure(*args, **kwds)
            stamp = pathlib.Path(result[0]).stat().st_mtime_ns
            if not EQUAL:
                stamp += 1000000000000
            os.utime(obj, ns=(stamp, stamp))
            return result
        with mock.patch.object(image, 'ensure', dated):
            run('--so', str(icy))
        # Read the object in a fresh execution process, outside the compiler probe.
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join(p for p in env.get('PYTHONPATH', '').split(os.pathsep)
            if p != str(pathlib.Path(root, 'probe')))
        code = "import curry; curry.reset(interpret='new', jit='off'); m = curry._interpreter_.load(%r); assert curry.eval(m.main).one() is False" % str(obj)
        result = subprocess.run([sys.executable, '-c', code], env=env,
            timeout=120, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        '''.replace('EQUAL', repr(equal)), roles=('parent',))

  def test_serial_failed_import(self):
    self.failed_import(False, False)

  def test_deferred_failed_import(self):
    self.failed_import(True, False)

  def test_parallel_deferred_failed_import(self):
    self.failed_import(True, True)

  def failed_import(self, output, parallel):
    self.build('''
        from unittest import mock
        from curry import exceptions, toolchain
        import contextlib, io
        run('--so', main)
        original = toolchain.makecurry
        attempted = []
        def fail(plan, name, *args, **kwds):
            attempted.append(_filenames.module_name(name))
            if name.endswith('Dep333.curry'):
                raise exceptions.CompileError('injected dependency failure')
            return original(plan, name, *args, **kwds)
        done = make.is_done
        def forced(plan, current, path=None):
            return False if _filenames.module_name(current) in ('Dep333', 'Main333') else done(plan, current, path)
        def failed_jobs(program, jobs, width, args, handler, **kwds):
            dependency = next(job for job in jobs if _filenames.module_name(job.currentfile) == 'Dep333')
            attempted.append('Dep333')
            handler.nerrors += 1
            return {dependency}
        errors = io.StringIO()
        with mock.patch.object(make, 'run_jobs', failed_jobs), \
             mock.patch.object(toolchain, 'makecurry', fail), \
             mock.patch.object(make, 'is_done', forced), contextlib.redirect_stderr(errors):
            try:
                run('--so', '-k', '--jobs', '2' if PARALLEL else '1', *(['--output', root + '/output.so'] if OUTPUT else []), main)
            except SystemExit as exc:
                assert exc.code == 1
            else:
                raise AssertionError('a failed build returned success')
        assert 'Dep333' in attempted, attempted
        assert 'Main333' not in attempted, attempted
        assert 'was not made because an import failed' in errors.getvalue(), errors.getvalue()
        '''.replace('OUTPUT', repr(output)).replace('PARALLEL', repr(parallel)), roles=('parent',))

  def test_changed_object_diagnostic(self):
    self.changed_product(False)

  def test_changed_stamp_diagnostic(self):
    self.changed_product(True)

  def changed_product(self, stamp):
    self.build('''
        from curry import interpreter, exceptions
        from curry.backends.cxx.toolchain import DiskBuild, Cpp2So
        run('--so', dep)
        interp = interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
        build = DiskBuild(interp)
        obj = _filenames.replacesuffix(dep, config.module_object_suffix())
        build.remember(obj)
        changed = Cpp2So.stampfile(obj) if STAMP else obj
        with open(changed, 'ab') as stream:
            stream.write(b'outside replacement')
        try:
            build.object('Dep333', Cpp2So(interp), [root])
        except exceptions.CompileError as exc:
            text = str(exc)
            assert 'Dep333' in text and repr(changed) in text and 'run sprite-make again' in text, text
        else:
            raise AssertionError('changed product was accepted')
        '''.replace('STAMP', repr(stamp)), roles=('parent',))

  def test_private_regeneration_uses_disk_emitter(self):
    self.build('''
        from unittest import mock
        from curry import interpreter
        from curry.toolchain import _destination, plans
        from curry.backends.cxx.toolchain import Cpp2So, ICurry2Cpp
        run('--cxx', main)
        interp = interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
        plan = make._buildplan(interp, icy=True, image=True, cxx=True, so=True)
        run('--so', dep)
        compiler = plan.stages[-2].step
        selected = _destination.select
        emit = ICurry2Cpp.__call__
        observed = []
        def private(path, products=(), force=False):
            return selected(path, products, force=force or path.endswith('Main333.cpp'))
        def checked(emitter, *args, **kwds):
            observed.append(emitter.build)
            assert emitter.build is compiler.build, 'private regeneration lost the disk build'
            return emit(emitter, *args, **kwds)
        with mock.patch.object(_destination, 'select', private), \
             mock.patch.object(ICurry2Cpp, '__call__', checked):
            compiler(_filenames.replacesuffix(main, '.cpp'), [root])
        assert observed, 'private regeneration was not exercised'
        ''', roles=('parent',))

  def test_cxx_only(self):
    self.cxx(False)

  def test_rewrite_flat_cxx(self):
    self.cxx(True)

  def cxx(self, rewrite):
    self.build('''
        run(*(['--rewrite-flat'] if REWRITE else []), '--cxx', main)
        for source in (dep, main):
            assert pathlib.Path(_filenames.replacesuffix(source, '.cpp')).is_file()
            assert not pathlib.Path(_filenames.replacesuffix(source, config.module_object_suffix())).exists()
            assert not pathlib.Path(_filenames.replacesuffix(source, config.module_object_suffix()) + '.abi').exists()
        '''.replace('REWRITE', repr(rewrite)), roles=('parent',))


  def test_cxx_form_single(self):
    self.cxx_form('single')

  def test_cxx_form_output(self):
    self.cxx_form('output')

  def test_cxx_form_batch(self):
    self.cxx_form('batch')

  def test_cxx_form_shared(self):
    self.cxx_form('shared')

  def test_cxx_form_jobs_one(self):
    self.cxx_form('jobs-one')

  def test_cxx_form_jobs_two(self):
    self.cxx_form('jobs-two')

  def test_cxx_form_rewrite(self):
    self.cxx_form('rewrite')

  def test_cxx_then_so(self):
    self.cxx_form('single', then_so=True)

  def cxx_form(self, form, then_so=False):
    self.build(r"""
        import shutil
        from collections import Counter
        form, then_so = FORM, THEN_SO
        lib = pathlib.Path(root, 'Lib333.curry')
        lib.write_text('module Lib333 where\nvalue = True\n')
        run('--so', str(lib))
        library = pathlib.Path(root, 'library')
        shutil.copytree(config.system_curry_path(), library)
        shutil.copy2(lib, library / lib.name)
        target = pathlib.Path(_filenames.icurryfilename(str(library / lib.name)))
        for product in pathlib.Path(_filenames.icurryfilename(str(lib))).parent.glob('Lib333.*'):
            shutil.copy2(product, target.parent / product.name)
            product.unlink()
        lib.unlink()
        pathlib.Path(str(target)[:-4] + config.module_object_suffix() + '.abi').unlink()
        pathlib.Path(dep).write_text('module Dep333 where\nimport Lib333\ndep = value\n')
        pathlib.Path(main).write_text('module Main333 where\nimport Dep333\nmain = dep\n')
        other = pathlib.Path(root, 'Other333.curry')
        other.write_text('module Other333 where\nimport Lib333\nmain = value\n')
        private = pathlib.Path(root, 'private')
        private.mkdir()
        cpp_records = pathlib.Path(root, 'cpp-records')
        cpp_records.mkdir()
        env = dict(os.environ, OBJMAKE_LIBRARY=str(library),
            OBJMAKE_CXX_PRODUCTS=str(cpp_records), TMPDIR=str(private),
            TMP=str(private), TEMP=str(private), SPRITE_FRONTEND_WARNINGS='0')
        cmd = [sys.executable, '-m', 'curry.tools.make']
        args = {
            'single': ['--cxx', main],
            'output': ['--cxx', '--output', root + '/output.cpp', main],
            'batch': ['--cxx', dep, main],
            'shared': ['--cxx', main, str(other)],
            'jobs-one': ['--cxx', '--jobs', '2', main],
            'jobs-two': ['--cxx', '--jobs', '2', main, str(other)],
            'rewrite': ['--rewrite-flat', '--cxx', main],
        }[form]
        suffix = config.module_object_suffix()
        def artifacts():
            return {str(p): (p.stat().st_mtime_ns, p.read_bytes())
                for p in pathlib.Path(root).rglob('*')
                if p.is_file() and (p.name.endswith(suffix) or p.name.endswith(suffix + '.abi'))}
        original = artifacts()
        cpp_before = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in library.rglob('*.cpp')}
        wanted = {'Main333', 'Dep333'}
        if form in ('shared', 'jobs-two'):
            wanted.add('Other333')
        for iteration in (1, 2):
            before = set(cpp_records.glob('*.json'))
            child = subprocess.run(cmd + args, env=env, timeout=240, capture_output=True, text=True)
            assert child.returncode == 0, child.stdout + child.stderr
            generated = [p for record in set(cpp_records.glob('*.json')) - before
                for p in json.loads(record.read_text())]
            expected = wanted if iteration == 1 else set()
            assert Counter(pathlib.Path(p).stem for p in generated) == Counter({name: 1 for name in expected}), (form, iteration, generated)
            assert all(pathlib.Path(p).parent == pathlib.Path(_filenames.icurryfilename(main)).parent for p in generated), generated
            assert artifacts() == original, (form, iteration)
            assert {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in library.rglob('*.cpp')} == cpp_before
            assert not list(private.rglob('*.cpp'))
            for name in wanted:
                assert pathlib.Path(_filenames.replacesuffix(root + '/' + name + '.curry', '.cpp')).is_file()
            if form == 'output':
                assert pathlib.Path(root, 'output.cpp').read_bytes() == pathlib.Path(_filenames.replacesuffix(main, '.cpp')).read_bytes()
        if then_so:
            env.pop('OBJMAKE_CXX_PRODUCTS')
            countdir = pathlib.Path(os.environ['OBJMAKE_COUNTS'])
            before = set(countdir.glob('*.json'))
            code = "\n".join([
                "import sitecustomize",
                "from curry.tools import make",
                "from curry.backends.cxx.toolchain import Cpp2So",
                "from curry import interpreter",
                "make.main('sprite-make', ['--so', %r])" % main,
                "checker = Cpp2So(interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'}))",
                "for event in sitecustomize.compiled:",
                "    assert event['stamped'], event",
                "    assert checker.stamp_is_current(event['object'], %r), event" % [root, str(library)],
            ])
            child = subprocess.run([sys.executable, '-c', code], env=env,
                timeout=240, capture_output=True, text=True)
            assert child.returncode == 0, child.stdout + child.stderr
            events = [e for record in set(countdir.glob('*.json')) - before
                for e in json.loads(record.read_text())['compiled']]
            assert Counter(e['name'] for e in events) == Counter(dict(Lib333=1, Dep333=1, Main333=1)), events
        """.replace('FORM', repr(form)).replace('THEN_SO', repr(then_so)),
        roles=None, extra_probe=CXX_PRODUCTS)

  def test_build_import_environment(self):
    self.build(r"""
        from unittest import mock
        os.environ['SPRITE_DEBUG'] = '1'
        original_plan = make._buildplan
        observed = []
        def plan(interp, **kwds):
            assert '_SPRITE_BUILD_IMPORT' not in os.environ
            observed.append(kwds['image_importing'])
            return original_plan(interp, **kwds)
        original_popen = subprocess.Popen
        original_jobs = make.run_jobs
        launches = []
        def jobs(program, graph_jobs, *args, **kwds):
            for job in graph_jobs:
                job.importing = pathlib.Path(job.currentfile).stem == 'Dep333'
            return original_jobs(program, graph_jobs, *args, **kwds)
        def launch(argv, *args, **kwds):
            env = kwds.get('env', os.environ)
            if '--child' in argv:
                expected = '1' if pathlib.Path(argv[-1]).stem == 'Dep333' else '0'
                assert env.get('_SPRITE_BUILD_IMPORT') == expected
                launches.append(expected)
            else:
                assert '_SPRITE_BUILD_IMPORT' not in env
            return original_popen(argv, *args, **kwds)
        with mock.patch.object(make, '_buildplan', plan), mock.patch.object(subprocess, 'Popen', launch), mock.patch.object(make, 'run_jobs', jobs):
            for args, value in ((['--icy', main], '1'), (['--cxx', main], '1'),
                    (['--cxx', '--child', main], '1'), (['--cxx', '--child', main], '0'),
                    (['--cxx', '--jobs', '2', dep, main], '1')):
                if '--jobs' in args:
                    for source in (dep, main):
                        pathlib.Path(_filenames.replacesuffix(source, '.cpp')).unlink()
                os.environ['_SPRITE_BUILD_IMPORT'] = value
                run(*args)
                assert '_SPRITE_BUILD_IMPORT' not in os.environ
            os.environ['_SPRITE_BUILD_IMPORT'] = '1'
            run('--subdir')
            assert '_SPRITE_BUILD_IMPORT' not in os.environ
        assert observed == [False, False, True, False, False], observed
        assert launches == ['1', '0'], launches
        """, roles=None)

  def test_python_frontend_launcher(self):
    self.build(r'''
        from unittest import mock
        from curry.toolchain import _frontend
        launcher = pathlib.Path(root, 'frontend_launcher.py')
        launcher.write_text(
            'import subprocess, sys\n'
            'raise SystemExit(subprocess.run(sys.argv[1:], timeout=120).returncode)\n')
        command = _frontend.command
        launched = []
        def wrapped(*args, **kwds):
            launched.append(True)
            return [sys.executable, str(launcher)] + command(*args, **kwds)
        with mock.patch.object(_frontend, 'command', wrapped):
            run('--rewrite-flat', '--cxx', main)
        assert launched, 'the Python front end was not exercised'
        # Unrelated -c processes also inherit the probe and leave no role record.
        child = subprocess.run([sys.executable, '-c', 'pass'], timeout=120)
        assert child.returncode == 0
        unrelated = pathlib.Path(root, 'tools', 'make.py')
        unrelated.parent.mkdir()
        unrelated.write_text('def main(): pass\nmain()\n')
        child = subprocess.run([sys.executable, str(unrelated)], timeout=120)
        assert child.returncode == 0
        ''', roles=('parent',))

  def os_launch_family(self, names):
    for name in names:
      if not hasattr(os, name):
        continue
      for unprobed in (False, True):
        with self.subTest(api=name, unprobed=unprobed):
          body = r'''
              import shlex
              name, unprobed = CASE
              argv = [sys.executable, '-m', 'curry.tools.make', '--cxx', main]
              env = dict(os.environ)
              if unprobed:
                  env['PYTHONPATH'] = os.pathsep.join(p for p in env.get('PYTHONPATH', '').split(os.pathsep)
                      if p != str(pathlib.Path(root, 'probe')))
              # Non-e variants and shells inherit this environment.
              os.environ.update(env)
              launch = getattr(os, name)
              if name.startswith('posix_spawn'):
                  pid = launch(sys.executable, argv, env)
                  assert os.waitpid(pid, 0)[1] == 0
              elif name.startswith(('spawn', 'exec')):
                  family = 'spawn' if name.startswith('spawn') else 'exec'
                  suffix = name[len(family):]
                  args = [os.P_WAIT] if family == 'spawn' else []
                  args += [sys.executable]
                  args += argv if suffix.startswith('l') else [argv]
                  if suffix.endswith('e'):
                      args.append(env)
                  result = launch(*args)
                  assert family == 'spawn' and result == 0, result
              else:
                  command = subprocess.list2cmdline(argv) if os.name == 'nt' else shlex.join(argv)
                  if name == 'system':
                      assert launch(command) == 0
                  else:
                      stream = launch(command)
                      stream.read()
                      assert stream.close() is None
              '''.replace('CASE', repr((name, unprobed)))
          if unprobed:
            with self.assertRaisesRegex(AssertionError,
                r'compiler launch has no completed probe record: os\.' + name + r' '):
              self.build(body, roles=('make',))
          else:
            self.build(body, roles=('make',))

  def test_spawn_without_probe_is_rejected(self):
    self.os_launch_family(('spawnl', 'spawnle', 'spawnlp', 'spawnlpe',
        'spawnv', 'spawnve', 'spawnvp', 'spawnvpe'))

  def test_posix_spawn_without_probe_is_rejected(self):
    self.os_launch_family(('posix_spawn', 'posix_spawnp'))

  def test_exec_without_probe_is_rejected(self):
    self.os_launch_family(('execl', 'execle', 'execlp', 'execlpe',
        'execv', 'execve', 'execvp', 'execvpe'))

  def test_system_without_probe_is_rejected(self):
    self.os_launch_family(('system',))

  def test_popen_without_probe_is_rejected(self):
    self.os_launch_family(('popen',))

  def test_unlisted_unprobed_compiler_is_rejected(self):
    with self.assertRaisesRegex(AssertionError, 'compiler launch has no completed probe record'):
      self.build('''
        run('--cxx', dep)
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join(p for p in env.get('PYTHONPATH', '').split(os.pathsep)
            if p != str(pathlib.Path(root, 'probe')))
        child = subprocess.run([sys.executable, '-m', 'curry.tools.make', '--cxx', main],
            env=env, timeout=120, capture_output=True, text=True)
        assert child.returncode == 0, child.stdout + child.stderr
        ''', roles=('parent',))

  def test_missing_compiler_record_is_rejected(self):
    with self.assertRaisesRegex(AssertionError, 'compiler launch has no completed probe record'):
      self.build('''
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join(p for p in env.get('PYTHONPATH', '').split(os.pathsep)
            if p != str(pathlib.Path(root, 'probe')))
        child = subprocess.run([sys.executable, '-m', 'curry.tools.make', '--cxx', main],
            env=env, timeout=120, capture_output=True, text=True)
        assert child.returncode == 0, child.stdout + child.stderr
        ''', roles=('parent', 'make'))

  def test_standalone_without_candidates(self):
    self.build(r'''
        import shutil
        from types import SimpleNamespace
        from unittest import mock
        from curry import interpreter
        run('--cxx', main)
        standalone = pathlib.Path(root, 'standalone')
        standalone.mkdir()
        icy = standalone / 'Main333.icy'
        original = _filenames.icurryfilename(main)
        for suffix in ('.icy', '.fint', '.icurry', '.icy.imports'):
            shutil.copyfile(original[:-4] + suffix, icy.with_suffix(suffix))
        plan = make._buildplan(interpreter.Interpreter(
            flags={'interpret': 'all', 'jit': 'off'}), icy=True, image=True, cxx=True)
        args = SimpleNamespace(so=False, icy=True, image=True, cxx=True, output=None)
        with mock.patch.object(plan, 'prune_stale', return_value=[]):
            make._convert_icy('sprite-make', str(icy), args, plan)
        assert icy.with_suffix('.cpp').is_file()
        ''', roles=('parent',))


if __name__ == '__main__':
  import unittest
  unittest.main()
