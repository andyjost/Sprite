"""One test per observer. See the User guide, The set function guarantee."""
import cytest  # from ./lib; must be first
import contextlib
import io
from itertools import product
import json
import unittest
from unittest.mock import patch

import setfn_oracle as oracle


MAIN = 'data/curry/setfn_guarantee/Guarantee.curry'
FIELDS = 'data/curry/setfn_guarantee/FailureProbes.curry'
GATES = 'data/curry/setfn_guarantee/GateProbes.curry'
ORDERS = 'data/curry/setfn_guarantee/Orders.curry'

# Strong guarantee: two valued Bool worlds, no failing slice at any level.
STRONG = 'matchL matchR plusL plusR pairL pairR nestL nestR keepL keepR bothL bothR'.split()
CLOSED_ORDERS = '''
  failedMatchL failedMatchR failedPlusL failedPlusR failedPairL failedPairR
  outerL outerR level heldL heldR coinSets bodyFailure bothOutside failedFunction
  failedEntry ignored force shallow deep
'''.split()

# #527: the two covers agree, as do the distinct outer results of r4m.
PROGRAMS = '''
  r2m raceTuple r4m mem2 sizeM failA failB failAdeep xy yx dead zero lost
  lostC found wait wake inner twice cross arg bound member countMember late
  lateBoth split twoCaps topC n1 n2 n2slow n2nest n2cnt failZ failZT failZF
  failZpre failZpreR failZc e1 equalB notB main1 main2 main3 reopen1 reopen2 reopen3
  reopen4 lateRet1 lateRet2 lateRet3 lateRet sharedBooleanCall
  mergedClassCall openBindingCall strictApplyCall normalApplyCall patternCall
  sharedCallCapsule pv pvLambda pvLazy pvNested
  viaId viaLam viaJust viaData viaSnd
  nested direct vt vv boxed pairResult same emptyNow
  nonemptyNow chooseOne chooseAny
  selectOne selectAny mapped folded filtered minimumOf maximumOf minimumBy
  maximumBy sortedBy asList printed none some cover allNeed shared mixed inside lights
  onlyWait loopOnly loopL
'''.split()
FINITE = '''
  pin pinE mix mixMin mixFold mixEmpty mixChoose plainOne unifyOne pz pinG p16
  sharedIntegerCall integer ordering
'''.split()
# Also keep the two-choice runs: an unfinished three-way choice discards
# even the ordinary worlds. xy and yx are the original two-choice controls.
ORDINARY = 'lost lostC found wait xy yx'.split()
FIELD_PROGRAMS = '''
  r1 r2 r3 r4 r5 w1 w2 w3 w4 w5 w6 w7 w8 w9 w10 w11 w12 w13 w14 w15 w16 w17
  topOne topA topB fvOne fvA fvB nestOne nestA nestB sumAB susA susB susC
  susD susOne lpA lpB settled nin1 nin2 nin3 nin4 first empty emptyFair
  settledValue exhaust cnt cntRec cntSus choices sharedBad sharedTrue
  m4 m5 outside eq21 vals d2a d2b d3a d3b d3c d3d d3strictA d3strictB two1
  two2 s1 s2 s3 s4 c1 c2 t1 t2 t3 t4 e1 e2 e3 k1 k2 b1 b2 b3 b4 p1 p2 p3
  p4 o1 o2 o3 o4 o5 q1 q2 q3 q4 l1 oldR1 c3 c4 cntRev l2 oldR2
  fieldA fa cj spawn argFirst badFirst
'''.split()
GATE_PROGRAMS = '''
  vvR vvS vv bothRead oneRead neitherRead insideRead outsideRead p7 p7b
  p8 p8b p8c p9d p11 p13 p14 concurrent concurrentL concurrentR o1 o2 o3 o4
'''.split()

# Intentionally non-extensional observers, and controls outside termination.
# A disagreement here checks the detector, not a promise of list order.
OBSERVERS = 'hd2 headN reader selB v2l rawR4m rawSizeM rawCountMember rawSplit'.split()
INT_OBSERVERS = ['mixSelect']


def sweep(jit='off'):
  reports = oracle.check_many(MAIN, PROGRAMS + OBSERVERS, failed=True, jit=jit)
  reports.update(oracle.check_many(MAIN, FINITE + INT_OBSERVERS, ints=(0, 2), jit=jit))
  reports.update(oracle.check_many(ORDERS, STRONG + CLOSED_ORDERS, jit=jit))
  for name, report in oracle.check_many(MAIN, ORDINARY, jit=jit).items():
    reports['ordinary_' + name] = report
  fields = oracle.check_many(FIELDS, FIELD_PROGRAMS, failed=True, jit=jit)
  fields['field_e1'] = fields.pop('e1')
  reports.update(fields)
  # 3 is the first integer that survives all three gates.
  for name, report in oracle.check_many(GATES, GATE_PROGRAMS, ints=(0, 3), jit=jit).items():
    reports['gate_' + name] = report
  return reports


ALL = tuple('%s/steps:%d' % pair for pair in oracle.SCHEDULES)
DFS = ALL[4:]
KNOWN = {}


def known(names, kinds, modes, worlds=((),), schedules=ALL):
  """Record the exact witnesses, not just the first one."""
  for name in names.split():
    KNOWN.setdefault(name, set()).update(
        product(kinds.split(), modes.split(), worlds, schedules))


# #520: field failures.
FAIL = [('failed',)]
BOOL = [('False',), ('True',)]
known('m5 s1 s2 t1 t3 k1 b1 fieldA failedPairL d2a d3c', 'INCOMPLETE', 'ground')
known('c1 c3 fa zero', 'INCOMPLETE', 'ground free', FAIL)
known('failAdeep', 'INCOMPLETE', 'ground free choice', FAIL)
known('n2 n2nest n2cnt', 'INCOMPLETE', 'ground')
known('n2slow', 'GROUND INCOMPLETE', 'ground', schedules=ALL[3:])
known('failA', 'GROUND INCOMPLETE', 'ground', FAIL, ALL[1:])
known('failA', 'INCOMPLETE', 'free', FAIL, ALL[1:])
known('late', 'INCOMPLETE', 'ground free', FAIL, ALL[:3])
known('late', 'GROUND', 'ground', FAIL, ALL[3:])

# #528: a sibling field can already have failed in another reading.
known('failZT failZF', 'GROUND INCOMPLETE', 'ground', schedules=ALL[2:])
known('failZ failZc', 'GROUND INCOMPLETE', 'ground', BOOL, ALL[2:])
# In the failing world only fair/2 gives the required answer. Ground
# disagreement is relative to fair/1, not to the stated fact.
known('failZ failZc', 'GROUND', 'ground', FAIL, ALL[1:2])
known('failZ failZc', 'INCOMPLETE', 'ground free', FAIL, ALL[:1] + ALL[2:])
known('failZpre failZpreR', 'GROUND INCOMPLETE', 'ground', BOOL, ALL[2:])
known('failZ failZc failZpreR', 'INCOMPLETE', 'free choice', [('False',)], DFS)
known('failZpre', 'INCOMPLETE', 'free', [('True',)], DFS)
known('failZpre', 'INCOMPLETE', 'choice', [('False',)], DFS)

# #251: sharing after lazy binding.
known('sharedIntegerCall', 'UNSOUND', 'free', [('1',)])
known('sharedBooleanCall strictApplyCall normalApplyCall', 'UNSOUND', 'free', [('True',)])
known('mergedClassCall openBindingCall', 'UNSOUND', 'free', [('True', 'True')])
known('patternCall', 'UNSOUND', 'ground free choice', [('True',)])
known('sharedCallCapsule', 'UNSOUND INCOMPLETE', 'free', [('True',)])

# Issue texts in REPORT-ORACLE2: inside equality and Int complements.
UNEQUAL = [(x, y) for x, y in product('012', repeat=2) if x != y]
known('pin pinE mix mixMin mixFold', 'UNSOUND INCOMPLETE', 'free', UNEQUAL)
known('mixChoose', 'UNSOUND', 'free', UNEQUAL)
known('notB equalB', 'UNSOUND INCOMPLETE', 'free', [('False', 'True'), ('True', 'False')])
known('plainOne unifyOne', 'UNSOUND INCOMPLETE', 'free', [('0',), ('2',)])
known('pz pinG p16', 'INCOMPLETE', 'free', list(product('02', '012')))
known('gate_p7 gate_p7b', 'INCOMPLETE', 'free', [(x,) for x in '023'])
known('gate_vvR gate_vv gate_oneRead gate_outsideRead gate_p13',
      'INCOMPLETE', 'free', [(x, x) for x in '023'])
known('gate_bothRead gate_neitherRead gate_insideRead gate_p9d gate_p14',
      'INCOMPLETE', 'free', [(x, x) for x in '03'])
known('gate_p11', 'INCOMPLETE', 'free', [(x, x) for x in '0123'])
known('gate_concurrent', 'INCOMPLETE', 'free', [('3', '3')])
known('gate_p8 gate_concurrentL gate_concurrentR', 'INCOMPLETE', 'free', [('3',) * 3])
known('gate_p8b gate_p8c', 'INCOMPLETE', 'free', [('3',) * 4])

# rule (a), 2026-12-27: d3b still needs discovery of a failed sibling field.
known('d3b', 'UNSOUND', 'ground')

# Missing streams, including every affected run of a failed Bool slice.
CLOSED = [('ground', ())]
SLICE = [('ground', ('failed',)), ('free', ('failed',)), ('choice', ('*',))]
UNFINISHED = {
    'onlyWait': ('SuspensionError', [('free', ('*',))], ALL),
    'loopOnly': ('E_TERMINATE', CLOSED, ALL),
    'loopL': ('E_TERMINATE', CLOSED, DFS),
    'found': ('E_TERMINATE', SLICE, DFS),
    'lost': ('E_TERMINATE', SLICE, ALL),
    'lostC': ('E_TERMINATE', SLICE, ALL),
    'wait': ('SuspensionError', SLICE, ALL),
    'cntRev': ('E_TERMINATE', CLOSED, ALL),
    'l2': ('E_TERMINATE', CLOSED, ALL),
    'oldR2': ('SuspensionError', CLOSED, ALL),
}


class TestGuarantee(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    child = cytest.run_in_subprocess('''
import json
from unit_setfn_guarantee import sweep
print(json.dumps(sweep()))
''', timeout=900, address_space=2 << 30)
    if child.returncode:
      raise AssertionError(child.stdout + child.stderr)
    cls.reports = json.loads(child.stdout)

  def test_known_signatures(self):
    # Outside expectedFailure: exceptions, new kinds and new worlds must fail.
    # The sweep itself runs in setUpClass, also outside expectedFailure.
    for name, expected in KNOWN.items():
      with self.subTest(name=name):
        rows = self.reports[name]['violations']
        self.assertEqual({(r['kind'], r['mode'], tuple(r['world']), r['schedule'])
                          for r in rows}, expected)

  def test_strong_guarantee(self):
    # Every schedule compares ground, free and tagged choice to a stated
    # fact. A missing fact must not silently fall back to self-agreement.
    for names, worlds, runs in ((STRONG, BOOL, 4), (CLOSED_ORDERS, [()], 1)):
      for name in names:
        with self.subTest(name=name):
          report = self.reports[name]
          self.assertEqual(report['runs'], 8 * runs)
          self.assertEqual(report['reference'], [
              dict(world=list(w), values=list(oracle._ORDER_FACTS[name](w))) for w in worlds])
    for left, right in zip(STRONG[::2], STRONG[1::2], strict=True):
      with self.subTest(left=left, right=right):
        self.assertEqual(self.reports[left]['reference'], self.reports[right]['reference'])

  def test_failure_is_not_empty(self):
    for name, expected in [('none', ['[False,True]']), ('some', ['[True]']),
                           ('allNeed', []), ('mixed', []), ('inside', ['True'])]:
      self.assertEqual(self.reports[name]['reference'][-1],
                       {'world': ['failed'], 'values': expected})
    self.assertEqual(self.reports['bothOutside']['reference'], [dict(world=[], values=[])])

  def test_worlds(self):
    self.assertEqual([r['world'] for r in self.reports['lights']['reference']],
                     [['Red'], ['Amber'], ['Green'], ['failed']])
    self.assertEqual([r['values'] for r in self.reports['same']['reference']],
                     [['True'], [], [], [], ['True'], [], [], [], []])
    self.assertEqual([r['values'] for r in self.reports['raceTuple']['reference']],
                     [['(False,False)'], ['(False,True)'], []])
    self.assertEqual([r['values'] for r in self.reports['direct']['reference']],
                     [['Values [True]'], ['Values [False,True]'], ['Values [True]']])


def program_test(name):
  def test(self):
    report = self.reports[name]
    rows = report['violations']
    if name in UNFINISHED:
      reason, streams, schedules = UNFINISHED[name]
      self.assertEqual(report['runs'], len(ALL) * (1 if streams == CLOSED else 6))
      self.assertCountEqual(
          [(r['kind'], r['reason'], r['mode'], tuple(r['world']), r['schedule']) for r in rows],
          [('NO RESULT', reason, mode, world, s) for mode, world in streams for s in schedules])
      if name == 'loopL':
        self.assertEqual(report['reference'], [dict(world=[], values=['False'])])
    elif name == 'mixSelect':
      # Selection can read order only when both alternatives succeed.
      for row in report['reference'] + rows:
        x, y = row['world']
        values = row.get('values', row.get('found'))
        self.assertTrue(values and set(values) <= ({'1', '2'} if x == y else {'1'}), row)
    elif name in OBSERVERS:
      allowed = {'1', '2'} if name.startswith('raw') else {
          'reader': {'(True,True)', '(False,False)'},
          'v2l': {'[True,False]', '[False,True]'}
      }.get(name, {'True', 'False'})
      for values in ([r['values'] for r in report['reference']] +
                     [r['found'] for r in rows]):
        self.assertTrue(values and set(values) <= allowed, report)
    else:
      self.assertFalse(rows, rows[:1])
  return unittest.expectedFailure(test) if name in KNOWN else test


for name in (PROGRAMS + FINITE + OBSERVERS + INT_OBSERVERS + STRONG + CLOSED_ORDERS +
             ['field_e1' if n == 'e1' else n for n in FIELD_PROGRAMS] +
             ['ordinary_' + n for n in ORDINARY] +
             ['gate_' + n for n in GATE_PROGRAMS]):
  setattr(TestGuarantee, 'test_' + name, program_test(name))


class TestDemandProvenance(cytest.TestCase):
  @cytest.with_flags(interpret='all', jit='off', search='dfs', checker=True)
  def test_competing_origins_work(self):
    from curry.backends.cxx import curryrtbindings as rt
    # rule (a), 2026-12-27: n failures of each origin in one queue
    # propagate just one guard and cause one more failure in the outer queue.
    module = oracle.curry.compile(r'''
import Control.SetFunctions
arms :: Int -> Bool -> Bool -> Bool
arms n a b = if n == 1 then a ? b else (a ? b) ? arms (n-1) a b
outer n = isEmpty (set1 (\a -> isEmpty (set2 (arms n) a failed)) failed)
''')
    for n in (8, 16):
      rts = rt.RuntimeState(cytest.raw.interp(), cytest.raw.expr(module.outer, n))
      try:
        self.assertEqual(list(rts.generate_values()), [])
        counts = rt.checker_counts(rts)
        self.assertEqual(counts['failure_records'], 2 * n + 1)
        self.assertEqual(counts['capsule_ends'], 2)
        self.assertEqual(counts['failure_guard_wrappers'], 1)
        self.assertLessEqual(counts['steps'], 10 * n + 30)
      finally:
        rts.close()

  @cytest.with_flags(interpret='all', jit='off', search='dfs', checker=True)
  def test_failure_work(self):
    from curry.backends.cxx import curryrtbindings as rt
    # The first arm splits the capsule n ways. Each reading rejects
    # False inside; in bothArms it must also see the same outside failure.
    # In nested that failure must cross both guards on every reading.
    module = oracle.curry.compile(r'''
import Control.SetFunctions
import System.IO.Unsafe (spawnConstraint)
alts :: Int -> Bool
alts n = if n == 1 then False else False ? alts (n-1)
body a b = (a & True) ? (b & True)
bothArms n = isEmpty (set2 body (alts n) failed)
reject n = isEmpty (set1 (\a -> a & True) (alts n))
rejectSpawn n = isEmpty (set1 (\a -> spawnConstraint a True) (alts n))
nested n = isEmpty (set1 (\b -> isEmpty (set2 body (alts n) b)) failed)
''')
    for n in (8, 16):
      for goal, records, expected, bound in (
          (module.reject, n, ['True'] * n, 10 * n + 5),
          (module.rejectSpawn, n, ['True'] * n, 10 * n + 5),
          (module.bothArms, 2 * n, [], 10 * n + 5),
          (module.nested, 3 * n, [], 10 * n + 15)):
        rts = rt.RuntimeState(cytest.raw.interp(), cytest.raw.expr(goal, n))
        try:
          self.assertEqual([str(v) for v in rts.generate_values()], expected)
          counts = rt.checker_counts(rts)
          self.assertEqual(counts['escapes'], n - 1)
          self.assertEqual(counts['failure_records'], records)
          self.assertLessEqual(counts['steps'], bound)
        finally:
          rts.close()

  @cytest.with_flags(interpret='all', jit='off', search='dfs', checker=True)
  def test_shared_failure_work(self):
    from curry.backends.cxx import curryrtbindings as rt
    # The n alternatives share one strict chain of depth d. In field the
    # two guards lie on opposite sides of a constructor.
    module = oracle.curry.compile(r'''
import Control.SetFunctions
ok a = if a then True else failed
idB True = True
idB False = False
chain :: Int -> Bool -> Bool
chain n z = if n == 0 then ok z else idB (chain (n-1) z)
alts :: Int -> Bool -> Bool
alts n t = if n == 1 then t else t ? alts (n-1) t
one n d = isEmpty (set1 (\c -> alts n (chain d c)) failed)
two n d = isEmpty (set1 (\b -> isEmpty (set1 (\c -> alts n (chain d c)) b)) failed)
match (Just True) = True
match (Just False) = False
field n d = isEmpty (set1 (\b -> isEmpty (set1 (\c -> alts n (chain d (match c))) (Just b))) failed)
''')
    for name in ('one', 'two', 'field'):
      for n, d in ((8, 50), (8, 100), (16, 100), (16, 200)):
        with self.subTest(name=name, n=n, d=d):
          rts = rt.RuntimeState(cytest.raw.interp(), cytest.raw.expr(module[name], n, d))
          try:
            before = rt.gc_allocation_count()
            self.assertEqual(list(rts.generate_values()), [])
            nodes = rt.gc_allocation_count() - before
            counts = rt.checker_counts(rts)
            self.assertEqual(counts['failure_records'], n if name == 'one' else n + 1)
            # Each level builds the next call and its argument, not a
            # fresh guard chain. Later readers pay only for their arm.
            self.assertLessEqual(nodes, 2 * d + 3 * n + 60)
            self.assertLessEqual(counts['steps'], 3 * d + 3 * n + 30)
          finally:
            rts.close()


class TestOracle(unittest.TestCase):
  def test_function_parameter(self):
    with self.assertRaisesRegex(ValueError, r'function parameter: \(Bool -> Int\)'):
      list(oracle._parameters('Bool -> (Bool -> Int) -> Int'))
    self.assertEqual(list(oracle._parameters('Int -> [(Bool -> Int)]')), ['Int'])

  def test_time_budget(self):
    # Time expires on the last pull, after a value. Use a fake clock.
    with patch.object(oracle, 'SCHEDULES', oracle.SCHEDULES[:1]), \
         patch.object(oracle, 'monotonic', side_effect=[0, 1, 3]), \
         patch.object(oracle.curry, 'eval', return_value=[True]):
      result = oracle.check(MAIN, 'nested', seconds=2)
    self.assertEqual(result['reference'], [])
    self.assertEqual([(v['kind'], v['reason']) for v in result['violations']],
                     [('NO RESULT', 'EvaluationTimeout')])

  def test_expansions(self):
    # A copies of an unconstrained answer cover A * W worlds before dedup.
    for answers, worlds in ((3, 4), (6, 8)):
      x = oracle.curry.free()
      domain = {str(i): i for i in range(worlds)}
      with patch.object(oracle.curry, 'free', return_value=x), \
           patch.object(oracle.curry, 'solve', return_value=[(x, {x: x})] * answers), \
           patch.object(oracle, '_show', wraps=oracle._show) as show:
        found = set(oracle._free(lambda arg: arg, [domain], [False]))
      self.assertEqual(len(found), worlds)
      self.assertEqual(show.call_count, answers * worlds)

  def test_nested_copies(self):
    oracle.curry.reset(jit='off', interpret='all')
    module = oracle.curry.import_(MAIN)
    values = oracle.curry.eval(module.direct(True)).one()
    # Keep ordinary list order and copies. One shared set needs just two
    # element keys and the final print, regardless of the number of uses.
    for n in (10, 20):
      with patch.object(oracle.curry, 'show', wraps=oracle.curry.show) as show:
        text = oracle._show([(i, values) for i in range(n)])
      self.assertEqual(show.call_count, 3)
      self.assertEqual(text, '[' + ','.join('(%d,Values [False,True])' % i
                                            for i in range(n)) + ']')

  def test_disagreement(self):
    # Synthetic discrepancies keep testing the detector as bugs get fixed.
    with patch.object(oracle, 'SCHEDULES', oracle.SCHEDULES[:2]):
      with patch.object(oracle.curry, 'eval', side_effect=[[True, True], [False]]):
        ground = oracle.check(MAIN, 'nested', facts={})
      with patch.object(oracle, '_choices', return_value=[(('False',), 'True')]):
        opened = oracle.check(MAIN, 'dead')
    self.assertEqual(ground['violations'], [dict(program='Guarantee.nested',
        kind='GROUND', mode='ground', world=(), schedule='fair/steps:2',
        expected=['True'], found=['False'])])
    self.assertEqual([(v['world'], v['kind']) for v in opened['violations']],
                     [(('False',), 'UNSOUND'), (('False',), 'INCOMPLETE'),
                      (('True',), 'INCOMPLETE')] * 2)

  def test_work(self):
    # Count real evaluator entries, including both open calls per schedule.
    for n in (3, 6):
      with patch.object(oracle.evaluator, 'evaluate',
                        wraps=oracle.evaluator.evaluate) as evaluate:
        result = oracle.check(MAIN, 'signed', ints=(-1, n - 2))
      self.assertFalse(result['violations'])
      self.assertEqual(result['reference'][0]['values'], ['(-1,False)'])
      self.assertEqual(len(result['reference']), n)
      self.assertEqual(evaluate.call_count, 8 * (n + 2))
      self.assertEqual(result['runs'], evaluate.call_count)

  def test_unify_one_work(self):
    for n in (3, 6):
      with patch.object(oracle.evaluator, 'evaluate',
                        wraps=oracle.evaluator.evaluate) as evaluate:
        result = oracle.check(MAIN, 'unifyOne', ints=(0, n - 1))
      self.assertEqual(result['reference'], [
          dict(world=(str(i),), values=['(%s,%d)' % (i != 1, i)]) for i in range(n)])
      self.assertEqual(evaluate.call_count, len(ALL) * (n + 2))
      self.assertEqual(result['runs'], evaluate.call_count)

  def test_shared_instances(self):
    class Counted(list):
      def __iter__(self):
        nonlocal visits
        visits += 1
        return super().__iter__()

    for depth in (100, 200):
      visits = 0
      leaf = value = object()
      for _ in range(depth):
        value = Counted([value, value])
      instance = oracle._instance(value, {id(leaf): True})
      self.assertEqual(visits, 2 * depth)  # descend and rebuild once per node
      for _ in range(depth):
        self.assertIs(instance[0], instance[1])
        instance = instance[0]
      self.assertIs(instance, True)

  def test_json_budget(self):
    # Even a prefix of real values must not be used as a complete set.
    with contextlib.redirect_stdout(io.StringIO()) as out:
      status = oracle.main([MAIN, 'budget', '--steps', '100', '--json'])
    report = json.loads(out.getvalue())
    self.assertEqual(status, 1)
    self.assertEqual(report['reference'], [])
    self.assertEqual(len(report['violations']), 8)
    for row in report['violations']:
      self.assertEqual(row['kind'], 'NO RESULT')
      self.assertEqual(row['reason'], 'E_TERMINATE')
      self.assertEqual(row['program'], 'Guarantee.budget')
      self.assertIsNone(row['found'])


if __name__ == '__main__':
  unittest.main()
