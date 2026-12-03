'''Issue #328: competing unpublished attachments retain the first code.'''
import cytest # from ./lib; must be first
import json
import unittest
from unit_issue323 import run_scenario


COMPETING_SCENARIO = r'''
from curry.backends.cxx import image, curryrtbindings as rt
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
prepared, first_bound, reloaded, published = [threading.Event() for _ in range(4)]
local = threading.local()
attach = image.attach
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
      assert first_bound.is_set() and not published.is_set()
    attempts.append(who)
    try:
      raw = attach(owner, filename, path, header)
    except image._AttachmentChanged:
      rejected.append(who)
      raise
    attached.append(who)
    if who == 'A':
      assert 'Reader323' not in interp.modules
      first_bound.set()
      assert published.wait(60), 'C did not publish'
    else:
      assert 'Reader323' not in interp.modules
    return raw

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
    assert first_bound.wait(60), 'A did not attach'
    assert prepared.is_set() == early
    curry.reload(dep, text='module Dep323 where\ndata Color = Blue | Red\n')
    assert getHandle(dep).icurry is not old
    reloaded.set()

  with mock.patch.object(image, 'attach', attaching):
    together(lambda: importing('A'), replacing, lambda: importing('C'))
  assert results['A'] is results['C'] is interp.modules['Reader323']
  assert all(event.is_set() for event in (prepared, first_bound, reloaded, published))
  assert attached == ['A', 'C'], attached
  assert attempts == (['A', 'C', 'C'] if early else ['A', 'C']), attempts
  assert rejected == (['C'] if early else []), rejected
  measured.update(attempts=attempts, attachments=attached, rejected=rejected,
      events_complete=True, same_module=True)
  print(json.dumps(measured, sort_keys=True))
print('ok')
'''


class TestIssue328(cytest.TestCase):
  def setUp(self):
    # Fixture errors must not be swallowed by expectedFailure.
    early = self._testMethodName == 'test_second_import_prepared_before_reload'
    lines = run_scenario(self, 'early = %r\n' % early + COMPETING_SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    self.state = json.loads(lines[0])
    self.assertEqual(self.state['publisher'], 'C')
    self.assertEqual(self.state['attachments'], ['A', 'C'])
    self.assertTrue(self.state['events_complete'])
    self.assertTrue(self.state['same_module'])
    print(json.dumps(self.state, sort_keys=True))

  def check_provenance(self):
    # Compare both properties together so both measured failures are visible.
    self.assertEqual((self.state['generations_match'], self.state['value_matches_record']),
        (True, True), self.state)

  @unittest.expectedFailure # #328: C records new inputs for A's retained code.
  def test_second_import_prepared_before_reload(self):
    self.check_provenance()

  @unittest.expectedFailure # #328 also occurs when C starts after the reload.
  def test_second_import_starts_after_reload(self):
    self.check_provenance()


if __name__ == '__main__':
  unittest.main()
