"""The pre-cut issues against one compiled object per name per process."""
import cytest # from ./lib; must be first
from curry import config
import tempfile, unittest


FIXTURE = r'''
import hashlib, os, pathlib, shutil, subprocess, sys, warnings
from unittest import mock
import curry
from curry import config, interpreter, toolchain
from curry.backends.cxx import loader, curryrtbindings as rt
from curry.objects.handle import getHandle
from curry.toolchain import _filenames, plans
root = pathlib.Path(directory)
budget = {}

def build(source):
    code = ('import curry\nfrom curry.toolchain import plans\n'
            "curry.reset(interpret='off', jit='off', **%r)\n"
            'plan = plans.makeplan(curry._interpreter_, flags=plans.MAKE_ALL)\n'
            'curry.toolchain.makecurry(plan, %r, [%r], is_sourcefile=True)\n'
            % (budget, str(source), str(source.parent)))
    subprocess.run([sys.executable, '-c', code], check=True, timeout=120)
    return pathlib.Path(_filenames.replacesuffix(str(source), config.module_object_suffix()))

def reset(mode='new'):
    curry.reset(interpret=mode, jit='off', **budget)
    curry.path.insert(0, directory)

def revision(value):
    source = root / 'CutDep.curry'
    source.write_text('module CutDep where\nrevision :: Int\nrevision = %d\n' % value)
    return source

def refusal(name):
    return ("Cannot load compiled object for module '%s': this process already mapped "
            "a different object for that name. Start a new process; curry.reset() "
            "does not unload compiled objects." % name)

def refused(action, name='CutDep'):
    try:
        action()
    except curry.LoadError as error:
        assert type(error) is curry.LoadError and str(error) == refusal(name), error
        print('LoadError:', error, flush=True)
    else:
        raise AssertionError('different compiled bytes accepted')

def current(source, value):
    with warnings.catch_warnings(record=True) as notices:
        warnings.simplefilter('always', curry.CurryWarning)
        module = curry.import_(source)
    assert getHandle(module).sofilename is None
    assert curry.eval(module.revision).one() == value
    assert len(notices) == 1, notices
    print(str(notices[0].message), flush=True)
    assert str(notices[0].message) == (
        "Module 'CutDep' is using its current image because this process already mapped "
        "a different compiled object for that name. Start a new process to use the "
        "current compiled object.")
    print('image revision:', value, flush=True)
    return module
'''

DEFAULT_LOAD = r'''
source = revision(1)
obj = build(source)
reset()
assert curry.eval(curry.import_(source).revision).one() == 1
row = rt.object_mappings('CutDep')
revision(2)
build(source)
from curry.interpreter import loadsave
for route in ('loader', 'loadsave', 'Interpreter.load'):
    reset()
    actions = {
        'loader': lambda: loader.load_module(curry._interpreter_, str(obj)),
        'loadsave': lambda: loadsave.load(curry._interpreter_, str(obj)),
        'Interpreter.load': lambda: curry._interpreter_.load(str(obj)),
    }
    print('route:', route, flush=True)
    refused(actions[route])
    assert rt.object_mappings('CutDep') == row
'''

SAVED_THEN_SOURCE = r'''
reset('all')
(root / 'a').mkdir()
saved = root / 'a' / ('saved' + config.module_object_suffix())
curry.save(curry.compile('module CutDep where\nrevision :: Int\nrevision = 10\n',
                         name='CutDep'), saved)
root = root / 'b'
root.mkdir()
source = revision(1)
build(source)
reset()
assert curry.eval(curry.load(saved).revision).one() == 10
curry.path.insert(0, str(root))
row = rt.object_mappings('CutDep')
reset()
current(source, 1)
revision(2)
build(source)
for _ in range(2):
    reset()
    current(source, 2)
    assert rt.object_mappings('CutDep') == row
reset('off')
refused(lambda: curry.import_(source))
'''

CONSUMER = r'''
budget['inline_budget'] = 0
# Stripping makes equal generated consumer code produce equal object bytes.
os.environ['CXXFLAGS'] = os.environ.get('CXXFLAGS', '') + ' -s'
dep = root / 'CutDep.curry'
reader = root / 'CutReader.curry'
if constructors:
    old = ('module CutDep where\ndata Color = Red | Blue\n'
           'make :: Bool -> Color\nmake True = Red\nmake False = Blue\n'
           'choose :: Color -> Bool\nchoose Red = True\nchoose Blue = False\n')
    new = old.replace('Red | Blue', 'Blue | Red')
    # Equal consumer code must call the current make, whose constructor tags changed.
    consumer = ('module CutReader where\nimport CutDep\n'
                'passColor :: Bool -> Color\npassColor x = make x\n')
else:
    old = ('module CutDep where\nf :: Bool -> Int\nf True = 1\nf False = f True\n')
    new = old.replace('f True = 1', 'f True = 2')
    consumer = ('module CutReader where\nimport CutDep\n'
                'read :: Bool -> Int\nread x = f x + 10\n')
dep.write_text(old)
reader.write_text(consumer)
obj = build(reader)
reset()
a, b = curry.import_(dep), curry.import_(reader)
assert getHandle(a).sofilename and getHandle(b).sofilename
if constructors:
    assert curry.eval(a.choose(b.passColor(True))).one() is True
    assert curry.eval(a.choose(b.passColor(False))).one() is False
else:
    assert curry.eval(a.f(True)).one() == 1
    assert curry.eval(b.read(True)).one() == 11
first = obj.read_bytes()
dep.write_text(new)
build(reader)
assert first == obj.read_bytes(), 'fixture did not produce identical consumer bytes'
print('consumer bytes unchanged: True', flush=True)
reset()
with warnings.catch_warnings(record=True) as notices:
    warnings.simplefilter('always', curry.CurryWarning)
    b, a = curry.import_(reader), curry.import_(dep)
assert len(notices) == 1, notices
print(str(notices[0].message), flush=True)
assert "Module 'CutDep' is using its current image" in str(notices[0].message)
assert getHandle(a).sofilename is None and getHandle(b).sofilename is None
if constructors:
    assert curry.eval(a.choose(b.passColor(True))).one() is True
    assert curry.eval(a.choose(b.passColor(False))).one() is False
    print('current constructors: Red True; Blue False', flush=True)
else:
    assert curry.eval(a.f(True)).one() == 2
    assert curry.eval(b.read(True)).one() == 12
    print('after: dependency 2 consumer 12', flush=True)
'''

FIRST_USE = r'''
from curry.backends.cxx.toolchain import Cpp2So
from curry.toolchain import _productcache
from curry.tools import make
os.environ['SPRITE_PRODUCT_CACHE'] = str(root / 'cache')
_productcache.excluded = lambda _: False
source = root / 'CutFirstUse.curry'
source.write_text('module CutFirstUse where\nvalue :: Int\nvalue = 42\n')
make.main('sprite-make', ['--so', str(source)])
if route == 'compile':
    shutil.rmtree(root / 'cache')
obj = pathlib.Path(_filenames.replacesuffix(str(source), config.module_object_suffix()))
stamp = pathlib.Path(Cpp2So.stampfile(str(obj)))
lines = stamp.read_text().splitlines()
lines[0] = 'stale-runtime'
stamp.write_text('\n'.join(lines) + '\n')
interp = interpreter.Interpreter(flags={'interpret': 'off', 'jit': 'off'})
interp.path.insert(0, directory)
module = interp.import_(toolchain.loadicurry(_filenames.icurryfilename(str(source))),
                        currypath=list(interp.path))
assert not rt.object_mappings('CutFirstUse')
identity = getHandle(module).backend_handle
_productcache.reset_counts()
if route == 'replacement':
    # A real second writer publishes between import and first use.
    code = ('from curry.tools import make; '
            'make.main("sprite-make", ["--so", %r])' % str(source))
    subprocess.run([sys.executable, '-c', code], check=True, timeout=120)
    try:
        interp.eval(module.value).one()
    except curry.EvaluationError as error:
        assert str(error) == (
            "cannot evaluate function 'CutFirstUse.value': the function has no compiled "
            "code (its module was imported from an ICurry object under interpret:off): "
            "the compile failed: the products of module CutFirstUse changed since it "
            "was loaded; reset the interpreter and import again"), error
        print('replacement rejected:', error, flush=True)
    else:
        raise AssertionError('foreign publication accepted')
else:
    try:
        value = interp.eval(module.value).one()
    finally:
        print('route:', route, 'cache:', _productcache.counts, flush=True)
    assert value == 42
    assert (_productcache.counts['restored'] > 0) == (route == 'cache')
    print('first use:', value, flush=True)
assert interp.modules['CutFirstUse'] is module
assert getHandle(module).backend_handle is identity
'''

DIGEST_RACE = r'''
source = revision(1)
obj = build(source)
old = obj.read_bytes()
reset()
if mapped:
    assert curry.eval(loader.load_module(curry._interpreter_, str(obj)).revision).one() == 1
    reset()
revision(2)
build(source)
new = obj.read_bytes()
assert old != new, 'fixture did not produce different object bytes'
def publish(data):
    pending = obj.with_name('pending' + obj.suffix)
    pending.write_bytes(data)
    pending.replace(obj)
hashing = hashlib.file_digest
published = []
def racing(stream, algorithm):
    result = hashing(stream, algorithm)
    if not published and str(stream.name) == str(obj):
        publish(old)
        published.append(True)
    return result
with mock.patch.object(loader.hashlib, 'file_digest', racing):
    module = loader.load_module(curry._interpreter_, str(obj))
assert published == [True], 'publication hook never ran'
assert curry.eval(module.revision).one() == 1
row = rt.object_mappings('CutDep')[0]
assert row['sha256'] == hashlib.sha256(old).hexdigest()
print('digest race: revision 1; record matches mapped bytes; initially mapped:', mapped,
      flush=True)
reset()
publish(new)
refused(lambda: loader.load_module(curry._interpreter_, str(obj)))
'''

# The earlier Python hash hook precedes the native identity check. This ELF
# interposer publishes at the later OS open, after native evidence was read.
INTERPOSER = r'''
#include <dlfcn.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
extern "C" void * dlopen(char const * path, int flags)
{
  using Open = void * (*)(char const *, int);
  static auto real_open = reinterpret_cast<Open>(dlsym(RTLD_NEXT, "dlopen"));
  auto target = std::getenv("CUT_RACE_TARGET");
  if(path && target && std::strcmp(path, target) == 0)
  {
    auto pending = std::getenv("CUT_RACE_PENDING");
    if(!pending || std::rename(pending, path)) std::abort();
    unsetenv("CUT_RACE_TARGET");
    std::fputs("publication at native open\n", stderr);
  }
  return real_open(path, flags);
}
'''

NATIVE_RACE = r'''
source = revision(1)
obj = build(source)
old = obj.read_bytes()
if mapped:
    reset()
    assert curry.eval(loader.load_module(curry._interpreter_, str(obj)).revision).one() == 1
revision(2)
build(source)
new = obj.read_bytes()
assert old != new, 'fixture did not produce different object bytes'
pending = obj.with_name('pending' + obj.suffix)
pending.write_bytes(old)
reset()
os.environ['CUT_RACE_PENDING'] = str(pending)
os.environ['CUT_RACE_TARGET'] = str(obj)
if mapped:
    refused(lambda: loader.load_module(curry._interpreter_, str(obj)))
    assert pending.exists(), 'a mapped name reached the OS open'
    print('mapped name: refused before native open', flush=True)
    raise SystemExit(0)
def named_error(error):
    assert type(error) is curry.LoadError, error
    assert rt._curryrtbindings._is_mapping_refusal(error), error
    assert "module 'CutDep'" in str(error) and 'Start a new process' in str(error), error
    print('LoadError:', error, flush=True)
first = None
try:
    module = loader.load_module(curry._interpreter_, str(obj))
except curry.LoadError as error:
    named_error(error)
else:
    first = curry.eval(module.revision).one()
    assert first in (1, 2), first
    print('raced load:', first, flush=True)
assert not pending.exists(), 'native publication hook never ran'
rows = rt.object_mappings('CutDep')
if rows:
    print('record describes revision 2:', rows[0]['sha256'] == hashlib.sha256(new).hexdigest(),
          flush=True)
reset()
pending.write_bytes(new)
pending.replace(obj)
# A fix may pin revision 2 or refuse the raced load. If revision 1 was
# mapped, the next request for revision 2 must receive the named refusal.
try:
    module = loader.load_module(curry._interpreter_, str(obj))
except curry.LoadError as error:
    named_error(error)
else:
    value = curry.eval(module.revision).one()
    print('next load:', value, '(disk revision 2)', flush=True)
    assert first != 1 and value == 2, 'different compiled bytes accepted'
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestCutCases(cytest.TestCase):
  def scenario(self, code, **parameters):
    # Cleanup runs after the child exits, including on Windows with mapped DLLs.
    with tempfile.TemporaryDirectory() as directory:
      prefix = 'directory = %r\n' % directory
      prefix += ''.join('%s = %r\n' % item for item in parameters.items())
      result = cytest.run_in_subprocess(prefix + FIXTURE + code, 240,
                                       address_space=2_000_000_000)
      print(result.stdout, end='')
      print(result.stderr, end='')
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  @cytest.posix_only('rebuilds a path whose compiled object is mapped')
  def test_360_default_loaders_refuse_changed_bytes(self):
    """#360: every loader default consults the first mapping."""
    self.scenario(DEFAULT_LOAD)

  @cytest.posix_only('rebuilds compiled products while another object of the name is mapped')
  def test_362_saved_then_source_two_resets(self):
    """#362: source images stay current; a second object is never adopted."""
    self.scenario(SAVED_THEN_SOURCE)

  @cytest.posix_only('strips POSIX objects and rebuilds a mapped dependency')
  def test_359_equal_consumer_bytes(self):
    """#359: identical consumer bytes do not reuse an old dependency."""
    self.scenario(CONSUMER, constructors=False)

  @cytest.posix_only('strips POSIX objects and rebuilds a mapped dependency')
  def test_359_reordered_constructors(self):
    """#359: an equal-byte consumer agrees with current constructors."""
    self.scenario(CONSUMER, constructors=True)

  @unittest.expectedFailure
  def test_396_first_use_compile(self):
    """#396: first use must accept its own compile and keep the module identity."""
    self.scenario(FIRST_USE, route='compile')

  @unittest.expectedFailure
  def test_396_first_use_cache(self):
    """#396: first use must accept its own cache restore."""
    self.scenario(FIRST_USE, route='cache')

  def test_396_foreign_replacement_is_rejected(self):
    """#396: another writer's products must still be rejected."""
    self.scenario(FIRST_USE, route='replacement')

  @cytest.posix_only('publishes by rename over a mapped object path')
  def test_361_python_digest_race_unmapped(self):
    """#361: native evidence rechecks a publication after the Python digest."""
    self.scenario(DIGEST_RACE, mapped=False)

  @cytest.posix_only('publishes by rename over a mapped object path')
  def test_361_python_digest_race_mapped(self):
    """#361: a mapped name reuses only the recorded bytes, without another open."""
    self.scenario(DIGEST_RACE, mapped=True)

  @cytest.linux_only('uses ELF LD_PRELOAD to publish at dlopen without timing')
  @unittest.expectedFailure
  def test_361_native_evidence_race(self):
    """#361: a race at native open must not certify bytes that were not mapped."""
    self.native_scenario(False)

  @cytest.linux_only('uses ELF LD_PRELOAD to observe the absence of a second dlopen')
  def test_361_native_mapped_name_refuses_before_open(self):
    """#361: a prior mapping prevents another OS open for different bytes."""
    self.native_scenario(True)

  def native_scenario(self, mapped):
    # Build and run the interposer inside the timeout-managed child tree.
    wrapper = r'''
helper = root / 'publish.cpp'
helper.write_text(interposer)
library = root / 'publish.so'
subprocess.run([config.cxx_tool(), '-shared', '-fPIC', str(helper), '-ldl',
                '-o', str(library)], check=True, timeout=120)
env = dict(os.environ)
env['LD_PRELOAD'] = str(library) + (':' + env['LD_PRELOAD'] if env.get('LD_PRELOAD') else '')
result = subprocess.run([sys.executable, '-c', 'directory, mapped = %r\n' % ((directory, mapped),) + fixture + race],
                        env=env, capture_output=True, text=True, timeout=180)
print(result.stdout, end='')
print(result.stderr, end='')
assert ('publication at native open' in result.stderr) == (not mapped), result.stderr
assert result.returncode == 0, result.stdout + result.stderr
'''
    self.scenario(wrapper, interposer=INTERPOSER, fixture=FIXTURE, race=NATIVE_RACE,
                  mapped=mapped)


if __name__ == '__main__':
  unittest.main()
