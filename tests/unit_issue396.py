"""First use accepts its own compiled products under interpret:off."""
import cytest # from ./lib; must be first
from curry import config
import tempfile, unittest

FIXTURE = r'''
import os, pathlib, shutil, subprocess, sys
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
    self.scenario(FIRST_USE, route='replacement')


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
