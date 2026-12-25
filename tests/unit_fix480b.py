'''Issue #480: qualified constructor patterns do not repeat cache lookups.'''
import cytest # from ./lib; must be first
import curry
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import gc, sys, tempfile, threading, unittest, weakref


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

  def test_invalidation_between_materialization_and_publication(self):
    read = curry.objects._read_module_symbol
    for retire in (False, True):
      with self.subTest(retire=retire):
        module = self.compile_formula('Fix480CPublish')
        def interrupt(owner, info):
          public = read(owner, info)
          if owner is module:
            if retire:
              setattr(owner, '.retired', True)
            else:
              curry.reset()
          return public
        with patch.object(curry.objects, '_read_module_symbol', interrupt):
          first = module.And
        self.assertFalse(vars(type(module))['And'].warm)
        with self.assertRaises(curry.StaleError):
          module.And
        self.assertIsNotNone(first)

  def test_reset_racing_first_reads(self):
    names = ['C%d' % i for i in range(60)]
    source = 'data Many = ' + ' | '.join(name + ' Int' for name in names)
    def reset(start):
      start.wait()
      curry.reset()
    with ThreadPoolExecutor(max_workers=1) as pool:
      for trial in range(10):
        module = curry.compile(source, name='Fix480CRace')
        start = threading.Barrier(2)
        done = pool.submit(reset, start)
        start.wait()
        for name in names:
          try:
            getattr(module, name)
          except curry.StaleError:
            break
        done.result()
        for name in names:
          with self.assertRaises(curry.StaleError, msg=(trial, name)):
            getattr(module, name)

  def test_published_submodule_overrides_constructor(self):
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      (root / 'Shape').mkdir()
      (root / 'Shape.curry').write_text(
          'module Shape where\ndata Shape = Circle Int | Square Int\n', encoding='ascii')
      (root / 'Shape' / 'Circle.curry').write_text(
          'module Shape.Circle where\nradius :: Int\nradius = 1\n', encoding='ascii')
      shape = curry.import_('Shape', path=[directory])
      shape.Circle
      sub = curry.import_('Shape.Circle', path=[directory])
      self.assertIs(shape.Circle, sub)

  def test_dict_override_and_pop_on_cold_and_warm_reads(self):
    module = self.compile_formula('Fix480CDict')
    info = vars(module)['Not']
    for warm in (False, True):
      with self.subTest(warm=warm):
        self.assertEqual(vars(type(module))['Not'].warm, warm)
        vars(module)['Not'] = 99
        self.assertEqual(module.Not, 99)
        vars(module).pop('Not')
        constructor = module.Not
        self.assertIs(vars(module)['Not'], info)
        self.assertIs(module.Not, constructor)
        self.assertIs(vars(module).pop('Not'), info)
        self.assertIs(module.Not, constructor)
        self.assertIs(vars(module)['Not'], info)

  def test_descriptor_work_at_two_sizes(self):
    def count(frame, event, arg):
      if event == 'call' and frame.f_globals is vars(curry.objects):
        calls[frame.f_code.co_name] += 1
    for n in (16, 128):
      module = curry.compile(SOURCE + 'f :: Int -> Int\nf x = x\n', name='Fix480CWork%d' % n)
      module.T, module.f
      info = vars(module)['And']
      calls = Counter()
      previous = sys.getprofile()
      try:
        sys.setprofile(count)
        for _ in range(n):
          module.T, module.f, module.And
          vars(module)['And'] = 99
          self.assertEqual(module.And, 99)
          vars(module)['And'] = info
      finally:
        sys.setprofile(previous)
      self.assertEqual(calls['_read_symbol_descriptor'], 2 * n + 1)
      self.assertEqual(calls['_make_symbol_descriptor'], 1)
      self.assertEqual(calls['_copy_module_value'], 2 * n)
      self.assertEqual(calls['_read_cached_module_symbol'], 0)

  def test_facade_error_names_and_uninitialized_descriptor(self):
    module = self.compile_formula('Fix480CErrors')
    with self.assertRaisesRegex(AttributeError, "'CurryModule' object has no attribute"):
      del module.missing
    cls = type(vars(type(module))['Not'])
    descriptor = cls.__new__(cls)
    with self.assertRaises(TypeError):
      descriptor.__get__(module)
    with self.assertRaises(TypeError):
      descriptor.__set__(module, 1)
    with self.assertRaises(TypeError):
      descriptor.__delete__(module)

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
