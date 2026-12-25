'''FIXNUL: bounded term inspection and NUL-literal regressions.'''
import cytest # from ./lib; must be first
import os
import tempfile
import curry
from curry.backends.cxx import curryrtbindings as rt, llvmjit

native = rt._curryrtbindings

SOURCE = '''
import System.IO.Unsafe
import Control.SetFunctions
f :: Int -> Bool
f n = isGround $!! replicate n True
lazy :: Int -> Bool
lazy n = isGround (replicate n True)
shortCircuit :: Ordering
shortCircuit = compareAnyTerm [False, error "late"] [True, error "late"]
leftError :: Ordering
leftError = compareAnyTerm (error "left" :: Bool) (error "right" :: Bool)
failedCompare :: Ordering
failedCompare = compareAnyTerm [True,failed] [True,error "late"]
inspect :: [Bool] -> Bool
inspect = isGround
cmp :: [Bool] -> [Bool] -> Ordering
cmp = compareAnyTerm
cmpInts :: [Int] -> [Int] -> Ordering
cmpInts = compareAnyTerm
shown :: [Bool] -> String
shown = showAnyTerm
expression :: [Bool] -> String
expression = showAnyExpression
reader :: String -> [(Int,String)]
reader = readsAnyUnqualifiedTerm ["Prelude"]
readerB :: [String] -> String -> [([Bool],String)]
readerB = readsAnyUnqualifiedTerm
inc :: Int -> Int
inc x = x + 1
cmpFunctions :: [Int -> Int] -> [Int -> Int] -> Ordering
cmpFunctions = compareAnyTerm
spawn :: [Bool] -> [Bool]
spawn xs = spawnConstraint (x == 7) xs where x free
data Tree = Leaf Bool | Fork Tree Tree
inspectTree :: Tree -> Bool
inspectTree = isGround
cmpTree :: Tree -> Tree -> Ordering
cmpTree = compareAnyTerm
guardedCmp :: Tree -> Tree -> [Ordering]
guardedCmp x y = sortValues (set2 cmpTree x y)
cmpTrees :: [Tree] -> [Tree] -> Ordering
cmpTrees = compareAnyTerm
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
      self.assertLessEqual(work['seen_peak'], 2 * n + 4)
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
        self.assertLessEqual(work['seen_peak'], 2 * depth + 6)
        counts.append(work)
        print('dag', depth, expected, work, flush=True)
      all_counts.append(counts)
    for small, large in zip(*all_counts):
      self.assert_linear(small, large)

  def test_shared_free_dag_work(self):
    # The review's public-API shape: two separately built tuple DAGs with
    # one free leaf. Measure only evaluation, not typed construction.
    curry.reset(interpret='all', jit='off')
    prelude = curry.import_('Prelude')
    unsafe = curry.import_('System.IO.Unsafe')
    counts = []
    for depth in (8, 12):
      x = curry.free(type='Bool')
      a = b = x
      for _ in range(depth):
        a = prelude['(,)'](a, a)
        b = prelude['(,)'](b, b)
      goal = unsafe.compareAnyTerm(a, b)
      before = rt.gc_collections()
      value, work = self.measure_goal(goal)
      collected = rt.gc_collections() > before
      print('free dag', depth, curry.show(value), work, flush=True)
      self.assertEqual(curry.show(value), 'EQ')
      counts.append((depth, work, collected))
    for depth, work, collected in counts:
      with self.subTest(depth=depth):
        # The public free marker has one lazy allocator. Its first demand
        # invalidates an epoch, so allow two linear traversals of the DAG.
        self.assertLessEqual(work['nodes'], 4 * depth + 1)
        self.assertLessEqual(work['class_items'], 16 * depth)
        self.assertLessEqual(work['seen_peak'], 2 * depth + 1)
        self.assertLessEqual(work['path_items'], 16 * depth)
        # Each comparison enters one root without following an edge.
        # Stress always interrupts at the allocator; an ordinary threshold
        # collection can do the same. Only a retry grows a second stack.
        attempts = work['nodes'] - work['edges']
        self.assertIn(attempts, (1, 2))
        if cytest.GC_STRESS:
          self.assertEqual(attempts, 2)
        if attempts == 2:
          self.assertTrue(collected)
          # Each stack pushes depth frames and relocates at most 2*depth
          # + 1 at these sizes with either 1.5x or 2x vector growth.
          self.assertLessEqual(work['frame_items'], 6 * depth + 2)
        else:
          # Two descents share the same stack capacity.
          self.assertLessEqual(work['frame_items'], 4 * depth)
    self.assert_linear(counts[0][1], counts[1][1])

  def test_differently_shared_free_dags(self):
    counts = []
    for depth in (6, 7):
      leaf = self.module.Leaf(curry.free(type='Bool'))
      left = []
      for _ in range(2 ** depth):
        node = leaf
        for _ in range(depth):
          node = self.module.Fork(node, node)
        left.append(node)
      while len(left) > 1:
        left = [self.module.Fork(a, b) for a, b in zip(left[::2], left[1::2])]
      right = [leaf] * (2 ** depth)
      while len(right) > 1:
        right = [self.module.Fork(a, b) for a, b in zip(right[::2], right[1::2])]
      right = right[0]
      for _ in range(depth):
        right = self.module.Fork(right, right)
      distinct = (depth + 2) * 2 ** depth + depth
      for guarded in (False, True):
        compare = self.module.guardedCmp if guarded else self.module.cmpTree
        value, work = self.measure_goal(compare(left[0], right))
        actual = [curry.show(v) for v in value] if guarded else curry.show(value)
        print('crossed free dag', depth, guarded, distinct, actual, work, flush=True)
        self.assertEqual(actual, ['EQ'] if guarded else 'EQ')
        counts.append((distinct, work))
    for distinct, work in counts:
      with self.subTest(distinct=distinct, nodes=work['nodes']):
        self.assertLessEqual(work['nodes'], 4 * distinct)
        self.assertLessEqual(work['seen_peak'], 2 * distinct)
        self.assertLessEqual(work['class_items'], 8 * distinct)
    self.assertLessEqual(counts[2][1]['nodes'], 3 * counts[0][1]['nodes'])

  def test_differently_shared_dags(self):
    counts = []
    for depth in (6, 7):
      leaf = self.module.Leaf(True)
      left = []
      for _ in range(2 ** depth):
        node = leaf
        for _ in range(depth):
          node = self.module.Fork(node, node)
        left.append(node)
      while len(left) > 1:
        left = [self.module.Fork(a, b) for a, b in zip(left[::2], left[1::2])]
      right = [leaf] * (2 ** depth)
      while len(right) > 1:
        right = [self.module.Fork(a, b) for a, b in zip(right[::2], right[1::2])]
      right = right[0]
      for _ in range(depth):
        right = self.module.Fork(right, right)
      distinct = (depth + 2) * 2 ** depth + depth - 1
      value, work = self.measure_goal(self.module.cmpTree(left[0], right))
      print('crossed dag', depth, distinct, curry.show(value), work, flush=True)
      self.assertEqual(curry.show(value), 'EQ')
      counts.append((distinct, work))
      guarded, guarded_work = self.measure_goal(self.module.guardedCmp(left[0], right))
      print('guarded crossed dag', depth, guarded_work, flush=True)
      self.assertEqual([curry.show(v) for v in guarded], ['EQ'])
      counts.append((distinct, guarded_work))
    for distinct, work in counts:
      self.assertLessEqual(work['nodes'], 4 * distinct)
      self.assertLessEqual(work['seen_peak'], 2 * distinct)
      self.assertLessEqual(work['class_items'], 8 * distinct)
    self.assertLessEqual(counts[2][1]['nodes'], 3 * counts[0][1]['nodes'])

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

  def test_integer_class_work(self):
    counts = []
    for n in (128, 256):
      values = [10 ** 80 + i for i in range(n)]
      value, work = self.measure_goal(self.module.cmpInts(values, values))
      self.assertEqual(curry.show(value), 'EQ')
      self.assertEqual(work['integer_hashes'], n)
      self.assertLessEqual(work['nodes'], 2 * n + 1)
      self.assertLessEqual(work['class_items'], 8 * n + 8)
      self.assertLessEqual(work['seen_peak'], 4 * n + 4)
      counts.append(work)
      print('integer classes', n, work, flush=True)
    self.assert_linear(*counts)

  def test_descriptor_and_constructor_lookup_work(self):
    for n in (128, 256):
      goal = self.module.cmpFunctions([self.module.inc] * n, [self.module.inc] * n)
      value, work = self.measure_goal(goal)
      self.assertEqual(curry.show(value), 'EQ')
      self.assertLessEqual(work['name_lookups'], 8)
      print('descriptor lookups', n, work['name_lookups'], flush=True)
      goal = self.module.readerB(['Absent'] * n + ['Prelude'],
                                '[' + ','.join(['True'] * n) + ']')
      value, work = self.measure_goal(goal)
      self.assertEqual(value, [([True] * n, '')])
      self.assertEqual(work['constructor_lookups'], n + 1)
      print('constructor lookups', n, work['constructor_lookups'], flush=True)

  def test_free_failure_choice_guards_and_errors(self):
    self.assertEqual(curry.show(curry.eval(self.module.shortCircuit).one()), 'LT')
    self.assertEqual(list(curry.eval(self.module.failedCompare)), [])
    with self.assertRaisesRegex(curry.EvaluationError, 'left'):
      curry.eval(self.module.leftError).one()
    self.assertIs(curry.eval(self.module.freeList).one(), False)
    self.assertEqual(list(curry.eval(self.module.failedList)), [])
    self.assertEqual(list(curry.eval(self.module.choiceList)), [True, True])
    self.assertEqual(curry.eval(self.module.guarded).one(), [True, True])
    with self.assertRaises(curry.SuspensionError) as caught:
      curry.eval(self.module.readFree).one()
    self.assertEqual(str(caught.exception), 'Evaluation suspended: readFree')

  def test_comparison_mutation_and_callback_reentry(self):
    left, right = self.module.Leaf(True), self.module.Leaf(True)
    self.assertEqual(curry.show(curry.eval(self.module.cmpTree(left, right)).one()), 'EQ')
    left._node.set_successor(0, curry.term(False)._node)
    self.assertEqual(curry.show(curry.eval(self.module.cmpTree(left, right)).one()), 'LT')
    left._node.set_successor(0, curry.term(True)._node)
    calls = []
    def callback():
      calls.append(1)
      self.assertEqual(curry.show(curry.eval(self.module.cmp([True], [True])).one()), 'EQ')
      left._node.set_successor(0, curry.term(False)._node)
      return True
    rt.register_primitive('FixnulCallback.change', 0, callback)
    callback_module = curry.compile('module FixnulCallback where\n'
                                    'change :: Bool\nchange external\n')
    # Lend these nodes directly: ordinary Term evaluation copies its input,
    # which would isolate the callback's mutation from the comparison.
    raw = cytest.raw
    goal = raw.expr(self.module.cmpTrees,
        [left._node, raw.expr(self.module.Leaf, callback_module.change), left._node],
        [right._node, raw.expr(self.module.Leaf, True), right._node])
    self.assertEqual(curry.show(next(raw.values(goal))), 'LT')
    self.assertEqual(calls, [1])

  def test_free_comparison_identity_and_invalidation(self):
    x, y = curry.free(type='Bool'), curry.free(type='Bool')
    left, right = self.module.Leaf(x), self.module.Leaf(y)
    # Equal prefixes classify both leaves; their classes must remain distinct.
    for a, b in ((left, right), (right, left)):
      goal = self.module.cmpTrees([left, right, a], [left, right, b])
      self.assertNotEqual(curry.show(curry.eval(goal).one()), 'EQ')
    alias = curry.parse('if x =:= y then compareAnyTerm '
                        '[Just x,Just y,Just x] [Just y,Just x,Just y] '
                        'else failed where x,y free',
                        imports=['System.IO.Unsafe'])
    self.assertEqual(curry.show(curry.eval(alias).one()), 'EQ')

    calls = []
    def callback():
      calls.append(1)
      left._node.set_successor(0, y._node)
      return True
    rt.register_primitive('FixnulFreeCallback.change', 0, callback)
    module = curry.compile('module FixnulFreeCallback where\n'
                           'change :: Bool\nchange external\n')
    peer = self.module.Leaf(x)
    raw = cytest.raw
    # Compare one repeated free-containing pair before and after a callback.
    # Borrow the nodes so evaluation's input copy does not hide the mutation.
    goal = raw.expr(self.module.cmpTrees,
        [left._node, raw.expr(self.module.Leaf, module.change), left._node],
        [peer._node, raw.expr(self.module.Leaf, True), peer._node])
    self.assertNotEqual(curry.show(next(raw.values(goal))), 'EQ')
    self.assertEqual(calls, [1])

  def test_lazy_normalization_probe(self):
    # Include the actual Scan::push path steps, not just DFS edge counts.
    import time
    counts = []
    for n in (8192, 16384):
      goal = self.module.lazy(n)
      before = curry.stats()['steps']
      start = time.perf_counter()
      value, work = self.measure_goal(goal)
      elapsed = time.perf_counter() - start
      self.assertIs(value, True)
      self.assertEqual(work['edges'], 2 * n)
      self.assertGreaterEqual(work['scan_steps'], n)
      self.assertLessEqual(work['scan_steps'], 16 * n + 16)
      counts.append(work['scan_steps'])
      print('lazy normalization', n, value, 'steps', curry.stats()['steps'] - before,
            'scan steps', work['scan_steps'], 'seconds', round(elapsed, 6), flush=True)
    self.assertLessEqual(counts[1], 2 * counts[0] + 16)

  def test_guard_prefix_and_normalization_suffix(self):
    # Indexing prepends a guard and hnf may append another. Both must be
    # undone in reverse order before a sibling inherits the parent guards.
    counts = []
    for depth in (16, 32):
      value, work = self.measured(lambda: native._test_inspection_guards(depth))
      self.assertTrue(value)
      counts.append(work['guard_items'])
      print('guard restore', depth, work['guard_items'], flush=True)
    for depth, work in zip((16, 32), counts):
      self.assertLessEqual(work, 12 * depth + 8)
    self.assertLessEqual(counts[1], 2 * counts[0] + 8)


class TestNulLiteral(cytest.TestCase):
  def check_literals(self, mode):
    if mode == 'llvm' and not llvmjit.available():
      self.skipTest('LLVM is unavailable')
    flags = dict(interpret='all', jit='off')
    if mode == 'aot':
      flags['interpret'] = 'off'
    elif mode in ('llvm', 'cxx'):
      flags.update(jit='eager', jit_backend=mode)
      if mode == 'cxx':
        # A fresh source has no AOT object; use the installed dependency
        # objects so eager C++ adoption can bind their exact generation.
        flags['interpret'] = 'new'
    curry.reset(**flags)
    literals = [r'"\0x"', r'"x\0y"', r'"x\0"', r'"\128512\0\128640"']
    expected = ['\0x', 'x\0y', 'x\0', '\U0001f600\0\U0001f680']
    for n in (128, 256):
      literals.append('"' + 'a' * n + r'\0\128640' + '"')
      expected.append('a' * n + '\0\U0001f680')
    source = '\n'.join('s%d :: String\ns%d = %s\nn%d :: Int\nn%d = length s%d' %
                       (i, i, text, i, i, i) for i, text in enumerate(literals))
    name = 'FixnulLiteral' + mode
    directory = self.enterContext(
        tempfile.TemporaryDirectory(ignore_cleanup_errors=os.name == 'nt'))
    filename = os.path.join(directory, name + '.curry')
    with open(filename, 'w', encoding='ascii') as stream:
      stream.write('module ' + name + ' where\n' + source)
    module = curry.import_(filename)
    actual = []
    allocations = []
    for i, text in enumerate(literals):
      goal = module['s%d' % i]
      before = rt.gc_allocation_count()
      value = curry.eval(goal).one()
      allocated = rt.gc_allocation_count() - before
      self.assertEqual(rt.icurry_is_interpreted(goal.info), mode == 'interpreter', mode)
      if i >= 4:
        allocations.append(allocated)
        self.assertLessEqual(allocated, 4 * len(expected[i]) + 32)
      actual.append((value,
                     curry.eval(module['n%d' % i]).one(),
                     curry.eval(curry.parse(text)).one(),
                     curry.eval(curry.term(expected[i])).one()))
    print('NUL', mode, repr(actual[:4]), 'allocations', allocations, flush=True)
    self.assertLessEqual(allocations[1], 2 * allocations[0] + 16)
    self.assertEqual(actual, [(s, len(s), s, s) for s in expected])

  def test_nul_lowering_work(self):
    from curry import icurry
    from curry.backends.cxx import bytecode
    class Resolver:
      def symbol(self, name):
        return name
    counts = []
    for n in (128, 256):
      text = 'a' * n + '\0\U0001f680'
      fn = icurry.IFunction('FixnulWork.f', 0, body=icurry.IBody(
          icurry.IBlock([], [], icurry.IReturn(icurry.IString(text)))))
      code = bytecode.compile_function(fn, Resolver())
      ops = [line.split()[1] for line in code.disassemble()]
      self.assertEqual(ops.count('PUSH_CONST'), len(text))
      self.assertEqual(ops.count('MAKE'), len(text) + 1)
      self.assertEqual(ops[-1], 'RET_REF')
      self.assertNotIn('MAKE_STRING', ops)
      self.assertNotIn('RET_STRING', ops)
      counts.append(len(ops))
      print('NUL lowering', n, len(ops), code.nstack, flush=True)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_interpreter(self):
    self.check_literals('interpreter')

  def test_aot(self):
    self.check_literals('aot')

  def test_jit_cxx(self):
    self.check_literals('cxx')

  def test_jit_llvm(self):
    self.check_literals('llvm')
