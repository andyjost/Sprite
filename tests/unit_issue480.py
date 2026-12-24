'''Issue #480: warm constructor reads avoid symbol materialization.'''
import cytest # from ./lib; must be first
import curry
import gc, weakref
from unittest.mock import patch


SOURCE = '''
data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula
count :: Formula -> Int
count T = 1
count F = 1
count (Not x) = 1 + count x
count (And x y) = 1 + count x + count y
count (Or x y) = 1 + count x + count y
'''


class TestModuleAttributeCost(cytest.TestCase):
  def test_second_read_does_no_lookup(self):
    from curry.objects import classes
    module = curry.compile(SOURCE)
    for name in ('Not', 'T', 'count'):
      with self.subTest(name=name):
        with patch.object(classes, 'module_symbol', wraps=classes.module_symbol) as lookup:
          first = getattr(module, name)
          self.assertEqual(lookup.call_count, 1)
          with patch.object(curry._interpreter_.sigtable, 'lookup',
                            side_effect=AssertionError('warm signature lookup')):
            for _ in range(20):
              later = getattr(module, name)
              if name == 'Not':
                self.assertIs(later, first)
              else:
                self.assertIsNot(later, first)
          self.assertEqual(lookup.call_count, 1)

  def test_isinstance_and_match_use_native_type_checks(self):
    from curry.objects import classes
    module = curry.compile(SOURCE)
    not_, and_, or_ = module.Not, module.And, module.Or
    value = module.And(module.T, module.F)
    self.assertIs(type(and_).__instancecheck__, type.__instancecheck__)
    with patch.object(classes, 'module_symbol',
                      side_effect=AssertionError('warm symbol lookup')):
      self.assertIsInstance(value, and_)
      self.assertNotIsInstance(value, not_)
      self.assertNotIsInstance(value, or_)
      match value:
        case module.Not(_): self.fail('wrong constructor')
        case module.And(left, right):
          self.assertEqual((left, right), value.args)
        case _: self.fail('constructor did not match')

  def test_operator_reads_do_no_lookup(self):
    from curry.objects import classes
    module = curry.import_('Prelude')
    first = getattr(module, '+')
    self.assertIs(vars(module)['+'], getattr(module, '.symbols')['+'])
    with patch.object(classes, 'module_symbol',
                      side_effect=AssertionError('warm operator lookup')):
      later = getattr(module, '+')
      self.assertIsNot(first, later)
    self.assertEqual(curry.eval(later(1, 2)).one(), 3)
    curry.reset()
    with self.assertRaises(curry.StaleError):
      getattr(module, '+')

  def test_warm_and_cold_reads_after_reset(self):
    module = curry.compile(SOURCE)
    module.Not
    module.T
    module.count
    name = module.__name__
    curry.reset()
    # Check the attribute itself, without a subsequent call/show/eval that
    # could hide a stale object escaping the module's read guard.
    for symbol in ('Not', 'And', 'T', 'count'):
      with self.subTest(symbol=symbol):
        with self.assertRaises(curry.StaleError) as caught:
          getattr(module, symbol)
        self.assertEqual(str(caught.exception),
            'module %s was held before curry.reset(); build it again from %s'
            % (name, name))

  def test_warm_read_after_rollback(self):
    from curry.interpreter.import_ import _ImportTransaction
    module = curry.compile(SOURCE)
    module.Not
    module.T
    module.count
    with _ImportTransaction(curry._interpreter_) as transaction:
      transaction.modules.append(module)
    for name in ('Not', 'And', 'T', 'count'):
      with self.subTest(name=name):
        with self.assertRaises(curry.StaleError) as caught:
          getattr(module, name)
        self.assertEqual(str(caught.exception),
            'module %s was rolled back; import it again' % module.__name__)

  def test_warm_read_after_replacement(self):
    curry.reset(interpret='all', jit='off')
    old = curry.compile(SOURCE, name='Replacement480')
    constructor = old.Not
    curry.reset()
    new = curry.compile(SOURCE, name='Replacement480')
    self.assertIsNot(new.Not, constructor)
    with self.assertRaises(curry.StaleError):
      old.Not

  def test_stale_diagnostic_precedes_reentrant_entry(self):
    from curry.utility.locking import holding
    module = curry.compile(SOURCE)
    module.Not
    module.T
    curry.reset()
    with holding():
      for name in ('Not', 'T', 'count'):
        with self.subTest(name=name):
          with self.assertRaises(curry.StaleError):
            getattr(module, name)

  def test_replaced_class_symbol_keeps_its_owner_check(self):
    module = curry.compile(SOURCE)
    constructor = module.Not
    original = constructor.symbol
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    try:
      constructor.symbol = peer.import_('Prelude').Just.symbol
      peer.reset()
      with self.assertRaises(curry.StaleError):
        module.Not
    finally:
      constructor.symbol = original

  def test_changed_symbol_owner_keeps_its_check(self):
    module = curry.compile(SOURCE)
    symbol = module.Not.symbol
    original = symbol._module
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    try:
      symbol.module = peer.import_('Prelude')
      peer.reset()
      with self.assertRaises(curry.StaleError):
        module.Not
    finally:
      symbol.module = original

  def test_nullary_class_symbol_keeps_its_owner_check(self):
    module = curry.compile(SOURCE)
    constructor = type(module.T)
    original = constructor.symbol
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    try:
      constructor.symbol = peer.import_('Prelude').Just.symbol
      peer.reset()
      with self.assertRaises(curry.StaleError):
        module.T
    finally:
      constructor.symbol = original
    self.assertIs(type(module.T), constructor)

  def test_values_and_functions_keep_fresh_wrappers(self):
    module = curry.compile(SOURCE)
    self.assertIsNot(module.T, module.T)
    self.assertIsNot(module.count, module.count)
    self.assertEqual(curry.eval(module.count(module.T)).one(), 1)

  def test_raw_metadata_keeps_weak_module_ownership(self):
    from curry.objects import _raw_symbol
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    module = peer.compile(SOURCE)
    metadata = _raw_symbol(module, 'Not')
    module.Not
    module.T
    module.count
    reference = weakref.ref(module)
    peer.reset()
    del module
    gc.collect()
    self.assertIsNone(reference())
    self.assertIsNone(metadata.module)

  def test_nullary_computations_remain_independent(self):
    module = curry.compile('coin :: Int\ncoin = 1 ? 2\n'
                           'pair :: Int -> Int -> (Int,Int)\npair x y = (x,y)')
    left, right = module.coin, module.coin
    self.assertIsNot(left._node, right._node)
    self.assertEqual(sorted(curry.eval(module.pair(left, right))),
                     [(1, 1), (1, 2), (2, 1), (2, 2)])
