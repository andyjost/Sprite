'''Work-count regressions for typed-boundary issues #486 and #488.'''
import cytest # from ./lib; must be first
import cProfile
import pstats
import unittest
from unittest import mock
import curry
from curry.toolchain.flat2icurry import flatcurry as fc
from curry.typecheck import engine, instances, sigtable, terms


def balanced(items, pair=lambda a, b: (a, b)):
  items = list(items)
  while len(items) > 1:
    items = [pair(a, b) for a, b in zip(items[::2], items[1::2])]
  return items[0]


def pair_text(a, b):
  return '(%s, %s)' % (a, b)


def letters(n):
  return [chr(97 + i % 26) + (str(i // 26) if i >= 26 else '')
          for i in range(n)]


def calls(stats, callee):
  # Count the operation, regardless of comprehension or generator frames.
  return sum(value[1] for site, value in stats.items() if site[2] == callee)


class TestFixType(cytest.TestCase):
  # #486: predicate grouping and defaulting searches.
  def test_independent_numbers_linear_work(self):
    curry.term((1, 2))
    counts = []
    for n in (128, 256):
      value = balanced(range(n))
      comparisons = 0
      original_eq = instances.Pred.__eq__
      def pred_eq(lhs, rhs):
        nonlocal comparisons
        comparisons += 1
        return original_eq(lhs, rhs)
      # Patch the callee: simplify's zonk calls sit in a comprehension,
      # which has its own frame before Python 3.12. The engine's imported
      # zonk alias is deliberately outside this grouping counter.
      with (
          mock.patch.object(instances.Pred, '__eq__', pred_eq),
          mock.patch.object(terms, 'zonk', wraps=terms.zonk) as normalize,
          mock.patch.object(fc.Term, '__ne__', autospec=True,
                            side_effect=fc.Term.__ne__) as compare,
          mock.patch.object(engine.Problem, '_head_var', autospec=True,
                            side_effect=engine.Problem._head_var) as head
      ):
        term = curry.term(value)
      grouping = normalize.call_count + compare.call_count
      # Include both ambiguity defaulting and the REPL table's searches.
      searches = head.call_count + comparisons
      self.assertGreaterEqual(grouping, n)
      self.assertLessEqual(grouping, 8 * n)
      self.assertGreaterEqual(searches, n)
      self.assertLessEqual(searches, 2 * n)
      counts.append((grouping, searches))
      self.assertEqual(curry.eval(term).one(), value)
      self.assertEqual(curry.typeof(term, defaulted=True), balanced(['Int'] * n, pair_text))
      names = letters(n)
      self.assertEqual(curry.typeof(term), '(%s) => %s' % (
          ', '.join('Num ' + name for name in names), balanced(names, pair_text)))
      print('numeric work:', n, grouping, searches)
    for small, large in zip(*counts):
      self.assertLessEqual(large, 2 * small)

  def test_simplify_keeps_order_and_structural_equality(self):
    env = instances.InstanceEnv(cytest.raw.interp())
    a, b, alias = terms.Var(), terms.Var(), terms.Var()
    alias.binding = a
    rigid = terms.Rigid('r')
    preds = [
        instances.Pred('Prelude.Num', a)
      , instances.Pred('Prelude.Num', b)
      , instances.Pred('Prelude.Fractional', alias)
      , instances.Pred('Prelude.Fractional', a)
      , instances.Pred('Prelude.Eq', terms.tcons('[]', a))
      , instances.Pred('Prelude.Ord', terms.tcons('[]', alias))
      , instances.Pred('Prelude.Eq', terms.tcons('[]', b))
      , instances.Pred('Prelude.Show', rigid)
      , instances.Pred('Prelude.Show', rigid)
      ]
    self.assertEqual(env.simplify(preds), [preds[i] for i in (1, 2, 5, 6, 7)])

  def test_defaulting_keeps_first_source(self):
    curry.term(1)
    problem = engine.Problem(cytest.raw.interp(), engine.spec_of(((1, 2), (3, 4))))
    first = {}
    for pred in problem._live():
      first.setdefault(problem._head_var(pred)[0], pred.spec)
    unify = problem._unify
    sources = []
    def record(leaf, ty, spec):
      self.assertIs(spec, first[leaf.find()])
      sources.append(spec)
      return unify(leaf, ty, spec)
    with mock.patch.object(problem, '_unify', record):
      problem._apply_table()
    self.assertEqual(len(sources), 4)
    self.assertEqual(problem.show_type_of(problem.root), '((Int, Int), (Int, Int))')

  # #488: candidate probes, used-name bookkeeping, and shared scheme names.
  def test_independent_type_names_linear_work(self):
    curry.term(([], []))
    counts = []
    for n in (256, 512):
      value = balanced([] for _ in range(n))
      with cProfile.Profile() as profile:
        term = curry.term(value)
        # Both renderings are now deferred until their first read.
        text = curry.typeof(term)
        defaulted = curry.typeof(term, defaulted=True)
      count = calls(pstats.Stats(profile).stats, 'typevar_name')
      self.assertEqual(count, 2 * n)
      counts.append(count)
      self.assertEqual(defaulted, text)
      self.assertEqual(text, balanced(
          ['[%s]' % name for name in letters(n)], pair_text))
      self.assertEqual(curry.eval(term).one(), value)
      print('name candidates:', n, count)
    self.assertEqual(counts[1], 2 * counts[0])

  def test_used_names_linear_work(self):
    counts = []
    for n in (128, 256):
      work = 0
      class CountedSet(set):
        def __init__(self, values=()):
          nonlocal work
          values = list(values)
          work += len(values)
          super().__init__(values)
        def add(self, value):
          nonlocal work
          work += 1
          return super().add(value)
      expected = letters(2 * n)
      reserved = dict(enumerate(expected[:n]))
      with mock.patch.object(sigtable, 'set', CountedSet, create=True):
        with mock.patch.object(sigtable, 'typevar_name', wraps=sigtable.typevar_name) as probe:
          names = sigtable._Names(reserved)
          self.assertEqual([names(i) for i in range(n, 2 * n)], expected[n:])
          self.assertEqual([names(i) for i in range(2 * n)], expected)
          self.assertEqual(probe.call_count, 2 * n)
      self.assertEqual(reserved, dict(enumerate(expected[:n])))
      self.assertEqual(work, 2 * n)
      counts.append(work)
      print('used-name entries:', n, work)
    self.assertEqual(counts[1], 2 * counts[0])
    self.assertEqual(sigtable.show_type(
        fc.TCons(fc.prelude('(,,)'), [fc.TVar(i) for i in (1, 2, 3)])
      , names={0: 'a', 2: 'c', 9: 'z1'}), '(b, c, d)')

  def test_scheme_shares_name_bookkeeping(self):
    counts = []
    for n in (128, 256):
      initialized = []
      class CountedNames(sigtable._Names):
        def __init__(self, names=None):
          initialized.append(0 if names is None else len(names))
          super().__init__(names)
      variables = [fc.TVar(i) for i in range(n)]
      scheme = sigtable.Scheme(
          'M', 'f', [(i, fc.KStar) for i in range(n)]
        , [sigtable.Predicate('M.C', var) for var in variables]
        , balanced(variables, lambda a, b: terms.tcons('(,)', a, b)), 0, n
        )
      with mock.patch.object(sigtable, '_Names', CountedNames):
        with mock.patch.object(sigtable, 'typevar_name', wraps=sigtable.typevar_name) as probe:
          text = sigtable.show_scheme(scheme)
          counts.append(probe.call_count + sum(initialized))
      names = letters(n)
      self.assertEqual(text, '(%s) => %s' % (
          ', '.join('C ' + name for name in names), balanced(names, pair_text)))
      self.assertEqual(initialized, [0])
      self.assertEqual(counts[-1], n)
      print('scheme name work:', n, counts[-1])
    self.assertEqual(counts[1], 2 * counts[0])
    pred = sigtable.Predicate('M.C', terms.tcons('[]', fc.TVar(4)))
    self.assertEqual(sigtable.show_predicate(pred, {4: 'x'}), 'M.C [x]')
    self.assertEqual(sigtable.show_predicate(pred, {4: 'x'}, module='M'), 'C [x]')

  def test_scheme_keeps_predicate_local_quantifiers(self):
    counts = []
    for n in (64, 128):
      scheme = sigtable.Scheme(
          'M', 'f', (), [sigtable.Predicate('M.C',
              fc.ForallType([(i, fc.KStar)], terms.tcons('Int')))
            for i in range(1, n + 1)]
        , fc.TVar(0), 0, n
        )
      with cProfile.Profile() as profile:
        text = sigtable.show_scheme(scheme)
      stats = pstats.Stats(profile).stats
      removed = sum(value[1] for site, value in stats.items() if 'popitem' in site[2])
      self.assertEqual(removed, n)
      self.assertEqual(calls(stats, 'typevar_name'), n + 1)
      self.assertEqual(text, '(%s) => a' % ', '.join(['C (forall b. Int)'] * n))
      counts.append(removed)
      print('predicate-local rollback:', n, removed)
    self.assertEqual(counts[1], 2 * counts[0])

  # Second review: compound grouping, output-sensitive printing and collection.
  def test_compound_predicates_linear_work(self):
    env = instances.InstanceEnv(cytest.raw.interp())
    counts = []
    for n in (128, 256):
      preds = [instances.Pred('Prelude.Num', terms.tcons(
          'Apply', terms.Var(), terms.tcons('Int'))) for _ in range(n)]
      visits = 0
      def identity(node):
        nonlocal visits
        visits += 1
        return id(node)
      with mock.patch.object(instances, 'id', identity, create=True):
        with cProfile.Profile() as profile:
          result = env.simplify(preds)
      stats = pstats.Stats(profile).stats
      work = visits + calls(stats, '__ne__')
      print('compound grouping:', n, work, len(result))
      self.assertEqual(result, preds)
      self.assertGreaterEqual(work, n)
      self.assertLessEqual(work, 100 * n)
      counts.append(work)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_structural_identity_memo_and_binding_changes(self):
    counts = []
    for n in (128, 256):
      lhs, rhs = fc.TVar(0), fc.TVar(0)
      for _ in range(n):
        lhs = terms.tcons('(,)', lhs, lhs)
        rhs = terms.tcons('(,)', rhs, rhs)
      visits = 0
      def identity(node):
        nonlocal visits
        visits += 1
        return id(node)
      with mock.patch.object(instances, 'id', identity, create=True):
        keys = instances._structural_ids([lhs, rhs, fc.TVar(1)])
      self.assertEqual(keys[0], keys[1])
      self.assertNotEqual(keys[0], keys[2])
      self.assertLessEqual(visits, 50 * n)
      counts.append(visits)
      print('structural graph visits:', n, visits)
    self.assertLessEqual(counts[1], 2 * counts[0])
    env = instances.InstanceEnv(cytest.raw.interp())
    a, b = terms.Var(), terms.Var()
    preds = [instances.Pred('Prelude.Show', terms.tcons('[]', v)) for v in (a, b)]
    self.assertEqual(env.simplify(preds), preds)
    b.binding = a
    self.assertEqual(env.simplify(preds), preds[:1])
    # Kinds, binder order, and list versus tuple fields are structural too.
    ty = terms.tcons('Int')
    keys = instances._structural_ids([
        fc.ForallType([(0, fc.KStar)], ty),
        fc.ForallType([(0, fc.KStar)], terms.tcons('Int')),
        fc.ForallType([(0, fc.KArrow(fc.KStar, fc.KStar))], ty),
        fc.ForallType(((0, fc.KStar),), ty)])
    self.assertEqual(keys[0], keys[1])
    self.assertEqual(len(set(keys)), 3)

  def test_deep_printing_linear_characters(self):
    import sys
    for public in (False, True):
      counts = []
      for n in (256, 512):
        value = [] if public else fc.TVar(0)
        for _ in range(n):
          value = [value] if public else terms.tcons('[]', value)
        chars = 0
        def record(frame, event, arg):
          nonlocal chars
          if event == 'return' and frame.f_code.co_name == '_show_walk' \
              and isinstance(arg, str):
            chars += len(arg)
        previous = sys.getprofile()
        sys.setprofile(record)
        try:
          result = curry.term(value) if public else sigtable.show_type(value)
          text = curry.typeof(result) if public else result
          if public:
            defaulted = curry.typeof(result, defaulted=True)
        finally:
          sys.setprofile(previous)
        if public:
          self.assertEqual(defaulted, text)
        depth = n + 1 if public else n
        self.assertEqual(text, '[' * depth + 'a' + ']' * depth)
        self.assertGreaterEqual(chars, len(text))
        self.assertLessEqual(chars, 4 * len(text))
        counts.append(chars)
        print('printed characters:', public, n, chars, len(text))
      self.assertLessEqual(counts[1], 2 * counts[0])

  def test_printing_preserves_precedence_and_name_order(self):
    a, b, c = (fc.TVar(i) for i in range(3))
    arrow = fc.FuncType(a, b)
    apply = terms.tcons('Apply', a, terms.tcons('Maybe', b))
    cases = [
        (fc.FuncType(arrow, c), '(a -> b) -> c'),
        (terms.tcons('(->)', a, arrow), 'a -> a -> b'),
        (terms.tcons('Apply', apply, arrow), 'a (Maybe b) (a -> b)'),
        (terms.tcons('[]', arrow), '[a -> b]'),
        (terms.tcons('(,)', apply, arrow), '(a (Maybe b), a -> b)'),
        (terms.tcons('Maybe', fc.ForallType([(2, fc.KStar)], a)),
         'Maybe (forall a. b)'),
        (fc.TCons(('M', 'T'), [terms.tcons('()')]), 'M.T ()'),
        (terms.tcons('[]'), '[]'),
        (terms.tcons('(,)'), '(,)'),
        (terms.tcons('Apply', a), 'Apply a')]
    for ty, expected in cases:
      self.assertEqual(sigtable.show_type(ty), expected)
    with self.assertRaisesRegex(TypeError, 'not a type expression: 42'):
      sigtable.show_type(42)
    self.assertEqual(sigtable.show_type(fc.TCons(('M', 'T'), [a]), module='M'), 'T a')

  def test_collect_shared_type_graph_once(self):
    counts = []
    for n in (8, 16):
      ty = fc.TVar(0)
      for _ in range(n):
        ty = terms.tcons('(,)', ty, ty)
      visits = 0
      def identity(node):
        nonlocal visits
        visits += 1
        return id(node)
      names = mock.Mock(wraps=sigtable._Names())
      with mock.patch.object(sigtable, 'id', identity, create=True):
        sigtable._collect_typevars(ty, names)
      work = visits + names.call_count
      self.assertEqual(names.call_count, 1)
      self.assertGreaterEqual(work, n)
      self.assertLessEqual(work, 5 * n)
      counts.append(work)
      print('collection graph work:', n, work)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_defaulting_walks_root_once(self):
    curry.term(1)
    for n in (128, 256):
      problem = engine.Problem(cytest.raw.interp(), engine.spec_of(balanced(range(n))))
      roots = []
      original = engine.zonk
      def record(term, *args, **kwds):
        if term is problem.root.type:
          roots.append(term)
        return original(term, *args, **kwds)
      with mock.patch.object(engine, 'zonk', record):
        problem._apply_table()
      self.assertEqual(len(roots), 1)
      print('defaulting root walks:', n, len(roots))

  def test_serializer_names_linear_work(self):
    from curry.typecheck import serialize
    counts = []
    for n in (128, 256):
      visits = 0
      class CountedSet(set):
        def __contains__(self, item):
          nonlocal visits
          visits += 1
          return super().__contains__(item)
      names = serialize._Names(())
      names.used = CountedSet(names.used)
      self.assertEqual([names.fresh('x') for _ in range(n)],
                       ['x%d' % i for i in range(1, n + 1)])
      counts.append(visits)
      print('serializer candidates:', n, visits)
    self.assertEqual(counts, [128, 256])
    names = serialize._Names({'x1', 'x3', 'x11'})
    self.assertEqual(names.fresh('x'), 'x2')
    self.assertEqual(names.fresh('x'), 'x4')
    self.assertEqual(names.keep('x5'), 'x5')
    self.assertEqual(names.fresh('x'), 'x6')
    self.assertEqual(names.fresh('x1'), 'x12')
    self.assertIsNone(names.keep('x2'))
    self.assertEqual(serialize._Names(()).fresh('x'), 'x1')


if __name__ == '__main__':
  unittest.main()
