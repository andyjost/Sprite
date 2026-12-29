'''Issue #471: a tuple keeps its identity across a constructor boundary.'''
import cytest # from ./lib; must be first
import unittest
import curry
from curry.interpreter.conversions import ToPython
from curry.typecheck.exprtype import parse_type


SOURCE = '''
data Box = Box (Int, Int)
mix :: (Int, Int) -> ((Int, Int), Box)
mix p = (p, Box p)
other :: (Int, Int) -> (Box, (Int, Int))
other p = (Box p, p)
data Fields a = Fields a a a
data Tree = Tip (Int, Int) | Fork Tree Tree
'''


class CountingConverter(ToPython):
  visits = 0

  def _steps(self, *args):
    # Count generator entries, not frames created for memo hits.
    self.visits += 1
    return (yield from super()._steps(*args))


class TestIssue471(cytest.TestCase):
  def setUp(self):
    # Compiled objects stay mapped by name across interpreter resets.
    self.name = 'MixedSharing_' + self._testMethodName

  @cytest.hardreset
  def test_both_orders(self):
    for name, flags in (('MixedSharing', {}), (self.name, dict(interpret='all', jit='off'))):
      curry.reset(**flags)
      M = curry.compile(SOURCE, name=name)
      for goal, reverse in ((M.mix, False), (M.other, True)):
        with self.subTest(flags=flags, reverse=reverse):
          term = goal((91827, 91828))
          result = curry.eval(term).one()
          pair, box = reversed(result) if reverse else result
          self.assertEqual(pair, (91827, 91828))
          self.assertIs(pair, box.args[0])

  def test_fields_and_equal_but_distinct_pairs(self):
    M = curry.compile(SOURCE, name=self.name)
    interp = cytest.raw.interp()
    p = cytest.raw.expr((91827, 91828))
    q = cytest.raw.expr((91827, 91828))
    self.assertNotEqual(p.id(), q.id())
    fields = cytest.raw.expr(M.Fields, p, q, p)
    # p is encountered directly first, q through the constructor first.
    root = cytest.raw.expr((p, fields, q))
    ty, _ = parse_type(interp,
        f'((Int, Int), {M.__name__}.Fields (Int, Int), (Int, Int))')
    for native in (False, True):
      with self.subTest(native=native):
        a, record, b = ToPython(interp=interp, native=native)(root, typeexpr=ty)
        self.assertEqual(a, b)
        self.assertIsNot(a, b)
        self.assertIs(record.args[0], a)
        self.assertIs(record.args[1], b)
        self.assertIs(record.args[2], a)

  def test_type_and_result_isolation(self):
    M = curry.compile(SOURCE, name=self.name)
    interp = cytest.raw.interp()
    pair = cytest.raw.expr(([], 91827))
    fields = cytest.raw.expr(M.Fields, pair, pair, pair)
    root = cytest.raw.expr((pair, fields, pair))
    ty, _ = parse_type(interp,
        f'(([Int], Int), {M.__name__}.Fields ([Int], Int), (String, Int))')
    for native in (False, True):
      convert = ToPython(interp=interp, native=native)
      direct, record, text = convert(root, typeexpr=ty)
      self.assertEqual(text, ('', 91827))
      direct[0].append(1)
      for field in record.args:
        self.assertIs(field, direct)
        self.assertEqual(field[0], [1])
      again, _, _ = convert(root, typeexpr=ty)
      self.assertIsNot(again, direct)
      self.assertEqual(again, ([], 91827))

  def test_unshared_work(self):
    M = curry.compile(SOURCE, name=self.name)
    interp = cytest.raw.interp()
    for n in (100, 1000):
      expected = [(i, i + 1) for i in range(10000, 10000 + 2*n, 2)]
      pairs = [cytest.raw.expr(p) for p in expected]
      ty, _ = parse_type(interp, '[(Int, Int)]')
      convert = CountingConverter(interp=interp)
      self.assertEqual(convert(cytest.raw.expr(pairs), typeexpr=ty), expected)
      self.assertEqual(convert._routes, [1, 0])
      self.assertEqual(convert.visits, 0)

      boxes = [cytest.raw.expr(M.Box, p) for p in pairs]
      ty, _ = parse_type(interp, f'[{M.__name__}.Box]')
      convert = CountingConverter(interp=interp)
      result = convert(cytest.raw.expr(boxes), typeexpr=ty)
      self.assertEqual([r.args[0] for r in result], expected)
      # One list and at most one box, tuple and two scalars per row.
      self.assertLessEqual(convert.visits, 1 + 4*n)

  def test_shared_depth_and_length(self):
    M = curry.compile(SOURCE, name=self.name)
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp, f'((Int, Int), {M.__name__}.Tree, [(Int, Int)])')
    p = cytest.raw.expr((91827, 91828))
    for n in (32, 64, 100000):
      tree = cytest.raw.expr(M.Tip, p)
      for _ in range(n):
        tree = cytest.raw.expr(M.Fork, tree, tree)
      root = cytest.raw.expr((p, tree, [p] * n))
      convert = CountingConverter(interp=interp)
      direct, branch, items = convert(root, typeexpr=ty)
      # One visit per fork plus the root, pair, two ints, tip and list.
      self.assertEqual(convert.visits, n + 6)
      self.assertEqual(len(items), n)
      self.assertTrue(all(item is direct for item in items))
      for _ in range(n):
        left, right = branch.args
        self.assertIs(left, right)
        branch = left
      self.assertIs(branch.args[0], direct)


if __name__ == '__main__':
  unittest.main()
