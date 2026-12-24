'''Work and semantics of held terms at the Python boundary.'''
import cytest # from ./lib; must be first
from collections import ChainMap, UserDict, UserList, deque
from collections.abc import Sequence
import importlib
import unittest
from unittest.mock import patch
import curry
from curry import inspect
from curry.objects import terms


SOURCE = '''
data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula
count :: Formula -> Int
count T = 1
count F = 1
count (Not x) = 1 + count x
count (And x y) = 1 + count x + count y
count (Or x y) = 1 + count x + count y
'''


class TestFixBound(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')
    self.p = curry.import_('Prelude')
    self.m = curry.compile(SOURCE, name='FixBound')

  def test_closed_preparation(self):
    evaluation = importlib.import_module('curry.interpreter.eval')
    original = terms.walk_forms
    def counted(*args, **kwds):
      for item in original(*args, **kwds):
        visits.append(1)
        yield item
    for search in (curry.eval, curry.solve):
      counts = []
      for size in (32, 64):
        row = [self.m.T] * size
        while len(row) > 1:
          row = [self.m.And(a, b) for a, b in zip(row[::2], row[1::2])]
        goal = self.m.count(row[0])
        visits = []
        with patch.object(terms, 'walk_forms', counted), \
             patch.object(evaluation, 'walk_forms', counted), \
             patch.object(inspect, 'isa_freevar', wraps=inspect.isa_freevar) as copies:
          result = search(goal)
        counts.append(len(visits))
        self.assertEqual(copies.call_count, 0)
        answer = result.one()
        self.assertEqual(answer.value if search is curry.solve else answer, 2 * size - 1)
      self.assertGreater(counts[0], 0)
      self.assertEqual(counts[0], counts[1])
      print('closed preparation', search.__name__, counts)

  def test_held_snapshot_preparation(self):
    counts = []
    for size in (32, 64):
      value = curry.term([(i, i + 1) for i in range(size)])
      goal = self.p.length(value)
      with patch.object(terms, 'id', wraps=id, create=True) as visits:
        answer = curry.eval(goal)
      counts.append(visits.call_count)
      self.assertEqual(answer.one(), size)
    self.assertGreater(counts[0], 0)
    self.assertEqual(counts[0], counts[1])
    print('held snapshot identities', counts)

  def test_nested_let_preparation(self):
    counts = []
    for depth in (8, 16):
      goal = curry.term(1)
      for _ in range(depth):
        goal = self.p.id(curry.let(self.p.id(curry.ref('a')), a=goal))
      with patch.object(terms, 'id', wraps=id, create=True) as visits:
        answer = curry.eval(goal)
      counts.append(visits.call_count)
      self.assertEqual(answer.one(), 1)
    self.assertGreater(counts[0], 0)
    self.assertEqual(counts[0], counts[1])
    print('nested let identities', counts)
    with self.assertRaisesRegex(curry.CurryTypeError, 'outside need bindings in curry.let'):
      curry.eval(self.p.const(goal, curry.ref('outside')))

  def test_shared_scalar_snapshot_work(self):
    counts = []
    for size in (16, 32):
      xs = list(range(size))
      value = curry.term([xs] * size)
      goal = curry.let(curry.ref('a'), a=[xs] * size)
      with patch.object(terms._ScalarValues, 'forms', autospec=True,
                        side_effect=terms._ScalarValues.forms) as expanded:
        self.assertEqual(hash(value), hash(goal))
        self.assertEqual(value, goal)
        with patch.object(terms, 'id', wraps=id, create=True) as visits:
          self.assertIs(value.__infix__('notAnOp', 0), NotImplemented)
          answer = curry.eval(goal)
        counts.append(visits.call_count)
        self.assertEqual(expanded.call_count, 0)
      self.assertEqual(answer.one(), [xs] * size)
      result = curry.eval(value).one()
      self.assertIs(result[0], result[-1])
    self.assertGreater(counts[0], 0)
    self.assertEqual(counts[0], counts[1])
    print('held let and infix identities', counts)

  def test_live_dependencies(self):
    borrowed = [1]
    goal = self.p.id(curry.Term(curry._interpreter_, borrowed))
    nested = self.p.id(self.m.Not(self.m.T))
    borrowed.append(self.m.T)
    setattr(self.m, '.retired', True)
    for value in (nested, goal):
      with self.assertRaisesRegex(curry.StaleError, 'rolled back'):
        curry.eval(value)

  def test_private_replacement_after_coalescing(self):
    # Both children originally have the same provenance. Checking just one
    # representative would miss a private rewrite of the other.
    children = (self.p.id(1), self.p.id(2))
    value = self.p.id(children)
    self.assertEqual(curry.eval(value).one(), (1, 2))
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    object.__setattr__(children[1], '.symbol', other.import_('Prelude').id.symbol)
    other.reset()
    for read in (curry.eval, curry.show, curry.typeof, str):
      with self.assertRaises(curry.StaleError):
        read(value)

  def test_symbol_write_checks(self):
    original = terms._StoredSymbol.__set__
    def counted(*args):
      writes.append(1)
      return original(*args)
    counts = []
    for size in (32, 64):
      value = self.m.T
      writes = []
      with patch.object(terms._StoredSymbol, '__set__', counted):
        for _ in range(size):
          value = self.m.Not(value)
      counts.append(len(writes))
      self.assertEqual(curry.eval(self.m.count(value)).one(), size + 1)
    self.assertEqual(counts, [32, 64])

  def test_fresh_copy(self):
    x = curry.free('x', type='Int')
    self.assertIs(curry.eval(self.p.id(x)).one(), x)
    c = curry.choice(1, 2)
    goal = curry.term((c, c))
    ones = curry.let(curry.ref('a'), a=self.p[':'](1, curry.ref('a')))
    items = curry.term(iter([1, 2]), type='[Int]')
    for _ in range(2):
      self.assertEqual(sorted(curry.eval(goal)), [(1, 1), (2, 2)])
      self.assertEqual(curry.eval(self.p.take(3, ones)).one(), [1, 1, 1])
      self.assertEqual(curry.eval(items).one(), [1, 2])

  def test_shared_graph_keys(self):
    m, p = self.m, self.p
    x = curry.free('x', type='FixBound.Formula')
    def tower(value, depth):
      for _ in range(depth):
        value = m.And(value, value)
      return value
    for leaf in (lambda: p.id(m.T), lambda: x, lambda: curry.choice(m.T, m.F)):
      counts = []
      for depth in (12, 24):
        a, b = tower(leaf(), depth), tower(leaf(), depth)
        with patch.object(inspect, 'isa_ctor', wraps=inspect.isa_ctor) as visits:
          self.assertEqual(hash(a), hash(b))
          self.assertEqual(a, b)
        counts.append(visits.call_count)
        self.assertLessEqual(visits.call_count, 4 * (depth + 4))
        self.assertLessEqual(len(terms._graph_key(a._node).records), 2 * (depth + 4))
      self.assertGreater(counts[0], 0)
      self.assertLessEqual(counts[1], 2 * counts[0])
      print('mixed graph visits', counts)
    self.assertNotEqual(tower(x, 3), tower(curry.free(type='FixBound.Formula'), 3))

  def test_only_computation_sharing_counts(self):
    m, p = self.m, self.p
    x = p.id(m.T)
    part = m.Not(x)
    a = m.And(part, part)
    b = m.And(m.Not(x), m.Not(x))
    self.assertEqual(a, b)
    self.assertEqual(hash(a), hash(b))
    self.assertNotEqual(a, m.And(m.Not(p.id(m.T)), m.Not(p.id(m.T))))
    self.assertNotEqual(a, m.And(m.Not(x), m.Not(p.id(m.F))))

  def test_shared_cycle_at_different_depths(self):
    def ones():
      return curry.let(curry.ref('a'), a=self.p[':'](1, curry.ref('a')))
    counts = []
    for size in (12, 24):
      shared = ones()
      a = curry.term([shared] * size)
      b = curry.term([ones() for _ in range(size)])
      with patch.object(inspect, 'isa_ctor', wraps=inspect.isa_ctor) as visits:
        self.assertEqual(a, b)
        self.assertEqual(hash(a), hash(b))
      counts.append(visits.call_count)
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2 * counts[0])
    print('shared cyclic list visits', counts)

  def test_cycle_entry_offsets(self):
    def ring(body):
      return curry.let(body, a=self.p[':'](1, curry.ref('b')),
                       b=self.p[':'](2, curry.ref('a')))
    pair = ring((curry.ref('a'), curry.ref('b')))
    separate = curry.term((ring(curry.ref('a')), ring(curry.ref('b'))))
    self.assertEqual(pair, separate)
    self.assertEqual(hash(pair), hash(separate))
    self.assertNotEqual(pair, ring((curry.ref('b'), curry.ref('a'))))
    counts = []
    class Word(list):
      def __getitem__(self, index):
        reads.append(1)
        return super().__getitem__(index)
    for size in (32, 64):
      reads = []
      self.assertEqual(terms._cycle_order(Word([1] * (size-1) + [0])), (size-1, size))
      self.assertEqual(terms._cycle_order(Word([1, 0] * size)), (1, 2))
      counts.append(len(reads))
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2 * counts[0] + 4)
    print('cycle rotation reads', counts)

  @unittest.expectedFailure
  def test_overlapping_cycle_entry_offsets(self):
    # The base unfolds constructors up to an ancestor on the current path.
    # From b, a's two successors refer to different ancestors, unlike from a.
    def graph(body):
      return curry.let(body, a=self.m.And(curry.ref('b'), curry.ref('a')),
                       b=self.m.Not(curry.ref('a')))
    shared = graph((curry.ref('a'), curry.ref('b')))
    separate = curry.term((graph(curry.ref('a')), graph(curry.ref('b'))))
    self.assertEqual(shared, separate)
    self.assertEqual(hash(shared), hash(separate))

  def test_values_comparisons(self):
    sf = curry.import_('Control.SetFunctions')
    class Item(int):
      __hash__ = int.__hash__
      def __eq__(self, other):
        comparisons.append(1)
        return int.__eq__(self, other)
    counts = []
    for size in (32, 64):
      a = curry.eval(sf.set0(curry.choice(*range(size)))).one()
      b = curry.eval(sf.set0(curry.choice(*reversed(range(size))))).one()
      self.assertEqual(a, b)
      for value in (a, b):
        object.__setattr__(value, '_items', tuple(map(Item, value)))
      comparisons = []
      self.assertEqual(a, b)
      counts.append(len(comparisons))
      self.assertLessEqual(counts[-1], 3 * size)
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2 * counts[0])
    print('Values comparisons', counts)

  def test_values_multiplicities(self):
    sf = curry.import_('Control.SetFunctions')
    def values(*items):
      return curry.eval(sf.set0(curry.choice(*items))).one()
    for a, b in ((1, 2), ([1], [2])):
      self.assertEqual(values(a, a, b), values(b, a, a))
      self.assertNotEqual(values(a, a, b), values(b, b, a))
      self.assertNotEqual(values(a, a, b), values(a, b))
    nan = values(float('nan'), 1.0)
    self.assertNotEqual(nan, nan)

  def test_container_cycle_paths(self):
    direct = []
    direct.append(direct)
    indirect = []
    indirect.append((indirect,))
    mapping = {}
    mapping['self'] = mapping
    mixed = [{}]
    mixed[0]['back'] = mixed
    wrapped = UserList()
    wrapped.append(wrapped)
    wrapped_dict = UserDict()
    wrapped_dict['self'] = wrapped_dict
    for value, path in ((direct, '$[0]'), (indirect, '$[0][0]'),
                        (wrapped, '$[0]'), ([None, direct], '$[1][0]'),
                        (wrapped_dict, "$['self']"),
                        (mixed, "$[0]['back']"),
                        (mapping, "$['self']"), ([mapping], "$[0]['self']")):
      for op in (curry.term, self.p.id, self.p.Just, curry.show, curry.typeof, curry.eval):
        with self.subTest(op=op, path=path):
          with self.assertRaisesRegex(curry.CurryTypeError, 'contains itself') as caught:
            op(value)
          self.assertIn(path, str(caught.exception))
    with self.assertRaisesRegex(curry.ConversionError, 'write list'):
      curry.term({'x': 1})
    with self.assertRaisesRegex(curry.ConversionError, 'zero or 2 to 15'):
      self.p.id((1,))
    shared = [1]
    a, b = curry.eval(curry.term((shared, shared))).one()
    self.assertIs(a, b)
    self.assertEqual(a, [1])

  def test_sequence_and_mapping_cycles(self):
    class Items(Sequence):
      def __len__(self):
        return len(self.items)
      def __getitem__(self, key):
        reads.append(key)
        return self.items[key]
    counts = []
    for size in (16, 32):
      reads = []
      seq, mapping = Items(), ChainMap()
      seq.items = [0] * size + [mapping]
      mapping['back'] = seq
      for op in (curry.show, curry.term, self.p.id, curry.typeof, curry.eval):
        with self.assertRaisesRegex(curry.CurryTypeError, 'contains itself') as caught:
          op(seq)
        self.assertIn("$[%d]['back']" % size, str(caught.exception))
      counts.append(len(reads))
    self.assertEqual(counts, [5 * 17, 5 * 33])

  def test_deque_work(self):
    class Items(deque):
      def __getitem__(self, index):
        raise AssertionError('random deque access')
      def __reversed__(self):
        for value in super().__reversed__():
          visits.append(1)
          yield value
    counts = []
    for size in (32, 64):
      visits = []
      items = Items(range(size))
      self.assertEqual(curry.eval(self.p.id(items)).one(), list(range(size)))
      items.append(items)
      with self.assertRaisesRegex(curry.CurryTypeError, r'contains itself at \$\[%d\]' % size):
        curry.show(items)
      counts.append(len(visits))
    self.assertEqual(counts, [65, 129])

  def test_cycle_after_invalid_element(self):
    counts = []
    for depth in (12, 24):
      shared = [1]
      for _ in range(depth):
        shared = (shared, shared)
      value = [shared, {}, shared]
      value.append(value)
      with patch.object(terms, 'id', wraps=id, create=True) as visits:
        with self.assertRaisesRegex(curry.CurryTypeError, r'contains itself at \$\[3\]'):
          self.p.id(value)
      counts.append(visits.call_count)
    self.assertGreaterEqual(counts[0], 12)
    self.assertLessEqual(counts[1], 2 * counts[0])
    print('unfinished conversion identities', counts)

  def test_cycle_work(self):
    for op in (curry.term, self.p.id, curry.show, curry.typeof, curry.eval):
      counts = []
      for depth in (20, 40):
        value = current = []
        for _ in range(depth - 1):
          current.append([])
          current = current[0]
        current.append(value)
        with patch.object(terms, 'id', wraps=id, create=True) as visits:
          with self.assertRaisesRegex(curry.CurryTypeError, 'contains itself') as caught:
            op(value)
        self.assertIn('$' + '[0]' * depth, str(caught.exception))
        counts.append(visits.call_count)
      self.assertGreaterEqual(counts[0], 20)
      self.assertLessEqual(counts[1], 2 * counts[0] + 2)
      print('cycle identities', getattr(op, '__name__', 'id'), counts)

  def test_shared_container_predicates(self):
    evaluation = importlib.import_module('curry.interpreter.eval')
    for module, check in ((evaluation, lambda x: evaluation._legacy_description(x, (terms.Term,))),
                          (terms, terms._has_term)):
      counts = []
      for depth in (12, 24):
        value = 1
        for _ in range(depth):
          value = (value, value)
        with patch.object(module, 'id', wraps=id, create=True) as visits:
          self.assertFalse(check(value))
        counts.append(visits.call_count)
      self.assertGreaterEqual(counts[0], 12)
      self.assertLessEqual(counts[1], 2 * counts[0] + 2)


if __name__ == '__main__':
  unittest.main()
