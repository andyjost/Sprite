"""Every compiled Curry mapping has one retained native record."""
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
    if sys.platform != 'linux':
        print('SKIP mapping-table completeness: requires Linux /proc/self/maps')
        return
    entries = rt.object_mappings()
    identities = {(e['device'], e['inode']) for e in entries if e['identity']}
    for line in pathlib.Path('/proc/self/maps').read_text().splitlines():
        fields = line.split(None, 5)
        if len(fields) < 6 or not fields[5].removesuffix(' (deleted)').endswith(suffix):
            continue
        path = fields[5].removesuffix(' (deleted)')
        major, minor = (int(n, 16) for n in fields[3].split(':'))
        identity = os.makedev(major, minor), int(fields[4])
        if identity in identities:
            continue
        # Include private tier/first-use objects outside .curry directories.
        # RTLD_NOLOAD cannot create a mapping; only Curry objects export _bom_.
        is_module = '/.curry/' in path or path.startswith(str(root))
        try:
            lib = ctypes.CDLL(path, mode=os.RTLD_NOLOAD)
        except OSError:
            lib = None
        if lib is not None:
            import _ctypes
            try:
                is_module = is_module or hasattr(lib, '_bom_')
            finally:
                _ctypes.dlclose(lib._handle)
        assert not is_module, (path, identity, entries)

def mapped(path):
    if os.name == 'nt':
        query = ctypes.WinDLL('kernel32', use_last_error=True).GetModuleHandleW
        query.argtypes, query.restype = [ctypes.c_wchar_p], ctypes.c_void_p
        return bool(query(path))
    try:
        handle = ctypes.CDLL(path, mode=os.RTLD_NOLOAD)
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

def handmade(name, body, runtime=False):
    src = root / (name + '.cpp')
    target = root / (name + suffix)
    src.write_text('#include "curryrt/bom.hpp"\n#include <stdexcept>\n'
        '#include <cstdlib>\n#include "curryrt/object_mapping.hpp"\n'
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
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=120, cwd=root)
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
for size in (0, 1, 55, 56, 63, 64, 65, 127, 128, 129, 65536):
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
payload = root / ('saved' + suffix)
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
dep.write_text('module MappingHotDep where\ndata Box = Box Int\nbox :: Int -> Box\nbox = Box\n')
path = root / 'MappingHot.curry'
path.write_text('module MappingHot where\nimport MappingHotDep\nanswer :: Int\nanswer = case box 7 of Box x -> x\n')
curry.path.insert(0, directory)
module = curry.import_(path)
assert curry.eval(module.answer).one() == 7
assert rt.tiered_wait(120), 'compile did not finish'
tiered.poll(curry._interpreter_)
assert curry.eval(module.answer).one() == 7
entry('MappingHot')
entry('MappingHotDep')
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
before = rt.object_mappings()
rt.tiered_submit(state, 'MappingRawTarget', [sys.executable, '-c', 'pass'],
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

# A newer failed mapping quarantines older bound handles of the same name.
name = 'MappingOlderBound'
oldpath = handmade(name, RECORD % ('bom::VERSION', '"MappingOlderBound"', ''))
oldlib = rt.SharedCurryModule(oldpath, name=name)
owner = rt.Module.find_or_create(curry._interpreter_._its, name, compiled=True)
owner.link(oldlib)
newpath = handmade('MappingNewerFailed', 'EXPORT int no_bom_here = 1;')
try:
    rt.SharedCurryModule(newpath, name=name)
    assert False
except curry.LoadError as error:
    first_error = str(error)
records = rt.object_mappings(name)
assert len(records) == 2 and records[0]['state'] == 'bound'
assert records[1]['state'] == 'uncertain' and records[1]['failure'] == first_error
try:
    owner.link(oldlib)
    assert False
except curry.LoadError as error:
    assert first_error in str(error) and 'Start a new process' in str(error), error
assert rt.object_mappings(name) == records
result = rt.tiered_adopt(curry._interpreter_._its, name, oldpath, [])
assert not result['ok'] and name in result['error'], result
assert first_error in result['error'] and 'Start a new process' in result['error'], result
assert rt.object_mappings(name) == records
assert mapped(oldpath) and mapped(newpath)
''')

  def test_direct_constructor(self):
    self.scenario(r'''
path = handmade('MappingDirect', RECORD % ('bom::VERSION', '"MappingDirect"', ''))
lib = rt.SharedCurryModule(path, name='MappingDirect')
entry('MappingDirect', path)
assert rt.SharedCurryModule(path).bom.fullname == 'MappingDirect'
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

  @cytest.posix_only('today replacement uses a POSIX loader spelling; Windows refuses that mapped path')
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
assert len(records) == 2, records
assert records[0] == first and not records[1]['first'], records
assert records[0]['load_path'] != records[1]['load_path'], records
assert records[1]['state'] == 'bound', records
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
print('GIL enabled:', getattr(sys, '_is_gil_enabled', lambda: True)())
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
