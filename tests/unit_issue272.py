'''Counted exits reach the collector without changing the schedule (#272).'''
import cytest # from ./lib; must be first
import json, os, unittest
from unittest import mock


SETUP = r'''
import curry, json
curry.reset(backend='cxx', jit='off', rotation='steps:65536')
m = curry.compile("""module RestartSafepoint where
import Control.SetFunctions
bound :: Int
bound = 1 + (id $## ((x =:= 41) &> x)) where x free
private :: Int
private = narrow x `seq` (const 42 $## (const x :: Bool -> Bool))
  where x free
narrow :: Bool -> Int
narrow True = 1
narrow False = 2
substitution :: Int
substitution = (x =:= 41) &> (1 + x) where x free
normal :: [Int]
normal = (x =:= 41) &> [x] where x free
capsule :: Int
capsule = head (sortValues (set0 bound))
nested :: Int
nested = head (sortValues (set0 capsule))
rotateValues :: Int -> Int
rotateValues x = (x + 2) ? (x + 1)
rotateCapsule :: [Int]
rotateCapsule = valuesOf (set1 rotateValues 0)
rotateOuter :: [Int]
rotateOuter = rotateCapsule ? [3]
rotateNested :: [[Int]]
rotateNested = valuesOf (set0 rotateCapsule)
""")
'''

CHILD = SETUP + r'''
results = {}
for name in ('bound', 'private', 'substitution', 'normal', 'capsule', 'nested'):
  before = curry.stats()
  values = list(curry.eval(getattr(m, name)))
  after = curry.stats()
  results[name] = dict(values=values, **{
      key: after[key] - before[key] for key in ('steps', 'forks', 'collections')})
print(json.dumps(results))
'''


class TestRestartSafepoint(cytest.TestCase):
  def run_child(self, code, stress):
    # Leave interpret to the runner; children are bounded on every platform.
    with mock.patch.dict(os.environ, {'SPRITE_GC_STRESS': str(stress)}):
      proc = cytest.run_in_subprocess(code, timeout=120)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    return json.loads(proc.stdout)

  def test_rotation_collections(self):
    # The fork queues two id steps, each of which returns a final value.
    # Both rotations must collect before either value leaves the scheduler.
    code = r'''
import cytest, curry, json
curry.reset(backend='cxx', jit='off', rotation='steps:1')
p = curry.import_('Prelude')
goal = cytest.raw.expr(cytest.raw.choice([p.id, 1], [p.id, 2]))
before = curry.stats()
values = [int(str(value)) for value in cytest.raw.values(goal)]
after = curry.stats()
print(json.dumps(dict(values=values, **{
    key: after[key] - before[key] for key in ('steps', 'forks', 'collections')})))
'''
    for stress in ('0', '1'):
      with self.subTest(stress=stress):
        result = self.run_child(code, stress)
        print('rotation', stress, result)
        self.assertEqual(result['values'], [1, 2])
        self.assertEqual((result['steps'], result['forks']), (2, 1))
        if stress == '1':
          self.assertGreaterEqual(result['collections'], result['steps'])

  def test_nested_rotation_collections(self):
    # Cover nested and outer targets, exposing the unsorted inner order.
    # Nonascending answers make accidental sorting observable too.
    code = SETUP.replace('steps:65536', 'steps:1') + r'''
results = {}
for name in ('rotateCapsule', 'rotateOuter', 'rotateNested'):
  before = curry.stats()
  values = list(curry.eval(getattr(m, name)))
  after = curry.stats()
  results[name] = dict(values=values, **{
      key: after[key] - before[key] for key in ('steps', 'forks', 'collections')})
print(json.dumps(results))
'''
    plain, stress = (self.run_child(code, mode) for mode in (0, 1))
    for name, values in dict(rotateCapsule=[[2, 1]],
                             rotateOuter=[[3], [2, 1]],
                             rotateNested=[[[2, 1]]]).items():
      with self.subTest(goal=name):
        print(name, 'plain', plain[name], 'stress', stress[name])
        self.assertEqual(plain[name]['values'], values)
        self.assertEqual(stress[name]['values'], values)
        for key in ('steps', 'forks'):
          self.assertEqual(stress[name][key], plain[name][key])
        self.assertGreaterEqual(stress[name]['collections'], stress[name]['steps'])

  @cytest.posix_only('requires fork and POSIX child status')
  def test_poisoned_fork_skips_exception_collection(self):
    code = r'''
import cytest, curry, json, os, signal, threading, time
curry.reset(backend='cxx', jit='off', rotation='steps:1')
p = curry.import_('Prelude')
parent = os.getpid()
children, finalized = [], []
locked, release = threading.Event(), threading.Event()
lock = threading.Lock()
read_fd, write_fd = os.pipe()

def hold_lock():
  with lock:
    locked.set()
    assert release.wait(30), 'lock holder was not released'

def orphan():
  try:
    yield 7
  finally:
    if os.getpid() != parent:
      os.write(write_fd, b'finalizer entered; ')
    with lock:
      finalized.append(True)

thread = threading.Thread(target=hold_lock)
def values():
  # Drop the only graph root inside the callback, after the last safepoint.
  # The native generator retains the started Python iterator until GC.
  iterator = orphan()
  assert next(iterator) == 7
  dead = cytest.raw.expr(iterator)
  del dead, iterator
  assert not finalized, 'orphan finalized before the fork'
  thread.start()
  assert locked.wait(10), 'lock holder did not start'
  pid = os.fork()
  if pid:
    children.append(pid)
    release.set()
  yield 42

try:
  try:
    result = list(cytest.raw.values(cytest.raw.expr(p.head, values())))
  except curry.ForkError:
    if os.getpid() == parent:
      raise
    os.write(write_fd, b'ForkError')
    os._exit(0)
  except BaseException:
    if os.getpid() != parent:
      os._exit(2)
    raise
  if os.getpid() != parent:
    os._exit(3)
  assert [int(str(value)) for value in result] == [42]
  assert len(children) == 1
  pid = children[0]
  deadline = time.monotonic() + 5
  while True:
    done, status = os.waitpid(pid, os.WNOHANG)
    if done:
      children.remove(pid)
      break
    if time.monotonic() >= deadline:
      os.kill(pid, signal.SIGKILL)
      os.waitpid(pid, 0)
      children.remove(pid)
      os.set_blocking(read_fd, False)
      detail = os.read(read_fd, 4096).decode()
      raise AssertionError('poisoned child hung (killed and reaped): ' + detail)
    time.sleep(.005)
  os.close(write_fd)
  write_fd = None
  assert os.waitstatus_to_exitcode(status) == 0, status
  assert os.read(read_fd, 4096) == b'ForkError'
  assert finalized == [True], 'parent did not collect the orphan'
finally:
  release.set()
  if thread.ident is not None:
    thread.join(10)
    assert not thread.is_alive(), 'lock holder did not finish'
  for pid in children:
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
  if write_fd is not None:
    os.close(write_fd)
  os.close(read_fd)
print(json.dumps(dict(rejected=True, parent_collected=finalized)))
'''
    result = self.run_child(code, 1)
    self.assertEqual(result, dict(rejected=True, parent_collected=[True]))
    print('poisoned fork:', result)

  @cytest.posix_only('requires fork and POSIX child status')
  def test_poisoned_fork_stops_generator_releases(self):
    code = r'''
import cytest, curry, json, os, signal, threading, time
from curry.backends.cxx import curryrtbindings as native
curry.reset(backend='cxx', jit='off', rotation='steps:1')
p = curry.import_('Prelude')
parent = os.getpid()
children, finalized, collections = [], [], []
locked, release = threading.Event(), threading.Event()
lock = threading.Lock()
read_fd, write_fd = os.pipe()

def hold_lock():
  with lock:
    locked.set()
    assert release.wait(30), 'lock holder was not released'

def orphan():
  try:
    yield 7
  finally:
    # Either collector may choose the order: the first finalizer forks,
    # and the next one takes the lock inherited from the vanished thread.
    first = not finalized
    finalized.append(True)
    if first:
      assert locked.is_set(), 'finalized before the lock was held'
      pid = os.fork()
      if pid:
        children.append(pid)
        release.set()
      else:
        os.write(write_fd, b'forked; ')
    else:
      if os.getpid() != parent:
        os.write(write_fd, b'second finalizer entered; ')
      with lock:
        pass
    if os.getpid() == parent:
      collections.append(native.gc_collections())

thread = threading.Thread(target=hold_lock)
def values():
  # Keep both roots until both iterators are registered, then drop them
  # in one callback so the same collection releases both iterators.
  iterators = [orphan(), orphan()]
  assert [next(iterator) for iterator in iterators] == [7, 7]
  roots = [cytest.raw.expr(iterator) for iterator in iterators]
  thread.start()
  assert locked.wait(10), 'lock holder did not start'
  del roots, iterators
  assert not finalized, 'orphans finalized before the collection'
  yield 42

try:
  try:
    result = list(cytest.raw.values(cytest.raw.expr(p.head, values())))
  except curry.ForkError:
    if os.getpid() == parent:
      raise
    os.write(write_fd, b'ForkError')
    os._exit(0)
  except BaseException:
    if os.getpid() != parent:
      os._exit(2)
    raise
  if os.getpid() != parent:
    os._exit(3)
  assert [int(str(value)) for value in result] == [42]
  assert len(children) == 1
  pid = children[0]
  deadline = time.monotonic() + 5
  while True:
    done, status = os.waitpid(pid, os.WNOHANG)
    if done:
      children.remove(pid)
      break
    if time.monotonic() >= deadline:
      os.kill(pid, signal.SIGKILL)
      os.waitpid(pid, 0)
      children.remove(pid)
      os.set_blocking(read_fd, False)
      detail = os.read(read_fd, 4096).decode()
      raise AssertionError('poisoned child hung (killed and reaped): ' + detail)
    time.sleep(.005)
  os.close(write_fd)
  write_fd = None
  assert os.waitstatus_to_exitcode(status) == 0, status
  assert os.read(read_fd, 4096) == b'forked; ForkError'
  assert finalized == [True, True], 'parent did not collect both orphans'
  assert len(collections) == 2 and collections[0] == collections[1], collections
finally:
  release.set()
  if thread.ident is not None:
    thread.join(10)
    assert not thread.is_alive(), 'lock holder did not finish'
  for pid in children:
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
  if write_fd is not None:
    os.close(write_fd)
  os.close(read_fd)
print(json.dumps(dict(rejected=True, parent_collected=finalized)))
'''
    result = self.run_child(code, 1)
    self.assertEqual(result, dict(rejected=True, parent_collected=[True, True]))
    print('fork during generator release:', result)

  def test_limit_during_restart_and_resume(self):
    # Every limit includes the enclosing frames of each restart, and the
    # same state resumes after the exception. Also check nested E_GC debt.
    code = SETUP + r'''
import cytest
from curry.backends.cxx import curryrtbindings as native
results = {}
for name, steps in (('bound', 13), ('capsule', 25), ('nested', 37)):
  rows = []
  for limit in range(1, steps + 1):
    rts = native.RuntimeState(cytest.raw.interp(), cytest.raw.expr(getattr(m, name)))
    try:
      rts.step_limit = limit
      before = native.gc_collections()
      try:
        rts.next()
      except native.StepLimitReached:
        pass
      else:
        raise AssertionError('the limit did not terminate the evaluation')
      stopped = rts.steps_total
      collections = native.gc_collections() - before
      assert stopped == limit, (name, limit, stopped)
      if native.gc_stress():
        assert collections >= stopped, (name, limit, collections, stopped)
      rts.step_limit = native.NOLIMIT
      before = native.gc_collections()
      values = [int(str(value)) for value in rts.generate_values()]
      remaining = rts.steps_total - stopped
      if native.gc_stress():
        assert native.gc_collections() - before >= remaining, (name, limit)
      assert values == [42], (name, limit, values)
      rows.append((stopped, remaining, rts.forks_total, values))
    finally:
      rts.close()
  results[name] = rows
print(json.dumps(results))
'''
    plain, stress = (self.run_child(code, mode) for mode in (0, 1))
    self.assertEqual(stress, plain)
    print('restart limits and same-state resume:',
          {name: len(rows) for name, rows in stress.items()})

  def test_stream_yield_collections(self):
    # Each emit counts itself but returns E_YIELD without check_interrupts.
    code = r'''
import curry, json
curry.reset(backend='cxx', jit='off', rotation='steps:1')
m = curry.import_('StreamChannel')
stream = curry.stream(m.three)
rows = []
try:
  for expected in (1, 2, 3):
    before = curry.stats()
    value = next(stream)
    after = curry.stats()
    assert value == expected, value
    rows.append(dict(value=value, **{
        key: after[key] - before[key] for key in ('steps', 'forks', 'collections')}))
finally:
  stream.close()
print(json.dumps(rows))
'''
    plain, stress = (self.run_child(code, mode) for mode in (0, 1))
    for normal, collected in zip(plain, stress):
      print('stream', 'plain', normal, 'stress', collected)
      for key in ('value', 'steps', 'forks'):
        self.assertEqual(collected[key], normal[key])
      self.assertGreaterEqual(collected['collections'], collected['steps'])

  def test_independent_states_and_reset(self):
    # Two evaluations can be active on separate threads, but heap ownership
    # serializes their native steps. The collection debt belongs to each state.
    code = SETUP + r'''
import cytest, threading
from concurrent.futures import ThreadPoolExecutor
from curry.backends.cxx import curryrtbindings as native
states = [native.RuntimeState(cytest.raw.interp(), cytest.raw.expr(m.nested))
          for _ in range(2)]
barrier = threading.Barrier(2)
def evaluate(rts):
  barrier.wait(timeout=30)
  values = [int(str(value)) for value in rts.generate_values()]
  return (values, rts.steps_total, rts.forks_total)
try:
  before = native.gc_collections()
  with ThreadPoolExecutor(max_workers=2) as pool:
    results = list(pool.map(evaluate, states))
  if native.gc_stress():
    assert native.gc_collections() - before >= sum(row[1] for row in results)
finally:
  for rts in states:
    rts.close()
# Fresh and reset-created interpreter states start without another run's debt.
from curry.interpreter import Interpreter
other = Interpreter(flags=dict(curry.flags))
fresh = []
for reset in (False, True):
  if reset:
    other.reset()
  goal = cytest.raw.expr(other.prelude.id, 42, interpreter=other)
  rts = native.RuntimeState(other, goal)
  try:
    before = native.gc_collections()
    values = [int(str(value)) for value in rts.generate_values()]
    collections = native.gc_collections() - before
    assert values == [42] and rts.steps_total == 1
    if native.gc_stress():
      assert collections == 1, collections
    fresh.append((values, rts.steps_total, rts.forks_total))
  finally:
    rts.close()
print(json.dumps(dict(concurrent=results, fresh=fresh)))
'''
    plain, stress = (self.run_child(code, mode) for mode in (0, 1))
    self.assertEqual(stress, plain)
    self.assertEqual(stress['concurrent'], [[[42], 37, 0]] * 2)
    print('independent states and reset:', stress)

  def test_restart_collections_and_counters(self):
    # Each child has a timeout: a lost restart can loop inside native code.
    # Leave interpret to the runner so the same test covers all and off.
    results = []
    for stress in ('0', '1'):
      results.append(self.run_child(CHILD, stress))
    expected = dict(bound=[42], private=[42, 42], substitution=[42],
                    normal=[[41]], capsule=[42], nested=[42])
    for name, values in expected.items():
      plain, stress = (result[name] for result in results)
      print(name, 'plain', plain, 'stress', stress)
      with self.subTest(goal=name):
        self.assertEqual(plain['values'], values)
        self.assertEqual(stress['values'], values)
        self.assertGreater(plain['steps'], 0)
        self.assertEqual(stress['steps'], plain['steps'])
        self.assertEqual(stress['forks'], plain['forks'])
        self.assertGreaterEqual(stress['collections'], stress['steps'])


if __name__ == '__main__':
  unittest.main()
