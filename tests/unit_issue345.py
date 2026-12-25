'''Issue #345: interrupted product-lock exit releases every resource.'''
import cytest # from ./lib; must be first
import tempfile, unittest


FIXTURE = r'''
import concurrent.futures, contextlib, errno, os, pathlib, signal, sys
import itertools, tempfile, threading
from unittest import mock
import curry
from curry.tools.repl import commands
from curry.tools.repl.repl import REPL
from curry.toolchain import _productlock, _frontend, _findcurry

@contextlib.contextmanager
def fixture(case, literate=False):
  requested = dict(item.split(':', 1) for item in
      os.environ.get('SPRITE_INTERPRETER_FLAGS', '').split(',') if ':' in item)
  interpret = requested.get('interpret', 'new')
  # The current REPL explicitly rejects reload under interpret:off.
  if globals().get('mode') == 'reload':
    interpret = 'all'
  curry.reset(interpret=interpret, jit='off')
  interp = cytest.raw.interp()
  # The parent removes any Windows DLLs after this child releases its mappings.
  with tempfile.TemporaryDirectory(dir=WORK_ROOT,
      ignore_cleanup_errors=sys.platform == 'win32') as directory:
    root = pathlib.Path(directory)
    caller, source = root / 'caller', root / 'source'
    caller.mkdir()
    source.mkdir()
    # A process retains compiled objects across resets: each case owns names.
    probe = 'Probe' + globals().get('MODULE_TAG', '') + case
    for role in ('LaterLocal', 'LaterThread', 'ResetLocal', 'ResetThread'):
      name = role + probe
      for folder, value in ((caller, 11), (source, 22)):
        (folder / (name + '.curry')).write_text(
            'module %s where\nvalue :: Int\nvalue = %d\n' % (name, value),
            encoding='ascii')
    path = source / (probe + ('.lcurry' if literate else '.curry'))
    text = 'module %s where\nvalue :: Int\nvalue = 1\n' % probe
    path.write_text(''.join('> ' + line + '\n' for line in text.splitlines())
        if literate else text, encoding='ascii')
    curry.path.insert(0, str(caller))
    yield interp, caller, source, path

def parents(frame):
  frame = frame.f_back
  while frame:
    yield frame
    frame = frame.f_back

@contextlib.contextmanager
def inject(function, target, when=lambda frame: True, outer=False):
  error = KeyboardInterrupt('injected context exit')
  # Traced context generators yield once and succeed before injection.
  fired, active, resumed = [], set(), set()
  def trace(frame, event, arg):
    if frame.f_code is function.__code__:
      if event == 'call':
        if frame in active:
          resumed.add(frame)
        active.add(frame)
      elif event == 'return' and frame in resumed:
        resumed.remove(frame)
        active.remove(frame)
    if (frame.f_code is function.__code__ and event == 'line'
        and frame.f_lineno == target and when(frame)
        and (not outer or len(active) == 1)):
      fired.append(dict(frame.f_locals))
      sys.settrace(None)
      raise error
    return trace
  previous = sys.gettrace()
  try:
    sys.settrace(trace)
    try:
      yield fired
    except KeyboardInterrupt as caught:
      assert caught is error, repr(caught)
    else:
      raise AssertionError('interrupt did not propagate')
  finally:
    sys.settrace(previous)
    active.clear()
    resumed.clear()
  assert len(fired) == 1, fired

recoveries = itertools.count()

def public_recovery(path):
  assert curry.eval(curry.term(True)).one() is True
  curry.reset(interpret=curry.flags['interpret'], jit='off')
  if path.suffix == '.lcurry':
    # Literate imports compile in fresh temporary directories on every call.
    # Each recovery probe therefore needs its own name, even within one case.
    original = path
    path = path.with_name('Recovery%d%s.lcurry' % (next(recoveries), path.stem))
    path.write_text(original.read_text(encoding='ascii').replace(
        'module %s where' % original.stem, 'module %s where' % path.stem),
        encoding='ascii')
  assert curry.import_(path).__name__ == path.stem
'''


PRODUCT = r'''
# Exercise the Windows control flow on POSIX with a real advisory lock.
# Windows runs this branch with its own msvcrt locking implementation.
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

def relevant(frame):
  return (pathlib.Path(frame.f_locals['filename']).name == path.stem + '.img' and
      (mode == 'import' or any(parent.f_code is commands.cmdReload.__code__
          for parent in parents(frame))))

def action(path):
  if mode == 'reload':
    repl = REPL([])
    commands.load(repl, str(path))
    repl.args = []
    path.write_text(path.read_text().replace('value = 1', 'value = 2'), encoding='ascii')
    return lambda: commands.cmdReload(repl)
  return lambda: curry.import_(path)

# Discover the executed cleanup boundaries after the generator's yield.
# This covers conditions and registry bookkeeping as well as release calls,
# without tying the regression to the spelling of the implementation.
boundaries, entered, resumed = [], set(), set()
# Discovery assumes a successful single-yield context.
# A second call for the same frame resumes this single-yield context manager.
# Keep frames themselves so a later invocation cannot reuse a recorded id.
def record(frame, event, arg):
  if frame.f_code is function.__code__ and relevant(frame):
    if event == 'call':
      if frame in entered:
        resumed.add(frame)
      entered.add(frame)
    if event == 'line' and frame in resumed:
      if frame.f_lineno not in boundaries:
        boundaries.append(frame.f_lineno)
    if event == 'return' and frame in resumed:
      resumed.remove(frame)
      entered.remove(frame)
  return record
with fixture('Discovery') as (interp, caller, source, path):
  run = action(path)
  previous = sys.gettrace()
  try:
    sys.settrace(record)
    run()
  finally:
    sys.settrace(previous)
    entered.clear()
    resumed.clear()
assert boundaries, 'no product-lock cleanup boundaries found'

if signal_step:
  boundaries = boundaries[:1]
for target in boundaries:
  with fixture('Exit%d' % target) as (interp, caller, source, path):
    run = action(path)
    descriptors = set(_productlock._descriptors)
    if signal_step:
      fired = []
      def arm(frame, event, arg):
        if (frame.f_code is function.__code__ and event == 'line'
            and frame.f_lineno == target and relevant(frame)):
          fired.append(dict(frame.f_locals))
          sys.settrace(None)
          lock = frame.f_locals['mutex'] if signal_step == 'mutex' else _productlock._registry_lock
          lock._signal_at_transition('release', signal.SIGINT)
        return arm
      previous = sys.gettrace()
      try:
        sys.settrace(arm)
        try:
          run()
        except KeyboardInterrupt:
          pass
        else:
          raise AssertionError('native release interrupt did not propagate')
      finally:
        sys.settrace(previous)
      assert len(fired) == 1, fired
    else:
      with inject(function, target, relevant) as fired:
        run()
    saved = fired[0]
    filename, lockpath = saved['filename'], saved['path']
    assert lockpath not in _productlock._local.held, ('held entry', target)
    assert lockpath not in _productlock._locks, ('registry entry', target)
    assert _productlock._descriptors == descriptors, ('descriptor registry', target)
    try:
      os.fstat(saved['fd'])
    except OSError as error:
      assert error.errno == errno.EBADF, error
    else:
      raise AssertionError('file descriptor leaked')
    public_recovery(path)
    with mock.patch.object(_productlock, '_open', wraps=_productlock._open) as opened:
      with _productlock.locked(filename):
        pass
      assert opened.call_count == 1, ('process lock bypassed', target)
    ready, proceed, attempted, done = (threading.Event() for _ in range(4))
    outcome = []
    def other():
      ready.set()
      assert proceed.wait(30), 'start event timed out'
      attempted.set()
      with _productlock.locked(filename):
        outcome.append('acquired')
      done.set()
    thread = threading.Thread(target=other, daemon=True)
    thread.start()
    assert ready.wait(30), 'ready event timed out'
    proceed.set()
    assert attempted.wait(30), 'attempt event timed out'
    assert done.wait(30), ('another thread blocked', target)
    thread.join(30)
    assert not thread.is_alive()
    assert outcome == ['acquired'], outcome
print('all product cleanup boundaries passed', len(boundaries))
'''


HANDLER_WORKER = r'''
with fixture('Handler') as (interp, caller, source, path):
  ready, proceed, done = (threading.Event() for _ in range(3))
  def worker():
    ready.set()
    assert proceed.wait(20)
    with _productlock.locked(str(path)):
      pass
    done.set()
  thread = threading.Thread(target=worker, daemon=True)
  thread.start()
  assert ready.wait(20)
  handled = []
  def handler(signum, frame):
    proceed.set()
    assert done.wait(10), 'signal handler blocked behind cleanup mutex'
    handled.append(True)
    raise KeyboardInterrupt
  previous = signal.signal(signal.SIGINT, handler)
  try:
    try:
      with _productlock.locked(str(path)):
        key = os.path.realpath(_productlock.lockfile(str(path)))
        _productlock._locks[key][0]._signal_at_transition('release', signal.SIGINT)
    except KeyboardInterrupt:
      pass
    else:
      raise AssertionError('pending interrupt did not propagate')
  finally:
    signal.signal(signal.SIGINT, previous)
  thread.join(20)
  assert not thread.is_alive()
  assert handled == [True]
  assert key not in _productlock._locks
print('handler and worker completed')
'''


def run_child(code, tag='345'):
  with tempfile.TemporaryDirectory() as work:
    return cytest.run_in_subprocess(
        'import cytest\nMODULE_TAG = %r\nWORK_ROOT = %r\n' % (tag, work) + FIXTURE + code,
        timeout=240, address_space=2 << 30)


class TestIssue345(cytest.TestCase):
  def scenario(self, windows, mode, signal_step=None):
    result = run_child('windows = %r\nmode = %r\nsignal_step = %r\n'
        % (windows, mode, signal_step) + PRODUCT)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_handler_waits_for_worker(self):
    result = run_child(HANDLER_WORKER)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_import_native(self):
    self.scenario(False, 'import')

  def test_reload_native(self):
    self.scenario(False, 'reload')

  def test_import_windows(self):
    self.scenario(True, 'import')

  def test_reload_windows(self):
    self.scenario(True, 'reload')

  def test_signal_during_native_release(self):
    for windows in (False, True):
      for mode in ('import', 'reload'):
        for step in ('mutex', 'registry'):
          with self.subTest(windows=windows, mode=mode, step=step):
            self.scenario(windows, mode, step)


if __name__ == '__main__':
  unittest.main()
