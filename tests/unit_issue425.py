'''Issue #425: a fork must not inherit a parent's product-lock descriptor.'''
import cytest # from ./lib; must be first
import unittest


FORK_GAP = r'''
import errno, fcntl, os, select, statistics, subprocess, sys
import tempfile, threading, time
from unittest import mock
from curry.toolchain import _productlock

PROBE = r"""
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR)
for command in sys.stdin:
  start = time.monotonic()
  try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except BlockingIOError:
    state = 'blocked'
  else:
    state = 'acquired'
    fcntl.flock(fd, fcntl.LOCK_UN)
  print(state, time.monotonic() - start, flush=True)
  if command.strip() == 'wait' and state == 'blocked':
    fcntl.flock(fd, fcntl.LOCK_EX)
    print('acquired', time.monotonic() - start, flush=True)
    fcntl.flock(fd, fcntl.LOCK_UN)
"""

def receive(fd):
  assert select.select([fd], [], [], 10)[0], 'pipe response timed out'
  return os.read(fd, 4096)

results, elapsed = [], []
for sample in range(3):
  with tempfile.TemporaryDirectory() as root:
    filename = os.path.join(root, 'ForkGap.img')
    path = os.path.realpath(_productlock.lockfile(filename))
    opened, resume, held, release = (threading.Event() for _ in range(4))
    descriptors, errors = [], []
    original = _productlock._open
    def paused(*args):
      fd = original(*args)
      descriptors.append(fd)
      opened.set()
      assert resume.wait(10), 'fork did not finish'
      return fd
    def worker():
      try:
        with _productlock.locked(filename):
          held.set()
          assert release.wait(10), 'parent release timed out'
      except BaseException as error:
        errors.append(repr(error))
    report_read, report_write = os.pipe()
    stop_read, stop_write = os.pipe()
    child = None
    probe = None
    thread = threading.Thread(target=worker, daemon=True)
    try:
      with mock.patch.object(_productlock, '_open', side_effect=paused):
        thread.start()
        assert opened.wait(10), errors
        child = os.fork()
        if child == 0:
          try:
            os.close(report_read)
            os.close(stop_write)
            try:
              os.fstat(descriptors[0])
            except OSError as error:
              assert error.errno == errno.EBADF
              state = b'closed'
            else:
              state = b'inherited'
            os.write(report_write, state)
            receive(stop_read)
          finally:
            os._exit(0)
        os.close(report_write)
        os.close(stop_read)
        inherited = receive(report_read).decode()
        resume.set()
        assert held.wait(10), errors
      probe = subprocess.Popen([sys.executable, '-c', PROBE, path],
          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
      def attempt(command='try'):
        probe.stdin.write(command + '\n')
        probe.stdin.flush()
        assert select.select([probe.stdout], [], [], 10)[0], 'probe timed out'
        state, duration = probe.stdout.readline().split()
        return state, float(duration)
      during, _ = attempt()
      assert during == 'blocked', 'fork unlocked the parent'
      release.set()
      thread.join(10)
      assert not thread.is_alive() and not errors, errors
      after, duration = attempt('wait')
      os.write(stop_write, b'exit')
      assert os.waitpid(child, 0)[1] == 0
      child = None
      if after == 'blocked':
        assert select.select([probe.stdout], [], [], 10)[0]
        state, duration = probe.stdout.readline().split()
        assert state == 'acquired'
      elapsed.append(float(duration))
      final, _ = attempt()
      assert final == 'acquired'
      results.append((inherited, after))
    finally:
      resume.set()
      release.set()
      thread.join(10)
      if child:
        os.kill(child, 9)
        os.waitpid(child, 0)
      if probe:
        probe.stdin.close()
        probe.wait(timeout=10)
        probe.stdout.close()
      for fd in (report_read, report_write, stop_read, stop_write):
        try:
          os.close(fd)
        except OSError:
          pass
print('fork gap outcomes:', results, flush=True)
print('third-process acquisition seconds: median %.6f range %.6f..%.6f' %
    (statistics.median(elapsed), min(elapsed), max(elapsed)), flush=True)
assert results == [('closed', 'acquired')] * 3, results
'''


FORK_CHECK = r'''
import errno, fcntl, os, select, signal, sys, tempfile
from unittest import mock
from curry.toolchain import _productlock
from curry.utility import locking

def check_child(fd):
  read, write = os.pipe()
  child = os.fork()
  if child == 0:
    try:
      os.close(read)
      try:
        os.fstat(fd)
      except OSError as error:
        state = b'closed' if error.errno == errno.EBADF else b'error'
      else:
        state = b'inherited'
      os.write(write, state)
    finally:
      os._exit(0)
  os.close(write)
  try:
    assert select.select([read], [], [], 10)[0], 'child callback blocked'
    state = os.read(read, 100)
  finally:
    os.close(read)
    os.kill(child, signal.SIGKILL) if os.waitpid(child, os.WNOHANG)[0] == 0 else None
    try:
      os.waitpid(child, 0)
    except ChildProcessError:
      pass
  assert state == b'closed', state

with tempfile.TemporaryDirectory() as root:
  filename = os.path.join(root, 'ForkFailure.img')
  path = os.path.realpath(_productlock.lockfile(filename))
  if callback:
    errors = []
    error = KeyboardInterrupt('before fork refused')
    sys.unraisablehook = lambda event: errors.append(event.exc_value)
    def refuse():
      raise error
    os.register_at_fork(before=refuse)
    with _productlock.locked(filename):
      fd = _productlock._local.held[path]
      # Also refuse the old product before callback's acquisition. Its
      # after callbacks must never assume that this acquisition succeeded.
      with mock.patch.object(_productlock._registry_lock, 'acquire', side_effect=refuse):
        check_child(fd)
      assert errors and all(value is error for value in errors), errors
      probe = os.open(path, os.O_RDWR)
      try:
        try:
          fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
          pass
        else:
          raise AssertionError('child released the parent lock')
      finally:
        os.close(probe)
    assert not _productlock._registry_lock.locked()
  else:
    original = locking._native._ProductLockExit
    tickets = []
    def ticket(*args):
      value = original(*args)
      tickets.append(value)
      value._signal_at_entry(4, signal.SIGINT)
      return value
    def handler(signum, frame):
      check_child(tickets[0]._descriptor)
      raise KeyboardInterrupt('after native open')
    previous = signal.signal(signal.SIGINT, handler)
    try:
      with mock.patch.object(locking._native, '_ProductLockExit', side_effect=ticket):
        try:
          with _productlock.locked(filename):
            raise AssertionError('signal missing')
        except KeyboardInterrupt:
          pass
    finally:
      signal.signal(signal.SIGINT, previous)
    assert not _productlock._descriptors and not _productlock._locks
  with _productlock.locked(filename):
    pass
print('fork closes descriptors and preserves parent ownership', callback)
'''


BOUNDARIES = r'''
import errno, fcntl, os, select, signal, sys, tempfile, threading
from unittest import mock
from curry.toolchain import _productlock
from curry.utility import locking

codes = {_productlock._locked.__wrapped__.__code__, _productlock._open.__code__}

def fork_check(descriptors, child_filename):
  read, write = os.pipe()
  child = os.fork()
  if child == 0:
    try:
      os.close(read)
      for fd in descriptors:
        try:
          os.fstat(fd)
        except OSError as error:
          assert error.errno == errno.EBADF
        else:
          raise AssertionError('inherited product descriptor')
      # The child starts a usable registry, even if another thread owned the
      # parent's registry at the statement where it was paused.
      with _productlock.locked(child_filename):
        pass
      os.write(write, b'ok')
      os._exit(0)
    except BaseException:
      os._exit(1)
  os.close(write)
  try:
    assert select.select([read], [], [], 10)[0], 'child blocked'
    assert os.read(read, 100) == b'ok', 'child descriptor or registry failure'
    assert os.waitpid(child, 0)[1] == 0
    child = None
  finally:
    os.close(read)
    if child:
      os.kill(child, signal.SIGKILL)
      os.waitpid(child, 0)

with tempfile.TemporaryDirectory() as root:
  filename = os.path.join(root, 'Boundaries.img')
  child_filename = os.path.join(root, 'Child.img')
  boundaries = []
  phase = 'entry'
  def discover(frame, event, arg):
    if frame.f_code in codes and event == 'line':
      boundaries.append((phase, frame.f_code.co_name, frame.f_lineno))
    return discover
  sys.settrace(discover)
  try:
    with _productlock.locked(filename):
      phase = 'exit'
  finally:
    sys.settrace(None)
  def lock_state():
    # A separate open description contends with the parent's flock even
    # in this process. A successful probe releases its lock immediately.
    fd = os.open(_productlock.lockfile(filename), os.O_RDWR)
    try:
      try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
      except BlockingIOError:
        return 'blocked'
      else:
        return 'acquired'
    finally:
      os.close(fd)
  # Trace only the line events of one successful, uncontended POSIX entry
  # and exit. This does not cover other branches or native instructions.
  preserved = 0
  for target in range(len(boundaries)):
    paused, resume, held, release = (threading.Event() for _ in range(4))
    tickets, errors, visited = [], [], []
    phase = 'entry'
    original = locking._native._ProductLockExit
    def ticket(*args):
      value = original(*args)
      tickets.append(value)
      return value
    def trace(frame, event, arg):
      if frame.f_code in codes and event == 'line':
        visited.append((phase, frame.f_code.co_name, frame.f_lineno))
        if len(visited) == target + 1:
          paused.set()
          assert resume.wait(10), 'parent did not resume'
      return trace
    def worker():
      global phase
      sys.settrace(trace)
      try:
        with _productlock.locked(filename):
          phase = 'exit'
          held.set()
          assert release.wait(10), 'parent exit was not allowed'
      except BaseException as error:
        errors.append(repr(error))
      finally:
        sys.settrace(None)
    thread = threading.Thread(target=worker, daemon=True)
    with mock.patch.object(locking._native, '_ProductLockExit', side_effect=ticket):
      thread.start()
      try:
        if boundaries[target][0] == 'exit':
          assert held.wait(10), (target, errors)
          assert lock_state() == 'blocked', 'parent did not acquire its lock'
          release.set()
        assert paused.wait(10), (target, errors)
        descriptors = []
        for value in tickets:
          fd = value._descriptor
          if fd >= 0:
            try:
              os.fstat(fd)
            except OSError as error:
              assert error.errno == errno.EBADF
            else:
              descriptors.append(fd)
        before = lock_state()
        print('fork boundary', target, boundaries[target], before, flush=True)
        fork_check(descriptors, child_filename)
        # Before acquisition and after cleanup there is no parent flock.
        # At every boundary that holds it, the fork must leave it held.
        assert lock_state() == before, ('fork changed parent ownership', target)
        preserved += before == 'blocked'
        resume.set()
        if boundaries[target][0] == 'entry':
          assert held.wait(10), (target, errors)
          assert lock_state() == 'blocked', 'fork lost the parent lock'
          release.set()
      finally:
        resume.set()
        release.set()
        thread.join(10)
      assert not thread.is_alive() and not errors, (target, errors)
      assert visited == boundaries, (target, visited, boundaries)
      assert lock_state() == 'acquired', ('parent exit retained lock', target)
  # Unlink a middle node, then the tail, then the head of the native list.
  contexts, descriptors = [], []
  try:
    for name in ('First', 'Middle', 'Last'):
      path = os.path.join(root, name + '.img')
      context = _productlock._locked(path)
      context.__enter__()
      contexts.append(context)
      descriptors.append(_productlock._local.held[
          os.path.realpath(_productlock.lockfile(path))])
    for index in (1, 0, 2):
      contexts[index].__exit__(None, None, None)
      contexts[index] = None
      descriptors[index] = None
      fork_check([fd for fd in descriptors if fd is not None], child_filename)
  finally:
    for context in contexts:
      if context is not None:
        context.__exit__(None, None, None)
print('fork at traced lines of one uncontended POSIX entry/exit:', len(boundaries))
print('parent lock preserved at held boundaries:', preserved)
print('multiple descriptor unlink orders and child reuse passed')
'''


REUSED_DESCRIPTOR = r'''
import gc, os, select, signal, tempfile, traceback
from unittest import mock
from curry.toolchain import _productlock
from curry.utility import locking

with tempfile.TemporaryDirectory() as root:
  payload = b'child-owned file survives inherited ticket destruction'
  data = os.path.join(root, 'Readable')
  with open(data, 'wb') as stream:
    stream.write(payload)
  read, write = os.pipe()
  contexts, tickets = [], []
  original = locking._native._ProductLockExit
  def ticket(*args):
    value = original(*args)
    tickets.append(value)
    return value
  child = None
  try:
    with mock.patch.object(locking._native, '_ProductLockExit', side_effect=ticket):
      for name in ('First', 'Middle', 'Last'):
        context = _productlock._locked(os.path.join(root, name + '.img'))
        context.__enter__()
        contexts.append(context)
      del context
    target = tickets[1]._descriptor
    child = os.fork()
    if child == 0:
      try:
        os.close(read)
        opened = []
        # Fill the lowest available numbers until one reuses the inherited
        # middle ticket's number. Bound the loop without relying on a sleep.
        for attempt in range(target + 1):
          fd = os.open(data, os.O_RDONLY)
          opened.append(fd)
          assert fd <= target, 'inherited lock descriptor was not closed'
          if fd == target:
            break
        assert fd == target, 'did not reuse the inherited descriptor number'
        assert os.read(target, len(payload)) == payload
        # Finalize the inherited generators (and their exit callbacks), then
        # drop the last retained tickets and run their native destructors.
        contexts.clear()
        tickets.clear()
        gc.collect()
        os.fstat(target)
        os.lseek(target, 0, os.SEEK_SET)
        assert os.read(target, len(payload)) == payload
        for fd in opened:
          os.close(fd)
        os.write(write, b'ok')
        os._exit(0)
      except BaseException:
        traceback.print_exc()
        os._exit(1)
    os.close(write)
    write = None
    assert select.select([read], [], [], 10)[0], 'child cleanup timed out'
    assert os.read(read, 100) == b'ok', 'child closed or damaged the reused file'
    assert os.waitpid(child, 0)[1] == 0
    child = None
  finally:
    if child:
      os.kill(child, signal.SIGKILL)
      os.waitpid(child, 0)
    os.close(read)
    if write is not None:
      os.close(write)
    for context in reversed(contexts):
      context.__exit__(None, None, None)
print('reused child descriptor remains open and readable after ticket collection')
'''


class TestIssue425(cytest.TestCase):
  @cytest.posix_only('fork and POSIX advisory locks are unavailable on Windows')
  def test_open_registration_gap(self):
    result = cytest.run_in_subprocess('import cytest\n' + FORK_GAP,
        timeout=120, address_space=2 << 30)
    print(result.stdout, end='')
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  @cytest.posix_only('fork and POSIX advisory locks are unavailable on Windows')
  def test_raising_before_callback(self):
    result = cytest.run_in_subprocess('import cytest\ncallback = True\n' + FORK_CHECK,
        timeout=60, address_space=2 << 30)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  @cytest.posix_only('fork and POSIX signals are unavailable on Windows')
  def test_fork_in_open_signal(self):
    result = cytest.run_in_subprocess('import cytest\ncallback = False\n' + FORK_CHECK,
        timeout=60, address_space=2 << 30)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  @cytest.posix_only('fork and POSIX advisory locks are unavailable on Windows')
  def test_entry_exit_boundaries(self):
    '''Fork at traced statements of one uncontended POSIX entry and exit.'''
    result = cytest.run_in_subprocess('import cytest\n' + BOUNDARIES,
        timeout=120, address_space=2 << 30)
    print(result.stdout, end='')
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  @cytest.posix_only('fork and POSIX advisory locks are unavailable on Windows')
  def test_inherited_ticket_descriptor_reuse(self):
    '''Collect inherited tickets after the child reuses a lock's fd number.'''
    result = cytest.run_in_subprocess('import cytest\n' + REUSED_DESCRIPTOR,
        timeout=60, address_space=2 << 30)
    print(result.stdout, end='')
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
  unittest.main()
