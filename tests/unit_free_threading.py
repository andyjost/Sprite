'''Python-side concurrency and publication protocols.

On an ordinary build the GIL still serializes Python bytecode: these tests
exercise ownership, publication, and lock order there, but do not prove the
absence of Python data races. CI also runs them on 3.14t without the GIL.
Two Curry evaluations still serialize their steps at the runtime heap;
parallel Curry execution (epic #28) is outside this contract.
'''
import cytest # from ./lib; must be first
import curry, os, sys, sysconfig, unittest

CHILD = '''
import cytest, curry, concurrent.futures, contextlib, importlib, json, os
import pathlib, subprocess, sys, tempfile, threading, time, zlib
from unittest import mock
from curry import config
from curry.objects.handle import getHandle
from curry.toolchain import _productcache, _productlock, _system, plans
from curry.backends.cxx import toolchain, materialize

def together(*functions):
  barrier = threading.Barrier(len(functions))
  def run(function):
    barrier.wait(timeout=20)
    return function()
  with concurrent.futures.ThreadPoolExecutor(max_workers=len(functions)) as pool:
    jobs = [pool.submit(run, function) for function in functions]
    return [job.result(timeout=60) for job in jobs]

def json_module(directory, name, value=42):
  productdir = os.path.join(directory, '.curry', config.intermediate_subdir())
  os.makedirs(productdir, exist_ok=True)
  path = os.path.join(productdir, name + '.img')
  cytest.write_module_image(path, cytest.json_module(name, value))
  return path
'''

class TestFreeThreading(cytest.TestCase):
  def child(self, code, timeout=120):
    proc = cytest.run_in_subprocess(CHILD + code, timeout, address_space=4 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_extension_keeps_the_requested_gil_mode(self):
    if sysconfig.get_config_var('Py_GIL_DISABLED'):
      self.assertEqual(sys._is_gil_enabled(), os.environ.get('PYTHON_GIL') == '1')

  def test_import_build_evaluate_and_consume(self):
    self.child('''
curry.reset(interpret='new')
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  filename = os.path.join(directory, 'ThreadSurface.curry')
  with open(filename, 'w') as stream:
    stream.write('module ThreadSurface where\\ninc :: Int -> Int\\ninc x = x + 1\\n')
  # Prepare only the frontend products; both threads materialize the module.
  plan = plans.makeplan(flags=plans.MAKE_ICURRY)
  curry.toolchain.makecurry(plan, filename, [directory], is_sourcefile=True)
  def work():
    module = curry.import_(pathlib.Path(filename))
    for n in range(8):
      assert curry.eval(module.inc(n)).one() == n + 1
      assert list(curry.eval(curry.term([n, n+1]))) == [[n, n+1]]
      assert curry.eval(curry.parse('%d + 2' % n)).one() == n + 2
      assert curry.info(module).symbols['inc'].signature == 'Int -> Int'
    assert 'inc' in getattr(module, '.symbols')
    assert curry.modules['ThreadSurface'] is module
    return module
  from curry.interpreter.import_ import load
  from curry import icurry
  building, observed = threading.Event(), threading.Event()
  load_symbols = load.loadSymbols
  def paused(interp, obj, module, **kwds):
    if isinstance(obj, icurry.IModule) and obj.fullname == 'ThreadSurface':
      building.set()
      assert observed.wait(20)
    return load_symbols(interp, obj, module, **kwds)
  def observe():
    assert building.wait(20)
    try:
      assert 'ThreadSurface' not in cytest.raw.interp().modules
      assert 'ThreadSurface' not in curry.modules
    finally:
      observed.set()
  with mock.patch.object(load, 'loadSymbols', paused):
    first, second, _ = together(work, work, observe)
  assert first is second
  assert set(curry.modules) == {'Prelude', 'ThreadSurface'}, list(curry.modules)
print('ok')
''')

  def test_loader_inputs_snapshots_concurrent_module_publication(self):
    self.child('''
from curry.toolchain import _findcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
# Load the Prelude before installing the observed registry.
curry.term(True)
paused, published = threading.Event(), threading.Event()
reader = threading.local()

def publication():
  if getattr(reader, 'active', False):
    paused.set()
    assert published.wait(60)

class Registry(dict):
  def __iter__(self):
    iterator = super().__iter__()
    yield next(iterator)
    # Keep a real dictionary iterator alive across the insertion.
    publication()
    yield from iterator

  def copy(self):
    # The fixed reader copies in one built-in call before publication.
    snapshot = super().copy()
    publication()
    return snapshot

original = interp._modules
registry = Registry(original)
interp._modules = registry
try:
  with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
    json_module(directory, 'RegistryLate')
    def observe():
      reader.active = True
      try:
        with _findcurry.loader_inputs(interp=interp) as inputs:
          assert isinstance(inputs, dict)
      finally:
        reader.active = False
    def publish():
      assert paused.wait(60)
      try:
        module = interp.import_('RegistryLate', currypath=[directory])
        assert registry['RegistryLate'] is module
      finally:
        published.set()
    together(observe, publish)
    assert 'RegistryLate' in registry
finally:
  interp._modules = original
print('ok')
''')

  def test_two_threads_translate_with_a_cold_cache(self):
    for operation in ('parse', 'import'):
      with self.subTest(operation=operation):
        self.child('operation = %r\n' % operation + '''
from curry import cache
from curry.toolchain import _interfaceview
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
curry.reset(interpret='new')
original_view = _interfaceview._view

@contextlib.contextmanager
def contended_view(*args, **kwds):
  # Translation owns a product lock. Force another thread to own the heap
  # while constructing its interface view, so a heap wait cannot slip by
  # merely because the native metadata gate happened to be free.
  assert getattr(_productlock._local, 'held', {})
  entered, release = threading.Event(), threading.Event()
  def hold_heap():
    entered.set()
    assert release.wait(60)
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    job = pool.submit(native._metadata_call, hold_heap)
    try:
      assert entered.wait(60)
      with original_view(*args, **kwds) as library:
        release.set()
        job.result(timeout=60)
        yield library
    finally:
      release.set()
      job.result(timeout=60)

with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  # Each child owns an initially absent cache, regardless of the runner's.
  os.environ['SPRITE_CACHE_FILE'] = os.path.join(directory, 'icurry.db')
  cache.reset()
  _interfaceview._views.clear()
  def work(n):
    if operation == 'parse':
      goal = curry.parse('%d + 2' % (710000 + n))
    else:
      name = 'ColdThread%d' % n
      filename = pathlib.Path(directory, name + '.curry')
      filename.write_text('module %s where\\ngoal :: Int\\ngoal = %d\\n'
                          % (name, 710002 + n), encoding='ascii')
      goal = curry.import_(filename).goal
    return curry.eval(goal).one()
  with mock.patch.object(_interfaceview, '_view', contended_view):
    assert together(lambda: work(0), lambda: work(1)) == [710002, 710003]
print('ok')
''')

  @unittest.skipIf(sys.platform == 'win32', 'directory permissions need POSIX')
  def test_translation_prepares_a_private_dependency_under_contention(self):
    self.child('''
from curry import cache
from curry.toolchain import _destination, _filenames
from curry.backends.cxx import tiered
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
curry.reset(interpret='new')
original_select = _destination.select
original_copy = tiered._private_copy
copies = []

def copy_inputs(raw):
  if raw.fullname == 'ColdDependency':
    assert getattr(_productlock._local, 'held', {})
    assert 'ColdDependency' not in curry.modules
    copies.append(raw.fullname)
  return original_copy(raw)

def contended_select(filename, *args, **kwds):
  if os.path.basename(filename) != 'ColdDependency.curry':
    return original_select(filename, *args, **kwds)
  assert getattr(_productlock._local, 'held', {})
  assert _destination.needs_private(filename, ())
  entered, release = threading.Event(), threading.Event()
  def hold_heap():
    entered.set()
    assert release.wait(60)
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    job = pool.submit(native._metadata_call, hold_heap)
    try:
      assert entered.wait(60)
      selected = original_select(filename, *args, **kwds)
      assert selected != filename
      assert os.path.isfile(selected)
      return selected
    finally:
      release.set()
      job.result(timeout=60)

with tempfile.TemporaryDirectory() as directory:
  os.environ['SPRITE_CACHE_FILE'] = os.path.join(directory, 'icurry.db')
  cache.reset()
  root = pathlib.Path(directory)
  dependency = root / 'dependency' / 'ColdDependency.curry'
  dependency.parent.mkdir()
  dependency.write_text('module ColdDependency where\\nvalue :: Int\\nvalue = 42\\n',
                        encoding='ascii')
  productdir = pathlib.Path(_filenames.icurryfilename(str(dependency))).parent
  productdir.mkdir(parents=True)
  productdir.chmod(0o555)
  source = root / 'ColdImporter.curry'
  source.write_text('module ColdImporter where\\nimport ColdDependency\\ngoal = value\\n',
                   encoding='ascii')
  def translate():
    plan = plans.makeplan(flags=plans.MAKE_ICURRY)
    return curry.toolchain.makecurry(plan, str(source),
        [directory, str(dependency.parent)], is_sourcefile=True)
  try:
    with mock.patch.object(_destination, 'select', contended_select), \\
        mock.patch.object(tiered, '_private_copy', copy_inputs):
      with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        output = pool.submit(translate).result(timeout=60)
    assert copies == ['ColdDependency'], copies
    assert pathlib.Path(output).is_file()
    assert not list(productdir.iterdir()), list(productdir.iterdir())
  finally:
    productdir.chmod(0o755)
print('ok')
''')

  def test_directory_critical_sections_reject_reentry(self):
    for operation in ('copy', 'finish'):
      with self.subTest(operation=operation):
        self.child('operation = %r\n' % operation + '''
from curry.backends.cxx import tiered
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
from curry.icurry.types import IModule
curry.reset(interpret='new', jit='off')
entered = threading.Event()
jobs = []

def heap_owner():
  # This is submit's heap -> directory order. The timed acquisition only
  # breaks the pre-fix deadlock so the test can report it and join the owner.
  entered.set()
  lock = tiered._state.directory_lock
  assert lock.acquire(timeout=30), 'directory lock deadlock guard'
  try:
    return tiered._tmpdir()
  finally:
    lock.release()

def reenter():
  jobs.append(pool.submit(native._metadata_call, heap_owner))
  assert entered.wait(60)
  try:
    curry.term(True)
  except curry.ReentrancyError:
    return
  raise AssertionError('public reentry was not rejected')

original_copy = tiered._copy_inputs
original_remove = tiered.shutil.rmtree
def copy_inputs(raw):
  reenter()
  return original_copy(raw)
def remove(*args, **kwds):
  reenter()
  return original_remove(*args, **kwds)

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'ReentryCopy.curry')
  source.write_text('module ReentryCopy where\\nvalue = True\\n', encoding='ascii')
  raw = IModule('ReentryCopy', [], [], [], filename=str(source))
  tiered._tmpdir()
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    try:
      if operation == 'copy':
        with mock.patch.object(tiered, '_copy_inputs', copy_inputs):
          copied, _ = tiered._private_copy(raw)
        assert pathlib.Path(copied).read_bytes() == source.read_bytes()
      else:
        with mock.patch.object(tiered.shutil, 'rmtree', remove):
          tiered.finish()
    finally:
      for job in jobs:
        assert job.result(timeout=60) == tiered._state.tmpdir
  tiered.finish()
print('ok')
''')

  def test_private_copy_waits_for_complete_object_provenance(self):
    self.child('''
from curry.backends.cxx import image, tiered
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
from curry.toolchain import _filenames
curry.reset(interpret='all', jit='off')
paused, resume = threading.Event(), threading.Event()
original_digest = image.digest
writer = threading.local()
lock = tiered._state.directory_lock

class ObservedLock:
  def __enter__(self):
    if not lock.acquire(blocking=False):
      # A copier that waits for the writer is correct. Let the writer finish
      # only once that wait is known, without a scheduler-dependent sleep.
      resume.set()
      assert lock.acquire(timeout=60)
    return self
  def __exit__(self, *exc):
    lock.release()

def digest(path):
  if getattr(writer, 'active', False) and path == objectfile:
    paused.set()
    assert resume.wait(60)
  return original_digest(path)

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'CopyRecord.curry')
  source.write_text('module CopyRecord where\\nvalue = True\\n', encoding='ascii')
  raw = getHandle(curry.import_(source)).icurry
  generation = raw._loaded_generation
  assert generation.object is None
  objectfile = os.path.splitext(_filenames.icurryfilename(str(source)))[0] + config.module_object_suffix()
  for path in (objectfile, os.path.splitext(objectfile)[0] + '.cpp',
               objectfile + '.abi', objectfile + '.imports'):
    pathlib.Path(path).write_bytes(b'new object provenance')
  def acquire():
    writer.active = True
    generation.acquire_object(objectfile)
  # Observe only the copier's acquisition; the writer uses the real mutex.
  with mock.patch.object(image, 'digest', digest):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      job = pool.submit(native._metadata_call, acquire)
      try:
        assert paused.wait(60)
        with mock.patch.object(tiered._state, 'directory_lock', ObservedLock()):
          copied, _ = tiered._private_copy(raw)
        assert pathlib.Path(copied).read_bytes() == source.read_bytes()
      finally:
        resume.set()
        job.result(timeout=60)
  assert generation.object == objectfile
  assert generation.product_digest('object') == original_digest(objectfile)
  tiered.finish()
print('ok')
''')

  def test_private_copy_checks_the_copied_object_bytes(self):
    self.child('''
from curry.backends.cxx import tiered
from curry.toolchain import _filenames
curry.reset(interpret='all', jit='off')
with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'CopyBytes.curry')
  source.write_text('module CopyBytes where\\nvalue = True\\n', encoding='ascii')
  parent = pathlib.Path(directory, 'CopyBytesParent.curry')
  parent.write_text('module CopyBytesParent where\\nimport CopyBytes\\nvalue2 = value\\n',
                    encoding='ascii')
  raw = getHandle(curry.import_(parent)).icurry
  generation = getHandle(curry.modules['CopyBytes']).icurry._loaded_generation
  objectfile = os.path.splitext(_filenames.icurryfilename(str(source)))[0] + config.module_object_suffix()
  for path in (objectfile, os.path.splitext(objectfile)[0] + '.cpp',
               objectfile + '.abi', objectfile + '.imports'):
    pathlib.Path(path).write_bytes(b'loaded bytes')
  generation.acquire_object(objectfile)
  copied, roots = tiered._private_copy(raw)
  destination = os.path.splitext(_filenames.icurryfilename(
      os.path.join(roots[0], 'CopyBytes.curry')))[0] + config.module_object_suffix()
  assert pathlib.Path(destination).read_bytes() == b'loaded bytes'
  original_link = os.link
  for fallback in (False, True):
    # Producers replace files by rename. Replace after source verification
    # but before linking (or the copy fallback), and check the destination.
    pathlib.Path(objectfile).write_bytes(b'loaded bytes')
    replaced = []
    def link(source, destination):
      if source == objectfile:
        replacement = objectfile + '.replacement'
        pathlib.Path(replacement).write_bytes(b'replaced bytes')
        os.replace(replacement, objectfile)
        replaced.append(source)
        if fallback:
          raise OSError('force the file-copy fallback')
      return original_link(source, destination)
    with mock.patch.object(tiered.os, 'link', link):
      try:
        tiered._private_copy(raw)
      except ValueError as exc:
        assert 'products of module CopyBytes changed since it was loaded' in str(exc)
      else:
        raise AssertionError('private copy accepted replaced object bytes')
    assert replaced == [objectfile], replaced
  tiered.finish()
print('ok')
''')

  def test_private_copies_keep_their_directory_lifetime(self):
    self.child('''
from curry.backends.cxx import tiered
from curry.icurry.types import IModule
tiered.finish()
with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'PrivateLifetime.curry')
  source.write_text('module PrivateLifetime where\\nvalue = True\\n', encoding='ascii')
  raw = IModule('PrivateLifetime', [], [], [], filename=str(source))
  first, second = together(lambda: tiered._private_copy(raw),
                           lambda: tiered._private_copy(raw))
  parent = tiered._tmpdir()
  assert first[0] != second[0]
  for copied, roots in (first, second):
    assert pathlib.Path(copied).read_bytes() == source.read_bytes()
    assert os.path.commonpath([parent, copied]) == parent
    assert roots[0] == os.path.dirname(copied)
  if hasattr(os, 'fork'):
    pid = os.fork()
    if pid == 0:
      assert tiered._state.tmpdir is None
      child = tiered._tmpdir()
      assert child != parent
      tiered.finish()
      assert not os.path.exists(child)
      assert os.path.exists(parent)
      os._exit(0)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    assert os.path.exists(parent)
  tiered.finish()
  assert tiered._state.tmpdir is None
  assert not os.path.exists(parent)
  replacement = tiered._tmpdir()
  assert replacement != parent
  tiered.finish()
  assert not os.path.exists(replacement)
print('ok')
''')

  def test_object_snapshot_sees_concurrent_module_publication(self):
    self.child('''
from curry.toolchain import _findcurry, _interfaces
from curry.backends.cxx import image
curry.reset(interpret='new', jit='off')
interp = cytest.raw.interp()
publish, published = threading.Event(), threading.Event()
reader = threading.local()
original_digest = _interfaces.digest
original_generation = _findcurry.loaded_generation
original_path = image._path
paths = []

def digest(*args, **kwds):
  result = original_digest(*args, **kwds)
  reader.ready = True
  return result

def generation(name, *args, **kwds):
  result = original_generation(name, *args, **kwds)
  if name == 'SnapshotLate' and getattr(reader, 'ready', False):
    reader.ready = False
    assert result is None
    publish.set()
    assert published.wait(60)
  return result

def path(*args, **kwds):
  if getattr(_productlock._local, 'held', {}):
    paths.append(args[1])
  return original_path(*args, **kwds)

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'SnapshotLate.curry')
  source.write_text('module SnapshotLate where\\nvalue = True\\n', encoding='ascii')
  plan = plans.makeplan(flags=plans.MAKE_ICURRY)
  curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  def load():
    assert publish.wait(60)
    try:
      curry.import_(source)
    finally:
      published.set()
  with mock.patch.object(_interfaces, 'digest', digest), \\
      mock.patch.object(_findcurry, 'loaded_generation', generation), \\
      mock.patch.object(image, '_path', path):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      job = pool.submit(load)
      try:
        with _findcurry.resolving(interp), \\
            _productlock.locked(os.path.join(directory, 'SnapshotReader.curry')):
          snapshot = _interfaces.object_snapshot(['SnapshotLate'], [directory])
      finally:
        publish.set()
        job.result(timeout=60)
  assert list(snapshot) == ['SnapshotLate']
  assert paths == [str(source)], paths
print('ok')
''')

  def test_reset_makes_another_threads_term_and_results_stale(self):
    self.child('''
curry.reset(interpret='new')
held = threading.Event()
reset = threading.Event()
def retain():
  term = curry.term([1, 2])
  results = curry.eval(term)
  started = curry.eval(curry.choice(1, 2))
  assert next(started) in (1, 2)
  held.set()
  assert reset.wait(20)
  for operation in (lambda: curry.eval(term).one(), lambda: next(results), lambda: next(started)):
    try:
      operation()
    except curry.StaleError:
      pass
    else:
      raise AssertionError('an old-session object was accepted')
def retire():
  assert held.wait(20)
  curry.reset(interpret='new')
  reset.set()
together(retain, retire)
assert curry.eval(curry.term(3)).one() == 3
print('ok')
''')

  def test_two_threads_compile_and_import_the_same_module(self):
    self.child('''
curry.reset(interpret='off')
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  json_module(directory, 'ThreadCompile')
  interp = cytest.raw.interp()
  # Every native metadata entry must be outside a file-production lock.
  from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
  original = native._metadata_call
  def metadata(action):
    assert not getattr(_productlock._local, 'held', {}), 'product -> heap'
    return original(action)
  def work():
    module = interp.import_('ThreadCompile', currypath=[directory])
    assert list(interp.eval(cytest.raw.expr(getHandle(module).symbols['goal']))) == [42]
    assert curry.modules['ThreadCompile'] is module
    return module
  with mock.patch.object(native, '_metadata_call', metadata):
    first, second = together(work, work)
  assert first is second
print('ok')
''')

  # Windows links the runtime import library without calling _sofilename.
  @cytest.posix_only('native import preparation while linking dependency objects')
  def test_first_use_compiles_while_a_producer_prepares_native_imports(self):
    self.child('''
curry.reset(interpret='off')
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  filename = os.path.join(directory, 'ThreadTrap.curry')
  with open(filename, 'w') as stream:
    stream.write('module ThreadTrap where\\ngoal :: Int\\ngoal = 42\\n')
  frontend = plans.makeplan(flags=plans.MAKE_ICURRY)
  jsonfile = curry.toolchain.makecurry(frontend, filename, [directory], is_sourcefile=True)
  imodule = curry.toolchain.loadicurry(jsonfile)
  interp = cytest.raw.interp()
  module = interp.import_(imodule, currypath=[directory])
  info = getHandle(module).symbols['goal'].info
  from curry.backends.cxx import curryrtbindings as native
  assert native.is_trapped(info), 'the first-use compile became eager'
  cppfile = materialize.product_file(imodule)
  interp.save(module, cppfile, module_main=False)
  ready, trapped, attempted = threading.Event(), threading.Event(), threading.Event()
  original_dependency = toolchain.Cpp2So._sofilename
  original_compile = materialize.compile_pending
  def dependency(step, name, currypath=None):
    if threading.current_thread().name == 'product-producer':
      ready.set()
      assert trapped.wait(20)
      attempted.set()
    return original_dependency(step, name, currypath)
  def compile_pending(entry):
    trapped.set()
    assert attempted.wait(20)
    return original_compile(entry)
  def producer():
    threading.current_thread().name = 'product-producer'
    return toolchain.Cpp2So(interp)(cppfile, [directory])
  def evaluate():
    assert ready.wait(20)
    assert curry.eval(module.goal).one() == 42
  with mock.patch.object(toolchain.Cpp2So, '_sofilename', dependency), \
       mock.patch.object(materialize, 'compile_pending', compile_pending):
    together(producer, evaluate)
  assert not native.is_trapped(info)
print('ok')
''')

  def test_forced_compile_preserves_a_product_under_a_reader(self):
    self.child('''
curry.reset(interpret='off')
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  jsonfile = json_module(directory, 'ThreadRecompile')
  interp = cytest.raw.interp()
  plan = plans.makeplan(interp, plans.MAKE_ALL)
  sofile = curry.toolchain.makecurry(plan, 'ThreadRecompile', [directory])
  cppfile = os.path.splitext(sofile)[0] + '.cpp'
  before = toolchain.Cpp2So.product_snapshot(sofile)
  compiling, read = threading.Event(), threading.Event()
  real_pexec = _system.pexec
  def pexec(cmd, *args, **kwds):
    if ('-shared' in cmd or '/LD' in cmd) and cppfile not in cmd and any('.compile-' in x for x in cmd):
      compiling.set()
      assert read.wait(20)
    return real_pexec(cmd, *args, **kwds)
  def writer():
    return toolchain.Cpp2So(interp)(cppfile, [directory])
  def reader():
    assert compiling.wait(20)
    assert toolchain.Cpp2So.product_snapshot(sofile) == before
    module = curry.load(sofile)
    values = list(interp.eval(cytest.raw.expr(getHandle(module).symbols['goal'])))
    assert values == [42], values
    read.set()
  with mock.patch.object(_system, 'pexec', pexec):
    together(writer, reader)
  assert before != toolchain.Cpp2So.product_snapshot(sofile)
  try:
    toolchain.Cpp2So(interp).stamp_is_current(sofile)
  except ValueError as exc:
    assert str(exc) == 'the products of module ThreadRecompile changed since it was loaded; reset the interpreter and import again', str(exc)
  else:
    raise AssertionError('rebuilt loaded object accepted')
  module = interp.modules['ThreadRecompile']
  assert list(interp.eval(cytest.raw.expr(getHandle(module).symbols['goal']))) == [42]
  curry.reset(interpret='off')
  assert toolchain.Cpp2So(cytest.raw.interp()).stamp_is_current(sofile)
print('ok')
''')

  def test_product_lock_has_thread_ownership(self):
    self.child('''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  filename = os.path.join(directory, 'Owned.cpp')
  entered, attempted, release, second = [threading.Event() for _ in range(4)]
  def first():
    with _productlock.locked(filename):
      with _productlock.locked(filename): # recursion belongs to this owner
        entered.set()
        assert attempted.wait(20)
        assert not second.wait(.1)
        release.set()
  def other():
    assert entered.wait(20)
    attempted.set()
    with _productlock.locked(filename) as waited:
      assert release.is_set() and waited
      second.set()
  together(first, other)
  assert second.is_set()
print('ok')
''')

  def test_python_import_hook_cannot_publish_an_old_session_after_reset(self):
    self.child('''
curry.reset(interpret='new')
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  json_module(directory, 'ThreadHook')
  curry.path.insert(0, directory)
  from curry.interpreter.import_ import load
  from curry import icurry
  building, release = threading.Event(), threading.Event()
  real_load = load.loadSymbols
  def paused(interp, obj, module, **kwds):
    if isinstance(obj, icurry.IModule) and obj.fullname == 'ThreadHook':
      building.set()
      assert release.wait(20)
    return real_load(interp, obj, module, **kwds)
  def importer():
    return importlib.import_module('curry.lib.ThreadHook')
  def resetter():
    assert building.wait(20)
    release.set()
    curry.reset(interpret='new')
  with mock.patch.object(load, 'loadSymbols', paused):
    old, _ = together(importer, resetter)
  assert 'curry.lib.ThreadHook' not in sys.modules
  try:
    curry.info(old)
  except curry.StaleError:
    pass
  else:
    raise AssertionError('hook retained an old-session module')
  current = importer()
  assert current is curry.modules['ThreadHook'] and current is not old
  assert len([hook for hook in sys.meta_path
      if getattr(hook, 'LIBPATH', None) == 'curry.lib.']) == 1
print('ok')
''')

  def test_cache_two_processes_and_two_threads(self):
    self.child('''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = os.path.join(directory, 'cache')
  code = """
import curry, os, sys, threading
from concurrent.futures import ThreadPoolExecutor
from curry.toolchain import _productcache
root, base = sys.argv[1:]
os.makedirs(base)
barrier = threading.Barrier(2)
def writer(number):
  source = os.path.join(base, str(number))
  os.mkdir(source)
  paths = []
  for suffix in ('.cpp', '.so', '.so.abi'):
    path = os.path.join(source, 'M' + suffix)
    with open(path, 'wb') as stream:
      stream.write((base + str(number)).encode() * 1000)
    paths.append(path)
  barrier.wait()
  for i in range(8):
    _productcache.store('digest', 'key', paths, cache_root=root)
    target = os.path.join(source, 'read')
    os.makedirs(target, exist_ok=True)
    placed = _productcache.restore('digest', 'key', target,
        ['M.cpp', 'M.so', 'M.so.abi'], cache_root=root)
    contents = [open(path, 'rb').read() for path in placed.values()]
    assert len(set(contents)) == 1
with ThreadPoolExecutor(2) as pool:
  list(pool.map(writer, range(2)))
"""
  children = [subprocess.Popen([sys.executable, '-c', code, root,
      os.path.join(directory, str(n))], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
      for n in range(2)]
  for child in children:
    out, err = child.communicate(timeout=60)
    assert child.returncode == 0, err.decode()
  entry = _productcache.lookup('digest', 'key', ['M.cpp', 'M.so', 'M.so.abi'], root)
  assert len({open(path, 'rb').read() for path in entry.values()}) == 1
  assert not any(name.endswith(('.tmp', '.old'))
      for parent, dirs, files in os.walk(root) for name in dirs + files)
print('ok')
''')

  def test_metadata_caches_publish_one_complete_object(self):
    self.child('''
from curry.utility.proptree import proptree
from curry.toolchain.flat2icurry import flatcurry as fc, interfaces
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  filename = os.path.join(directory, 'ThreadInterface.fint')
  with open(filename, 'w') as stream:
    stream.write(fc.show(fc.Prog('ThreadInterface', [], [], [], [])))
  def work():
    tree = proptree({'thread_field': {'value': 42}})
    interface = interfaces.load_interface(filename)
    assert tree.thread_field.value == 42 and interface.name == 'ThreadInterface'
    return type(tree), type(tree.thread_field), interface
  first, second = together(work, work)
  assert all(a is b for a, b in zip(first, second))
print('ok')
''')

  def test_child_environment_leaves_python_gil_to_the_user(self):
    from curry.backends.cxx import tiered
    from unittest import mock
    for value in (None, '0', '1'):
      env = os.environ.copy()
      env.pop('PYTHON_GIL', None)
      if value is not None:
        env['PYTHON_GIL'] = value
      with mock.patch.dict(os.environ, env, clear=True):
        child = dict(item.split('=', 1) for item in tiered._environment(cytest.raw.interp()))
        self.assertEqual(child.get('PYTHON_GIL'), value)
