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
old_symbols = getHandle(module).symbols
expected = {name: old_symbols[name].info.tag for name in ('Red', 'Blue')}
paused, changed = threading.Event(), threading.Event()
reader = threading.local()
real_symbols = Handle.symbols.fget
real_resolver = image.Resolver
resolvers = []

class Symbols(dict):
  def items(self):
    # Both implementations have copied the registry and obtained this
    # generation's symbols. Stop before they consume the first symbol.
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
  if getattr(reader, 'active', False):
    resolvers.append(result)
  return result

def replace():
  assert paused.wait(60), 'resolver did not reach the copied symbols'
  try:
    if change == 'reset':
      curry.reset(interpret='all', jit='off')
      assert 'Reader317' not in interp.modules
    else:
      curry.reload(module, text='module Reader317 where\ndata Color = Blue | Red\n')
      assert interp.modules['Reader317'] is module
      assert getHandle(module).symbols['Red'].info.tag != expected['Red']
  finally:
    changed.set()

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'ImageReader317.curry')
  source.write_text('module ImageReader317 where\nvalue = True\n', encoding='ascii')
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  def build():
    reader.active = True
    try:
      path, header = image.ensure(interp, icyfile)
      assert image.read(path) == header
      assert len(resolvers) == 1
      actual = {name: resolvers[0].tags['Reader317.' + name] for name in expected}
      assert actual == expected, ('mixed constructor generations', actual, expected)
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

  def test_reload_after_registry_copy(self):
    self.check_registry_change('reload')


if __name__ == '__main__':
  unittest.main()
