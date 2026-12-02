'''Issue #319: a file is not yet the image of a loaded generation.'''
import cytest # from ./lib; must be first
import curry, os
from curry import config
import unittest
import unit_free_threading as concurrency


class TestIssue319(cytest.TestCase):
  child = concurrency.TestFreeThreading.child

  def test_copy_recorded_source_image_without_image_path(self):
    source = config.installed_path('curry', 'lib', 'Data', 'List.curry')
    stem = curry.toolchain.icurryfilename(source)[:-4]
    objectfile = stem + config.module_object_suffix()
    if not all(os.path.isfile(path) for path in (objectfile, objectfile + '.abi')):
      self.skipTest('the installed library has no compiled object of Data.List')
    self.child(r'''
from curry.backends.cxx import image, tiered
from curry.toolchain import _findcurry
curry.reset(interpret='new', jit='off')
interp = cytest.raw.interp()

with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  # A library object names its installed source even when loaded elsewhere.
  # Copy the object and its ABI receipt, but no image beside it.
  source = config.installed_path('curry', 'lib', 'Data', 'List.curry')
  stem = curry.toolchain.icurryfilename(source)[:-4]
  objectfile = str(pathlib.Path(directory, 'List' + config.module_object_suffix()))
  tiered.shutil.copy2(stem + config.module_object_suffix(), objectfile)
  tiered.shutil.copy2(stem + config.module_object_suffix() + '.abi', objectfile + '.abi')
  module = interp.load(objectfile)
  raw = getHandle(module).icurry
  generation = raw._loaded_generation
  imagefile = image.filename(source)
  assert os.path.realpath(generation.object) == os.path.realpath(objectfile)
  assert generation.source == os.path.realpath(source)
  assert generation.image is None
  recorded = generation.digests[os.path.realpath(imagefile)]
  assert recorded is not None and recorded == image.digest(imagefile)
  assert curry.eval(module.intersperse(0, curry.term([1, 2, 3]))).one() == [1, 0, 2, 0, 3]

  with _findcurry.loader_inputs(interp=interp) as inputs:
    with mock.patch.object(_findcurry, 'verify_product',
                           wraps=_findcurry.verify_product) as verify:
      private, search = tiered._private_copy(raw)
  copied_image = image.filename(private)
  assert os.path.isfile(copied_image), 'recorded source-side image was omitted'
  assert image.digest(copied_image) == recorded
  verify.assert_any_call(generation, copied_image, identity=imagefile)
  # The image consumer reuses this copy without optimization or emission.
  with _findcurry.loader_inputs(inputs), \
      mock.patch.object(image, 'optimize', wraps=image.optimize) as optimize:
    reused, _ = image.ensure(interp, curry.toolchain.icurryfilename(private), search)
  assert reused == copied_image
  optimize.assert_not_called()
  assert image.digest(reused) == recorded
  tiered.finish()
print('ok')
''')

  def test_copy_before_image_acquisition(self):
    self.child(r'''
from curry.backends.cxx import image, tiered
from curry.toolchain import _findcurry, _loadcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
prepared, copied = threading.Event(), threading.Event()
original_ensure = image._ensure

with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  source = pathlib.Path(directory, 'Image319.curry')
  source.write_text('module Image319 where\nvalue = True\n', encoding='ascii')
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  raw = getHandle(interp.import_(_loadcurry.loadicurry(icyfile))).icurry
  generation = raw._loaded_generation
  imagefile = image.filename(str(source))
  assert generation.image is None and not os.path.exists(imagefile)
  before, _ = tiered._private_copy(raw)
  assert not os.path.exists(image.filename(before))

  def pause_after_write(*args, **kwds):
    result = original_ensure(*args, **kwds)
    assert result[0] == imagefile and os.path.isfile(imagefile)
    assert not getattr(_productlock._local, 'held', {})
    assert generation.image is None
    assert generation.product_digest('image') is None
    prepared.set()
    assert copied.wait(60), 'copier did not finish before image acquisition'
    return result

  with mock.patch.object(image, '_ensure', pause_after_write):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      writer = pool.submit(image.ensure, interp, icyfile)
      try:
        assert prepared.wait(60), 'writer did not finish image preparation'
        with _findcurry.loader_inputs(interp=interp) as inputs:
          private, search = tiered._private_copy(raw)
        assert generation.image is None, 'copy must finish before acquisition'
        assert not os.path.exists(image.filename(private)), 'unrecorded image was copied'
        for suffix in ('.icy', '.fint', '.icurry', '.icy.imports', '.icy.source'):
          original = pathlib.Path(icyfile[:-4] + suffix)
          snapshot = pathlib.Path(curry.toolchain.icurryfilename(private)[:-4] + suffix)
          assert snapshot.read_bytes() == original.read_bytes(), suffix
      finally:
        copied.set()
        result = writer.result(timeout=60)
  assert generation.image == result[0] == imagefile
  assert generation.product_digest('image') == image.digest(imagefile)
  # A consumer builds the omitted image from the copied, verified ICurry.
  with _findcurry.loader_inputs(inputs):
    rebuilt, _ = image.ensure(interp, curry.toolchain.icurryfilename(private), search)
  assert pathlib.Path(rebuilt).read_bytes() == pathlib.Path(imagefile).read_bytes()
  tiered.finish()
print('ok')
''')


if __name__ == '__main__':
  unittest.main()
