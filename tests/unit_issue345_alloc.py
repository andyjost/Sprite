'''Issue #345: allocation failures cannot strand product cleanup ownership.'''
import cytest # from ./lib; must be first
import unittest


ALLOCATION = r'''
import contextlib, errno, os, tempfile, threading
from curry.toolchain import _productlock
from curry.utility import locking

with tempfile.TemporaryDirectory() as root, contextlib.ExitStack() as stack:
  # Put the real descriptor beyond CPython's small-integer cache.
  padding = [os.open(os.devnull, os.O_RDONLY) for _ in range(260)]
  for descriptor in padding:
    stack.callback(os.close, descriptor)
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
  def scenario(self, operation):
    result = cytest.run_in_subprocess(
        'import cytest\noperation = %r\n' % operation + ALLOCATION,
        timeout=90, address_space=2 << 30)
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
