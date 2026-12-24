'''Issue #403: record fields cannot hide a value's internal metadata.'''
import cytest # from ./lib; must be first
import curry
from contextlib import nullcontext
from unittest.mock import patch


class TestRecordMetadata(cytest.TestCase):
  def test_record_fields(self):
    for field in ('symbol', 'datatype', 'module', 'args', 'free_vars',
                  '__module__', '__match_args__', '_comparison_key'):
      with self.subTest(field=field):
        curry.reset()
        # Reserved words and leading underscores cannot be source labels;
        # exercise the interface reader as in the class regression.
        label = 'payload' if field == 'module' or field.startswith('_') else field
        fields = patch('curry.objects.classes._record_fields',
                       return_value={'Box': (field,)}) if label != field else nullcontext()
        with fields:
          module = curry.compile('data Box = Box { %s :: Int }\n'
              'data Outer = Outer Box Box\n'
              'f :: Box -> Box\nf x = x\n' % label, name='RecordValue403_' + field)
        constructor = module.Box
        value = constructor(7)
        for operation, read in (
            ('field', lambda: self.assertEqual(getattr(value, field), 7)),
            ('show', lambda: self.assertEqual(curry.show(value), 'Box 7')),
            ('typeof', lambda: self.assertEqual(curry.typeof(value), 'Box')),
            ('term', lambda: self.assertIs(curry.term(value), value)),
            ('evaluated field', lambda: self.assertEqual(
                getattr(curry.eval(value).one(), field), 7)),
            ('reuse', lambda: self.assertEqual(
                curry.show(curry.eval(module.f(value)).one()), 'Box 7')),
            ('nested', lambda: self.assertEqual(
                curry.show(curry.eval(module.Outer(value, value)).one()),
                'Outer (Box 7) (Box 7)'))):
          with self.subTest(operation=operation):
            read()
        curry.reset()
        for read in (curry.show, curry.typeof, curry.term):
          with self.subTest(stale=read.__name__):
            with self.assertRaisesRegex(curry.StaleError, module.__name__):
              read(value)

  def test_ordinary_metadata(self):
    module = curry.compile('data Box = Box { payload :: Int }\n',
                           name='OrdinaryValue403')
    value = module.Box(7)
    self.assertIs(value.symbol, curry.info(module).symbols['Box'])
    self.assertIs(value.datatype, curry.info(module).types['Box'])
    self.assertIs(value.module, module)
    self.assertEqual(value.args, (7,))
    self.assertEqual(value.free_vars, {})
    self.assertEqual(value.__match_args__, ('payload',))
    self.assertEqual(value.__module__, module.__name__)

  def test_class_symbol_reflection(self):
    import inspect
    module = curry.compile('data T = A Int\ndata U = B Int\n',
                           name='Reflection403')
    for constructor in (module.A, module.B):
      symbol = curry.info(module).symbols[constructor.__name__]
      for label, read in (
          ('direct', lambda: constructor.symbol),
          ('vars', lambda: vars(constructor)['symbol']),
          ('static', lambda: inspect.getattr_static(constructor, 'symbol'))):
        with self.subTest(constructor=constructor.__name__, lookup=label):
          self.assertIs(read(), symbol)

  def test_symbol_assignment(self):
    from curry import inspect
    module = curry.compile('data T = A Int\ndata U = B Int\n'
                           'f :: T -> T\nf x = x\n', name='WriteValue403')
    value = module.A(7)
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      value.symbol = module.B.symbol
    self.assertIs(value.symbol, module.A.symbol)
    self.assertIs(inspect.geticurry(value), inspect.geticurry(module.A))
    self.assertEqual(curry.show(value), 'A 7')
    self.assertEqual(curry.typeof(value), 'T')
    self.assertEqual(curry.typeof(module.B(7)), 'U')
    self.assertIs(curry.term(value), value)
    self.assertEqual(curry.show(module.f(value)), 'f (A 7)')
    self.assertEqual(curry.show(curry.eval(module.f(value)).one()), 'A 7')
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      del value.symbol
    self.assertIs(value.symbol, module.A.symbol)
    curry.reset()
    current = curry.compile('data U = B Int\n', name='CurrentWrite403')
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      value.symbol = current.B.symbol
    for read in (curry.show, curry.typeof, curry.term):
      with self.subTest(stale=read.__name__):
        with self.assertRaises(curry.StaleError):
          read(value)

  def test_plain_term_symbol_assignment(self):
    from curry import inspect
    from curry.objects.terms import Term, Function
    module = curry.compile('data T = A Int Int\ndata U = B Int Int\n'
                           'f :: Int -> Int\nf x = x + 1\n',
                           name='PlainWrite403')
    for label, value in (
        ('partial', module.A(1)),
        ('free', curry.free('x')),
        ('function', curry.eval(module.f).one())):
      with self.subTest(kind=label):
        if label == 'partial':
          self.assertIs(type(value), Term)
        elif label == 'function':
          self.assertIs(type(value), Function)
        original = value.symbol
        shown, typed = curry.show(value), curry.typeof(value)
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          value.symbol = module.B.symbol
        self.assertIs(value.symbol, original)
        with self.subTest(operation='protected metadata'):
          self.assertIs(getattr(value, '.symbol'), original)
        if label == 'partial':
          with self.subTest(operation='inspection'):
            self.assertIs(inspect.geticurry(value), inspect.geticurry(module.A))
          with self.subTest(operation='application'):
            self.assertEqual(curry.show(value(2)), 'A 1 2')
        elif label == 'function':
          with self.subTest(operation='application'):
            self.assertEqual(curry.eval(value(2)).one(), 3)
        self.assertEqual(curry.show(value), shown)
        self.assertEqual(curry.typeof(value), typed)
        with self.subTest(operation='deletion'):
          with self.assertRaisesRegex(AttributeError, 'term is immutable'):
            del value.symbol
          self.assertIs(value.symbol, original)

  def test_symbol_deletion(self):
    module = curry.compile('data T = A Int\ndata U = B Int\n',
                           name='DeleteValue403')
    value = module.A(7)
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      value.symbol = module.B.symbol
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      del value.symbol
    self.assertIs(value.symbol, module.A.symbol)

  def test_symbol_field_assignment(self):
    from curry import inspect
    module = curry.compile('data R = R { symbol :: Int }\n',
                           name='WriteRecord403')
    value = module.R(7)
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      value.symbol = 19
    self.assertEqual(value.symbol, 7)
    self.assertIs(getattr(value, '.symbol'), module.R.symbol)
    self.assertIs(inspect.geticurry(value), inspect.geticurry(module.R))
    self.assertEqual(curry.show(value), 'R 7')
    self.assertEqual(curry.typeof(value), 'R')
    self.assertNotIn('symbol', vars(value))

  def test_attribute_miss_does_not_read_dictionary(self):
    from curry.objects.terms import Term, Var
    reads = []
    def read(value, name):
      if name == '__dict__':
        reads.append(name)
      return object.__getattribute__(value, name)
    value = curry.free('x')
    with patch.object(Var, '__getattribute__', read):
      self.assertEqual(curry.show(value), 'x')
      self.assertFalse(hasattr(value, 'missing_attribute'))
    self.assertEqual(reads, [])
    # A partially constructed instance has neither symbol nor node.
    bare = object.__new__(Term)
    with self.assertRaises(AttributeError):
      getattr(bare, 'missing_attribute')

  def test_copy_and_pickle_ordinary_values(self):
    import copy
    import pickle
    module = curry.compile('data T = A Int\n'
                           'data R = R { payload :: Int }\n', name='CopyValue403')
    for constructor in (module.A, module.R):
      with self.subTest(constructor=constructor.__name__):
        value = constructor(7)
        copied = copy.copy(value)
        self.assertIsNot(copied, value)
        self.assertIs(type(copied), type(value))
        self.assertIs(copied.symbol, value.symbol)
        self.assertEqual(curry.show(copied), curry.show(value))
        for restored in (copy.deepcopy(value), pickle.loads(pickle.dumps(value))):
          self.assertIsNot(restored, value)
          self.assertIs(type(restored), type(value))
          self.assertIs(restored.symbol, value.symbol)
          self.assertEqual(curry.show(restored), curry.show(value))

  def test_reference_metadata(self):
    value = curry.ref('x')
    self.assertIsNone(value.symbol)
    replacement = curry.import_('Prelude').Just.symbol
    for assigned in (True, False):
      if assigned:
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          value.symbol = replacement
        self.assertIsNone(value.symbol)
      else:
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          del value.symbol
        self.assertIsNone(value.symbol)
      self.assertIsNone(getattr(value, '.symbol'))
      self.assertEqual(curry.show(value), 'x')
      self.assertEqual(curry.eval(curry.let(value, x=7)).one(), 7)

  def test_fallback_data_metadata(self):
    from curry.objects.terms import Data
    module = curry.compile('data T = A Int\ndata U = B Int\n',
                           name='Fallback409')
    original = module.A(7)
    # Force the conversion's fallback when no generated class is available.
    with patch.dict(curry.info(module)._classes, {'A': None}):
      value = curry.eval(original).one()
    self.assertIs(type(value), Data)
    self.assertIs(value.symbol, module.A.symbol)
    for assigned in (True, False):
      if assigned:
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          value.symbol = module.B.symbol
        self.assertIs(value.symbol, module.A.symbol)
      else:
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          del value.symbol
        self.assertIs(value.symbol, module.A.symbol)
      self.assertEqual(curry.show(value), 'A 7')
      self.assertEqual(curry.typeof(value), 'T')
      self.assertIs(curry.term(value), value)

  def test_subclass_metadata(self):
    module = curry.compile('data T = A Int\ndata U = B Int\n',
                           name='Subclass409')
    class Derived(module.A):
      symbol = module.B.symbol
    # Avoid the constructor metaclass: it deliberately reads the class symbol.
    value = object.__new__(Derived)
    value.__dict__.update(module.A(7).__dict__)
    self.assertIs(value.symbol, module.B.symbol)
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      value.symbol = module.A.symbol
    self.assertIs(value.symbol, module.B.symbol)
    self.assertEqual(curry.show(value), 'A 7')
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      del value.symbol
    self.assertIs(value.symbol, module.B.symbol)
    self.assertEqual(curry.show(value), 'A 7')
    self.assertEqual(curry.typeof(value), 'T')
    self.assertIs(curry.term(value), value)

  def test_missing_protected_metadata(self):
    from curry.objects.terms import Term
    value = object.__new__(Term)
    sentinel = object()
    self.assertFalse(hasattr(value, 'symbol'))
    self.assertIs(getattr(value, 'symbol', sentinel), sentinel)
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      value.symbol = sentinel
    self.assertIs(getattr(value, 'symbol', sentinel), sentinel)
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      del value.symbol
    self.assertFalse(hasattr(value, 'symbol'))
    self.assertIs(getattr(value, 'symbol', sentinel), sentinel)

  def test_metadata_patterns(self):
    from curry.objects.terms import Term
    module = curry.compile('data T = A Int Int\n'
                           'data R = R { symbol :: Int }\n',
                           name='Patterns409')
    value = module.A(1)
    original = value.symbol
    for assigned in (False, True, False):
      if assigned:
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          value.symbol = module.R.symbol
      else:
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          del value.symbol
      match value:
        case Term(symbol, args):
          self.assertIs(symbol, original)
          self.assertEqual(tuple(map(curry.show, args)), ('1',))
        case _:
          self.fail('plain term did not match')
      self.assertEqual(curry.show(value(2)), 'A 1 2')
    record = module.R(7)
    self.assertEqual(record.symbol, 7)
    with self.assertRaises(AttributeError):
      record.symbol = 9
    with self.assertRaises(AttributeError):
      del record.symbol
    match record:
      case module.R(payload):
        self.assertEqual(payload, 7)
      case _:
        self.fail('record did not match')
    self.assertEqual(curry.show(record), 'R 7')

  def test_copy_metadata_record(self):
    import copy
    module = curry.compile('data R = R { symbol :: Int }\n', name='Copy409')
    value = module.R(7)
    copied = copy.copy(value)
    self.assertIsNot(copied, value)
    self.assertIs(type(copied), type(value))
    self.assertIs(getattr(copied, '.symbol'), module.R.symbol)
    self.assertEqual(copied.symbol, 7)
    with self.assertRaises(AttributeError):
      copied.symbol = 9
    with self.assertRaises(AttributeError):
      del copied.symbol
    self.assertEqual(curry.show(copied), 'R 7')
    self.assertEqual(curry.typeof(copied), 'R')
    curry.reset()
    for read in (curry.show, curry.typeof, curry.term):
      with self.assertRaises(curry.StaleError):
        read(copied)

  def test_two_interpreters_metadata(self):
    from curry.interpreter import Interpreter
    first, second = Interpreter(), Interpreter()
    self.addCleanup(first.reset)
    self.addCleanup(second.reset)
    left = first.import_('Prelude').Just(7)
    right = second.import_('Prelude').Just(8)
    left_symbol, right_symbol = left.symbol, right.symbol
    self.assertIsNot(left_symbol, right_symbol)
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      left.symbol = right_symbol
    self.assertIs(left.symbol, left_symbol)
    self.assertIs(right.symbol, right_symbol)
    self.assertIs(getattr(left, '.symbol'), left_symbol)
    self.assertEqual(str(left), 'Just 7')
    self.assertEqual(str(right), 'Just 8')
    with self.assertRaisesRegex(AttributeError, 'term is immutable'):
      del left.symbol
    self.assertIs(left.symbol, left_symbol)
    self.assertIs(right.symbol, right_symbol)
    first.reset()
    with self.assertRaises(curry.StaleError):
      str(left)
    self.assertEqual(str(right), 'Just 8')
