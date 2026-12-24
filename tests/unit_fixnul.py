'''FIXNUL: bounded term inspection and the blocked NUL-literal regression.'''
import cytest # from ./lib; must be first
import unittest
import curry
from curry.backends.cxx import curryrtbindings as rt, llvmjit

native = rt._curryrtbindings

SOURCE = '''
import System.IO.Unsafe
import Control.SetFunctions
f :: Int -> Bool
f n = isGround $!! replicate n True
inspect :: [Bool] -> Bool
inspect = isGround
cmp :: [Bool] -> [Bool] -> Ordering
cmp = compareAnyTerm
shown :: [Bool] -> String
shown = showAnyTerm
expression :: [Bool] -> String
expression = showAnyExpression
reader :: String -> [(Int,String)]
reader = readsAnyUnqualifiedTerm ["Prelude"]
spawn :: [Bool] -> [Bool]
spawn xs = spawnConstraint (x == 7) xs where x free
data Tree = Leaf Bool | Fork Tree Tree
inspectTree :: Tree -> Bool
inspectTree = isGround
cmpTree :: Tree -> Tree -> Ordering
cmpTree = compareAnyTerm
freeList :: Bool
freeList = isGround [True,x,True] where x free
failedList :: Bool
failedList = isGround [True,failed,True]
choiceList :: Bool
choiceList = isGround [True,True ? False,True]
guarded :: [Bool]
guarded = sortValues (set0 (isGround [True,True ? False,True]))
readFree :: [(Int,String)]
readFree = readsAnyUnqualifiedTerm ["Prelude"] x where x free
'''


class TestInspection(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='new', jit='off')
    self.module = curry.compile(SOURCE, name='FixnulInspection')

  def measured(self, action):
    native._inspect_work(True)
    try:
      value = action()
    finally:
      work = native._inspect_work(False)
    return value, work

  def measure_goal(self, goal):
    return self.measured(lambda: curry.eval(goal).one())

  def assert_linear(self, small, large, allowance=32):
    for key in small:
      # std::vector grows by different factors across standard libraries.
      # Crossing an extra capacity boundary need not exactly double; the
      # absolute bounds below also pin storage and relocation work to n.
      factor = 3 if key in ('frame_items', 'frames_peak') else 2
      self.assertLessEqual(large[key], factor * small[key] + allowance, key)

  def test_ground_list_work(self):
    counts = []
    for n in (8192, 16384, 32768, 65536):
      goal = self.module.f(n)
      steps = curry.stats()['steps']
      value, work = self.measure_goal(goal)
      self.assertIs(value, True)
      self.assertEqual(work['nodes'], 2 * n + 1)
      self.assertEqual(work['edges'], 2 * n)
      self.assertLessEqual(work['path_items'], 4 * n)
      self.assertEqual(work['guard_items'], 0)
      self.assertLessEqual(work['frame_items'], 5 * n + 8)
      self.assertLessEqual(work['path_peak'], 2 * n)
      self.assertLessEqual(work['frames_peak'], 2 * n)
      self.assertEqual(work['seen_peak'], n + 2)
      counts.append(work)
      print('inspect', n, value, work, 'steps', curry.stats()['steps'] - steps,
            'peak_rss', curry.stats()['peak_rss'], flush=True)
    for small, large in zip(counts, counts[1:]):
      self.assert_linear(small, large)

  def test_comparison_work(self):
    counts = []
    for n in (8192, 16384):
      goal = self.module.cmp([True] * n, [True] * n)
      steps = curry.stats()['steps']
      value, work = self.measure_goal(goal)
      self.assertEqual(curry.show(value), 'EQ')
      self.assertEqual(work['nodes'], 2 * n + 1)
      self.assertLessEqual(work['path_items'], 8 * n)
      self.assertLessEqual(work['path_peak'], 4 * n)
      self.assertLessEqual(work['frames_peak'], 2 * n)
      self.assertLessEqual(work['seen_peak'], n + 2)
      counts.append(work)
      print('compare', n, curry.show(value), work,
            'steps', curry.stats()['steps'] - steps,
            'peak_rss', curry.stats()['peak_rss'], flush=True)
    self.assert_linear(*counts)
    # Differences in either direction must retain lexicographic ordering.
    for left, right, expected in (([True] * 256, [True] * 255 + [False], 'GT'),
                                  ([True] * 255 + [False], [True] * 256, 'LT'),
                                  # The unsafe comparator orders constructor
                                  # tags: [] follows (:), unlike Ord [a].
                                  ([True], [True, False], 'GT')):
      self.assertEqual(curry.show(curry.eval(self.module.cmp(left, right)).one()), expected)

  def test_shared_dag_work(self):
    all_counts = []
    for depth in (16, 32):
      a, b = self.module.Leaf(True), self.module.Leaf(True)
      for _ in range(depth):
        a, b = self.module.Fork(a, a), self.module.Fork(b, b)
      counts = []
      for goal, expected in ((self.module.inspectTree(a), 'True'),
                              (self.module.cmpTree(a, b), 'EQ')):
        value, work = self.measure_goal(goal)
        self.assertEqual(curry.show(value), expected)
        self.assertLessEqual(work['nodes'], 2 * depth + 4)
        self.assertLessEqual(work['path_items'], 8 * depth + 32)
        self.assertLessEqual(work['seen_peak'], depth + 3)
        counts.append(work)
        print('dag', depth, expected, work, flush=True)
      all_counts.append(counts)
    for small, large in zip(*all_counts):
      self.assert_linear(small, large)

  def test_other_inspection_callers(self):
    counts = []
    for n in (128, 256):
      row = []
      for goal, expected in (
          (self.module.shown([True] * n), '[' + ', '.join(['True'] * n) + ']'),
          (self.module.expression([True] * n), '[' + ', '.join(['True'] * n) + ']'),
          (self.module.reader('1' + ' ' * n), [(1, ' ' * n)])):
        value, work = self.measure_goal(goal)
        self.assertEqual(value, expected)
        self.assertGreater(work['nodes'], n)
        self.assertLessEqual(work['path_items'], 8 * n + 64)
        row.append(work)
      goal = self.module.spawn([True] * n)
      def suspended():
        with self.assertRaises(curry.SuspensionError):
          list(curry.eval(goal))
      _, work = self.measured(suspended)
      self.assertGreater(work['nodes'], n)
      self.assertLessEqual(work['path_items'], 8 * n + 64)
      row.append(work)
      counts.append(row)
      print('other callers', n, row, flush=True)
    for small, large in zip(*counts):
      self.assert_linear(small, large, allowance=64)

  def test_free_failure_choice_guards_and_errors(self):
    self.assertIs(curry.eval(self.module.freeList).one(), False)
    self.assertEqual(list(curry.eval(self.module.failedList)), [])
    self.assertEqual(list(curry.eval(self.module.choiceList)), [True, True])
    self.assertEqual(curry.eval(self.module.guarded).one(), [True, True])
    with self.assertRaises(curry.SuspensionError) as caught:
      curry.eval(self.module.readFree).one()
    self.assertEqual(str(caught.exception), 'Evaluation suspended: readFree')

  def test_guard_prefix_and_normalization_suffix(self):
    # Indexing prepends a guard and hnf may append another. Both must be
    # undone in reverse order before a sibling inherits the parent guards.
    counts = []
    for depth in (16, 32):
      value, work = self.measured(lambda: native._test_inspection_guards(depth))
      self.assertTrue(value)
      self.assertEqual(work['guard_items'], 2 * depth * depth + depth)
      counts.append(work['guard_items'])
      print('guard restore', depth, work['guard_items'], flush=True)
    self.assertLessEqual(counts[1], 4 * counts[0])


class TestBlockedNulLiteral(cytest.TestCase):
  # #484 needs a length field. biStringNode has no spare word; the task
  # forbids increasing its size. Keep the wrong-value cases visible.
  def check_literals(self, mode):
    if mode == 'llvm' and not llvmjit.available():
      self.skipTest('LLVM is unavailable')
    flags = dict(interpret='all', jit='off')
    if mode == 'aot':
      flags['interpret'] = 'off'
    elif mode in ('llvm', 'cxx'):
      flags.update(jit='eager', jit_backend=mode)
    curry.reset(**flags)
    literals = [r'"\0x"', r'"x\0y"', r'"x\0"', r'"\128512\0\128640"']
    expected = ['\0x', 'x\0y', 'x\0', '\U0001f600\0\U0001f680']
    source = '\n'.join('s%d :: String\ns%d = %s\nn%d :: Int\nn%d = length s%d' %
                       (i, i, text, i, i, i) for i, text in enumerate(literals))
    module = curry.compile(source, name='FixnulLiteral' + mode)
    actual = []
    for i, text in enumerate(literals):
      actual.append((curry.eval(module['s%d' % i]).one(),
                     curry.eval(module['n%d' % i]).one(),
                     curry.eval(curry.parse(text)).one(),
                     curry.eval(curry.term(expected[i])).one()))
    print('NUL', mode, repr(actual), flush=True)
    self.assertEqual(actual, [(s, len(s), s, s) for s in expected])

  @unittest.expectedFailure
  def test_interpreter(self):
    self.check_literals('interpreter')

  @unittest.expectedFailure
  def test_aot(self):
    self.check_literals('aot')

  @unittest.expectedFailure
  def test_jit_cxx(self):
    self.check_literals('cxx')

  @unittest.expectedFailure
  def test_jit_llvm(self):
    self.check_literals('llvm')
