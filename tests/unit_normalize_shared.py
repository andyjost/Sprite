'''Clean acyclic sharing is normalized once per invocation.'''
import cytest
import curry
import time
import unittest

SOURCE = '''
data T = L | L2 | B T T
tree :: Int -> T
tree n = if n == 0 then L else let t = tree (n-1) in B t t
f :: Int -> Int
f n = const 1 $!! tree n
g :: Int -> Int
g n = const 1 $## tree n
pairChoice :: (Int, Int)
pairChoice = let x = 0 ? 1 in (x, x)
sharedChoice :: T
sharedChoice = let t = B (L ? L2) L in B t t
freeShared :: T
freeShared = let t = B x L in B t t where x free
failedShared :: T
failedShared = let t = B failed L in B t t
functionShared :: T
functionShared = let t = B (id L) L in B t t
cycleFail :: Int
cycleFail = let t = B failed t in const 1 $!! t
cycleChoice :: Int
cycleChoice = let t = B (failed ? failed) t in const 1 $!! t
'''

class TestNormalizeShared(cytest.TestCase):
  def test_linear_visits(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    measured = []
    for name in ('f', 'g'):
      for depth in (14, 18, 22):
        goal = getattr(m, name)(depth)
        before = curry.stats()
        visits = cytest.raw.interp()._its.normalization_visits
        start = time.perf_counter()
        value = curry.eval(goal).one()
        elapsed = time.perf_counter() - start
        after = curry.stats()
        self.assertEqual(value, 1)
        count = cytest.raw.interp()._its.normalization_visits - visits
        measured.append((name, depth, count))
        self.assertEqual(after['steps'] - before['steps'], 3 * depth + 5)
        print('MEASURE', name, depth,
              count,
              after['steps'] - before['steps'], '%.6f' % elapsed, flush=True)

    for name, depth, count in measured:
      with self.subTest(operation=name, depth=depth):
        self.assertLessEqual(count, 2 * depth + 4)

  def test_result_and_repeat(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    for depth in (14, 22):
      tree = cytest.raw.expr(m.L)
      for _ in range(depth):
        tree = cytest.raw.expr(m.B, tree, tree)
      for repeat in range(2):
        visits = cytest.raw.interp()._its.normalization_visits
        before = curry.stats()['steps']
        result, = cytest.raw.values(tree)
        count = cytest.raw.interp()._its.normalization_visits - visits
        self.assertEqual(curry.stats()['steps'], before)
        self.assertEqual(count, depth + 1)
        print('RESULT', depth, repeat, count, flush=True)
        # Keep the same input graph for the second normalization.

  def test_shared_ground_list(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    prelude = curry.import_('Prelude')
    for size in (32, 64):
      shared = cytest.raw.expr(list(range(size)))
      tree = shared
      for _ in range(size):
        tree = cytest.raw.expr(prelude['(,)'], tree, shared)
      visits = cytest.raw.interp()._its.normalization_visits
      value, = cytest.raw.values(tree)
      count = cytest.raw.interp()._its.normalization_visits - visits
      self.assertLessEqual(count, 3 * size + 1)
      print('LIST', size, count, flush=True)

  def test_terminating_cycles(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    for name in ('cycleFail', 'cycleChoice'):
      self.assertEqual(list(curry.eval(getattr(m, name))), [], name)

  def test_semantics(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    expected = {
        'pairChoice': (['(0, 0)', '(1, 1)'], 2),
        'sharedChoice': (['B (B L L) (B L L)', 'B (B L2 L) (B L2 L)'], 2),
        'freeShared': (['B (B _a L) (B _a L)'], 1),
        'failedShared': ([], 2),
        'functionShared': (['B (B L L) (B L L)'], 1),
    }
    for name, (answers, steps) in expected.items():
      before = curry.stats()
      values = [str(x) for x in cytest.raw.values(cytest.raw.expr(getattr(m, name)))]
      self.assertEqual(values, answers, name)
      self.assertEqual(curry.stats()['steps'] - before['steps'], steps, name)

if __name__ == '__main__':
  unittest.main()
