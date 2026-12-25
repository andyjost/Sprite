'''Forward chains in lazy captures are transparent to a result copy.'''
import cytest
from cytest import raw
import curry
from curry.backends.cxx.curryrtbindings import _curryrtbindings as rt
import unittest


SOURCE = '''
data T = L | R | B T T
ident :: T -> T
ident x = x
hold :: [T] -> Int -> [T]
hold xs _ = xs
keep :: T -> (Int -> [T]) -> (Int -> [T])
keep x f = const f $! x
'''


class TestCopyForwards(cytest.TestCase):
  def setUp(self):
    super().setUp()
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    self.m = curry.compile(SOURCE, name='SnapshotForward')

  def test_suffix_reads(self):
    m = self.m
    state = raw.interp()._its
    for n in (1000, 2000):
      node = curry.term(m.L)
      suffixes = []
      for _ in range(n):
        node = m.ident(node)
        suffixes.append(node)
      # Force the chain, but not the captured list. The result copy
      # encounters the suffixes shortest first.
      goal = m.keep(node, m.hold(suffixes))
      reads = state.copy_forward_reads
      steps = curry.stats()['steps']
      result = curry.eval(goal).one()
      self.assertEqual(state.copy_forward_reads - reads, n)
      self.assertEqual(curry.stats()['steps'] - steps, n + 4)
      self.assertIsInstance(result, curry.Function)
      self.assertEqual([str(x) for x in curry.eval(result(0)).one()], ['L'] * n)

  def test_captured_endpoints(self):
    m = self.m
    p = curry.import_('Prelude')
    state = raw.interp()._its
    cases = [
        (raw.expr(m.B, m.L, m.R), ['[B L R, B L R, B L R]'], 0),
        (raw.expr(raw.choice(m.L, m.R)), ['[L, L, L]', '[R, R, R]'], 0),
        (raw.expr(raw.free()), ['[_a, _a, _a]'], 3),
    ]
    for end, answers, freevars in cases:
      chain = [end]
      for _ in range(8):
        chain.append(raw.expr(raw.fwd(chain[-1])))
      goal = raw.expr(m.hold, [chain[-1], chain[3], chain[-1]])
      reads = state.copy_forward_reads
      before = state.external_freevars
      steps = curry.stats()['steps']
      value, = raw.values(goal)
      self.assertEqual(curry.stats()['steps'], steps)
      self.assertEqual(state.copy_forward_reads - reads, 8)
      self.assertEqual(state.external_freevars - before, freevars)
      xs = value.successor(2)
      first = xs.successor(0)
      self.assertIs(first, xs.successor(1).successor(0))
      self.assertIs(first, xs.successor(1).successor(1).successor(0))
      self.assertEqual(first is end, bool(freevars))
      for prev, node in zip(chain, chain[1:]):
        self.assertIs(node.successor(0), prev)
      apply = raw.expr(p.apply, value, 0)
      self.assertEqual([str(v) for v in raw.values(apply)], answers)
      self.assertEqual(curry.stats()['steps'] - steps, 2)

  def test_longest_first_and_graph_equality(self):
    m = self.m
    state = raw.interp()._its
    for n in (1000, 2000):
      leaf = raw.expr(m.B, m.L, m.R)
      chain = [leaf]
      for _ in range(n):
        chain.append(raw.expr(raw.fwd(chain[-1])))
      goal = raw.expr(m.hold, chain[:0:-1])
      reads = state.copy_forward_reads
      value, = raw.values(goal)
      self.assertEqual(state.copy_forward_reads - reads, n)
      # The comparison used by Data.Global must respect sharing even
      # when its two inputs have different forward paths.
      self.assertEqual(rt._test_graph_equal(goal, value), (True, n))
      self.assertEqual(goal, value)
      separate = raw.expr(m.B, m.L, m.R)
      other = raw.expr(m.hold, [leaf] * (n - 1) + [separate])
      self.assertEqual(rt._test_graph_equal(goal, other), (False, n))
      self.assertEqual(goal, other)


if __name__ == '__main__':
  unittest.main()
