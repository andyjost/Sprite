'''Issue #328: competing unpublished attachments retain the first code.'''
import cytest # from ./lib; must be first
import json
import unittest
from unit_issue323 import run_scenario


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
  before = dep_source.stat().st_mtime_ns
  dep_source.write_text('module Dep323 where\ndata Color = Blue | Red\n', encoding='ascii')
  stamp = dep_source.stat()
  if stamp.st_mtime_ns <= before:
    os.utime(dep_source, ns=(stamp.st_atime_ns, before + 1))
  curry.reset(interpret='all', jit='off')
  dep = curry.import_(dep_source)
  assert [str(ctor) for ctor in curry.info(dep).types['Color'].constructors] == ['Blue', 'Red']
  module = curry.import_(source)
  raw = getHandle(module).icurry
  assert dict(raw._loaded_generation.imports)['Dep323'] is getHandle(dep).icurry._loaded_generation
  assert curry.eval(module.choose(dep.Red)).one() is True
  assert curry.eval(module.choose(module.make)).one() is True
print('ok')
'''


class TestIssue328(cytest.TestCase):
  def test_failed_attachment_is_retired(self):
    for phase in ('reader', 'validation', 'symbols'):
      with self.subTest(phase=phase):
        self.assertEqual(run_scenario(self, 'phase = %r\n' % phase + FAILURE_SCENARIO), ['ok'])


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
    # Construction binds only the private registry; parent stores belong
    # to final publication once the module is complete (#335).
    if (ready and phase == 'store' and
        self.mapping is vars(parent) and self.key == 'Owner') or (
        not ready and phase == 'provisional' and
        self.mapping is interp.modules and self.key == name):
      hit.append(phase)
      if phase == 'provisional':
        retained.append(self.value)
      raise KeyboardInterrupt('injected publication store')
    return result
  def exiting(self, *exc):
    result = original_exit(self, *exc)
    if ready and phase == 'provisional_exit' and not hit and \
        self.mapping is interp.modules and self.key == name:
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
