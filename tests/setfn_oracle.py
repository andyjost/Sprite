"""Compare finite worlds of a Curry goal under eight schedules.

  python setfn_oracle.py data/curry/setfn_guarantee/Guarantee.curry xy --json
  python setfn_oracle.py M.curry g --ints -2 2 --failed

Use a monomorphic goal with scalar parameters and finite first-order
observations. Direct Values results ignore copies and order. An ordinary
list is data; use nub . sortValues in Curry for a list representing a set.
check_many owns the interpreter during a sweep; it resets once per schedule.
"""
import argparse
from functools import partial
from itertools import product
import json
from unittest.mock import patch

import curry
from curry.backends.generic.eval import control, evaluator


SCHEDULES = tuple(product(('fair', 'dfs'), (1, 2, 7, 65536)))
FAILED = 'failed'
STEPS = 400000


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
  """Substitute outside variables in a finite answer, preserving sharing."""
  memo = dict(assignment)
  stack = [(value, False)]
  while stack:
    node, ready = stack.pop()
    if id(node) in memo:
      continue
    if isinstance(node, (tuple, list)):
      children = node
    elif isinstance(node, curry.Data) and node.args:
      children = node.args
    else:
      memo[id(node)] = node
      continue
    if ready:
      args = [memo[id(x)] for x in children]
      if isinstance(node, curry.Data):
        memo[id(node)] = node.symbol.module[node.symbol.name](*args)
      else:
        memo[id(node)] = tuple(args) if isinstance(node, tuple) else args
    else:
      stack.append((node, True))
      stack.extend((x, False) for x in children)
  return memo[id(value)]


def _show(value, assignment=None):
  is_set = isinstance(value, curry.Values)
  if is_set:
    value = list(value)
  if assignment:
    value = _instance(value, assignment)
  if is_set:
    return 'Values [' + ','.join(sorted(set(map(curry.show, value)))) + ']'
  return curry.show(value)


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


def _schedule(module, name, ints, failed, schedule, report):
  goal = module[name]
  params = goal.symbol.signature.split(' -> ')[:-1]
  domains = [_domain(module, p, ints, failed) for p in params]
  ground = {}

  def record(kind, mode, world, expected, found, **detail):
    report['violations'].append(dict(program=report['program'], kind=kind,
        mode=mode, world=world, schedule=schedule, expected=expected,
        found=found, **detail))

  def collect(mode, world, stream):
    report['runs'] += 1
    try:
      return set(stream)
    except (control.E_TERMINATE, curry.EvaluationTimeout,
            curry.SuspensionError) as exc:
      record('NO RESULT', mode, world, None, None, reason=type(exc).__name__)
      return None

  for world in product(*domains):
    args = [d[v] for d, v in zip(domains, world)]
    values = collect('ground', world, map(_show, curry.eval(_apply(goal, args))))
    if values is None:
      continue
    ground[world] = values
    baseline = report['reference'].setdefault(world, values)
    if baseline != values:
      record('GROUND', 'ground', world, sorted(baseline), sorted(values))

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
      if found - expected:
        record('UNSOUND', mode, world, sorted(expected), sorted(found))
      if expected - found:
        record('INCOMPLETE', mode, world, sorted(expected), sorted(found))


def check_many(module, names, *, ints=None, failed=False, steps=STEPS):
  """Check named goals in a module (filename or import name), serially."""
  if steps <= 0:
    raise ValueError('steps must be positive')
  reports = {name: dict(program=name, reference={}, runs=0, violations=[])
             for name in names}
  # Keep solve's typed conversion and Var identities. Its evaluator has a
  # native per-search step limit but solve has no keyword for that limit.
  bounded = partial(evaluator.evaluate, steplimit=steps)
  for search, rotation in SCHEDULES:
    tick = 'steps:%d' % rotation
    curry.reset(search=search, rotation=tick, jit='off', interpret='all')
    loaded = curry.import_(str(module))
    with patch.object(evaluator, 'evaluate', bounded):
      for name, report in reports.items():
        report['program'] = curry.info(loaded).name + '.' + name
        _schedule(loaded, name, ints, failed, search + '/' + tick, report)
  for report in reports.values():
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
  parser.add_argument('--json', action='store_true')
  args = parser.parse_args(argv)
  report = check(args.module, args.goal, ints=args.ints, failed=args.failed,
                 steps=args.steps)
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
