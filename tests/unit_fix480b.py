'''Issue #480: qualified constructor patterns do not repeat cache lookups.'''
import cytest # from ./lib; must be first
import curry
import gc, unittest, weakref


SOURCE = '''
data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula
'''


class CountingDict(dict):
  def __init__(self, *args):
    super().__init__(*args)
    self.get_count = 0

  def get(self, *args):
    self.get_count += 1
    return super().get(*args)


def build(module, n):
  return module.T if n <= 1 else module.And(build(module, n // 2), build(module, n - n // 2))


def count_qualified(module, v):
  match v:
    case module.Not(x): return 1 + count_qualified(module, x)
    case module.And(x, y): return 1 + count_qualified(module, x) + count_qualified(module, y)
    case module.Or(x, y): return 1 + count_qualified(module, x) + count_qualified(module, y)
    case _: return 1


def count_bound(v, Not, And, Or):
  match v:
    case Not(x): return 1 + count_bound(x, Not, And, Or)
    case And(x, y): return 1 + count_bound(x, Not, And, Or) + count_bound(y, Not, And, Or)
    case Or(x, y): return 1 + count_bound(x, Not, And, Or) + count_bound(y, Not, And, Or)
    case _: return 1


class TestFix480B(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')

  def compile_formula(self, name='Fix480B'):
    return curry.compile(SOURCE, name=name)

  def test_qualified_match_does_no_cache_lookup_at_two_sizes(self):
    module = self.compile_formula()
    module.Not, module.And, module.Or, module.T
    counts = []
    for leaves in (256, 1024):
      with self.subTest(leaves=leaves):
        value = list(curry.eval(build(module, leaves)))[0]
        counting = CountingDict(getattr(module, '.public_symbols'))
        setattr(module, '.public_symbols', counting)
        qualified = count_qualified(module, value)
        bound = count_bound(value, module.Not, module.And, module.Or)
        self.assertEqual(qualified, 2 * leaves - 1)
        self.assertEqual(qualified, bound)
        self.assertIsInstance(value, module.And)
        self.assertEqual(counting.get_count, 0)
        counts.append(counting.get_count)
    self.assertEqual(counts, [0, 0])

  def test_reset_invalidates_warm_constructor_reads(self):
    module = self.compile_formula('Fix480BReset')
    module.Not
    name = module.__name__
    curry.reset()
    with self.assertRaises(curry.StaleError) as caught:
      module.Not
    self.assertEqual(str(caught.exception),
        'module %s was held before curry.reset(); build it again from %s' % (name, name))

  def test_compilation_again_under_the_same_name_keeps_old_reads_stale(self):
    old = self.compile_formula('Fix480BReplacement')
    constructor = old.Not
    curry.reset()
    new = self.compile_formula('Fix480BReplacement')
    self.assertIsNot(new.Not, constructor)
    with self.assertRaises(curry.StaleError):
      old.Not

  def test_constructor_assignment_overrides_and_delete_restores_the_symbol(self):
    module = self.compile_formula('Fix480BOverride')
    constructor = module.Not
    del module.Not
    self.assertIs(module.Not, constructor)
    module.Not = 42
    self.assertEqual(module.Not, 42)
    del module.Not
    self.assertIs(module.Not, constructor)

  def test_replaced_descriptor_cycle_does_not_retain_module_or_interpreter(self):
    peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    module = peer.compile(SOURCE, modulename='Fix480BLifetime')
    module.Not
    self.assertTrue(vars(type(module))['Not'].warm)
    module_type = type(module)
    module_ref = weakref.ref(module)
    peer_ref = weakref.ref(peer)
    del peer.modules[module.__name__]
    del module, peer
    gc.collect()
    self.assertIsNone(module_ref())
    self.assertIsNone(peer_ref())
    self.assertIn('Not', vars(module_type))


if __name__ == '__main__':
  unittest.main()
