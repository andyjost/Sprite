"""Standalone finite experiment: ordinary yields versus complete collections.

Run explicitly from tests/ with the private stage; this is not a unit gate.
The public promise concerns distinct answers, not copy counts or list order.
This probes a stronger analogy about copies, not a verified compiler. It
covers five finite monomorphic bodies, no failed arguments, no free variables,
no nesting, and no infinite or suspended searches. Reordering is accepted.
"""
from collections import Counter
from functools import partial
import json
from unittest.mock import patch

import curry
from curry.backends.generic.eval import control, evaluator
from setfn_oracle import SCHEDULES, STEPS


SOURCE = r'''
import Control.SetFunctions (Values, set0, set1)

twice :: Bool
twice = True ? True
twiceSets :: Values Bool
twiceSets = set0 twice

diagonal :: Bool -> (Bool, Bool)
diagonal x = (x,x) ? (x,x)
diagonalSets :: (Values (Bool, Bool), Bool)
diagonalSets = (set1 diagonal x, x)
  where x = False ? True

ignored :: Bool -> Bool
ignored _ = True ? True
ignoredSets :: (Values Bool, Bool)
ignoredSets = (set1 ignored x, x)
  where x = False ? True

inspecting :: Bool -> Bool
inspecting True = True ? True
inspecting False = failed
inspectingSets :: (Values Bool, Bool)
inspectingSets = (set1 inspecting x, x)
  where x = False ? True

privateFork :: Bool
privateFork = accept (False ? True)
accept :: Bool -> Bool
accept False = failed
accept True = True ? True
privateForkSets :: Values Bool
privateForkSets = set0 privateFork
'''

# Independent ordinary witnesses, including both copies and both diagonals.
# None labels a nullary goal, and never stands for a failed argument.
CASES = {
    'twice': {None: ['True', 'True']},
    'diagonal': {False: ['(False,False)'] * 2, True: ['(True,True)'] * 2},
    'ignored': {False: ['True', 'True'], True: ['True', 'True']},
    'inspecting': {False: [], True: ['True', 'True']},
    'privateFork': {None: ['True', 'True']},
}


def emit(**row):
  print(json.dumps(row, sort_keys=True), flush=True)


def compare(witnesses, reports, *, lists=1, work=None):
  """Linear in witness items + reports + collected items, for bounded keys.

  Keep list count, distinct support, and aggregate raw copies separate for
  each caller. Even splitting one list into two preserves aggregate copies
  but fails list count. No term graph walk: keys are bounded Bool/pair text.
  """
  work = Counter() if work is None else work
  grouped = {tag: [] for tag in witnesses}
  issues = []
  for values, tag in reports:
    work['reports'] += 1
    if tag not in grouped:
      issues.append(('caller', str(tag)))
      continue
    grouped[tag].append(values)
  for tag, ordinary in witnesses.items():
    work['callers'] += 1
    expected, found = Counter(), Counter()
    for value in ordinary:
      work['witness_items'] += 1
      expected[value] += 1
    for values in grouped[tag]:
      for value in values:
        work['collection_items'] += 1
        found[value] += 1
    label = 'nullary' if tag is None else str(tag)
    if len(grouped[tag]) != lists:
      issues.append(('lists', label))
    if set(found) != set(expected):
      issues.append(('support', label))
    if found != expected:
      issues.append(('copies', label))
  return issues


def controls(data):
  """Mutate completed real collections; never substitute an evaluator."""
  witnesses, reports = data['twice']
  if compare(witnesses, reports):
    raise AssertionError('copy control needs a matching real twice collection')
  values, tag = reports[0]
  if len(values) != 2 or values[0] != values[1]:
    raise AssertionError('copy control needs two actual equal copies')
  lost = [(values[1:], tag)]
  loss = compare(witnesses, lost)
  if loss != [('copies', 'nullary')]:
    raise AssertionError(('loss reasons', loss))

  witnesses, reports = data['diagonal']
  if compare(witnesses, reports):
    raise AssertionError('swap control needs matching real diagonal collections')
  swapped = [(values, not tag) for values, tag in reports]
  swap = compare(witnesses, swapped)
  if set(swap) != {(kind, str(tag)) for tag in (False, True)
                   for kind in ('support', 'copies')}:
    raise AssertionError(('swap reasons', swap))
  # Retagging changes neither the total list count nor any raw item count.
  if Counter(v for vs, _ in reports for v in vs) != Counter(
      v for vs, _ in swapped for v in vs):
    raise AssertionError('swap changed global copies')

  witnesses, reports = data['inspecting']
  if compare(witnesses, reports):
    raise AssertionError('empty control needs matching real inspecting collections')
  dropped = [(values, tag) for values, tag in reports if values or tag is not False]
  empty = compare(witnesses, dropped)
  if empty != [('lists', 'False')]:
    raise AssertionError(('empty reasons', empty))
  return dict(lose_copy=loss, swap_collections=swap, drop_empty=empty)


def work_counts(data):
  """Count visits on completed actual data repeated at two sizes."""
  witnesses, reports = data['diagonal']
  counts = []
  for n in (8, 16):
    work = Counter()
    issues = compare({tag: values * n for tag, values in witnesses.items()},
                     reports * n, lists=n, work=work)
    if issues or work != dict(callers=2, reports=2*n, witness_items=4*n,
                             collection_items=4*n):
      raise AssertionError(('work counts', n, issues, work))
    counts.append(dict(size=n, **work))
  return counts


def collect(goal, totals):
  """Only exhausted evaluations count as completed; no prefix is evidence."""
  totals['attempted'] += 1
  results = curry.eval(goal)
  try:
    values = list(results)
  finally:
    results.close()
  totals['completed'] += 1
  return values


def main():
  totals, findings = Counter(), Counter()
  bounded = partial(evaluator.evaluate, steplimit=STEPS)
  emit(experiment='ordinary yields vs complete raw collections', jit='off',
       schedules=['%s/steps:%d' % s for s in SCHEDULES], steps=STEPS,
       public_promise='distinct answers; copies and report counts experimental')
  for mode in ('all', 'off'):
    for search, rotation in SCHEDULES:
      schedule = '%s/steps:%d' % (search, rotation)
      curry.reset(interpret=mode, jit='off', search=search,
                  rotation='steps:%d' % rotation)
      # Native compiled symbol tables outlive reset: every load has a fresh
      # module name across modes and schedules. compile cleans its temp files.
      name = 'DYProbe%s%s%d' % (mode.title(), search.title(), rotation)
      try:
        module = curry.compile(SOURCE, name=name)
      except Exception as exc:
        findings['unfinished_load'] += 1
        emit(mode=mode, schedule=schedule, unfinished_load=type(exc).__name__)
        continue
      data = {}
      with patch.object(evaluator, 'evaluate', bounded):
        for case, pins in CASES.items():
          witnesses = {}
          try:
            for tag, pin in pins.items():
              body = module[case] if tag is None else module[case](tag)
              ordinary = [curry.show(v) for v in collect(body, totals)]
              witnesses[tag] = ordinary
              if Counter(ordinary) != Counter(pin):
                findings['ordinary_pin'] += 1
                emit(mode=mode, schedule=schedule, case=case, caller=str(tag),
                     ordinary_pin=pin, ordinary_found=ordinary)
            raw = collect(module[case + 'Sets'], totals)
            reports = [([curry.show(v) for v in values], tag)
                       for values, tag in ([(vs, None) for vs in raw]
                                           if None in pins else raw)]
          except (Exception, control.E_TERMINATE) as exc:
            findings['unfinished_case'] += 1
            emit(mode=mode, schedule=schedule, case=case,
                 unfinished_case=type(exc).__name__)
            continue
          issues = compare(witnesses, reports)
          findings.update(kind for kind, _ in issues)
          totals['cases'] += 1
          totals['ordinary_yields'] += sum(map(len, witnesses.values()))
          totals['collections'] += len(reports)
          totals['collected_items'] += sum(len(vs) for vs, _ in reports)
          data[case] = witnesses, reports
          emit(mode=mode, schedule=schedule, case=case,
               ordinary=[dict(caller=str(t), yields=vs) for t, vs in witnesses.items()],
               collections=[dict(caller=str(t), values=vs) for vs, t in reports],
               issues=issues)
      try:
        negative = controls(data)
        counts = work_counts(data)
      except (AssertionError, KeyError) as exc:
        findings['detector'] += 1
        emit(mode=mode, schedule=schedule, detector_failure=str(exc))
      else:
        totals['negative_controls'] += 3
        totals['work_sizes'] += 2
        emit(mode=mode, schedule=schedule, negative_controls=negative, work=counts)
  emit(summary=dict(totals), findings=dict(findings),
       status='MISMATCH' if findings else 'MATCH')
  return int(bool(findings))


if __name__ == '__main__':
  raise SystemExit(main())
