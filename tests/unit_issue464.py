'''Issue #464: typed result conversion and comparison preserve DAG sharing.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.interpreter.conversions import ToPython
from curry.objects import terms
from curry.typecheck.exprtype import parse_type


SOURCE = '''
data Tree a = Leaf a | Fork (Tree a) (Tree a)
tower :: Int -> a -> Tree a
tower n x = if n == 0 then Leaf x else let t = tower (n-1) x in Fork t t
'''


class TestIssue464(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')
    self.module = curry.compile(SOURCE, name='Sharing464')

  def tower(self, height, value=7):
    return curry.eval(self.module.tower(height, value)).one()

  def test_conversion_counts_and_identity(self):
    original = ToPython._steps
    counts = []
    for height in (8, 16):
      calls = []
      def counted(converter, *args):
        calls.append(1)
        return original(converter, *args)
      goal = self.module.tower(height, 7)
      with patch.object(ToPython, '_steps', counted):
        result = curry.eval(goal).one()
      counts.append(len(calls))
      pending, seen = [result], set()
      while pending:
        value = pending.pop()
        if id(value) in seen:
          continue
        seen.add(id(value))
        if isinstance(value, self.module.Fork):
          left, right = value.args
          self.assertIs(left, right)
          pending.extend((left, right))
      self.assertEqual(len(seen), height + 1)
      self.assertLessEqual(len(calls), 2 * height + 3)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_memo_is_per_result_and_per_native_fallback(self):
    first, second = self.tower(3), self.tower(3)
    self.assertIsNot(first, second)
    self.assertEqual(first, second)
    node = first._node
    pair = cytest.raw.expr((node, node))
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp, '(Sharing464.Tree Int, Sharing464.Tree Int)')
    converter = ToPython(interp=interp)
    a, b = converter(pair, typeexpr=ty)
    self.assertIs(a, b)
    self.assertIsNot(a, converter(pair, typeexpr=ty)[0])

  def test_equal_separately_built_subterms(self):
    M = self.module
    shared = self.tower(4)
    def tree(n):
      return M.Fork(tree(n-1), tree(n-1)) if n else M.Leaf(7)
    separate = curry.eval(tree(4)).one()
    self.assertIsNot(separate.args[0], separate.args[1])
    self.assertEqual(shared, separate)
    self.assertEqual(hash(shared), hash(separate))
    self.assertNotEqual(shared, self.tower(4, 8))

  def test_comparison_visits_distinct_nodes(self):
    from curry import inspect
    first, second = self.tower(16), self.tower(16)
    original = inspect.isa_ctor
    with patch.object(inspect, 'isa_ctor', wraps=original) as visits:
      self.assertEqual(hash(first), hash(second))
      self.assertEqual(first, second)
    self.assertLessEqual(visits.call_count, 4 * 19)
    key = terms._graph_key(first._node)
    self.assertLessEqual(len(key.records), 19)
    # Equality must inspect structure even when the cached hashes collide.
    different = terms._graph_key(self.tower(16, 9)._node)
    different.hash = key.hash
    self.assertNotEqual(key, different)

  def test_list_descendants_remain_independent(self):
    result = self.tower(2, [1, 2])
    left, right = result.args
    self.assertIsNot(left, right)
    leaves = [left.args[0], left.args[1], right.args[0], right.args[1]]
    lists = [leaf.args[0] for leaf in leaves]
    self.assertEqual(len({id(x) for x in lists}), 4)
    lists[0].append(3)
    self.assertEqual(lists[1:], [[1, 2]] * 3)

  def test_shared_tuple_and_mutable_tuple_descendants(self):
    interp = cytest.raw.interp()
    for payload, signature, shared in (
        ((1, 2), '((Int, Int), (Int, Int))', True),
        (([1], 2), '(([Int], Int), ([Int], Int))', False)):
      node = cytest.raw.expr(payload)
      pair = cytest.raw.expr((node, node))
      ty, _ = parse_type(interp, signature)
      for native in (False, True):
        left, right = ToPython(interp=interp, native=native)(pair, typeexpr=ty)
        self.assertEqual(left, right)
        self.assertEqual(left is right, shared)
        if not shared:
          self.assertIsNot(left[0], right[0])

  def test_nullary_constructor_and_empty_list_at_two_types(self):
    interp = cytest.raw.interp()
    nothing = curry.import_('Prelude').Nothing._node
    empty = cytest.raw.expr([])
    node = cytest.raw.expr((nothing, nothing, empty, empty))
    ty, _ = parse_type(interp, '(Maybe Int, Maybe Bool, [Int], [Char])')
    for native in (False, True):
      a, b, ints, text = ToPython(interp=interp, native=native)(node, typeexpr=ty)
      self.assertIsNot(a, b)
      self.assertEqual(curry.typeof(a), 'Maybe Int')
      self.assertEqual(curry.typeof(b), 'Maybe Bool')
      self.assertEqual(ints, [])
      self.assertEqual(text, '')
    ty, _ = parse_type(interp, '(Maybe a, Maybe b)')
    a, b = ToPython(interp=interp)(cytest.raw.expr((nothing, nothing)), typeexpr=ty)
    self.assertIsNot(a, b)
    self.assertNotEqual(a._typeexpr, b._typeexpr)

  def test_supported_forward_cycle_behavior(self):
    ref = cytest.raw.ref
    cycle = cytest.raw.expr(ref('x'), x=ref('x'))
    for native in (False, True):
      converter = ToPython(native=native)
      self.assertIs(converter(cycle), cycle)
    with self.assertRaisesRegex(ValueError, 'cyclic forward chain'):
      ToPython()(cytest.raw.expr([cycle]))
    # Constructor cycles use the established ancestor-reference key.
    M = self.module
    node = cytest.raw.expr(ref('x'), x=[M.Fork.symbol._info, ref('x'), M.Leaf(1)])
    self.assertEqual(terms._graph_key(node), terms._graph_key_general(node))
    self.assertEqual(hash(terms._graph_key(node)), hash(terms._graph_key(node)))


if __name__ == '__main__':
  unittest.main()
