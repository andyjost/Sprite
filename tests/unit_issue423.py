'''Issue #423: product entry owns its cleanup before acquiring resources.'''
import cytest # from ./lib; must be first
import unittest


ENTRY = r'''
import errno, inspect, os, signal, sys, tempfile, threading
from curry.toolchain import _productlock
from curry.utility import locking

# The same Windows control-flow fixture as #345, with a real process lock.
if windows and _productlock.fcntl is not None:
  flock = _productlock.fcntl
  class WindowsLock:
    LK_NBLCK = 1
    @staticmethod
    def locking(fd, mode, size):
      assert mode == 1 and size == 1
      flock.flock(fd, flock.LOCK_EX | flock.LOCK_NB)
  _productlock.fcntl = None
  _productlock.msvcrt = WindowsLock

function = _productlock._locked.__wrapped__
codes = {function.__code__, _productlock._open.__code__}
lines = {}
for code in codes:
  source, first = inspect.getsourcelines(code)
  lines[code] = dict(enumerate(source, first))
boundaries = []
def discover(frame, event, arg):
  if frame.f_code in codes and event == 'line':
    item = frame.f_code, frame.f_lineno
    if lines[item[0]][item[1]].strip() != 'try:' and item not in boundaries:
      boundaries.append(item)
  return discover

with tempfile.TemporaryDirectory() as root:
  filename = os.path.join(root, 'Entry.img')
  path = os.path.realpath(_productlock.lockfile(filename))
  context = _productlock._locked(filename)
  previous = sys.gettrace()
  try:
    sys.settrace(discover)
    context.__enter__()
  finally:
    sys.settrace(previous)
  context.__exit__(None, None, None)
  assert boundaries
  violations = []
  for code, target in boundaries:
    if hasattr(_productlock._local, 'held'):
      del _productlock._local.held
    error = KeyboardInterrupt('product entry')
    fired, opened = [], []
    def inject(frame, event, arg):
      if frame.f_code is _productlock._open.__code__ and event == 'return' and isinstance(arg, int):
        opened.append(arg)
      if frame.f_code is code and event == 'line' and frame.f_lineno == target:
        fired.append(True)
        sys.settrace(None)
        raise error
      return inject
    descriptors = set(_productlock._descriptors)
    context = _productlock._locked(filename)
    try:
      sys.settrace(inject)
      context.__enter__()
    except KeyboardInterrupt as caught:
      assert caught is error
    else:
      raise AssertionError('entry interrupt did not propagate')
    finally:
      sys.settrace(previous)
    assert fired == [True]
    problems = []
    if path in _productlock._locks:
      problems.append('user counted')
    if path in getattr(_productlock._local, 'held', {}):
      problems.append('thread entry retained')
    if _productlock._descriptors != descriptors:
      problems.append('descriptor registered')
    if locking._held() or _productlock._registry_lock.locked():
      problems.append('ownership or registry lock held')
    for fd in opened:
      try:
        os.fstat(fd)
      except OSError as caught:
        assert caught.errno == errno.EBADF
      else:
        problems.append('descriptor open')
        os.close(fd) # Repair only this failed probe, to collect every boundary.
    # Record the baseline leak before repairing it for the bounded worker.
    if problems:
      violations.append((code.co_name, target, problems))
      entry = _productlock._locks.pop(path, None)
      if entry and entry[0].locked():
        entry[0].release()
      getattr(_productlock._local, 'held', {}).pop(path, None)
      _productlock._descriptors.intersection_update(descriptors)
    ready, proceed, done = (threading.Event() for _ in range(3))
    errors = []
    def worker():
      ready.set()
      assert proceed.wait(10)
      try:
        with _productlock.locked(filename):
          pass
      except BaseException as caught:
        errors.append(repr(caught))
      finally:
        done.set()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    assert ready.wait(10)
    proceed.set()
    assert done.wait(10), ('next thread blocked', target)
    thread.join(10)
    assert not thread.is_alive() and not errors, errors
  assert not violations, violations
print('all entry statements release ownership:', len(boundaries))
'''


NATIVE = r'''
import errno, os, signal, tempfile, threading
from unittest import mock
from curry.toolchain import _productlock
from curry.utility import locking

with tempfile.TemporaryDirectory() as root:
  filename = os.path.join(root, 'NativeEntry.img')
  path = os.path.realpath(_productlock.lockfile(filename))
  original = locking._native._ProductLockExit
  tickets = []
  def ticket(*args):
    value = original(*args)
    tickets.append(value)
    if allocation:
      value._fail_once(step + 5)
    elif step == 9:
      mutex = _productlock._locks[path][0] if recursive else args[2]
      mutex._signal_at_transition('acquire', signal.SIGINT)
    else:
      value._signal_at_entry(step, signal.SIGINT)
    return value
  outer = _productlock._locked(filename) if recursive else None
  if outer:
    outer.__enter__()
  descriptors = set(_productlock._descriptors)
  try:
    with mock.patch.object(locking._native, '_ProductLockExit', side_effect=ticket):
      try:
        with _productlock.locked(filename):
          raise AssertionError('fault did not interrupt entry')
      except (MemoryError if allocation else KeyboardInterrupt):
        pass
    assert len(tickets) == 1
    value = tickets[0]
    assert not _productlock._registry_lock.locked()
    assert locking._held() == recursive
    assert value.mutex.locked() == recursive
    assert _productlock._descriptors == descriptors
    if recursive:
      assert _productlock._locks[path][1].value == 1
    else:
      assert path not in _productlock._locks
      assert path not in getattr(_productlock._local, 'held', {})
    fd = value._descriptor
    if fd >= 0:
      try:
        os.fstat(fd)
      except OSError as error:
        assert error.errno == errno.EBADF
      else:
        raise AssertionError('native descriptor leaked')
    value() # A failed entry has already retired its ticket.
  finally:
    if outer:
      outer.__exit__(None, None, None)
  ready, proceed, done = (threading.Event() for _ in range(3))
  def worker():
    ready.set()
    assert proceed.wait(10)
    with _productlock.locked(filename):
      pass
    done.set()
  thread = threading.Thread(target=worker, daemon=True)
  thread.start()
  assert ready.wait(10)
  proceed.set()
  assert done.wait(10)
  thread.join(10)
  assert not thread.is_alive()
print('native entry failure retired ownership', step, allocation, recursive)
'''


WAIT = r'''
import os, signal, tempfile, threading, time
from curry.toolchain import _productlock
from curry.utility import locking
with tempfile.TemporaryDirectory() as root:
  filename = os.path.join(root, 'WaitingEntry.img')
  path = os.path.realpath(_productlock.lockfile(filename))
  ticket = locking._native._ProductLockExit(os.getpid(), path, locking.RLock(),
      _productlock._registry_lock, _productlock._locks, _productlock._descriptors)
  assert ticket._waiting == 0, 'native wait observation is required'
  step = 6 if registry else 5
  if before:
    # Native injection records the signal before acquisition begins, without
    # dispatching its Python handler until acquisition yields or returns.
    ticket._signal_at_entry(step, signal.SIGINT)
  ready, proceed, done = (threading.Event() for _ in range(3))
  errors, sent = [], []
  def owner():
    try:
      with (_productlock._registry_lock if registry else
          _productlock.locked(filename)):
        ready.set()
        if not before:
          deadline = time.monotonic() + 10
          while ticket._waiting != step:
            if time.monotonic() >= deadline:
              raise AssertionError('waiter never entered native wait')
            proceed.wait(0.001)
          sent.append(time.monotonic())
          if os.name == 'nt':
            signal.raise_signal(signal.SIGINT)
          else:
            os.kill(os.getpid(), signal.SIGINT)
        if not proceed.wait(10):
          raise AssertionError('caller did not catch while owner held mutex')
    except BaseException as error:
      errors.append(repr(error))
    finally:
      done.set()
  thread = threading.Thread(target=owner, daemon=True)
  thread.start()
  assert ready.wait(10)
  if not registry:
    mutex, users = _productlock._locks[path]
  descriptors = set(_productlock._descriptors)
  started = time.monotonic()
  try:
    try:
      with ticket:
        raise AssertionError('contended wait did not report interrupt')
    except KeyboardInterrupt:
      elapsed = time.monotonic() - (started if before else sent[0])
      assert elapsed < 5, ('signal delivery exceeded five seconds', elapsed)
      assert not done.is_set() and not proceed.is_set()
      if registry:
        assert path not in _productlock._locks
      else:
        assert users.value == 1
        assert mutex.locked()
      assert not locking._held()
      assert _productlock._registry_lock.locked() == registry
      assert ticket._waiting == 0
      assert _productlock._descriptors == descriptors
      assert path not in getattr(_productlock._local, 'held', {})
  finally:
    proceed.set()
    thread.join(10)
  assert not thread.is_alive() and done.is_set() and not errors, errors
  assert path not in _productlock._locks
  with _productlock.locked(filename):
    pass
print('signal delivered within bound while owner held mutex', registry, before)
'''


AUDIT = r'''
import os, sys, tempfile
from curry.toolchain import _productlock
from curry.utility import locking
with tempfile.TemporaryDirectory() as root:
  filename = os.path.join(root, 'Audit.img')
  path = os.path.realpath(_productlock.lockfile(filename))
  observed, refuse = [], False
  error = KeyboardInterrupt('open audit')
  def audit(event, args):
    if event == 'open' and args[0] == path:
      observed.append(args)
      if refuse:
        raise error
  sys.addaudithook(audit)
  fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
  os.close(fd)
  expected, observed = observed, []
  with _productlock.locked(filename):
    pass
  assert observed == expected, (observed, expected)
  refuse = True
  descriptors = set(_productlock._descriptors)
  try:
    with _productlock.locked(filename):
      raise AssertionError('audit refusal lost')
  except KeyboardInterrupt as caught:
    assert caught is error
  finally:
    refuse = False
  assert path not in _productlock._locks
  assert path not in getattr(_productlock._local, 'held', {})
  assert not locking._held()
  assert _productlock._descriptors == descriptors
  with _productlock.locked(filename):
    pass
print('open audit parity and interrupted audit release ownership')
'''


class TestIssue423(cytest.TestCase):
  def scenario(self, code):
    result = cytest.run_in_subprocess('import cytest\n' + code,
        timeout=120, address_space=2 << 30)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_entry_native(self):
    self.scenario('windows = False\n' + ENTRY)

  def test_entry_windows(self):
    self.scenario('windows = True\n' + ENTRY)

  def test_native_failures(self):
    for allocation in (False, True):
      for recursive in (False, True):
        for step in range(1, 4 if recursive else 5):
          with self.subTest(step=step, allocation=allocation, recursive=recursive):
            self.scenario('step = %r\nallocation = %r\nrecursive = %r\n'
                % (step, allocation, recursive) + NATIVE)

  def test_signal_before_wait_is_bounded(self):
    for registry in (False, True):
      with self.subTest(registry=registry):
        self.scenario('registry = %r\nbefore = True\n' % registry + WAIT)

  def test_signal_during_wait_is_bounded(self):
    for registry in (False, True):
      with self.subTest(registry=registry):
        self.scenario('registry = %r\nbefore = False\n' % registry + WAIT)

  def test_registry_insertion_failure(self):
    self.scenario('step = 8\nallocation = True\nrecursive = False\n' + NATIVE)

  def test_replacement_release_allocation(self):
    self.scenario('step = 7\nallocation = True\nrecursive = True\n' + NATIVE)

  def test_acquisition_rollback(self):
    for recursive in (False, True):
      self.scenario('step = 9\nallocation = False\nrecursive = %r\n'
          % recursive + NATIVE)

  def test_open_audit(self):
    self.scenario(AUDIT)


if __name__ == '__main__':
  unittest.main()
