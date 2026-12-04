'''Issue #328: competing unpublished attachments retain the first code.'''
import cytest # from ./lib; must be first
import json
import unittest
from unit_issue323 import run_scenario


COMPETING_SCENARIO = r'''
from curry.backends.cxx import image, curryrtbindings as rt
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
prepared, first_prepared, reloaded, published = [threading.Event() for _ in range(4)]
local = threading.local()
attach, bind = image.attach, image._bind
preparations = []
attempts, attached, rejected = [], [], []
results, measured = {}, {}
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  old = getHandle(dep).icurry
  old_red = rt.icurry_address(getHandle(dep).symbols['Red'].info)
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icy = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  image.ensure(interp, icy, [directory], importing=True)

  def attaching(owner, filename, path, header):
    if header['name'] != 'Reader323':
      return attach(owner, filename, path, header)
    who = local.who
    if who == 'A':
      if early:
        assert prepared.wait(60), 'C did not prepare before reload'
    else:
      if not prepared.is_set():
        assert (header.inputs['Dep323'] is old) == early
        prepared.set()
      assert reloaded.wait(60), 'B did not reload'
      assert first_prepared.is_set() and not published.is_set()
    preparations.append(who)
    raw = attach(owner, filename, path, header)
    if who == 'A':
      assert 'Reader323' not in interp.modules
      first_prepared.set()
      assert published.wait(60), 'C did not publish'
    else:
      assert 'Reader323' not in interp.modules
    return raw

  def binding(owner, path, header, **kwds):
    if header['name'] != 'Reader323':
      return bind(owner, path, header, **kwds)
    who = local.who
    attempts.append(who)
    try:
      result = bind(owner, path, header, **kwds)
    except image._AttachmentChanged:
      rejected.append(who)
      raise
    attached.append(who)
    return result

  def importing(who):
    local.who = who
    if who == 'C' and not early:
      assert reloaded.wait(60), 'B did not reload before C started'
    module = curry.import_(source)
    results[who] = module
    if who == 'C':
      assert interp.modules['Reader323'] is module
      assert 'A' not in results, 'A published first'
      raw = getHandle(module).icurry
      recorded = dict(raw._loaded_generation.imports)['Dep323']
      new = getHandle(dep).icurry
      make = rt.icurry_bytecode(raw.functions['make'].metadata['cxx.material'])
      old_constants = make['consts'] == [old_red]
      new_constants = make['consts'] == [rt.icurry_address(getHandle(dep).symbols['Red'].info)]
      assert old_constants != new_constants, 'cannot identify bound generation'
      bound_generation = old._loaded_generation if old_constants else new._loaded_generation
      # Evaluate on C, after its import returned, before A can proceed.
      value = curry.eval(module.choose(dep.Red)).one()
      measured.update(recorded_new=recorded is new._loaded_generation,
          bound_old=old_constants, generations_match=recorded is bound_generation,
          choose_new_red=value, value_matches_record=(value is (recorded is new._loaded_generation)),
          publisher=who)
      published.set()

  def replacing():
    assert first_prepared.wait(60), 'A did not prepare'
    assert prepared.is_set() == early
    curry.reload(dep, text='module Dep323 where\ndata Color = Blue | Red\n')
    assert getHandle(dep).icurry is not old
    reloaded.set()

  # A can now pause only before the gate: no native material exists yet.
  with mock.patch.object(image, 'attach', attaching), \
       mock.patch.object(image, '_bind', binding):
    together(lambda: importing('A'), replacing, lambda: importing('C'))
  assert results['A'] is results['C'] is interp.modules['Reader323']
  assert all(event.is_set() for event in (prepared, first_prepared, reloaded, published))
  assert attached == ['C'], attached
  assert attempts == (['C', 'C'] if early else ['C']), attempts
  assert rejected == (['C'] if early else []), rejected
  measured.update(attempts=attempts, attachments=attached, rejected=rejected,
      events_complete=True, same_module=True)
  print(json.dumps(measured, sort_keys=True))
print('ok')
'''


FAILURE_SCENARIO = r'''
from curry.backends.cxx import image, curryrtbindings as rt
from curry.interpreter.import_ import load
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
retained = []
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  symbols, native_load, validate = load.loadSymbols, rt.load_image, curry.toolchain.validatemodule
  def failing_symbols(owner, raw, module, *args, **kwds):
    result = symbols(owner, raw, module, *args, **kwds)
    if getattr(raw, 'fullname', None) == 'Reader323':
      retained.append(module)
      raise MemoryError('injected allocation failure after binding')
    return result
  def failing_native(owner, path, header, **kwds):
    result = native_load(owner, path, header, **kwds)
    if json.loads(header)['name'] == 'Reader323':
      retained.append(owner)
      raise ValueError('injected reader failure after binding')
    return result
  def failing_validation(raw, *args, **kwds):
    if raw.fullname == 'Reader323' and hasattr(raw, '_image_owner'):
      retained.append(raw._image_owner)
      raise ValueError('injected validation failure after binding')
    return validate(raw, *args, **kwds)
  target, name, hook, error = {
      'symbols': (load, 'loadSymbols', failing_symbols, MemoryError),
      'reader': (rt, 'load_image', failing_native, ValueError),
      'validation': (curry.toolchain, 'validatemodule', failing_validation, ValueError)
  }[phase]
  with mock.patch.object(target, name, hook):
    try:
      curry.import_(source)
    except error as exc:
      assert 'after binding' in str(exc), str(exc)
    else:
      raise AssertionError('injected failure was not raised')
  assert retained, 'failure did not retain the native owner'
  assert 'Reader323' not in interp.modules
  assert 'Reader323' not in rt.Module.getall(interp._its), 'failed attachment is registered'
  curry.reload(dep, text='module Dep323 where\ndata Color = Blue | Red\n')
  module = curry.import_(source)
  raw = getHandle(module).icurry
  assert dict(raw._loaded_generation.imports)['Dep323'] is getHandle(dep).icurry._loaded_generation
  assert curry.eval(module.choose(dep.Red)).one() is True
  assert curry.eval(module.choose(module.make)).one() is True
print('ok')
'''


class TestIssue328(cytest.TestCase):
  def setUp(self):
    if self._testMethodName == 'test_failed_attachment_is_retired':
      return
    # Fixture errors must not be swallowed by expectedFailure.
    early = self._testMethodName == 'test_second_import_prepared_before_reload'
    lines = run_scenario(self, 'early = %r\n' % early + COMPETING_SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    self.state = json.loads(lines[0])
    self.assertEqual(self.state['publisher'], 'C')
    self.assertEqual(self.state['attachments'], ['C'])
    self.assertTrue(self.state['events_complete'])
    self.assertTrue(self.state['same_module'])
    print(json.dumps(self.state, sort_keys=True))

  def test_failed_attachment_is_retired(self):
    for phase in ('reader', 'validation', 'symbols'):
      with self.subTest(phase=phase):
        self.assertEqual(run_scenario(self, 'phase = %r\n' % phase + FAILURE_SCENARIO), ['ok'])

  def check_provenance(self):
    # Compare both properties together so both measured failures are visible.
    self.assertEqual((self.state['generations_match'], self.state['value_matches_record']),
        (True, True), self.state)
    self.assertTrue(self.state['recorded_new'])
    self.assertFalse(self.state['bound_old'])
    self.assertIs(self.state['choose_new_red'], True)

  def test_second_import_prepared_before_reload(self):
    self.check_provenance()

  def test_second_import_starts_after_reload(self):
    self.check_provenance()


INTERRUPT_SCENARIO = r'''
import signal
from curry.backends.cxx import image, curryrtbindings as rt
from curry.utility.binding import Binding
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  (root / 'Txn328').mkdir()
  source = root / 'Txn328' / 'Owner.curry'
  source.write_text('module Txn328.Owner where\nvalue :: Bool\nvalue = True\n', encoding='ascii')
  curry.path.insert(0, directory)
  parent = curry.import_('Txn328')
  name = 'Txn328.Owner'
  original_bind, original_commit = image._bind, Binding.commit
  original_enter, original_exit = Binding.__enter__, Binding.__exit__
  original_loaded = interp.backend.module_loaded
  retained, hit = [], []
  sentinel = object()
  interp._conversion_symbols = sentinel
  ready = False
  def binding(*args, **kwds):
    result = original_bind(*args, **kwds)
    if args[2]['name'] == name and phase == 'handoff':
      retained.append(result[0])
      hit.append(phase)
      raise KeyboardInterrupt('injected binding handoff')
    return result
  def entering(self):
    result = original_enter(self)
    if ((ready and phase == 'store') or (not ready and phase == 'provisional')) and \
        self.mapping is vars(parent) and self.key == 'Owner':
      hit.append(phase)
      if phase == 'provisional':
        retained.append(self.value)
      raise KeyboardInterrupt('injected publication store')
    return result
  def exiting(self, *exc):
    result = original_exit(self, *exc)
    if ready and phase == 'provisional_exit' and not hit and \
        self.mapping is getHandle(parent).icurry and self.key == 'Owner':
      hit.append(phase)
      raise KeyboardInterrupt('injected normal provisional exit')
    return result
  def committing(self):
    original_commit(self)
    if ready and self.mapping is vars(parent) and self.key == 'Owner':
      if phase == 'publication':
        hit.append(phase)
        raise KeyboardInterrupt('injected publication')
      if phase == 'release':
        hit.append(phase)
        interp._state_lock._signal_at_transition('release', signal.SIGINT)
  def loaded(owner, module, imports):
    global ready
    result = original_loaded(owner, module, imports)
    if module.__name__ == name:
      retained.append(module)
      ready = True
    return result
  with mock.patch.object(image, '_bind', binding), \
       mock.patch.object(Binding, 'commit', committing), \
       mock.patch.object(Binding, '__enter__', entering), \
       mock.patch.object(Binding, '__exit__', exiting), \
       mock.patch.object(interp.backend, 'module_loaded', loaded):
    try:
      curry.import_(source)
    except KeyboardInterrupt:
      pass
    else:
      raise AssertionError('interrupt was not delivered')
  assert hit == [phase] and retained
  registry = rt.Module.getall(interp._its)
  if phase == 'release':
    module = interp.modules[name]
    assert getattr(parent, 'Owner') is module
    assert getHandle(parent).icurry['Owner'] is getHandle(module).icurry
    assert registry.get(name) is getHandle(module).backend_handle, 'published owner retired'
    assert interp._conversion_symbols is None
  else:
    assert name not in interp.modules, 'partial registry publication'
    assert 'Owner' not in vars(parent), 'partial parent publication'
    assert 'Owner' not in getHandle(parent).icurry, 'partial namespace publication'
    assert name not in registry, 'failed attachment still registered'
    assert interp._conversion_symbols is sentinel, 'conversion cache not restored'
  module = curry.import_(source)
  assert rt.Module.getall(interp._its)[name] is getHandle(module).backend_handle
  assert curry.eval(module.value).one() is True
  later = curry.compile('module Consumer328 where\nimport Txn328.Owner\n'
      'answer :: Bool\nanswer = value\n')
  assert curry.eval(later.answer).one() is True
print('ok')
'''


class TestTransactionInterrupts(cytest.TestCase):
  def test_interrupt_at_binding_handoff(self):
    self.assertEqual(run_scenario(self, "phase = 'handoff'\n" + INTERRUPT_SCENARIO), ['ok'])

  def test_interrupt_during_provisional_binding(self):
    self.assertEqual(run_scenario(self, "phase = 'provisional'\n" + INTERRUPT_SCENARIO), ['ok'])

  def test_interrupt_during_normal_provisional_exit(self):
    self.assertEqual(run_scenario(self, "phase = 'provisional_exit'\n" + INTERRUPT_SCENARIO), ['ok'])

  def test_interrupt_between_publication_stores(self):
    self.assertEqual(run_scenario(self, "phase = 'store'\n" + INTERRUPT_SCENARIO), ['ok'])

  def test_interrupt_between_publication_commits(self):
    self.assertEqual(run_scenario(self, "phase = 'publication'\n" + INTERRUPT_SCENARIO), ['ok'])

  def test_interrupt_on_state_lock_release(self):
    self.assertEqual(run_scenario(self, "phase = 'release'\n" + INTERRUPT_SCENARIO), ['ok'])


if __name__ == '__main__':
  unittest.main()
