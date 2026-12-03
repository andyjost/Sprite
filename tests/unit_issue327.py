'''Issue #327: reload discards eager work before module publication.'''
import cytest # from ./lib; must be first
import unittest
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
      pending = [(ticket, name) for ticket, name in llvmjit._jit.pending
          if name.startswith('Reader323.')]
      assert len(pending) == 2 and all(ticket.valid for ticket, _ in pending)
      pause()
      assert not any(ticket.valid for ticket, _ in pending)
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


class TestIssue327(cytest.TestCase):
  @classmethod
  def setUpClass(cls):
    from curry.backends.cxx import llvmjit
    if not llvmjit.available():
      raise unittest.SkipTest('the JIT is unavailable in this installation')

  def setUp(self):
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

  @unittest.expectedFailure # #327: reload drops the two queued eager functions.
  def test_dependency_reload_drops_eager_work(self):
    self.assertEqual(self.states[False, 'after_binding'],
        self.states[False, 'after_publication'])

  @unittest.expectedFailure # #327: invalidation also covers unrelated modules.
  def test_unrelated_reload_drops_eager_work(self):
    self.assertEqual(self.states[True, 'after_binding'],
        self.states[True, 'after_publication'])


if __name__ == '__main__':
  unittest.main()
