'''Issue #341: product publication must not hold the native metadata gate.'''
import cytest # from ./lib; must be first
import unittest
from unit_issue323 import run_scenario


SCENARIO = r'''
from curry import cache
from curry.backends.cxx import image
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
curry.reset(interpret='off', jit='off')
small = curry.compile('answer :: Bool\nanswer = True\n', name='Small341')
entered, completed = threading.Event(), threading.Event()
measured = {}
locked, write = _productlock.locked, cache.write_file
image_write = image.write
armed = threading.Event()

def preparing(interp, raw, *args, **kwds):
  if raw.fullname == 'Blocked341':
    armed.set()
  return image_write(interp, raw, *args, **kwds)

def pause():
  waits = native._test_heap_waits()
  entered.set()
  deadline = time.monotonic() + 60
  while not completed.is_set() and native._test_heap_waits() == waits:
    if time.monotonic() >= deadline:
      raise AssertionError('evaluation neither completed nor waited at the gate')
  measured['completed_before_publication'] = completed.is_set()

def target(path):
  return armed.is_set() and not entered.is_set() and str(path).endswith('Blocked341' + suffix)

@contextlib.contextmanager
def locking(path, *args, **kwds):
  if phase == 'lock' and target(path):
    pause()
  with locked(path, *args, **kwds) as result:
    if phase == 'write' and suffix == '.img' and target(path):
      # The plan may already have produced this image before bootstrap.
      # Force publication at the selected path, even on a warm cache.
      pathlib.Path(path).unlink(missing_ok=True)
    yield result

def writing(path, *args, **kwds):
  if phase == 'write' and target(path):
    pause()
  return write(path, *args, **kwds)

def building():
  module = curry.compile('answer :: Bool\nanswer = True\n', name='Blocked341')
  assert curry.eval(module.answer).one() is True

def evaluating():
  assert entered.wait(60), 'compiler did not reach publication'
  assert curry.eval(small.answer).one() is True
  completed.set()

with mock.patch.object(image, 'write', preparing), \
     mock.patch.object(_productlock, 'locked', locking), \
     mock.patch.object(cache, 'write_file', writing):
  together(building, evaluating)
assert measured['completed_before_publication'], measured
print('ok')
'''


class TestIssue341(cytest.TestCase):
  def check_publication(self, suffix, phase):
    self.assertEqual(run_scenario(self,
        'suffix = %r\nphase = %r\n' % (suffix, phase) + SCENARIO), ['ok'])

  def test_source_lock(self):
    self.check_publication('.cpp', 'lock')

  def test_source_write(self):
    self.check_publication('.cpp', 'write')

  def test_image_lock(self):
    self.check_publication('.img', 'lock')

  def test_image_write(self):
    self.check_publication('.img', 'write')


if __name__ == '__main__':
  unittest.main()
