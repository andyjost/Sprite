'''Issue #462: constructor literal fields do not evaluate existing terms.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.interpreter.conversions import ToPython


SOURCE = '''
data Tree a = Leaf a | Fork (Tree a) (Tree a)
            | LabelI Int (Tree a) | LabelS String (Tree a) | LabelF Float (Tree a)
            | Both Int (Tree a) (Tree a)
data Box a = Box a
data Pair a = Pair a a
data Hold a = Hold Int a
newtype Wrap a = Wrap a
asFloat :: Box Float -> Float
asFloat (Box x) = x
int_ :: Int -> Int
int_ x = x
depth :: Tree a -> Int
depth t = case t of
  Leaf _ -> 0
  Fork x _ -> 1 + depth x
  LabelI _ x -> depth x
  LabelS _ x -> depth x
  LabelF _ x -> depth x
  Both _ x _ -> depth x
'''


class TestIssue462(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')
    self.module = curry.compile(SOURCE, name='Literals462')

  def test_literal_construction_never_converts_the_tower(self):
    M = self.module
    original = ToPython._value
    for ctor, literal in ((M.LabelI, int), (M.LabelS, str), (M.LabelF, float)):
      counts = []
      for height in (6, 12):
        tree = M.Leaf(True)
        with patch.object(ToPython, '_value', autospec=True, side_effect=original) as convert:
          for level in range(height):
            labelled = ctor(literal(level), tree)
            self.assertIsInstance(labelled, ctor)
            self.assertEqual(labelled.args[0], literal(level))
            self.assertIs(type(labelled.args[0]), literal)
            self.assertIs(labelled.args[1], tree)
            tree = M.Fork(labelled, labelled)
          counts.append(convert.call_count)
        self.assertEqual(curry.eval(M.depth(tree)).one(), height)
      self.assertEqual(counts, [0, 0])

  def test_literal_fields_and_polymorphic_reuse(self):
    M = self.module
    value = M.Box(1)
    self.assertIsInstance(value, M.Box)
    self.assertEqual(value.args, (1,))
    self.assertEqual(curry.typeof(value), 'Num a => Box a')
    self.assertEqual(curry.eval(M.asFloat(value)).one(), 1.0)
    fixed = curry.eval(curry.term(value, type='Literals462.Box Float')).one()
    self.assertIs(type(fixed.args[0]), float)
    # Specialization of an existing Data field still reduces its literals,
    # without evaluating the surrounding constructor graph.
    pair = M.Pair(value, M.Box(1.5))
    self.assertIsInstance(pair, M.Pair)
    self.assertIs(type(pair.args[0].args[0]), float)
    self.assertEqual(curry.eval(M.asFloat(pair.args[0])).one(), 1.0)
    self.assertEqual(curry.typeof(pair, defaulted=True), 'Pair (Box Float)')
    self.assertIs(type(value.args[0]), int)

  def test_mutable_fields_are_not_newly_aliased(self):
    M = self.module
    child = M.Leaf([1, 2])
    value = M.Both(0, child, child)
    left, right = value.args[1:]
    self.assertIsNot(left, child)
    self.assertIsNot(left, right)
    left.args[0].append(3)
    self.assertEqual(right.args[0], [1, 2])
    self.assertEqual(child.args[0], [1, 2])
    child.args[0].append(9)
    self.assertEqual(M.LabelI(1, child).args[1].args[0], [1, 2])

  def test_containers_characters_and_newtype_shape(self):
    M = self.module
    for literal, expected in (([1, 2], [1, 2]), ((1, 'x'), (1, 'x')),
        ([curry.Char('a'), curry.Char('b')], 'ab'), ('', ''), (True, True)):
      value = M.Box(literal)
      self.assertIsInstance(value, M.Box)
      self.assertEqual(value.args, (expected,))
      self.assertEqual(curry.eval(value).one().args, (expected,))
    wrapped = M.Wrap(5)
    self.assertIsInstance(wrapped, M.Wrap)
    self.assertEqual(wrapped.args, (5,))
    self.assertEqual(curry.eval(wrapped).one(), 5)
    # The old eager constructor path erased nested newtypes too. Retaining
    # a source wrapper as a field would change pattern-matching results.
    for child in (wrapped, M.Box(wrapped)):
      value = M.Hold(0, child)
      expected = curry.eval(value).one()
      self.assertEqual(value.args, expected.args)

  def test_unevaluated_argument_and_partial_application_stay_lazy(self):
    M = self.module
    value = M.LabelI(M.int_(1), M.Leaf(True))
    self.assertIsInstance(value, curry.Term)
    self.assertNotIsInstance(value, curry.Data)
    self.assertEqual(curry.eval(value).one().args[0], 1)
    self.assertIsInstance(M.LabelI(1), curry.Term)
    self.assertNotIsInstance(M.LabelI(1), curry.Data)

  def test_function_and_values_fields_keep_their_protocols(self):
    M = self.module
    P = curry.import_('Prelude')
    function = curry.eval(P.const([1, 2])).one()
    held = M.Hold(0, function).args[1]
    self.assertIsInstance(held, curry.Function)
    self.assertEqual(curry.eval(held(True)).one(), [1, 2])
    self.assertIsNot(held.args[0], function.args[0])
    SF = curry.import_('Control.SetFunctions')
    values = curry.eval(SF.set0(curry.choice(1, 2))).one()
    held = M.Hold(0, values).args[1]
    self.assertIsInstance(held, curry.Values)
    self.assertEqual(sorted(held), [1, 2])


if __name__ == '__main__':
  unittest.main()
