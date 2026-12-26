'''Scaling regressions for term metadata, printing and alias resolution.'''
import cytest # from ./lib; must be first
import copy
import cProfile
import pstats
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace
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
          and frame.f_code is terms.ModuleInfo._symbol.__code__:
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
    # A fresh AOT compile imports the ICurry module for code generation
    # and the shared object for use. Each builds its own constructor classes.
    builds = 2 if curry.flags['interpret'] == 'off' else 1
    counts = []
    for n in (64, 128):
      module, work = self.measure(lambda: curry.compile(self.source(n)))
      self.assertEqual(work, [0, builds * n])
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
      if frame.f_code is termshow._format.__code__:
        if event == 'call':
          counts[0] += 1
        elif event == 'return' and isinstance(result, tuple) \
            and isinstance(result[0], str):
          counts[1] += len(result[0])
      elif frame.f_code is termshow._fragments.__code__ and event == 'return' \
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


class TestReviewRegressions(cytest.TestCase):
  def test_windows_counter_filenames(self):
    functions = [terms.ModuleInfo._symbol, termshow._format, termshow._fragments]
    originals = [f.__code__ for f in functions]
    try:
      for function in functions:
        function.__code__ = function.__code__.replace(
            co_filename=function.__code__.co_filename.replace('/', chr(92)))
      p = curry.import_('Prelude')
      _, work = TestConstructorMetadata().measure(
          lambda: curry.info(p).types['Bool'].constructors)
      self.assertEqual(work, [0, 2])
      text, work = TestPrinting().measured_show([0])
      self.assertEqual(work[2], len(text))
    finally:
      for function, code in zip(functions, originals):
        function.__code__ = code

  def test_deleted_constructor_falls_back_to_cached_wrapper(self):
    p = curry.import_('Prelude')
    datatype = curry.info(p).types['Bool']
    previous = datatype.constructors
    raw = getattr(p, '.symbols')
    saved = raw.pop('False')
    try:
      self.assertEqual(datatype.constructors, previous)
    finally:
      raw['False'] = saved

  def test_cycle_alias_work(self):
    counts = []
    for n in (64, 128):
      bindings = {'a%d' % i: curry.ref('a%d' % ((i + 1) % n))
                  for i in range(n)}
      body = [curry.ref('a%d' % i) for i in range(n)]
      goal, work = TestAliases().measured(lambda: curry.let(body, **bindings))
      self.assertIsInstance(goal, curry.Term)
      counts.append(sum(work))
      print('cycle aliases=%d work=%s' % (n, work))
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2.2 * counts[0])

  def test_fixity_index_work(self):
    p = curry.import_('Prelude')
    plus = _raw_symbol(p, '+')
    scheme = plus._get_scheme()
    get_scheme = type(plus)._get_scheme
    imodule = getattr(p, '.icurry')
    original = imodule._loaded_generation
    findall = terms.re.findall
    counts = []
    try:
      for n in (128, 256):
        text = original.texts['.icurry'] + ('-- padding\n' * (n * 100)).encode()
        imodule._loaded_generation = SimpleNamespace(texts={'.icurry': text})
        work = [0]
        def counted(pattern, text, *args):
          work[0] += len(text)
          return findall(pattern, text, *args)
        with patch.object(terms.re, 'findall', counted), patch.object(
            type(plus), '_get_scheme', lambda self: scheme if self is plus else get_scheme(self)):
          result = curry.show([[plus, 1, 2] for _ in range(n)])
        self.assertEqual(result, '[' + ','.join(['1 + 2'] * n) + ']')
        counts.append(work[0])
        print('fixity uses=%d scanned_chars=%d' % (n, work[0]))
      self.assertGreater(counts[0], 0)
      self.assertLessEqual(counts[1], 2.2 * counts[0])
    finally:
      imodule._loaded_generation = original

  def test_scheme_arrow_work(self):
    p = curry.import_('Prelude')
    info = _raw_symbol(p, 'id')
    original = type(info)._get_scheme
    class CountedArrow(termshow.fc.FuncType):
      @property
      def range(self):
        work[0] += 1
        return super().range

    counts = []
    for n in (128, 256):
      t = termshow.fc.TVar(0)
      for _ in range(n):
        t = CountedArrow(t, t)
      scheme = SimpleNamespace(typeexpr=t, source_arity=1)
      work = [0]
      # Count traversed links, independent of line events and comprehension
      # frames. The domain shares the range, but only the range is visited.
      with patch.object(type(info), '_get_scheme',
          lambda self: scheme if self is info else original(self)):
        result = curry.show([[info] for _ in range(n)])
      self.assertEqual(result, '[' + ','.join(['id'] * n) + ']')
      self.assertEqual(work[0], n)
      counts.append(work[0])
      print('scheme uses=%d range_reads=%d' % (n, work[0]))
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 2.2 * counts[0])

  def test_shared_type_chain_arrow_work(self):
    info = _raw_symbol(curry.import_('Prelude'), 'id')
    original = type(info)._get_scheme
    class CountedArrow(termshow.fc.FuncType):
      @property
      def range(self):
        work[0] += 1
        return super().range

    for shape in ('root', 'suffix_deep_first', 'suffix_shallow_first'):
      with self.subTest(shape=shape):
        counts = []
        for n in (128, 256):
          work = [0]
          t = termshow.fc.TVar(0)
          chain = []
          for _ in range(n):
            t = CountedArrow(termshow.fc.TVar(0), t)
            chain.append(t)
          roots = [t] * n if shape == 'root' else chain
          if shape == 'suffix_deep_first':
            roots = list(reversed(roots))
          infos = [copy.copy(info) for _ in roots]
          schemes = {id(i): SimpleNamespace(typeexpr=t, source_arity=1)
                     for i, t in zip(infos, roots)}
          args = [] if shape == 'root' else [1, 2]
          with patch.object(type(info), '_get_scheme',
              lambda self: schemes.get(id(self)) or original(self)):
            result = curry.show([[i, *args] for i in infos])
          expected = ['id' if not args else
                      'apply (id 1) 2' if t is chain[0] else 'id 1 2'
                      for t in roots]
          self.assertEqual(result, '[' + ','.join(expected) + ']')
          counts.append(work[0])
          print('shared arrows shape=%s schemes=%d range_reads=%d chars=%d'
                % (shape, n, work[0], len(result)))
        self.assertEqual(counts, [128, 256])


  def test_alias_cycle_entries_and_forwarding_order(self):
    class Node:
      def __init__(self, number): self.number = number
      def id(self): return self.number
      def forward_to(self, other): forwarded.append((self.number, other.number))
    nodes = [Node(i) for i in range(6)]
    anchors = dict(enumerate(nodes))
    broken = {0: 1, 1: 2, 2: 1, 3: 2, 4: 5}
    resolved, forwarded = {}, []
    for key, expected in ((0, 1), (3, 2), (1, 1), (2, 2), (4, 5), (0, 1)):
      node = expressions._anchor_node(key, broken, anchors, resolved)
      self.assertIs(node, nodes[expected])
    self.assertEqual(forwarded, [(1, 1), (2, 2), (1, 1), (2, 2), (1, 1)])
