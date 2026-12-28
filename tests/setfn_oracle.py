"""Compare finite worlds of a Curry goal under eight schedules.

  python setfn_oracle.py data/curry/setfn_guarantee/Guarantee.curry xy --failed --json
  python setfn_oracle.py M.curry g --ints -2 2 --failed --jit eager

Use a monomorphic goal with scalar parameters and finite first-order
observations. Values at any depth ignore copies and order. An ordinary
list is data; use nub . sortValues in Curry for a list representing a set.
check_many owns the interpreter during a sweep; it resets once per schedule.
For the bundled corpus files the reference includes the facts below. Other
files use ground runs unless the caller supplies facts.
For S schedules, W worlds and up to A answers per run, the oracle makes
O(S * W) evaluations and compares O(S * A * W) answer instances.
"""
import argparse
from functools import partial
from itertools import product
import json
from math import isfinite
from pathlib import Path
from time import monotonic
from unittest.mock import patch

import curry
from curry.backends.generic.eval import control, evaluator


SCHEDULES = tuple(product(('fair', 'dfs'), (1, 2, 7, 65536)))
FAILED = 'failed'
STEPS = 400000
SECONDS = 10


# Independent references for the corpus. A fact gives the distinct answers
# in one world: () means failure, ('[]',) an empty list, None no stated fact.
def _always(names, *values):
  return dict.fromkeys(names.split(), lambda world: values)


def _on_success(names, result):
  return dict.fromkeys(names.split(), lambda w: () if FAILED in w else (result(w),))


def _alternatives(world):
  # A value wins. Without one, any demanded outside failure escapes.
  if 'True' in world:
    return ('False',)
  return () if FAILED in world else ('True',)


_DIAGONAL = ('(False,False)', '(True,True)')
_FACTS = {
    **_always('failA failB failAdeep zero late n1 n2 n2slow failZ failZc '
              'failZT failZF inside mem2 member nonemptyNow', 'True'),
    **_always('r2m topC inner nested emptyNow found', 'False'),
    **_always('twoCaps', '(False,False)'),
    **_always('r4m', '[False]'),
    **_always('sizeM countMember split n2nest', '[True]'),
    **_always('n2cnt', '0'),
    **_always('e1'),
    'xy': _alternatives, 'yx': _alternatives,
    # Only the last alternative can give a value or fail outside.
    'lateBoth': lambda w: () if w[1] == FAILED else ('False',),
    **_on_success('failZpre failZpreR', lambda w: 'True'),
    **_on_success('raceTuple cover', lambda w: '(False,%s)' % w[0]),
    **_on_success('pairResult', lambda w: 'Pair False ' + w[0]),
    **_on_success('dead mixed wake onlyWait', lambda w: 'False'),
    **_on_success('cross', lambda w: '(False,False)'),
    **_on_success('arg', lambda w: '(False,%s)' % (w[0] == 'False')),
    'bound': lambda w: ('False',) if w == ('False',) else (),
    'same': lambda w: ('True',) if w[0] == w[1] != FAILED else (),
    **_on_success('notB equalB', lambda w: str(w[0] != w[1])),
    **_on_success('plainOne', lambda w: str(w[0] != '1')),
    **_on_success('unifyOne', lambda w: '(%s,%s)' % (w[0] != '1', w[0])),
    **_on_success('pin', lambda w: '[True]' if w[0] == w[1] else '[]'),
    **_on_success('pinE', lambda w: str(w[0] != w[1])),
    **_always('none', '[False,True]'),
    'some': lambda w: ('[False,True]' if w[0] == 'True' else '[True]',),
    'direct': lambda w: ('Values [False,True]' if w[0] == 'True' else 'Values [True]',),
    'twice': lambda w: ('(False,[False,True])' if w[0] == 'True' else '(False,[True])',),
    **_on_success('allNeed', lambda w: '[False,True]'),
    **_on_success('shared', lambda w: '[(%s,%s)]' % ((w[0] == 'False',) * 2)),
    **_on_success('vt', lambda w: '(Values [False,True],%s)' % w[0]),
    **_on_success('boxed', lambda w: 'Box (Values [False,True])'),
    **_on_success('vv', lambda w: 'Values [Values [False,True]]'),
    **_on_success('lights', lambda w: str(w[0] == 'Green')),
    **_on_success('chooseOne chooseAny selectOne selectAny folded filtered '
                  'minimumOf maximumOf minimumBy maximumBy', lambda w: str(w[0] == 'False')),
    **_on_success('mapped', lambda w: '[%s]' % w[0]),
    **_on_success('sortedBy', lambda w: '[%s]' % (w[0] == 'False')),
    **dict.fromkeys(('patternCall sharedBooleanCall mergedClassCall openBindingCall '
                     'strictApplyCall normalApplyCall').split(),
                    lambda w: _DIAGONAL if all(x == 'True' for x in w) else ()),
    'sharedCallCapsule': lambda w: ('[' + ','.join(_DIAGONAL) + ']',) if w == ('True',) else (),
    'sharedIntegerCall': lambda w: ('(0,0)', '(1,1)') if w == ('1',) else (),
    **_on_success('pv pvLambda viaId viaLam viaJust viaData viaSnd', lambda w: w[0]),
    **_on_success('pvLazy', lambda w: str(w[0] == 'False')),
    **_on_success('pvNested', lambda w: '[%s]' % w[0]),
    'lateRet': lambda w: {('False', 'True'): ('True',), ('True', 'False'): ('False',)}.get(w, ()),
    'reopen1': lambda w: ('False',) if w == ('True',) else (),
    'reopen2': lambda w: ('False',) if w == ('False',) else (),
    'reopen3': lambda w: ('False',) if w == ('False',) else (),
    'reopen4': lambda w: ('True',) if w == ('True',) else (),
    **dict.fromkeys(('lost', 'lostC', 'wait'), lambda w: None if FAILED in w else ('False',)),
}

_FIELD_FACTS = {
    # An inside field failure settles the alternative, even under nesting.
    **_always('fieldA fa m4 m5 s1 s2 c3 c4 t1 t2 t3 k1 k2 b1 b2 b3 b4 '
              'p1 p2 p3 p4 badFirst q2 q4', 'True'),
    **_always('c1 c2 d2a d2b vals', '[True]'),
    **_always('d3c d3d r4 w15 w16', '[False]'),
    # Different alternatives do not cancel. A function only sees arguments
    # it demands; argFirst and badFirst distinguish the two orders.
    **_always('argFirst outside s3 s4 t4 e1 e2 e3 q1 q3 o1 o2 o3 o4 o5 '
              'choices sharedBad w10'),
    # Provisional: a failure outside both calls still makes the outer
    # call fail even if another argument fails inside the outer call.
    **_always('nin1 nin2 nin3 nin4 d3a d3b'),
    **_on_success('cj spawn', lambda w: str(w[0] == 'False')),
    **_always('eq21 r1 r2 r5 w5 w11 w12 w13 w14 w17', 'False'),
    **_always('r3', 'Pair True True'),
    # Regression pins, not consequences of the guarantee: stopping at a
    # failed field beside a loop or wait, first values and copy counts.
    **_always('w3 w4 w7 w8 susA susB susC susD susOne lpA lpB settled l1 oldR1'),
    **_always('first exhaust', 'True'),
    **_always('empty emptyFair settledValue', 'False'),
    **_always('w1 w2 w6 topOne topA topB fvOne fvA fvB cnt cntRec cntSus', '1'),
    **_always('w9 nestOne nestA nestB', '[1]'),
    **_always('sumAB', '2'),
}

_ORDER_FACTS = {
    **_on_success('matchL plusL', lambda w: 'True'),
    **_always('matchR plusR pairL pairR', 'True'),
    **_on_success('nestL', lambda w: '[True]'),
    **_always('nestR', '[True]'),
    **_on_success('keepL keepR', lambda w: '[%s]' % (w[0] == 'False')),
    **_on_success('bothL bothR', lambda w: '[False,True]'),
    **_always('failedPairL failedPairR', 'True'),
    # Provisional: left-first matches and addition; retain the origin
    # of an escaping failure even when another level also failed.
    **_always('failedMatchL failedPlusL heldL level'),
    **_always('failedMatchR failedPlusR heldR', 'True'),
    **_always('outerL', '[]'),
    **_always('outerR', '[True]'),
    **_always('coinSets', '(False,Values [True])', '(True,Values [False])'),
    **_always('bodyFailure', 'True'),
    **_always('bothOutside failedFunction failedEntry force deep'),
    **_always('ignored shallow', 'False'),
}
_CORPUS = Path(__file__).resolve().parent / 'data/curry/setfn_guarantee'
_REFERENCES = {_CORPUS / 'Guarantee.curry': _FACTS,
               _CORPUS / 'Orders.curry': _ORDER_FACTS,
               _CORPUS / 'FailureProbes.curry': _FIELD_FACTS}


def _parameters(signature):
  """Only outer arrows separate parameters. A function has no finite domain."""
  depth = start = 0
  for i, char in enumerate(signature):
    if char in '([':
      depth += 1
    elif char in ')]':
      depth -= 1
    elif not depth and signature.startswith('->', i):
      param = signature[start:i].strip()
      if '->' in param:
        raise ValueError('no finite domain for function parameter: ' + param)
      yield param
      start = i + 2


def _domain(module, name, ints, failed):
  """Map printable world coordinates to typed arguments, in witness order."""
  if name == 'Bool':
    values = (False, True)
  elif name == 'Int':
    if not ints or ints[0] > ints[1]:
      raise ValueError('Int needs --ints LOW HIGH (inclusive)')
    values = range(ints[0], ints[1] + 1)
  else:
    datatype = (curry.type(name) if '.' in name else
                curry.info(module).types.get(name) or
                curry.info(curry.import_('Prelude')).types.get(name))
    if not datatype or not datatype.constructors or any(
        c.arity for c in datatype.constructors):
      raise ValueError('expected Bool, Int or a small enumeration: ' + name)
    values = [c.module[c.name] for c in datatype.constructors]
  domain = {curry.show(v): v for v in values}
  if failed:
    domain[FAILED] = curry.symbol('Prelude.failed')
  return domain


def _covered(bindings, domains):
  """Expand only compatible coordinates; repeated Vars are one decision."""
  slots, groups = [], {}
  for binding, domain in zip(bindings, domains):
    if isinstance(binding, curry.Var):
      key = id(binding)
      if key not in groups:
        groups[key] = tuple(v for v in domain if v != FAILED)
      slots.append(key)
    else:
      literal = FAILED if binding is None else curry.show(binding)
      if literal not in domain:  # Int binding outside the sampled interval
        return
      slots.append(literal)
  for values in product(*groups.values()):
    assignment = dict(zip(groups, values))
    world = tuple(assignment.get(s, s) for s in slots)
    yield world, {s: d[v] for s, d, v in zip(slots, domains, world) if s in groups}


def _instance(value, assignment):
  """Substitute first, then canonicalize sets from the leaves up."""
  memo = dict(assignment)
  keys = {}
  stack = [(value, False)]
  while stack:
    node, ready = stack.pop()
    if id(node) in memo:
      continue
    if isinstance(node, (tuple, list, curry.Values)):
      children = node
    elif isinstance(node, curry.Data) and node.args:
      children = node.args
    else:
      memo[id(node)] = node
      continue
    if ready:
      args = [memo[id(x)] for x in children]
      if isinstance(node, curry.Values):
        if len(args) > 1:
          distinct = {}
          for item in args:
            if id(item) not in keys:
              keys[id(item)] = curry.show(item)
            distinct[keys[id(item)]] = item
          args = [distinct[k] for k in sorted(distinct)]
        memo[id(node)] = node.symbol.module[node.symbol.name](args)
      elif isinstance(node, curry.Data):
        memo[id(node)] = node.symbol.module[node.symbol.name](*args)
      else:
        memo[id(node)] = tuple(args) if isinstance(node, tuple) else args
    else:
      stack.append((node, True))
      stack.extend((x, False) for x in children)
  return memo[id(value)]


def _show(value, assignment=None):
  return curry.show(_instance(value, assignment or {}))


def _apply(goal, args):
  return goal(*args) if args else goal


def _free(goal, domains, mask):
  # A free Bool cannot be bound to failure. Fix just the failed positions
  # and leave all other coordinates open in each such slice.
  args = [d[FAILED] if fail else curry.free() for d, fail in zip(domains, mask)]
  for value, bindings in curry.solve(_apply(goal, args)):
    parts = [None if fail else bindings[x] for x, fail in zip(args, mask)]
    for world, assignment in _covered(parts, domains):
      yield world, _show(value, assignment)


def _choices(goal, domains):
  # Share (tag, argument), not two independent choices. Reading the tag
  # after the result does not force an unused argument, even failed.
  prelude = curry.import_('Prelude')
  keys = [tuple(d) for d in domains]
  pairs = [curry.choice(*enumerate(d.values())) if len(d) > 1
           else curry.term((0, next(iter(d.values())))) for d in domains]
  args = [prelude.snd(pair) for pair in pairs]
  tags = [prelude.fst(pair) for pair in pairs]
  for value, indices in curry.eval((goal(*args), tags)):
    yield tuple(k[i] for k, i in zip(keys, indices)), _show(value)


def _schedule(module, name, ints, failed, schedule, report, seconds, fact):
  goal = module[name]
  domains = [_domain(module, p, ints, failed)
             for p in _parameters(goal.symbol.signature)]
  ground = {}

  def record(kind, mode, world, expected, found, **detail):
    report['violations'].append(dict(program=report['program'], kind=kind,
        mode=mode, world=world, schedule=schedule, expected=expected,
        found=found, **detail))

  def collect(mode, world, stream):
    report['runs'] += 1
    deadline = monotonic() + seconds
    answers = set()
    try:
      # Check on each pull, including exhaustion. The native step limit
      # bounds a pull even when no value reaches Python.
      for answer in stream:
        if monotonic() >= deadline:
          raise curry.EvaluationTimeout()
        answers.add(answer)
      if monotonic() >= deadline:
        raise curry.EvaluationTimeout()
      return answers
    except (control.E_TERMINATE, curry.EvaluationTimeout,
            curry.SuspensionError) as exc:
      record('NO RESULT', mode, world, None, None, reason=type(exc).__name__)
      return None

  def compare(mode, world, expected, found):
    if found - expected:
      record('UNSOUND', mode, world, sorted(expected), sorted(found))
    if expected - found:
      record('INCOMPLETE', mode, world, sorted(expected), sorted(found))

  first = report['first_ground']
  for world in product(*domains):
    args = [d[v] for d, v in zip(domains, world)]
    values = collect('ground', world, map(_show, curry.eval(_apply(goal, args))))
    if values is None:
      continue
    baseline = first.setdefault(world, values)
    if baseline != values:
      record('GROUND', 'ground', world, sorted(baseline), sorted(values))
    stated = fact(world) if fact else None
    if stated is not None:
      ground[world] = set(stated)
      compare('ground', world, ground[world], values)
    else:
      ground[world] = values
    report['reference'].setdefault(world, ground[world])

  if not domains:
    return
  for mode in ('free', 'choice'):
    opened = {}
    masks = product((False, True), repeat=len(domains)) if failed and mode == 'free' else [
        (False,) * len(domains)]
    for mask in masks:
      pattern = tuple(FAILED if f else '*' for f in mask)
      stream = _free(goal, domains, mask) if mode == 'free' else _choices(goal, domains)
      answers = collect(mode, pattern, stream)
      if answers is None:
        continue  # A truncated stream is not evidence of missing answers.
      opened[mask] = {}
      for world, value in answers:
        opened[mask].setdefault(world, set()).add(value)
    for world, expected in ground.items():
      mask = tuple(mode == 'free' and v == FAILED for v in world)
      if mask not in opened:
        continue
      found = opened[mask].get(world, set())
      compare(mode, world, expected, found)


def check_many(module, names, *, ints=None, failed=False, steps=STEPS,
               seconds=SECONDS, jit='off', facts=None):
  """Check goals serially. facts[name](world) gives the expected strings
  (empty for failure), or None to compare with this schedule's ground run.
  """
  if steps <= 0:
    raise ValueError('steps must be positive')
  if not isfinite(seconds) or seconds <= 0:
    raise ValueError('seconds must be finite and positive')
  if facts is None:
    facts = _REFERENCES.get(Path(module).resolve(), {})
  reports = {name: dict(program=name, reference={}, first_ground={}, runs=0, violations=[])
             for name in names}
  # Keep solve's typed conversion and Var identities. Its evaluator has a
  # native per-search step limit but solve has no keyword for that limit.
  bounded = partial(evaluator.evaluate, steplimit=steps)
  for search, rotation in SCHEDULES:
    tick = 'steps:%d' % rotation
    curry.reset(search=search, rotation=tick, jit=jit, interpret='all')
    loaded = curry.import_(str(module))
    with patch.object(evaluator, 'evaluate', bounded):
      for name, report in reports.items():
        report['program'] = curry.info(loaded).name + '.' + name
        _schedule(loaded, name, ints, failed, search + '/' + tick, report,
                  seconds, facts.get(name))
  for report in reports.values():
    del report['first_ground']
    report['reference'] = [dict(world=w, values=sorted(v))
                           for w, v in report['reference'].items()]
  return reports


def check(module, goal, **options):
  return check_many(module, [goal], **options)[goal]


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('module')
  parser.add_argument('goal')
  parser.add_argument('--ints', nargs=2, type=int, metavar=('LOW', 'HIGH'))
  parser.add_argument('--failed', action='store_true')
  parser.add_argument('--steps', type=int, default=STEPS)
  parser.add_argument('--seconds', type=float, default=SECONDS)
  parser.add_argument('--jit', choices=('off', 'eager'), default='off')
  parser.add_argument('--json', action='store_true')
  args = parser.parse_args(argv)
  report = check(args.module, args.goal, ints=args.ints, failed=args.failed,
                 steps=args.steps, seconds=args.seconds, jit=args.jit)
  if args.json:
    print(json.dumps(report))
  elif report['violations']:
    for row in report['violations']:
      print('{program} {world} {schedule} {mode}: {kind} expected {expected} '
            'found {found}'.format(**row), row.get('reason', ''))
  else:
    print('%s: PASS (%d worlds, %d schedules)' %
          (report['program'], len(report['reference']), len(SCHEDULES)))
  return int(bool(report['violations']))


if __name__ == '__main__':
  raise SystemExit(main())
