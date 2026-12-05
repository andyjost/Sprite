'''Issue #327: failed attachment removes LLVM and C++ tier records.'''
import cytest # from ./lib; must be first
import unittest
from curry import config
from unit_issue323 import run_scenario


FAILED_JIT_SCENARIO = r'''
from curry.backends.cxx import image, curryrtbindings as rt, llvmjit
curry.reset(interpret='new', jit='eager', jit_backend='llvm')
interp = cytest.raw.interp()
retained = []
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  if not compiled:
    # Seed a disk cache from another interpreter, with different native tables.
    priming = curry.interpreter.Interpreter(flags={
        'interpret': 'new', 'jit': 'eager', 'jit_backend': 'llvm'})
    priming.path.insert(0, directory)
    primed = priming.import_(str(source), is_sourcefile=True)
    assert all(rt.icurry_is_jit(info.info) for info in getHandle(primed).symbols.values())
  loaded = interp.backend.module_loaded
  addresses, contexts = [], []
  def failing(owner, module, imports):
    if module.__name__ != 'Reader323':
      return loaded(owner, module, imports)
    retained.append(module)
    addresses.extend(rt.icurry_address(info.info) for info in getHandle(module).symbols.values())
    assert len([name for _, name in llvmjit._jit.pending if name.startswith('Reader323.')]) == 2
    with llvmjit._lock:
      contexts.extend({llvmjit._jit.modules[address] for address in addresses})
    if compiled:
      loaded(owner, module, imports)
      assert all(rt.icurry_is_jit(info.info) for info in getHandle(module).symbols.values())
    raise MemoryError('injected eager failure')
  with mock.patch.object(interp.backend, 'module_loaded', failing):
    try:
      curry.import_(source)
    except MemoryError as exc:
      assert str(exc) == 'injected eager failure'
    else:
      raise AssertionError('injected failure was not raised')
  assert retained and 'Reader323' not in interp.modules
  assert 'Reader323' not in rt.Module.getall(interp._its)
  assert not any(name.startswith('Reader323.') for _, name in llvmjit._jit.pending)
  assert not any(address in llvmjit._jit.modules for address in addresses)
  with llvmjit._lock:
    assert all(context.slot not in llvmjit._jit.module_keys for context in contexts), 'failed attachment kept module_keys'
  if not compiled:
    count = llvmjit._jit.functions
    retry = curry.import_(source)
    assert all(rt.icurry_is_jit(info.info) for info in getHandle(retry).symbols.values())
    assert llvmjit._jit.functions == count, 'retry lost the valid disk cache'
    assert curry.eval(retry.choose(dep.Red)).one() is True
    curry.reset(interpret='new', jit='eager', jit_backend='llvm')
    dep = curry.import_(dep_source)
  before = dep_source.stat().st_mtime_ns
  dep_source.write_text('module Dep323 where\ndata Color = Blue | Red\n', encoding='ascii')
  stamp = dep_source.stat()
  if stamp.st_mtime_ns <= before:
    os.utime(dep_source, ns=(stamp.st_atime_ns, before + 1))
  curry.reset(interpret='new', jit='eager', jit_backend='llvm')
  dep = curry.import_(dep_source)
  assert [str(ctor) for ctor in curry.info(dep).types['Color'].constructors] == ['Blue', 'Red']
  module = curry.import_(source)
  assert all(rt.icurry_is_jit(info.info) for info in getHandle(module).symbols.values())
  assert curry.eval(module.choose(dep.Red)).one() is True
print('ok')
'''


class TestIssue327(cytest.TestCase):
  @classmethod
  def setUpClass(cls):
    from curry.backends.cxx import llvmjit
    if not llvmjit.available():
      raise unittest.SkipTest('the JIT is unavailable in this installation')

  def test_failed_eager_attachment_is_retired(self):
    for compiled in (False, True):
      with self.subTest(compiled=compiled):
        self.assertEqual(run_scenario(self, 'compiled = %r\n' % compiled + FAILED_JIT_SCENARIO), ['ok'])


FAILED_CXX_SCENARIO = r'''
from curry.backends.cxx import curryrtbindings as rt, tiered
curry.reset(interpret='new', jit='hot', jit_backend='cxx')
interp = cytest.raw.interp()
retained = []
with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory) / 'Armed327.curry'
  source.write_text('module Armed327 where\nvalue :: Bool\nvalue = True\n', encoding='ascii')
  loaded = interp.backend.module_loaded
  key = (interp._its.registry_id, 'Armed327')
  def failing(owner, module, imports):
    result = loaded(owner, module, imports)
    if module.__name__ == 'Armed327':
      retained.append(module)
      assert key in tiered._state.records and key in tiered._state.pending
      raise MemoryError('injected failure after arming')
    return result
  with mock.patch.object(interp.backend, 'module_loaded', failing):
    try:
      curry.import_(source)
    except MemoryError:
      pass
    else:
      raise AssertionError('failure not delivered')
  assert retained and 'Armed327' not in interp.modules
  assert key not in tiered._state.records, 'failed attachment kept C++ record'
  assert key not in tiered._state.pending, 'failed attachment kept pending record'
  assert key not in tiered._state.modules, 'failed attachment kept module reference'
  interp.flags['jit'] = 'off'
  module = curry.import_(source)
  assert curry.eval(module.value).one() is True
  later = curry.compile('module Later327 where\nimport Armed327\n'
      'answer :: Bool\nanswer = value\n', imports=[module])
  assert curry.eval(later.answer).one() is True
print('ok')
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestFailedCxxAttachment(cytest.TestCase):
  def test_failed_attachment_removes_tier_records(self):
    self.assertEqual(run_scenario(self, FAILED_CXX_SCENARIO), ['ok'])


if __name__ == '__main__':
  unittest.main()
