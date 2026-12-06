'''Issue #372: wait includes LLVM hot compilation and publication.'''
import cytest # from ./lib; must be first
import os
import subprocess
import sys
import unittest
from curry.backends.cxx import llvmjit


PREAMBLE = r'''
import contextlib
import os
from pathlib import Path
import tempfile
import sys
import threading
from unittest import mock
import curry
from curry.backends.cxx import curryrtbindings as rt, llvmjit
os.environ['SPRITE_JIT_THRESHOLD'] = '1'

def load(directory, name='WaitDemo'):
  source = Path(directory) / (name + '.curry')
  source.write_text('module ' + name + ' where\nf :: Bool -> Bool\nf x = x\n',
      encoding='ascii')
  return curry.import_(str(source))

def launch(action):
  done, errors = threading.Event(), []
  def run():
    try:
      action()
    except BaseException as error:
      errors.append(error)
    finally:
      done.set()
  thread = threading.Thread(target=run, daemon=True)
  thread.start()
  return thread, done, errors

def joined(job):
  thread, done, errors = job
  assert done.wait(60), 'wait did not finish'
  thread.join(60)
  assert not thread.is_alive(), 'worker did not exit'
  assert not errors, errors

def launch_wait(action=curry.wait):
  # Each launch acknowledges its own snapshot before the next launch/operation.
  # The wrapper signals only after the native binding returned its observations.
  snapped = threading.Event()
  snapshot = rt.icurry_hot_snapshot
  def observe(state):
    result = snapshot(state)
    snapped.set()
    return result
  with mock.patch.object(rt, 'icurry_hot_snapshot', observe):
    job = launch(action)
    assert snapped.wait(60), 'waiter did not acknowledge its snapshot'
  return job

@contextlib.contextmanager
def held_dequeue():
  entered, release, left = (threading.Event() for _ in range(3))
  def held():
    entered.set()
    assert release.wait(60), 'dequeue hold timed out'
    left.set()
    return []
  with mock.patch.object(rt, 'icurry_take_hot', held):
    assert entered.wait(60), 'worker did not acknowledge dequeue hold'
    try:
      yield release
    finally:
      release.set()
      assert left.wait(60), 'worker did not leave dequeue hold'

@contextlib.contextmanager
def held_batch():
  entered, release, finished = (threading.Event() for _ in range(3))
  original = llvmjit._compile_groups_locked
  def held(*args, **kwargs):
    entered.set()
    assert release.wait(60), 'publication hold timed out'
    try:
      return original(*args, **kwargs)
    finally:
      finished.set()
  with mock.patch.object(llvmjit, '_compile_groups_locked', held):
    try:
      yield entered, release, finished
    finally:
      release.set()
      if entered.is_set():
        assert finished.wait(60), 'compilation did not finish'
      llvmjit._stop_hot_tier()

curry.reset(interpret='all', jit='hot', jit_backend='llvm')
'''


class TestIssue372(cytest.TestCase):
  @classmethod
  def setUpClass(cls):
    if not llvmjit.available():
      raise unittest.SkipTest('the JIT is unavailable in this installation')

  def scenario(self, code):
    env = dict(os.environ)
    env.pop('SPRITE_INTERPRETER_FLAGS', None)
    result = subprocess.run([sys.executable, '-c', PREAMBLE + code],
        env=env, capture_output=True, text=True, timeout=300)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    self.assertEqual(result.stdout.splitlines()[-1:], ['ok'])

  def test_01_issue_reproducer(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  with held_batch() as (entered, release, finished):
    module = load(directory)
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60), 'hot thread did not enter compilation'
    jobs = [launch_wait(), launch_wait(lambda: curry.wait(module))]
    try:
      for job in jobs:
        # timing-ok: the barrier must remain blocked while publication is held.
        assert not job[1].wait(.1), 'wait returned while compilation was held'
      assert curry.eval(module.f(True)).one() is True
      assert not finished.is_set()
      assert curry.stats()['swapped'] == 0
    finally:
      release.set()
      for job in jobs:
        joined(job)
    assert finished.wait(60), 'held wrapper did not finish'
    assert list(Path(directory).rglob('*.jit')), 'publication missing'
    assert curry.eval(module.f(True)).one() is True
    assert rt.icurry_is_jit(module.f.info), 'next evaluation did not apply swap'
print('ok')
''')

  def test_publication_and_unrelated_module(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  other = load(directory, 'OtherWait')
  entered, release = threading.Event(), threading.Event()
  original = llvmjit._CachedModule.store
  def store(context, *args, **kwargs):
    if context.name == 'WaitDemo':
      entered.set()
      assert release.wait(60)
    return original(context, *args, **kwargs)
  with mock.patch.object(llvmjit._CachedModule, 'store', store):
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60)
    jobs = [launch_wait(), launch_wait(lambda: curry.wait(module))]
    try:
      # No metadata or JIT lock is needed to wait for an idle other module.
      joined(launch(lambda: curry.wait(other)))
      for job in jobs:
        # timing-ok: publication is held, so both barriers must remain blocked.
        assert not job[1].wait(.1)
    finally:
      release.set()
      for job in jobs:
        joined(job)
  assert list(Path(directory).rglob('*.jit'))
print('ok')
''')

  def test_refused_local_publication_waits_for_private_cache(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  os.environ['SPRITE_JIT_CACHE'] = str(Path(directory) / 'private')
  module = load(directory)
  context = llvmjit._jit.modules[rt.icurry_address(module.f.info)]
  entered, release, refused = (threading.Event() for _ in range(3))
  replace = os.replace
  def publish(source, destination):
    if os.fspath(destination) == context.local:
      refused.set()
      raise PermissionError('test local publication refusal')
    if os.fspath(destination) == context.private:
      assert refused.is_set(), 'private store did not follow local refusal'
      entered.set()
      assert release.wait(60), 'private publication hold timed out'
    return replace(source, destination)
  with mock.patch.object(os, 'replace', publish):
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60), 'private publication was not reached'
    jobs = [launch_wait(), launch_wait(lambda: curry.wait(module))]
    try:
      assert not os.path.exists(context.private)
      for job in jobs:
        # timing-ok: both snapshots include the held private publication.
        assert not job[1].wait(.1)
    finally:
      release.set()
      for job in jobs:
        joined(job)
  assert not os.path.exists(context.local)
  assert os.path.exists(context.private)
  objects = llvmjit._read_cache(context.private, context.key)
  try:
    assert {records[0][0] for records, _ in objects} == {'WaitDemo.f'}
  finally:
    objects.close()
  assert curry.eval(module.f(True)).one() is True
  assert rt.icurry_is_jit(module.f.info)
print('ok')
''')

  def test_completion_groups_in_same_dequeue(self):
    for uncached in (False, True):
      with self.subTest(uncached=uncached):
        self.scenario('uncached = %r\n' % uncached + r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  other = load(directory, 'OtherWait')
  entered, release = threading.Event(), threading.Event()
  own_compiled = threading.Event()
  own_address = rt.icurry_address(module.f.info)
  other_address = rt.icurry_address(other.f.info)
  compile_batch = llvmjit._JIT.compile_batch
  def batch(jit, items, *args, **kwargs):
    if any(rt.icurry_address(info) == other_address for info, _ in items):
      entered.set()
      assert release.wait(60)
    result = compile_batch(jit, items, *args, **kwargs)
    if any(rt.icurry_address(info) == own_address for info, _ in items):
      own_compiled.set()
    return result
  with mock.patch.object(llvmjit._JIT, 'compile_batch', batch), \
      mock.patch.object(llvmjit, 'BATCH_SIZE', 1 if uncached else llvmjit.BATCH_SIZE):
    with held_dequeue():
      if uncached:
        # Remove both sources of cached ownership/name information.
        with llvmjit._lock:
          for mod in (module, other):
            for symbol in getattr(mod, '.symbols').values():
              address = rt.icurry_address(symbol.info)
              llvmjit._jit.modules.pop(address, None)
              llvmjit._jit.names.pop(address, None)
      assert curry.eval(module.f(True)).one() is True
      assert curry.eval(other.f(True)).one() is True
      snapshot = rt.icurry_hot_snapshot(curry._interpreter_._its)
      assert len(snapshot) >= 2
      jobs = [launch_wait(lambda: curry.wait(module)), launch_wait()]
      assert not own_compiled.is_set()
      for job in jobs:
        # timing-ok: acknowledged snapshots include A before its compilation.
        assert not job[1].wait(.1)
    try:
      assert entered.wait(60)
      assert own_compiled.is_set()
      if uncached:
        # timing-ok: A shares completion with the held uncached batch of B.
        assert not jobs[0][1].wait(.1)
      else:
        joined(jobs[0])
      # timing-ok: the global barrier includes the held batch of B.
      assert not jobs[1][1].wait(.1)
    finally:
      release.set()
      for job in jobs:
        joined(job)
  assert curry.eval(module.f(True)).one() is True
  assert rt.icurry_is_jit(module.f.info)
  assert rt.icurry_is_jit(other.f.info)
print('ok')
''')

  def test_snapshot_excludes_later_hot_work(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  other = load(directory, 'LaterWait')
  entered, release, later, finish_later = (threading.Event() for _ in range(4))
  original = llvmjit._compile_groups_locked
  calls = []
  def held(*args, **kwargs):
    calls.append(1)
    event, resume = (entered, release) if len(calls) == 1 else (later, finish_later)
    event.set()
    assert resume.wait(60)
    return original(*args, **kwargs)
  with mock.patch.object(llvmjit, '_compile_groups_locked', held):
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60)
    job = launch_wait()
    try:
      assert curry.eval(other.f(True)).one() is True
      release.set()
      assert later.wait(60)
      joined(job)
      assert not finish_later.is_set()
    finally:
      release.set()
      finish_later.set()
      joined(job)
      curry.wait()
print('ok')
''')

  def test_stopped_failed_and_retired_work(self):
    for case in ('stopped', 'never_started', 'failed', 'reset', 'queued_reset', 'dead'):
      with self.subTest(case=case):
        self.scenario('case = %r\n' % case + r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  if case in ('stopped', 'never_started'):
    with held_dequeue():
      llvmjit._stop_hot_tier()
      assert curry.eval(module.f(True)).one() is True
      queued = rt.icurry_hot_snapshot(curry._interpreter_._its)
      assert queued and not rt.icurry_hot_pending(queued, include_queued=False)
      if case == 'never_started':
        with mock.patch.object(llvmjit, '_hot_thread', None):
          joined(launch(curry.wait))
      else:
        joined(launch(curry.wait))
      assert rt.icurry_hot_pending(queued), 'wait discarded queued work'
      assert rt.icurry_hot_snapshot(curry._interpreter_._its)
      llvmjit.start_hot_tier(curry._interpreter_._its, 1)
    curry.wait()
    assert not rt.icurry_hot_pending(queued)
    assert curry.eval(module.f(True)).one() is True
    assert rt.icurry_is_jit(module.f.info), 'restart did not compile retained work'
  elif case == 'failed':
    with mock.patch.object(llvmjit, '_compile_groups_locked', side_effect=RuntimeError('batch failed')):
      assert curry.eval(module.f(True)).one() is True
      joined(launch(curry.wait))
      assert llvmjit.statistics()['errors'] >= 1
  elif case == 'reset':
    with held_batch() as (entered, release, finished):
      assert curry.eval(module.f(True)).one() is True
      assert entered.wait(60)
      # The worker holds old tickets, but has not acquired the JIT lock.
      old = rt.icurry_hot_snapshot(curry._interpreter_._its)
      job = launch_wait()
      curry.reset(interpret='all', jit='hot', jit_backend='llvm')
      joined(job)
      assert not rt.icurry_hot_pending(old)
      joined(launch(curry.wait))
      assert not finished.is_set()
  elif case == 'queued_reset':
    with held_dequeue():
      assert curry.eval(module.f(True)).one() is True
      old = rt.icurry_hot_snapshot(curry._interpreter_._its)
      assert old
      curry.reset(interpret='all', jit='hot', jit_backend='llvm')
      joined(launch(curry.wait))
      assert not rt.icurry_hot_pending(old)
  else:
    with mock.patch.object(llvmjit, '_compile_groups_locked', side_effect=SystemExit):
      assert curry.eval(module.f(True)).one() is True
      llvmjit._hot_thread.join(60)
      assert not llvmjit._hot_thread.is_alive()
    other = load(directory, 'AfterFailure')
    assert curry.eval(other.f(True)).one() is True
    joined(launch(curry.wait))
    assert rt.icurry_hot_snapshot(curry._interpreter_._its), 'dead-worker wait discarded work'
print('ok')
''')

  def test_stopped_tier_waits_for_taken_work(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  entered, release = threading.Event(), threading.Event()
  compile_groups = llvmjit._compile_groups
  def held(*args, **kwargs):
    entered.set()
    assert release.wait(60)
    return compile_groups(*args, **kwargs)
  with mock.patch.object(llvmjit, '_compile_groups', held):
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60), 'worker did not take ticket'
    llvmjit._stop_hot_tier()
    job = launch_wait()
    try:
      # timing-ok: stopped but taken work still has a live consumer.
      assert not job[1].wait(.1)
    finally:
      release.set()
      joined(job)
print('ok')
''')

  def test_dropped_last_consumer_completes_snapshot(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  take = rt.icurry_take_hot
  with held_dequeue():
    assert curry.eval(module.f(True)).one() is True
    observations = rt.icurry_hot_snapshot(curry._interpreter_._its)
    job = launch_wait()
    assert rt.icurry_hot_pending(observations)
    tickets = take()
    assert tickets and rt.icurry_hot_pending(observations)
    del tickets
    joined(job)
    assert not rt.icurry_hot_pending(observations)
print('ok')
''')

  def test_stopped_wait_preserves_other_interpreter(self):
    self.scenario(r'''
from curry.interpreter import Interpreter
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  other = Interpreter(flags=dict(interpret='all', jit='hot', jit_backend='llvm'))
  peer = other.import_(str(Path(directory) / 'WaitDemo.curry'), is_sourcefile=True)
  with held_dequeue():
    llvmjit._stop_hot_tier()
    assert curry.eval(module.f(True)).one() is True
    assert other.eval(peer.f(True)).one() is True
    first = rt.icurry_hot_snapshot(curry._interpreter_._its)
    second = rt.icurry_hot_snapshot(other._its)
    assert first and second and first != second
    joined(launch(lambda: curry.wait(module)))
    assert rt.icurry_hot_pending(first) and rt.icurry_hot_pending(second)
    assert first == rt.icurry_hot_snapshot(curry._interpreter_._its)
    assert second == rt.icurry_hot_snapshot(other._its)
    llvmjit.start_hot_tier(curry._interpreter_._its, 1)
  curry.wait()
  llvmjit.wait(other._its)
  assert not rt.icurry_hot_pending(first) and not rt.icurry_hot_pending(second)
  assert curry.eval(module.f(True)).one() is True
  assert other.eval(peer.f(True)).one() is True
  assert rt.icurry_is_jit(module.f.info) and rt.icurry_is_jit(peer.f.info)
print('ok')
''')

  def test_split_optimizer_batches_finish_after_publication(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  source = Path(directory) / 'SplitWait.curry'
  count = llvmjit.BATCH_SIZE + 1
  source.write_text('module SplitWait where\n' + ''.join(
      'f%d :: Bool -> Bool\nf%d x = x\n' % (i, i) for i in range(count)), encoding='ascii')
  module = curry.import_(str(source))
  entered, release = threading.Event(), threading.Event()
  original = llvmjit._JIT.compile_batch
  batches = []
  def compile_batch(jit, items, *args, **kwargs):
    if any(rt.icurry_address(info) in addresses for info, _ in items):
      batches.append(len(items))
      if len(batches) == 2:
        entered.set()
        assert release.wait(60)
    return original(jit, items, *args, **kwargs)
  addresses = {rt.icurry_address(getattr(module, 'f%d' % i).info) for i in range(count)}
  with mock.patch.object(llvmjit._JIT, 'compile_batch', compile_batch):
    with held_dequeue():
      for i in range(count):
        assert curry.eval(getattr(module, 'f%d' % i)(True)).one() is True
      jobs = [launch_wait(), launch_wait(lambda: curry.wait(module))]
    try:
      assert entered.wait(60)
      for job in jobs:
        # timing-ok: a later optimizer batch of the selected module is held.
        assert not job[1].wait(.1)
    finally:
      release.set()
      for job in jobs:
        joined(job)
  assert batches == [llvmjit.BATCH_SIZE, 1], batches
  assert list(Path(directory).rglob('*.jit'))
print('ok')
''')

  @cytest.posix_only('requires os.fork and POSIX child status')
  def test_publication_keeps_fork_activity_until_worker_finally(self):
    self.scenario(r'''
import signal
with tempfile.TemporaryDirectory() as directory:
  module = load(directory)
  entered, release, finished = (threading.Event() for _ in range(3))
  info, finish = llvmjit.logger.info, rt.icurry_finish_hot
  def held(message, *args, **kwargs):
    if message.startswith('jit hot: compiled'):
      entered.set()
      assert release.wait(60), 'post-publication logger hold timed out'
    return info(message, *args, **kwargs)
  def finish_hot(tickets):
    finish(tickets)
    finished.set()
  with mock.patch.object(llvmjit.logger, 'info', held), \
       mock.patch.object(rt, 'icurry_finish_hot', finish_hot):
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60)
    try:
      curry.wait(module)
      curry.wait()
      assert not finished.is_set(), 'worker reached finally before fork'
      assert list(Path(directory).rglob('*.jit'))
      child = os.fork()
      if child == 0:
        try:
          curry.wait()
        except curry.exceptions.ForkError:
          os._exit(0)
        except BaseException:
          os._exit(2)
        os._exit(1)
      def reap():
        _, status = os.waitpid(child, 0)
        assert os.waitstatus_to_exitcode(status) == 0, status
      job = launch(reap)
      try:
        joined(job)
      finally:
        if not job[1].is_set():
          os.kill(child, signal.SIGKILL)
          joined(job)
    finally:
      release.set()
      assert finished.wait(60), 'worker finally did not finish'
print('ok')
''')

  def test_wait_while_evaluating_and_from_primitive(self):
    for inside in (False, True):
      with self.subTest(inside=inside):
        self.scenario('inside = %r\n' % inside + r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  entered_callback, leave_callback = threading.Event(), threading.Event()
  def callback():
    entered_callback.set()
    if inside:
      curry.wait()
    else:
      assert leave_callback.wait(60)
    return True
  rt.register_primitive('WaitCallback.pulse', 0, callback)
  callback_module = curry.compile('pulse :: Bool\npulse external\n', name='WaitCallback')
  module = load(directory)
  with held_batch() as (entered, release, finished):
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60)
    start = launch_wait if inside else launch
    evaluation = start(lambda: curry.eval(callback_module.pulse).one())
    assert entered_callback.wait(60)
    job = evaluation if inside else launch_wait()
    try:
      # timing-ok: the callback or second-thread wait includes the held batch.
      assert not job[1].wait(.1)
      release.set()
      joined(job)
      if not inside:
        assert not evaluation[1].is_set(), 'evaluation unexpectedly released heap'
    finally:
      release.set()
      leave_callback.set()
      joined(evaluation)
      joined(job)
print('ok')
''')

  def test_inactive_modes_and_idle_do_not_sleep(self):
    self.scenario(r'''
from curry.backends.cxx import jit, tiered
sleep = llvmjit.time.sleep
def idle_sleep(seconds):
  if threading.current_thread() is threading.main_thread():
    raise AssertionError('idle wait slept')
  return sleep(seconds)
for tier in ('off', 'eager', 'hot'):
  curry.reset(interpret='all', jit=tier, jit_backend='llvm')
  with mock.patch.object(llvmjit.time, 'sleep', idle_sleep):
    curry.wait()
# Simulate auto selection without llvmlite and without a C++ compiler.
import importlib
real_import = importlib.import_module
def missing(name, *args, **kwargs):
  if name == 'llvmlite':
    raise ImportError('test installation without llvmlite')
  return real_import(name, *args, **kwargs)
with mock.patch.object(jit.importlib, 'import_module', missing), \
     mock.patch.object(jit.config, 'cxx_tool', return_value=None):
  curry.reset(interpret='all', jit='hot', jit_backend='auto')
  assert curry._interpreter_._jit_backend is None
  with mock.patch.object(llvmjit, 'wait', side_effect=AssertionError('LLVM wait entered')):
    curry.wait()
print('ok')
''')

  def test_worker_callback_rejects_self_wait(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  original = llvmjit._compile_groups
  rejected = threading.Event()
  def callback(*args, **kwargs):
    try:
      curry.wait()
    except curry.exceptions.ReentrancyError as error:
      assert str(error) == 'the LLVM hot worker cannot wait for its own work'
      rejected.set()
    else:
      raise AssertionError('hot worker accepted its own wait')
    return original(*args, **kwargs)
  with mock.patch.object(llvmjit, '_compile_groups', callback):
    assert curry.eval(module.f(True)).one() is True
    joined(launch(curry.wait))
    assert rejected.is_set()
print('ok')
''')

  def test_failed_dequeue_preserves_orphaned_tickets(self):
    self.scenario(r'''
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  module = load(directory)
  take, taken = rt.icurry_take_hot, []
  def fail():
    work = take()
    if work:
      taken.extend(work)
      raise SystemExit
    return work
  with held_dequeue() as release:
    with mock.patch.object(rt, 'icurry_take_hot', fail):
      assert curry.eval(module.f(True)).one() is True
      release.set()
      llvmjit._hot_thread.join(60)
      assert not llvmjit._hot_thread.is_alive()
  observed = rt.icurry_hot_snapshot(curry._interpreter_._its)
  assert taken and rt.icurry_hot_pending(observed)
  joined(launch(curry.wait))
  assert rt.icurry_hot_pending(observed), 'wait changed orphaned work'
  taken.clear()
  assert not rt.icurry_hot_pending(observed), 'last consumer did not finish observation'
print('ok')
''')

  @cytest.posix_only('requires os.fork and POSIX child status')
  def test_fork_idle_and_busy(self):
    self.scenario(r'''
import signal
import time
def child_wait(busy):
  pid = os.fork()
  if pid == 0:
    try:
      try:
        curry.wait()
        assert not busy, 'busy child accepted wait'
      except curry.exceptions.ForkError:
        assert busy, 'idle child rejected wait'
    except BaseException:
      os._exit(1)
    os._exit(0)
  deadline = time.monotonic() + 60
  while True:
    done, status = os.waitpid(pid, os.WNOHANG)
    if done:
      assert os.waitstatus_to_exitcode(status) == 0
      return
    if time.monotonic() > deadline:
      os.kill(pid, signal.SIGKILL)
      os.waitpid(pid, 0)
      raise AssertionError('child wait hung')
    time.sleep(.01)
with held_dequeue():
  child_wait(False)
with tempfile.TemporaryDirectory() as directory:
  with held_batch() as (entered, release, finished):
    module = load(directory)
    assert curry.eval(module.f(True)).one() is True
    assert entered.wait(60)
    child_wait(True)
print('ok')
''')

  @cytest.posix_only('Windows can retain mapped image or AOT files after publication')
  def test_source_directory_removal(self):
    self.scenario(r'''
import errno
import shutil
for use_wait in (False, True):
  curry.reset(interpret='all', jit='hot', jit_backend='llvm')
  directory = tempfile.mkdtemp()
  entered, release, finished, armed = (threading.Event() for _ in range(4))
  take = rt.icurry_take_hot
  parked = threading.Event()
  def deferred_take():
    parked.set()
    return take() if armed.is_set() else []
  makedirs, rmdir, store = os.makedirs, os.rmdir, llvmjit._CachedModule.store
  def hold(path, *args, **kwargs):
    if threading.current_thread() is llvmjit._hot_thread and not entered.is_set():
      entered.set()
      assert release.wait(60)
    return makedirs(path, *args, **kwargs)
  def publishing(*args, **kwargs):
    try:
      return store(*args, **kwargs)
    finally:
      finished.set()
  def remove(path, *args, **kwargs):
    if os.fspath(path) == directory:
      # Recreate the product directory after rmtree has traversed it.
      release.set()
      assert finished.wait(60)
    return rmdir(path, *args, **kwargs)
  try:
    # Distinct names prevent the control's native generation serving this run.
    module = load(directory, 'WaitRemoval' if use_wait else 'RaceRemoval')
    with mock.patch.object(os, 'makedirs', hold), \
         mock.patch.object(os, 'rmdir', remove), \
         mock.patch.object(llvmjit._CachedModule, 'store', publishing), \
         mock.patch.object(rt, 'icurry_take_hot', deferred_take):
      assert parked.wait(60), 'worker did not acknowledge deferred dequeue'
      assert curry.eval(module.f(True)).one() is True
      armed.set()
      assert entered.wait(60), ('publication hold not entered', use_wait)
      if use_wait:
        job = launch_wait()
        try:
          # timing-ok: wait must cover the held writer before removal.
          assert not job[1].wait(.1)
        finally:
          release.set()
          joined(job)
        shutil.rmtree(directory)
        assert not os.path.exists(directory)
      else:
        try:
          shutil.rmtree(directory)
        except OSError as error:
          assert error.errno in (errno.ENOTEMPTY, errno.EEXIST), error
        else:
          raise AssertionError('control removal did not race publication')
  finally:
    release.set()
    curry.wait()
    if os.path.exists(directory):
      shutil.rmtree(directory)
print('ok')
''')


if __name__ == '__main__':
  unittest.main()
