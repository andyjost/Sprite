"""Ownership of lazy signature entries after a rejected mixed term."""
import curry
import cytest
from unittest import mock


class TestIssue399(cytest.TestCase):
  def test_rejected_typeof_signature_entry(self):
    curry.reset(interpret='all', jit='off')
    first = curry._interpreter_
    second = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    value = second.import_('Prelude').id(
        first.import_('Prelude').read(curry.term('1')))
    before = dict(first.sigtable._modules)
    foreign = second.modules['Prelude']
    with mock.patch.object(first.sigtable, '_find',
                           wraps=first.sigtable._find) as find:
      with self.assertRaises(curry.CurryTypeError):
        curry.typeof(value, defaulted=True)
    self.assertTrue(any(call.args[0] is foreign for call in find.call_args_list))
    self.assertIsNot(foreign, first.modules['Prelude'])
    self.assertEqual(dict(first.sigtable._modules), before)
    second.reset()
    self.assertEqual(dict(first.sigtable._modules), before)
    self.assertEqual(curry.typeof(first.import_('Prelude').id(1), defaulted=True), 'Int')
