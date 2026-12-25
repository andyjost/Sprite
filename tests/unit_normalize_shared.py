'''Clean acyclic sharing is normalized once per invocation.'''
import cytest
import curry
import time
import unittest

SOURCE = '''
data T = L | L2 | B T T | U T
tree :: Int -> T
tree n = if n == 0 then L else let t = tree (n-1) in B t t
f :: Int -> Int
f n = const 1 $!! tree n
g :: Int -> Int
g n = const 1 $## tree n
pairChoice :: (Int, Int)
pairChoice = let x = 0 ? 1 in (x, x)
sharedChoice :: T
sharedChoice = let t = B (L ? L2) L in B t t
freeShared :: T
freeShared = let t = B x L in B t t where x free
failedShared :: T
failedShared = let t = B failed L in B t t
functionShared :: T
functionShared = let t = B (id L) L in B t t
cycleFail :: Int
cycleFail = let t = B failed t in const 1 $!! t
cycleChoice :: Int
cycleChoice = let t = B (failed ? failed) t in const 1 $!! t
'''

class TestNormalizeShared(cytest.TestCase):
  def test_linear_visits(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    measured = []
    for name in ('f', 'g'):
      for depth in (14, 18, 22):
        goal = getattr(m, name)(depth)
        before = curry.stats()
        visits = cytest.raw.interp()._its.normalization_visits
        start = time.perf_counter()
        value = curry.eval(goal).one()
        elapsed = time.perf_counter() - start
        after = curry.stats()
        self.assertEqual(value, 1)
        count = cytest.raw.interp()._its.normalization_visits - visits
        measured.append((name, depth, count))
        self.assertEqual(after['steps'] - before['steps'], 3 * depth + 5)
        print('MEASURE', name, depth,
              count,
              after['steps'] - before['steps'], '%.6f' % elapsed, flush=True)

    for name, depth, count in measured:
      with self.subTest(operation=name, depth=depth):
        if cytest.GC_STRESS:
          # Each of three rewrites per level interrupts applynormal_step.
          # It pops its scan and re-enters procN from the argument root:
          # one visit per already built B per invocation, not per path.
          self.assertEqual(count, 3 * depth * (depth + 1) // 2 + 3)
        else:
          self.assertLessEqual(count, 2 * depth + 4)

  def test_result_and_repeat(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    for depth in (14, 22):
      tree = cytest.raw.expr(m.L)
      for _ in range(depth):
        tree = cytest.raw.expr(m.B, tree, tree)
      for repeat in range(2):
        visits = cytest.raw.interp()._its.normalization_visits
        before = curry.stats()['steps']
        result, = cytest.raw.values(tree)
        count = cytest.raw.interp()._its.normalization_visits - visits
        self.assertEqual(curry.stats()['steps'], before)
        self.assertEqual(count, depth + 2)
        print('RESULT', depth, repeat, count, flush=True)
        # Keep the same input graph for the second normalization.

  def test_shared_ground_list(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    prelude = curry.import_('Prelude')
    for size in (32, 64):
      shared = cytest.raw.expr(list(range(size)))
      tree = shared
      for _ in range(size):
        tree = cytest.raw.expr(prelude['(,)'], tree, shared)
      visits = cytest.raw.interp()._its.normalization_visits
      value, = cytest.raw.values(tree)
      count = cytest.raw.interp()._its.normalization_visits - visits
      self.assertLessEqual(count, 3 * size + 1)
      print('LIST', size, count, flush=True)

  def test_unary_prefix_before_sharing(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    for size in (100, 200):
      value = cytest.raw.expr(m.L)
      for _ in range(size):
        value = cytest.raw.expr(m.B, value, value)
      for _ in range(size):
        value = cytest.raw.expr(m.U, value)
      before = cytest.raw.interp()._its.normalization_visits
      result, = cytest.raw.values(value)
      count = cytest.raw.interp()._its.normalization_visits - before
      self.assertEqual(count, 2 * size + 2)
      print('PREFIX', size, count, flush=True)

  def test_resumed_unary_shared_subgraph(self):
    curry.reset(interpret='all', jit='off', rotation='steps:1')
    m = curry.compile(SOURCE, name='NormalizeShared')
    p = curry.import_('Prelude')
    for size in (32, 64):
      shared = cytest.raw.expr(m.L)
      for _ in range(size):
        shared = cytest.raw.expr(m.U, shared)
      # The id rewrite interrupts procN below already-entered branching
      # ancestors. On resume the unary subtree must be memoized before
      # those ancestors visit it again through their right-hand fields.
      value = cytest.raw.expr(p.id, shared)
      for _ in range(size):
        value = cytest.raw.expr(m.B, value, shared)
      before = cytest.raw.interp()._its.normalization_visits
      steps = curry.stats()['steps']
      result, = cytest.raw.values(value)
      count = cytest.raw.interp()._its.normalization_visits - before
      self.assertLessEqual(count, 3 * size + 3)
      self.assertEqual(curry.stats()['steps'] - steps, 1)
      print('RESUMED', size, count, flush=True)

  def test_unshared_list_work(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    p = curry.import_('Prelude')
    for size in (1000, 2000):
      value = cytest.raw.expr(list(range(size)))
      goal = cytest.raw.expr(p['$!!'], cytest.raw.expr(p['const'], 1), value)
      state = cytest.raw.interp()._its
      visits = state.normalization_visits
      reads = state.normalization_forward_reads
      steps = curry.stats()['steps']
      result, = cytest.raw.values(goal)
      self.assertEqual(str(result), '1')
      self.assertEqual(curry.stats()['steps'] - steps, 3)
      self.assertEqual(state.normalization_visits - visits, 2 * size + 2)
      self.assertLessEqual(state.normalization_forward_reads - reads, 8)
      print('UNSHARED', size, state.normalization_visits - visits,
            state.normalization_forward_reads - reads, flush=True)

  def test_shared_forward_chain(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    p = curry.import_('Prelude')
    for size in (2000, 4000):
      leaf = cytest.raw.expr(m.L)
      chain = leaf
      for _ in range(size):
        chain = cytest.raw.expr(cytest.raw.fwd(chain))
      spine = leaf
      for _ in range(size):
        spine = cytest.raw.expr(m.B, spine, chain)
      goal = cytest.raw.expr(p['$!!'], cytest.raw.expr(p['const'], 1), spine)
      state = cytest.raw.interp()._its
      before = state.normalization_forward_reads
      visits = state.normalization_visits
      steps = curry.stats()['steps']
      result, = cytest.raw.values(goal)
      reads = state.normalization_forward_reads - before
      self.assertEqual(str(result), '1')
      self.assertEqual(curry.stats()['steps'] - steps, 3)
      # The whole-cell probe and ordinary descent both read links. Count
      # both passes of compression; no elapsed-time assertion is needed.
      self.assertGreaterEqual(reads, size)
      self.assertLessEqual(reads, 6 * size + 8)
      self.assertLessEqual(state.normalization_visits - visits, 2 * size + 3)
      print('FORWARD', size, reads, state.normalization_visits - visits,
            flush=True)

  def test_forward_endpoints(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    p = curry.import_('Prelude')
    cases = [
        (cytest.raw.expr(p['?'], m.L, m.L2), ['B L L', 'B L2 L2'], 1),
        (cytest.raw.expr(p.failed), [], 1),
        (cytest.raw.expr(cytest.raw.free()), ['B _a _a'], 0),
        (cytest.raw.expr(p.id, m.L), ['B L L'], 1),
    ]
    for endpoint, answers, steps in cases:
      chain = endpoint
      for _ in range(8):
        chain = cytest.raw.expr(cytest.raw.fwd(chain))
      goal = cytest.raw.expr(m.B, chain, chain)
      before = curry.stats()['steps']
      self.assertEqual([str(v) for v in cytest.raw.values(goal)], answers)
      self.assertEqual(curry.stats()['steps'] - before, steps)

  def test_capsule_forward_budget(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    p = curry.import_('Prelude')
    sf = curry.import_('Control.SetFunctions')
    xs = [curry.term(1)]
    for _ in range(66):
      xs.append(p.id(xs[-1]))
    cap = sf.evalS(sf.exprS(xs[-3]))
    answer = p['(,)'](p['?'](0, 1), cap)
    force = p['$!!'](p.const(answer), p['(,)'](0, xs[-2]))
    goal = p['$!'](p.const(force), xs[-1])
    before = curry.stats()['steps']
    values = [str(v) for v in curry.eval(goal)]
    steps = curry.stats()['steps'] - before
    # Measured on master: shortening intermediate forwards changes the
    # capsule's private-state budget and reduces this to 77 steps.
    self.assertEqual(values, ['(0, Values [1])', '(1, Values [1])'])
    # wdgc shortens rooted forwards during marking, before the capsule
    # checks its budget. Without a collection only procN writes the graph.
    self.assertEqual(steps, 77 if cytest.GC_STRESS else 80)
    print('CAPSULE', values, steps, flush=True)

  def test_forward_suffix_reads(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    p = curry.import_('Prelude')
    for size in (2000, 4000):
      leaf = cytest.raw.expr(p['()'])
      chain = leaf
      spine = leaf
      for _ in range(size):
        chain = cytest.raw.expr(cytest.raw.fwd(chain))
        spine = cytest.raw.expr(p['(,)'], spine, chain)
      goal = cytest.raw.expr(p['$!!'], cytest.raw.expr(p.const, 1), spine)
      state = cytest.raw.interp()._its
      before = state.normalization_forward_reads
      steps = curry.stats()['steps']
      result, = cytest.raw.values(goal)
      reads = state.normalization_forward_reads - before
      self.assertEqual(str(result), '1')
      self.assertEqual(curry.stats()['steps'] - steps, 3)
      # The first whole-cell read sees the entire chain. Every subsequent
      # field enters a different suffix. The two memo passes read each
      # physical link twice, with no further target loads on cache hits.
      self.assertEqual(reads, 2 * size)
      print('SUFFIX', size, reads, flush=True)

  def test_rewritten_forward_endpoint(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    p = curry.import_('Prelude')
    for size in (128, 256):
      leaf = cytest.raw.expr(p['()'])
      endpoint = leaf
      for _ in range(size):
        endpoint = cytest.raw.expr(p.id, endpoint)
      chain = endpoint
      for _ in range(size):
        chain = cytest.raw.expr(cytest.raw.fwd(chain))
      force = cytest.raw.expr(p['$!'], cytest.raw.expr(p.const, leaf), endpoint)
      value = cytest.raw.expr(p['(,)'], force, chain)
      goal = cytest.raw.expr(p['$!!'], cytest.raw.expr(p.const, 1), value)
      state = cytest.raw.interp()._its
      before = state.normalization_forward_reads
      steps = curry.stats()['steps']
      result, = cytest.raw.values(goal)
      reads = state.normalization_forward_reads - before
      self.assertEqual(str(result), '1')
      self.assertEqual(curry.stats()['steps'] - steps, size + 6)
      # The pair's whole-cell check remembers endpoint before force
      # rewrites it. The later chain read must follow that new forward.
      self.assertGreater(reads, 2 * size)
      self.assertLessEqual(reads, 4 * size + 16)
      print('REWRITTEN', size, reads, flush=True)

  def test_forward_graph_writes(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    p = curry.import_('Prelude')
    for size in (32, 64):
      leaf = cytest.raw.expr(p['()'])
      nodes = [leaf]
      for _ in range(size):
        nodes.append(cytest.raw.expr(cytest.raw.fwd(nodes[-1])))
      value = cytest.raw.expr(p['(,)'], leaf, nodes[-1])
      goal = cytest.raw.expr(p['$!!'], cytest.raw.expr(p.const, 1), value)
      result, = cytest.raw.values(goal)
      self.assertEqual(str(result), '1')
      self.assertIs(value.successor(1), leaf)
      self.assertIs(nodes[-1].successor(0), leaf)
      # procN compresses only the head and cursor. Under stress wdgc
      # also traces every Python-held intermediate node as a root.
      for i in range(1, size):
        self.assertIs(nodes[i].successor(0),
                      leaf if cytest.GC_STRESS else nodes[i - 1])

  def test_terminating_cycles(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    for name in ('cycleFail', 'cycleChoice'):
      self.assertEqual(list(curry.eval(getattr(m, name))), [], name)

  def test_semantics(self):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    m = curry.compile(SOURCE, name='NormalizeShared')
    expected = {
        'pairChoice': (['(0, 0)', '(1, 1)'], 2),
        'sharedChoice': (['B (B L L) (B L L)', 'B (B L2 L) (B L2 L)'], 2),
        'freeShared': (['B (B _a L) (B _a L)'], 1),
        'failedShared': ([], 2),
        'functionShared': (['B (B L L) (B L L)'], 1),
    }
    for name, (answers, steps) in expected.items():
      before = curry.stats()
      values = [str(x) for x in cytest.raw.values(cytest.raw.expr(getattr(m, name)))]
      self.assertEqual(values, answers, name)
      self.assertEqual(curry.stats()['steps'] - before['steps'], steps, name)

if __name__ == '__main__':
  unittest.main()
