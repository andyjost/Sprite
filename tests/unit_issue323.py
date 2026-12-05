'''Issue #323: attachment must use the captured dependency generations.'''
import cytest # from ./lib; must be first
import os
import unittest
from unit_free_threading import CHILD


FIXTURE = r'''
def sources323(root):
  dep_source = root / 'Dep323.curry'
  dep_source.write_text('module Dep323 where\ndata Color = Red | Blue\n', encoding='ascii')
  source = root / 'Reader323.curry'
  source.write_text('module Reader323 where\nimport Dep323\n'
      'choose :: Color -> Bool\nchoose Red = True\nchoose Blue = False\n'
      'make :: Color\nmake = Red\n', encoding='ascii')
  return dep_source, source
'''


SCENARIO = r'''
from curry.backends.cxx import image, curryrtbindings as rt
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
from curry.interpreter import session
from curry.utility import locking
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
attach = image.attach
native_load = rt.load_image
replace_module = session._replace_module
metadata_call = native._metadata_call
metadata_decorator = locking.native_metadata
ready = threading.Event()
local = threading.local()
def metadata(action):
  def held():
    depth = getattr(local, 'depth', 0)
    local.depth = depth + 1
    try:
      return action()
    finally:
      local.depth = depth
  return metadata_call(held)
entered, started, bound = threading.Event(), threading.Event(), threading.Event()
order = []
attempts = []
requests = [threading.Event() for _ in range(image._MAX_IMAGE_ATTEMPTS)]
replies = [threading.Event() for _ in range(image._MAX_IMAGE_ATTEMPTS)]

with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  if route in ('indirect_build', 'indirect_reuse'):
    mid_source = root / 'Mid323.curry'
    mid_source.write_text('module Mid323 (answer) where\nimport Dep323\n'
        'answer :: Bool -> Bool\nanswer True = choose make\nanswer False = answer True\n'
        'choose :: Color -> Bool\nchoose Red = True\nchoose Blue = False\n'
        'make :: Color\nmake = Red\n', encoding='ascii')
    source.write_text('module Reader323 where\nimport Mid323\n'
        'answer :: Bool\nanswer = Mid323.answer True\n', encoding='ascii')
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  old = getHandle(dep).icurry
  old_red = rt.icurry_address(getHandle(dep).symbols['Red'].info)
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  if route in ('current', 'reuse', 'indirect_reuse', 'after_binding', 'after_publication', 'inside_gate'):
    image.ensure(interp, icyfile, [directory], importing=True)
  productdir = pathlib.Path(icyfile).parent

  def pause():
    if not paused.is_set():
      paused.set()
      assert changed.wait(60), 'dependency reload did not finish'

  def attaching(owner, filename, path, header):
    if header['name'] != 'Reader323':
      return attach(owner, filename, path, header)
    if route in ('indirect_build', 'indirect_reuse'):
      assert 'Dep323' not in header['imports'], header['imports']
      assert 'Dep323' in header.inputs
    if route == 'exhausted':
      index = len(attempts)
      attempts.append(header)
      requests[index].set()
      assert replies[index].wait(60), 'reload did not finish'
    elif route in ('inside_gate', 'after_binding'):
      if not bound.is_set():
        assert ready.wait(60), 'replacement did not finish preflight'
      result = attach(owner, filename, path, header)
      return result
    else:
      pause()
    return attach(owner, filename, path, header)

  def loading(owner, path, header, **kwds):
    if (json.loads(header)['name'] == 'Reader323'
        and route in ('inside_gate', 'after_binding') and not bound.is_set()):
      # This hook is after the witness check and before native binding.
      order.append('check')
      waits = native._test_heap_waits()
      entered.set()
      assert started.wait(60), 'replacement did not approach the gate'
      deadline = time.monotonic() + 60
      while native._test_heap_waits() == waits and not changed.is_set():
        if time.monotonic() >= deadline:
          raise AssertionError('replacement did not wait for the metadata gate')
        # Poll the native counter; the deadline only guards a hang.
      assert native._test_heap_waits() > waits, 'replacement did not wait for the metadata gate'
      assert not changed.is_set(), 'replacement completed before binding'
      assert getattr(local, 'depth', 0), 'binding does not hold the metadata gate'
      result = native_load(owner, path, header, **kwds)
      order.append('binding')
      bound.set()
      return result
    return native_load(owner, path, header, **kwds)

  def replacement_gate(action):
    wrapped = metadata_decorator(action)
    if action is not replacing or route not in ('inside_gate', 'after_binding'):
      return wrapped
    def acquiring(*args, **kwds):
      # session.reload calls this only after preflight and its initial wait.
      ready.set()
      assert entered.wait(60), 'consumer did not reach binding'
      started.set()
      return wrapped(*args, **kwds)
    return acquiring

  def replacing(*args, **kwds):
    if route in ('inside_gate', 'after_binding'):
      assert bound.is_set(), 'replacement entered before binding'
      order.append('replacement')
    return replace_module(*args, **kwds)

  def build():
    if route in ('load', 'reuse', 'indirect_build', 'indirect_reuse', 'exhausted'):
      try:
        raw = image.load(interp, icyfile, [directory])
        module = interp._import_(raw, currypath=[directory])
      except curry.CompileError as exc:
        assert route == 'exhausted', str(exc)
        assert 'Dep323' in str(exc), str(exc)
        assert len(attempts) == image._MAX_IMAGE_ATTEMPTS
        assert 'Reader323' not in interp.modules
        return
      assert route != 'exhausted', 'load accepted a changed dependency'
    else:
      module = curry.import_(source)
    if route in ('inside_gate', 'after_binding'):
      assert changed.wait(60), 'replacement did not finish after publication'
    if route == 'after_publication':
      pause()
    if route in ('indirect_build', 'indirect_reuse'):
      # The stale Mid is an already loaded importer (#326). This test pins
      # rejection of the first witness, not the meaning of that old code.
      assert paused.is_set() and changed.is_set()
      assert getHandle(module).icurry._image_inputs['Dep323'] is getHandle(dep).icurry
      return
    value = curry.eval(module.choose(module.make)).one()
    assert value is True, ('choose make', value, route)
    if route in ('after_binding', 'after_publication', 'inside_gate'):
      assert module is initial_module[0], 'reload changed the module object'
      raw = getHandle(module).icurry
      recorded = dict(raw._loaded_generation.imports)['Dep323']
      assert raw is not initial_raw[0]
      assert recorded is getHandle(dep).icurry._loaded_generation
      assert sorted(publications) == ['Dep323', 'Reader323'], publications
      assert curry.eval(module.choose(dep.Red)).one() is True
      if route == 'inside_gate':
        assert order[:2] == ['check', 'binding'], order
        assert all(item == 'replacement' for item in order[2:]), order
      else:
        print(json.dumps(dict(initial=initial_state[0],
            current=describe(module, getHandle(dep).icurry)), sort_keys=True))

  def replace():
    if route == 'exhausted':
      for index in range(image._MAX_IMAGE_ATTEMPTS):
        assert requests[index].wait(60), 'load did not retry'
        try:
          constructors = 'Blue | Red' if index % 2 == 0 else 'Red | Blue'
          curry.reload(dep, text='module Dep323 where\ndata Color = ' + constructors + '\n')
        finally:
          replies[index].set()
      return
    if route not in ('inside_gate', 'after_binding'):
      assert paused.wait(60), 'consumer did not reach attachment'
    try:
      curry.reload(dep, text='module Dep323 where\ndata Color = Blue | Red\n')
      assert getHandle(dep).icurry is not old
    finally:
      changed.set()

  # Record the first complete attachment while its publication still holds
  # the gate. Reload can then replace it without erasing #323's witness.
  from curry.interpreter.import_ import _ImportTransaction
  initial_module, initial_raw, initial_state, publications = [], [], [], []
  transaction_publish = _ImportTransaction.publish
  publish_replacement = session._publish_replacement
  def describe(module, dependency):
    import hashlib
    raw = getHandle(module).icurry
    gen = raw._loaded_generation
    recorded = dict(gen.imports)['Dep323']
    assert recorded is dependency._loaded_generation
    assert image.read(gen.image)['imports']['Dep323'] == image.generation_digest(recorded)
    make = rt.icurry_bytecode(raw.functions['make'].metadata['cxx.material'])
    choose = rt.icurry_bytecode(raw.functions['choose'].metadata['cxx.material'])
    # Constants are compared with the current named Red below, independent
    # of pointer addresses or constructor ordering in the two processes.
    named_red = rt.icurry_address(getHandle(dep).symbols['Red'].info)
    return dict(current_dependency=recorded is dependency._loaded_generation,
        make_red=make['consts'] == [named_red],
        make_code=make['code'], choose_code=choose['code'],
        imports=list(raw.imports), aliases=dict(raw.aliases),
        metadata=str(raw.metadata).replace(
            raw.metadata.get('all.tmpd', '<no temporary directory>'), '<temporary>'),
        symbols=sorted(getHandle(module).symbols),
        types=sorted(getHandle(module).types),
        classes=sorted(getattr(module, '.info')._classes),
        source_stamp=getHandle(module).source_mtime == source.stat().st_mtime_ns,
        texts={k: hashlib.sha256(v).hexdigest() for k, v in gen.texts.items()},
        dep_texts={k: hashlib.sha256(v).hexdigest() for k, v in recorded.texts.items()},
        image=gen.product_digest('image'),
        work_valid=all(rt.icurry_work(f.metadata['cxx.material']).valid
            for f in raw.functions.values()))
  def publishing(transaction, mapping, key, value):
    if (key == 'Reader323' and transaction.enclosing is None and not initial_module
        and route in ('inside_gate', 'after_binding', 'after_publication')):
      initial_module.append(value)
      initial_raw.append(getHandle(value).icurry)
      initial_state.append(describe(value, old))
      assert initial_state[0]['make_red']
    return transaction_publish(transaction, mapping, key, value)
  def replacing_one(owner, module, *args, **kwds):
    result = publish_replacement(owner, module, *args, **kwds)
    publications.append(module.__name__)
    return result

  original_mode = productdir.stat().st_mode & 0o7777
  try:
    if route == 'readonly':
      # Verify the OS refuses writes; restore even if this probe fails.
      productdir.chmod(0o555)
      try:
        (productdir / 'permission-probe').write_text('', encoding='ascii')
      except PermissionError:
        pass
      else:
        raise AssertionError('product directory is writable')
      assert not image.writable(icyfile)
    with contextlib.ExitStack() as stack:
      if route != 'after_publication':
        stack.enter_context(mock.patch.object(image, 'attach', attaching))
      stack.enter_context(mock.patch.object(native, '_metadata_call', metadata))
      stack.enter_context(mock.patch.object(rt, 'load_image', loading))
      stack.enter_context(mock.patch.object(session, '_replace_module', replacing))
      stack.enter_context(mock.patch.object(locking, 'native_metadata', replacement_gate))
      stack.enter_context(mock.patch.object(_ImportTransaction, 'publish', publishing))
      stack.enter_context(mock.patch.object(session, '_publish_replacement', replacing_one))
      together(build, replace)
  finally:
    if route == 'readonly':
      productdir.chmod(original_mode)
if route in ('inside_gate', 'after_binding'):
  assert ready.is_set() and entered.is_set() and started.is_set() and bound.is_set() and changed.is_set()
elif route == 'exhausted':
  assert all(event.is_set() for event in requests + replies)
else:
  assert paused.is_set() and changed.is_set()
print('ok')
'''


def run_scenario(test, code):
  proc = cytest.run_in_subprocess(CHILD + FIXTURE + code,
      180, address_space=2 << 30)
  test.assertEqual(proc.returncode, 0, proc.stderr)
  return proc.stdout.splitlines()


AUDIT_SCENARIO = r'''
from curry.backends.cxx import image
from curry.toolchain import _findcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  path, header = image.ensure(interp, icyfile, [directory], importing=True)
  if route == 'header_copies':
    copies = [dict(header), dict(header, name=header['name']),
        json.loads(json.dumps(header))]
    for copied in copies:
      with mock.patch.object(image, '_bind', side_effect=AssertionError('bound unchecked header')), \
           mock.patch.object(image, 'ensure', return_value=(path, copied)):
        try:
          image.load(interp, icyfile, [directory])
        except curry.CompileError as exc:
          assert 'Reader323' in str(exc) and 'witness' in str(exc), str(exc)
        else:
          raise AssertionError('accepted a lost witness')
    # Explicit standalone callers are warned and checked anew, not trusted
    # as a preparation receipt. This includes the heap-edge test helper.
    with mock.patch.object(image.logger, 'warning') as warned:
      raw = image.attach(interp, str(source), path, dict(header))
    assert warned.call_count == 1
    assert raw._image_inputs['Dep323'] is getHandle(dep).icurry
    module = interp._import_(raw)
    assert curry.eval(module.choose(module.make)).one() is True
  elif route == 'generation_without_witness':
    module = curry.import_(source)
    raw = getHandle(module).icurry
    generation = raw._loaded_generation
    assert generation.image is not None
    del raw._image_inputs
    with mock.patch.object(image, '_witness', wraps=image._witness) as walked:
      retained_path, retained = image.ensure(interp, icyfile, [directory], importing=True)
    assert walked.call_count == 1
    assert retained_path == generation.image
    assert retained.inputs['Dep323'] is getHandle(dep).icurry
    assert image.attach(interp, str(source), retained_path, retained).fullname == 'Reader323'
    curry.reload(dep, text='module Dep323 where\ndata Color = Blue | Red\n')
    current = getHandle(module).icurry
    path, fresh = image.ensure(interp, icyfile, [directory], importing=True)
    assert fresh.inputs['Dep323'] is getHandle(dep).icurry
    assert current is not raw
    from curry.backends.cxx import curryrtbindings as rt
    from curry.utility.locking import native_metadata
    with mock.patch.object(rt, 'load_image', wraps=rt.load_image) as binding:
      try:
        native_metadata(image._bind)(interp, retained_path, retained)
      except curry.CompileError as exc:
        assert 'Dep323' in str(exc), str(exc)
      else:
        raise AssertionError('accepted a retained receipt of the old dependency')
    assert binding.call_count == 0
    assert getHandle(module).icurry is current
    assert curry.eval(module.choose(dep.Red)).one() is True
  elif route == 'witness_without_generation':
    module = curry.import_(source)
    raw = getHandle(module).icurry
    from curry import icurry
    # An in-memory declaration has no products or captured generation.
    memory = icurry.IModule('Dep323', [], [], [])
    assert not hasattr(memory, '_loaded_generation')
    raw._image_inputs = dict(raw._image_inputs, Dep323=memory)
    assert _findcurry.loaded_generation('Dep323', interp) is not None
    _findcurry.capture_generation(module, interp)
    assert dict(raw._loaded_generation.imports)['Dep323'] is None
  else:
    raise AssertionError(route)
print('ok')
'''


class TestIssue323(cytest.TestCase):
  def check_reload(self, route):
    lines = run_scenario(self, 'route = %r\n' % route + SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    if route in ('after_binding', 'after_publication'):
      return lines[:-1]
    self.assertEqual(lines, ['ok'])

  def test_loader_after_build(self):
    self.check_reload('load')

  @cytest.posix_only('read-only product directories need POSIX permissions')
  @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0,
      'a privileged process can write through directory permissions')
  def test_public_import_readonly(self):
    self.check_reload('readonly')

  def test_public_import_current_image(self):
    self.check_reload('current')

  def test_loader_reused_image(self):
    self.check_reload('reuse')

  def test_reload_inside_attachment_gate(self):
    self.check_reload('inside_gate')

  def test_reload_after_binding_matches_published(self):
    self.assertEqual(self.check_reload('after_binding'),
        self.check_reload('after_publication'))

  def test_indirect_reload_after_build(self):
    self.check_reload('indirect_build')

  def test_indirect_reload_after_reuse(self):
    self.check_reload('indirect_reuse')

  def test_exhausted_attachment_loop(self):
    self.check_reload('exhausted')

  def test_header_copies_lose_witness_loudly(self):
    self.assertEqual(run_scenario(self, "route = 'header_copies'\n" + AUDIT_SCENARIO), ['ok'])

  def test_generation_image_without_retained_witness(self):
    self.assertEqual(run_scenario(self,
        "route = 'generation_without_witness'\n" + AUDIT_SCENARIO), ['ok'])

  def test_witness_without_generation_records_none(self):
    self.assertEqual(run_scenario(self,
        "route = 'witness_without_generation'\n" + AUDIT_SCENARIO), ['ok'])


if __name__ == '__main__':
  unittest.main()
