"""A set can contain a function still waiting for arguments (#529, #530)."""
import cytest  # from ./lib; must be first
import curry
from curry.backends.cxx import curryrtbindings as rt


SOURCE = r'''
import Control.SetFunctions
crash1 = isEmpty (set1 (\c u -> c && u) True)
crash2 = selectValue (set1 (\c u -> c && u) True) True
three = selectValue (set1 (\a b c -> (a,b,c)) True) False True
two = selectValue (set2 (\c u -> c && u) True False)
named c u = c && u
one = selectValue (set1 named False) True
lazy = isEmpty (set1 named failed)

pv x = selectValue (set1 (\c -> (&&) c) x) True
coin = let x = False ? True in (pv x,x)
viaId x = selectValue (set1 id ((&&) x)) True
viaCoin = let x = False ? True in (viaId x,x)

repeatCall :: Int -> Bool
repeatCall n = if n == 0 then True
               else selectValue (set1 (\c u -> c && u) True) (repeatCall (n-1))
keep :: [Bool] -> Bool -> Bool
keep xs b = b || head xs
unused xs = selectValue (set1 keep xs) True
passedIn xs = selectValue (set1 id (keep xs)) True
'''


class TestFunctionMembers(cytest.TestCase):
  def check_members(self):
    module = curry.compile(SOURCE)
    diagonal = [(False, False), (True, True)]
    for search in ('fair', 'dfs'):
      for name, expected in (
          ('crash1', False), ('crash2', True), ('three', (True, False, True)),
          ('two', False), ('one', False), ('lazy', False)):
        with self.subTest(search=search, goal=name):
          self.assertEqual(list(curry.eval(module[name], search=search)), [expected])
      for name, coin in (('pv', module.coin), ('viaId', module.viaCoin)):
        with self.subTest(search=search, goal=name):
          x = curry.free()
          answers = curry.solve(module[name](x), search=search)
          self.assertCountEqual([(v, b[x]) for v, b in answers], diagonal)
          self.assertCountEqual(curry.eval(coin, search=search), diagonal)

  @cytest.with_flags(interpret='all', jit='off')
  def test_interpreted(self):
    self.check_members()

  @cytest.with_flags(interpret='off', jit='off')
  def test_compiled(self):
    self.check_members()

  @cytest.with_flags(interpret='all', jit='off', checker=True)
  def test_work(self):
    module = curry.compile(SOURCE)

    def measure(goal, arg):
      rts = rt.RuntimeState(cytest.raw.interp(), cytest.raw.expr(goal, arg))
      try:
        before = rt.gc_allocation_count()
        self.assertEqual([str(v) for v in rts.generate_values()], ['True'])
        return rt.checker_counts(rts), rt.gc_allocation_count() - before
      finally:
        rts.close()

    for n in (8, 16):
      counts, nodes = measure(module.repeatCall, n)
      self.assertEqual(counts['capsules'], n)
      self.assertLessEqual(counts['steps'], 16 * n + 4)
      self.assertLessEqual(nodes, 26 * n + 4)

    # Neither order (box under partial, partial under box) copies the list.
    for name in ('unused', 'passedIn'):
      for n in (100, 200):
        with self.subTest(goal=name, n=n):
          counts, nodes = measure(module[name], [False] * n)
          self.assertEqual(counts['capsules'], 1)
          self.assertLessEqual(counts['steps'], 16)
          self.assertLessEqual(nodes, 26)
