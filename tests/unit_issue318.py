'''Issue #318: image readers reject a missing or replaced generation.'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


class TestIssue318(cytest.TestCase):
  def check_registry_change(self, operation, change):
    code = r'''
from curry.backends.cxx import image
from curry.toolchain import _findcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
reader = threading.local()
real_generation = _findcurry.generation_for_source
real_ensure = image.ensure
rebuilt = threading.Event()

def generation(*args, **kwds):
  result = real_generation(*args, **kwds)
  if getattr(reader, 'active', False) and result is original_generation:
    reader.active = False
    paused.set()
    assert changed.wait(60), 'registry writer did not finish'
  return result

def ensure(*args, **kwds):
  if getattr(reader, 'loading', False):
    rebuilt.set()
  return real_ensure(*args, **kwds)

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'Reader318.curry')
  source.write_text('module Reader318 where\nvalue = True\n', encoding='ascii')
  module = curry.import_(source)
  original = getHandle(module).icurry
  original_generation = original._loaded_generation
  icyfile = curry.toolchain.icurryfilename(str(source))
  def read():
    reader.active = True
    reader.loading = True
    try:
      result = getattr(image, operation)(interp, icyfile)
      if operation == 'current':
        assert result is None, 'current accepted a different loaded generation'
      else:
        assert rebuilt.is_set(), 'load accepted a different loaded generation'
        assert result is not original
        assert result.fullname == 'Reader318'
        assert image.read(result._attached_image)['name'] == 'Reader318'
    finally:
      reader.active = False
      reader.loading = False
  def replace():
    assert paused.wait(60), 'reader did not find the loaded generation'
    try:
      if change == 'reset':
        curry.reset(interpret='all', jit='off')
        assert 'Reader318' not in interp.modules
      else:
        curry.reload(module, text='module Reader318 where\nvalue = False\n')
        assert interp.modules['Reader318'] is module
        assert getHandle(module).icurry._loaded_generation is not original_generation
    finally:
      changed.set()
  with mock.patch.object(_findcurry, 'generation_for_source', generation), \
       mock.patch.object(image, 'ensure', ensure):
    together(read, replace)
assert paused.is_set() and changed.is_set()
print('ok')
'''
    proc = cytest.run_in_subprocess(CHILD + 'operation = %r\nchange = %r\n' % (
        operation, change) + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_current_during_reset(self):
    self.check_registry_change('current', 'reset')

  def test_load_during_reset(self):
    self.check_registry_change('load', 'reset')

  def test_current_during_reload(self):
    self.check_registry_change('current', 'reload')

  def test_load_during_reload(self):
    self.check_registry_change('load', 'reload')


if __name__ == '__main__':
  unittest.main()
