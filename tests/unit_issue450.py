'''Issue #450: Python cannot assign or delete a Curry term's attributes.'''
import cytest # from ./lib; must be first
import copy
from contextlib import nullcontext
from unittest.mock import patch
import curry


class TestImmutableTerms(cytest.TestCase):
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
