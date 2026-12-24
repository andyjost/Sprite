'''Issue #479: scalar lists share a typing derivation, without timing gates.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.objects import terms
from curry.typecheck import builder, engine


class TestIssue479(cytest.TestCase):
  def module(self):
    return curry.compile('''
      floats :: [Float] -> [Float]
      floats xs = xs
      ints :: [Int] -> [Int]
      ints xs = xs
      bools :: [Bool] -> [Bool]
      bools xs = xs
      chars :: [Char] -> [Char]
      chars xs = xs
      ''')

  def test_constant_typing_work(self):
    m = self.module()
    for convert, function in ((int, m.ints), (float, m.floats),
                              (bool, m.bools), (curry.Char, m.chars)):
      curry.term([convert('x' if convert is curry.Char else 0)])
      counts = []
      for size in (40, 4000):
        values = [convert('x' if convert is curry.Char else i) for i in range(size)]
        original = engine.Problem._enter_lit
        calls = []
        def count(problem, *args):
          calls.append(None)
          return original(problem, *args)
        with patch.object(engine.Problem, '_enter_lit', count):
          goal = function(values)
          curry.term(values)
        counts.append(len(calls))
        self.assertEqual(curry.eval(goal).one(),
                         ''.join(values) if convert is curry.Char else values)
      self.assertEqual(counts, [0, 0])

  def test_errors_match_the_uncompressed_path(self):
    m = self.module()
    for function, values in ((m.ints, [1, True]), (m.ints, [1, 2.0]),
                             (m.floats, [1.0, 'bad']), (m.ints, [True, False]),
                             (m.chars, ['a', 'b']), (m.bools, [0, 1])):
      with patch.object(terms._ScalarValues, 'of', return_value=None), \
           patch.object(builder.ScalarList, 'representative', return_value=None):
        with self.assertRaises(curry.CurryTypeError) as old:
          function(values)
      with self.assertRaises(type(old.exception)) as new:
        function(values)
      self.assertEqual(str(new.exception), str(old.exception))
      self.assertEqual(new.exception.where, old.exception.where)

  def test_exact_integers_and_snapshot(self):
    m = self.module()
    values = [1, 2 ** 130 + 3, -(2 ** 140)]
    goal = m.ints(values)
    term = curry.term(values)
    values[1] = True
    expected = [1, 2 ** 130 + 3, -(2 ** 140)]
    self.assertEqual(curry.eval(goal).one(), expected)
    self.assertEqual(curry.eval(term).one(), expected)
    self.assertIn('Num', curry.typeof(term))
    self.assertEqual(curry.eval(m.floats([1, 2, 3])).one(), [1.0, 2.0, 3.0])
    edges = [-2 ** 63 - 1, -2 ** 63, 2 ** 63 - 1, 2 ** 63]
    self.assertEqual(curry.eval(m.ints(edges)).one(), edges)

  def test_empty_mixed_and_nested_lists(self):
    m = self.module()
    self.assertEqual(curry.eval(m.ints([])).one(), [])
    self.assertEqual(curry.eval(m.floats([1, 2.5])).one(), [1.0, 2.5])
    self.assertEqual(curry.eval(curry.term([[1, 2], [3, 4]])).one(), [[1, 2], [3, 4]])
    self.assertEqual(curry.eval(m.chars([curry.Char('a'), curry.Char('\x00')])).one(), 'a\x00')
    self.assertEqual(curry.eval(m.chars('abc')).one(), 'abc')

  def test_source_forms_keep_list_syntax(self):
    m = self.module()
    self.assertEqual(str(curry.term([1, 2]).__infix__('++', [3])), '[1,2] ++ [3]')
    self.assertEqual(str(m.floats([1, 2])), 'floats [1,2]')
    self.assertEqual(str(curry.term([curry.Char('a'), curry.Char('b')])), "['a','b']")

  def test_literal_plans_follow_reset(self):
    old_int, old_list = curry.term(1), curry.term([1, 2])
    curry.reset()
    self.assertEqual(curry.eval(curry.term(3)).one(), 3)
    self.assertEqual(curry.eval(curry.term([3, 4])).one(), [3, 4])
    for old in (old_int, old_list):
      with self.assertRaises(curry.StaleError):
        curry.eval(old).one()

  def test_surrogate_chars_cold_and_warm(self):
    m = curry.compile('size :: [Char] -> Int\nsize xs = length xs')
    size = m.size
    for warm in (False, True):
      cytest.raw.interp()._scalar_list_plans = None
      size.symbol.__dict__.pop('_call_plan', None)
      if warm:
        curry.term([curry.Char('x')])
        size([curry.Char('x')])
      for text in ('\ud800', '\udfff', 'x\ud800\x00\U0001f600'):
        with self.subTest(warm=warm, text=ascii(text)):
          xs = [curry.Char(c) for c in text]
          self.assertEqual(curry.eval(size(xs)).one(), len(xs))
          term = curry.term(xs)
          self.assertEqual(curry.typeof(term), '[Char]')
          self.assertEqual(curry.eval(term).one(), text)

  def test_list_conversion_waits_for_argument_checks(self):
    m = curry.compile('''
      before :: [Float] -> Bool -> Int
      before xs b = 0
      after :: Bool -> [Float] -> Int
      after b xs = 0
      chars :: [Char] -> Bool -> Int
      chars xs b = 0
      ''')
    for function, args, valid in (
        (m.before, ([10 ** 400], 1), ([1.0], True)),
        (m.after, (1, [10 ** 400]), (True, [1.0])),
        (m.chars, ([curry.Char('\ud800')], 1), ([curry.Char('x')], True))):
      with patch.object(builder.CallPlan, 'of', return_value=None):
        with self.assertRaises(curry.ConversionError) as old:
          function(*args)
      for warm in (False, True):
        with self.subTest(function=function.symbol.name, warm=warm):
          function.symbol.__dict__.pop('_call_plan', None)
          if warm:
            function(*valid)
          with self.assertRaises(type(old.exception)) as new:
            function(*args)
          self.assertEqual(str(new.exception), str(old.exception))


if __name__ == '__main__':
  unittest.main()
