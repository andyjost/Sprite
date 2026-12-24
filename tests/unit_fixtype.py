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


def calls(stats, callee, caller=None):
  return sum(
      value[1] if caller is None else sum(
          count[1] for site, count in value[4].items() if site[2] == caller
        )
      for site, value in stats.items() if site[2] == callee
    )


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
      with mock.patch.object(instances.Pred, '__eq__', pred_eq):
        with cProfile.Profile() as profile:
          term = curry.term(value)
      stats = pstats.Stats(profile).stats
      grouping = calls(stats, 'zonk', 'simplify') + calls(stats, '__ne__', 'simplify')
      searches = calls(stats, '_head_var', '_apply_table') + comparisons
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
      count = calls(pstats.Stats(profile).stats, 'typevar_name')
      self.assertEqual(count, 2 * n)
      counts.append(count)
      self.assertEqual(curry.typeof(term), balanced(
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


if __name__ == '__main__':
  unittest.main()
