'''Issue #317: image constructor tags belong to the copied symbols.'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


class TestIssue317(cytest.TestCase):
  def check_registry_change(self, change):
    code = r'''
from curry.backends.cxx import image
from curry.objects.handle import Handle
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
module = curry.compile('module Reader317 where\ndata Color = Red | Blue\n')
old_input = getHandle(module).icurry
old_symbols = getHandle(module).symbols
expected = {name: old_symbols[name].info.tag for name in ('Red', 'Blue')}
paused, changed = threading.Event(), threading.Event()
reader = threading.local()
real_symbols = Handle.symbols.fget
real_resolver = image.Resolver
resolvers = []

class Symbols(dict):
  def items(self):
    # Stop after capturing the dependency, before consuming its symbols.
    paused.set()
    assert changed.wait(60), 'registry writer did not finish'
    return super().items()

def symbols(handle):
  result = real_symbols(handle)
  if handle.obj is module and getattr(reader, 'active', False) and not paused.is_set():
    assert result is old_symbols
    return Symbols(result)
  return result

def resolver(*args, **kwds):
  result = real_resolver(*args, **kwds)
  # A retry after reset cannot stand in for the interrupted generation.
  if getattr(reader, 'active', False) and result.inputs.get('Reader317') is old_input:
    resolvers.append(result)
  return result

def replace():
  assert paused.wait(60), 'resolver did not reach the copied symbols'
  try:
    if change == 'reset':
      curry.reset(interpret='all', jit='off')
      assert 'Reader317' not in interp.modules
  finally:
    changed.set()

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'ImageReader317.curry')
  source.write_text('module ImageReader317 where\nimport Reader317\n'
      'value Red = True\nvalue Blue = False\n', encoding='ascii')
  # ensure can re-import Reader317 from its source after the reset.
  search = [directory, os.path.dirname(module.__file__)]
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), search, is_sourcefile=True)
  def build():
    reader.active = True
    try:
      path, header = image.ensure(interp, icyfile, search)
      assert image.read(path) == header
      assert len(resolvers) == 1
      actual = {name: resolvers[0].tags['Reader317.' + name] for name in expected}
      assert actual == expected, ('mixed constructor generations', actual, expected)
      for name in expected:
        assert resolvers[0].symbol('Reader317.' + name) == ('R', 'Reader317', name)
    finally:
      reader.active = False
  with mock.patch.object(Handle, 'symbols', property(symbols)), \
       mock.patch.object(image, 'Resolver', resolver):
    together(build, replace)
assert paused.is_set() and changed.is_set()
print('ok')
'''
    proc = cytest.run_in_subprocess(
        CHILD + 'change = %r\n' % change + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_reset_after_registry_copy(self):
    self.check_registry_change('reset')



if __name__ == '__main__':
  unittest.main()
