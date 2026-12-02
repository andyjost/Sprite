'''Issue #324: reset between the importer's parent package transactions.'''
import cytest # from ./lib; must be first
import unittest
import unit_free_threading as concurrency


class TestIssue324(cytest.TestCase):
  child = concurrency.TestFreeThreading.child

  def test_reset_between_parent_packages(self):
    self.child(r'''
from curry.exceptions import StaleError
importer = importlib.import_module('curry.interpreter.import_')
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, reset_done = threading.Event(), threading.Event()
reader = threading.local()
metadata = importer.native_metadata
loadcurry = curry.toolchain.loadcurry

def loaded(*args, **kwds):
  result = loadcurry(*args, **kwds)
  if result.fullname == 'Parents324.Middle.Leaf':
    assert result._attached_image, 'the image must be prepared before the pause'
    reader.image_ready = True
  return result

def metadata_hook(function):
  transaction = metadata(function)
  def call(*args, **kwds):
    result = transaction(*args, **kwds)
    if function.__name__ == '_finish_package' \
        and args[0].fullname == 'Parents324' and not paused.is_set():
      # Pause after the native call returns: reset needs the same heap gate.
      # The image writer must have finished before this importer transaction.
      assert getattr(reader, 'image_ready', False)
      assert 'Parents324' in interp.modules
      assert 'Parents324.Middle' not in interp.modules
      paused.set()
      assert reset_done.wait(60), 'reset did not finish between parent packages'
    return result
  return call

with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = pathlib.Path(directory)
  parent = root / 'Parents324' / 'Middle'
  parent.mkdir(parents=True)
  source = parent / 'Leaf.curry'
  source.write_text('module Parents324.Middle.Leaf where\nvalue = True\n', encoding='ascii')
  # Prepare the image with a public import, then remove its runtime packages.
  # The second public import reaches the IModule loop with a current image.
  curry.import_(source)
  curry.reset(interpret='all', jit='off')
  session = interp._session
  assert not any(name.startswith('Parents324') for name in interp.modules)

  def read():
    try:
      curry.import_(source)
    except StaleError as error:
      assert str(error) == 'the interpreter was reset during an import; import again'
    else:
      raise AssertionError('the old import did not reject the reset session')

  def reset():
    assert paused.wait(60), 'importer did not finish its first parent package'
    try:
      curry.reset(interpret='all', jit='off')
      assert interp._session is not session
      assert not any(name.startswith('Parents324') for name in interp.modules)
    finally:
      reset_done.set()

  with mock.patch.object(importer, 'native_metadata', metadata_hook), \
       mock.patch.object(curry.toolchain, 'loadcurry', loaded):
    together(read, reset)
  assert paused.is_set() and reset_done.is_set()
  assert not any(name.startswith('Parents324') for name in interp.modules)
print('ok')
''')

  def test_reset_between_dotted_name_packages(self):
    self.dotted_name_reset('Namespaces324.Middle.Leaf')

  def test_reset_between_terminal_namespace_packages(self):
    self.dotted_name_reset('Namespaces324.Middle')

  def dotted_name_reset(self, name):
    self.child('name = %r\n' % name + r'''
from curry.exceptions import StaleError
from curry.objects import CurryPackage
importer = importlib.import_module('curry.interpreter.import_')
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, reset_done = threading.Event(), threading.Event()
reader = threading.local()
metadata = importer.native_metadata

def metadata_hook(function):
  transaction = metadata(function)
  def call(*args, **kwds):
    result = transaction(*args, **kwds)
    if function.__name__ == '_finish_package' \
        and args[0].fullname == 'Namespaces324' \
        and getattr(reader, 'active', False) and not paused.is_set():
      # Wait outside the native gate so the other thread can reset.
      assert isinstance(interp.modules['Namespaces324'], CurryPackage)
      assert 'Namespaces324.Middle' not in interp.modules
      paused.set()
      assert reset_done.wait(60), 'reset did not finish between namespace packages'
    return result
  return call

with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  parent = pathlib.Path(directory) / 'Namespaces324' / 'Middle'
  parent.mkdir(parents=True)
  source = parent / 'Leaf.curry'
  source.write_text('module Namespaces324.Middle.Leaf where\nvalue = True\n', encoding='ascii')
  session = interp._session
  assert not any(key.startswith('Namespaces324') for key in interp.modules)

  def read():
    reader.active = True
    try:
      curry.import_(name, path=[directory])
    except StaleError as error:
      assert str(error) == 'the interpreter was reset during an import; import again'
    else:
      raise AssertionError('the old namespace import did not reject the reset session')
    finally:
      reader.active = False

  def reset():
    assert paused.wait(60), 'importer did not finish its first namespace package'
    try:
      curry.reset(interpret='all', jit='off')
      assert interp._session is not session
      assert not any(key.startswith('Namespaces324') for key in interp.modules)
    finally:
      reset_done.set()

  with mock.patch.object(importer, 'native_metadata', metadata_hook):
    together(read, reset)
  assert paused.is_set() and reset_done.is_set()
  assert not any(key.startswith('Namespaces324') for key in interp.modules)
print('ok')
''')


if __name__ == '__main__':
  unittest.main()
