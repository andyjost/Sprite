'''Issue #464: typed result conversion and comparison preserve DAG sharing.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.interpreter.conversions import ToPython, _conversion
from curry.objects import terms
from curry.typecheck.exprtype import parse_type


SOURCE = '''
data Tree a = Leaf a | Fork (Tree a) (Tree a)
tower :: Int -> a -> Tree a
tower n x = if n == 0 then Leaf x else let t = tower (n-1) x in Fork t t
data Pair = Pair Char Char
dup :: Char -> Pair
dup c = Pair c c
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

  def test_plain_native_containers_do_not_walk_python_nodes(self):
    # The old sharing prescan made Python wrappers and inspection calls for
    # every character, scalar and list cell before native conversion began.
    # Count that work, independently of machine speed or profiler overhead.
    from curry import inspect
    for payload in ('x' * 4096, list(range(4096)),
                    [(i, i + 1) for i in range(512)]):
      node = cytest.raw.expr(payload)
      converter = ToPython(interp=cytest.raw.interp())
      with patch.object(inspect, 'isa_fwd', wraps=inspect.isa_fwd) as forwards, \
          patch.object(converter, '_python', wraps=converter._python) as fallback:
        result = converter(node)
      self.assertEqual(result, payload)
      self.assertEqual(fallback.call_count, 0)
      self.assertEqual(forwards.call_count, 0)

  def test_raw_constructor_does_not_copy_an_unapplied_term(self):
    M = self.module
    leaf = cytest.raw.expr(M.Leaf, 7)
    value = leaf
    with patch.object(terms.Term, 'from_symbol', wraps=terms.Term.from_symbol) as copied:
      for _ in range(256):
        value = cytest.raw.expr(M.Fork, value, leaf)
    self.assertEqual(copied.call_count, 0)
    for _ in range(256):
      self.assertEqual(value.info.name, 'Fork')
      value, right = value.successors
      self.assertEqual(right.id(), leaf.id())
    self.assertEqual(value.id(), leaf.id())
    constructor = M.Fork
    curry.reset()
    with self.assertRaises(curry.StaleError):
      cytest.raw.expr(constructor, leaf, leaf)

  def test_shared_containers_beyond_list_spines(self):
    interp = cytest.raw.interp()
    pair = cytest.raw.expr((91827, 91828))
    text = cytest.raw.expr('not an interned one-character string')
    for node, signature in (
        (cytest.raw.expr([pair, pair]), '[(Int, Int)]'),
        (cytest.raw.expr([text, text]), '[String]'),
        (cytest.raw.expr([[pair], [pair]]), '[[(Int, Int)]]')):
      ty, _ = parse_type(interp, signature)
      result = ToPython(interp=interp)(node, typeexpr=ty)
      left, right = result
      if signature.startswith('[['):
        self.assertIsNot(left, right)
        left, right = left[0], right[0]
      self.assertIs(left, right)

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

  def test_char_aliasing_reproducer(self):
    left, right = curry.eval(self.module.dup(curry.Char('a'))).one().args
    self.assertIsNot(left, right)
    left.note = ['changed']
    self.assertFalse(hasattr(right, 'note'))

  def test_shared_char_containers_are_copied(self):
    interp = cytest.raw.interp()
    for payload, signature in ((curry.Char('a'), 'Char'),
        ((curry.Char('a'), 1), '(Char, Int)')):
      result = self.tower(1, payload)
      left, right = (x.args[0] for x in result.args)
      if isinstance(left, tuple):
        self.assertIsNot(left, right)
        left, right = left[0], right[0]
      self.assertIsNot(left, right)
      left.note = ['changed']
      self.assertFalse(hasattr(right, 'note'))
      node = cytest.raw.expr(payload)
      pair = cytest.raw.expr((node, node))
      ty, _ = parse_type(interp, '(%s, %s)' % (signature, signature))
      for native in (False, True):
        left, right = ToPython(interp=interp, native=native)(pair, typeexpr=ty)
        if isinstance(left, tuple):
          self.assertIsNot(left, right)
          left, right = left[0], right[0]
        self.assertIsNot(left, right)
        left.note = ['changed']
        self.assertFalse(hasattr(right, 'note'))

  def test_memo_dropped_after_exception_with_completed_entries(self):
    import gc
    import weakref
    node = self.tower(2)._node
    marker = self.module.Leaf(91827)._node
    root = cytest.raw.expr((node, marker, node))
    ty, _ = parse_type(cytest.raw.interp(),
        '(Sharing464.Tree Int, Sharing464.Tree Int, Sharing464.Tree Int)')
    completed = []
    outer = self
    class Failing(ToPython):
      def _steps(self, value, *args):
        if value.id() == marker.id():
          memo = _conversion.get()[0]
          outer.assertTrue(memo)
          completed.extend(weakref.ref(x) for x in memo.values()
              if isinstance(x, curry.Data))
          raise RuntimeError('conversion callback failed')
        return (yield from super()._steps(value, *args))
    for native in (False, True):
      # A builtin marker would bypass Python on the native route. Force a
      # callback for it by putting it in a user constructor.
      with self.assertRaisesRegex(RuntimeError, 'conversion callback failed'):
        Failing(interp=cytest.raw.interp(), native=native)(root, typeexpr=ty)
      self.assertIsNone(_conversion.get())
      gc.collect()
      self.assertTrue(completed)
      self.assertTrue(all(ref() is None for ref in completed))
      left, _, right = ToPython(interp=cytest.raw.interp(), native=native)(root, typeexpr=ty)
      self.assertIs(left, right)

  def test_nested_eval_has_its_own_memo(self):
    node = self.tower(2)._node
    marker = self.module.Leaf(91827)._node
    root = cytest.raw.expr((node, marker, node))
    ty, _ = parse_type(cytest.raw.interp(),
        '(Sharing464.Tree Int, Sharing464.Tree Int, Sharing464.Tree Int)')
    outer = self
    observed = []
    original = ToPython._value
    class Reentrant(ToPython):
      def _steps(self, value, *args):
        if value.id() == marker.id():
          context = _conversion.get()
          outer.assertTrue(context[0])
          def observe(converter, *args, **kwds):
            outer.assertIsNot(_conversion.get(), context)
            observed.append(True)
            return original(converter, *args, **kwds)
          with patch.object(ToPython, '_value', observe):
            inner = curry.eval(outer.module.tower(2, 7)).one()
          outer.assertIs(_conversion.get(), context)
          outer.assertFalse(any(inner is x for x in context[0].values()))
        return (yield from super()._steps(value, *args))
    for native in (False, True):
      left, _, right = Reentrant(interp=cytest.raw.interp(), native=native)(root, typeexpr=ty)
      self.assertIs(left, right)
      self.assertIsNone(_conversion.get())
    self.assertTrue(observed)

  def test_keyed_nodes_remain_rooted_during_callback_collection(self):
    from curry.backends.cxx import curryrtbindings as curryrt
    interp = cytest.raw.interp()
    shared = cytest.raw.expr((91827, 91828))
    marker = self.module.Leaf(91829)._node
    root = cytest.raw.expr((shared, marker, shared))
    del shared
    ty, _ = parse_type(interp, '((Int, Int), Sharing464.Tree Int, (Int, Int))')
    outer = self
    visits = []
    class Collecting(ToPython):
      def _steps(self, value, *args):
        if value.id() == marker.id():
          memo, _, pins = _conversion.get()
          outer.assertTrue(memo)
          for identity, _ in memo:
            outer.assertIn(identity, pins)
            outer.assertGreater(curryrt.gc_root_count(pins[identity]), 0)
          # Allocate and collect after tuple/scalar entries exist. The
          # conversion retains every keyed source wrapper until it ends.
          curryrt.gc_collect()
          for n in range(100):
            cytest.raw.expr((n + 10000, n + 20000))
          curryrt.gc_collect()
          for identity, node in pins.items():
            outer.assertEqual(identity, node.id())
          visits.append(True)
        return (yield from super()._steps(value, *args))
    for native in (False, True):
      left, _, right = Collecting(interp=interp, native=native)(root, typeexpr=ty)
      self.assertIs(left, right)
      self.assertEqual(left, (91827, 91828))
      self.assertIsNone(_conversion.get())
    self.assertEqual(len(visits), 2)

  def test_free_variable_inside_shared_constructor(self):
    M = self.module
    variable = curry.free('x')
    child = M.Leaf(variable)
    value = curry.eval(M.Fork(child, child)).one()
    left, right = value.args
    self.assertIsNot(left, right)
    self.assertIsInstance(left.args[0], curry.Var)
    self.assertIs(left.args[0], right.args[0])
    self.assertEqual(str(value), 'Fork (Leaf x) (Leaf x)')
    self.assertIn('x', value.free_vars)

  def test_memoized_kinds_refuse_public_attribute_assignment(self):
    from curry.interpreter.conversions import _immutable
    for value in (10000, 1.5, 'text', True, (1, 2), self.tower(1)):
      with self.assertRaises((AttributeError, TypeError)):
        value.note = ['changed']
      self.assertTrue(_immutable(value, {id(x): x for x in
          value.args} if isinstance(value, curry.Data) else {}))


if __name__ == '__main__':
  unittest.main()
