'''Issue #364: resetting an interpreted Prelude must not retain each copy.'''
import cytest # from ./lib; must be first
import json
import os
import sysconfig
import unittest
from unittest import mock


# Both builds bound retention over 320 resets, except tracked objects:
# exclude the first window of instrumentation warm-up (see #402 round 3).
RETENTION_LIMITS = dict.fromkeys((
    'interpreters', 'python_modules', 'gc_node_count', 'gc_num_roots',
    'gc_literal_count', 'gc_freevar_count', 'gc_configuration_count',
    'gc_queue_count', 'gc_set_count', 'bigint_live_count', 'icurry_count',
    'process_modules', 'session_modules', 'mapped_modules'), 4)
RETENTION_LIMITS.update(blocks=5120, objects=16)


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


RETAINED_MEMORY = r'''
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
  for name, cls in (
    ('interpreters', curry.interpreter.Interpreter),
    ('python_modules', curry.objects.CurryModule),
  ):
    counts[name] = sum(type(obj) is cls for obj in objects)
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

# Warm the measuring machinery too, before the 60-reset warm-up.
json.dumps(sample())
samples = []
for n in (60, 80, 80, 80, 80):
  for _ in range(n):
    curry.reset()
  samples.append(sample())
print(json.dumps({
    'free_threaded': bool(sysconfig.get_config_var('Py_GIL_DISABLED')),
    'resets': [60, 140, 220, 300, 380],
    'retained': samples}))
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
    # Collected counts measure retention independently of resident pages.
    # Allocated blocks can still include caches and delayed frees.
    # The old object series grew 190/237/96 in its first window, then two
    # per sample. Allow <16 objects after that window (240 resets), including
    # sample bookkeeping; other limits still cover all 320 resets.
    after = sizes['retained'][-1]
    for name, limit in RETENTION_LIMITS.items():
      before = sizes['retained'][1 if name == 'objects' else 0]
      self.assertLess(after[name] - before[name], limit, (name, sizes))

  def measure(self, source, mode, jit):
    child = cytest.run_in_subprocess(
        'mode = %r\njit = %r\n' % (mode, jit) + source, timeout=300)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    sizes = json.loads(child.stdout)
    print('issue364', mode, jit, sizes)
    return sizes

  def check_samples(self, samples, free_threaded=False, retained=None):
    if retained is None:
      retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)]
    sizes = {'windows': samples, 'growth': samples[1] - samples[0],
             'free_threaded': free_threaded,
             'resets': [60, 140, 220, 300, 380], 'retained': retained}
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
    for free_threaded in (False, True):
      retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)]
      retained[-1]['objects'] += 16
      with self.assertRaisesRegex(AssertionError, 'objects'):
        self.check_samples([100] * 5, free_threaded, retained)
      for sample in retained[1:]:
        sample['objects'] = 1100
      retained[-1]['objects'] += 15
      self.check_samples([100] * 5, free_threaded, retained)

  def test_retired_libraries_bounded(self):
    """Repeated resets keep compiled-library reference growth bounded."""
    sizes = self.measure(RETAINED_MEMORY, 'new', 'off')
    retained = sizes['retained']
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
        with self.subTest(free_threaded=free_threaded, count=name):
          limit = 5120 if name == 'blocks' else 16 if name == 'objects' else 4
          retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)]
          retained[-1][name] += limit - 1
          self.check_samples([100 * 1024 * 1024] * 5, free_threaded, retained)
          retained[-1][name] += 1
          with self.assertRaisesRegex(AssertionError, name):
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
