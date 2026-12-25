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
data WithLiteral a = WithLiteral Int a a
data Fixed = Fixed (Box Int)
newtype Wrap a = Wrap a
asFloat :: Box Float -> Float
asFloat (Box x) = x
asFloats :: Box [Float] -> [Float]
asFloats (Box xs) = xs
asInt :: Box Int -> Int
asInt (Box x) = x
asInts :: Box [Int] -> [Int]
asInts (Box xs) = xs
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

  def test_shared_mutable_fields_keep_aliases(self):
    M = self.module
    child = M.Leaf([1, 2])
    value = M.Both(0, child, child)
    left, right = value.args[1:]
    self.assertIsNot(left, child)
    self.assertIs(left, right)
    self.assertIs(left.args[0], right.args[0])
    left.args[0].append(3)
    self.assertEqual(right.args[0], [1, 2, 3])
    self.assertEqual(child.args[0], [1, 2])
    child.args[0].append(9)
    self.assertEqual(M.LabelI(1, child).args[1].args[0], [1, 2])

  def test_specialized_child_keeps_constructor_metadata(self):
    M = self.module
    for original, other, expected, field in (
        (M.Box(1), M.Box(1.5), 'Box 1.0', 1.0),
        (M.Box([1]), M.Box([1.5]), 'Box [1.0]', [1.0])):
      child = M.Pair(original, other).args[0]
      self.assertIsInstance(child, M.Box)
      for show in (str, repr, curry.show):
        self.assertEqual(show(child), expected)
      self.assertEqual(child.args, (field,))
      self.assertEqual(child._0, field)
      self.assertIs(getattr(child, '.symbol'), M.Box.symbol)
      reused = M.Hold(0, child).args[1]
      self.assertEqual(str(reused), expected)
      self.assertEqual(reused.args, (field,))
      self.assertEqual(curry.eval(reused).one().args, (field,))
      if isinstance(field, list):
        child.args[0].append(9.0)
        self.assertEqual(M.Hold(0, child).args[1].args, ([1.0],))

  def test_record_fields_cannot_hide_internal_slots(self):
    M = curry.compile('''
newtype Wrap = Wrap { symbol :: Int }
data Hold = Hold Int Wrap
''', name='NewtypeRecord462')
    self.assertEqual(M.Hold(0, M.Wrap(5)).args, (0, 5))
    # "type" is a Curry keyword. Exercise that interface label through the
    # reader, as unit_issue403 does for labels source syntax cannot express.
    with patch('curry.objects.classes._record_fields',
        return_value={'Record': ('symbol', 'args', 'type')}):
      M = curry.compile('''
data Record a = Record { symbol :: a, args :: a, kind :: a }
data Hold a = Hold Int (Record a)
data Pair a = Pair a a
''', name='DataRecord462')
    record = M.Record(1, 2, 3)
    for value in (M.Hold(0, record).args[1],
        M.Pair(record, M.Record(1.5, 2.5, 3.5)).args[0]):
      self.assertEqual((value.symbol, value.args, value.type), (1, 2, 3))
      self.assertIs(getattr(value, '.symbol'), M.Record.symbol)
      self.assertEqual(len(value._args), 3)
      self.assertEqual(M.Hold(0, value).args[1]._value_args, value._value_args)
      self.assertEqual(curry.eval(value).one()._value_args, value._value_args)

  def test_char_descendants_follow_released_constructor_paths(self):
    M = self.module
    for payload in (curry.Char('a'), (curry.Char('a'), 1)):
      child = M.Box(payload)
      # All-Data reuse was already public behavior in the release, even
      # for mutable descendants. A literal sibling instead evaluates.
      parent = M.Pair(child, child)
      self.assertIs(parent.args[0], child)
      self.assertIs(parent.args[1], child)
      for parent in (M.Both(0, M.Leaf(payload), M.Leaf(payload)),):
        left, right = parent.args[-2:]
        self.assertIsNot(left, right)
        a, b = left.args[0], right.args[0]
        if isinstance(a, tuple):
          a, b = a[0], b[0]
        self.assertIsNot(a, b)
        a.note = ['changed']
        self.assertFalse(hasattr(b, 'note'))
      copied = M.Hold(0, child).args[1]
      a, b = child.args[0], copied.args[0]
      if isinstance(a, tuple):
        a, b = a[0], b[0]
      self.assertIsNot(a, b)

  def test_literal_sibling_fixes_child_type_as_eager_conversion_did(self):
    M = self.module
    child = M.Box(1)
    fixed = M.Hold(0, child).args[1]
    self.assertEqual(curry.typeof(child), 'Num a => Box a')
    self.assertEqual(curry.typeof(fixed), 'Box Int')
    self.assertIsNot(fixed, child)
    self.assertEqual(str(fixed), 'Box 1')

  def check_child_typing(self, mutable, literal):
    M = self.module
    original = M.Box([1] if mutable else 1)
    parent = M.WithLiteral(0, original, original) if literal else M.Pair(original, original)
    polymorphic = 'Box [a]' if mutable else 'Box a'
    fixed = 'Box [Int]' if mutable else 'Box Int'
    outer = 'WithLiteral' if literal else 'Pair'
    self.assertEqual(curry.typeof(parent), 'Num a => %s (%s)' % (outer, polymorphic))
    self.assertEqual(curry.typeof(original), 'Num a => ' + polymorphic)
    as_float = M.asFloats if mutable else M.asFloat
    as_int = M.asInts if mutable else M.asInt
    for child in parent.args[-2:]:
      self.assertEqual(curry.typeof(child), fixed if literal else 'Num a => ' + polymorphic)
      self.assertEqual(curry.eval(as_int(child)).one(), [1] if mutable else 1)
      if literal:
        with self.assertRaises(curry.CurryTypeError):
          as_float(child)
      else:
        self.assertEqual(curry.eval(as_float(child)).one(), [1.0] if mutable else 1.0)
    # Fixing a field never fixes the original argument's type.
    self.assertEqual(curry.eval(as_float(original)).one(), [1.0] if mutable else 1.0)

  def test_immutable_child_without_literal_keeps_polymorphism(self):
    self.check_child_typing(mutable=False, literal=False)

  def test_mutable_child_without_literal_keeps_polymorphism(self):
    self.check_child_typing(mutable=True, literal=False)

  def test_immutable_child_with_literal_fixes_type(self):
    self.check_child_typing(mutable=False, literal=True)

  def test_mutable_child_with_literal_fixes_type(self):
    self.check_child_typing(mutable=True, literal=True)

  def test_fixed_parent_does_not_hide_polymorphic_child(self):
    M = self.module
    original = M.Box(1)
    fixed = M.Fixed(original)
    self.assertEqual(curry.typeof(fixed), 'Fixed')
    self.assertEqual(curry.typeof(fixed.args[0]), 'Num a => Box a')
    nested = M.Hold(0, fixed).args[1].args[0]
    self.assertEqual(curry.typeof(nested), 'Box Int')
    self.assertEqual(curry.eval(M.asInt(nested)).one(), 1)
    with self.assertRaises(curry.CurryTypeError):
      M.asFloat(nested)

  def test_literal_cardinality_belongs_to_whole_constructor(self):
    M = curry.compile('''
data Number = A | B
instance Num Number where
  fromInt n = if n == 0 then failed else A ? B
data Pair = Pair Number Number
''', name='LiteralCardinality462')
    for right, error, message in (
        (0, curry.NoValueError, 'No value found: Pair 1 0'),
        (1, curry.ManyValuesError,
         'more than one value: Pair 1 1 has Pair A A and Pair A B')):
      with self.subTest(right=right):
        with self.assertRaises(error) as caught:
          M.Pair(1, right)
        self.assertEqual(str(caught.exception), message)

  def test_deterministic_user_numeric_instances(self):
    M = curry.compile('''
data Number = Number Int
instance Num Number where
  fromInt n = Number (n + 10)
data Hold = Hold Number
data Fraction = Fraction Float
instance Num Fraction where
  fromInt n = Fraction (fromInt n)
instance Fractional Fraction where
  fromFloat x = Fraction (x + 0.5)
data HoldFraction = HoldFraction Fraction
''', name='UserNumbers462')
    integer = M.Hold(2)
    self.assertEqual(str(integer), 'Hold 2')
    self.assertEqual(curry.typeof(integer), 'Hold')
    self.assertEqual(curry.typeof(integer.args[0]), 'Number')
    self.assertEqual(integer.args[0].args, (12,))
    fraction = M.HoldFraction(2)
    self.assertEqual(str(fraction), 'HoldFraction 2')
    self.assertEqual(curry.typeof(fraction.args[0]), 'Fraction')
    self.assertEqual(fraction.args[0].args, (2.0,))
    # A Python float already has type Float at the released typed door.
    with self.assertRaises(curry.CurryTypeError) as caught:
      M.HoldFraction(1.25)
    self.assertEqual(type(caught.exception).__name__, 'ConversionError')
    self.assertEqual(str(caught.exception),
        'exprtype Float does not match the inferred type UserNumbers462.Fraction')

  def test_user_class_constrained_literal_names_whole_goal(self):
    M = curry.compile('''
class Pick a where
  pick :: a
data Number a = Number a
instance Pick a => Num (Number a) where
  fromInt _ = Number pick
data Hold a = Hold (Number a)
''', name='ConstrainedLiteral462')
    with self.assertRaises(curry.CurryTypeError) as caught:
      M.Hold(1)
    self.assertEqual(type(caught.exception).__name__, 'DefaultingError')
    self.assertEqual(str(caught.exception),
        'cannot handle the overloaded goal Hold 1 of type Pick a => Hold a\n'
        'Cannot handle arbitrary overloaded top-level expressions\n'
        "state the type: curry.term(ConstrainedLiteral462.Hold(1), type='T')")

  def test_builtin_literal_containers(self):
    M = curry.compile('''
data Builtins = Builtins Int Float Char String Bool (Int, Float) [String] [[Int]] [Char] ()
''', name='BuiltinLiterals462')
    char = curry.Char('x')
    value = M.Builtins(1, 2, char, 'abc', True, (3, 4.5), ['a', 'b'],
        [[5], []], [], ())
    self.assertEqual(value.args, (1, 2.0, char, 'abc', True, (3, 4.5),
        ['a', 'b'], [[5], []], '', ()))
    self.assertIs(type(value.args[1]), float)
    self.assertIsNot(value.args[2], char)
    self.assertEqual(curry.eval(value).one().args, value.args)

  def test_failed_literal_names_enclosing_goal(self):
    M = curry.compile('''
data Number = Number Int
instance Num Number where
  fromInt _ = failed
data Hold = Hold Number
''', name='LiteralFailure462')
    with self.assertRaises(curry.NoValueError) as caught:
      M.Hold(1)
    self.assertEqual(str(caught.exception), 'No value found: Hold 1')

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
