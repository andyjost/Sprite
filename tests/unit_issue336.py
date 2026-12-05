'''Issue #336: compiled opens must certify prepared dependencies at the gate.'''
import cytest # from ./lib; must be first
import pathlib, tempfile, unittest
from unittest import mock
from curry import config
from unit_free_threading import CHILD
from unit_issue323 import FIXTURE


PREPARE = r'''
curry.reset(interpret='off', jit='off')
root = pathlib.Path(directory)
dep_source, source = sources323(root)
curry.path.insert(0, directory)
consumer = curry.import_(source)
curry.save(consumer, root / ('saved' + config.module_object_suffix()))
print('prepared')
'''


SCENARIO = r'''
from curry.backends.cxx import loader
from curry.interpreter import loadsave
curry.reset(interpret=mode, jit='off')
root = pathlib.Path(directory)
curry.path.insert(0, directory)
interp = cytest.raw.interp()
dep_source = root / 'Dep323.curry'
source = root / 'Reader323.curry'
payload = root / ('saved' + config.module_object_suffix())
dep = curry.import_(dep_source)
old_session = interp._session
assert getHandle(dep).sofilename is not None
assert 'Reader323' not in interp.modules
if route == 'saved_missing':
  source.unlink()
ready, resume = threading.Event(), threading.Event()
original = loader._open_module
verify = loadsave.verify_saved_imports
attempts = []
receipts = []

def verified(owner, filename):
  result = verify(owner, filename)
  if owner is interp and pathlib.Path(filename).name in (payload.name, source.stem + config.module_object_suffix()):
    receipts.append(filename)
    if pause in ('receipt', 'preparation_error') and not ready.is_set():
      ready.set()
      assert resume.wait(60), 'replacement did not finish'
      if pause == 'preparation_error':
        raise KeyError('dependency removed during preparation')
  return result

def opening(owner, sofile, name, *args):
  if owner is interp and name == 'Reader323':
    attempts.append(name)
    if pause == 'gate' and not ready.is_set():
      ready.set()
      assert resume.wait(60), 'replacement did not finish'
  return original(owner, sofile, name, *args)

def loading():
  try:
    if route == 'plan':
      loaded = curry.import_('Reader323')
    elif route == 'direct':
      loaded = loader.load_module(interp, str(payload), fresh=True)
    elif route == 'loadsave':
      loaded = loadsave.load(interp, str(payload))
    elif route == 'program':
      from curry.interpreter.session import _load_saved
      loaded = _load_saved(interp, payload)
    else:
      loaded = curry.load(payload)
  except curry.StaleError as error:
    print(type(error).__name__ + ': ' + str(error))
    assert action != 'reload', str(error)
    assert str(error) == 'the interpreter was reset during an import; import again'
    assert 'Reader323' not in interp.modules
    return
  except curry.LoadError as error:
    print(type(error).__name__ + ': ' + str(error))
    assert action == 'reload' and route == 'saved_missing', str(error)
    assert 'saved object dependencies changed; save it again' in str(error)
    assert 'Reader323' not in interp.modules
    return
  assert action in ('reload', 'refused_reload'), 'compiled object entered the reset session'
  current = interp.modules['Dep323']
  value = curry.eval(loaded.choose(current.Red)).one()
  print('choose current Red:', value)
  assert value is True, 'saved payload bound old code'
  assert curry.eval(loaded.choose(current.Blue)).one() is False
  assert curry.eval(loaded.choose(loaded.make)).one() is True
  assert route != 'saved_missing', 'saved object accepted changed receipts'

def replacing():
  assert ready.wait(60), 'compiled loader did not reach gate'
  try:
    assert 'Reader323' not in interp.modules
    if action == 'refused_reload':
      try:
        curry.reload(dep)
      except curry.LoadError as error:
        assert "use curry.reset(interpret='new') or a new process" in str(error), str(error)
        print('interpret:off reload refused before retirement')
      else:
        raise AssertionError('compiled reload under interpret:off was accepted')
    elif action == 'reset':
      curry.reset()
    else:
      replacement = 'module Dep323 where\ndata Color = Blue | Red\n'
      dep_source.write_text(replacement, encoding='ascii')
      if action == 'failed_reload':
        failure = RuntimeError('injected after retirement')
        with mock.patch.object(interp.sigtable, 'clear', side_effect=[failure, None]):
          try:
            curry.reload(dep, text=replacement)
          except curry.LoadError as error:
            assert error.__cause__ is failure
            assert 'the interpreter was reset' in str(error), str(error)
          else:
            raise AssertionError('reload did not fail')
      else:
        curry.reload(dep, text=replacement)
        assert interp.modules['Dep323'] is dep
    assert (interp._session is old_session) == (action in ('reload', 'refused_reload'))
  finally:
    resume.set()

with mock.patch.object(loader, '_open_module', opening), \
     mock.patch.object(loadsave, 'verify_saved_imports', verified):
  together(loading, replacing)
assert ready.is_set() and resume.is_set()
print('pause:', pause, 'receipts:', len(receipts), 'opens:', len(attempts))
print('ok')
'''


GATE = r'''
from curry.backends.cxx import loader
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
from curry.icurry import IModule
curry.reset(interpret='new', jit='off')
curry.path.insert(0, directory)
interp = cytest.raw.interp()
state = interp._session
entered, requested = threading.Event(), threading.Event()
order = []
original_import = interp._import_

def importing(spec, *args, **kwds):
  if isinstance(spec, IModule) and spec.fullname == 'Reader323':
    waits = native._test_heap_waits()
    entered.set()
    assert requested.wait(60), 'reset did not approach the gate'
    deadline = time.monotonic() + 60
    while native._test_heap_waits() == waits:
      if time.monotonic() >= deadline:
        raise AssertionError('reset did not wait for the metadata gate')
    assert interp._session is state, 'reset entered before the nested import'
    module = original_import(spec, *args, **kwds)
    assert interp.modules['Reader323'] is module
    assert interp._session is state, 'reset entered before publication'
    order.append('published')
    return module
  return original_import(spec, *args, **kwds)

def loading():
  payload = str(pathlib.Path(directory) / ('saved' + config.module_object_suffix()))
  loader.load_module(interp, payload, fresh=True)

def resetting():
  assert entered.wait(60), 'loader did not reach its bill of materials'
  requested.set()
  curry.reset()
  order.append('reset')

with mock.patch.object(interp, '_import_', importing):
  together(loading, resetting)
assert order == ['published', 'reset'], order
print('gate order:', order)
print('ok')
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestCompiledWitness(cytest.TestCase):
  def scenario(self, route='saved', action='reload', mode='new', gate=False, pause='gate'):
    # Both children exit before cleanup, including on Windows with mapped DLLs.
    with tempfile.TemporaryDirectory() as directory:
      prefix = CHILD + FIXTURE + '\ndirectory = %r\n' % directory
      prepared = cytest.run_in_subprocess(prefix + PREPARE, 180, address_space=2_000_000_000)
      self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
      code = prefix + '\nroute, action, mode, pause = %r\n' % ((route, action, mode, pause),) + (GATE if gate else SCENARIO)
      result = cytest.run_in_subprocess(code, 180, address_space=2_000_000_000)
      print(result.stdout, end='')
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      self.assertEqual(result.stdout.splitlines()[-1], 'ok')

  def test_receipt_saved_reload(self):
    self.scenario(pause='receipt')

  def test_receipt_saved_reload_without_source(self):
    self.scenario(route='saved_missing', pause='receipt')

  def test_receipt_plan_reload(self):
    self.scenario(route='plan', pause='receipt')

  def test_receipt_saved_reset(self):
    self.scenario(action='reset', pause='receipt')

  def test_receipt_saved_failed_reload_resets(self):
    self.scenario(action='failed_reload', pause='receipt')

  def test_receipt_plan_reset(self):
    self.scenario(route='plan', action='reset', pause='receipt')

  def test_receipt_plan_failed_reload_resets(self):
    self.scenario(route='plan', action='failed_reload', pause='receipt')

  def test_preparation_error_after_reset_is_stale_for_every_caller(self):
    # The saved-program route uses the exact entry point of its launcher.
    for route in ('saved', 'plan', 'program', 'direct', 'loadsave'):
      with self.subTest(route=route):
        self.scenario(route=route, action='reset', pause='preparation_error')

  def test_saved_reload(self):
    self.scenario()

  def test_saved_reload_without_source(self):
    self.scenario(route='saved_missing')

  def test_plan_new_reload(self):
    self.scenario(route='plan')

  def test_plan_off_reload_is_refused(self):
    self.scenario(route='plan', action='refused_reload', mode='off')

  def test_plan_off_reset(self):
    self.scenario(route='plan', action='reset', mode='off')

  def test_gate_covers_nested_import_and_publication(self):
    self.scenario(gate=True)

  def test_saved_reset(self):
    self.scenario(action='reset')

  def test_saved_failed_reload_resets(self):
    self.scenario(action='failed_reload')

  def test_plan_reset(self):
    self.scenario(route='plan', action='reset')

  def test_plan_failed_reload_resets(self):
    self.scenario(route='plan', action='failed_reload')


class TestWitnessRetry(cytest.TestCase):
  def test_dependency_retry_is_bounded_and_names_the_cause(self):
    import curry
    from curry.backends.cxx import loader, toolchain
    from types import SimpleNamespace
    interp = SimpleNamespace(_session=object(), modules={})
    def changed(*args):
      # An absent captured module must be refused before any native open.
      return loader._open_module(interp, 'Reader336.so', 'Reader336',
          False, False, None, False, interp._session,
          {'Dep336': (None, None, None, None)})
    with mock.patch.object(toolchain.Cpp2So, 'product_snapshot', return_value=1), \
         mock.patch.object(loader, '_load_module_once', side_effect=changed) as attempted:
      with self.assertRaisesRegex(curry.LoadError,
          "dependencies changed repeatedly: module 'Dep336' changed before compiled attachment"):
        loader.load_module(interp, 'Reader336.so')
      self.assertEqual(attempted.call_count, 3)
