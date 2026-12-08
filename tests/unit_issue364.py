'''Issue #364: resetting an interpreted Prelude must not retain each copy.'''
import cytest # from ./lib; must be first
import json
import os
import unittest
from unittest import mock


MEMORY = r'''
import json, os
import curry
curry.reset(interpret=mode, jit=jit, jit_backend='auto')
def resident():
  with open('/proc/self/statm') as stream:
    return int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
for _ in range(60):
  curry.reset()
windows = [resident()]
for _ in range(4):
  for _ in range(80):
    curry.reset()
  windows.append(resident())
print(json.dumps({'resets': [60, 140, 220, 300, 380], 'windows': windows}))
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
    # #402: mimalloc/QSBR can defer reclamation on free-threaded Python.
    # Local free-threaded runs rose by up to 22 MiB; allow 32 MiB of
    # forward growth over ALL later windows, not 32 MiB per window.
    # Keep the first window bounded too: 32 MiB allows the reported
    # 16.4 MiB jump, but rejects #364's roughly 220 MB per 80 resets.
    self.assertLess(windows[1] - windows[0], 32 * 1024 * 1024, sizes)
    growth = max(windows[j] - windows[i]
                 for i in range(1, len(windows))
                 for j in range(i + 1, len(windows)))
    self.assertLess(growth, 32 * 1024 * 1024, sizes)

  def check_samples(self, samples):
    sizes = {'windows': samples}
    child = mock.Mock(returncode=0, stdout=json.dumps(sizes), stderr='')
    with mock.patch.object(cytest, 'run_in_subprocess', return_value=child), \
         mock.patch.object(os.path, 'exists', return_value=True):
      self.check_memory('all', 'off')

  def test_allocator_plateau(self):
    # Replay #402's first jump, followed by a bounded allocator plateau.
    self.check_samples([77254656] + [94404608] * 4)

  def test_allocator_oscillation(self):
    self.check_samples([n * 1024 * 1024 for n in (100, 82, 94, 99, 104)])

  def test_linear_growth_rejected(self):
    # Small per-window increments must accumulate, not each get a margin.
    with self.assertRaises(AssertionError):
      self.check_samples([n * 1024 * 1024 for n in (100, 112, 124, 136, 148)])

  def test_early_growth_rejected(self):
    with self.assertRaises(AssertionError):
      self.check_samples([n * 1024 * 1024 for n in (100, 133, 133, 133, 133)])

  def test_late_growth_rejected(self):
    with self.assertRaises(AssertionError):
      self.check_samples([n * 1024 * 1024 for n in (100, 100, 100, 100, 133)])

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
