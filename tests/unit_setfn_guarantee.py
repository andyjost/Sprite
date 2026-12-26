"""One test per observer. See Developer Notes, The set function guarantee."""
import cytest  # from ./lib; must be first
import contextlib
import io
import json
import unittest
from unittest.mock import patch

import setfn_oracle as oracle


MAIN = 'data/curry/setfn_guarantee/Guarantee.curry'
FIELDS = 'data/curry/setfn_guarantee/FailureProbes.curry'
GATES = 'data/curry/setfn_guarantee/GateProbes.curry'

# #527: the two covers agree, as do the distinct outer results of r4m.
PROGRAMS = '''
  r2m raceTuple r4m mem2 sizeM failA failB failAdeep xy yx dead zero lost
  lostC found wait wake inner twice cross arg bound member countMember late
  lateBoth split twoCaps topC n1 n2 n2slow n2nest n2cnt failZ failZT failZF
  failZpre failZpreR failZc pin pinE mix mixMin mixFold mixEmpty mixChoose
  mixSelect notB pz pinG p16 main1 main2 main3 reopen1 reopen2 reopen3
  reopen4 lateRet1 lateRet2 lateRet3 lateRet sharedIntegerCall sharedBooleanCall
  mergedClassCall openBindingCall strictApplyCall normalApplyCall patternCall
  sharedCallCapsule nested integer ordering direct pairResult same emptyNow
  nonemptyNow chooseOne chooseAny
  selectOne selectAny mapped folded filtered minimumOf maximumOf minimumBy
  maximumBy sortedBy asList printed
'''.split()
WITH_FAILED = 'none some allNeed shared mixed inside lights xy yx'.split()
FIELD_PROGRAMS = '''
  r1 r2 r3 r4 r5 w1 w2 w3 w4 w5 w6 w7 w8 w9 w10 w11 w12 w13 w14 w15 w16 w17
  topOne topA topB fvOne fvA fvB nestOne nestA nestB sumAB susA susB susC
  susD susOne lpA lpB settled nin1 nin2 nin3 nin4 first empty emptyFair
  settledValue exhaust cnt cntRec cntSus choices sharedBad sharedTrue
  m4 m5 outside eq21 vals d2a d2b d3a d3b d3c d3d d3strictA d3strictB two1
  two2 s1 s2 s3 s4 c1 c2 t1 t2 t3 t4 e1 e2 e3 k1 k2 b1 b2 b3 b4 p1 p2 p3
  p4 o1 o2 o3 o4 o5 q1 q2 q3 q4 l1 oldR1
'''.split()
GATE_PROGRAMS = '''
  vvR vvS vv bothRead oneRead neitherRead insideRead outsideRead p7 p7b
  p8 p8b p8c p9d p11 p13 p14 concurrent concurrentL concurrentR o1 o2 o3 o4
'''.split()

# Intentionally non-extensional observers, and controls outside termination.
# A disagreement here checks the detector, not a promise of list order.
OBSERVERS = 'hd2 headN reader selB v2l rawR4m rawSizeM rawCountMember rawSplit'.split()
MAIN_UNFINISHED = ['onlyWait', 'loopL']
FIELD_UNFINISHED = ['cntRev', 'l2', 'oldR2']
UNFINISHED = MAIN_UNFINISHED + FIELD_UNFINISHED

KNOWN = set('''
  sharedIntegerCall sharedBooleanCall mergedClassCall openBindingCall
  strictApplyCall normalApplyCall patternCall sharedCallCapsule
'''.split())  # #251: sharing after lazy binding
KNOWN.update('n2 n2slow n2nest n2cnt m5 s1 s2 t1 t3 k1 b1 c3'.split())  # #520
KNOWN.update('failZ failZT failZF failZpre failZpreR failZc'.split())  # #528
# Issue texts in REPORT-ORACLE1: inside equality, Int complement,
# failed choices and False in conjunction.
KNOWN.update('pin pinE mix mixMin mixFold mixChoose notB pz pinG p16'.split())
KNOWN.update('xy_failed yx_failed p1 p4'.split())
KNOWN.update('gate_' + n for n in '''
  vvR vv bothRead oneRead neitherRead insideRead outsideRead p7 p7b
  p8 p8b p8c p9d p11 p13 p14 concurrent concurrentL concurrentR
'''.split())

# Agreement alone cannot detect a uniformly wrong ground result.
FACTS = {
    **{name: ['True'] for name in 'm4 m5 s1 s2 t1 t2 t3 k1 k2 b1 b2 p1 p4'.split()},
    'outside': [], 'eq21': ['False'], 'n2': ['True'], 'emptyNow': ['False'],
    'nonemptyNow': ['True'], 'cntSus': ['1'], 'nested': ['False'],
    'r4m': ['[False]'], 'sizeM': ['[True]'], 'countMember': ['[True]'],
}


def sweep():
  reports = oracle.check_many(MAIN, PROGRAMS + OBSERVERS + MAIN_UNFINISHED,
                              ints=(0, 2))
  for name, report in oracle.check_many(MAIN, WITH_FAILED, failed=True).items():
    reports[name + '_failed' if name in reports else name] = report
  reports.update(oracle.check_many(FIELDS, FIELD_PROGRAMS + FIELD_UNFINISHED))
  reports.update(oracle.check_many(FIELDS, ['c3', 'c4'], failed=True))
  # 3 is the first integer that survives all three gates.
  for name, report in oracle.check_many(GATES, GATE_PROGRAMS, ints=(0, 3)).items():
    reports['gate_' + name] = report
  return reports


class TestGuarantee(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    child = cytest.run_in_subprocess('''
import json
from unit_setfn_guarantee import sweep
print(json.dumps(sweep()))
''', timeout=120, address_space=2 << 30)
    if child.returncode:
      raise AssertionError(child.stdout + child.stderr)
    cls.reports = json.loads(child.stdout)

  def test_completion(self):
    # Do not let an expectedFailure swallow a new timeout.
    for name, report in self.reports.items():
      if name not in UNFINISHED:
        for row in report['violations']:
          self.assertNotEqual(row['kind'], 'NO RESULT', row)
    self.assertFalse(KNOWN - self.reports.keys())

  def test_failure_is_not_empty(self):
    for name, expected in [('none', ['[False,True]']), ('some', ['[True]']),
                           ('allNeed', []), ('mixed', []), ('inside', ['True'])]:
      self.assertEqual(self.reports[name]['reference'][-1],
                       {'world': ['failed'], 'values': expected})

  def test_worlds(self):
    self.assertEqual([r['world'] for r in self.reports['lights']['reference']],
                     [['Red'], ['Amber'], ['Green'], ['failed']])
    self.assertEqual([r['values'] for r in self.reports['same']['reference']],
                     [['True'], [], [], ['True']])
    self.assertEqual([r['values'] for r in self.reports['raceTuple']['reference']],
                     [['(False,False)'], ['(False,True)']])
    self.assertEqual([r['values'] for r in self.reports['direct']['reference']],
                     [['Values [True]'], ['Values [False,True]']])


def program_test(name):
  def test(self):
    report = self.reports[name]
    rows = report['violations']
    if name in UNFINISHED:
      self.assertTrue(rows)
      self.assertEqual({r['kind'] for r in rows}, {'NO RESULT'})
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
      if name in FACTS:
        self.assertEqual(report['reference'][0]['values'], FACTS[name])
      if name == 'patternCall':  # #251 affects even the ground call
        self.assertEqual(report['reference'][1]['values'],
                         ['(False,False)', '(True,True)'])
  return unittest.expectedFailure(test) if name in KNOWN else test


for name in (PROGRAMS + FIELD_PROGRAMS + OBSERVERS + UNFINISHED +
             [n + '_failed' if n in PROGRAMS else n for n in WITH_FAILED] +
             ['gate_' + n for n in GATE_PROGRAMS] +
             ['c3', 'c4']):
  setattr(TestGuarantee, 'test_' + name, program_test(name))


class TestOracle(unittest.TestCase):
  def test_disagreement(self):
    # Synthetic discrepancies keep testing the detector as bugs get fixed.
    with patch.object(oracle, 'SCHEDULES', oracle.SCHEDULES[:2]):
      with patch.object(oracle.curry, 'eval', side_effect=[[True, True], [False]]):
        ground = oracle.check(MAIN, 'nested')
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
