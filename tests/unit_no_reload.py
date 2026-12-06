'''A module name has one content until the interpreter is reset.'''
import cytest # from ./lib; must be first
import curry
from curry import config
from pathlib import Path
import os, tempfile, unittest
from unittest import mock


REMEDY = 'changed since it was loaded; reset the interpreter and import again'


def write(source, text):
  before = source.stat().st_mtime_ns if source.exists() else None
  source.write_text(text, encoding='ascii')
  stat = source.stat()
  if before is not None and stat.st_mtime_ns <= before:
    os.utime(source, ns=(stat.st_atime_ns, before + 1))


class TestNoReload(cytest.TestCase):
  def test_no_reload(self):
    with self.assertRaises(AttributeError):
      curry.reload
    self.assertNotIn('reload', curry.__all__)

  def test_file_edit_loop(self):
    # No compiler or LLVM is required, even in an interpret:off CI shard.
    curry.reset(interpret='all', jit='off')
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'EditSession.curry'
      write(source, 'module EditSession where\ndata Box = Box Int\nf :: Box\nf = Box 1\n')
      module = curry.import_(source)
      term = module.f
      value = curry.eval(term).one()
      write(source, 'module EditSession where\ndata Box = Box Int\nf :: Box\nf = Box 2\n')
      curry.reset()
      current = curry.import_(source)
      self.assertEqual(curry.eval(current.f).one().args, (2,))
      for read in (lambda: module.f, lambda: curry.eval(term).one(),
                   lambda: curry.eval(value).one()):
        with self.assertRaisesRegex(curry.StaleError, 'reset'):
          read()

  def test_text_edit_loop(self):
    curry.reset(interpret='all', jit='off')
    first = curry.compile('f :: Int\nf = 1', name='TextSession')
    with self.assertRaises(curry.ModuleExistsError) as caught:
      curry.compile('f :: Int\nf = 2', name='TextSession')
    self.assertEqual(str(caught.exception),
        "module 'TextSession' is loaded; call curry.reset() and compile again, or omit name= and the module header for a fresh module")
    header = 'module TextHeader where\nf :: Int\nf = 1\n'
    curry.compile(header)
    with self.assertRaises(curry.ModuleExistsError) as named_by_header:
      curry.compile(header)
    self.assertEqual(str(named_by_header.exception),
        "module 'TextHeader' is loaded; call curry.reset() and compile again, or omit name= and the module header for a fresh module")
    self.assertEqual(curry.eval(first.f).one(), 1)
    curry.reset()
    current = curry.compile('f :: Int\nf = 2', name='TextSession')
    self.assertEqual(curry.eval(current.f).one(), 2)
    first = curry.compile('f :: Int\nf = 3')
    second = curry.compile('f :: Int\nf = 4')
    self.assertNotEqual(first.__name__, second.__name__)
    self.assertEqual([curry.eval(m.f).one() for m in (first, second)], [3, 4])

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_changed_product_message(self):
    # A child releases mapped DLLs before the parent's directory cleanup.
    # Mock the changed digest rather than replacing a mapped file on Windows.
    with tempfile.TemporaryDirectory() as directory:
      child = cytest.run_in_subprocess("directory = %r\n" % directory + r'''
import curry, os
from pathlib import Path
from unittest import mock
from curry.backends.cxx import image
from curry.objects.handle import getHandle
curry.reset(interpret='off', jit='off')
source = Path(directory) / 'ChangedProduct.curry'
source.write_text('module ChangedProduct where\nf :: Int\nf = 1\n')
module = curry.import_(source)
consumer = curry.compile('g :: Int\ng = f', imports=[module])
product = os.path.realpath(getHandle(module).sofilename)
digest = image.digest
def changed(filename):
  return 'changed' if os.path.realpath(filename) == product else digest(filename)
with mock.patch.object(image, 'digest', side_effect=changed):
  try:
    curry.save(consumer, Path(directory) / 'saved.object')
  except ValueError as error:
    assert str(error) == ('the products of module ChangedProduct changed since it was loaded; '
        'reset the interpreter and import again'), str(error)
  else:
    raise AssertionError('save accepted a changed link input')
''', timeout=120)
      self.assertEqual(child.returncode, 0, child.stdout + child.stderr)

  def test_private_copy_source_and_interface_messages(self):
    # Private-copy preparation has no synchronous public API: hot jobs log
    # its errors. Exercise both branches before any job or compiler starts.
    from curry.backends.cxx import tiered
    from curry.objects.handle import getHandle
    from curry.toolchain import _filenames
    curry.reset(interpret='all', jit='off')
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'ChangedInputs.curry'
      original = 'module ChangedInputs where\nf :: Int\nf = 1\n'
      write(source, original)
      module = curry.import_(source)
      raw = getHandle(module).icurry
      write(source, original.replace('f = 1', 'f = 2'))
      with self.assertRaises(ValueError) as caught:
        tiered._private_copy(raw)
      self.assertEqual(str(caught.exception),
          'the products of module ChangedInputs ' + REMEDY)
      write(source, original)
      interface = Path(_filenames.icurryfilename(str(source))).with_suffix('.fint')
      data = interface.read_bytes()
      try:
        interface.write_bytes(data + b'\n')
        with mock.patch.object(tiered.tempfile, 'mkdtemp',
            side_effect=AssertionError('private copy was created')) as made:
          with self.assertRaises(ValueError) as caught:
            tiered._private_copy(raw)
        made.assert_not_called()
        self.assertEqual(str(caught.exception),
            'the products of module ChangedInputs ' + REMEDY)
      finally:
        interface.write_bytes(data)

  def test_external_translator_source_message(self):
    # The external translator requests source copies. Its executable is not
    # needed: the interface view refuses the changed input before launching.
    curry.reset(interpret='all', jit='off')
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'ChangedView.curry'
      write(source, 'module ChangedView where\nf :: Int\nf = 1\n')
      curry.import_(source)
      write(source, 'module ChangedView where\nf :: Int\nf = 2\n')
      with mock.patch.dict(os.environ, {
          'SPRITE_CURRY2ICURRY': 'icurry', 'SPRITE_CACHE_FILE': ''}), \
          mock.patch.object(config, 'icurry_tool', return_value='icurry'):
        with self.assertRaisesRegex(ValueError,
            'the source of module ChangedView ' + REMEDY):
          curry.compile('g :: Int\ng = f', imports=['ChangedView'])


if __name__ == '__main__':
  unittest.main()
