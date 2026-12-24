'''Issue #405: construction avoids redundant public metadata reads.'''
import cytest # from ./lib; must be first
import curry
import sys
from unittest.mock import patch


class TestConstructionCost(cytest.TestCase):
  def test_dispatch_checks_owner(self):
    from curry.objects.classes import _ConstructorMeta
    from curry.objects.terms import check_module
    module = curry.compile('data T = C Int', name='Checks405')
    C = module.C
    C(7)
    dispatch = _ConstructorMeta.__call__.__code__
    check = check_module.__code__
    active = False
    checks = []
    completed = []
    def count(frame, event, arg):
      nonlocal active
      if event == 'call' and frame.f_code is dispatch:
        active = True
      elif active and event == 'call' and frame.f_code is check:
        checks.append(frame.f_locals['module'])
      elif active and event == 'return' and frame.f_code is dispatch:
        completed.append(arg)
        active = False
    previous = sys.getprofile()
    try:
      sys.setprofile(count)
      value = C(7)
    finally:
      sys.setprofile(previous)
    self.assertEqual(len(completed), 1)
    self.assertIs(completed[0], value)
    # The owner is checked before the entry check. A warm call plan builds
    # the term without the unapplied receiver, so its lookup and the second
    # check of that lookup are gone (#478). The count now covers the whole
    # dispatch: the owner, and the frontier of the applied term.
    self.assertIn(len(checks), (1, 2, 3))
    self.assertTrue(all(owner is module for owner in checks))
    self.assertIs(type(value), C)
    self.assertEqual(value.args, (7,))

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
    with self.assertRaises(curry.StaleError) as caught:
      C(7)
    self.assertEqual(str(caught.exception),
        'module Owner405 was held before curry.reset(); build it again from Owner405')

  def test_constructor_checks_replaced_symbol_owner(self):
    module = curry.compile('data T = C Int', name='Replacement405')
    C = module.C
    C(7)
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    original = C.symbol.module
    try:
      C.symbol.module = peer.import_('Prelude')
      peer.reset()
      with self.assertRaises(curry.StaleError) as caught:
        C(7)
      self.assertEqual(str(caught.exception),
          'module Prelude was held before curry.reset(); build it again from Prelude')
    finally:
      C.symbol.module = original

  def test_stale_owner_precedes_reentrant_entry(self):
    from curry.utility import locking
    module = curry.compile('data T = C Int', name='Precedence405')
    C = module.C
    C(7)
    curry.reset()
    with locking.RLock():
      with self.assertRaises(curry.StaleError) as caught:
        C(7)
    self.assertEqual(str(caught.exception),
        'module Precedence405 was held before curry.reset(); build it again from Precedence405')
