"""First use accepts its own compiled products under interpret:off."""
import cytest # from ./lib; must be first
from curry import config
import tempfile, unittest

FIXTURE = r'''
import os, pathlib, shutil, subprocess, sys, hashlib, contextlib
import concurrent.futures, threading
from unittest import mock
import curry
from curry import config, interpreter, toolchain
from curry.backends.cxx import curryrtbindings as rt
from curry.objects.handle import getHandle
from curry.toolchain import _filenames
root = pathlib.Path(directory)
dependency = globals().get("dependency", False)
threads = globals().get("threads", False)
reset = globals().get("reset", False)

'''

FIRST_USE = r'''
from curry.backends.cxx.toolchain import Cpp2So
from curry.toolchain import _productcache
from curry.tools import make
os.environ['SPRITE_PRODUCT_CACHE'] = str(root / 'cache')
_productcache.excluded = lambda _: False
source = root / 'CutFirstUse.curry'
source.write_text('module CutFirstUse where\nvalue :: Int\nvalue = 42\n')
sources = [source]
if dependency:
    dep = root / 'FirstUseDep.curry'
    dep.write_text('module FirstUseDep where\ndep :: Int\ndep = 41\n')
    source.write_text('module CutFirstUse where\nimport FirstUseDep\nvalue :: Int\nvalue = dep + 1\n')
    sources.insert(0, dep)
make.main('sprite-make', ['--so', str(source)])
if route == 'compile':
    shutil.rmtree(root / 'cache')
own_object = pathlib.Path(_filenames.replacesuffix(str(source), config.module_object_suffix()))
own_bytes = own_object.read_bytes()
own_cpp = own_object.with_suffix('.cpp')
own_cpp_bytes = own_cpp.read_bytes()
if globals().get('different_cpp', False):
    own_cpp.unlink()
    own_cpp.write_bytes(own_cpp_bytes + b'\n// stale generated C++\n')
    assert own_cpp.read_bytes() != own_cpp_bytes
if globals().get('different_bytes', False):
    # A stale native object may differ even with identical current inputs.
    own_object.unlink()
    own_object.write_bytes(own_bytes + b'stale object bytes')
for item in sources:
    obj = pathlib.Path(_filenames.replacesuffix(str(item), config.module_object_suffix()))
    stamp = pathlib.Path(Cpp2So.stampfile(str(obj)))
    lines = stamp.read_text().splitlines()
    lines[0] = 'stale-runtime'
    stamp.write_text('\n'.join(lines) + '\n')
interp = interpreter.Interpreter(flags={'interpret': 'off', 'jit': 'off'})
def load():
    interp.path.insert(0, directory)
    for item in sources:
        module = interp.import_(toolchain.loadicurry(_filenames.icurryfilename(str(item))),
                                currypath=list(interp.path))
    return module
module = load()
if reset:
    old_module = module
    interp.reset()
    module = load()
    assert module is not old_module
assert not rt.object_mappings('CutFirstUse')
identity = getHandle(module).backend_handle
_productcache.reset_counts()
def receipt():
    return tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path in
                 (own_object, stamp, own_object.with_suffix('.cpp')))
stale_receipt = receipt()
replacement = globals().get('replacement', False)
adoption_gap = globals().get('adoption_gap', False)
if replacement or adoption_gap:
    other = root / 'other'
    other.mkdir()
    foreign_source = other / source.name
    foreign_source.write_text('module CutFirstUse where\nvalue :: Int\nvalue = 99\n')
    code = ('from curry.tools import make; '
            'make.main("sprite-make", ["--so", %r])' % str(foreign_source))
    subprocess.run([sys.executable, '-c', code], check=True, timeout=120)
    foreign_object = pathlib.Path(_filenames.replacesuffix(str(foreign_source), config.module_object_suffix()))
    assert foreign_object.read_bytes() != own_bytes
    # Start outside native evaluation; the pipe is the release event.
    code = ("import os, shutil, sys; from curry.toolchain import _productlock\n"
            "assert sys.stdin.readline() == 'publish\\n'\n"
            "with _productlock.locked(%r):\n" % str(own_object))
    replacements = [(foreign_object.with_suffix('.cpp'), own_cpp)]
    cpp_only = globals().get('replacement_cpp', False)
    if not cpp_only:
        replacements += [(foreign_object, own_object),
                         (pathlib.Path(str(foreign_object) + '.abi'), stamp)]
    for src, dst in replacements:
        code += '    shutil.copyfile(%r, %r)\n    os.replace(%r, %r)\n' % (
            str(src), str(dst) + '.replacement', str(dst) + '.replacement', str(dst))
    writer = subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    def replace():
        try:
            out, err = writer.communicate('publish\n', timeout=120)
        except BaseException:
            writer.kill()
            writer.communicate()
            raise
        assert writer.returncode == 0, (out, err)
        assert receipt() != stale_receipt
        assert own_cpp.read_bytes() == foreign_object.with_suffix('.cpp').read_bytes()
        if cpp_only:
            assert receipt()[:2] == stale_receipt[:2]
        else:
            assert own_object.read_bytes() == foreign_object.read_bytes()
    if replacement:
        replace()
        replaced = receipt()
        with mock.patch.object(rt, 'publish_object', wraps=rt.publish_object) as publish, \
             mock.patch.object(_productcache, 'restore', wraps=_productcache.restore) as restore:
            try:
                interp.eval(module.value).one()
            except curry.EvaluationError as error:
                assert 'changed since it was loaded' in str(error), error
            else:
                raise AssertionError('foreign publication accepted')
            assert receipt() == replaced
            assert publish.call_count == restore.call_count == 0
            assert _productcache.counts == dict(restored=0, stored=0)
    else:
        from curry.toolchain import _productlock
        published = threading.Event()
        original_stamp = Cpp2So.write_stamp
        original_lock = _productlock.locked
        def write_stamp(self, path, *args, **kwds):
            result = original_stamp(self, path, *args, **kwds)
            if pathlib.Path(path) == own_object:
                published.set()
            return result
        lock_depth = 0
        @contextlib.contextmanager
        def release_hook(*args, **kwds):
            global lock_depth
            lock_depth += 1
            try:
                with original_lock(*args, **kwds) as waited:
                    yield waited
            finally:
                lock_depth -= 1
            if lock_depth == 0 and published.is_set():
                published.clear()
                replace()
        with mock.patch.object(Cpp2So, 'write_stamp', write_stamp), \
             mock.patch.object(_productlock, 'locked', release_hook):
            try:
                value = interp.eval(module.value).one()
            except curry.EvaluationError as error:
                assert ('changed since it was loaded' in str(error) or
                        'different compiled object' in str(error)), error
            else:
                assert value == 42, ('adopted foreign value', value)

else:
    try:
        if threads:
            barrier = threading.Barrier(2)
            def evaluate():
                barrier.wait(timeout=30)
                return interp.eval(module.value).one()
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                futures = [pool.submit(evaluate) for _ in range(2)]
                values = [future.result(timeout=120) for future in futures]
            assert values == [42, 42], values
            value = values[0]
        else:
            value = interp.eval(module.value).one()
    finally:
        print('route:', route, 'cache:', _productcache.counts, flush=True)
    assert value == 42
    if globals().get('different_cpp', False):
        assert own_cpp.read_bytes() == own_cpp_bytes
    count = len(sources)
    assert _productcache.counts == dict(restored=count if route == 'cache' else 0,
                                        stored=count if route == 'compile' else 0), _productcache.counts
    print('first use:', value, flush=True)
assert interp.modules['CutFirstUse'] is module
assert getHandle(module).backend_handle is identity
'''

@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestIssue396(cytest.TestCase):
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

  def test_396_first_use_compile(self):
    """#396: first use must accept its own compile and keep the module identity."""
    self.scenario(FIRST_USE, route='compile')

  def test_396_first_use_cache(self):
    """#396: first use must accept its own cache restore."""
    self.scenario(FIRST_USE, route='cache')

  def test_396_foreign_replacement_is_rejected(self):
    """#396: another writer's products must still be rejected."""
    self.scenario(FIRST_USE, route='compile', replacement=True)


  def test_foreign_replacement_cache(self):
    self.scenario(FIRST_USE, route='cache', replacement=True)

  def test_cache_replaces_different_bytes(self):
    self.scenario(FIRST_USE, route='cache', different_bytes=True)

  def test_406_cache_replaces_different_cpp(self):
    """#406: the restored C++ must not be checked against its stale receipt."""
    self.scenario(FIRST_USE, route='cache', different_cpp=True)

  def test_406_foreign_cpp_compile(self):
    self.scenario(FIRST_USE, route='compile', replacement=True, replacement_cpp=True)

  def test_406_foreign_cpp_cache(self):
    self.scenario(FIRST_USE, route='cache', replacement=True, replacement_cpp=True)

  @unittest.expectedFailure # #361: native evidence is not an admission constraint.
  def test_publication_adoption_gap(self):
    self.scenario(FIRST_USE, route='compile', adoption_gap=True)

  def test_stale_import_compile(self):
    self.scenario(FIRST_USE, route='compile', dependency=True)

  def test_stale_import_cache(self):
    self.scenario(FIRST_USE, route='cache', dependency=True)

  def test_two_threads_compile(self):
    self.scenario(FIRST_USE, route='compile', threads=True)

  def test_two_threads_cache(self):
    self.scenario(FIRST_USE, route='cache', threads=True)

  def test_reset_compile(self):
    self.scenario(FIRST_USE, route='compile', reset=True)

  def test_reset_cache(self):
    self.scenario(FIRST_USE, route='cache', reset=True)


if __name__ == '__main__':
  unittest.main()
