"""Native records of explicit and loader-discovered Curry mappings."""
import cytest # from ./lib; must be first
from curry import config
import os, pathlib, tempfile, unittest


FIXTURE = r'''
import ctypes, hashlib, json, os, pathlib, subprocess, sys, sysconfig, threading
import curry
from curry import config
from curry.backends.cxx import curryrtbindings as rt, tiered
from curry.interpreter import Interpreter, session
from curry.objects.handle import getHandle
from curry.toolchain import plans
root = pathlib.Path(directory)
suffix = config.module_object_suffix()

def complete():
    assert not rt._curryrtbindings._mapping_inventory_error()
    if sys.platform != 'linux':
        print('SKIP mapping-table completeness: this reader uses Linux dl_iterate_phdr')
        return
    class Image(ctypes.Structure):
        _fields_ = [('base', ctypes.c_size_t), ('name', ctypes.c_char_p),
                    ('headers', ctypes.c_void_p), ('count', ctypes.c_ushort)]
    class Address(ctypes.Structure):
        _fields_ = [('filename', ctypes.c_char_p), ('base', ctypes.c_void_p),
                    ('symbol', ctypes.c_char_p), ('address', ctypes.c_void_p)]
    callback = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(Image),
                               ctypes.c_size_t, ctypes.c_void_p)
    images = []
    @callback
    def visit(info, size, context):
        images.append((info.contents.base, os.fsdecode(info.contents.name or b'')))
        return 0
    process = ctypes.CDLL(None)
    process.dl_iterate_phdr.argtypes = [callback, ctypes.c_void_p]
    process.dl_iterate_phdr(visit, None)
    process.dladdr.argtypes = [ctypes.c_void_p, ctypes.POINTER(Address)]
    process.dladdr.restype = ctypes.c_int
    entries = rt.object_mappings()
    handles = {e['handle'] for e in entries if e['handle']}
    import _ctypes
    for base, path in images:
        lib = ctypes.CDLL(path or None, mode=os.RTLD_NOLOAD | os.RTLD_LAZY)
        try:
            try:
                symbol = ctypes.addressof(ctypes.c_char.in_dll(lib, '_bom_'))
            except ValueError:
                continue
            owner = Address()
            assert process.dladdr(symbol, ctypes.byref(owner))
            # dlsym can find a dependency's symbol. Inspect the owning image.
            if owner.base == base:
                assert lib._handle in handles, (path, base, entries)
        finally:
            _ctypes.dlclose(lib._handle)
    _ctypes.dlclose(process._handle)

def mapped(path):
    if os.name == 'nt':
        query = ctypes.WinDLL('kernel32', use_last_error=True).GetModuleHandleW
        query.argtypes, query.restype = [ctypes.c_wchar_p], ctypes.c_void_p
        return bool(query(path))
    try:
        handle = ctypes.CDLL(path, mode=os.RTLD_NOLOAD | os.RTLD_LOCAL)
    except OSError:
        return False
    import _ctypes
    _ctypes.dlclose(handle._handle)
    return True

def entry(name, path=None):
    records = rt.object_mappings(name)
    assert len(records) == 1, records
    record = records[0]
    assert record['state'] == 'bound' and record['first'], record
    if path is not None:
        data = pathlib.Path(path).read_bytes()
        assert record['size'] == len(data), record
        assert record['sha256'] == hashlib.sha256(data).hexdigest(), record
        assert rt.first_object_matches(name, str(path)), record
    return record

def source(name, value=7):
    path = root / (name + '.curry')
    path.write_text('module %s where\nanswer :: Int\nanswer = %d\n' % (name, value))
    return path

def build(path):
    code = """
import curry
from curry.toolchain import plans
curry.reset(interpret='off', jit='off')
plan = plans.makeplan(curry._interpreter_, flags=plans.MAKE_ALL)
curry.toolchain.makecurry(plan, source, [directory], is_sourcefile=True)
"""
    subprocess.run([sys.executable, '-c', 'source, directory = %r\n' % ((str(path), directory),) + code],
                   check=True, timeout=120)
    from curry.toolchain import _filenames
    return _filenames.replacesuffix(str(path), suffix)

def handmade(name, body, runtime=False, libraries=()):
    src = root / (name + '.cpp')
    target = root / (name + suffix)
    src.write_text('#if defined(_WIN32)\n#include <windows.h>\n#endif\n'
        '#include "curryrt/bom.hpp"\n#include <stdexcept>\n'
        '#include <cstdlib>\n#include <atomic>\n#include <thread>\n'
        '#include "curryrt/object_mapping.hpp"\n#include "curryrt/dynload.hpp"\n'
        '#include "curryrt/evaluation.hpp"\n#include "curryrt/module.hpp"\n#include "curryrt/platform.hpp"\n'
        'using namespace curryrt;\n'
        '#if defined(_WIN32)\n#define EXPORT __declspec(dllexport)\n'
        '#else\n#define EXPORT\n#endif\nextern "C" {\n' + body + '\n}\n')
    include = os.path.realpath(config.installed_path('include'))
    cmd = [config.cxx_tool(), '-shared', '-fPIC', '-std=c++17', '-I'+include, str(src), '-o', str(target)]
    if os.name == 'nt':
        cmd = [config.cxx_tool(), '/LD', '/MD', '/std:c++17', '/EHsc', '/I'+include,
               str(src), '/link', '/OUT:'+str(target)]
    if runtime:
        library = 'libcurryrt.lib' if os.name == 'nt' else (
            'libcurryrt.dylib' if sys.platform == 'darwin' else 'libcurryrt.so')
        cmd.append(config.installed_path('lib', library))
    cmd.extend(libraries)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=root)
    assert result.returncode == 0, result.stdout + result.stderr
    return str(target)

RECORD = ('extern EXPORT bom::Module const _bom_;\n'
          'EXPORT bom::Module const _bom_ = {%s, %s, nullptr, nullptr, 0, nullptr, '
          'nullptr, 0, nullptr, 0, nullptr, 0%s};')
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestFirstMapping(cytest.TestCase):
  def scenario(self, code):
    with tempfile.TemporaryDirectory(prefix='sprite-mapping-') as directory:
      result = cytest.run_in_subprocess(
          'directory = %r\n' % directory + FIXTURE + code + '\ncomplete()\n',
          240, address_space=2_000_000_000)
      print(result.stdout, end='')
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_sha256(self):
    self.scenario(r'''
for size in (0, 1, 55, 56, 63, 64, 65, 127, 128, 129, 65536, 65537, 131071, 131072, 131073):
    path = root / 'bytes'
    data = bytes(i % 251 for i in range(size))
    path.write_bytes(data)
    result = rt.object_file_digest(str(path))
    assert result['sha256'] == hashlib.sha256(data).hexdigest(), (size, result)
    assert result['size'] == size
path = handmade('Digest', RECORD % ('bom::VERSION', '"Digest"', ''))
assert rt.object_file_digest(path)['sha256'] == hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
''')

  def test_first_reset_second_interpreter(self):
    self.scenario(r'''
path = source('MappingFirst')
obj = build(path)
curry.reset(interpret='new', jit='off')
module = curry.import_(path)
assert curry.eval(module.answer).one() == 7
before = entry('MappingFirst', obj)
curry.reset(interpret='new', jit='off')
assert curry.eval(curry.import_(path).answer).one() == 7
other = Interpreter(flags={'interpret': 'new', 'jit': 'off'})
assert other.eval(session.import_(other, path).answer).one() == 7
assert rt.object_mappings('MappingFirst') == [before]
''')

  def test_import_off(self):
    self.scenario(r'''
path = source('MappingOff')
obj = build(path)
curry.reset(interpret='off', jit='off')
assert curry.eval(curry.import_(path).answer).one() == 7
entry('MappingOff', obj)
''')

  def test_saved_object(self):
    self.scenario(r'''
path = source('MappingSaved')
payload = root / 'saved.unusual'
code = "import curry; curry.reset(interpret='off', jit='off'); curry.save(curry.import_(source), payload)"
subprocess.run([sys.executable, '-c', 'source, payload = %r\n' % ((str(path), str(payload)),) + code],
               check=True, timeout=120)
curry.reset(interpret='new', jit='off')
assert curry.eval(curry.load(payload).answer).one() == 7
entry('MappingSaved', payload)
''')

  def test_first_use(self):
    self.scenario(r'''
curry.reset(interpret='off', jit='off')
path = source('MappingFirstUse')
plan = plans.makeplan(None, flags=plans.MAKE_ICURRY)
icy = curry.toolchain.makecurry(plan, str(path), [directory], is_sourcefile=True)
interp = curry._interpreter_
module = interp.import_(curry.toolchain.loadicurry(icy), currypath=list(interp.path))
assert rt.is_trapped(getHandle(module).symbols['answer'].info)
assert not rt.object_mappings('MappingFirstUse')
assert interp.eval(module.answer).one() == 7
assert not rt.is_trapped(getHandle(module).symbols['answer'].info)
entry('MappingFirstUse')
''')

  def test_hot_tier_and_import(self):
    self.scenario(r'''
os.environ['SPRITE_JIT_THRESHOLD'] = '1'
curry.reset(interpret='new', jit='hot', jit_backend='cxx', inline_budget=0)
dep = root / 'MappingHotDep.curry'
dep.write_text('module MappingHotDep where\ndata Box = Box Int\n')
path = root / 'MappingHot.curry'
path.write_text('module MappingHot where\nimport MappingHotDep\nunbox :: Box -> Int\nunbox (Box x) = x\nanswer :: Int\nanswer = unbox (Box 7)\n')
curry.path.insert(0, directory)
module = curry.import_(path)
observed = []
native_results = rt.tiered_results
def capture_results():
    rows = native_results()
    observed.extend(rows)
    return rows
rt.tiered_results = capture_results
assert not rt.object_mappings('MappingHotDep')
assert curry.eval(module.answer).one() == 7
assert rt.tiered_wait(120), 'compile did not finish'
tiered.poll(curry._interpreter_)
assert curry.eval(module.answer).one() == 7
entry('MappingHot')
assert entry('MappingHotDep')['found_mapped'] is False
assert any(r['module'] == 'MappingHot' and 'MappingHotDep' in r['mapped']
           for r in observed), observed
print('MappingHotDep mapped by MappingHot map_import:', observed)
''')

  def test_native_import_without_runtime_owner(self):
    self.scenario(r'''
state = curry._interpreter_._its
owner = rt.Module.find_or_create(state, 'MappingRawTarget')
dep = handmade('MappingRawImport', RECORD % ('bom::VERSION', '"MappingRawImport"', ''))
target = handmade('MappingRawTarget', RECORD % ('bom::VERSION', '"MappingRawTarget"', ''))
rt.tiered_submit(state, 'MappingRawTarget', [sys.executable, '-c', 'pass'],
    [key + '=' + value for key, value in os.environ.items()], str(root / 'job.log'),
    target, steps=[], imports=[('MappingRawImport', dep, '', '', '')])
assert rt.tiered_wait(120)
rt.tiered_poll()
results = rt.tiered_results()
assert results and results[-1]['ok'], results
assert 'MappingRawImport' in results[-1]['mapped'], results
entry('MappingRawTarget', target)
entry('MappingRawImport', dep)
assert rt.SharedCurryModule(dep, name='MappingRawImport').bom.fullname == 'MappingRawImport'
assert len(rt.object_mappings('MappingRawImport')) == 1
# The import's existing-shlib shortcut must preserve an uncertain-name error.
lib = rt.SharedCurryModule(dep, name='MappingRawImport')
depowner = rt.Module.find_or_create(state, 'MappingRawImport', compiled=True)
depowner.link(lib)
try:
    rt.SharedCurryModule(dep, name='WrongRawImport')
    assert False
except curry.LoadError:
    pass
retry_owner = rt.Module.find_or_create(state, 'MappingRawRetry')
target = handmade('MappingRawRetry', RECORD % ('bom::VERSION', '"MappingRawRetry"', ''))
before = rt.object_mappings()
rt.tiered_submit(state, 'MappingRawRetry', [sys.executable, '-c', 'pass'],
    [key + '=' + value for key, value in os.environ.items()], str(root / 'retry.log'),
    target, steps=[], imports=[('MappingRawImport', dep, '', '', '')])
assert rt.tiered_wait(120)
rt.tiered_poll()
result = rt.tiered_results()[-1]
assert not result['ok'] and 'MappingRawImport' in result['error'], result
assert 'first load' in result['error'] and 'Start a new process' in result['error'], result
assert rt.object_mappings() == before
''')

  def test_failed_adoption_keeps_first_failure(self):
    self.scenario(r'''
path = handmade('MappingAdopt', RECORD % ('bom::VERSION', '"MappingAdopt"', ''))
lib = rt.SharedCurryModule(path, name='MappingAdopt')
try:
    rt.SharedCurryModule(path, name='WrongAdoptionName')
    assert False
except curry.LoadError:
    pass
before = rt.object_mappings('MappingAdopt')
assert before[0]['state'] == 'uncertain'
owner = rt.Module.find_or_create(curry._interpreter_._its, 'MappingAdopt', compiled=True)
try:
    owner.link(lib)
    assert False
except curry.LoadError as error:
    assert 'first load' in str(error) and 'MappingAdopt' in str(error)
assert owner.shlib is None
result = rt.tiered_adopt(curry._interpreter_._its, 'MappingAdopt', path, [])
assert not result['ok'] and 'Start a new process' in result['error'], result
assert rt.object_mappings('MappingAdopt') == before
assert mapped(path)

# A refused second object leaves the first bound object usable.
name = 'MappingOlderBound'
oldpath = handmade(name, RECORD % ('bom::VERSION', '"MappingOlderBound"', ''))
oldlib = rt.SharedCurryModule(oldpath, name=name)
owner = rt.Module.find_or_create(curry._interpreter_._its, name, compiled=True)
owner.link(oldlib)
newpath = handmade('MappingNewerFailed', 'EXPORT int no_bom_here = 1;')
before = rt.object_mappings(name)
try:
    rt.SharedCurryModule(newpath, name=name)
    assert False
except curry.LoadError as error:
    assert 'already mapped a different object' in str(error), error
assert rt.object_mappings(name) == before
owner.link(oldlib)
assert mapped(oldpath) and not mapped(newpath)
''')

  def test_direct_constructor(self):
    self.scenario(r'''
path = handmade('MappingDirect', RECORD % ('bom::VERSION', '"MappingDirect"', ''))
lib = rt.SharedCurryModule(path, name='MappingDirect')
entry('MappingDirect', path)
assert rt.SharedCurryModule(path, name='MappingDirect').bom.fullname == 'MappingDirect'
assert len(rt.object_mappings('MappingDirect')) == 1
''')

  def test_reservation_before_os_initializer(self):
    self.scenario(r'''
body = RECORD % ('bom::VERSION', '"MappingOpening"', '') + r"""
struct Probe {
  Probe() {
    auto rows = object_mappings("MappingOpening");
    if(rows.size() != 1 || rows[0].state != "opening" || rows[0].handle)
      std::abort();
  }
};
static Probe probe;
EXPORT void _sprite_init_() {
  auto rows = object_mappings("MappingOpening");
  if(rows.size() != 1 || rows[0].state != "opening" || !rows[0].handle)
    std::abort();
}
"""
path = handmade('MappingOpening', body, runtime=True)
lib = rt.SharedCurryModule(path, name='MappingOpening')
entry('MappingOpening', path)
''')

  def test_replacement(self):
    self.scenario(r'''
path = source('MappingReplace')
obj = build(path)
curry.reset(interpret='new', jit='off')
assert curry.eval(curry.import_(path).answer).one() == 7
first = entry('MappingReplace', obj)
source('MappingReplace', 9)
build(path)
curry.reset(interpret='new', jit='off')
assert curry.eval(curry.import_(path).answer).one() == 9
records = rt.object_mappings('MappingReplace')
assert records == [first], records
assert not rt.first_object_matches('MappingReplace', obj)
''')

  def test_post_open_failures(self):
    self.scenario(r'''
cases = [
    ('Missing', 'int nothing = 1;', '_bom_'),
    ('Old', RECORD % ('bom::VERSION-1', '"Old"', ''), 'layout version'),
    ('Future', RECORD % ('bom::VERSION+1', '"Future"', ''), 'layout version'),
    ('NoName', RECORD % ('bom::VERSION', 'nullptr', ''), 'no name'),
    ('Wrong', RECORD % ('bom::VERSION', '"Other"', ''), 'differs from stated'),
    ('Init', RECORD % ('bom::VERSION', '"Init"', '') +
     '\nEXPORT void _sprite_init_() { throw std::runtime_error("initializer failed"); }', 'initializer failed'),
    ('Binder', 'static InfoTable const * slot;\n'
     'static bom::InfoSlot const refs[] = {{"AbsentMapping", "absent", &slot}};\n' +
     RECORD % ('bom::VERSION', '"Binder"', ', refs, 1'), 'is not loaded'),
]
for name, body, text in cases:
    path = handmade(name, body)
    try:
        rt.SharedCurryModule(path, name=name)
        assert False, name
    except (curry.LoadError, RuntimeError) as error:
        assert text in str(error), (name, str(error))
    records = rt.object_mappings(name)
    assert len(records) == 1, records
    assert records[0]['state'] == 'uncertain', records
    assert text in records[0]['failure'], records
    assert mapped(path), path
    before = rt.object_mappings()
    complete()
    try:
        rt.SharedCurryModule(path, name=name)
        assert False, name
    except curry.LoadError as error:
        message = str(error)
        assert name in message and 'first load' in message and 'after the object was mapped' in message
        assert records[0]['failure'] in message and 'Start a new process' in message
    assert rt.object_mappings() == before
    other = handmade(name + 'Retry', RECORD % ('bom::VERSION', '"' + name + '"', ''))
    try:
        rt.SharedCurryModule(other, name=name)
        assert False
    except curry.LoadError as error:
        assert 'Start a new process' in str(error)
    assert not mapped(other)
    assert rt.object_mappings() == before
''')

  def test_os_refusal_leaves_no_entry(self):
    self.scenario(r'''
for name, contents in [('MissingFile', None), ('NotObject', b'not an object')]:
    path = root / (name + suffix)
    if contents is not None:
        path.write_bytes(contents)
    before = rt.object_mappings()
    try:
        rt.SharedCurryModule(str(path), name=name)
        assert False
    except curry.LoadError:
        pass
    assert rt.object_mappings() == before
''')

  def test_threads(self):
    self.scenario(r'''
path = handmade('MappingThreads', RECORD % ('bom::VERSION', '"MappingThreads"', ''))
barrier = threading.Barrier(3)
errors, libs = [], []
def run():
    try:
        barrier.wait(timeout=30)
        libs.append(rt.SharedCurryModule(path, name='MappingThreads'))
    except BaseException as error:
        errors.append(error)
threads = [threading.Thread(target=run) for _ in range(2)]
for thread in threads: thread.start()
barrier.wait(timeout=30)
for thread in threads:
    thread.join(120)
    assert not thread.is_alive()
assert not errors and len(libs) == 2, errors
entry('MappingThreads', path)
gil = getattr(sys, '_is_gil_enabled', lambda: True)()
expected = bool(int(os.environ.get('PYTHON_GIL', '0' if sysconfig.get_config_var('Py_GIL_DISABLED') else '1')))
assert gil == expected, (gil, expected)
print('GIL mode tested:', 'enabled' if gil else 'disabled')
print('Free-threaded build:', bool(sysconfig.get_config_var('Py_GIL_DISABLED')))
''')

  @cytest.posix_only('requires an idle os.fork and inherited loader mappings')
  def test_fork(self):
    self.scenario(r'''
path = handmade('MappingFork', RECORD % ('bom::VERSION', '"MappingFork"', ''))
lib = rt.SharedCurryModule(path, name='MappingFork')
before = rt.object_mappings()
pid = os.fork()
if pid == 0:
    try:
        assert rt.object_mappings() == before
        assert rt.SharedCurryModule(path, name='MappingFork').bom.fullname == 'MappingFork'
        assert rt.object_mappings() == before
        complete()
        os._exit(0)
    except BaseException:
        os._exit(1)
# The enclosing subprocess timeout also bounds this child and its wait.
_, status = os.waitpid(pid, 0)
assert os.waitstatus_to_exitcode(status) == 0
assert rt.object_mappings() == before
''')

  def test_first_use_refusal_repeats(self):
    self.scenario(r'''
curry.reset(interpret='off', jit='off')
name = 'MappingFirstUseRefused'
path = source(name)
plan = plans.makeplan(None, flags=plans.MAKE_ICURRY)
icy = curry.toolchain.makecurry(plan, str(path), [directory], is_sourcefile=True)
interp = curry._interpreter_
module = interp.import_(curry.toolchain.loadicurry(icy), currypath=list(interp.path))
assert rt.is_trapped(getHandle(module).symbols['answer'].info)
bad = handmade(name, 'EXPORT int no_bom = 1;')
try:
    rt.SharedCurryModule(bad, name=name)
    assert False
except curry.LoadError as error:
    original = str(error)
from curry.backends.cxx import materialize
info = getHandle(module).symbols['answer'].info
for attempt in range(2):
    try:
        materialize.first_use(info)
        assert False, attempt
    except curry.LoadError as error:
        assert type(error) is curry.LoadError, type(error)
        assert original in str(error) and 'Start a new process' in str(error), error
    assert rt.is_trapped(info)
observed = []
for attempt in range(2):
    try:
        interp.eval(module.answer).one()
        assert False, attempt
    except curry.CurryError as error:
        observed.append(error)
assert all(type(error) is curry.LoadError and original in str(error) and
           'Start a new process' in str(error) for error in observed), observed
''')

  def test_last_unlinked_owner_stays_mapped(self):
    self.scenario(r'''
import gc
name = 'MappingRetained'
path = handmade(name, RECORD % ('bom::VERSION', '"MappingRetained"', '') +
    '\nEXPORT int value() { return 7; }')
lib = rt.SharedCurryModule(path, name=name)
first = entry(name, path)
del lib
gc.collect()
assert rt.object_mappings(name) == [first]
assert mapped(path)
other = handmade('OtherRetained', RECORD % ('bom::VERSION', '"MappingRetained"', '') +
    '\nEXPORT int value() { return 9; }')
try:
    rt.SharedCurryModule(other, name=name)
    assert False
except curry.LoadError as error:
    assert 'already mapped a different object' in str(error), error
assert not mapped(other)
assert ctypes.CDLL(path).value() == 7
''')

  def test_implicit_dependency_and_foreign_open(self):
    self.scenario(r'''
dep = handmade('ImplicitDependency', RECORD % ('bom::VERSION', '"ImplicitDependency"', '') +
    '\nEXPORT int dependency_marker = 7;')
versioned = pathlib.Path(dep)
consumer = handmade('ImplicitConsumer', RECORD % ('bom::VERSION', '"ImplicitConsumer"', '') +
    '\n#if defined(_WIN32)\n__declspec(dllimport) int dependency_marker;\n'
    '#else\nextern int dependency_marker;\n#endif\n'
    'EXPORT int * retained_dependency = &dependency_marker;',
    libraries=[str(versioned.with_suffix('.lib'))] if os.name == 'nt' else [str(versioned)])
base = [config.cxx_tool(), '-shared', '-fPIC', '-std=c++17',
        '-I'+os.path.realpath(config.installed_path('include'))]
if os.name == 'nt':
    cmd = [config.cxx_tool(), '/LD', '/MD', '/std:c++17', '/EHsc',
           '/I'+os.path.realpath(config.installed_path('include')),
           str(root / 'ImplicitConsumer.cpp'), str(versioned.with_suffix('.lib')),
           '/link', '/OUT:'+consumer]
else:
    if sys.platform == 'linux':
        versioned = root / 'sprite-ImplicitDependency.so.1'
        pathlib.Path(dep).rename(versioned)
        subprocess.run(base + [str(root / 'ImplicitDependency.cpp'),
            '-Wl,-soname,'+versioned.name, '-o', str(versioned)], check=True, timeout=120)
    else:
        subprocess.run(base + [str(root / 'ImplicitDependency.cpp'),
            '-Wl,-install_name,'+str(versioned), '-o', str(versioned)], check=True, timeout=120)
    cmd = base + [str(root / 'ImplicitConsumer.cpp'), str(versioned),
                  '-Wl,-rpath,'+str(root), '-o', consumer]
subprocess.run(cmd, check=True, timeout=120, cwd=root)
lib = rt.SharedCurryModule(consumer, name='ImplicitConsumer')
rows = rt.object_mappings('ImplicitDependency')
assert len(rows) == 1 and rows[0]['state'] == 'found', rows
assert rows[0]['found_mapped'] and rows[0]['evidence_after_mapping'], rows
assert rows[0]['sha256'] == hashlib.sha256(versioned.read_bytes()).hexdigest()
complete()
depowner = rt.SharedCurryModule(str(versioned), name='ImplicitDependency')
assert entry('ImplicitDependency')['found_mapped']
foreign = handmade('MappingForeign', RECORD % ('bom::VERSION', '"MappingForeign"', ''))
foreign_owner = ctypes.CDLL(foreign)
assert not rt.object_mappings('MappingForeign')
try:
    rt.SharedCurryModule(str(root / 'absent.so'), name='Absent')
    assert False
except curry.LoadError:
    pass
rows = rt.object_mappings('MappingForeign')
assert len(rows) == 1 and rows[0]['state'] == 'found', rows
assert rows[0]['found_mapped'] and rows[0]['evidence_after_mapping']
assert not rt.object_mappings('Absent')
''')

  def test_foreign_target_keeps_discovery_markers(self):
    self.scenario(r'''
first_path = None
for relative in (False, True):
    name = 'MappingForeignTarget' + str(int(relative))
    path = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
    foreign_owner = ctypes.CDLL(path)
    assert not rt.object_mappings(name)
    requested = path
    if relative:
        os.chdir(root)
        if os.name == 'nt':
            # LOAD_WITH_ALTERED_SEARCH_PATH leaves relative paths undefined;
            # bare names are supported and must select the first loaded DLL.
            import shutil
            other_dir = root / 'another'
            other_dir.mkdir()
            other_path = other_dir / os.path.basename(path)
            shutil.copyfile(first_path, other_path)
            other_foreign = ctypes.CDLL(str(other_path))
            assert other_foreign._handle != foreign_owner._handle
            requested = os.path.basename(path)
        else:
            requested = os.path.join('.', os.path.basename(path))
    else:
        first_path = path
    lib = rt.SharedCurryModule(requested, name=name)
    record = entry(name, path)
    assert record['found_mapped'] and record['evidence_after_mapping'], record
    assert record['handle'] == foreign_owner._handle
''')

  def test_mid_adoption_failure(self):
    self.scenario(r'''
path = handmade('MappingAdoptFault', RECORD % ('bom::VERSION', '"MappingAdoptFault"', '') +
    '\nEXPORT tag_type compiled(RuntimeState *, Configuration *) { return 0; }')
helper = handmade('AdoptionHelper', r"""
EXPORT int exercise(char const * path) {
  HeapScope heap;
  auto lib = std::make_shared<SharedCurryModule>(path, process_registry(), "MappingAdoptFault");
  auto owner = Module::find_or_create(process_registry(), "MappingAdoptFault");
  InfoTable info(0, 0, 0, 0, "probe", "", &trap_step, nullptr);
  MappingTestFault fault("adoption steps");
  try { owner->adopt(lib, {{"compiled", &info}}); return 1; }
  catch(DynloadError const &) {}
  if(info.step == &trap_step || owner->shlib()) return 2;
  auto rows = object_mappings("MappingAdoptFault");
  if(rows.size()!=1 || rows[0].state!="uncertain" ||
      rows[0].failure!="injected failure after adoption steps") return 3;
  return 0;
}
""", runtime=True)
helper_owner = ctypes.CDLL(helper)
helper_owner.exercise.argtypes = [ctypes.c_char_p]
assert helper_owner.exercise(os.fsencode(path)) == 0
assert mapped(path)
try:
    rt.SharedCurryModule(path, name='MappingAdoptFault')
    assert False
except curry.LoadError as error:
    assert 'injected failure after adoption steps' in str(error)
''')

  def test_native_opening_rendezvous(self):
    self.scenario(r'''
path = handmade('MappingOverlap', RECORD % ('bom::VERSION', '"MappingOverlap"', '') + r"""
static std::atomic<bool> entered{false};
EXPORT int ready() { return entered.load(); }
EXPORT void _sprite_init_() {
  auto before=heap_status().waits;
  auto rows=object_mappings("MappingOverlap");
  if(rows.size()!=1 || rows[0].state!="opening") std::abort();
  entered.store(true);
  while(heap_status().waits==before) std::this_thread::yield();
}
""", runtime=True)
helper = handmade('OverlapHelper', r"""
EXPORT int exercise(char const * path) {
  std::shared_ptr<SharedCurryModule> first, second;
  std::thread a([&]{first=std::make_shared<SharedCurryModule>(path, process_registry(), "MappingOverlap");});
  void * handle=nullptr;
  while(!handle) { handle=platform::retain_loaded(path); std::this_thread::yield(); }
  auto ready=(int(*)())platform::symbol(handle,"ready");
  while(!ready()) std::this_thread::yield();
  std::thread b([&]{second=std::make_shared<SharedCurryModule>(path, process_registry(), "MappingOverlap");});
  a.join(); b.join();
  auto rows=object_mappings("MappingOverlap");
  int result=rows.size()!=1 || rows[0].state!="bound" || first->handle()!=second->handle();
  platform::unload(handle,nullptr);
  return result;
}
""", runtime=True)
helper_owner = ctypes.CDLL(helper)
helper_owner.exercise.argtypes = [ctypes.c_char_p]
assert helper_owner.exercise(os.fsencode(path)) == 0
print('Native threads overlapped an opening entry; GIL enabled:', getattr(sys, '_is_gil_enabled', lambda: True)())
''')

  def test_tier_validation_text(self):
    self.scenario(r'''
state = curry._interpreter_._its
for name, body, text in [
    ('TierMissing', 'EXPORT int no_bom = 1;', 'no symbol _bom_ in '),
    ('TierVersion', RECORD % ('bom::VERSION-1', '"TierVersion"', ''), 'cannot load '),
    ('TierNoName', RECORD % ('bom::VERSION', 'nullptr', ''), 'cannot load '),
]:
    path = handmade(name, body)
    owner = rt.Module.find_or_create(state, name, compiled=True)
    result = rt.tiered_adopt(state, name, path, [])
    assert not result['ok'], result
    assert result['error'].startswith(text), result
    assert not result['error'].startswith('cannot load the object: '), result
    assert rt.object_mappings(name)[0]['failure'] == result['error']
''')

  def test_bare_loader_name_uses_actual_mapping(self):
    self.scenario(r'''
name = 'MappingBare'
path = handmade(name, RECORD % ('bom::VERSION', '"MappingBare"', ''))
bare = os.path.basename(path)
if sys.platform == 'linux':
    subprocess.run([config.cxx_tool(), '-shared', '-fPIC', '-std=c++17',
        '-I'+os.path.realpath(config.installed_path('include')), str(root / (name+'.cpp')),
        '-Wl,-soname,'+bare, '-o', path], check=True, timeout=120)
elif sys.platform == 'darwin':
    subprocess.run([config.cxx_tool(), '-shared', '-fPIC', '-std=c++17',
        '-I'+os.path.realpath(config.installed_path('include')), str(root / (name+'.cpp')),
        '-Wl,-install_name,'+bare, '-o', path], check=True, timeout=120)
foreign_owner = ctypes.CDLL(path, mode=getattr(os, 'RTLD_GLOBAL', 0))
assert not rt.object_mappings(name)
lib = rt.SharedCurryModule(bare, name=name)
row = entry(name, path)
assert row['handle'] == foreign_owner._handle
assert row['found_mapped'] and row['evidence_after_mapping'], row
assert pathlib.Path(row['load_path']).resolve() == pathlib.Path(path).resolve()
''')

  @cytest.posix_only('requires os.fork and the busy-child fence')
  def test_native_query_in_busy_fork_child(self):
    self.scenario(r'''
path = handmade('MappingBusyFork', RECORD % ('bom::VERSION', '"MappingBusyFork"', ''))
lib = rt.SharedCurryModule(path, name='MappingBusyFork')
helper = handmade('ForkQueryHelper', r"""
EXPORT int query() {
  try { object_mappings("MappingBusyFork"); }
  catch(ForkError const &) { return 1; }
  return 0;
}
""", runtime=True)
probe = ctypes.CDLL(helper)
native = rt._curryrtbindings
token = native._fork_work_begin()
pid = os.fork()
if pid == 0:
    del lib
    os._exit(0 if probe.query() == 1 else 1)
native._fork_work_end(token)
_, status = os.waitpid(pid, 0)
assert os.waitstatus_to_exitcode(status) == 0
entry('MappingBusyFork', path)
''')

  def test_unnamed_caller_is_refused_before_open(self):
    self.scenario(r'''
# Even the PE file reader cannot obtain a name supplied only by an initializer.
body = (RECORD % ('bom::VERSION', 'nullptr', '')).replace('bom::Module const', 'bom::Module')
body += '\nstruct NameAtLoad { NameAtLoad() { _bom_.fullname = "Unnamed"; } } name_at_load;'
path = handmade('Unnamed', body)
before = rt.object_mappings()
try:
    rt.SharedCurryModule(path)
    assert False
except curry.LoadError as error:
    assert 'without a module name' in str(error), error
assert rt.object_mappings() == before
assert not mapped(path)
''')

  @unittest.skipUnless(__import__('sys').platform == 'linux', 'ELF indirect functions require Linux')
  def test_inventory_does_not_resolve_foreign_ifunc(self):
    self.scenario(r'''
foreign = handmade('ForeignIFunc', r"""
EXPORT int resolutions = 0;
int target() { return 0; }
void * resolve_bom() { ++resolutions; return reinterpret_cast<void *>(&target); }
int _bom_() __attribute__((ifunc("resolve_bom")));
""")
foreign_owner = ctypes.CDLL(foreign)
path = handmade('InventoryTrigger', RECORD % ('bom::VERSION', '"InventoryTrigger"', ''))
lib = rt.SharedCurryModule(path, name='InventoryTrigger')
assert ctypes.c_int.in_dll(foreign_owner, 'resolutions').value == 0
assert not rt.object_mappings('ForeignIFunc')
import _ctypes
_ctypes.dlclose(foreign_owner._handle)
''')

  @unittest.skipUnless(__import__('sys').platform == 'darwin', 'dyld visibility regression')
  def test_inventory_preserves_local_visibility(self):
    self.scenario(r'''
foreign = handmade('ForeignLocal', 'EXPORT int foreign_local_marker = 7;')
foreign_owner = ctypes.CDLL(foreign, mode=os.RTLD_LOCAL)
process = ctypes.CDLL(None)
try:
    ctypes.c_int.in_dll(process, 'foreign_local_marker')
    assert False, 'fixture must start local'
except ValueError:
    pass
path = handmade('InventoryTrigger', RECORD % ('bom::VERSION', '"InventoryTrigger"', ''))
lib = rt.SharedCurryModule(path, name='InventoryTrigger')
try:
    ctypes.c_int.in_dll(process, 'foreign_local_marker')
    assert False, 'inventory promoted a foreign local image'
except ValueError:
    pass
''')

  def test_forged_refusal_marker_is_converted(self):
    self.scenario(r'''
from unittest import mock
from curry.backends.cxx import materialize
curry.reset(interpret='off', jit='off')
path = source('ForgedMarker')
plan = plans.makeplan(None, flags=plans.MAKE_ICURRY)
icy = curry.toolchain.makecurry(plan, str(path), [directory], is_sourcefile=True)
module = curry._interpreter_.import_(curry.toolchain.loadicurry(icy))
info = getHandle(module).symbols['answer'].info
for error in (RuntimeError('ordinary'), RuntimeError('forged'), curry.LoadError('forged load')):
    if 'forged' in str(error):
        error._first_mapping_refusal = True
    with mock.patch.object(materialize, 'compile_pending', side_effect=error):
        result = materialize.first_use(info)
        assert result.startswith('the compile failed:'), result
    rt.set_trap_hook(lambda info, error=error: (_ for _ in ()).throw(error))
    try:
        curry.eval(module.answer).one()
        assert False
    except curry.EvaluationError as converted:
        assert str(error) in str(converted), converted
from curry.interpreter.eval import _run
from curry.exceptions import CurryIOError
from types import SimpleNamespace
def fail_values(error):
    raise error
    yield
for error in (OSError(5, 'ordinary'), OSError(5, 'forged'), curry.LoadError('forged load')):
    if 'forged' in str(error):
        error._first_mapping_refusal = True
    goal = SimpleNamespace(evaluate=lambda *args, **kw: fail_values(error))
    try:
        next(_run(curry._interpreter_, goal, None))
        assert False
    except CurryIOError as converted:
        assert type(converted) is CurryIOError
''')

  def test_inventory_and_attachment_faults(self):
    self.scenario(r'''
import _ctypes
native = rt._curryrtbindings
for point in ('retain', 'insertion'):
    name = 'Fault' + point
    path = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
    foreign = ctypes.CDLL(path)
    try:
        with native._MappingFault(point):
            rt.SharedCurryModule(str(root / 'absent.so'), name='Absent')
        assert False
    except curry.LoadError as error:
        assert 'injected failure after ' + point in str(error), error
    assert not rt.object_mappings(name)
    (_ctypes.FreeLibrary if os.name == 'nt' else _ctypes.dlclose)(foreign._handle)
    assert not mapped(path), point
name = 'FaultAttachment'
path = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
try:
    with native._MappingFault('attachment'):
        rt.SharedCurryModule(path, name=name)
    assert False
except curry.LoadError as error:
    assert 'injected failure after attachment' in str(error), error
row, = rt.object_mappings(name)
assert row['state'] == 'uncertain' and mapped(path), row
# A scope abandoned before the checkpoint must disarm too.
try:
    with native._MappingFault('adoption steps'):
        raise ValueError('before checkpoint')
except ValueError:
    pass
path = source('FaultDisarmed')
obj = build(path)
curry.reset(interpret='new', jit='off')
curry.import_('Prelude')
curry.reset(interpret='all', jit='off')
module = curry.import_(path)
steps = tiered.prepare_adoption(curry._interpreter_, 'FaultDisarmed')
result = rt.tiered_adopt(curry._interpreter_._its, 'FaultDisarmed', obj, steps)
assert result['ok'], result
assert curry.eval(module.answer).one() == 7
''')

  def test_inventory_ignores_plain_foreign_library(self):
    self.scenario(r'''
path = handmade('PlainForeign', 'EXPORT int ordinary = 1;')
foreign = ctypes.CDLL(path)
trigger = handmade('PlainTrigger', RECORD % ('bom::VERSION', '"PlainTrigger"', ''))
owner = rt.SharedCurryModule(trigger, name='PlainTrigger')
assert all(row['load_path'] != path for row in rt.object_mappings())
''')

  @unittest.skipUnless(__import__('sys').platform == 'linux', 'surviving rollback uses ELF NODELETE')
  def test_dependency_survives_refused_consumer(self):
    self.scenario(r'''
dep = handmade('SurvivingDependency', RECORD % ('bom::VERSION', '"SurvivingDependency"', '') +
    '\nEXPORT int survivor = 7;')
consumer = handmade('RefusedConsumer', RECORD % ('bom::VERSION', '"RefusedConsumer"', '') +
    '\nextern int missing_data; EXPORT int * absent = &missing_data;')
base = [config.cxx_tool(), '-shared', '-fPIC', '-std=c++17',
        '-I'+os.path.realpath(config.installed_path('include'))]
subprocess.run(base + [str(root / 'SurvivingDependency.cpp'), '-Wl,-z,nodelete',
                      '-o', dep], check=True, timeout=120)
# Activate NODELETE through a foreign loader, then relinquish that reference.
# The consumer's refused load must still inventory this surviving dependency.
foreign = ctypes.CDLL(dep)
import _ctypes
_ctypes.dlclose(foreign._handle)
assert mapped(dep) and not rt.object_mappings('SurvivingDependency')
subprocess.run(base + [str(root / 'RefusedConsumer.cpp'), '-Wl,--no-as-needed',
                      dep, '-Wl,-rpath,'+str(root), '-o', consumer], check=True, timeout=120)
try:
    rt.SharedCurryModule(consumer, name='RefusedConsumer')
    assert False
except curry.LoadError as error:
    assert 'missing_data' in str(error), error
assert not rt.object_mappings('RefusedConsumer')
row, = rt.object_mappings('SurvivingDependency')
assert row['state'] == 'found' and row['found_mapped'] and mapped(dep), row
''')

  @unittest.skipUnless(__import__('sys').platform == 'linux', 'ELF loader interposition counts inventory references')
  def test_inventory_probes_seen_image_once(self):
    self.scenario(r'''
foreign = handmade('InventoryOnceForeign', RECORD % ('bom::VERSION', '"InventoryOnceForeign"', ''))
first = handmade('InventoryOnceFirst', RECORD % ('bom::VERSION', '"InventoryOnceFirst"', ''))
second = handmade('InventoryOnceSecond', RECORD % ('bom::VERSION', '"InventoryOnceSecond"', ''))
src = root / 'count-opens.cpp'
src.write_text(r"""
#include <dlfcn.h>
#include <atomic>
#include <cstring>
static std::atomic<int> calls{0};
static std::atomic<bool> armed{false};
extern "C" void reset_count() { calls=0; armed=true; }
extern "C" int get_count() { return calls.load(); }
extern "C" void * dlopen(char const * path, int mode) {
  using Open = void * (*)(char const *, int);
  static auto next=reinterpret_cast<Open>(dlsym(RTLD_NEXT,"dlopen"));
  if(armed && path && (mode & RTLD_NOLOAD) && std::strstr(path,"InventoryOnceForeign")) ++calls;
  return next(path,mode);
}
""")
preload = str(root / 'count-opens.so')
subprocess.run([config.cxx_tool(), '-shared', '-fPIC', '-std=c++17', str(src),
    '-ldl', '-o', preload], check=True, timeout=120)
code = r"""
import ctypes
from curry.backends.cxx import curryrtbindings as rt
foreign, first, second = %r
held = ctypes.CDLL(foreign)
a = rt.SharedCurryModule(first, name='InventoryOnceFirst')
assert len(rt.object_mappings('InventoryOnceForeign')) == 1
counter = ctypes.CDLL(None)
counter.reset_count()
b = rt.SharedCurryModule(second, name='InventoryOnceSecond')
assert counter.get_count() == 0, counter.get_count()
assert len(rt.object_mappings('InventoryOnceForeign')) == 1
""" % ((foreign, first, second),)
child = subprocess.run([sys.executable, '-c', code], env=dict(os.environ, LD_PRELOAD=preload),
    capture_output=True, text=True, timeout=120)
assert child.returncode == 0, child.stdout + child.stderr
''')

  @unittest.skipUnless(__import__('sys').platform == 'darwin', 'dyld surviving dependency fixture')
  def test_dependency_survives_refused_macos_consumer(self):
    self.scenario(r'''
dep = handmade('SurvivingMacDependency', RECORD % ('bom::VERSION', '"SurvivingMacDependency"', '') +
    '\nEXPORT int survivor = 7;')
helper = handmade('MacPin', r"""
#include <dlfcn.h>
EXPORT int pin(char const * path) {
  void * handle=dlopen(path, RTLD_NOW | RTLD_LOCAL | RTLD_NODELETE);
  if(!handle) return 1;
  return dlclose(handle);
}
""")
base = [config.cxx_tool(), '-shared', '-fPIC', '-std=c++17',
        '-I'+os.path.realpath(config.installed_path('include'))]
subprocess.run(base + [str(root / 'SurvivingMacDependency.cpp'),
    '-Wl,-install_name,'+dep, '-o', dep], check=True, timeout=120)
owner = ctypes.CDLL(helper)
owner.pin.argtypes = [ctypes.c_char_p]
assert owner.pin(os.fsencode(dep)) == 0
assert mapped(dep) and not rt.object_mappings('SurvivingMacDependency')
body = RECORD % ('bom::VERSION', '"RefusedMacConsumer"', '') + \
    '\nextern int survivor; EXPORT int * keep = &survivor;' + \
    '\nextern int missing_data; EXPORT int * absent = &missing_data;'
src = root / 'RefusedMacConsumer.cpp'
src.write_text('#include "curryrt/bom.hpp"\nusing namespace curryrt;\n'
    '#define EXPORT\nextern "C" {\n' + body + '\n}\n')
consumer = str(root / ('RefusedMacConsumer' + suffix))
subprocess.run(base + [str(src), dep, '-Wl,-undefined,dynamic_lookup', '-o', consumer],
    check=True, timeout=120)
try:
    rt.SharedCurryModule(consumer, name='RefusedMacConsumer')
    assert False
except curry.LoadError as error:
    assert 'missing_data' in str(error), error
assert not rt.object_mappings('RefusedMacConsumer')
row, = rt.object_mappings('SurvivingMacDependency')
assert row['state'] == 'found' and row['found_mapped'] and mapped(dep), row
''')

  @unittest.skipUnless(__import__('os').name == 'nt', 'PE forwarded export regression')
  def test_inventory_does_not_resolve_forwarded_export(self):
    self.scenario(r'''
target = handmade('ForwardTarget', 'EXPORT int forwarded = 7;')
foreign = handmade('ForwardForeign', 'EXPORT int ordinary = 1;')
subprocess.run([config.cxx_tool(), '/LD', '/MD', '/std:c++17', '/EHsc',
    '/I'+os.path.realpath(config.installed_path('include')), str(root / 'ForwardForeign.cpp'),
    '/link', '/OUT:'+foreign, '/EXPORT:_bom_=ForwardTarget.forwarded'],
    check=True, timeout=120, cwd=root)
os.add_dll_directory(directory)
foreign_owner = ctypes.CDLL(foreign)
assert not mapped(target)
trigger = handmade('ForwardTrigger', RECORD % ('bom::VERSION', '"ForwardTrigger"', ''))
owner = rt.SharedCurryModule(trigger, name='ForwardTrigger')
assert not mapped(target), 'inventory resolved a forwarded export'
assert not rt.object_mappings('ForwardForeign')
''')

  @unittest.skipUnless(__import__('sys').platform == 'linux', 'allocation interposition uses ELF LD_PRELOAD')
  def test_real_allocation_failure_after_retain(self):
    self.allocation_fault('retain')

  @unittest.skipUnless(__import__('sys').platform == 'linux', 'allocation interposition uses ELF LD_PRELOAD')
  def test_real_allocation_failure_after_attachment(self):
    self.allocation_fault('attachment')

  def allocation_fault(self, point):
    self.scenario('point = %r\n' % point + r'''
interposer = root / 'allocation.cpp'
interposer.write_text(r"""
#include <atomic>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <new>
static std::atomic<bool> fail{false};
static char selected[4096] = {};
static int mode = 0;
extern "C" void arm(char const * path, int which) {
  fail.store(false); mode=which;
  if(path) { std::strncpy(selected,path,sizeof(selected)-1); }
  else selected[0]=0;
}
extern "C" void * dlopen(char const * path, int flags) {
  static auto original=(void *(*)(char const *,int))dlsym(RTLD_NEXT,"dlopen");
  auto result=original(path,flags);
  if(result && path && selected[0] && !std::strcmp(path,selected) &&
      ((mode==1 && (flags&RTLD_NOLOAD)) || (mode==2 && !(flags&RTLD_NOLOAD))))
    fail.store(true);
  return result;
}
void * operator new(std::size_t size) {
  if(fail.exchange(false)) throw std::bad_alloc();
  if(auto result=std::malloc(size)) return result;
  throw std::bad_alloc();
}
void operator delete(void * ptr) noexcept { std::free(ptr); }
void operator delete(void * ptr, std::size_t) noexcept { std::free(ptr); }
""")
preload = root / 'allocation.so'
subprocess.run([config.cxx_tool(), '-shared', '-fPIC', '-std=c++17',
               str(interposer), '-ldl', '-o', str(preload)], check=True, timeout=120)
name = 'AllocationFault'
path = handmade(name, RECORD % ('bom::VERSION', '"AllocationFault"', ''))
child = r"""
import ctypes, _ctypes, os
import curry
from curry.backends.cxx import curryrtbindings as rt
inject = ctypes.CDLL(preload)
inject.arm.argtypes = [ctypes.c_char_p, ctypes.c_int]
if point == 'retain':
    foreign = ctypes.CDLL(path)
inject.arm(os.fsencode(path), 1 if point == 'retain' else 2)
try:
    rt.SharedCurryModule(path if point == 'attachment' else path+'.absent', name=name)
    assert False, 'allocation fault did not fire'
except MemoryError:
    pass
finally:
    inject.arm(None, 0)
rows = rt.object_mappings(name)
if point == 'retain':
    assert not rows, rows
    _ctypes.dlclose(foreign._handle)
    try:
        leaked = ctypes.CDLL(path, mode=os.RTLD_NOLOAD)
    except OSError:
        pass
    else:
        _ctypes.dlclose(leaked._handle)
        assert False, 'the temporary inventory reference leaked'
else:
    assert len(rows) == 1 and rows[0]['state'] == 'uncertain', rows
    assert rows[0]['handle'] and 'bad_alloc' in rows[0]['failure'], rows
"""
result = subprocess.run([sys.executable, '-c',
    'point, preload, path, name = %r\n' % ((point, str(preload), path, name),) + child],
    env=dict(os.environ, LD_PRELOAD=str(preload)), capture_output=True, text=True, timeout=120)
assert result.returncode == 0, result.stdout + result.stderr
''')

  @unittest.skipUnless(__import__('os').name == 'nt', 'failed DLL initializer and pinning require Windows')
  def test_dependency_survives_failed_dll_initializer(self):
    self.scenario(r'''
dep = handmade('PinnedDependency', RECORD % ('bom::VERSION', '"PinnedDependency"', '') + r"""
EXPORT int dependency_marker = 7;
BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID) {
  if(reason==DLL_PROCESS_ATTACH) {
    HMODULE pinned;
    return GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_PIN | GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS,
        reinterpret_cast<LPCWSTR>(&dependency_marker), &pinned);
  }
  return TRUE;
}
""")
consumer = handmade('FailedDllConsumer', RECORD % ('bom::VERSION', '"FailedDllConsumer"', '') + r"""
__declspec(dllimport) int dependency_marker;
EXPORT int * retained_dependency = &dependency_marker;
BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID) { return reason!=DLL_PROCESS_ATTACH; }
""", libraries=[str(pathlib.Path(dep).with_suffix('.lib'))])
assert not mapped(dep)
try:
    rt.SharedCurryModule(consumer, name='FailedDllConsumer')
    assert False
except curry.LoadError:
    pass
assert not rt.object_mappings('FailedDllConsumer')
row, = rt.object_mappings('PinnedDependency')
assert row['state'] == 'found' and row['found_mapped'] and mapped(dep), row
''')
