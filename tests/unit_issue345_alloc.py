'''Issue #345: allocation failures cannot strand product cleanup ownership.'''
import cytest # from ./lib; must be first
import unittest


ALLOCATION = r'''
import contextlib, errno, os, sys, tempfile, threading
from curry.toolchain import _productlock
from curry.utility import locking

# Windows has no resource module; its ordinary allocation cases still run.
if sys.platform != 'win32':
  import resource
  soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
  required = 258 # Descriptor 257 must be available to the product lock.
  if hard != resource.RLIM_INFINITY and hard < required:
    print('RLIMIT_NOFILE insufficient: soft=%s, hard=%s, required=%s' %
          (soft, hard, required))
    sys.exit(77)
  if soft != resource.RLIM_INFINITY and soft < required:
    resource.setrlimit(resource.RLIMIT_NOFILE, (required, hard))

with tempfile.TemporaryDirectory() as root, contextlib.ExitStack() as stack:
  # A descriptor above CPython's cached integers (-5..256) exercises retaining
  # its integer instead of constructing one during cleanup. Fill only through
  # 256: with standard descriptors 0..2 open, 254 padding descriptors suffice.
  while True:
    descriptor = os.open(os.devnull, os.O_RDONLY)
    stack.callback(os.close, descriptor)
    if descriptor >= 256:
      break
  filename = os.path.join(root, 'Allocation.img')
  contexts = []
  violations = []
  for index in range(258 if operation == 4 else 1):
    context = _productlock._locked(filename)
    context.__enter__()
    contexts.append(context)
  saved = contexts[0].gen.gi_frame.f_locals.copy()
  ticket = contexts[-1].gen.gi_frame.f_locals['cleanup']
  fd, path, mutex = saved['fd'], saved['path'], saved['mutex']
  assert fd > 256
  ticket._fail_once(operation)
  if operation == 5:
    ticket._close_result(errno.EINTR, 0)
  try:
    contexts.pop().__exit__(None, None, None)
  except MemoryError:
    pass
  else:
    violations.append('caller did not receive MemoryError')
  if operation == 4:
    users = _productlock._locks[path][1]
    if getattr(users, 'value', users) != 257:
      violations.append('user count was not decremented')
  while contexts:
    contexts.pop().__exit__(None, None, None)
  ticket() # A retry after completion must do nothing.
  if mutex.locked() or _productlock._registry_lock.locked() or locking._held():
    violations.append('mutex or ownership mark left held')
  if path in _productlock._locks:
    violations.append('user count left a registry entry')
  if path in _productlock._local.held:
    violations.append('thread ownership entry left registered')
  if fd in _productlock._descriptors:
    violations.append('closed descriptor left registered')
  try:
    os.fstat(fd)
  except OSError as error:
    assert error.errno == errno.EBADF
  else:
    violations.append('descriptor was not closed')
  ready, proceed, done = (threading.Event() for _ in range(3))
  errors = []
  def worker():
    ready.set()
    assert proceed.wait(10)
    try:
      with _productlock.locked(filename):
        pass
    except BaseException as error:
      errors.append(repr(error))
    finally:
      done.set()
  thread = threading.Thread(target=worker, daemon=True)
  thread.start()
  assert ready.wait(10)
  proceed.set()
  if not done.wait(5):
    violations.append('next thread could not acquire')
    # Probe-only repair lets the failing baseline join its worker.
    if mutex.locked():
      mutex.release()
    if _productlock._registry_lock.locked():
      _productlock._registry_lock.release()
  thread.join(10)
  assert not thread.is_alive()
  assert not errors, errors
  assert not violations, violations
print('MemoryError reported; mutexes, descriptor and users retired')
'''


class TestProductAllocation(cytest.TestCase):
  def scenario(self, operation, setup='', expected_skip=False):
    result = cytest.run_in_subprocess(
        'import cytest\n' + setup + '\noperation = %r\n' % operation + ALLOCATION,
        timeout=90, address_space=2 << 30)
    if expected_skip:
      self.assertEqual(result.returncode, 77, result.stdout + result.stderr)
      self.assertIn('soft=256, hard=256, required=258', result.stdout)
      return
    if result.returncode == 77:
      self.skipTest(result.stdout.strip())
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  @cytest.posix_only('RLIMIT_NOFILE is unavailable on Windows')
  def test_low_soft_limit(self):
    self.scenario(3, 'import resource\n'
        'soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n'
        'resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))\n')

  @cytest.posix_only('RLIMIT_NOFILE is unavailable on Windows')
  def test_low_hard_limit(self):
    self.scenario(3, 'import resource\n'
        'resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))\n',
        expected_skip=True)

  def test_padding_open_failure(self):
    code = '''
import cytest, errno, os
opened = []
original_open = os.open
def failing_open(path, *args, **kwds):
  if path == os.devnull:
    if len(opened) == 2:
      raise OSError(errno.EMFILE, 'injected padding failure')
    descriptor = original_open(path, *args, **kwds)
    opened.append(descriptor)
    return descriptor
  return original_open(path, *args, **kwds)
os.open = failing_open
try:
  exec(%r)
except OSError as error:
  assert error.errno == errno.EMFILE
else:
  raise AssertionError('padding failure was not injected')
finally:
  os.open = original_open
assert len(opened) == 2
for descriptor in opened:
  try:
    os.fstat(descriptor)
  except OSError as error:
    assert error.errno == errno.EBADF
  else:
    raise AssertionError('padding descriptor leaked')
''' % ALLOCATION
    result = cytest.run_in_subprocess(code, timeout=90, address_space=2 << 30)
    if result.returncode == 77:
      self.skipTest(result.stdout.strip())
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_mutex_lookup(self):
    self.scenario(1)

  def test_registry_lookup(self):
    self.scenario(2)

  def test_descriptor_integer(self):
    self.scenario(3)

  def test_user_count_integer(self):
    self.scenario(4)

  def test_error_after_release(self):
    self.scenario(5)


if __name__ == '__main__':
  unittest.main()
