'''Issue #364: resetting an interpreted Prelude must not retain each copy.'''
import cytest # from ./lib; must be first
import json
import os
import unittest
from unittest import mock


# Net growth limits over the 320 measured resets.  Both builds use these.
# Measurements: see #402 round 2.  Small margins also cover the sample records.
RETENTION_LIMITS = dict.fromkeys((
    'interpreters', 'python_modules', 'gc_node_count', 'gc_num_roots',
    'gc_literal_count', 'gc_freevar_count', 'gc_configuration_count',
    'gc_queue_count', 'gc_set_count', 'bigint_live_count', 'icurry_count',
    'process_modules', 'session_modules', 'mapped_modules'), 4)
RETENTION_LIMITS.update(blocks=5120, objects=320)


MEMORY = r'''
import gc, json, os, sys, sysconfig
import curry
from curry.backends.cxx import curryrtbindings as curryrt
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
  with open('/proc/self/statm') as stream:
    rss = int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
  return {'rss': rss, 'counts': counts}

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
    'windows': [s['rss'] for s in samples],
    'retained': [s['counts'] for s in samples]}))
'''


class TestIssue364(cytest.TestCase):
  def check_memory(self, mode, jit):
    if not os.path.exists('/proc/self/statm'):
      self.skipTest('resident measurement requires /proc/self/statm')
    child = cytest.run_in_subprocess(
        'mode = %r\njit = %r\n' % (mode, jit) + MEMORY, timeout=300)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    sizes = json.loads(child.stdout)
    print('issue364', mode, jit, sizes)
    windows = sizes['windows']
    # Keep the original <16 MiB guard from resets 60 to 140 on the default
    # allocator.  #402's free-threaded mimalloc/QSBR returns memory late:
    # measured later rises reached 22 MiB and returned to the same band.
    # Its 32 MiB allowance is a different allocator bound, not a skip.
    first_limit = (32 if sizes['free_threaded'] else 16) * 1024 * 1024
    self.assertLess(windows[1] - windows[0], first_limit, sizes)
    # Both builds also limit total forward growth among later endpoints.
    growth = max(windows[j] - windows[i]
                 for i in range(1, len(windows))
                 for j in range(i + 1, len(windows)))
    self.assertLess(growth, 32 * 1024 * 1024, sizes)
    # Independently of resident pages, bound net retention from 60 to 380:
    # <16 blocks/reset, <1 GC-tracked object/reset, <1/80 of each other
    # counted item/reset.  CPython's free-threaded getallocatedblocks sums
    # mimalloc's used blocks across thread heaps and abandoned pools; it
    # is not an exact live-object count (caches and delayed frees count).
    # Native malloc outside these counters remains covered by default RSS.
    before, after = sizes['retained'][0], sizes['retained'][-1]
    for name, limit in RETENTION_LIMITS.items():
      self.assertLess(after[name] - before[name], limit, (name, sizes))

  def check_samples(self, samples, free_threaded=False, retained=None):
    if retained is None:
      retained = [dict.fromkeys(RETENTION_LIMITS, 100) for _ in range(5)]
    sizes = {'windows': samples, 'free_threaded': free_threaded,
             'resets': [60, 140, 220, 300, 380], 'retained': retained}
    child = mock.Mock(returncode=0, stdout=json.dumps(sizes), stderr='')
    with mock.patch.object(cytest, 'run_in_subprocess', return_value=child), \
         mock.patch.object(os.path, 'exists', return_value=True), \
         mock.patch('builtins.print'):
      self.check_memory('all', 'off')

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
          limit = 5120 if name == 'blocks' else 320 if name == 'objects' else 4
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
