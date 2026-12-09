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
              'f :: Box -> Box\nf x = x\n' % label, name='RecordValue403')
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
            with self.assertRaisesRegex(curry.StaleError, 'RecordValue403'):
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
