'''The documented limit of strict self-equations on unbound variables.'''
import cytest # from ./lib; must be first
import curry
import unittest


SOURCE = '''
data Loop = Loop Loop

g :: Bool
g = let x free in (x =:= (x :: Loop)) &> True

atBool :: Bool
atBool = let x free in (x =:= (x :: Bool)) &> True

failing :: Bool
failing = let x = (failed :: Bool) in (x =:= x) &> True
'''


class TestSelfEquation(cytest.TestCase):
  def setUp(self):
    self.M = curry.compile(SOURCE, name='SelfEquation_' + self._testMethodName)

  def test_type_without_finite_value(self):
    self.assertEqual(list(curry.eval(self.M.g)), [True])

  def test_type_with_finite_values(self):
    self.assertEqual(list(curry.eval(self.M.atBool)), [True])

  def test_failing_expression(self):
    self.assertEqual(list(curry.eval(self.M.failing)), [])


if __name__ == '__main__':
  unittest.main()
