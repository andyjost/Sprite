'''
Tests for the rotation modes of the C++ backend (src/curryrt/ticker.hpp; the
flag ``rotation`` in curry.interpreter.flags; issues #68 and #69).

The scheduler rotates its queue of alternatives at a safepoint, after a
completed rewrite step.  In time mode, the default of the tools, a ticker
thread sets one byte every quantum and the safepoint polls it.  In step
mode, which the test runner, the benchmark harness and the CI jobs set
through SPRITE_ROTATION, the safepoint counts the steps and rotates every N
of them, so the exact counters of a search reproduce between runs.

The tests that evaluate in time mode run in a child process under prlimit
and timeout (cytest.run_in_subprocess), because a regression spins inside
C++.  A test that measures wall time has a generous bound and says why:
another process of the machine can delay the ticker thread or the child.
The design numbers (a value within three quanta) are measured by hand and
recorded in the TODO entry and the measurement table of Gate K.  The
failure paths of the ticker (a thread that cannot start, a quantum of zero)
and a fork with an evaluation in flight use the bindings ticker_enter and
ticker_leave, which do what the outermost scheduler does on entry and exit.

In the stress mode of the collector (SPRITE_GC_STRESS=1) a collection
follows every step and marks the live state of a search.  The test of the
pinned counters keeps its psort 8 half there (16929 steps in under a
second) and skips its countQueens 8 half: that search takes 2.1 million
steps, and the stress mode repeats the counters of the default mode
(TestStress of unit_cxx_gc.py).  The repeat test takes a board of six
there.  An evaluation
of fair in step mode costs about thirty seconds there, because the sums of
its loop stay live.
'''
import cytest # from ./lib; must be first
from curry.interpreter import flags
from curry.interpreter import Interpreter
import curry, json, os, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))

# The cap on the address space of a child, in bytes, and the time it may
# take.  A child loads the test modules from the shared products.
ADDRESS_SPACE = 2 << 30
TIMEOUT = 120

# The wall seconds a value beside a diverging alternative may take in time
# mode.  The design bound is three quanta (30 ms).  The test bound is
# generous: the child starts the ticker thread at its first evaluation, and
# a loaded machine delays the thread and the child.  The measured latency is
# recorded in the TODO entry, not pinned here.
GENEROUS_SECONDS = 5.0

# The quantum of the tests, and the seconds a parked ticker must stay quiet.
QUANTUM_MS = 10
IDLE_SECONDS = 2.0
# Allow a late block and incidental wakeups, but far fewer switches than
# waking every quantum (about 200 over IDLE_SECONDS). This is an empirical
# allowance, not a bound on spurious condition-variable wakeups.
IDLE_SWITCH_ALLOWANCE = 20

STEP_MODE = 'steps:65536'
TIME_MODE = 'time:%dms' % QUANTUM_MS


# A child on the C++ backend in the rotation mode %(mode)r with the rewrite
# test module imported. Disable background JIT work so forks are idle.
# ``report`` prints one JSON line.
CHILD = r'''
import curry, json, os, sys, time
curry.reset(**
    {'backend': 'cxx', 'rotation': %(mode)r, 'jit': 'off'}
  )
from curry.backends.cxx import curryrtbindings as curryrt
M = curry.import_('CxxRewrite')
def report(**fields):
  sys.stdout.write(json.dumps(fields) + '\n')
  sys.stdout.flush()
def ticker_thread():
  """The task id of the ticker thread, or None."""
  for tid in os.listdir('/proc/self/task'):
    with open('/proc/self/task/%%s/comm' %% tid) as stream:
      if stream.read().strip() == 'curryrt-ticker':
        return tid
  return None
def context_switches(tid):
  """The voluntary and involuntary context switches of a thread."""
  switches = {}
  with open('/proc/self/task/%%s/status' %% tid) as stream:
    for line in stream:
      key, _, value = line.partition(':')
      if key.endswith('ctxt_switches'):
        switches[key] = int(value)
  return switches
def wait_until(predicate, seconds):
  deadline = time.monotonic() + seconds
  while time.monotonic() < deadline:
    if predicate():
      return True
    time.sleep(0.001)
  return predicate()
'''

def run_child(testcase, mode, code):
  '''
  Runs ``code`` after CHILD in a child in rotation mode ``mode`` and returns
  the JSON lines it printed, as dicts.
  '''
  proc = cytest.run_in_subprocess(
      CHILD % {'mode': mode} + code, TIMEOUT, address_space=ADDRESS_SPACE
    )
  testcase.assertEqual(
      proc.returncode, 0
    , 'the child ended with status %s; stdout:\n%s\nstderr:\n%s'
          % (proc.returncode, proc.stdout, proc.stderr)
    )
  return [json.loads(line) for line in proc.stdout.splitlines() if line]


class TestRotationSetting(cytest.TestCase):
  '''The setting ``rotation`` parses, defaults, and reaches the flags.'''

  def test_parse_time(self):
    self.assertEqual(flags.parse_rotation('time:10ms'), ('time', 10000000))
    self.assertEqual(flags.parse_rotation('time:1s'), ('time', 10**9))
    self.assertEqual(flags.parse_rotation('time:250us'), ('time', 250000))
    self.assertEqual(flags.parse_rotation('time:2.5ms'), ('time', 2500000))
    self.assertEqual(flags.parse_rotation('time:500ns'), ('time', 500))
    self.assertEqual(flags.parse_rotation(' time : 10ms '), ('time', 10000000))

  def test_parse_steps(self):
    self.assertEqual(flags.parse_rotation('steps:65536'), ('steps', 65536))
    self.assertEqual(flags.parse_rotation('steps:1'), ('steps', 1))
    self.assertEqual(flags.parse_rotation('steps:1000'), ('steps', 1000))
    # The largest count the runtime holds.
    self.assertEqual(
        flags.parse_rotation('steps:%d' % (2 ** 63 - 1)), ('steps', 2 ** 63 - 1)
      )

  def test_parse_errors(self):
    for text in [
        '', 'bogus', 'time', 'time:', 'time:10', 'time:0ms', 'time:-1ms'
      , 'time:ms', 'time:10 minutes', 'time:infms', 'time:nans', 'time:1e30s'
      , 'steps', 'steps:', 'steps:0', 'steps:-1', 'steps:65536x', 'steps:1e4'
      , 'steps:%d' % 2 ** 63, 'steps:99999999999999999999999'
      , 'ticks:10ms', None, 65536
      ]:
      with self.assertRaisesRegex(
          ValueError, 'bad rotation setting .*expected time:<N>ms or steps:<N>'
        , msg=repr(text)
        ):
        flags.parse_rotation(text)

  def test_default_is_time_mode(self):
    '''
    The default of the flag is time mode with a quantum of 10 ms.  The test
    files run in the mode of SPRITE_ROTATION: cytest sets step mode before
    the first import of curry unless the environment names a mode, as the
    runner and the CI script do.  A child without the variable gets the
    default.
    '''
    self.assertEqual(flags.FLAG_INFO['rotation'][1], 'time:10ms')
    self.assertIn('SPRITE_ROTATION', os.environ)
    self.assertEqual(curry.flags['rotation'], os.environ['SPRITE_ROTATION'])
    code = '''
import os
os.environ.pop('SPRITE_ROTATION', None)
os.environ.pop('SPRITE_INTERPRETER_FLAGS', None)
import curry
print(curry.flags['rotation'])
'''
    proc = cytest.run_in_subprocess(code, TIMEOUT)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.strip(), 'time:10ms')

  def test_environment_precedence(self):
    '''
    SPRITE_ROTATION sets the flag below SPRITE_INTERPRETER_FLAGS, whose
    value keeps the colon of the setting, and explicit reset flags win.
    '''
    code = '''
import os
os.environ['SPRITE_ROTATION'] = 'steps:100'
os.environ['SPRITE_INTERPRETER_FLAGS'] = 'backend:%s'
import curry
print(curry.flags['rotation'])
curry.reset(**{'rotation': 'steps:7'})
print(curry.flags['rotation'])
os.environ['SPRITE_INTERPRETER_FLAGS'] = 'backend:%s,rotation:time:5ms'
curry.reset(backend=curry.flags['backend'])
print(curry.flags['rotation'])
''' % (curry.flags['backend'], curry.flags['backend'])
    proc = cytest.run_in_subprocess(code, TIMEOUT)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.split(), ['steps:100', 'steps:7', 'time:5ms'])

  def test_empty_variable_counts_as_unset(self):
    '''
    An empty SPRITE_ROTATION is the same as an unset one: the interpreter
    takes its default, and cytest, the runner and the harness set step
    mode over it, so an empty value cannot run the tests in time mode
    without a word.
    '''
    code = '''
import os
os.environ['SPRITE_ROTATION'] = ''
import curry
print(curry.flags['rotation'])
'''
    proc = cytest.run_in_subprocess(code, TIMEOUT)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.strip(), 'time:10ms')
    code = '''
import os
os.environ['SPRITE_ROTATION'] = ''
import cytest
import curry
print(os.environ['SPRITE_ROTATION'], curry.flags['rotation'])
'''
    proc = cytest.run_in_subprocess(code, TIMEOUT)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.split(), ['steps:65536', 'steps:65536'])

  def test_bad_setting_is_an_error(self):
    '''A bad value fails when the interpreter is made, with the sentence.'''
    with self.assertRaisesRegex(ValueError, "bad rotation setting 'bogus'"):
      Interpreter(flags={'rotation': 'bogus'})
    code = '''
import os
os.environ['SPRITE_ROTATION'] = 'time:10'
import curry
'''
    proc = cytest.run_in_subprocess(code, TIMEOUT)
    self.assertNotEqual(proc.returncode, 0)
    self.assertIn("bad rotation setting 'time:10'", proc.stderr)
class TestStepMode(cytest.TestCase):
  '''Step mode: the cadence of 65536 completed steps and exact counters.'''

  def steps_and_forks(self, goal, *args):
    before = curry.stats()
    values = list(curry.eval((goal)(*args)))
    after = curry.stats()
    return (
        values, after['steps'] - before['steps']
      , after['forks'] - before['forks']
      )

  # The counters of countQueens 8.  A permutation of the program holds a
  # failure (the second rule of ndinsert has no case for []), and the
  # capsule of unsafe demands it.  Under the deferred form of the failure
  # rule of the set functions (2026-10-12) the capsule runs its other
  # alternatives after that demand and fails on the empty queue; the
  # immediate trigger of 2026-10-10 failed the set function at once, with
  # (2020742, 461457), and the rule of the dissertation before it, which
  # never failed a capsule, took (2112920, 511484).  The values are the
  # same under every rule.  D45 (2026-10-25) also fails mixed inside/outside
  # failure capsules: the steps stay the same, but it avoids 39858 forks
  # that the old deferred rule made (2112920, 511384).
  # Non-linear matching (issues #165 and #169) keeps calls in functional
  # patterns and linearizes their constructor results. The extra steps
  # move the rotation points; countQueens still returns 92. These pins use
  # the staged library compiled with the default inline budget of four.
  COUNT_QUEENS_COUNTERS = (2199184, 471438)

  def check_count_queens(self):
    '''countQueens 8 under the cadence of 65536 steps.'''
    if cytest.GC_STRESS:
      self.skipTest(
          'collector stress mode: countQueens 8 takes over two million steps '
          'across the live state of its search; the stress mode repeats the counters '
          'of the default mode'
        )
    G = curry.import_('CxxGc')
    values, steps, forks = self.steps_and_forks(G.countQueens, 8)
    self.assertEqual(values, [92])
    self.assertEqual((steps, forks), self.COUNT_QUEENS_COUNTERS)

  @cytest.with_flags(rotation=STEP_MODE)
  def test_counters_of_a_search(self):
    '''
    The counters of a search program under the cadence of 65536 steps, as
    they were before time mode existed.  countQueens 8 crosses more than 30
    rotation periods with queues of several configurations inside its set
    functions; its steps and forks moved when the cadence last moved (the
    T4 entry of the TODO), when the inliner landed (the O2 and O3 entry:
    fewer steps, so the rotations fall elsewhere and the forks move with
    them), and with the failure rule of the set functions (the entries of
    2026-10-10, 2026-10-12 and D45; COUNT_QUEENS_COUNTERS).  psort 8 ends
    within one period.  The stress mode of the collector checks psort 8
    and skips countQueens 8.
    '''
    G = curry.import_('CxxGc')
    values, steps, forks = self.steps_and_forks(G.psort, 8)
    self.assertEqual(values, [[1, 2, 3, 4, 5, 6, 7, 8]])
    self.assertEqual((steps, forks), (16929, 1636))
    self.check_count_queens()

  @cytest.with_flags(rotation=STEP_MODE)
  def test_counters_repeat(self):
    '''
    Two evaluations of one search take the same steps and forks.  The board
    is seven, or six in the stress mode of the collector: countQueens 6
    crosses one rotation period (73967 steps) in about six seconds there,
    and countQueens 7 takes minutes.
    '''
    n, count = (6, 4) if cytest.GC_STRESS else (7, 40)
    G = curry.import_('CxxGc')
    first = self.steps_and_forks(G.countQueens, n)
    second = self.steps_and_forks(G.countQueens, n)
    self.assertEqual(first, second)
    self.assertEqual(first[0], [count])

  @cytest.linux_only('reads /proc/self/task for the ticker thread; no counterpart on macOS')
  def test_no_ticker(self):
    '''Step mode never starts the ticker thread.'''
    lines = run_child(self, STEP_MODE, '''
value = next(curry.eval(M.fair))
report(value=value, status=curryrt.ticker_status(), thread=ticker_thread())
''')
    (line,) = lines
    self.assertEqual(line['value'], 42)
    self.assertFalse(line['status']['started'])
    self.assertEqual(line['status']['ticks'], 0)
    self.assertIsNone(line['thread'])

  def test_cadence(self):
    '''
    A loop beside a value yields the value after one period: the steps of
    the evaluation are a little above 65536, and a cadence of 1000 steps
    yields after about 1000.
    '''
    lines = run_child(self, STEP_MODE, '''
for mode in ['steps:65536', 'steps:1000']:
  curry.reset(**
      {'backend': 'cxx', 'rotation': mode}
    )
  M = curry.import_('CxxRewrite')
  before = curry.stats()['steps']
  value = next(curry.eval(M.fair))
  report(mode=mode, value=value, steps=curry.stats()['steps'] - before)
''')
    self.assertEqual([line['value'] for line in lines], [42, 42])
    self.assertGreaterEqual(lines[0]['steps'], 65536)
    self.assertLess(lines[0]['steps'], 65536 + 64)
    self.assertGreaterEqual(lines[1]['steps'], 1000)
    self.assertLess(lines[1]['steps'], 1000 + 64)
class TestTimeMode(cytest.TestCase):
  '''Time mode: the ticker thread, the value beside a diverging loop.'''

  def test_value_beside_a_diverging_alternative(self):
    '''
    fair = loop 0 ? 42: an endless loop of in-place steps beside a value.
    The ticker gives the alternative its turn within a quantum, so the
    value comes after a few steps of the loop in wall time, not after 65536
    steps.  The bound on the seconds is generous (see GENEROUS_SECONDS).
    '''
    lines = run_child(self, TIME_MODE, '''
next(curry.eval((M.plusOne)(1)))  # the first evaluation starts the ticker
before = curry.stats()['steps']
t0 = time.monotonic()
value = next(curry.eval(M.fair))
seconds = time.monotonic() - t0
report(
    value=value, seconds=seconds, steps=curry.stats()['steps'] - before
  , status=curryrt.ticker_status()
  )
''')
    (line,) = lines
    self.assertEqual(line['value'], 42)
    self.assertLess(line['seconds'], GENEROUS_SECONDS)
    self.assertTrue(line['status']['started'])
    self.assertGreaterEqual(line['status']['ticks'], 1)
    self.assertEqual(line['status']['quantum_ns'], QUANTUM_MS * 10**6)

  @cytest.linux_only('reads /proc/self/task for the ticker thread; no counterpart on macOS')
  def test_ticker_parks_when_idle(self):
    '''
    After an evaluation the thread reports parked and stops ticking.
    Its wait may block after that report or wake spuriously, so allow a
    few context switches over IDLE_SECONDS, well below periodic waking.
    The count of context switches comes from /proc/self/task.
    '''
    lines = run_child(self, TIME_MODE, '''
value = next(curry.eval(M.fair))
tid = ticker_thread()
parked = wait_until(lambda: curryrt.ticker_status()['parked'], 1.0)
status0 = curryrt.ticker_status()
# Parked is the ticker's own state, not an inference from equal readings.
# It can still switch when its wait blocks or wakes spuriously.
switches0 = context_switches(tid)
time.sleep(%(idle)r)
status1 = curryrt.ticker_status()
switches1 = context_switches(tid)
# A running evaluation ticks again.
before = status1['ticks']
for _ in range(3):
  next(curry.eval(M.fair))
report(
    value=value, tid=tid, parked=parked, status0=status0, status1=status1
  , switches0=switches0, switches1=switches1
  , ticks_after=curryrt.ticker_status()['ticks'] - before
  )
''' % {'idle': IDLE_SECONDS})
    (line,) = lines
    self.assertEqual(line['value'], 42)
    self.assertIsNotNone(line['tid'], 'no thread named curryrt-ticker')
    self.assertTrue(line['parked'], line['status0'])
    self.assertEqual(line['status0']['active'], 0)
    self.assertEqual(line['status1']['ticks'], line['status0']['ticks'])
    switches = sum(line['switches1'].values()) - sum(line['switches0'].values())
    self.assertLessEqual(switches, IDLE_SWITCH_ALLOWANCE, line)
    self.assertTrue(line['status1']['parked'])
    self.assertGreaterEqual(line['ticks_after'], 3)

  @cytest.linux_only('reads /proc/self/task for the ticker thread; no counterpart on macOS')
  def test_fork_child_rotates(self):
    '''
    A thread does not survive fork.  A child of os.fork after an evaluation
    starts a ticker of its own at its first evaluation, so fair yields 42
    there as well, in time mode, within the generous bound.  The forked
    child ends itself with an alarm, so a regression cannot leave a spinning
    process behind the timeout of the test.
    '''
    lines = run_child(self, TIME_MODE, '''
import signal
next(curry.eval(M.fair))
status_parent = curryrt.ticker_status()
r, w = os.pipe()
pid = os.fork()
if pid == 0:
  os.close(r)
  signal.alarm(60)
  status0 = curryrt.ticker_status()
  t0 = time.monotonic()
  value = next(curry.eval(M.fair))
  seconds = time.monotonic() - t0
  os.write(w, json.dumps({
      'value': value, 'seconds': seconds, 'status0': status0
    , 'status1': curryrt.ticker_status(), 'thread': ticker_thread()
    }).encode())
  os.close(w)
  os._exit(0)
os.close(w)
chunks = []
while True:
  chunk = os.read(r, 4096)
  if not chunk:
    break
  chunks.append(chunk)
_, status = os.waitpid(pid, 0)
report(
    parent=status_parent, exit_status=status
  , child=json.loads(b''.join(chunks).decode() or 'null')
  )
''')
    (line,) = lines
    self.assertEqual(line['exit_status'], 0)
    self.assertTrue(line['parent']['started'])
    child = line['child']
    self.assertIsNotNone(child, 'the forked child reported nothing')
    # The fresh state of the child: no thread, no ticks, before its first
    # evaluation.
    self.assertFalse(child['status0']['started'])
    self.assertEqual(child['status0']['ticks'], 0)
    self.assertEqual(child['status0']['active'], 0)
    self.assertEqual(child['value'], 42)
    self.assertLess(child['seconds'], GENEROUS_SECONDS)
    self.assertTrue(child['status1']['started'])
    self.assertGreaterEqual(child['status1']['ticks'], 1)
    self.assertIsNotNone(child['thread'])

  @cytest.linux_only('reads /proc/self/task for the ticker thread; no counterpart on macOS')
  def test_fork_discards_parent_ticker_scope(self):
    """An artificial ticker scope carries no count into an idle child.

    Actual evaluation callbacks are covered by unit_process_fork: their
    children raise ForkError before resuming the interrupted evaluation.
    """
    lines = run_child(self, TIME_MODE, '''
import signal
next(curry.eval((M.plusOne)(1)))  # the first evaluation starts the ticker
curryrt.ticker_enter(%(quantum_ns)d)
status_parent = curryrt.ticker_status()
r, w = os.pipe()
pid = os.fork()
if pid == 0:
  os.close(r)
  signal.alarm(60)
  status0 = curryrt.ticker_status()
  t0 = time.monotonic()
  value = next(curry.eval(M.fair))
  seconds = time.monotonic() - t0
  status1 = curryrt.ticker_status()
  os.write(w, json.dumps({
      'value': value, 'seconds': seconds, 'status0': status0
    , 'status1': status1, 'thread': ticker_thread()
    }).encode())
  os.close(w)
  os._exit(0)
os.close(w)
chunks = []
while True:
  chunk = os.read(r, 4096)
  if not chunk:
    break
  chunks.append(chunk)
_, status = os.waitpid(pid, 0)
curryrt.ticker_leave()
report(
    parent=status_parent, exit_status=status
  , child=json.loads(b''.join(chunks).decode() or 'null')
  , parent_after=curryrt.ticker_status()
  )
''' % {'quantum_ns': QUANTUM_MS * 10**6})
    (line,) = lines
    self.assertEqual(line['exit_status'], 0)
    self.assertTrue(line['parent']['started'])
    self.assertEqual(line['parent']['active'], 1)
    self.assertEqual(line['parent_after']['active'], 0)
    child = line['child']
    self.assertIsNotNone(child, 'the forked child reported nothing')
    # Fresh state, no parent scope, no thread and no ticks.
    self.assertFalse(child['status0']['started'])
    self.assertEqual(child['status0']['active'], 0)
    self.assertEqual(child['status0']['ticks'], 0)
    self.assertEqual(child['value'], 42)
    self.assertLess(child['seconds'], GENEROUS_SECONDS)
    self.assertTrue(child['status1']['started'])
    self.assertGreaterEqual(child['status1']['ticks'], 1)
    self.assertEqual(child['status1']['active'], 0)
    self.assertIsNotNone(child['thread'])

  @cytest.linux_only('reads /proc/self/task for the ticker thread; no counterpart on macOS')
  def test_thread_start_failure_keeps_the_count(self):
    '''
    When the ticker thread cannot start, the evaluation fails with an error
    that names the ticker and step mode, and the count of the evaluations
    in flight is unchanged, so the next evaluation tries again instead of
    running without a rotation for the life of the process (the count was
    left at one, and no later evaluation started or woke a thread).  The
    child forbids new tasks with RLIMIT_NPROC after its imports: the user
    has more than one task already, so a clone fails with EAGAIN.  The
    modules are interpreted (interpret:new); the compile thread of the C++
    JIT backend cannot start under the limit either, which the runtime
    reports as a failed compile while the evaluation goes on (the test of
    unit_jit), so the last evaluation answers.  Where the limit is not
    enforced (a privileged user) the thread starts and the test skips.
    '''
    lines = run_child(self, TIME_MODE, '''
import resource
curry.reset(**{
    'backend': 'cxx', 'rotation': %(time)r
  , 'interpret': 'new'
  })
M = curry.import_('CxxRewrite')
resource.setrlimit(resource.RLIMIT_NPROC, (1, 1))
def attempt():
  try:
    return {'value': next(curry.eval((M.plusOne)(1))), 'error': None}
  except RuntimeError as error:
    return {'value': None, 'error': str(error)}
first = attempt()
status_first = curryrt.ticker_status()
second = attempt()
status_second = curryrt.ticker_status()
report(
    first=first, status_first=status_first, second=second
  , status_second=status_second, thread=ticker_thread()
  )
# Step mode needs no thread.
curry.reset(**{
    'backend': 'cxx', 'rotation': %(steps)r
  , 'interpret': 'new'
  })
M = curry.import_('CxxRewrite')
report(value=next(curry.eval(M.fair)), status=curryrt.ticker_status())
''' % {'time': TIME_MODE, 'steps': STEP_MODE})
    first, second = lines
    if first['first']['error'] is None:
      self.assertTrue(first['status_first']['started'])
      self.skipTest('RLIMIT_NPROC is not enforced for this user')
    for attempt in [first['first'], first['second']]:
      self.assertIsNone(attempt['value'])
      self.assertIn('cannot start the ticker thread of time mode', attempt['error'])
      self.assertIn('SPRITE_ROTATION=steps:65536', attempt['error'])
    for status in [first['status_first'], first['status_second']]:
      self.assertFalse(status['started'])
      self.assertEqual(status['active'], 0)
      self.assertEqual(status['ticks'], 0)
    self.assertIsNone(first['thread'])
    self.assertEqual(second['value'], 42)
    self.assertFalse(second['status']['started'])

  def test_zero_quantum_is_an_error(self):
    '''
    A ticker with no quantum would never release its mutex.  The runtime
    state refuses time mode with a quantum of zero, and so does the count
    of the ticker; the Python side never passes one (parse_rotation gives
    at least one nanosecond).
    '''
    from curry.backends.cxx import curryrtbindings as curryrt
    interp = cytest.raw.interp()
    istate = interp.backend.get_interpreter_state(interp)
    M = curry.import_('CxxRewrite')
    goal = cytest.raw.expr(M.plusOne, 1, typed=True)
    with self.assertRaisesRegex(ValueError, 'quantum above zero'):
      curryrt.RuntimeStateBase(istate, goal, False, curryrt.NOLIMIT, 0, 0)
    with self.assertRaisesRegex(ValueError, 'quantum above zero'):
      curryrt.ticker_enter(0)
    # The other combinations construct: step mode needs no quantum.
    for steps, quantum_ns in [(65536, 0), (0, 10**7), (65536, 10**7)]:
      rts = curryrt.RuntimeStateBase(
          istate, goal, False, curryrt.NOLIMIT, steps, quantum_ns
        )
      del rts

  def test_deterministic_evaluation_takes_the_same_steps(self):
    '''
    A queue of one configuration has nothing to rotate, so a deterministic
    evaluation takes the same steps in both modes.
    '''
    lines = run_child(self, TIME_MODE, '''
S = curry.import_('StackGuard')
results = {}
for mode in ['time:10ms', 'steps:65536']:
  curry.reset(**
      {'backend': 'cxx', 'rotation': mode}
    )
  S = curry.import_('StackGuard')
  before = curry.stats()['steps']
  value = list(curry.eval((S.lastOfRange)(200000)))
  results[mode] = [value, curry.stats()['steps'] - before]
report(results=results)
''')
    (line,) = lines
    results = line['results']
    self.assertEqual(results['time:10ms'][0], [200000])
    self.assertEqual(results['time:10ms'], results['steps:65536'])
class TestRotationTestsInBothModes(cytest.TestCase):
  '''
  The rotation tests of the other files hold in both modes.  They need a
  rotation, not a cadence: a diverging alternative or a deep one beside a
  value, and the step additivity across rotations.  Each mode runs them in
  a child process of its own with the mode in SPRITE_ROTATION, which the
  files read through cytest.
  '''
  TESTS = [
      'unit_cxx_rewrite.TestRewrite.test_rotation_without_forward_nodes'
    , 'unit_cxx_rewrite.TestRewrite.test_collections_without_forward_nodes'
    , 'unit_cxx_stack.TestStackGuard.test_stuck_alternative_keeps_finite_one'
    , 'unit_cxx_stack.TestStackGuard.'
      'test_nested_queue_unwinds_to_enclosing_queue'
    , 'unit_cxx_stack.TestStackGuard.'
      'test_diverging_setfunction_does_not_starve_others'
    , 'unit_cxx_stack.TestStackGuard.test_nested_queue_rotates_in_place'
    , 'unit_cxx_stack.TestStackGuard.test_setfunction_in_every_iteration'
    , 'unit_cxx_stack.TestStackGuard.test_interrupted_steps_are_not_counted'
    ]

  def run_tests(self, mode):
    env = dict(os.environ, SPRITE_ROTATION=mode, PYTHONIOENCODING='utf-8')
    cmd = [sys.executable, '-B', '-m', 'unittest']
    proc = subprocess.run(
        cmd + self.TESTS, cwd=HERE, env=env, capture_output=True, text=True, timeout=3 * TIMEOUT
      )
    self.assertEqual(
        proc.returncode, 0
      , 'the tests failed in mode %s; stdout:\n%s\nstderr:\n%s'
            % (mode, proc.stdout, proc.stderr)
      )
    self.assertIn('Ran %d tests' % len(self.TESTS), proc.stderr)
    self.assertIn('OK', proc.stderr.splitlines()[-1])

  def test_time_mode(self):
    self.run_tests(TIME_MODE)

  def test_step_mode(self):
    self.run_tests(STEP_MODE)


class TestTimeTurns(cytest.TestCase):
  '''A tick preserves polling but gives a deep resumption time to progress.'''

  def test_paced_deep_and_shallow_turns(self):
    # Brief sleeps give the ticker opportunities to run, but guarantee no
    # tick. Exact scheduling assertions belong to the injected-tick test.
    # The quantum is that of the sleep: the deadline of a turn is 100 quanta,
    # so a quantum of 1 ns would end every turn at its second tick, and the
    # deep sample would descend again at every step.
    lines = run_child(self, 'time:1ms', '''
import cytest
calls = 0
def pulse(n):
  global calls
  calls += 1
  time.sleep(0.001)
  return n - 1
curryrt.register_primitive('RotationTurn.pulse', 1, pulse)
R = curry.import_('RotationTurn')
for depth in [0, 128 if cytest.GC_STRESS else 4000]:
  calls = 0
  rts = curryrt.RuntimeState(cytest.raw.interp(),
                           cytest.raw.expr(R.paced, depth))
  try:
    values = sorted(int(str(x)) for x in rts.generate_values())
    report(depth=depth, values=values, calls=calls, steps=rts.steps_total,
           rotations=rts.time_rotations, deferred=rts.time_rotation_deferred,
           minimum=rts.time_turn_maximum, stack=rts.time_stack_maximum)
  finally:
    rts.close()
''')
    print('Time-turn samples: ' + json.dumps(lines, sort_keys=True))
    for line in lines:
      self.assertEqual(line['values'], [line['depth']] * 2)
      # A completed step can either request a rotation or defer a tick,
      # at most once. Neither event is guaranteed in a finite search.
      self.assertLessEqual(
          line['rotations'] + line['deferred'], line['steps'], line
        )

  def test_a_growing_stack_cannot_extend_the_turn(self):
    lines = run_child(self, TIME_MODE, '''
R = curry.import_('RotationTurn')
report(value=next(curry.eval(R.fairDeep)))
''')
    self.assertEqual(lines, [{'value': 42}])

  def test_nested_turns(self):
    results = []
    for mode in [STEP_MODE, TIME_MODE]:
      lines = run_child(self, mode, '''
R = curry.import_('RotationTurn')
import cytest
report(finite=sorted(str(x) for x in curry.eval(R.nested(128 if cytest.GC_STRESS else 20000))),
       live=sorted(curry.eval(R.nestedLive(0))))
''')
      results.append(lines)
    self.assertEqual(results[0], results[1])
    expected = '[129, 130]' if cytest.GC_STRESS else '[20001, 20002]'
    self.assertEqual(results[0], [
        {'finite': sorted([expected, '[99]']), 'live': [False, True]}
      ])

  @cytest.skipIfGcStress('deep retained lists collect at every step')
  def test_retained_lists_make_progress(self):
    # Twelve alternatives, each about as deep as its list is long.  At
    # 100000 cells the former rule took six times as long as this one, and
    # at 200000 it re-entered length at its root for over 300 seconds.  The
    # fair order keeps several lists alive, and 200000 is at the edge of the
    # address-space cap of the child (a free-threaded Python passed it), so
    # the test runs the smaller size and checks that a turn got its minimum
    # from the depth and that the search ends without a value.  A fast
    # alternative can end before a deferred tick requests a rotation, so
    # the rotation count is diagnostic only.  The child timeout is a hang
    # guard, not a timing assertion.
    lines = run_child(self, TIME_MODE, '''
import cytest
curry.reset(backend='cxx', search='fair', rotation='time:10ms', jit='hot')
R = curry.import_('RotationTurn')
rts = curryrt.RuntimeState(cytest.raw.interp(),
                           cytest.raw.expr(R.retain, 100000))
try:
  values = [str(x) for x in rts.generate_values()]
  report(values=values, rotations=rts.time_rotations,
         deferred=rts.time_rotation_deferred, bounded=rts.time_rotation_bounded,
         minimum=rts.time_turn_maximum, stack=rts.time_stack_maximum)
finally:
  rts.close()
''')
    (line,) = lines
    print('Retained-list sample: ' + json.dumps(line, sort_keys=True))
    self.assertEqual(line['values'], [])
    # One step per 256 bytes: a minimum of 10000 steps is 2.5 MB of stack.
    self.assertGreater(line['minimum'], 10000, line)

  @unittest.skipIf(curry.config.cxx_tool() is None, 'needs a C++ compiler')
  def test_injected_ticks(self):
    # Exercise the production safepoint with explicitly injected ticks.
    # No ticker thread or wall-clock assumptions enter these assertions.
    source = r'''
#include "curryrt/curryrt.hpp"
#include "curryrt/ticker.hpp"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <limits>
using namespace curryrt;
#define CHECK(x) do { if(!(x)) { std::printf("line %d: %s\n", __LINE__, #x); std::exit(1); } } while(0)
static size_t polls = 0;
static uint64_t now_ns = 0;
static size_t clock_reads = 0;
static uint64_t clock_ns() { ++clock_reads; return now_ns; }
static void use_clock(RuntimeState & rts)
{
  now_ns = 7000000000;
  clock_reads = 0;
  rts.time_now_ns = clock_ns;
}
static void poll() { ++polls; }
// Report an artificial depth; no stack allocation or platform frame size
// determines the assertion. The runtime never dereferences stack_base.
static void depth(RuntimeState & rts, size_t bytes)
{
  char probe;
  rts.stack_base = reinterpret_cast<char const *>(
      reinterpret_cast<std::uintptr_t>(&probe) + bytes);
}
static tag_type step(RuntimeState & rts, bool inject=true)
{
  auto before = polls;
  rts.count_step();
  g_tick.store(inject ? 1 : 0);
  auto tag = rts.check_interrupts(T_CTOR);
  CHECK(!ticker_due());
  CHECK(polls == before + (inject ? 1 : 0));
  if(tag == E_GC)
  {
    // The scheduler keeps the front when collecting, including in stress
    // mode. All active queues are rooted in qstack during this collection.
    rts.C()->forced_rotate = true;
    run_gc();
    CHECK(rts.ready());
    tag = T_CTOR;
  }
  return tag;
}
static void finish_minimum(RuntimeState & rts, Configuration * C)
{
  while(C->steps - C->time_turn_start + 1 < C->time_turn_minimum)
    CHECK(step(rts, false) == T_CTOR);
  CHECK(step(rts) == E_ROTATE);
  CHECK(C->steps - C->time_turn_start == C->time_turn_minimum);
}
static void frozen_and_cancelled(InterpreterState & istate)
{
  RuntimeState rts(istate, nullptr);
  use_clock(rts);
  rts.append(Configuration::create());
  depth(rts, 65536);
  CHECK(step(rts) == T_CTOR);
  auto C = rts.C();
  auto minimum = C->time_turn_minimum;
  CHECK(minimum == std::max<size_t>(1, (rts.time_stack_maximum - 4096) / 256));
  CHECK(minimum > 3);
  auto deadline = C->time_turn_deadline_ns;
  CHECK(deadline == now_ns + 100 * rts.rotation_quantum_ns);
  auto sampled = rts.time_stack_maximum;
  depth(rts, 1 << 24);
  ++now_ns;
  g_gc_collect = true;
  CHECK(step(rts) == T_CTOR);
  CHECK(C->time_turn_minimum == minimum);
  CHECK(C->time_turn_deadline_ns == deadline);
  CHECK(rts.time_stack_maximum == sampled);
  rts.cancelled.store(true);
  auto before = polls;
  bool cancelled = false;
  try { step(rts); }
  catch(EvaluationError const &) { cancelled = true; }
  CHECK(cancelled && !ticker_due());
  CHECK(polls == before);
  CHECK(clock_reads == 2);
  CHECK(C->time_turn_minimum == minimum && C->time_turn_deadline_ns == deadline);
  rts.cancelled.store(false);
  now_ns = deadline;  // meeting the minimum takes precedence over the bound
  finish_minimum(rts, C);
  CHECK(rts.time_rotations == 1 && rts.time_rotation_bounded == 0);
  CHECK(rts.rotate_target == rts.Q());
  rts.rotate(rts.Q(), true);
  CHECK(C->time_turn_minimum == 0 && C->time_turn_deadline_ns == 0);
  // A zero reported depth pins shallow behavior without ABI assumptions.
  rts.stack_base = nullptr;
  for(int i = 0; i < 4; ++i)
  {
    CHECK(step(rts) == E_ROTATE);
    CHECK(rts.C()->time_turn_minimum == 1);
    rts.rotate(rts.Q(), true);
  }
}
static void deadline_bound(InterpreterState & istate)
{
  constexpr auto K = RuntimeState::TIME_TURN_QUANTA;
  CHECK(K == 100);
  // Two observed ticks suffice even when one long step spans the allowance.
  // Many observations before the same deadline must not move it either.
  for(auto quantum: {uint64_t(1000000), DEFAULT_QUANTUM_NS})
  for(auto observations: {size_t(2), size_t(257)})
  for(auto overshoot: {uint64_t(0), uint64_t(123456)})
  {
    RuntimeState rts(istate, nullptr, false, DEFAULT_STACK_LIMIT,
                     TIME_MODE, quantum);
    use_clock(rts);
    rts.append(Configuration::create());
    depth(rts, 1 << 24);
    auto C = rts.C();
    auto start = now_ns;
    CHECK(step(rts) == T_CTOR);
    auto deadline = C->time_turn_deadline_ns;
    CHECK(deadline == start + K * quantum);
    if(quantum == 1000000)
      CHECK(deadline - start == 100000000);  // 1 ms gives 100 ms
    CHECK(C->time_turn_minimum > observations);
    for(size_t i = 1; i + 1 < observations; ++i)
    {
      now_ns = start + (K * quantum - 1) * i / (observations - 2);
      CHECK(step(rts) == T_CTOR);
      CHECK(C->time_turn_deadline_ns == deadline);
      CHECK(rts.time_rotation_bounded == 0);
    }
    now_ns = deadline + overshoot;
    CHECK(step(rts) == E_ROTATE);
    CHECK(C->time_turn_deadline_ns == deadline);
    CHECK(rts.time_rotation_deferred == observations - 1);
    CHECK(clock_reads == observations);
    CHECK(rts.time_rotation_bounded == 1 && rts.time_rotations == 1);
    rts.rotate(rts.Q(), true);
    CHECK(C->time_turn_minimum == 0 && C->time_turn_deadline_ns == 0);
    rts.rotate(rts.Q(), true);  // the same configuration starts a new turn
    CHECK(rts.C() == C);
    now_ns += quantum;
    CHECK(step(rts) == T_CTOR);
    CHECK(C->time_turn_deadline_ns == now_ns + K * quantum);
    CHECK(C->time_turn_deadline_ns > deadline);
  }
  // A huge quantum must not wrap the deadline into the past.
  RuntimeState rts(istate, nullptr);
  use_clock(rts);
  rts.rotation_quantum_ns = std::numeric_limits<uint64_t>::max();
  rts.append(Configuration::create());
  depth(rts, 1 << 24);
  CHECK(step(rts) == T_CTOR);
  CHECK(rts.C()->time_turn_deadline_ns == std::numeric_limits<uint64_t>::max());
}
static void clock_bypasses(InterpreterState & istate)
{
  RuntimeState rts(istate, nullptr);
  use_clock(rts);
  CHECK(step(rts) == T_CTOR);  // uncontested
  rts.append(Configuration::create());
  CHECK(step(rts, false) == T_CTOR);  // no observed tick
  rts.search = SearchMode::dfs;
  CHECK(step(rts) == T_CTOR);
  rts.search = SearchMode::fair;
  rts.rotation_steps = 1;
  rts.rotation_next = rts.stepcount + 1;
  rts.count_step();
  CHECK(rts.check_interrupts(T_CTOR) == E_ROTATE);
  CHECK(clock_reads == 0);
  CHECK(rts.C()->time_turn_deadline_ns == 0);
}
static void nested(InterpreterState & istate)
{
  RuntimeState rts(istate, nullptr);
  use_clock(rts);
  rts.append(Configuration::create());
  auto outer = rts.Q();
  auto C = rts.C();
  depth(rts, 65536);
  CHECK(step(rts) == T_CTOR);
  auto minimum = C->time_turn_minimum;
  auto deadline = C->time_turn_deadline_ns;
  Queue inner;
  inner.push_back(Configuration::create());
  inner.push_back(Configuration::create());
  rts.push_queue(&inner, NOTRACE);
  auto first = rts.C();
  CHECK(step(rts) == T_CTOR);
  rts.rotate(&inner, true);
  CHECK(rts.C() != first);
  depth(rts, 1 << 24);
  CHECK(step(rts) == T_CTOR);
  CHECK(C->time_turn_minimum == minimum && C->time_turn_deadline_ns == deadline);
  CHECK(rts.C()->time_turn_minimum == 0);
  finish_minimum(rts, C);
  CHECK(rts.rotate_target == outer);
  // The outward E_ROTATE path rotates the inner queue before the target.
  rts.rotate(&inner, true);
  CHECK(C->time_turn_minimum == minimum && C->time_turn_deadline_ns == deadline);
  rts.pop_queue(NOTRACE);
  rts.rotate(outer, true);
  CHECK(C->time_turn_minimum == 0 && C->time_turn_deadline_ns == 0);
}
static void suspended(InterpreterState & istate)
{
  RuntimeState rts(istate, nullptr);
  use_clock(rts);
  rts.append(Configuration::create());
  auto C = rts.C();
  depth(rts, 65536);
  CHECK(step(rts) == T_CTOR);
  Node * var = rts.freshvar();
  auto vid = obj_id(var);
  C->add_residual(vid);
  CHECK(rts.ready());
  CHECK(rts.C() != C);
  CHECK(C->time_turn_minimum == 0 && C->time_turn_deadline_ns == 0);
  // Satisfy the demand before this configuration runs again.
  CHECK(rts.add_binding(C, vid, Node::create(&Unit_Info)));
  rts.rotate(rts.Q());
  CHECK(rts.C() == C && rts.ready());
  CHECK(C->residuals.empty());
  rts.stack_base = nullptr;
  CHECK(step(rts) == E_ROTATE);
  CHECK(C->time_turn_minimum == 1 && C->time_turn_deadline_ns > now_ns);
}
static void forked(InterpreterState & istate)
{
  Node * lhs = Node::create(&True_Info);
  Node * rhs = Node::create(&False_Info);
  RuntimeState rts(istate, choice(istate.xidfactory++, lhs, rhs));
  use_clock(rts);
  rts.append(Configuration::create(Node::create(&Unit_Info)));
  auto Q = rts.Q();
  auto sibling = *(Q->begin() + 1);
  depth(rts, 65536);
  CHECK(step(rts) == T_CTOR);
  CHECK(rts.C()->time_turn_minimum != 0 && rts.C()->time_turn_deadline_ns > now_ns);
  rts.fork(Q, rts.C());
  // Fair forks leave the waiting sibling first, then the two new clones.
  CHECK(Q->size() == 3 && Q->front() == sibling);
  auto left = *(Q->begin() + 1);
  auto right = *(Q->begin() + 2);
  CHECK(left->root.arg->node == lhs && right->root.arg->node == rhs);
  for(auto C: {left, right})
  {
    CHECK(C->time_turn_minimum == 0 && C->time_turn_deadline_ns == 0);
    CHECK(C->time_turn_start == 0 && C->forced_rotate);
  }
}
static void unwound(InterpreterState & istate)
{
  RuntimeState rts(istate, nullptr);
  use_clock(rts);
  rts.append(Configuration::create());
  depth(rts, 65536);
  CHECK(step(rts) == T_CTOR);
  auto outer = rts.Q();
  auto C = rts.C();
  CHECK(rts.unwind(outer, C));
  CHECK(outer->front() != C);
  CHECK(C->time_turn_minimum == 0 && C->time_turn_deadline_ns == 0);
  // One outer front lets the nested queue own the next contested tick.
  outer->pop_front();
  Queue inner;
  inner.push_back(Configuration::create());
  inner.push_back(Configuration::create());
  rts.push_queue(&inner, NOTRACE);
  CHECK(step(rts) == T_CTOR);
  auto I = rts.C();
  CHECK(rts.unwind(&inner, I));
  CHECK(inner.front() != I);
  CHECK(I->time_turn_minimum == 0 && I->time_turn_deadline_ns == 0);
  CHECK(step(rts) == T_CTOR);
  I = rts.C();
  auto minimum = I->time_turn_minimum;
  auto deadline = I->time_turn_deadline_ns;
  I->unwind_total = rts.steps_total;  // no progress since last unwind
  CHECK(!rts.unwind(&inner, I));
  I->forced_rotate = true;  // procD hands E_UNWIND outward
  CHECK(rts.ready() && rts.C() == I);
  CHECK(I->time_turn_minimum == minimum && I->time_turn_deadline_ns == deadline);
  rts.pop_queue(NOTRACE);
}
int main()
{
  HeapScope heap;
  InterpreterState istate;
  set_host_poll(poll);
  frozen_and_cancelled(istate);
  deadline_bound(istate);
  clock_bypasses(istate);
  nested(istate);
  suspended(istate);
  forked(istate);
  unwound(istate);
  std::puts("ok: frozen cancellation deadline bypasses nested suspended fork unwind");
}
'''
    code = '''
import os, subprocess, tempfile
from curry import config
from curry.backends.cxx import curryrtbindings as native, toolchain
from cytest.buildtools import ROOT, runtime_test_command, runtime_test_environment
from pathlib import Path
for name in ('time_rotations', 'time_rotation_deferred', 'time_turn_maximum',
             'time_stack_maximum', 'time_rotation_bounded'):
  assert getattr(native.RuntimeStateBase, name).__doc__.startswith('Internal diagnostic:')
native_flags = toolchain.gc_flags()
if native.scheduler_counters_enabled():
  native_flags.append('-DSPRITE_SCHEDULER_COUNTERS')
cache = Path(ROOT, 'object-root', 'cmake', 'CMakeCache.txt')
if cache.exists() and 'TRACE:BOOL=ON' in cache.read_text():
  native_flags.append('-DSPRITE_TRACE_ENABLED')
with tempfile.TemporaryDirectory() as directory:
  source = os.path.join(directory, 'turn.cpp')
  target = os.path.join(directory, 'turn')
  with open(source, 'w') as stream:
    stream.write(%r)
  command = [config.cxx_tool(), '-std=c++17', '-O2', '-fno-strict-aliasing',
             '-pthread', '-I' + config.installed_path('include'), source,
             '-o', target, '-L' + config.installed_path('lib'), '-lcurryrt',
             '-Wl,-rpath,' + config.installed_path('lib')]
  if os.name == 'nt':
    target += '.exe'
    command = runtime_test_command(source, target)
    native_flags = [flag.replace('-D', '/D', 1) for flag in native_flags]
  command[1:1] = native_flags
  subprocess.run(command, check=True)
  subprocess.run([target], check=True, env=runtime_test_environment())
''' % source
    proc = cytest.run_in_subprocess(code, TIMEOUT, address_space=ADDRESS_SPACE)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.strip(),
        'ok: frozen cancellation deadline bypasses nested suspended fork unwind')
