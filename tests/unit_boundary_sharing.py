'''Ordinary conversion preserves identity across the Python boundary.'''
import cytest # from ./lib; must be first
import pickle
import statistics
import subprocess
import sys
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch
import curry
from curry.interpreter.conversions import ToPython
from curry.typecheck.builder import _follow


SOURCE = '''
data Box a = Box a
data Tree a = Leaf a | Fork (Tree a) (Tree a)
data Chain = End | Link Int Chain
dup x = (x,x)
tower :: Int -> a -> Tree a
tower n x = if n == 0 then Leaf x else let t = tower (n-1) x in Fork t t
'''


class TestBoundarySharing(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')
    self.module = curry.compile(SOURCE, name='BoundarySharing')

  def test_00_fixture_measurements(self):
    # 1024 integers + 512 pairs + 2559 cons cells + nil = 4096 records.
    pairs = [(i + 10000, i + 20000) for i in range(512)]
    fixture = (pairs * 5)[:-1]
    times = {name: [] for name in ('in', 'out', 'search_out', 'dump', 'load')}
    original = ToPython.__call__
    def timed(converter, *args, **kwds):
      start = time.perf_counter()
      result = original(converter, *args, **kwds)
      times['search_out'].append(time.perf_counter() - start)
      return result
    for _ in range(7):
      start = time.perf_counter()
      term = curry.term(fixture)
      times['in'].append(time.perf_counter() - start)
      start = time.perf_counter()
      value = ToPython(interp=cytest.raw.interp())(term._node, typeexpr=term._typeexpr)
      times['out'].append(time.perf_counter() - start)
      # Time only conversion, but enter it through the actual public search.
      with patch.object(ToPython, '__call__', timed):
        search_value = curry.eval(term).one()
      start = time.perf_counter()
      payload = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
      times['dump'].append(time.perf_counter() - start)
      start = time.perf_counter()
      restored = pickle.loads(payload)
      times['load'].append(time.perf_counter() - start)
    print('fixture records=4096 runs=7 pickle_bytes=%d %s' % (len(payload),
          ' '.join('%s_ms=%.3f' % (name, 1000 * statistics.median(samples))
                   for name, samples in times.items())), flush=True)
    self.assertEqual(search_value, value)
    self.assertIs(search_value[0], search_value[512])
    self.assertIs(value[0], value[512])
    self.assertIs(restored[0], restored[512])

  def test_shared_ground_input_depth_100000(self):
    value = True
    for _ in range(100000):
      value = (value, value)
    term = curry.term(value)
    result = ToPython(interp=cytest.raw.interp())(term._node, typeexpr=term._typeexpr)
    for _ in range(100000):
      self.assertIs(result[0], result[1])
      result = result[0]
    self.assertIs(result, True)

  def test_occurs_cache_keeps_unresolved_variables_live(self):
    from curry.typecheck import terms, unify
    ground = {}
    a, b, c = terms.Var(), terms.Var(), terms.Var()
    unresolved = terms.tcons('[]', a)
    self.assertFalse(terms.occurs(b, unresolved, ground))
    a.union(b)
    self.assertTrue(terms.occurs(b, unresolved, ground))
    with self.assertRaises(unify.OccursError):
      unify.unify(b, unresolved, ground=ground)
    unify.unify(b, terms.tcons('Bool'), ground=ground)
    self.assertFalse(terms.occurs(c, unresolved, ground))
    self.assertIs(ground[id(unresolved)], unresolved)
    self.assertFalse(terms.occurs(c, unresolved, ground))

  def test_shared_inference_occurs_work(self):
    from curry.typecheck import terms
    original_occurs, original_prune = terms.occurs, terms.prune
    counts = []
    for size in (20, 40):
      value = True
      for _ in range(size):
        value = (value, value)
      visits = [0]
      def prune(term):
        visits[0] += 1
        return original_prune(term)
      def occurs(*args, **kwds):
        with patch.object(terms, 'prune', prune):
          return original_occurs(*args, **kwds)
      with patch.object(terms, 'occurs', occurs):
        term = curry.term(value)
      result = ToPython(interp=cytest.raw.interp())(term._node, typeexpr=term._typeexpr)
      for _ in range(size):
        self.assertIs(result[0], result[1])
        result = result[0]
      self.assertIs(result, True)
      counts.append(visits[0])
      print('shared inference size=%d occurs_prunes=%d' % (size, visits[0]))
    self.assertLessEqual(counts[1], 3 * counts[0])
    self.assertLessEqual(counts[1], 12 * 40)

  def test_01_doubling_tuple_depth_40(self):
    # Isolate the old exponential path, so a regression ends with a timeout
    # instead of exhausting the whole suite's memory or wall-clock budget.
    script = '''
import time
import statistics
import cytest
import curry
from curry.interpreter.conversions import ToPython
from curry.interpreter.eval import _converter
curry.reset(interpret='all', jit='off')
node = cytest.raw.expr(7)
for _ in range(40): node = cytest.raw.expr((node, node))
raw = []
for _ in range(7):
  t0 = time.perf_counter()
  result = ToPython(interp=curry._interpreter_)(node)
  raw.append(time.perf_counter() - t0)
print('doubling depth=40 runs=7 raw_out_ms=%.3f' % (1000*statistics.median(raw)), flush=True)
for _ in range(40):
  assert result[0] is result[1]
  result = result[0]
value = 7
for _ in range(40): value = (value, value)
times = [[], [], []]
for _ in range(7):
  t0 = time.perf_counter()
  term = curry.term(value)
  t1 = time.perf_counter()
  result = ToPython(interp=curry._interpreter_)(term._node, typeexpr=term._typeexpr)
  t2 = time.perf_counter()
  convert = _converter(curry._interpreter_, term._typeexpr, ())
  search_result = convert(curry._interpreter_, term._node)
  t3 = time.perf_counter()
  for samples, elapsed in zip(times, (t1-t0, t2-t1, t3-t2)):
    samples.append(elapsed)
for _ in range(40):
  assert result[0] is result[1]
  result = result[0]
  assert search_result[0] is search_result[1]
  search_result = search_result[0]
assert result == 7
assert search_result == 7
print('doubling depth=40 runs=7 in_ms=%.3f out_ms=%.3f search_out_ms=%.3f'
      % tuple(1000*statistics.median(samples) for samples in times), flush=True)
'''
    try:
      result = subprocess.run([sys.executable, '-c', script], capture_output=True,
                              text=True, timeout=30)
    except subprocess.TimeoutExpired as error:
      if error.stdout:
        print(error.stdout.decode() if isinstance(error.stdout, bytes) else error.stdout,
              end='', flush=True)
      print('doubling depth=40 inbound exceeded 30 seconds', flush=True)
      raise
    print(result.stdout, end='', flush=True)
    self.assertEqual(result.returncode, 0, result.stderr)

  def test_kinds_nested_in_each_container(self):
    M = self.module
    for payload in ([91827], (91827, 91828), M.Box([91827])):
      for wrap in (lambda x: [x, x], lambda x: (x, x),
                   lambda x: M.Box((x, x))):
        with self.subTest(payload=type(payload), wrap=wrap):
          value = curry.eval(curry.term(wrap(payload))).one()
          if isinstance(value, M.Box):
            value = value.args[0]
          self.assertIs(value[0], value[1])
    value = [91827]
    result = curry.eval(curry.term([M.Box((value, value))] * 2)).one()
    self.assertIs(result[0], result[1])
    self.assertIs(result[0].args[0][0], result[0].args[0][1])

  def test_symbol_arguments_share_one_construction(self):
    p = curry.import_('Prelude')
    for payload in ([91827], (91827, 91828), self.module.Box(91827), curry.term(91827)):
      term = p['(,)'](payload, payload)
      left, right = _follow(term._node).successors
      self.assertEqual(_follow(left).id(), _follow(right).id())
      result = curry.eval(term).one()
      self.assertIs(result[0], result[1])

  def test_scalar_occurrences_are_independent(self):
    for payload in (int('91827'), float('12.75'), curry.Char('x')):
      for size in (20, 40):
        # Interned scalar identities do not denote shared Curry values.
        term = curry.term([[payload] for _ in range(size)])
        heads, node = [], _follow(term._node)
        for _ in range(size):
          inner, node = node.successors
          heads.append(_follow(_follow(inner).successor(0)).id())
          node = _follow(node)
        self.assertEqual(len(set(heads)), size)
        print('scalar kind=%s containers=%d distinct_heads=%d'
              % (type(payload).__name__, size, len(set(heads))))

  def test_constructor_arguments_share_one_construction(self):
    p = curry.import_('Prelude')
    value = [91827]
    result = p.Just((value, value))
    self.assertIs(result.args[0][0], result.args[0][1])
    self.assertIsNot(result.args[0][0], value)
    value.append(91828)
    self.assertEqual(curry.eval(result).one().args[0], ([91827], [91827]))

  def test_shared_nil_has_one_type(self):
    from curry.typecheck import builder
    for size in (20, 40):
      nil = []
      value = ([[91827]] + [nil] * size, [['a']] + [nil] * size)
      with patch.object(builder.TypedBuilder, 'spec_of',
                        autospec=True, side_effect=builder.TypedBuilder.spec_of) as specs:
        with self.assertRaises(curry.CurryTypeError):
          curry.term(value)
      self.assertLessEqual(specs.call_count, 4 * size + 10)
      print('shared nil references=%d specs=%d' % (2 * size, specs.call_count))

  def test_input_snapshot_and_output_mutation(self):
    source = [91827]
    term = curry.term((source, source))
    source.append(91828)
    left, right = curry.eval(term).one()
    self.assertEqual(left, [91827])
    self.assertIs(left, right)
    left.append(91829)
    self.assertEqual(right, [91827, 91829])

  def test_cyclic_input_is_a_clear_error(self):
    value = []
    value.append(value)
    for build in (curry.term, self.module.Box, self.module.dup):
      with self.assertRaisesRegex(curry.ConversionError, 'cyclic Python container'):
        build(value)

  def test_doubling_constructor_counts(self):
    from curry.typecheck.exprtype import parse_type
    interp = cytest.raw.interp()
    original = ToPython._steps
    for payload in (91827, [91827, 91828]):
      for depth in (20, 40):
        node = cytest.raw.expr(self.module.Leaf, payload)
        for _ in range(depth):
          node = cytest.raw.expr(self.module.Fork, node, node)
        ty, _ = parse_type(interp, 'BoundarySharing.Tree %s'
                          % ('[Int]' if isinstance(payload, list) else 'Int'))
        counts = [0]
        def counted(*args):
          counts[0] += 1
          return original(*args)
        with patch.object(ToPython, '_steps', counted):
          result = ToPython(interp=interp)(node, typeexpr=ty)
        for _ in range(depth):
          left, right = result.args
          self.assertIs(left, right)
          result = left
        self.assertEqual(result.args[0], payload)
        self.assertLessEqual(counts[0], 2 * (depth + 5))
        print('constructor depth=%d list_payload=%s visits=%d'
              % (depth, isinstance(payload, list), counts[0]))

  def test_doubling_type_walk_counts(self):
    from curry.typecheck import defaulting, terms, unify
    from curry.toolchain.flat2icurry import flatcurry as fc
    for depth in (20, 40):
      left = fc.TCons(('Prelude', 'Int'), [])
      right = fc.TCons(('Prelude', 'Int'), [])
      for _ in range(depth):
        left = fc.TCons(('Prelude', '(,)'), [left, left])
        right = fc.TCons(('Prelude', '(,)'), [right, right])
      for owner, name, call in (
          (defaulting, '_substitute_steps', lambda: defaulting.substitute(left, {})),
          (defaulting, '_normalize_steps', lambda: defaulting.normalize(left)),
          (terms, '_instantiate_steps', lambda: terms.instantiate(left, {})),
          (terms, '_zonk_steps', lambda: terms.zonk(left)),
          (terms, 'prune', lambda: terms.is_ground(left)),
          (terms, 'whnf', lambda: unify.unify(left, right))):
        with patch.object(owner, name, wraps=getattr(owner, name)) as visits:
          call()
        self.assertLessEqual(visits.call_count, 4 * (depth + 1))
        print('type depth=%d walk=%s visits=%d' % (depth, name, visits.call_count))

  def test_doubling_boundary_work_counts(self):
    from curry.objects import classes, terms
    from curry.typecheck import builder
    for depth in (20, 40):
      value = 'shared text'
      for _ in range(depth):
        value = (value, value)
      with ExitStack() as stack:
        leaves = stack.enter_context(patch.object(terms, '_convert_leaf', wraps=terms._convert_leaf))
        specs = []
        original = builder.TypedBuilder.spec_of
        def spec_of(*args):
          specs.append(1)
          return original(*args)
        stack.enter_context(patch.object(builder.TypedBuilder, 'spec_of', spec_of))
        term = curry.term(value)
      self.assertLessEqual(leaves.call_count, 2)
      self.assertLessEqual(len(specs), 4 * (depth + 1))
      for native in (False, True):
        converter = ToPython(interp=cytest.raw.interp(), native=native)
        visits = []
        original_steps = converter._steps
        def counted_steps(*args):
          visits.append(1)
          return (yield from original_steps(*args))
        with patch.object(converter, '_steps', counted_steps):
          result = converter(term._node, typeexpr=term._typeexpr)
        self.assertLessEqual(len(visits), depth + 12)
        for _ in range(depth - 1):
          self.assertIs(result[0], result[1])
          result = result[0]
        self.assertEqual(result, ('shared text', 'shared text'))
        print('boundary depth=%d native=%s leaves=%d specs=%d out_visits=%d'
              % (depth, native, leaves.call_count, len(specs), len(visits)))
      normalizer = classes._LiteralFields(cytest.raw.interp())
      visits = []
      original_steps = normalizer._steps
      with patch.object(normalizer, '_steps', counted_steps):
        result = normalizer(value, term._typeexpr)
      self.assertEqual(len(visits), depth + 1)
      print('literal fields depth=%d visits=%d' % (depth, len(visits)))

  def test_shared_form_walk_counts(self):
    from curry.interpreter import conversions
    from curry.objects import classes, terms
    from curry.toolchain.flat2icurry import flatcurry as fc
    normalize = classes._LiteralFields(cytest.raw.interp())
    for depth in (20, 40):
      value, ty = 91827, fc.TCons(('Prelude', 'Int'), [])
      for _ in range(depth):
        value = (value, value)
        ty = fc.TCons(('Prelude', '(,)'), [ty, ty])
      for owner, name, call in (
          (classes, 'immutable', lambda: normalize.immutable(value)),
          (classes, 'safe', lambda: normalize.safe(value, ty)),
          (classes, 'builtin_type', lambda: normalize.builtin_type(ty)),
          (classes, '_values', lambda: classes._values((value,))),
          (terms, 'walk_forms', lambda: list(terms.walk_forms(value))),
          (terms, '_walk_construction_forms',
           lambda: list(terms.walk_forms(value, construction=True))),
          (terms, 'has_refs', lambda: terms.has_refs(value)),
          (conversions, '_field_variables',
           lambda: conversions._field_variables(value, {}))):
        # Count the identity operations made by the actual traversal,
        # including memo hits, rather than time or generator allocations.
        with patch.object(owner, 'id', wraps=id, create=True) as identities:
          call()
        self.assertGreater(identities.call_count, depth)
        self.assertLessEqual(identities.call_count, 8 * (depth + 1))
        print('forms depth=%d walk=%s identity_checks=%d'
              % (depth, name, identities.call_count))

  def test_tower_runtime_and_conversion_measurements(self):
    # Separate normalization from conversion: the former walks positions,
    # including both paths through an already shared constructor.
    for depth in (10, 20):
      goal = self.module.tower(depth, 91827)
      start = time.perf_counter()
      with patch.object(ToPython, '__call__', side_effect=AssertionError('conversion')):
        node = cytest.raw.values(goal).one()
      evaluated = time.perf_counter()
      result = ToPython(interp=cytest.raw.interp())(
          node, typeexpr=goal._typeexpr)
      converted = time.perf_counter()
      for _ in range(depth):
        self.assertIs(result.args[0], result.args[1])
        result = result.args[0]
      print('tower depth=%d raw_eval_ms=%.3f convert_ms=%.3f'
            % (depth, 1000 * (evaluated - start), 1000 * (converted - evaluated)))

  def test_million_element_list(self):
    value = list(range(1000000))
    term = curry.term(value)
    result = ToPython(interp=cytest.raw.interp())(term._node, typeexpr=term._typeexpr)
    self.assertEqual(result, value)

  def test_shared_suffix_representation_cost(self):
    from curry.typecheck import builder
    from curry.typecheck.exprtype import parse_type
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp, '[[Int]]')
    for size in (20, 40):
      item = cytest.raw.expr(91827)
      tail = cytest.raw.expr([])
      suffixes = []
      for _ in range(size):
        tail = cytest.raw.expr(cytest.raw.cons(item, tail))
        suffixes.append(tail)
      root = cytest.raw.expr(suffixes)
      pending, seen = [root], set()
      while pending:
        node = pending.pop()
        if node.id() in seen:
          continue
        seen.add(node.id())
        if not node.info.is_primitive:
          pending.extend(node.successors)
      for native in (False, True):
        with patch.object(builder, '_follow', wraps=builder._follow) as follows:
          result = ToPython(interp=interp, native=native)(root, typeexpr=ty)
        slots = sum(map(len, result))
        self.assertEqual(slots, size * (size + 1) // 2)
        self.assertTrue(all(type(value) is list for value in result))
        self.assertEqual(len({id(value) for value in result}), size)
        self.assertTrue(all(item is result[0][0]
                            for value in result for item in value))
        print('suffixes n=%d U=%d native=%s inner_list_slots=%d follows=%d'
              % (size, len(seen), native, slots, follows.call_count))

  def test_repeated_list_root_work_counts(self):
    from curry.objects.terms import _ScalarValues
    from curry.typecheck.exprtype import parse_type
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp, '[[Int]]')
    boxes_ty, _ = parse_type(interp, '[BoundarySharing.Box [Int]]')
    for size in (20, 40):
      item = cytest.raw.expr(91827)
      shared = cytest.raw.expr([item] * size)
      root = cytest.raw.expr([shared] * size)
      for native in (False, True):
        converter = ToPython(interp=interp, native=native)
        visits = []
        original_steps = converter._steps
        def counted_steps(*args):
          visits.append(1)
          return (yield from original_steps(*args))
        with patch.object(converter, '_steps', counted_steps):
          result = converter(root, typeexpr=ty)
        self.assertEqual(len(result), size)
        self.assertEqual(len(result[0]), size)
        self.assertTrue(all(value is result[0] for value in result))
        self.assertTrue(all(value is result[0][0] for value in result[0]))
        # One outer list, one inner list and one scalar, even though the
        # unfolded result has size * size element positions. Native work
        # stays in C++; its zero Python callbacks are not a visit count.
        self.assertEqual(len(visits), 0 if native else 3)
        print('repeated root n=%d native=%s distinct_list_slots=%d python_visits=%d'
              % (size, native, len(result) + len(result[0]), len(visits)))

      # Distinct constructors must also share the list's source snapshot
      # and variable metadata, not just the public Python list.
      boxes = cytest.raw.expr([cytest.raw.expr(self.module.Box, shared)
                               for _ in range(size)])
      with patch.object(_ScalarValues, 'of', wraps=_ScalarValues.of) as snapshots:
        result = ToPython(interp=interp)(boxes, typeexpr=boxes_ty)
      self.assertEqual(len({id(box) for box in result}), size)
      self.assertEqual(snapshots.call_count, 1)
      for box in result:
        self.assertIs(box.args[0], result[0].args[0])
        self.assertIs(box._args[0], result[0]._args[0])
        self.assertIs(box._free_vars.parts[0], result[0]._free_vars.parts[0])
      print('shared box fields n=%d snapshots=%d' % (size, snapshots.call_count))

  def test_constructor_chain_depth_100000(self):
    M = self.module
    term = M.End
    for i in range(100000):
      term = M.Link(i, term)
    value = ToPython(interp=cytest.raw.interp())(term._node, typeexpr=term._typeexpr)
    restored = curry.term(value)
    for i in reversed(range(100000)):
      self.assertEqual(value.args[0], i)
      value = value.args[1]
    self.assertIsInstance(value, type(M.End))
    self.assertEqual(restored._node.id(), term._node.id())

  def test_results_have_separate_memos(self):
    term = curry.term(([91827],) * 2)
    converter = ToPython(interp=cytest.raw.interp())
    first = converter(term._node, typeexpr=term._typeexpr)
    first[0].append(91828)
    second = converter(term._node, typeexpr=term._typeexpr)
    self.assertIs(first[0], first[1])
    self.assertIs(second[0], second[1])
    self.assertIsNot(first[0], second[0])
    self.assertEqual(second, ([91827], [91827]))
    results = list(curry.eval(curry.choice(term, term)))
    restored = pickle.loads(pickle.dumps(results))
    self.assertEqual(restored, [([91827], [91827])] * 2)
    for result in restored:
      self.assertIs(result[0], result[1])

  def test_held_variables_keep_search_identity(self):
    x = curry.free('x', type='Int')
    p = curry.import_('Prelude')
    goal = curry.choice(p.id(x), p.id(x))
    values = list(curry.eval(goal))
    self.assertEqual(len(values), 2)
    self.assertTrue(all(value is x for value in values))
    answers = list(curry.solve(goal))
    self.assertEqual(len(answers), 2)
    for answer in answers:
      self.assertIs(answer.value, x)
      self.assertIs(answer.bindings['x'], x)

  def test_answer_value_and_binding_share(self):
    value = curry.free('x', type='[Int]')
    p = curry.import_('Prelude')
    goal = p['&>'](p['=:='](value, [91827]), value)
    original = ToPython.__call__
    nodes = []
    def convert(converter, node, *args, **kwds):
      result, bindings = _follow(node).successors
      bound = _follow(bindings).successor(0)
      nodes.extend((_follow(result), _follow(bound)))
      return original(converter, node, *args, **kwds)
    with patch.object(ToPython, '__call__', convert):
      answer = curry.solve(goal).one()
    self.assertNotEqual(nodes[0].id(), nodes[1].id())
    self.assertIsNot(answer.value, answer.bindings['x'])
    shared = _follow(nodes[0].successor(0)).id() == _follow(nodes[1].successor(0)).id()
    self.assertEqual(answer.value[0] is answer.bindings['x'][0], shared)
    print('answer list_roots_shared=False heads_shared=%s' % shared)


  def test_review_shared_inference_and_diagnostics(self):
    xs = [1]
    value = curry.term(([xs, [1]], [xs, [1.0]]))
    result = curry.eval(value).one()
    self.assertEqual(result, ([[1.0], [1.0]], [[1.0], [1.0]]))
    self.assertTrue(all(type(number) is float
                        for group in result for row in group for number in row))
    self.assertIs(result[0][0], result[1][0])
    for shared, annotation in ((xs, '([Int], [Float])'),
                               ((1, 2), '((Int, Int), (Float, Float))')):
      with self.assertRaises(curry.CurryTypeError) as caught:
        curry.term((shared, shared), type=annotation)
      message = str(caught.exception)
      print('shared diagnostic:', message)
      for text in ('shared', 'Int', 'Float', 'component 1', 'component 2'):
        self.assertIn(text, message)

  def test_shared_empty_list_in_identity_call(self):
    p = curry.import_('Prelude')
    nil = curry.eval([]).one()
    with self.assertRaises(curry.CurryTypeError) as caught:
      curry.eval(p.id(([[1], nil], [['a'], nil]))).one()
    self.assertIn('shared', str(caught.exception))
    print('shared nil corpus: %s: %s' % (type(caught.exception).__name__,
                                       str(caught.exception).splitlines()[0]))

  def test_shared_fixed_list_arguments(self):
    module = curry.compile('''
data Both = Both [Int] [Float]
pair :: [Int] -> [Float] -> ([Int], [Float])
pair x y = (x, y)
''', name='SharedFixedLists')
    shared = [1]
    for call in (module.pair, module.Both):
      with self.assertRaises(curry.CurryTypeError) as caught:
        call(shared, shared)
      for text in ('shared', '[Int]', '[Float]', 'argument 1', 'argument 2'):
        self.assertIn(text, str(caught.exception))

  def test_runtime_scalar_aliases_survive_outbound(self):
    for value in ('a long shared string', curry.Char('x'), int('91827')):
      pair = curry.eval(self.module.dup(value)).one()
      self.assertIs(pair[0], pair[1])

  def test_review_literal_and_singleton_contract(self):
    from curry.objects.terms import _convert
    number = int('1234567')
    converted_number = curry.eval(curry.term((number, number), type='(Int, Float)')).one()
    self.assertEqual(converted_number, (1234567, 1234567.0))
    self.assertIs(type(converted_number[0]), int)
    self.assertIs(type(converted_number[1]), float)
    text = 'a'
    # Plain str is [Char] even with an explicit annotation. Both uses are
    # independently converted; neither inherits its sibling's annotation.
    for size in (20, 40):
      converted = _convert(curry._interpreter_, [text] * size)
      self.assertEqual(len({id(item) for item in converted}), size)
    with self.assertRaisesRegex(curry.CurryTypeError, 'does not match') as caught:
      curry.term((text, text), type='(Char, [Char])')
    self.assertNotIn('shared', str(caught.exception))
    print('string at two types:', str(caught.exception))
    t = (1,)
    with self.assertRaisesRegex(curry.CurryTypeError, 'zero or 2 to 15') as caught:
      curry.term((t, t), type='((Int,), (Float,))')
    print('singleton tuple:', str(caught.exception))

  def test_review_application_spine_work(self):
    from curry.typecheck import terms, defaulting
    from curry.toolchain.flat2icurry import flatcurry as fc
    for size in (20, 40):
      ty = fc.TCons(('Test', 'F'), [])
      for index in range(size):
        ty = fc.TCons(defaulting.APPLY, [ty, fc.TVar(index)])
      shared = fc.TCons(('Prelude', '(,)'), [ty, ty])
      with patch.object(terms, 'prune', wraps=terms.prune) as visits:
        result = terms.zonk(shared)
      self.assertIs(result.args[0], result.args[1])
      self.assertEqual(len(result.args[0].args), size)
      self.assertLessEqual(visits.call_count, 6 * size + 10)
      print('zonk depth=%d prune_calls=%d' % (size, visits.call_count))
    # A saturated constructor and a variable head must retain Apply nodes.
    arg = fc.TCons(('Prelude', 'Int'), [])
    f = fc.TCons(('Test', 'F'), [])
    applied = fc.TCons(defaulting.APPLY, [fc.TCons(defaulting.APPLY, [f, arg]), arg])
    limit = lambda name: 1
    self.assertEqual(terms.whnf(applied, limit),
                     fc.TCons(defaulting.APPLY, [fc.TCons(f.name, [arg]), arg]))
    self.assertEqual(defaulting.normalize(applied, limit), terms.whnf(applied, limit))
    variable = fc.TCons(defaulting.APPLY, [fc.TVar(0), arg])
    self.assertEqual(defaulting.normalize(variable), variable)
    self.assertEqual(terms.zonk(variable), variable)
    arrow = fc.TCons(defaulting.APPLY, [
        fc.TCons(defaulting.APPLY, [fc.TCons(terms.ARROW, []), arg]), arg])
    self.assertEqual(terms.whnf(arrow), fc.FuncType(arg, arg))

  def test_shared_saturated_application_heads(self):
    from curry.typecheck import terms, defaulting
    from curry.toolchain.flat2icurry import flatcurry as fc
    for size in (20, 40):
      head = fc.TCons(('Test', 'F'), [])
      for index in range(size):
        head = fc.TCons(defaulting.APPLY, [head, fc.TVar(index)])
      root = fc.TCons(('Test', 'Many'), [
          fc.TCons(defaulting.APPLY, [head, fc.TVar(size + i)]) for i in range(size)])
      arity = lambda name: size if name == 'Test.F' else None
      for walk in (defaulting.normalize, terms.zonk):
        result = walk(root, type_arity=arity) if walk is defaulting.normalize else walk(root, arity=arity)
        first = result.args[0].args[0]
        self.assertTrue(all(item.args[0] is first for item in result.args))
        pending, seen, slots = [result], set(), 0
        while pending:
          item = pending.pop()
          if id(item) in seen:
            continue
          seen.add(id(item))
          if isinstance(item, fc.TCons):
            slots += len(item.args)
            pending.extend(item.args)
        self.assertEqual(slots, 4 * size)
        print('shared type heads=%d walk=%s output_slots=%d' % (size, walk.__name__, slots))

  def test_review_scalar_speed(self):
    from curry.typecheck import builder
    interp = curry._interpreter_
    for kind, values in ((builder.INT, list(range(100000))),
                         (builder.CHAR, [curry.Char('x') for _ in range(100000)])):
      samples = []
      for _ in range(7):
        start = time.perf_counter()
        node = builder.scalar_list_node(interp, values, kind)
        samples.append(time.perf_counter() - start)
      self.assertIsNotNone(node)
      print('scalar list kind=%s n=100000 median_ms=%.3f'
            % (kind[1], 1000 * statistics.median(samples)))

  def test_review_partial_suffixes(self):
    p = curry.import_('Prelude')
    for size in (20, 40):
      tail = curry.free('xs', type='[Int]')
      suffixes = []
      for index in range(size):
        tail = p[':'](index, tail)
        suffixes.append(tail)
      goal = curry.term(list(reversed(suffixes)))
      with patch.object(ToPython, '_value', autospec=True,
                        side_effect=ToPython._value) as builds:
        result = curry.eval(goal).one()
      print('partial suffixes=%d constructors=%d' % (size, builds.call_count))
      for whole, tail in zip(result, result[1:]):
        self.assertIs(whole.args[1], tail)
      self.assertLessEqual(builds.call_count, size + 1)

  def test_review_nested_builtin_classification(self):
    from curry.objects.classes import _LiteralFields
    from curry.toolchain.flat2icurry import flatcurry as fc
    for size in (20, 40):
      visits = [0]
      class Args(list):
        def __iter__(self):
          visits[0] += len(self)
          return super().__iter__()
      value, ty = True, fc.TCons(('Prelude', 'Bool'), [])
      for _ in range(size):
        value, ty = [value], fc.TCons(('Prelude', '[]'), Args([ty]))
      self.assertTrue(_LiteralFields(curry._interpreter_).safe(value, ty))
      print('builtin depth=%d type_edges=%d' % (size, visits[0]))
      self.assertLessEqual(visits[0], 2 * size)

  def test_review_quantifier_mapping(self):
    from curry.typecheck.defaulting import substitute
    from curry.toolchain.flat2icurry import flatcurry as fc
    for size in (20, 40):
      visits = [0]
      class Variables(list):
        def __iter__(self):
          visits[0] += len(self)
          return super().__iter__()
      ty = fc.ForallType(Variables((i, None) for i in range(size)), fc.TVar(0))
      result = substitute(ty, {i: fc.TVar(i + size) for i in range(size)})
      self.assertEqual(result.typeexpr.index, 0)
      print('quantifiers=%d copied=%d' % (size, visits[0]))
      self.assertLessEqual(visits[0], size)

  def test_review_application_normalization(self):
    from curry.typecheck import defaulting, terms
    from curry.toolchain.flat2icurry import flatcurry as fc
    from curry.utility.trampoline import trampoline
    for size in (20, 40):
      ty = fc.TCons(('Test', 'F'), [])
      for index in range(size):
        ty = fc.TCons(defaulting.APPLY, [ty, fc.TVar(index)])
      memo = {}
      result = trampoline(defaulting._normalize(ty, None, memo))
      slots = sum(len(entry[2].args) for entry in memo.values()
                  if isinstance(entry[2], fc.TCons))
      print('apply depth=%d retained_slots=%d' % (size, slots))
      self.assertEqual(len(result.args), size)
      self.assertLessEqual(slots, 2 * size)

  def test_review_zonk_depth(self):
    from curry.typecheck import defaulting, terms
    from curry.toolchain.flat2icurry import flatcurry as fc
    ty = fc.TCons(('Test', 'F'), [])
    for index in range(100000):
      ty = fc.TCons(defaulting.APPLY, [ty, fc.TVar(index)])
    self.assertEqual(len(terms.zonk(ty).args), 100000)


if __name__ == '__main__':
  unittest.main()
