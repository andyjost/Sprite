"""Scaling analysis and orchestration for the API suite.

Project-owned workloads use the existing bounded process runner and records.
No runtime instrumentation or optional dependency is required.
"""
import ast
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time

from . import ROOTDIR, TESTDIR, measure, records
from .api_probe import PROBES, BY_NAME

DATA = Path(TESTDIR) / 'data' / 'benchmarks'
CHILD = Path(__file__).with_name('api_probe.py')


def exponent(sizes, values):
  if len(sizes) != len(values) or len(sizes) < 2:
    raise ValueError('fit needs matching sizes and values')
  if any(x <= 0 or not math.isfinite(x) for x in (*sizes, *values)):
    raise ValueError('fit needs finite positive values')
  xs, ys = [math.log(n) for n in sizes], [math.log(t) for t in values]
  xbar, ybar = statistics.mean(xs), statistics.mean(ys)
  denominator = sum((x - xbar) ** 2 for x in xs)
  if not denominator:
    raise ValueError('fit needs distinct sizes')
  return sum((x - xbar) * (y - ybar) for x, y in zip(xs, ys)) / denominator


def expected(bound, n):
  if bound == 'O(1)':
    return 1.0
  if bound in ('O(n)', 'output-sensitive'):
    return float(n)
  if bound == 'O(n log n)':
    return n * math.log2(max(2, n))
  raise ValueError('unknown bound: ' + bound)


def analyze(points, bound):
  sizes = [p['size'] for p in points]
  values = [p['median'] for p in points]
  # For output-sensitive probes fit against the measured output volume.
  axis = [p['output_size'] for p in points] if bound == 'output-sensitive' else sizes
  allowed = [expected(bound, n) for n in axis]
  p = exponent(axis, values)
  limit = exponent(axis, allowed)
  ratios = [b / a for a, b in zip(values, values[1:])]
  allowance = allowed[-1] / allowed[-2]
  return dict(exponent=p, bound_exponent=limit, ratios=ratios,
              last_allowed_ratio=allowance, fit_sizes=axis,
              flagged=p > limit + 0.2 or ratios[-1] > 2 * allowance)


def public_names(stub):
  """Exports plus the public signatures declared on exported classes."""
  tree = ast.parse(stub)
  exports = None
  for node in tree.body:
    if isinstance(node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == '__all__' for t in node.targets):
      exports = set(ast.literal_eval(node.value))
  if exports is None:
    raise ValueError('installed stub has no literal __all__')
  names = set(exports)
  for node in tree.body:
    if isinstance(node, ast.ClassDef) and node.name in exports:
      for member in node.body:
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
          name = member.name
        elif isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name):
          name = member.target.id
        else:
          continue
        if not name.startswith('_') or name.startswith('__'):
          names.add(node.name + '.' + name)
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
      if isinstance(node.annotation, ast.Name) and node.annotation.id == 'TypeAlias':
        names.add(node.target.id)
  return names


def check_inventory(stub, inventory):
  names = public_names(stub)
  missing = names - inventory.keys()
  if missing:
    raise ValueError('API inventory missing: ' + ', '.join(sorted(missing)))
  for name in names:
    entry = inventory[name]
    if entry.get('status') not in ('tested', 'deferred', 'exempt'):
      raise ValueError('invalid inventory status: ' + name)
    if entry['status'] == 'tested':
      if not entry.get('probes') or any(p not in BY_NAME for p in entry['probes']):
        raise ValueError('inventory has no valid probe: ' + name)
    elif not entry.get('reason'):
      raise ValueError('inventory needs a reason: ' + name)
  return {name: inventory[name] for name in sorted(names)}


def check_bounds(table):
  if set(table) != set(BY_NAME):
    raise ValueError('bounds table must name every probe exactly once')
  for name, row in table.items():
    if row.get('bound') != BY_NAME[name].bound:
      raise ValueError('bound differs from declaration: ' + name)
    if row.get('status') not in ('met', 'known'):
      raise ValueError('invalid bound status: ' + name)
    if row['status'] == 'known' and (type(row.get('issue')) is not int or row['issue'] <= 0):
      raise ValueError('known defect needs an issue number: ' + name)
  return table


def work_evidence(work, bound):
  """Find repeatable counts whose growth violates the declared bound.

  Keep counts from both independent preparations. A five-percent tolerance
  admits small cache bookkeeping changes; counts below 64 are not evidence.
  The two sizes must share a function, so unrelated call totals cannot prove
  a traversal defect. Native steps are also eligible.
  """
  if len(work) != 2:
    return []
  small, large = work
  axis = 'output_size' if bound == 'output-sensitive' else 'size'
  if small.get(axis, 0) <= 0 or large.get(axis, 0) <= small[axis]:
    return []
  growth = large[axis] / small[axis]
  allowance = expected(bound, large[axis]) / expected(bound, small[axis])
  maps = [dict(r['calls'], **{'runtime:steps': r['steps']})
          for w in work for r in w['runs']]
  if len(maps) != 4:
    return []
  evidence = []
  for function in set.intersection(*(set(m) for m in maps)):
    a, b, c, d = [m[function] for m in maps]
    if min(a, b) < 64:
      continue
    stable = max(a, b) <= 1.05 * min(a, b) and max(c, d) <= 1.05 * min(c, d)
    ratio = statistics.median([c, d]) / statistics.median([a, b])
    if stable and ratio > allowance * growth ** 0.2:
      evidence.append(dict(function=function, sizes=[small['size'], large['size']],
                           counts=[[a, b], [c, d]], ratio=ratio))
  return sorted(evidence, key=lambda e: (-e['ratio'], -e['counts'][1][0]))


def verdict(first, second, evidence, row):
  if not first['flagged']:
    return 'met'
  if second is None or not second['flagged']:
    return 'not-repeated'
  if not evidence:
    return 'candidate'
  return 'known' if row['status'] == 'known' else 'new-defect'


def identity(meta, workload):
  """Readable stable series identity shared by history keys and charts."""
  return records.api_identity(dict(meta, api_workload=workload))


def toolchain(home, compiler):
  """Public build facts, without compiler paths or installation names."""
  result = {'compiler': compiler or 'unavailable'}
  for name in ('frontend_version', 'currylib_version', 'frontend_subdir',
               'cxx_flavor', 'cxx_gc', 'cxx_gc_write_counters'):
    try:
      value = (Path(home) / 'sysconfig' / name).read_text().strip()
    except OSError:
      raise ValueError('missing API toolchain setting: ' + name) from None
    if not value:
      raise ValueError('empty API toolchain setting: ' + name)
    result[name] = value
  return result


def run(args, settings, programs):
  if args.backend != ['cxx']:
    raise ValueError('the api suite supports only cxx')
  if args.variant or args.strict_inline_budget:
    raise ValueError('api does not support --variant or --strict-inline-budget')
  # The selected installation, not the source stub, defines the inventory.
  stub_path = Path(settings.sprite_home) / 'python' / 'curry' / '__init__.pyi'
  inventory = check_inventory(stub_path.read_text(),
                              json.loads((DATA / 'api-inventory.json').read_text()))
  bounds = check_bounds(json.loads((DATA / 'api-bounds.json').read_text()))
  start = time.monotonic()
  deadline = start + (115 if args.quick else 590)
  meta = settings.metadata()
  meta['api_toolchain'] = toolchain(settings.sprite_home, meta['compiler'])
  meta['frontend'] = meta['api_toolchain']['frontend_version']
  meta['api_inventory_digest'] = hashlib.sha256(json.dumps(
      inventory, sort_keys=True).encode()).hexdigest()
  meta['load_start'] = list(os.getloadavg()) if hasattr(os, 'getloadavg') else None
  env = settings.environment('cxx')
  # The suite deliberately records the requested mode; it never forces AOT.
  env['SPRITE_ROTATION'] = 'steps:65536'
  flags = [f for f in env['SPRITE_INTERPRETER_FLAGS'].split(',')
           if not f.startswith('rotation:')]
  env['SPRITE_INTERPRETER_FLAGS'] = ','.join(flags + ['rotation:steps:65536'])
  meta['env'] = {k: env[k] for k in ('SPRITE_INTERPRETER_FLAGS', 'SPRITE_ROTATION')}
  commit = records.commit(ROOTDIR)
  failed = 0
  out = open(args.output, 'a') if args.output else sys.stdout
  log = sys.stderr
  log.write('api: %d probes; raw samples in JSONL; step rotation\n' % len(programs))
  try:
    for index, name in enumerate(programs):
      probe, row = BY_NAME[name], bounds[name]
      sizes = tuple(max(1, n // 2) for n in probe.sizes) if args.quick and probe.sizes[0] > 1 else probe.sizes
      count = min(args.repeat, 3) if args.quick else args.repeat
      samples, windows = [], []
      def window(ns, profiling=False):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
          raise TimeoutError('API suite budget exhausted')
        result = measure.run_command([settings.python, str(CHILD), name,
            '--sizes', ','.join(map(str, ns)), '--repeat', str(count),
            '--warmup', str(args.warmup)] + (['--profile'] if profiling else []),
            env=env, cwd=ROOTDIR, timeout=min(settings.timeout, remaining),
            cap=settings.cap)
        sample = records.sample(result)
        samples.append(sample)
        if result.status != 'ok':
          raise ValueError(result.error)
        report = measure.parse_json(result.stdout)
        if not report or len(report.get('points', [])) != len(ns):
          raise ValueError('API child did not return its curve')
        sample['extra']['api'] = report
        sample['eval_wall'] = report['points'][-1]['median']
        sample['eval_wall_clock'] = 'wall'
        report['analysis'] = analyze(report['points'], probe.bound)
        windows.append(report)
        return report
      error = None
      try:
        first = window(sizes)
        second = window(tuple(2 * n for n in sizes), True) if first['analysis']['flagged'] else None
        evidence = work_evidence(second['work'], probe.bound) if second else []
        state = verdict(first['analysis'], second['analysis'] if second else None, evidence, row)
      except (ValueError, TimeoutError) as exc:
        error, state, evidence = str(exc), 'error', []
      if not samples:
        # Preserve a record for every unrun probe when the overall budget ends.
        record = records.exclusion('api', name, 'cxx', None, error, dict(meta), commit=commit)
        record.update(status='timeout')
      else:
        item_meta = dict(meta)
        if windows:
          item_meta['api_mode'] = windows[0]['mode']
          workload = dict(probe=asdict(probe), sizes=sizes, repeat=count,
                          warmup=args.warmup, driver=hashlib.sha256(CHILD.read_bytes()).hexdigest())
          item_meta['api_workload'] = workload
          item_meta['api_identity'] = identity(item_meta, workload)
        record = records.summarize('api', name, 'cxx',
            item_meta.get('api_identity'), samples[:1], item_meta,
            label=args.label, warmup=args.warmup, commit=commit)
        # The comparison metric is always the first window's largest size.
        record['eval_wall'] = windows[0]['points'][-1]['median'] if windows else None
      if index == 0:
        record['meta']['api_inventory'] = inventory
      record['api'] = dict(probe=asdict(probe), verdict=state, windows=windows,
                           evidence=evidence, bound_record=row,
                           confirmation_processes=samples[1:],
                           reproducer='tests/lib/benchmarks/api_probe.py ' + name +
                           ' --sizes ' + ','.join(map(str, (2 * n for n in sizes))) +
                           ' --repeat ' + str(count) + ' --warmup ' + str(args.warmup) +
                           ' --profile')
      if error or state == 'new-defect':
        record.update(status='fail', error=error or 'new API scaling defect')
        failed += 1
      # A surviving candidate without work evidence remains explicitly unresolved.
      record['meta']['load_end'] = list(os.getloadavg()) if hasattr(os, 'getloadavg') else None
      records.write(out, record)
      out.flush()
      curves = '; '.join('p=%.3f last=%.2fx' % (w['analysis']['exponent'],
                            w['analysis']['ratios'][-1]) for w in windows)
      log.write('%-22s %-13s %s%s\n' % (name, state, curves, ': ' + error if error else ''))
      log.flush()
  finally:
    if out is not sys.stdout:
      out.close()
  log.write('api: %d probes, %d failures, %.2f seconds\n' %
            (len(programs), failed, time.monotonic() - start))
  return int(bool(failed))
