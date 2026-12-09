'''Issue #405: construction avoids redundant public metadata reads.'''
import cytest # from ./lib; must be first
import curry
from unittest.mock import patch


class TestConstructionCost(cytest.TestCase):
  def test_constructor_does_not_read_public_module_metadata(self):
    from curry.objects.terms import Symbol
    module = curry.compile('data T = C Int', name='Construction405')
    C = module.C
    C(7)
    symbol = C.symbol
    original = Symbol.module
    reads = []
    def read_module(value):
      if value is symbol:
        reads.append(value)
      return original.fget(value)
    with patch.object(Symbol, 'module', property(read_module, original.fset)):
      value = C(7)
    self.assertEqual(len(reads), 0)
    self.assertIs(type(value), C)
    self.assertEqual(value.args, (7,))

  def test_constructor_still_checks_its_owner(self):
    module = curry.compile('data T = C Int', name='Owner405')
    C = module.C
    self.assertEqual(C(7).args, (7,))
    curry.reset()
    with self.assertRaises(curry.StaleError):
      C(7)

  def test_constructor_checks_replaced_symbol_owner(self):
    module = curry.compile('data T = C Int', name='Replacement405')
    C = module.C
    C(7)
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    original = C.symbol.module
    try:
      C.symbol.module = peer.import_('Prelude')
      peer.reset()
      with self.assertRaises(curry.StaleError):
        C(7)
    finally:
      C.symbol.module = original
