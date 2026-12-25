'''Issue #331: a private view is not a witness of the current native session.'''
import cytest # from ./lib; must be first
import json
import unittest
from curry import config
from unit_issue323 import run_scenario


PRIVATE_SCENARIO = r'''
from curry.backends.cxx import image, curryrtbindings as rt
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
prepared, reset = threading.Event(), threading.Event()
measured = {}
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  old = getHandle(dep).icurry
  old_red = rt.icurry_address(getHandle(dep).symbols['Red'].info)
  old_session = interp._session
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icy = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  current = []
  def binding():
    with interp._private_modules():
      path, header = image.ensure(interp, icy, [directory], importing=True)
      prepared.set()
      assert reset.wait(60), 'reset did not complete'
      assert interp.modules['Dep323'] is dep
      assert getHandle(dep).icurry is old
      try:
        dep.Red
      except curry.StaleError as error:
        assert 'reset' in str(error)
      else:
        raise AssertionError('old module remained usable')
      assert all(getHandle(interp.modules[name]).icurry is raw
          for name, raw in header.inputs.items())
      if renewed_receipt:
        # Exercise view/native agreement independently of the session stamp.
        header.session = interp._session
      try:
        owner, bom = image._bind(interp, path, header)
      except curry.StaleError as error:
        measured.update(rejected=True, message=str(error))
      else:
        info = next(info for _, _, info in bom.functions if info.name == 'make')
        consts = rt.icurry_bytecode(info)['consts']
        measured.update(rejected=False, bound_old=consts == [old_red],
            bound_new=consts == [rt.icurry_address(getHandle(current[0]).symbols['Red'].info)])
  def resetting():
    assert prepared.wait(60), 'private view did not prepare'
    curry.reset(interpret='all', jit='off')
    assert interp._session is not old_session
    dep_source.write_text('module Dep323 where\ndata Color = Blue | Red\n', encoding='ascii')
    current.append(curry.import_(dep_source))
    reset.set()
  together(binding, resetting)
assert prepared.is_set() and reset.is_set()
print(json.dumps(measured, sort_keys=True))
print('ok')
'''


class TestIssue331(cytest.TestCase):
  def check_private_view(self, renewed_receipt):
    lines = run_scenario(self, 'renewed_receipt = %r\n' % renewed_receipt + PRIVATE_SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    state = json.loads(lines[0])
    print(json.dumps(state, sort_keys=True))
    self.assertTrue(state['rejected'], state)

  def test_private_witness_across_reset(self):
    self.check_private_view(False)

  def test_private_view_does_not_certify_a_new_receipt(self):
    self.check_private_view(True)


BOOTSTRAP_SCENARIO = r'''
from curry.backends.generic.toolchain import ICurry2TargetSource
from curry.backends.cxx import image, curryrtbindings as rt, bytecode, materialize
from curry.interpreter.import_ import load
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
from curry.utility.locking import native_metadata
curry.reset(interpret='off', jit='off')
interp = cytest.raw.interp()
paused, approaching, changed = [threading.Event() for _ in range(3)]
measured = {}
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  old = getHandle(dep).icurry
  old_red = rt.icurry_address(getHandle(dep).symbols['Red'].info)
  old_session = interp._session
  shared = interp.modules
  bootstrap = ICurry2TargetSource._bootstrap
  generate, symbols, write = ICurry2TargetSource._generate, load.loadSymbols, image.write
  local = threading.local()
  def pause():
    waits = native._test_heap_waits()
    paused.set()
    assert approaching.wait(60), 'reset did not approach the gate'
    deadline = time.monotonic() + 60
    while native._test_heap_waits() == waits and not changed.is_set():
      if time.monotonic() >= deadline:
        raise AssertionError('reset neither completed nor waited for bootstrap')
    measured['reset_waited'] = native._test_heap_waits() > waits
    if not measured['reset_waited']:
      assert changed.is_set()

  def bootstrapping(self, file_in, path, raw, *args, **kwds):
    result = bootstrap(self, file_in, path, raw, *args, **kwds)
    if raw.fullname == 'Reader323':
      # The native gate is released now. Don't let the linker reimport
      # the old dependency in the new session during the edit and reload.
      assert changed.wait(60), 'reset and reload did not finish'
    return result
  def generating(self, file_in, path, raw, **kwds):
    if raw.fullname == 'Reader323':
      measured['preparations'] = measured.get('preparations', 0) + 1
      local.bootstrap = not paused.is_set()
    if raw.fullname == 'Reader323' and local.bootstrap:
      assert interp.modules is not shared
      assert interp.modules['Dep323'] is dep
      if phase == 'before_raw':
        pause()
    return generate(self, file_in, path, raw, **kwds)
  def loading(owner, raw, module, *args, **kwds):
    result = symbols(owner, raw, module, *args, **kwds)
    if getattr(raw, 'fullname', None) == 'Reader323' and getattr(local, 'bootstrap', False):
      measured['raw_materialized'] = True
      measured['stale_view'] = getHandle(interp.modules['Dep323']).icurry is old and \
          getattr(interp.modules['Dep323'], '.session') is not interp._session
      measured['module_current_session'] = getattr(module, '.session') is interp._session
      code = rt.icurry_bytecode(getHandle(module).symbols['make'].info)
      if code is None:
        # interpret:off installs a trap. Observe the constants its raw body
        # resolves against, without attaching bytecode or changing flags.
        observed = bytecode.compile_function(raw.functions['make'],
            materialize.Materializer(owner, module))
        code = {'consts': [rt.icurry_address(info) for info in observed.consts]}
      if code is not None:
        current = rt.Module.getall(interp._its)['Dep323'].get_infotable('Red')
        measured['bound_old'] = code['consts'] == [old_red]
        measured['bound_current'] = code['consts'] == [rt.icurry_address(current)]
    return result
  def writing(owner, raw, *args, **kwds):
    if raw.fullname == 'Reader323' and getattr(local, 'bootstrap', False) and phase == 'after_raw':
      measured['private_owner'] = getHandle(interp.modules['Reader323']).backend_handle
      pause()
    return write(owner, raw, *args, **kwds)
  def building():
    try:
      # This public compile must use the generic emitter's bootstrap.
      curry.compile(source.read_text())
    except (curry.StaleError, curry.CompileError) as exc:
      measured['error'] = type(exc).__name__ + ': ' + str(exc)
  def resetting():
    try:
      reset_and_reload()
    finally:
      changed.set()
  def reset_and_reload():
    assert paused.wait(60), 'compiled path did not enter private bootstrap'
    approaching.set()
    if phase == 'after_raw':
      def observe():
        measured['unpublished_native_visible'] = 'Reader323' not in interp.modules and \
            rt.Module.getall(interp._its).get('Reader323') is measured['private_owner']
      native_metadata(observe)()
    curry.reset(interpret='off', jit='off')
    dep_source.write_text('module Dep323 where\ndata Color = Blue | Red\n', encoding='ascii')
    try:
      curry.import_(dep_source)
    except curry.LoadError as error:
      assert "module 'Dep323'" in str(error) and 'Start a new process' in str(error)
      measured['strict_refusal'] = True
    else:
      raise AssertionError('changed compiled dependency was accepted')
    curry.reset(interpret='all', jit='off')
    curry.import_(dep_source)
    assert interp._session is not old_session
  with mock.patch.object(ICurry2TargetSource, '_bootstrap', bootstrapping), \
       mock.patch.object(ICurry2TargetSource, '_generate', generating), \
       mock.patch.object(load, 'loadSymbols', loading), \
       mock.patch.object(image, 'write', writing):
    together(building, resetting)
assert paused.is_set() and changed.is_set()
measured.pop('private_owner', None)
print(json.dumps(measured, sort_keys=True))
print('ok')
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestPrivateBootstrap(cytest.TestCase):
  def check_bootstrap(self, phase):
    lines = run_scenario(self, 'phase = %r\n' % phase + BOOTSTRAP_SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    state = json.loads(lines[0])
    print(json.dumps(state, sort_keys=True))
    return state

  def setUp(self):
    phase = 'before_raw' if self._testMethodName.endswith('before_raw_bootstrap') else 'after_raw'
    self.state = self.check_bootstrap(phase)
    self.assertTrue(self.state.get('strict_refusal'), self.state)
    self.assertTrue(self.state.get('raw_materialized') or
        self.state.get('error', '').startswith('StaleError:'), self.state)

  @cytest.posix_only('a recompiled object replaces the mapped one in this process')
  def test_reset_before_raw_bootstrap(self):
    self.assertFalse(self.state.get('stale_view', False), self.state)
    self.assertTrue(self.state.get('bound_current'), self.state)
    self.assertEqual(self.state.get('bound_old'), self.state.get('reset_waited'), self.state)

  @cytest.posix_only('a recompiled object replaces the mapped one in this process')
  def test_reset_after_raw_bootstrap(self):
    self.assertFalse(self.state.get('unpublished_native_visible', False), self.state)
    self.assertTrue(self.state.get('bound_old'), self.state)
    self.assertTrue(self.state.get('bound_current'), self.state)


PLAN_RESET_SCENARIO = r'''from curry.backends.cxx import toolchain as cxx_toolchain, curryrtbindings as rt
curry.reset(interpret='off', jit='off')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
measured = {}
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  curry.import_(dep_source)
  provenance = cxx_toolchain.Cpp2So._object_provenance
  local = threading.local()
  def reading(self, name):
    if name == 'Dep323' and getattr(local, 'building', False):
      paused.set()
      assert changed.wait(60), 'reset did not finish before provenance read'
      assert name not in interp.modules
    return provenance(self, name)
  def building():
    local.building = True
    try:
      curry.compile(source.read_text())
    except curry.StaleError as error:
      measured['error'] = str(error)
    else:
      raise AssertionError('stale compiled plan was accepted')
  def resetting():
    assert paused.wait(60), 'compiled plan did not reach provenance read'
    curry.reset(interpret='off', jit='off')
    changed.set()
  with mock.patch.object(cxx_toolchain.Cpp2So, '_object_provenance', reading):
    together(building, resetting)
  assert measured['error'] == 'the interpreter was reset during an import; import again'
  assert 'Reader323' not in interp.modules
  assert 'Reader323' not in rt.Module.getall(interp._its)
  module = curry.import_(source)
  assert rt.Module.getall(interp._its)['Reader323'] is getHandle(module).backend_handle
  assert curry.eval(module.choose(module.make)).one() is True
assert paused.is_set() and changed.is_set()
print('ok')
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestBootstrapPlanReset(cytest.TestCase):
  @cytest.posix_only('compiled object provenance is read only on POSIX')
  def test_reset_before_compiled_dependency_read(self):
    self.assertEqual(run_scenario(self, PLAN_RESET_SCENARIO), ['ok'])



PARSE_RECEIPT_SCENARIO = r'''
from curry.backends.generic import toolchain as generic
from curry.backends.cxx import image
compiler = importlib.import_module('curry.interpreter.compile')
curry.reset(interpret='off', jit='off')
interp = cytest.raw.interp()
# Load dependencies before either thread starts. Neither thread replaces an
# object already mapped into the process.
curry.import_('Prelude')
published, release, removed = [threading.Event() for _ in range(3)]
local = threading.local()
measured = {}
str2module = compiler.toolchain.str2module
compile_expression = compiler.compile_expression
handle = generic.getHandle
resolve = image.Resolver.__init__

def publishing(*args, **kwds):
  result = str2module(*args, **kwds)
  if getattr(local, 'parsing', False):
    module, raw = result
    measured['expression'] = raw.name
    assert interp.modules[raw.name] is module
    published.set()
    assert release.wait(60), 'receipt capture did not release parse'
  return result

def removing(*args, **kwds):
  result = compile_expression(*args, **kwds)
  if getattr(local, 'parsing', False):
    assert measured['expression'] not in interp.modules
    removed.set()
  return result

def pause():
  assert measured['expression'] in interp.modules
  release.set()
  assert removed.wait(60), 'parse did not remove its expression module'
  measured['ordered'] = True

def capturing(module):
  result = handle(module)
  if getattr(local, 'building', False):
    local.captured = True
  if (phase == 'during_capture' and getattr(local, 'building', False)
      and not release.is_set()):
    # In the checkpoint this is inside the live-dictionary comprehension.
    # The corrected capture reads descriptors from its dictionary snapshot.
    pause()
  return result

def resolving(self, owner, raw):
  if (phase == 'between_captures' and getattr(local, 'captured', False)
      and raw.fullname == 'Receipt331' and not release.is_set()):
    pause()
  return resolve(self, owner, raw)

def parsing():
  local.parsing = True
  expression = curry.parse('True')
  assert curry.eval(expression).one() is True

def building():
  assert published.wait(60), 'parse did not publish its expression module'
  local.building = True
  try:
    module = curry.compile('module Receipt331 where\n'
        'answer :: Bool\nanswer = True\n')
    assert curry.eval(module.answer).one() is True
  except Exception as error:
    measured['error'] = type(error).__name__ + ': ' + str(error)
  finally:
    release.set()

with mock.patch.object(compiler.toolchain, 'str2module', publishing), \
     mock.patch.object(compiler, 'compile_expression', removing), \
     mock.patch.object(generic, 'getHandle', capturing), \
     mock.patch.object(image.Resolver, '__init__', resolving):
  together(building, parsing)
assert published.is_set() and removed.is_set()
print(json.dumps(measured, sort_keys=True))
print('ok')
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestBootstrapParseReceipt(cytest.TestCase):
  def check_parse(self, phase):
    lines = run_scenario(self, 'phase = %r\n' % phase + PARSE_RECEIPT_SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    state = json.loads(lines[0])
    print(json.dumps(state, sort_keys=True))
    self.assertTrue(state.get('ordered'), state)
    self.assertNotIn('error', state)

  def test_parse_removes_module_during_capture(self):
    self.check_parse('during_capture')

  def test_parse_removes_module_between_captures(self):
    self.check_parse('between_captures')


if __name__ == '__main__':
  unittest.main()
