'''Issue #364: resetting an interpreted Prelude must not retain each copy.'''
import cytest # from ./lib; must be first
import json
import os
import unittest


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


class TestIssue364(cytest.TestCase):
  def check_memory(self, mode, jit):
    if not os.path.exists('/proc/self/statm'):
      self.skipTest('resident measurement requires /proc/self/statm')
    child = cytest.run_in_subprocess(
        'mode = %r\njit = %r\n' % (mode, jit) + MEMORY, timeout=300)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    sizes = json.loads(child.stdout)
    print('issue364', mode, jit, sizes)
    # The unfixed runtime retains about 220 MB over these 80 resets.
    # Leave room for allocator variation after the initial 60-reset warmup.
    self.assertLess(sizes['growth'], 16 * 1024 * 1024, sizes)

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
