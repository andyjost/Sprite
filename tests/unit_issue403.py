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
    value.symbol = module.B.symbol
    self.assertIs(value.symbol, module.B.symbol)
    self.assertIs(inspect.geticurry(value), inspect.geticurry(module.A))
    self.assertEqual(curry.show(value), 'A 7')
    self.assertEqual(curry.typeof(value), 'T')
    self.assertEqual(curry.typeof(module.B(7)), 'U')
    self.assertIs(curry.term(value), value)
    self.assertEqual(curry.show(module.f(value)), 'f (A 7)')
    self.assertEqual(curry.show(curry.eval(module.f(value)).one()), 'A 7')
    del value.symbol
    self.assertIs(value.symbol, module.A.symbol)
    curry.reset()
    current = curry.compile('data U = B Int\n', name='CurrentWrite403')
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
        value.symbol = module.B.symbol
        self.assertIs(value.symbol, module.B.symbol)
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
          del value.symbol
          self.assertIs(value.symbol, original)

  def test_symbol_deletion(self):
    module = curry.compile('data T = A Int\ndata U = B Int\n',
                           name='DeleteValue403')
    value = module.A(7)
    value.symbol = module.B.symbol
    del value.symbol
    self.assertIs(value.symbol, module.A.symbol)

  def test_symbol_field_assignment(self):
    from curry import inspect
    module = curry.compile('data R = R { symbol :: Int }\n',
                           name='WriteRecord403')
    value = module.R(7)
    with self.assertRaises(AttributeError):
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
        with self.assertRaises(TypeError):
          copy.deepcopy(value)
        with self.assertRaises(pickle.PicklingError):
          pickle.dumps(value)
