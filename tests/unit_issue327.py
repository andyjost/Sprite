'''Issue #327: reload discards eager work before module publication.'''
import cytest # from ./lib; must be first
import json
import unittest
from curry import config
from unit_issue323 import run_scenario


JIT_SCENARIO = r'''
from curry.backends.cxx import image
curry.reset(interpret='new', jit='eager', jit_backend='llvm')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
attach = image.attach

with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  if unrelated:
    other = root / 'Other327.curry'
    other.write_text('module Other327 where\nvalue :: Bool\nvalue = True\n', encoding='ascii')
    dep = curry.import_(other)
    replacement = 'module Other327 where\nvalue :: Bool\nvalue = False\n'
  else:
    replacement = 'module Dep323 where\ndata Color = Blue | Red\n'
  old = getHandle(dep).icurry
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  if route in ('after_binding', 'after_publication'):
    image.ensure(interp, icyfile, [directory], importing=True)
  productdir = pathlib.Path(icyfile).parent

  def pause():
    if not paused.is_set():
      paused.set()
      assert changed.wait(60), 'dependency reload did not finish'

  def attaching(owner, filename, path, header):
    if header['name'] != 'Reader323':
      return attach(owner, filename, path, header)
    result = attach(owner, filename, path, header)
    if route == 'after_binding':
      assert 'Reader323' not in interp.modules
      from curry.backends.cxx import llvmjit
      # attach now returns preparation, before any native work is queued.
      pending = [(ticket, name) for ticket, name in llvmjit._jit.pending
          if name.startswith('Reader323.')]
      assert not pending
      pause()
      assert not any(name.startswith('Reader323.') for _, name in llvmjit._jit.pending)
    return result

  def build():
    if route in ('load', 'reuse'):
      raw = image.load(interp, icyfile, [directory])
      module = interp._import_(raw, currypath=[directory])
    else:
      module = curry.import_(source)
    if route == 'after_publication':
      pause()
    from curry.backends.cxx import curryrtbindings as rt
    steps = {name: rt.icurry_is_jit(symbol.info)
        for name, symbol in getHandle(module).symbols.items()}
    print(json.dumps(steps, sort_keys=True))
    value = curry.eval(module.choose(module.make)).one()
    assert value is True, ('choose make', value, route)

  def replace():
    assert paused.wait(60), 'consumer did not reach attachment'
    try:
      curry.reload(dep, text=replacement)
      assert getHandle(dep).icurry is not old
    finally:
      changed.set()

  with mock.patch.object(image, 'attach', attaching):
    together(build, replace)
assert paused.is_set() and changed.is_set()
print('ok')
'''


GATED_JIT_SCENARIO = r'''
from curry.backends.cxx import image, curryrtbindings as rt, llvmjit
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
from curry.utility import locking
from curry.interpreter import session
curry.reset(interpret='new', jit='eager', jit_backend='llvm')
interp = cytest.raw.interp()
ready, bound, waiting, changed = [threading.Event() for _ in range(4)]
bind, attach = image._bind, image.attach
decorate, replace = locking.native_metadata, session._replace_module
queued = []
attachments = []
initial = []
enqueue = llvmjit.enqueue
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  replacement = 'module Dep323 where\ndata Color = Blue | Red\n'
  if unrelated:
    other = root / 'Other327.curry'
    other.write_text('module Other327 where\nvalue :: Bool\nvalue = True\n', encoding='ascii')
    dep = curry.import_(other)
    replacement = 'module Other327 where\nvalue :: Bool\nvalue = False\n'
  def prepared(owner, filename, path, header):
    result = attach(owner, filename, path, header)
    if header['name'] == 'Reader323' and not bound.is_set():
      assert ready.wait(60), 'reload did not finish preflight'
    return result
  def binding(owner, path, header, **kwds):
    result = bind(owner, path, header, **kwds)
    if header['name'] == 'Reader323':
      attachments.append(result)
    if header['name'] == 'Reader323' and not bound.is_set():
      count = native._test_heap_waits()
      bound.set()
      assert waiting.wait(60), 'reload did not approach the gate'
      deadline = time.monotonic() + 60
      while native._test_heap_waits() == count:
        assert not changed.is_set(), 'reload ran before publication'
        if time.monotonic() >= deadline:
          raise AssertionError('reload did not wait for publication')
      assert 'Reader323' not in interp.modules
    return result
  def metadata(action):
    wrapped = decorate(action)
    if action is not replace:
      return wrapped
    def acquire(*args, **kwds):
      ready.set()
      assert bound.wait(60), 'consumer did not bind'
      waiting.set()
      return wrapped(*args, **kwds)
    return acquire
  def enqueuing(info, name):
    if name.startswith('Reader323.'):
      queued.append((len(attachments), name, rt.icurry_work(info)))
    return enqueue(info, name)
  def importing():
    module = curry.import_(source)
    assert changed.wait(60), 'reload did not complete'
    assert all(rt.icurry_is_jit(getHandle(module).symbols[name].info)
        for name in ('choose', 'make')), 'eager code missing before evaluation'
    assert len(initial) == 1 and initial[0][1], 'initial eager code missing at publication'
    assert len(attachments) == (1 if unrelated else 2), len(attachments)
    for index in range(1, len(attachments) + 1):
      assert sorted(name for batch, name, ticket in queued if batch == index) == [
          'Reader323.choose', 'Reader323.make'], queued
    assert all(not ticket.valid for batch, name, ticket in queued if batch == 1)
    if not unrelated:
      assert getHandle(module).icurry is not initial[0][0]
      assert curry.eval(module.choose(curry.modules['Dep323'].Red)).one() is True
    assert curry.eval(module.choose(module.make)).one() is True
  def reloading():
    curry.reload(dep, text=replacement)
    assert 'Reader323' in interp.modules, 'reload entered before publication'
    changed.set()
  from curry.interpreter.import_ import _ImportTransaction
  publication = _ImportTransaction.publish
  def publishing(transaction, mapping, key, value):
    if key == 'Reader323' and transaction.enclosing is None and not initial:
      initial.append((getHandle(value).icurry, all(
          rt.icurry_is_jit(getHandle(value).symbols[name].info)
          for name in ('choose', 'make'))))
    return publication(transaction, mapping, key, value)
  with mock.patch.object(_ImportTransaction, 'publish', publishing), \
       mock.patch.object(image, 'attach', prepared), \
       mock.patch.object(image, '_bind', binding), \
       mock.patch.object(locking, 'native_metadata', metadata), \
       mock.patch.object(llvmjit, 'enqueue', enqueuing):
    together(importing, reloading)
assert all(event.is_set() for event in (ready, bound, waiting, changed))
print('ok')
'''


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
  curry.reload(dep, text='module Dep323 where\ndata Color = Blue | Red\n')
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

  def setUp(self):
    if self._testMethodName in ('test_reload_waits_for_eager_publication', 'test_failed_eager_attachment_is_retired'):
      return
    # Fixture/process failures are errors, not swallowed expected failures.
    self.states = {}
    for unrelated in (False, True):
      for route in ('after_publication', 'after_binding'):
        lines = run_scenario(self,
            'route = %r\nunrelated = %r\n' % (route, unrelated) + JIT_SCENARIO)
        self.assertEqual(lines[-1:], ['ok'])
        self.states[unrelated, route] = lines[:-1]
      self.assertEqual(self.states[unrelated, 'after_publication'],
          ['{"choose": true, "make": true}'])

  def test_reload_waits_for_eager_publication(self):
    for unrelated in (False, True):
      with self.subTest(unrelated=unrelated):
        self.assertEqual(run_scenario(self, 'unrelated = %r\n' % unrelated + GATED_JIT_SCENARIO), ['ok'])

  def test_failed_eager_attachment_is_retired(self):
    for compiled in (False, True):
      with self.subTest(compiled=compiled):
        self.assertEqual(run_scenario(self, 'compiled = %r\n' % compiled + FAILED_JIT_SCENARIO), ['ok'])

  def test_dependency_reload_drops_eager_work(self):
    self.assertEqual(self.states[False, 'after_binding'],
        self.states[False, 'after_publication'])

  def test_unrelated_reload_drops_eager_work(self):
    self.assertEqual(self.states[True, 'after_binding'],
        self.states[True, 'after_publication'])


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
