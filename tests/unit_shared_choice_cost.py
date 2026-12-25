'''A repeated demand for a decided choice should not fork again.'''
import cytest # from ./lib; must be first
import curry
import unittest


def measure(goal):
  before = curry.stats()['forks']
  with curry.eval(goal, search='dfs') as answers:
    values = list(answers)
  return values, curry.stats()['forks'] - before


class TestSharedChoiceCost(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    # Evaluate outside expectedFailure: a crash or a wrong answer is a failure.
    cls.addClassCleanup(curry.reset)
    cls.m = curry.import_('SharedChoiceCost')
    cls.trees = {(d, 2): measure(cls.m.tree(d, 2)) for d in (2, 4)}
    # A full collection per step makes the 16-level example impractical.
    depth = 6 if cytest.GC_STRESS else 16
    cls.sums = {(k, n): measure(cls.m.doubles(k, n))
                for k, n in ((depth//2, 2), (depth, 2), (depth, 4))}

  def test_tree_values(self):
    for (d, r), (values, _) in self.trees.items():
      # Build each expected tree from separate leaves, with no choice.
      expected = []
      for x in (1, 2):
        level = [self.m.Tip(x) for _ in range(r**d)]
        for _ in range(d):
          level = [self.m.Fork(level[i:i+r]) for i in range(0, len(level), r)]
        expected.extend(level)
      self.assertCountEqual(values, expected)

  def test_doubling_values(self):
    for (k, n), (values, _) in self.sums.items():
      self.assertCountEqual(values, [i * 2**k for i in range(1, n+1)])

  @unittest.expectedFailure
  def test_tree_forks(self):
    # Today: 7, 31 (2 * r**d - 1).
    self.assertEqual([count for _, count in self.trees.values()], [1, 1])

  @unittest.expectedFailure
  def test_doubling_forks(self):
    # Today (normal run): 511, 131071, 589818. Only n-1 decisions are needed.
    self.assertEqual([count for _, count in self.sums.values()],
                     [n-1 for k, n in self.sums])
