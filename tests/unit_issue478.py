'''Issue #478: fixed signatures do not re-solve each constructor call.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.objects import terms
from curry.typecheck import builder


class TestIssue478(cytest.TestCase):
  def module(self):
    return curry.compile('''
      data Formula = T | F | Not Formula | And Formula Formula
      data P = P Int Float
      keep :: Formula -> Formula
      keep x = x
      data Poly a = Poly a
      ''')

  def test_fixed_calls_do_not_infer_or_print(self):
    m = self.module()
    a = m.Not(m.T)
    m.And(a, a), m.P(1, 1.0), m.keep(a)
    curry.term(1)
    with patch.object(builder, 'TypedProblem', side_effect=AssertionError('inference')), \
         patch.object(builder, 'show_type', side_effect=AssertionError('type printing')):
      n = m.Not(a)
      both = m.And(a, a)
      pair = m.P(1, 1.0)
      goal = m.keep(a)
      integer = curry.term(2 ** 130)
    self.assertIs(both._args[0], a)
    self.assertIs(both._args[1], a)
    self.assertEqual(both._node.successor(0).id(), a._node.id())
    self.assertEqual(both._node.successor(1).id(), a._node.id())
    self.assertEqual(pair.args, (1, 1.0))
    self.assertEqual(curry.typeof(n), 'Formula')
    self.assertEqual(curry.eval(goal).one(), a)
    self.assertEqual(curry.eval(integer).one(), 2 ** 130)
    self.assertIn('Num', curry.typeof(integer))

  def test_errors_keep_the_general_diagnostic(self):
    m = self.module()
    for call in (lambda: m.P(True, 1.0), lambda: m.P(1.5, 1.0),
                 lambda: m.Not(1), lambda: m.And(m.T, 1),
                 lambda: m.P(1, 'bad')):
      with patch.object(builder.CallPlan, 'of', return_value=None):
        with self.assertRaises(curry.CurryTypeError) as old:
          call()
      with self.assertRaises(type(old.exception)) as new:
        call()
      self.assertEqual(str(new.exception), str(old.exception))
      self.assertEqual(new.exception.where, old.exception.where)

  def test_large_integer_and_polymorphism(self):
    m = self.module()
    large = 2 ** 130 + 123
    self.assertEqual(m.P(large, 2).args, (large, 2.0))
    with patch.object(builder, 'TypedProblem', wraps=builder.TypedProblem) as infer:
      value = m.Poly(1)
    self.assertGreater(infer.call_count, 0)
    self.assertIn('Num', curry.typeof(value))
    self.assertEqual(curry.eval(curry.term(value, type='Poly Float')).one().args, (1.0,))

  def test_cached_plan_checks_retired_argument_owner(self):
    m = self.module()
    a = m.Not(m.T)
    keep = m.keep
    keep(a)
    setattr(m, '.retired', True)
    try:
      for call in (lambda: m.Not(a), lambda: keep(a)):
        with self.assertRaises(curry.StaleError):
          call()
    finally:
      setattr(m, '.retired', False)


if __name__ == '__main__':
  unittest.main()
