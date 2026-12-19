'''Issue #450: Python cannot assign or delete a Curry term's attributes.'''
import cytest # from ./lib; must be first
import copy
import pickle
from contextlib import nullcontext
from unittest.mock import patch
import curry
from curry.objects.terms import Term, _write_term


class Slotted(Term):
  __slots__ = ('_operator_modules',)


class WithDictionary(Term):
  pass


class TestImmutableTerms(cytest.TestCase):
  def test_restore_existing_term(self):
    replacement = curry.term(9).__dict__
    for cls in (Term, Slotted, WithDictionary):
      for state in (replacement, (replacement, {'_operator_modules': ()}),
                    (None, {'_node': replacement['_node']})):
        with self.subTest(cls=cls.__name__, state=type(state).__name__):
          value = cls(curry._interpreter_, 7)
          before = value.__dict__.copy()
          modules = value._operator_modules
          with self.assertRaisesRegex(AttributeError,
                                      '^a Curry term is immutable$'):
            value.__setstate__(state)
          self.assertEqual(value.__dict__, before)
          self.assertIs(value._operator_modules, modules)
          self.assertEqual(curry.eval(value).one(), 7)

  def test_restore_only_once(self):
    for cls, state in ((Term, {'payload': [1]}),
                       (Slotted, (None, {'_operator_modules': ([3],)})),
                       (WithDictionary, {'payload': [1]})):
      with self.subTest(cls=cls.__name__):
        value = object.__new__(cls)
        value.__setstate__(state)
        before = value.__dict__.copy()
        with self.assertRaisesRegex(AttributeError,
                                    '^a Curry term is immutable$'):
          value.__setstate__({'payload': [9]})
        self.assertEqual(value.__dict__, before)
        if cls is Slotted:
          self.assertEqual(value._operator_modules, ([3],))

  def test_copy_storage(self):
    for cls in (Term, Slotted, WithDictionary):
      value = cls(curry._interpreter_, 1)
      _write_term(value, 'payload', [1, 2])
      with self.subTest(cls=cls.__name__):
        shallow = copy.copy(value)
        self.assertIs(type(shallow), cls)
        self.assertIsNot(shallow, value)
        self.assertIsNot(shallow.__dict__, value.__dict__)
        self.assertIs(shallow.payload, value.payload)
        self.assertIs(shallow._operator_modules, value._operator_modules)
        self.assertEqual(curry.show(shallow), curry.show(value))
        self.assertEqual(curry.typeof(shallow), curry.typeof(value))
        # Live terms already cannot deepcopy/pickle their runtime ownership.
        # Pin the old outcome with the pre-guard writer in this scope only.
        for operation in (copy.deepcopy, pickle.dumps):
          with patch.object(Term, '__setattr__', object.__setattr__):
            with self.assertRaises(TypeError) as previous:
              operation(value)
          with self.assertRaises(type(previous.exception)) as current:
            operation(value)
          self.assertEqual(str(current.exception), str(previous.exception))
        # Callers can supply a deepcopy memo retaining opaque runtime objects.
        memo = {id(item): item for name, item in value.__dict__.items()
                if name != 'payload'}
        memo[id(value._operator_modules)] = value._operator_modules
        deep = copy.deepcopy(value, memo)
        self.assertIs(type(deep), cls)
        self.assertIsNot(deep, value)
        self.assertEqual(deep.payload, value.payload)
        self.assertIsNot(deep.payload, value.payload)
        self.assertIs(deep._operator_modules, value._operator_modules)
        self.assertEqual(curry.show(deep), curry.show(value))
        for copied in (shallow, deep):
          for name in ('payload', '_operator_modules', 'symbol'):
            with self.assertRaisesRegex(AttributeError, 'term is immutable'):
              setattr(copied, name, None)
            with self.assertRaisesRegex(AttributeError, 'term is immutable'):
              delattr(copied, name)

  def test_copy_and_pickle_python_state(self):
    # Python-only state was copyable and picklable before the guard, including
    # slots. It isolates restoration from the unpicklable runtime ownership.
    for cls in (Term, Slotted, WithDictionary):
      value = object.__new__(cls)
      _write_term(value, 'payload', [1, 2])
      _write_term(value, '_operator_modules', ([3],))
      for operation in (copy.copy, copy.deepcopy,
                        lambda item: pickle.loads(pickle.dumps(item))):
        with self.subTest(cls=cls.__name__, operation=operation):
          copied = operation(value)
          self.assertIs(type(copied), cls)
          self.assertIsNot(copied, value)
          self.assertEqual(copied.payload, value.payload)
          self.assertEqual(copied._operator_modules, value._operator_modules)
          if operation is copy.copy:
            self.assertIs(copied.payload, value.payload)
            self.assertIs(copied._operator_modules, value._operator_modules)
          else:
            self.assertIsNot(copied.payload, value.payload)
            self.assertIsNot(copied._operator_modules[0], value._operator_modules[0])
          with self.assertRaisesRegex(AttributeError, 'term is immutable'):
            copied.payload = []

  def terms(self):
    module = curry.compile('data Box = Box Int\n'
        'data Record = Record { payload :: Int }\n'
        'f :: Int -> Int\nf x = x + 1\n', name='Immutable450')
    return (
        ('constructor', module.Box(7)),
        ('record', module.Record(7)),
        ('application', module.f(7)),
        ('free', curry.free('x', type='Int')),
        ('literal', curry.term(7)),
        ('literal view', curry.term([7], type='[Int]').args[0]),
        ('function', curry.eval(module.f).one()))

  def test_attributes(self):
    identity = curry.import_('Prelude').id
    for kind, value in self.terms():
      peer = value if isinstance(value, curry.Var) else copy.copy(value)
      before = (curry.show(value), curry.typeof(value), hash(value),
                value == peer, curry.show(identity(value)))
      for name in ('symbol', 'args', 'anything', '_node', '_args',
                   '_signature', '__dict__', '.symbol'):
        for operation in (setattr, delattr):
          with self.subTest(kind=kind, name=name, operation=operation.__name__):
            with self.assertRaisesRegex(AttributeError, 'term is immutable'):
              if operation is setattr:
                operation(value, name, object())
              else:
                operation(value, name)
            self.assertEqual((curry.show(value), curry.typeof(value), hash(value),
                value == peer, curry.show(identity(value))), before)

  def test_record_fields(self):
    for field in ('symbol', 'datatype', 'module', 'args', 'free_vars', 'payload'):
      with self.subTest(field=field):
        label = 'payload' if field == 'module' else field
        fields = patch('curry.objects.classes._record_fields',
            return_value={'Box': (field,)}) if label != field else nullcontext()
        with fields:
          module = curry.compile('data Box = Box { %s :: Int }\n' % label,
                                 name='ImmutableRecord450_' + field)
        value = module.Box(7)
        for operation in (setattr, delattr):
          with self.subTest(operation=operation.__name__):
            with self.assertRaisesRegex(AttributeError, 'term is immutable'):
              if operation is setattr:
                operation(value, field, 9)
              else:
                operation(value, field)
            self.assertEqual(getattr(value, field), 7)
            self.assertEqual(curry.show(value), 'Box 7')
            self.assertEqual(curry.typeof(value), 'Box')
            self.assertEqual(curry.eval(value).one(), value)

  def test_reference(self):
    value = curry.ref('x')
    for name in ('name', 'symbol', '_node'):
      with self.subTest(name=name):
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          setattr(value, name, None)
        with self.assertRaisesRegex(AttributeError, 'term is immutable'):
          delattr(value, name)
        self.assertEqual(curry.eval(curry.let(value, x=7)).one(), 7)
