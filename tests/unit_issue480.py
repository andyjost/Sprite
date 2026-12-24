'''Issue #480: warm constructor reads avoid symbol materialization.'''
import cytest # from ./lib; must be first
import curry
import gc, signal, subprocess, sys, types, weakref
from unittest.mock import patch


SOURCE = '''
data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula
count :: Formula -> Int
count T = 1
count F = 1
count (Not x) = 1 + count x
count (And x y) = 1 + count x + count y
count (Or x y) = 1 + count x + count y
f' :: Int
f' = 1
(+++) :: Int -> Int -> Int
x +++ y = x + y
'''

READ_NAMES = ('Not', 'T', 'count', "f'", '+++')
REENTRANCY = ('cannot reenter Sprite while this thread holds a Sprite lock '
              'or waits for its evaluation worker')
FORK = ('Sprite was busy when the process forked; '
        'start a new process to use Sprite')


class TestModuleAttributeCost(cytest.TestCase):
  def warm(self, module):
    for name in READ_NAMES:
      getattr(module, name)

  def assert_read_errors(self, module, error, message):
    for warm in (True, False):
      if not warm:
        getattr(module, '.public_symbols').clear()
        # Exercise __getattr__ as well as the ordinary attribute path.
        vars(module).pop("f'", None)
      for name in READ_NAMES:
        with self.subTest(warm=warm, name=name):
          with self.assertRaises(error) as caught:
            getattr(module, name)
          self.assertIs(type(caught.exception), error)
          self.assertEqual(str(caught.exception), message)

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
      self.assertIsNot(first._node, later._node)
      self.assertIsNot(first._typed_node, later._typed_node)
    self.assertEqual(curry.eval(later(1, 2)).one(), 3)
    curry.reset()
    with self.assertRaises(curry.StaleError):
      getattr(module, '+')

  def test_warm_and_cold_reads_after_reset(self):
    module = curry.compile(SOURCE)
    self.warm(module)
    name = module.__name__
    curry.reset()
    # Check the attribute itself, without a subsequent call/show/eval that
    # could hide a stale object escaping the module's read guard.
    self.assert_read_errors(module, curry.StaleError,
        'module %s was held before curry.reset(); build it again from %s'
        % (name, name))

  def test_warm_read_after_rollback(self):
    from curry.interpreter.import_ import _ImportTransaction
    module = curry.compile(SOURCE)
    self.warm(module)
    with _ImportTransaction(curry._interpreter_) as transaction:
      transaction.modules.append(module)
    self.assert_read_errors(module, curry.StaleError,
        'module %s was rolled back; import it again' % module.__name__)

  def test_reset_covers_module_removed_from_registry(self):
    module = curry.compile(SOURCE)
    self.warm(module)
    del curry._interpreter_.modules[module.__name__]
    curry.reset()
    self.assert_read_errors(module, curry.StaleError,
        'module %s was held before curry.reset(); build it again from %s'
        % (module.__name__, module.__name__))

  def test_second_interpreter_uses_its_own_session(self):
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    module = peer.compile(SOURCE)
    self.warm(module)
    constructor = module.Not
    curry.reset()
    self.assertIs(module.Not, constructor)
    getattr(module, '.public_symbols').clear()
    self.assertIs(module.Not, constructor)
    self.warm(module)
    peer.reset()
    self.assert_read_errors(module, curry.StaleError,
        'module %s was held before curry.reset(); build it again from %s'
        % (module.__name__, module.__name__))

  def test_class_table_rebuild_invalidates_classes_and_values(self):
    from curry.objects.classes import build_classes
    module = curry.compile(SOURCE)
    old_class, old_value = module.Not, module.T
    build_classes(curry._interpreter_, module)
    classes = curry.info(module)._classes
    self.assertIs(module.Not, classes['Not'])
    self.assertIsNot(module.Not, old_class)
    self.assertIs(type(module.T), classes['T'])
    self.assertIsNot(type(module.T), type(old_value))

  def test_missing_private_state_keeps_attribute_error(self):
    for field in ('.interp', '.session'):
      for stale in (False, True):
        with self.subTest(field=field, stale=stale):
          module = curry.compile(SOURCE)
          self.warm(module)
          if stale:
            curry.reset()
          saved = vars(module).pop(field)
          try:
            self.assert_read_errors(module, AttributeError, field)
          finally:
            setattr(module, field, saved)

  def test_apostrophized_fallback_and_private_visibility(self):
    from curry.objects import classes
    module = curry.compile("module Fallback480 (f') where\n"
        "f' :: Int\nf' = hidden'\nhidden' :: Int\nhidden' = 1\n")
    self.assertNotIn("f'", vars(module))
    self.assertNotIn("f'", dir(module))
    with patch.object(classes, 'module_symbol', wraps=classes.module_symbol) as lookup:
      self.assertTrue(hasattr(module, "f'"))
      self.assertEqual(lookup.call_count, 1)
      first = getattr(module, "f'")
      self.assertTrue(hasattr(module, "f'"))
      self.assertIsNot(getattr(module, "f'"), first)
      self.assertEqual(lookup.call_count, 1)
    self.assertIn("f'", dir(module))
    self.assertIs(vars(module)["f'"], getattr(module, '.symbols')["f'"])
    self.assertEqual(curry.eval(first).one(), 1)
    with patch.object(classes, 'module_symbol', wraps=classes.module_symbol) as lookup:
      for _ in range(2):
        self.assertTrue(hasattr(module, "hidden'"))
        self.assertEqual(curry.eval(getattr(module, "hidden'")).one(), 1)
        self.assertNotIn("hidden'", vars(module))
        self.assertNotIn("hidden'", dir(module))
      self.assertEqual(lookup.call_count, 1)

  def assert_plain_class_bypasses_entry(self, plain, value):
    # A plain attribute lets these uses finish without any runtime entry.
    self.assertIsInstance(value, plain.C)
    match value:
      case plain.C(): pass
      case _: self.fail('plain class pattern failed')
    match value:
      case plain.C(inner): self.assertIs(inner, value._value_args[0])
      case _: self.fail('plain class pattern with a field failed')

  @cytest.posix_only('uses synchronous POSIX signal delivery')
  def test_signal_read_errors_and_plain_class_counterexample(self):
    from curry.utility.locking import holding
    module = curry.compile(SOURCE)
    self.warm(module)
    plain = types.ModuleType('Plain480')
    plain.C = module.Not
    value = module.Not(module.T)
    received = []
    def handler(signum, frame):
      self.assert_read_errors(module, curry.ReentrancyError, REENTRANCY)
      self.assert_plain_class_bypasses_entry(plain, value)
      with self.assertRaises(curry.ReentrancyError):
        plain.C(value)
      received.append(signum)
    previous = signal.signal(signal.SIGUSR1, handler)
    try:
      with holding():
        signal.raise_signal(signal.SIGUSR1)
    finally:
      signal.signal(signal.SIGUSR1, previous)
    self.assertEqual(received, [signal.SIGUSR1])

  def test_held_stale_class_still_allows_native_type_checks(self):
    module = curry.compile(SOURCE)
    plain = types.ModuleType('Plain480')
    plain.C = module.Not
    value = module.Not(module.T)
    curry.reset()
    self.assert_plain_class_bypasses_entry(plain, value)
    with self.assertRaises(curry.StaleError):
      plain.C(value)

  @cytest.posix_only('requires os.fork and POSIX signals')
  def test_poisoned_fork_read_errors_and_plain_class_counterexample(self):
    code = r'''
import curry, os, signal, traceback, types
from curry.utility import locking, procfork
from unit_issue480 import TestModuleAttributeCost, SOURCE, FORK
curry.reset(interpret='all', jit='off')
case = TestModuleAttributeCost()
modules = [curry.compile(SOURCE) for _ in range(3)]
for module in modules:
  case.warm(module)
plain = types.ModuleType('Plain480')
plain.C = modules[0].Not
value = modules[0].Not(modules[0].T)
setattr(modules[1], '.session', object())
setattr(modules[2], '.retired', True)
@procfork.work
def busy():
  pid = os.fork()
  if pid == 0:
    signal.alarm(30)
    status = 0
    try:
      assert procfork.poisoned()
      # Fork errors precede both stale diagnostics and reentrancy.
      with locking.holding():
        for module in modules:
          case.assert_read_errors(module, curry.ForkError, FORK)
        case.assert_plain_class_bypasses_entry(plain, value)
        with case.assertRaises(curry.ForkError):
          plain.C(value)
    except BaseException:
      traceback.print_exc()
      status = 1
    os._exit(status)
  _, status = os.waitpid(pid, 0)
  assert os.waitstatus_to_exitcode(status) == 0, status
busy()
'''
    result = subprocess.run([sys.executable, '-c', code],
        capture_output=True, text=True, timeout=60)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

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
