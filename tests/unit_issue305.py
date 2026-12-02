'''Issue #305: publish a loaded image with its complete provenance.'''
import cytest # from ./lib; must be first
import unittest
import unit_free_threading as concurrency


class TestIssue305(cytest.TestCase):
  child = concurrency.TestFreeThreading.child

  def test_private_copy_sees_complete_image_provenance(self):
    self.check_image_publication('copy')

  def test_image_path_sees_complete_image_provenance(self):
    self.check_image_publication('path')

  def test_competing_image_destinations_keep_the_first_record(self):
    self.child('''
from curry.backends.cxx import image, tiered
from curry.toolchain import _loadcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
first_waiting, release_first = threading.Event(), threading.Event()
second_ready, first_acquired = threading.Event(), threading.Event()
entered = [threading.Event(), threading.Event()]
writer = threading.local()
original_digest, original_ensure = image.digest, image._ensure

def ensure(interp, icyfile, currypath=None, importing=False):
  result = original_ensure(interp, icyfile, currypath, importing)
  if not importing:
    # The importer can reuse a private image while the explicit builder
    # returns the sibling image. Preparation finishes before acquisition.
    tiered.shutil.copyfile(result[0], private_image)
  writer.recording = True
  return result

def digest(path):
  if getattr(writer, 'recording', False) and path == imagefile:
    writer.recording = False
    assert not getattr(_productlock._local, 'held', {})
    # Also stop the original path-before-digest writer here: its importer
    # must report changed products, rather than fail on a missing method.
    first_waiting.set()
    assert release_first.wait(60), 'image publication deadlock guard'
  return original_digest(path)

def acquire_image(path):
  assert generation.image is None, 'writer did not pass the outer check while empty'
  assert not getattr(_productlock._local, 'held', {})
  index = 0 if path == imagefile else 1
  assert path == (imagefile, private_image)[index]
  assert not entered[index].is_set(), 'writer entered acquisition twice'
  entered[index].set()
  if index == 0:
    first_waiting.set()
    assert release_first.wait(60), 'second acquisition entry deadlock guard'
    try:
      return original_acquire(path)
    finally:
      first_acquired.set()
  second_ready.set()
  assert first_acquired.wait(60), 'first acquisition deadlock guard'
  return original_acquire(path)

def import_image():
  try:
    return image.ensure(interp, icyfile, importing=True)
  finally:
    # A preparation failure must reach the parent through the future, too.
    second_ready.set()

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'ImageRecord.curry')
  source.write_text('module ImageRecord where\\nvalue = True\\n', encoding='ascii')
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  raw = getHandle(interp.import_(_loadcurry.loadicurry(icyfile))).icurry
  generation = raw._loaded_generation
  imagefile = image.filename(str(source))
  private_image = image._private_path(interp, str(source))
  assert imagefile != private_image
  assert generation.image is None
  assert generation.product_digest('image') is None
  initial_digests = generation.digests.copy()
  # create=True also lets the original implementation reach its own faulty
  # publication; it has no acquire_image method and never calls this hook.
  original_acquire = getattr(generation, 'acquire_image', None)
  with mock.patch.object(image, '_ensure', ensure), \\
      mock.patch.object(image, 'digest', digest), \\
      mock.patch.object(generation, 'acquire_image', acquire_image, create=True):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
      first = pool.submit(image.ensure, interp, icyfile)
      try:
        assert first_waiting.wait(60), 'first writer did not reach publication'
        second = pool.submit(import_image)
        assert second_ready.wait(60), 'second writer did not reach acquisition'
        release_first.set()
        second_result = second.result(timeout=60)
        first_result = first.result(timeout=60)
      finally:
        release_first.set()
        first_acquired.set()
  assert all(event.is_set() for event in entered), 'both writers must enter acquire_image'
  assert first_result[0] == imagefile
  assert second_result[0] == private_image
  assert generation.image == imagefile, 'losing acquisition replaced the first image'
  expected_digest = original_digest(imagefile)
  assert generation.product_digest('image') == expected_digest
  expected_digests = initial_digests.copy()
  expected_digests[os.path.realpath(imagefile)] = expected_digest
  assert generation.digests == expected_digests, 'losing acquisition changed the digests'
  assert os.path.realpath(private_image) not in generation.digests
  assert image._path(interp, str(source)) == imagefile
  tiered.finish()
print('ok')
''')

  def check_image_publication(self, reader):
    self.child('reader = %r\n' % reader + '''
from curry.backends.cxx import image, tiered
from curry.toolchain import _loadcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, resume = threading.Event(), threading.Event()
writer = threading.local()
original_digest, original_ensure = image.digest, image._ensure
lock = tiered._state.directory_lock

class ObservedLock:
  def __enter__(self):
    if not lock.acquire(blocking=False):
      # The fixed copier may wait for publication. Release the writer only
      # after observing that wait; no sleep chooses the interleaving.
      resume.set()
      assert lock.acquire(timeout=60), 'copier lock deadlock guard'
    return self
  def __exit__(self, *exc):
    lock.release()

def ensure(interp, icyfile, currypath=None, importing=False):
  result = original_ensure(interp, icyfile, currypath, importing)
  # Arm only the final provenance hash, after the production image writer
  # has returned and released its product lock.
  writer.recording = True
  return result

def digest(path):
  if getattr(writer, 'recording', False) and path == imagefile:
    writer.recording = False
    assert not getattr(_productlock._local, 'held', {})
    paused.set()
    assert resume.wait(60), 'image publication deadlock guard'
  return original_digest(path)

with tempfile.TemporaryDirectory() as directory:
  source = pathlib.Path(directory, 'ImageRecord.curry')
  source.write_text('module ImageRecord where\\nvalue = True\\n', encoding='ascii')
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  # Import ICurry directly: this is a real loaded generation that has not
  # acquired an image, rather than a record with its fields cleared by hand.
  raw = getHandle(interp.import_(_loadcurry.loadicurry(icyfile))).icurry
  generation = raw._loaded_generation
  imagefile = image.filename(str(source))
  assert generation.image is None
  assert generation.product_digest('image') is None
  assert not os.path.exists(imagefile)
  with mock.patch.object(image, '_ensure', ensure), \\
      mock.patch.object(image, 'digest', digest):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      job = pool.submit(image.ensure, interp, icyfile)
      try:
        assert paused.wait(60), 'writer did not reach the provenance hash'
        if reader == 'copy':
          with mock.patch.object(tiered._state, 'directory_lock', ObservedLock()):
            copied, _ = tiered._private_copy(raw)
          assert pathlib.Path(copied).read_bytes() == source.read_bytes()
          copied_image = image.filename(copied)
          assert original_digest(copied_image) == original_digest(imagefile)
        elif reader == 'path':
          with mock.patch.object(tiered._state, 'directory_lock', ObservedLock()):
            assert image._path(interp, str(source)) == imagefile
      finally:
        resume.set()
        result = job.result(timeout=60)
  assert result[0] == generation.image == imagefile
  assert generation.product_digest('image') == original_digest(imagefile)
  assert image._path(interp, str(source)) == imagefile
  tiered.finish()
print('ok')
''')


if __name__ == '__main__':
  unittest.main()
