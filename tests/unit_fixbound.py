'''Work and semantics of held terms at the Python boundary.'''
import cytest # from ./lib; must be first
from collections import ChainMap, UserDict, UserList, deque
from collections.abc import Sequence
import importlib
import unittest
from unittest.mock import patch
import curry
from curry import inspect
from curry.objects import terms, termshow
from curry.typecheck.builder import TypedBuilder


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

  def test_typed_wrapper_frontier(self):
    builds, prepares = [], []
    for depth in (8, 16):
      value = curry.term(1)
      with patch.object(terms, 'check_term', wraps=terms.check_term) as checks:
        for _ in range(depth):
          value = curry.term(value, type='Int')
        builds.append(checks.call_count)
        checks.reset_mock()
        answer = curry.eval(value)
        prepares.append(checks.call_count)
      self.assertEqual(answer.one(), 1)
    print('ascription checks', builds, prepares)
    self.assertGreater(builds[0], 0)
    self.assertLessEqual(builds[1], 2 * builds[0] + 2)
    self.assertGreater(prepares[0], 0)
    self.assertEqual(prepares[0], prepares[1])
    form = [1]
    wrapped = curry.term(curry.Term(curry._interpreter_, form), type='[Int]')
    form.append(self.m.T)
    setattr(self.m, '.retired', True)
    with self.assertRaises(curry.StaleError):
      curry.eval(wrapped)

  def test_let_container_sharing(self):
    counts = []
    for depth in (6, 10):
      value = True
      for _ in range(depth):
        value = (value, value)
      with patch.object(TypedBuilder, 'spec_of', autospec=True,
                        side_effect=TypedBuilder.spec_of) as calls:
        goal = curry.let(curry.ref('x'), x=value)
      counts.append(calls.call_count)
      result = curry.eval(goal).one()
      for _ in range(depth):
        self.assertIs(result[0], result[1])
        result = result[0]
      self.assertIs(result, True)
    print('let spec calls', counts)
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2 * counts[0])
    shared = (curry.ref('x'), True)
    pair = (shared, shared)
    a, b = (curry.let(pair, x=n) for n in (1, 2))
    self.assertEqual(curry.eval((a, b)).one(),
                     (((1, True), (1, True)), ((2, True), (2, True))))
    xs = [1, 2]
    a, b, c = curry.eval(curry.let((curry.ref('x'), xs, curry.ref('y')),
                                   x=xs, y=xs)).one()
    self.assertIs(a, b)
    self.assertIs(b, c)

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
      result = answer.one()
      self.assertEqual(result, [xs] * size)
      self.assertIs(result[0], result[-1])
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

  def test_distinct_choice_references(self):
    # Leaving Not must not free the number of the choice inside it (#531).
    m = self.m
    def pair():
      a, b = curry.choice(m.T, m.F), curry.choice(m.T, m.F)
      prefix = m.And(m.Not(a), b)
      return m.And(prefix, a), m.And(prefix, b)

    x, y = pair()
    copy_x, copy_y = pair()
    left, right = (set(map(str, curry.eval(t))) for t in (x, y))
    self.assertIn('And (And (Not T) F) T', left - right)
    self.assertIn('And (And (Not F) T) T', right - left)
    for original, copy in ((x, copy_x), (y, copy_y)):
      self.assertEqual(original, copy)
      self.assertEqual(hash(original), hash(copy))
    self.assertNotEqual(x, y)
    self.assertEqual(len({x, y, copy_x, copy_y}), 2)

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

  def test_overlapping_cycle_entry_offsets(self):
    # The base unfolds constructors up to an ancestor on the current path.
    # From b, a's two successors refer to different ancestors, unlike from a.
    def graph(body):
      return curry.let(body, a=self.m.And(curry.ref('b'), curry.ref('a')),
                       b=self.m.Not(curry.ref('a')))
    shared = graph((curry.ref('a'), curry.ref('b')))
    separate = curry.term((graph(curry.ref('a')), graph(curry.ref('b'))))
    with self.subTest('equality'):
      self.assertEqual(shared, separate)
    with self.subTest('hash'):
      self.assertEqual(hash(shared), hash(separate))

  def test_cycles_with_different_targets(self):
    p, r, cons = self.p, curry.ref, self.p[':']
    def graph(z):
      return curry.let(((r('a'), r('c')), r(z)),
          a=cons(1, p.id(r('b'))), b=cons(2, r('a')),
          c=cons(3, p.id(r('d'))), d=cons(2, r('c')))
    x, y = graph('b'), graph('d')
    self.assertEqual([curry.eval(p.take(3, p.snd(v))).one() for v in (x, y)],
                     [[2, 1, 2], [2, 3, 2]])
    with self.subTest('equality'):
      self.assertNotEqual(x, y)
      self.assertEqual(len({x, y}), 2)
    with self.subTest('hash'):
      self.assertNotEqual(hash(x), hash(y))

  def test_application_cycle_reentry(self):
    r, cons = curry.ref, self.p[':']
    for prefix in (0, 2):
      def pair(second):
        for i in range(prefix):
          second = cons(i, second)
        return curry.let((r('a'), second), a=cons(1, self.p.id(r('b'))),
                         b=cons(2, r('a')))
      x, y = pair(r('b')), pair(cons(2, r('a')))
      with self.subTest(prefix=prefix, check='equality'):
        self.assertEqual(x, y)
      with self.subTest(prefix=prefix, check='hash'):
        self.assertEqual(hash(x), hash(y))

  def test_reference_number_across_key_paths(self):
    # On the base, the second Not gets number 2 after the first Not
    # leaves. That is also the number of the shared id computation.
    m = self.m
    value = self.p.id(m.T)
    ring = curry.let(curry.ref('a'), a=m.Not(curry.ref('a')))
    cyclic = curry.term((m.Not(value), ring))
    acyclic = curry.term((m.Not(value), m.Not(value)))
    with self.subTest('equality'):
      self.assertEqual(cyclic, acyclic)
    with self.subTest('hash'):
      self.assertEqual(hash(cyclic), hash(acyclic))

  @unittest.expectedFailure
  def test_cyclic_graph_key_work(self):
    # Compatibility still requires unfolding constructor paths on a cycle.
    counts = []
    for depth in (5, 9):
      x = curry.let(curry.ref('a'), a=self.m.Not(curry.ref('a')))
      for _ in range(depth):
        x = self.m.And(x, x)
      with patch.object(inspect, 'isa_ctor', wraps=inspect.isa_ctor) as visits:
        hash(x)
      counts.append(visits.call_count)
    print('cyclic DAG visits', counts)
    self.assertLessEqual(counts[1], 2 * counts[0])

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

  def test_values_shared_tuple_keys(self):
    sf = curry.import_('Control.SetFunctions')
    counts = []
    for depth in (5, 9):
      x = self.p.Just(True)
      for _ in range(depth):
        x = (x, x)
      a, b = [curry.eval(sf.set0(x)).one() for _ in range(2)]
      with patch.object(terms, '_graph_key', wraps=terms._graph_key) as keys:
        self.assertEqual(a, b)
      counts.append(keys.call_count)
    print('Values tuple graph keys', counts)
    self.assertEqual(counts, [2, 2])
    # Equal subtrees do not have to share in both multisets.
    leaf = self.p.Just(True)
    a = curry.eval(sf.set0((leaf, leaf))).one()
    b = curry.eval(sf.set0((self.p.Just(True), self.p.Just(True)))).one()
    self.assertEqual(a, b)
    self.assertNotEqual(a, curry.eval(sf.set0((leaf, self.p.Just(False)))).one())

  def test_values_deep_tuple_work(self):
    sf = curry.import_('Control.SetFunctions')
    a, b = [curry.eval(sf.set0(True)).one() for _ in range(2)]
    counts = []
    for depth in (1024, 2048):
      for values in (a, b):
        item = True
        for _ in range(depth):
          item = (item, True)
        object.__setattr__(values, '_items', (item,))
      with patch.object(terms, 'id', wraps=id, create=True) as visits:
        self.assertEqual(a, b)
      counts.append(visits.call_count)
    print('Values deep tuple identities', counts)
    self.assertGreaterEqual(counts[0], 1024)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_values_shared_constructor_keys(self):
    sf = curry.import_('Control.SetFunctions')
    counts = []
    for size in (8, 16):
      x = True
      for _ in range(size):
        x = self.p.Just(x)
      a = curry.eval(sf.set0(x)).one()
      object.__setattr__(a, '_items', tuple(a) * size)
      with patch.object(inspect, 'isa_ctor', wraps=inspect.isa_ctor) as visits:
        self.assertEqual(a, a)
      counts.append(visits.call_count)
    print('Values repeated constructor visits', counts)
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_values_distinct_roots_with_shared_child(self):
    sf = curry.import_('Control.SetFunctions')
    counts = []
    for size in (8, 16):
      child = self.m.T
      for _ in range(size):
        child = self.m.Not(child)
      a, b = [curry.eval(sf.set0(child)).one() for _ in range(2)]
      for values in (a, b):
        object.__setattr__(values, '_items', tuple(self.m.Not(child) for _ in range(size)))
      with patch.object(inspect, 'isa_ctor', wraps=inspect.isa_ctor) as visits:
        self.assertEqual(a, b)
      counts.append(visits.call_count)
    print('Values shared child visits', counts)
    self.assertGreaterEqual(counts[0], 8)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_one_sequence_snapshot(self):
    class Items(Sequence):
      calls = 0
      def __len__(self): return size
      def __getitem__(self, index):
        if not 0 <= index < size:
          raise IndexError
        self.calls += 1
        return self.calls
    for op in (curry.term, self.p.id, curry.typeof, curry.eval):
      for size in (1, 8, 16):
        items = Items()
        result = op(items)
        self.assertEqual(items.calls, size)
        if op is not curry.typeof:
          answer = result if op is curry.eval else curry.eval(result)
          self.assertEqual(answer.one(), list(range(size, 0, -1)))
        items = Items()
        result = op((items, items))
        self.assertEqual(items.calls, size)
        if op is not curry.typeof:
          answer = result if op is curry.eval else curry.eval(result)
          first, second = answer.one()
          self.assertIs(first, second)

  def test_stale_before_invalid_container(self):
    stale = self.p.id(1)
    answer = curry.Answer(0, curry.Bindings([('x', stale)]))
    curry.reset(interpret='all', jit='off')
    for value in ((stale,), answer, [None, stale]):
      for op in (curry.term, curry.typeof, curry.eval):
        with self.assertRaises(curry.StaleError):
          op(value)

  def test_mapping_key_and_view_edges(self):
    class Key(tuple):
      __hash__ = object.__hash__
    for op in (curry.term, self.p.id, curry.show, curry.typeof, curry.eval):
      counts = []
      for size in (8, 16):
        values, keys, items = {}, {}, {}
        for i in range(size):
          for d in (values, keys, items):
            d[i] = (i, i)
        values['self'] = values.values()
        keys[Key((keys,))] = 0
        items['self'] = items.items()
        with patch.object(terms, 'id', wraps=id, create=True) as visits:
          for value, path in ((values, "$['self'][%d]" % size),
                              (keys, '$.keys()[%d][0]' % size),
                              (items, "$['self'][%d][1]" % size)):
            with self.assertRaisesRegex(curry.CurryTypeError, 'contains itself') as caught:
              op(value)
            self.assertEqual(caught.exception.where, path)
        counts.append(visits.call_count)
      self.assertGreater(counts[0], 8)
      self.assertLessEqual(counts[1], 2 * counts[0])
      print('mapping edge identities', getattr(op, '__name__', 'id'), counts)

  def test_chainmap_work(self):
    class Layer(dict):
      def __getitem__(self, key):
        reads.append(key)
        return super().__getitem__(key)
      def items(self):
        for pair in super().items():
          reads.append(pair[0])
          yield pair
    counts = []
    for size in (8, 16):
      reads = []
      chain = ChainMap(*(Layer({i: i}) for i in range(size)))
      chain.maps[-1][0] = chain  # shadowed, not a cycle in the mapping
      terms.check_live(chain)
      counts.append(len(reads))
    print('ChainMap layer reads', counts)
    self.assertGreaterEqual(counts[0], 8)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_printer_prewalk(self):
    original = termshow._walk
    def counted(root):
      for value in original(root):
        visits.append(1)
        yield value
    counts = []
    for depth in (5, 9):
      visits = []
      value = True
      for _ in range(depth):
        value = (value, value)
      with patch.object(termshow, '_walk', counted):
        self.assertEqual(termshow._shared_reducible(value), [])
      counts.append(len(visits))
    print('printer prewalk', counts)
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2 * counts[0])
    pair = (self.p.id(1), 2)
    self.assertEqual(curry.show((pair, pair)), 'let x1 = id 1 in ((x1,2),(x1,2))')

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
