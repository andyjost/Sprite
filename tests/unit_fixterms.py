'''Scaling regressions for term metadata, printing and alias resolution.'''
import cytest # from ./lib; must be first
import cProfile
import pstats
import sys
import unittest
import curry
from curry import expressions
from curry.objects import terms, termshow, _raw_symbol


def profiled(operation, observe):
  previous = sys.getprofile()
  sys.setprofile(observe)
  try:
    return operation()
  finally:
    sys.setprofile(previous)


class TestIteratorValidation(cytest.TestCase):
  @unittest.expectedFailure # #487 needs a validation invalidation design.
  def test_nested_sources_validation_work(self):
    length = curry.import_('Prelude').length
    counts = []
    for n in (64, 128):
      sources = [curry.term(iter([i]), type='[Int]') for i in range(n)]
      goal = length(curry.term(iter(sources), type='[[Int]]'))
      profile = cProfile.Profile()
      result = profile.runcall(lambda: curry.eval(goal).one())
      count = sum(v[1] for k, v in pstats.Stats(profile).stats.items()
                  if k[2] == 'check_session')
      self.assertEqual(result, n)
      counts.append(count)
    print('487 sources=64,128 session_checks=%s' % counts)
    self.assertLessEqual(counts[1], 2.2 * counts[0])


class TestConstructorMetadata(cytest.TestCase):
  def source(self, n):
    return '\n'.join('data T%d = ' % j + ' | '.join(
        'C%d' % i for i in range(j, j + 16)) for j in range(0, n, 16))

  def measure(self, operation):
    counts = [0, 0]
    def observe(frame, event, arg):
      if frame.f_code.co_name == '_symbol_cache' and event == 'c_call' \
          and getattr(arg, '__name__', '') == 'startswith':
        counts[0] += 1
      if frame.f_code.co_name == '_symbol' and event == 'call' \
          and frame.f_code.co_filename.endswith('/objects/terms.py'):
        counts[1] += 1
    return profiled(operation, observe), counts

  def test_constructor_work_cold_and_warm(self):
    counts = []
    for n in (64, 128):
      module = curry.compile(self.source(n))
      metadata = curry.info(module)
      raw = getattr(module, '.symbols')
      metadata._symbols.clear()
      def constructors():
        return tuple(c for t in metadata.types.values() for c in t.constructors)
      cold, cold_work = self.measure(constructors)
      warm, warm_work = self.measure(constructors)
      self.assertEqual(cold_work, [0, n])
      self.assertEqual(warm_work, [0, n])
      self.assertEqual([c.name for c in warm], ['C%d' % i for i in range(n)])
      self.assertTrue(all(a is b for a, b in zip(cold, warm)))
      symbols, map_work = self.measure(lambda: metadata.symbols)
      self.assertEqual(map_work[0], len(raw))
      self.assertTrue(all(symbols[c.name] is c for c in warm))
      self.assertFalse(any(name.startswith(('_impl#', '_inst#')) for name in symbols))
      counts.append(sum(cold_work) + sum(warm_work) + sum(map_work))
      print('489 constructors=%d cold=%s warm=%s full_map=%s'
            % (n, cold_work, warm_work, map_work))
    self.assertLessEqual(counts[1], 2.1 * counts[0])

  def test_class_build_uses_constructor_lookups(self):
    curry.import_('Prelude')
    counts = []
    for n in (64, 128):
      module, work = self.measure(lambda: curry.compile(self.source(n)))
      self.assertEqual(work, [0, n])
      self.assertEqual(curry.show(module.C0), 'C0')
      counts.append(sum(work))
      print('489 import constructors=%d work=%s' % (n, work))
    self.assertEqual(counts[1], 2 * counts[0])

  def test_constructor_cache_refresh_and_staleness(self):
    module = curry.compile('data T = A | B')
    datatype = curry.info(module).types['T']
    first = datatype.constructors
    raw = getattr(module, '.symbols')
    original = raw['A']
    try:
      raw['A'] = raw['B']
      replaced = datatype.constructors
      self.assertIs(replaced[0]._info, raw['B'])
      self.assertIsNot(replaced[0], first[0])
    finally:
      raw['A'] = original
    self.assertIs(datatype.constructors[0]._info, original)
    curry.reset()
    with self.assertRaises(curry.StaleError) as caught:
      datatype.constructors
    self.assertEqual(str(caught.exception),
        'module %s was held before curry.reset(); build it again from %s'
        % (module.__name__, module.__name__))


class TestPrinting(cytest.TestCase):
  def measured_show(self, value):
    counts = [0, 0, 0]
    def observe(frame, event, result):
      if not frame.f_code.co_filename.endswith('/objects/termshow.py'):
        return
      if frame.f_code.co_name == '_format':
        if event == 'call':
          counts[0] += 1
        elif event == 'return' and isinstance(result, tuple) \
            and isinstance(result[0], str):
          counts[1] += len(result[0])
      elif frame.f_code.co_name == '_fragments' and event == 'return' \
          and isinstance(result, str):
        counts[2] += len(result)
    return profiled(lambda: curry.show(value), observe), counts

  def check_growth(self, make, expected, sizes=(1000, 2000)):
    counts = []
    for n in sizes:
      value = make(n)
      text, work = self.measured_show(value)
      self.assertEqual(text, expected(n))
      self.assertEqual(work[2], len(text))
      self.assertLessEqual(sum(work), 20 * (n + len(text)))
      counts.append(sum(work))
      print('490 depth=%d format_calls=%d completed_chars=%d emitted_chars=%d'
            % (n, *work))
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2.1 * counts[0])

  def test_deep_containers(self):
    for wrap, left, right in ((lambda x: [x], '[', ']'),
                              (lambda x: (x,), '(', ')')):
      def make(n):
        value = 0
        for _ in range(n):
          value = wrap(value)
        return value
      self.check_growth(make, lambda n: left * n + '0' + right * n)

  def test_nested_applications_and_operators(self):
    prelude = curry.import_('Prelude')
    identity, plus = (_raw_symbol(prelude, name) for name in ('id', '+'))
    def applications(n):
      value = 0
      for _ in range(n):
        value = [identity, value]
      return value
    self.check_growth(applications,
        lambda n: 'id (' * (n - 1) + 'id 0' + ')' * (n - 1))
    def operators(n):
      value = 0
      for _ in range(n):
        value = [plus, value, 1]
      return value
    self.check_growth(operators, lambda n: '0' + ' + 1' * n)

  def test_nested_lets(self):
    def make(n):
      value = 0
      for _ in range(n):
        value = terms.LetForm(value, {'a': 1})
      return value
    self.check_growth(make, lambda n: 'let a = 1 in ' * n + '0')

  def test_parentheses_sharing_and_literals(self):
    prelude = curry.import_('Prelude')
    self.assertEqual(curry.show(-2), '(-2)')
    self.assertEqual(curry.show(([], True, curry.Char('x'), 'hi')),
                     '([],True,\'x\',"hi")')
    plus, times = (_raw_symbol(prelude, name) for name in ('+', '*'))
    self.assertEqual(curry.show([times, [plus, 1, 2], -3]), '(1 + 2) * (-3)')
    shared = prelude.id(1)
    self.assertEqual(curry.show(prelude['+'](shared, shared)),
                     'let x1 = id 1 in x1 + x1')
    self.assertEqual(curry.show(curry.let(curry.ref('a'), a=1)), 'let a = 1 in a')


class TestAliases(cytest.TestCase):
  def measured(self, operation):
    counts = [0, 0]
    def observe(frame, event, arg):
      if frame.f_code.co_name == '_anchor_node':
        if event == 'call':
          counts[0] += 1
        elif event == 'c_call' and getattr(arg, '__name__', '') == 'add':
          counts[1] += 1
    return profiled(operation, observe), counts

  def test_alias_chain_work(self):
    counts = []
    for n in (256, 512):
      bindings = {'a%d' % i: curry.ref('a%d' % (i + 1)) for i in range(n)}
      bindings['a%d' % n] = 1
      body = [curry.ref('a%d' % i) for i in range(n)]
      goal, work = self.measured(lambda: curry.let(body, **bindings))
      self.assertEqual(curry.eval(goal).one(), [1] * n)
      self.assertEqual(work, [n, n - 1])
      counts.append(sum(work))
      print('492 aliases=%d resolutions=%d hops=%d' % (n, *work))
    self.assertLessEqual(counts[1], 2.1 * counts[0])

  def test_raw_builder_alias_chain_work(self):
    counts = []
    for n in (64, 128):
      bindings = {'a%d' % i: expressions.ref('a%d' % (i + 1)) for i in range(n)}
      bindings['a%d' % n] = 1
      body = [expressions.ref('a%d' % i) for i in range(n)]
      goal, work = self.measured(lambda: cytest.raw.expr(body, **bindings))
      self.assertEqual(str(goal), '[' + ', '.join(['1'] * n) + ']')
      self.assertLessEqual(work[1], n)
      counts.append(sum(work))
      print('492 raw aliases=%d resolutions=%d hops=%d' % (n, *work))
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2.1 * counts[0])

  def test_cycles_and_missing_binding(self):
    ref = expressions.ref
    for bindings in ({'a': ref('a')}, {'a': ref('b'), 'b': ref('a')}):
      goal = cytest.raw.expr(ref('a'), **bindings)
      self.assertIsaFwd(goal)
      self.assertIs(curry.inspect.fwd_target(goal), goal)
    goal = cytest.raw.expr([ref('a'), ref('a')], a=cytest.raw.cons(1, ref('a')))
    self.assertEqual(str(goal), '[[1, ...], [1, ...]]')
    with self.assertRaises(KeyError) as caught:
      cytest.raw.expr(ref('missing'))
    self.assertEqual(str(caught.exception), "'missing'")
    with self.assertRaises(ValueError) as caught:
      cytest.raw.expr(ref('missing'), typed=True)
    self.assertEqual(str(caught.exception), "reference to the undefined anchor 'missing'")
