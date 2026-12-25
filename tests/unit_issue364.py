'''Issue #364: resetting an interpreted Prelude must not retain each copy.'''
import cytest # from ./lib; must be first
import json
import os
import statistics
import sys
import sysconfig
import time
import unittest
from unittest import mock


# Default-build limits are unchanged. Runtime-owned counts use these limits
# on both builds; free-threaded allocator counts use a longer trend below.
RETENTION_LIMITS = dict.fromkeys((
    'interpreters', 'python_modules', 'gc_node_count', 'gc_num_roots',
    'gc_literal_count', 'gc_freevar_count', 'gc_configuration_count',
    'gc_queue_count', 'gc_set_count', 'bigint_live_count', 'icurry_count',
    'process_modules', 'session_modules', 'mapped_modules'), 4)
RETENTION_LIMITS.update(blocks=5120, objects=16)


# Keep sampling every 80 resets, extending free-threaded runs to 1340.
# The median of all pairwise slopes from reset 380 onward limits the influence
# of isolated allocator spikes. This finite-horizon guard cannot prove
# bounded memory or detect every leak smaller than 0.75 per reset.
# The strict limit is 60 counts per 80-reset window, above CI drift of 33; a
# leak of one per reset still exceeds the limit by 0.25.
ALLOCATOR_STEP = 80
ALLOCATOR_RATE = 0.75
CI_ALLOCATOR_SERIES = (
    ([142236, 142114, 142459, 142063, 142286],
     [48697, 48604, 48793, 48559, 48701]),
    ([201285, 201528, 201647, 201688, 201707],
     [66736, 66737, 66738, 66739, 66740]),
    ([147932, 148317, 148432, 148476, 148509],
     [51707, 51802, 51803, 51804, 51805]),
    ([142279, 142295, 142117, 142301, 142148],
     [48697, 48698, 48605, 48700, 48607]),
)


def allocator_rate(values, resets):
  # Thirteen late readings give 78 slopes; up to three arbitrary bad
  # readings contaminate only 33, leaving 45 clean pairs. If the other
  # ten readings lie on one line, outliers cannot move the median. With
  # varying clean slopes they can move it within the clean slope range.
  x = resets[-13:]
  y = values[-13:]
  return statistics.median((y[j] - y[i]) / (x[j] - x[i])
                           for i in range(len(x))
                           for j in range(i + 1, len(x)))


# The original default guard: preserve its child text verbatim.
MEMORY = r'''
import json, os
import curry
curry.reset(interpret=mode, jit=jit, jit_backend='auto')
def resident():
  with open('/proc/self/statm') as stream:
    return int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
for _ in range(60):
  curry.reset()
before = resident()
for _ in range(80):
  curry.reset()
after = resident()
print(json.dumps({'before': before, 'after': after, 'growth': after - before}))
'''


# RSS windows have no collections or object census. Only five integer
# readings are retained; this fixed bookkeeping cannot scale with resets.
WINDOW_MEMORY = r'''
import json, os
import curry
curry.reset(interpret=mode, jit=jit, jit_backend='auto')
def resident():
  with open('/proc/self/statm') as stream:
    return int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
windows = []
for n in (60, 80, 80, 80, 80):
  for _ in range(n):
    curry.reset()
  windows.append(resident())
print(json.dumps({'windows': windows}))
'''


CENSUS = r'''
import gc, json, sys, sysconfig
import curry
from curry.backends.cxx import curryrtbindings as curryrt
from curry.backends.cxx.interface import _retired_libraries
curry.reset(interpret=mode, jit=jit, jit_backend='auto')
def sample():
  gc.collect()
  curryrt.gc_collect()
  blocks = sys.getallocatedblocks()
  objects = gc.get_objects()
  counts = {'blocks': blocks, 'objects': len(objects)}
  interpreter = curry.interpreter.Interpreter
  module = curry.objects.CurryModule
  counts['interpreters'] = sum(type(obj) is interpreter for obj in objects)
  counts['python_modules'] = sum(isinstance(obj, module) for obj in objects)
  del objects
  for name in ('gc_node_count', 'gc_num_roots', 'gc_literal_count',
               'gc_freevar_count', 'gc_configuration_count', 'gc_queue_count',
               'gc_set_count', 'bigint_live_count', 'icurry_count'):
    counts[name] = getattr(curryrt, name)()
  modules = curryrt.Module.getall()
  counts['process_modules'] = len(modules)
  counts['mapped_modules'] = sum(m.shlib is not None for m in modules.values())
  counts['session_modules'] = len(curryrt.Module.getall(curry._interpreter_._its))
  counts['retired_libraries'] = len(_retired_libraries)
  return counts
'''

RETAINED_MEMORY = CENSUS + r'''
# Warm the measuring machinery too, before the 60-reset warm-up.
json.dumps(sample())
free_threaded = bool(sysconfig.get_config_var('Py_GIL_DISABLED'))
windows = [60, 80, 80, 80, 80] + ([80] * 12 if free_threaded else [])
resets = []
samples = []
for n in windows:
  for _ in range(n):
    curry.reset()
  samples.append(sample())
  resets.append(sum(windows[:len(samples)]))
print(json.dumps({
    'free_threaded': bool(sysconfig.get_config_var('Py_GIL_DISABLED')),
    'resets': resets,
    'retained': samples,
    'tracked_sample_records': sum(gc.is_tracked(s) for s in samples)}))
'''


class TestIssue364(cytest.TestCase):
  def check_memory(self, mode, jit):
    if not os.path.exists('/proc/self/statm'):
      self.skipTest('resident measurement requires /proc/self/statm')
    free_threaded = bool(sysconfig.get_config_var('Py_GIL_DISABLED'))
    if not free_threaded:
      original = self.measure(MEMORY, mode, jit)
      self.assertLess(original['growth'], 16 * 1024 * 1024, original)
    sizes = self.measure(WINDOW_MEMORY, mode, jit)
    windows = sizes['windows']
    # Free-threaded mimalloc/QSBR releases pages late; #402 observed rises
    # of 22 MiB followed by a return to the same band. The default's first
    # window is guarded only by the unchanged child above.
    if free_threaded:
      self.assertLess(windows[1] - windows[0], 32 * 1024 * 1024, sizes)
    # Both builds also limit total forward growth among later endpoints.
    growth = max(windows[j] - windows[i]
                 for i in range(1, len(windows))
                 for j in range(i + 1, len(windows)))
    self.assertLess(growth, 32 * 1024 * 1024, sizes)
    sizes = self.measure(RETAINED_MEMORY, mode, jit)
    self.check_retained(sizes, free_threaded)

  def check_retained(self, sizes, free_threaded):
    # Free-threaded counts get twelve extra windows: late
    # slope distinguishes sustained retention from the observed movement.
    # Each retained sample dict is itself tracked on free-threaded Python;
    # report that bookkeeping explicitly, without subtracting from counts.
    after = sizes['retained'][-1]
    for name, limit in RETENTION_LIMITS.items():
      if free_threaded and name in ('blocks', 'objects'):
        rate = allocator_rate([s[name] for s in sizes['retained']],
                              sizes['resets'])
        self.assertLess(rate, ALLOCATOR_RATE, (name, rate, sizes))
        continue
      before = sizes['retained'][1 if name == 'objects' else 0]
      if name == 'objects' and sys.version_info[:2] == (3, 11):
        # The 3.11 census can dip at 140, then settle below the 60-reset
        # reading. Exclude that dip only if BOTH the whole run and the
        # last two windows still pass the original growth limit.
        first, _, settled = sizes['retained'][:3]
        if before[name] < min(first[name], settled[name]):
          before = min((first, settled), key=lambda row: row[name])
      self.assertLess(after[name] - before[name], limit, (name, sizes))

  def measure(self, source, mode, jit):
    # Long free-threaded children get six minutes, allowing twice local
    # runtime plus headroom for LLVM hot compilation. Other limits stay.
    long_child = (source == RETAINED_MEMORY and
                  bool(sysconfig.get_config_var('Py_GIL_DISABLED')))
    started = time.monotonic()
    child = cytest.run_in_subprocess(
        'mode = %r\njit = %r\n' % (mode, jit) + source, timeout=360 if long_child else 300)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    sizes = json.loads(child.stdout)
    sizes['elapsed_seconds'] = round(time.monotonic() - started, 3)
    print('issue364', mode, jit, sizes)
    return sizes

  def check_samples(self, samples, free_threaded=False, retained=None, resets=None):
    if retained is None:
      retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)]
    sizes = {'windows': samples, 'growth': samples[1] - samples[0],
             'free_threaded': free_threaded,
             'resets': resets or [60 + i * (ALLOCATOR_STEP if free_threaded else 80)
                                  for i in range(5)], 'retained': retained}
    child = mock.Mock(returncode=0, stdout=json.dumps(sizes), stderr='')
    with mock.patch.object(cytest, 'run_in_subprocess', return_value=child), \
         mock.patch.object(os.path, 'exists', return_value=True), \
         mock.patch.object(sysconfig, 'get_config_var', return_value=free_threaded), \
         mock.patch('builtins.print'):
      self.check_memory('all', 'off')

  def test_original_guard_child(self):
    # Frozen from fd135c26, independently of the child constants above.
    expected = r'''
import json, os
import curry
curry.reset(interpret=mode, jit=jit, jit_backend='auto')
def resident():
  with open('/proc/self/statm') as stream:
    return int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
for _ in range(60):
  curry.reset()
before = resident()
for _ in range(80):
  curry.reset()
after = resident()
print(json.dumps({'before': before, 'after': after, 'growth': after - before}))
'''
    sizes = {'windows': [100] * 5, 'free_threaded': False,
             'retained': [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)],
             'growth': 0}
    child = mock.Mock(returncode=0, stdout=json.dumps(sizes), stderr='')
    with mock.patch.object(cytest, 'run_in_subprocess', return_value=child) as run, \
         mock.patch.object(os.path, 'exists', return_value=True), \
         mock.patch('sysconfig.get_config_var', return_value=0), \
         mock.patch('builtins.print'):
      self.check_memory('all', 'off')
    self.assertEqual(run.call_args_list[0].args[0],
                     "mode = 'all'\njit = 'off'\n" + expected)

  def test_post_warmup_objects(self):
    retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)]
    retained[-1]['objects'] += 16
    with self.assertRaisesRegex(AssertionError, r": \('objects',"):
      self.check_samples([100] * 5, False, retained)
    for sample in retained[1:]:
      sample['objects'] = 1100
    retained[-1]['objects'] += 15
    self.check_samples([100] * 5, False, retained)

  def test_311_object_census(self):
    for readings in ([40632, 40550, 40599, 40596, 40596],
                     [40630, 40548, 40597, 40595, 40595]):
      retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in readings]
      for row, count in zip(retained, readings):
        row['objects'] = count
      with mock.patch.object(sys, 'version_info', (3, 11)):
        self.check_samples([100] * 5, False, retained)
        for baseline in (0, 2):
          retained[baseline]['objects'] = readings[-1] - 16
          with self.assertRaisesRegex(AssertionError, r": \('objects',"):
            self.check_samples([100] * 5, False, retained)
          retained[baseline]['objects'] = readings[baseline]
      with mock.patch.object(sys, 'version_info', (3, 12)):
        with self.assertRaisesRegex(AssertionError, r": \('objects',"):
          self.check_samples([100] * 5, False, retained)

  def test_reset_releases_descriptor_types(self):
    counts = self.measure(CENSUS + r'''
import weakref
alive = []
for n in (8, 16):
  old = []
  for _ in range(n):
    old.append(weakref.ref(type(curry.import_('Prelude'))))
    curry.reset()
  gc.collect()
  alive.append(sum(ref() is not None for ref in old))
print(json.dumps(dict(alive=alive)))
''', 'all', 'off')
    self.assertEqual(counts['alive'], [0, 0])

  def test_census_counts_held_facades(self):
    counts = self.measure(CENSUS + r'''
held = []
curry.import_('Prelude')
before = sample()['python_modules']
for _ in range(5):
  held.append(curry.import_('Prelude'))
  curry.reset()
print(json.dumps(dict(before=before, after=sample()['python_modules'])))
''', 'all', 'off')
    self.assertEqual(counts['after'] - counts['before'], 5, counts)

  def test_retired_libraries_bounded(self):
    """Repeated resets keep compiled-library reference growth bounded."""
    sizes = self.measure(RETAINED_MEMORY, 'new', 'off')
    retained = sizes['retained']
    if sizes.get('free_threaded'):
      self.check_retained(sizes, True)
    if not retained[0]['mapped_modules']:
      self.skipTest('child loaded no compiled library')
    self.assertLess(retained[-1]['retired_libraries'] -
                    retained[0]['retired_libraries'], 4, sizes)

  def test_retired_libraries_require_compiled_module(self):
    sizes = {'retained': [{'mapped_modules': 0}]}
    with mock.patch.object(self, 'measure', return_value=sizes):
      with self.assertRaisesRegex(unittest.SkipTest, 'no compiled library'):
        self.test_retired_libraries_bounded()

  def test_allocator_plateau(self):
    # Replay #402's jump and plateau only under the free-threaded allowance.
    self.check_samples([77254656] + [94404608] * 4, free_threaded=True)

  def test_allocator_oscillation(self):
    for free_threaded in (False, True):
      self.check_samples([n * 1024 * 1024 for n in (100, 82, 94, 99, 104)],
                         free_threaded)

  def test_linear_growth_rejected(self):
    # Small per-window increments must accumulate, not each get a margin.
    for free_threaded in (False, True):
      with self.assertRaises(AssertionError):
        self.check_samples([n * 1024 * 1024 for n in (100, 112, 124, 136, 148)],
                           free_threaded)

  def test_allocator_ci_vectors(self):
    # Preserve the five CI observations and extend with either a plateau
    # or repeated observed noise. Extra readings here are synthetic;
    # the real child measures all seventeen samples.
    resets = [60 + 80 * i for i in range(17)]
    for blocks, objects in CI_ALLOCATOR_SERIES:
      for name, values in (('blocks', blocks), ('objects', objects)):
        for tail in ([values[-1]] * 12, values[1:] * 3):
          with self.subTest(name=name, values=values, tail=tail):
            retained = [dict.fromkeys(RETENTION_LIMITS, 100)
                        for _ in resets]
            for row, value in zip(retained, values + tail):
              row[name] = value
            self.check_samples([100] * 5, True, retained, resets)
            # One retained block/object per reset: +80 per window,
            # +320 in the original run and +1280 in the extended run.
            for t, row in zip(resets, retained):
              row[name] += t - resets[0]
            with self.assertRaisesRegex(AssertionError, r": \('%s'," % name):
              self.check_samples([100] * 5, True, retained, resets)

  def test_allocator_isolated_spikes(self):
    resets = [60 + 80 * i for i in range(17)]
    for name in ('blocks', 'objects'):
      retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in resets]
      for i in (5, 10, 15):
        retained[i][name] += 4000
      self.check_samples([100] * 5, True, retained, resets)
      for t, row in zip(resets, retained):
        row[name] += t - resets[0]
      with self.assertRaisesRegex(AssertionError, r": \('%s'," % name):
        self.check_samples([100] * 5, True, retained, resets)

  def test_allocator_continuing_ci_drift(self):
    resets = [60 + 80 * i for i in range(17)]
    # Only reading 4 of each CI prefix enters the late window. Thus the
    # hand slopes are 33/80 = .4125, 19/80 = .2375, 44/80 = .55;
    # objects continuing by one per window have slope 1/80 = .0125.
    for series, increment, expected in ((2, 33, .4125), (1, 19, .2375),
                                        (2, 44, .55), (1, 44, .55)):
      for name, values, step, slope in (
          ('blocks', CI_ALLOCATOR_SERIES[series][0], increment, expected),
          ('objects', CI_ALLOCATOR_SERIES[series][1], 1, .0125)):
        for leak in (0, 80):
          with self.subTest(series=series, metric=name, step=step, leak=leak):
            readings = values + [values[-1] + step * i for i in range(1, 13)]
            readings = [v + leak * i for i, v in enumerate(readings)]
            self.assertEqual(allocator_rate(readings, resets), slope + leak / 80)
            retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in resets]
            for row, value in zip(retained, readings):
              row[name] = value
            if leak:
              with self.assertRaisesRegex(AssertionError, r": \('%s'," % name):
                self.check_samples([100] * 5, True, retained, resets)
            else:
              self.check_samples([100] * 5, True, retained, resets)

  def test_allocator_rate_boundary(self):
    resets = [60 + 80 * i for i in range(17)]
    # Independent indices: resets 380 through 1340, inclusive. Pin the
    # actual 78 inputs as well as the median, since many subsets of a line
    # have the same slope. Early readings deliberately lie off that line.
    late = (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16)
    for name in ('blocks', 'objects'):
      for step in (59, 60):
        readings = [9000, 3000, 8000, 2000] + [100 + step * i for i in range(13)]
        expected = [(readings[j] - readings[i]) / (resets[j] - resets[i])
                    for i in late for j in late if j > i]
        captured = []
        median = statistics.median
        def capture(slopes):
          captured.extend(slopes)
          return median(captured)
        with mock.patch.object(statistics, 'median', side_effect=capture):
          self.assertEqual(allocator_rate(readings, resets), step / 80)
        self.assertEqual(captured, expected)
        retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in resets]
        for row, value in zip(retained, readings):
          row[name] = value
        if step == 59:  # 59/80 = .7375 passes; 60/80 = .75 fails equality.
          self.check_samples([100] * 5, True, retained, resets)
        else:
          with self.assertRaisesRegex(AssertionError, r": \('%s'," % name):
            self.check_samples([100] * 5, True, retained, resets)

  def test_measure_timeouts(self):
    child = mock.Mock(returncode=0, stdout='{}', stderr='')
    for free_threaded in (False, True):
      for source in (MEMORY, WINDOW_MEMORY, RETAINED_MEMORY):
        with mock.patch.object(cytest, 'run_in_subprocess', return_value=child) as run, \
             mock.patch.object(sysconfig, 'get_config_var', return_value=free_threaded), \
             mock.patch('builtins.print'):
          self.measure(source, 'all', 'hot')
        expected = 360 if free_threaded and source == RETAINED_MEMORY else 300
        self.assertEqual(run.call_args.kwargs['timeout'], expected)

  def test_early_growth_rejected(self):
    base = 100 * 1024 * 1024
    for free_threaded, mib in ((False, 16), (True, 32)):
      with self.subTest(free_threaded=free_threaded):
        at = base + mib * 1024 * 1024
        self.check_samples([base] + [at - 1] * 4, free_threaded)
        with self.assertRaises(AssertionError):
          self.check_samples([base] + [at] * 4, free_threaded)

  def test_late_growth_rejected(self):
    base = 100 * 1024 * 1024
    low = 90 * 1024 * 1024
    at = low + 32 * 1024 * 1024
    for free_threaded in (False, True):
      with self.subTest(free_threaded=free_threaded):
        self.check_samples([base, low, low, low, at - 1], free_threaded)
        with self.assertRaises(AssertionError):
          self.check_samples([base, low, low, low, at], free_threaded)

  def test_default_tapered_growth_rejected(self):
    with self.assertRaises(AssertionError):
      self.check_samples([n * 1024 * 1024 for n in (100, 120, 121, 122, 123)])

  def test_retention_growth_rejected(self):
    # Literal expectations pin every limit independently of the decision.
    for free_threaded in (False, True):
      for name in RETENTION_LIMITS:
        if free_threaded and name in ('blocks', 'objects'):
          continue
        with self.subTest(free_threaded=free_threaded, count=name):
          limit = 5120 if name == 'blocks' else 16 if name == 'objects' else 4
          retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)]
          retained[-1][name] += limit - 1
          self.check_samples([100 * 1024 * 1024] * 5, free_threaded, retained)
          retained[-1][name] += 1
          with self.assertRaisesRegex(AssertionError, r": \('%s'," % name):
            self.check_samples([100 * 1024 * 1024] * 5, free_threaded, retained)

  def test_interpreted_without_jit(self):
    self.check_memory('all', 'off')

  def test_interpreted_default_jit(self):
    self.check_memory('all', 'hot')

  def test_default_flags(self):
    self.check_memory('new', 'hot')

  def test_old_objects_stay_stale(self):
    child = cytest.run_in_subprocess(r'''
import curry
curry.reset(interpret='all', jit='off')
old_module = curry.import_('Prelude')
old_term = old_module.id(42)
old_results = curry.eval(old_term)
old_record = curry.info(old_module)
for _ in range(80):
  curry.reset()
for name, use in (('term', lambda: curry.eval(old_term).one()),
                  ('module', lambda: old_module.id),
                  ('results', lambda: next(old_results)),
                  ('record', lambda: old_record.name)):
  try:
    use()
  except curry.StaleError:
    pass
  else:
    raise AssertionError('old %s survived reset' % name)
assert curry.eval(curry.term(43)).one() == 43
print('old term, module, results and record are stale')
''', timeout=300)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)


if __name__ == '__main__':
  unittest.main()
