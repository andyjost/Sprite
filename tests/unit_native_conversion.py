'''Parity between the binding conversion and the Python reference path.'''
import cytest # from ./lib; must be first
import curry
import math
from unittest import mock
from curry.interpreter import conversions, eval as evaluation
from curry import expressions
from curry.typecheck import goals


class TestNativeConversion(cytest.TestCase):
  def parity(self, term, ground=False):
    interp = cytest.raw.interp()
    node = cytest.raw.values(term).one()
    typeexpr = expressions.result_type(interp, goals.make_goal(interp, (term,)).expr)
    native = conversions.ToPython(interp=interp)
    python = conversions.ToPython(interp=interp, native=False)
    for strings in (False, True):
      if ground:
        with mock.patch.object(native, '_python', side_effect=AssertionError('fallback')):
          actual = native(node, strings, typeexpr)
      else:
        actual = native(node, strings, typeexpr)
      expected = python(node, strings, typeexpr)
      self.same(actual, expected)

  def same(self, actual, expected):
    self.assertIs(type(actual), type(expected))
    self.assertEqual(repr(actual), repr(expected))
    if isinstance(expected, float) and math.isnan(expected):
      self.assertTrue(math.isnan(actual))
    elif isinstance(expected, curry.backends.Node):
      self.assertIs(actual, expected)
    elif isinstance(expected, (list, tuple)):
      self.assertEqual(len(actual), len(expected))
      for a, b in zip(actual, expected):
        self.same(a, b)
    else:
      self.assertEqual(actual, expected)

  def test_ground_corpus(self):
    values = [0, -1, 2**63 - 1, 2**64, -(2**200), 10**600, -(10**600),
        0.0, -0.0, 1e308, float('inf'), float('nan'),
        curry.Char('\u03bb'), curry.Char('\U0001f642'), '', 'a\n"b\'c',
        [], [1, 2, -3], [[1], [], [2, 3]], ['', 'hello'], (), True, False]
    values += [tuple(range(n)) for n in range(2, 16)]
    values += [(1, '', ['a', 'b']), [curry.Char('a'), curry.Char('b')]]
    for value in values:
      with self.subTest(value=repr(value)):
        self.parity(curry.term(value), ground=True)

  def test_data_and_function_fallback(self):
    P = curry.import_('Prelude')
    M = curry.compile('data Item = Item Int String\nf :: Int -> Int\nf x = x')
    for term in (P.Just(1), M.Item(2, 'text'), curry.term([M.Item(3, '')]),
                 M.f, P.Just(curry.Char('\U0001f642'))):
      with self.subTest(term=str(term)):
        self.parity(term)

  def test_search_route_work_counts(self):
    original = conversions.ToPython.__call__
    for size in (20, 40):
      shared = [int('91827')] * size
      # The fixture's records are tuples. Nest lists and repeated records
      # here so native routing alone cannot hide lost descendant sharing.
      record = (shared, (91828, shared))
      for kind, value in (('scalars', shared), ('nested record', [record] * size)):
        for search in (curry.eval, curry.solve):
          routes = []
          def counted(converter, *args, **kwds):
            before = tuple(converter._routes)
            result = original(converter, *args, **kwds)
            routes.append(tuple(a - b for a, b in zip(converter._routes, before)))
            return result
          term = curry.term(value)
          with mock.patch.object(conversions.ToPython, '__call__', counted):
            result = search(term).one()
          if search is curry.solve:
            result = result.value
          self.assertEqual(result, value)
          self.assertEqual(routes, [(1, 0)])
          if kind == 'nested record':
            self.assertTrue(all(item is result[0] for item in result))
            self.assertIs(result[0][0], result[0][1][1])
          print('search size=%d kind=%s api=%s native=1 python=0'
                % (size, kind, search.__name__))

  def test_bound_answer_uses_native_conversion(self):
    p = curry.import_('Prelude')
    x = curry.free('x', type='[Int]')
    goal = p['&>'](p['=:='](x, [91827]), x)
    # Conversion sees the whole (value, bindings) tuple in one native call.
    with mock.patch.object(conversions.ToPython, '_python',
                           side_effect=AssertionError('fallback')):
      answer = curry.solve(goal).one()
    self.assertEqual(answer.value, [91827])
    self.assertIs(answer.value[0], answer.bindings['x'][0])

  def test_partial_list_and_free_variable(self):
    interp = cytest.raw.interp()
    from curry.interpreter.eval import _Variables
    term = curry.parse('(1:xs :: [Int]) where xs free')
    node = cytest.raw.values(term).one()
    converter = conversions.ToPython(interp=interp, variable=_Variables(interp, ()))
    reference = conversions.ToPython(interp=interp, variable=converter.variable, native=False)
    self.same(converter(node), reference(node))

  def test_symbol_cache_lifecycle(self):
    interp = cytest.raw.interp()
    first = conversions.ToPython(interp=interp).expression_symbols
    self.assertIs(conversions.ToPython(interp=interp).expression_symbols, first)
    curry.parse('1 :: Int')
    second = conversions.ToPython(interp=interp).expression_symbols
    self.assertIsNot(first, second)
    self.assertTrue(second)
    self.assertIs(conversions.ToPython(interp=interp).expression_symbols, second)
    module = curry.compile('data Item = Item')
    third = conversions.ToPython(interp=interp).expression_symbols
    self.assertIsNot(second, third)
    curry.reset()
    curry.compile('data Item = Other')
    self.assertIsNot(third, conversions.ToPython(interp=interp).expression_symbols)
    curry.reset()
    self.assertEqual(conversions.ToPython(interp=interp).expression_symbols, {})

  def test_untyped_string_rule(self):
    for description, expected in [('ab', 'ab'), ([], []), (['a', 'b'], ['a', 'b'])]:
      node = cytest.raw.values(curry.term(description)).one()
      for native in (False, True):
        convert = conversions.ToPython(native=native)
        self.same(convert(node), expected)

  def test_unchecked_char_code_points(self):
    P = curry.import_('Prelude')
    for cp in (0xd800, 0x10ffff, 0x110000, 0xffffffff):
      node = cytest.raw.values(cytest.raw.expr(P['prim_chr'], cp, typed=True)).one()
      for value in (node, cytest.raw.expr([node])):
        for strings in (False, True):
          self.same(conversions.ToPython()(value, strings),
              conversions.ToPython(native=False)(value, strings))

  def test_nonvalues_are_left_to_python(self):
    P = curry.import_('Prelude')
    for description in (cytest.raw.free(), cytest.raw.fail,
                        cytest.raw.choice(1, 2), [P.id, 1],
                        [1, cytest.raw.fail], (1, cytest.raw.choice(2, 3))):
      node = cytest.raw.expr(description)
      actual = conversions.ToPython()(node)
      expected = conversions.ToPython(native=False)(node)
      self.same(actual, expected)

  def test_deep_native_containers(self):
    node = cytest.raw.expr(1)
    for _ in range(1500):
      node = cytest.raw.expr((node, 0))
    convert = conversions.ToPython()
    with mock.patch.object(convert, '_python', side_effect=AssertionError('fallback')):
      value = convert(node)
    for _ in range(1500):
      self.assertIs(type(value), tuple)
      value, zero = value
      self.assertEqual(zero, 0)
    self.assertEqual(value, 1)

  def test_collecting_fallback(self):
    from curry.backends.cxx import curryrtbindings as rt
    # Only the enclosing graph retains pending children when the callback runs.
    node = cytest.raw.expr((cytest.raw.fail, [(i, 'text') for i in range(100)]))
    reference = conversions.ToPython(native=False)
    expected = reference(node)
    convert = conversions.ToPython()
    def collecting(value, strings, typeexpr):
      # Allocation and nested conversion are permitted while MPS is clamped.
      self.assertEqual(conversions.ToPython()(cytest.raw.expr([1, 2])), [1, 2])
      rt.gc_collect()
      return reference(value, strings, typeexpr)
    for _ in range(3):
      with mock.patch.object(convert, '_python', side_effect=collecting) as fallback:
        self.same(convert(node), expected)
        self.assertEqual(fallback.call_count, 1)
      rt.gc_collect()

  def test_forward_parity(self):
    fwd, ref = cytest.raw.fwd, cytest.raw.ref
    forwarded = cytest.raw.expr(fwd(1))
    cycle = cytest.raw.expr(ref('a'), a=ref('a'))
    for node, expected in (
        (forwarded, forwarded),
        (cytest.raw.expr((forwarded, 2)), (forwarded, 2)),
        (cytest.raw.expr([forwarded]), [1]),
        (cytest.raw.expr([fwd(fwd(1))]), [1]),
        (cytest.raw.expr(cytest.raw.cons(1, fwd([2]))), [1, 2]),
        (cycle, cycle)):
      for native in (False, True):
        with self.subTest(node=repr(node), native=native):
          self.same(conversions.ToPython(native=native)(node), expected)

  def test_cyclic_list_forward_chain(self):
    ref = cytest.raw.ref
    cycle = cytest.raw.expr(ref('a'), a=ref('a'))
    for node in (cytest.raw.expr([cycle]),
                 cytest.raw.expr(cytest.raw.cons(1, cycle))):
      with self.assertRaisesRegex(ValueError, 'cyclic forward chain'):
        conversions.ToPython()(node)


if __name__ == '__main__':
  import unittest
  unittest.main()
