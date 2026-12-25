"""Standalone API workloads and child driver; needs only Python and curry.

Copy this file to reproduce a candidate without the benchmark harness:
python api_probe.py held-eval --sizes 32,64,128,256 --profile
Input construction and declared result checks are outside each measured
interval, except the first-answer check in the early-close lifecycle.
"""
import argparse
import cProfile
from contextlib import ExitStack
from dataclasses import dataclass
import json
import math
import inspect
import os
from pathlib import Path
import statistics
import tempfile
import time


@dataclass(frozen=True)
class Probe:
  name: str
  entry: str
  axis: str
  sizes: tuple = (16, 32, 64, 128)
  bound: str = 'O(n)'
  output: str = ''
  batch: int = 1
  ratio_limit: float = 0
  control: str = ""
  cache: str = "inherited"

  def prepare(self, size, context):
    return prepare(self.name, size, context)


PROBES = [
    Probe('held-eval', 'eval', 'V'),
    Probe('held-solve', 'solve', 'V'),
    Probe('parse-list', 'parse', 'L', (64, 128, 256, 512), cache='disabled; fresh unannotated literal'),
    Probe('parse-list-warm', 'parse', 'L', (64, 128, 256, 512), cache='enabled; repeated annotated literal'),
    Probe('constructor-ratio', 'ConstructorClass', 'R', ratio_limit=625,
          control='Python dataclass with Int and Float fields; 30 us / 48 ns measured reference'),
    Probe('goal-list-ratio', 'Term', 'L', (64, 128, 256, 512), ratio_limit=1250,
          control='Python list copy; 2 us per element / 1.6 ns measured reference'),
    Probe('qualified-traversal', 'Module', 'L', (32, 64, 128, 256), ratio_limit=2,
          control='identical match traversal with constructor names bound once'),
    Probe('constructor-scalar', 'ConstructorClass', 'R'),
    Probe('term-scalar', 'term', 'R'),
    Probe('goal-list', 'Term', 'L'),
    Probe('module-attribute', 'Module', 'M', (64, 128, 256, 512), bound='O(1)', batch=64),
    Probe('definition-index', 'Symbol.takes_dictionaries', 'M', cache='cold index'),
    Probe('definition-unavailable', 'DefinitionUnavailableError', 'M', cache='missing interface'),
    Probe('definition-rollup', 'Symbol.closure_digest', 'U', cache='indexed; cold graph'),
    Probe('definition-warm', 'CompilationInfo', 'M', bound='O(1)', cache='warm metadata'),
    Probe('instance-check', 'DataClass', 'M', (64, 128, 256, 512), bound='O(1)', batch=64),
    Probe('held-application', 'Term', 'L', (64, 128, 256, 512), bound='O(1)', batch=4),
    Probe('shared-hash', 'Term', 'D', (1, 2, 4, 8)),
    Probe('shared-equality', 'Term', 'D', (1, 2, 4, 8)),
    Probe('values-equality', 'Values', 'A', (8, 16, 32, 64)),
    Probe('constructor-dag', 'ConstructorClass', 'D'),
    Probe('dag-conversion', 'eval', 'D', (1, 2, 4, 8)),
    Probe('dag-hash', 'Data', 'D'),
    Probe('shared-records', 'eval', 'L'),
    Probe('fresh-records', 'eval', 'L', bound='O(n log n)'),
    Probe('choice', 'choice', 'A'),
    Probe('cyclic-let', 'let', 'U'),
    Probe('references', 'ref', 'R'),
    Probe('stream', 'stream', 'A'),
    Probe('early-close', 'Results', 'R'),
    Probe('answer-text', 'Answer', 'V', bound='output-sensitive',
          output='rendered characters'),
    Probe('bindings-text', 'Bindings', 'V', bound='output-sensitive',
          output='rendered characters'),
    Probe('bindings-hash', 'Bindings', 'V'),
    Probe('typeof-defaulted', 'typeof', 'L'),
    Probe('arithmetic', 'Term', 'R'),
    Probe('values-iterate', 'Values', 'A'),
    Probe('values-distinct', 'Values', 'A', bound='O(n log n)'),
    Probe('values-distinct-by', 'Values', 'A', bound='O(n log n)'),
    Probe('char', 'Char', 'R'),
    Probe('term-str', 'Term', 'L', bound='output-sensitive', output='rendered characters'),
    Probe('show-list', 'show', 'L', bound='output-sensitive',
          output='rendered characters'),
    Probe('term-properties', 'Term', 'V'),
    Probe('free', 'free', 'V'),
    Probe('anonymous', 'anonymous', 'V'),
    Probe('metadata', 'symbol', 'R'),
    Probe('modules', 'modules', 'R'),
    Probe('import-loaded', 'import_', 'R'),
    Probe('compile', 'compile', 'R', (1, 2, 4, 8)),
    Probe('save', 'save', 'R', (1, 2, 4, 8)),
    Probe('load', 'load', 'R', (1, 2, 4, 8)),
    Probe('reset', 'reset', 'R', (1, 2, 4, 8)),
]
BY_NAME = {p.name: p for p in PROBES}

SOURCE = r'''
import Sprite.Stream
import Control.SetFunctions
data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula
data P = P Int Float
data Tree = Leaf Int | Fork Tree Tree
data Row = Row Int String [Int]
tower :: Int -> Tree
tower n = if n == 0 then Leaf 7 else let t = tower (n-1) in Fork t t
records :: Int -> [Row]
records n = let name = "alpha" in map (\i -> Row i name [i,i+1]) [1..n]
freshrecs :: Int -> [Row]
freshrecs n = map (\i -> Row i (show i) [i,i+1]) [1..n]
emit :: Int -> IO Int
emit n = mapM_ yield [1..n] >> return n
bag :: Int -> Values Tree
bag n = set0 (Leaf (pick [1..n]))
revbag :: Int -> Values Tree
revbag n = set0 (Leaf (pick (reverse [1..n])))
numbers :: Int -> Values Int
numbers n = set0 (pick [1..n] ? pick [1..n])
lenInt :: [Int] -> Int
lenInt xs = length xs
lenFloat :: [Float] -> Int
lenFloat xs = length xs
pick :: [a] -> a
pick (x:xs) = x ? pick xs
'''


class Context:
  def __init__(self, directory):
    import curry
    self.c = curry
    self.p = curry.import_('Prelude')
    self.directory = Path(directory)
    self._module = None
    self.population = {}
    self.literal_serial = 0
    self.flags = {k: curry.flags[k] for k in
                  ('interpret', 'jit', 'jit_backend', 'rotation', 'inline_budget')}

  @property
  def module(self):
    if self._module is None:
      self._module = self.c.compile(SOURCE, name='ApiSweep')
    return self._module

  def populated(self, n):
    if n not in self.population:
      source = 'data Box = Box Int\n' + '\n'.join(
          'f%d :: Int\nf%d = %d' % (i, i, i) for i in range(n))
      self.population[n] = self.c.compile(source, name='ApiPopulation%d' % n)
    return self.population[n]


def repeat(n, call):
  return [call() for _ in range(n)]


def definition_probe(name, n, ctx):
  c = ctx.c
  if name == 'definition-rollup':
    # A diamond at each level, with no dependencies on Prelude.
    if n not in ctx.population:
      source = 'f0 x = x\nf1 x = f0 x\n' + ''.join(
          'f%d x = f%d (f%d x)\n' % (i, i-1, i-2) for i in range(2, n))
      ctx.population[n] = c.compile(source, name='ApiDigest%d' % n)
    module = ctx.population[n]
    info = c.info(module)
    root = getattr(module, 'f%d' % (n-1)).symbol
    # timed_batch prepares all calls before running any. Give each its own
    # indexed but unvisited graph, even when the batch has several calls.
    from curry.objects import definitions as dd
    index = dd._Index(module)
    def call():
      info._definition_index = index
      return root.closure_digest
    return call, lambda value: require(len(value) == 64)

  module = ctx.populated(n)
  info = c.info(module)
  symbol = module.f0.symbol
  if name == 'definition-index':
    def call():
      vars(info).pop('_definition_index', None)
      return symbol.takes_dictionaries
    return call, lambda value: require(value is False)
  if name == 'definition-unavailable':
    texts = getattr(module, '.icurry')._loaded_generation.texts
    def call():
      interface = texts.pop('.fint')
      try:
        return symbol.definition_digest
      except c.DefinitionUnavailableError as exc:
        return str(exc)
      finally:
        texts['.fint'] = interface
    return call, lambda value: require(module.__name__ in value)

  datatype = info.types['Box']
  def call():
    record = info.compilation
    return ((record.scheme, record.build_digest, record.route, record.route_version,
             record.frontend_version, record.frontend_digest, record.options),
            symbol.definition_digest, symbol.closure_digest, symbol.references,
            symbol.takes_dictionaries, datatype.definition_digest,
            datatype.closure_digest, datatype.references)
  expected = call()
  require(isinstance(info.compilation, c.CompilationInfo) and expected[0] == info.compilation)
  return call, lambda value: require(value == expected)


def prepare(name, n, ctx):
  """Return (timed callable, untimed check, shape metadata)."""
  c, p = ctx.c, ctx.p
  shape = {'size': n}
  check = lambda result: None
  if name in ('held-eval', 'held-solve', 'answer-text', 'bindings-text',
              'bindings-hash', 'term-properties'):
    variables = [c.free('x%d' % i, type='Int') for i in range(n)]
    value = c.term(variables, type='[Int]')
    if name == 'held-eval':
      call = lambda: c.eval(value).one()
      check = lambda result: require(len(result) == n)
    elif name == 'held-solve':
      call = lambda: c.solve(value).one()
      check = lambda result: require(len(result.bindings) == n)
    elif name == 'term-properties':
      call = lambda: (value.symbol, value.args, value.free_vars)
    else:
      answer = c.solve(value).one()
      if name == 'answer-text':
        call = lambda: str(answer)
      elif name == 'bindings-text':
        call = lambda: str(answer.bindings)
      else:
        call = lambda: hash(answer.bindings)
  elif name in ('parse-list', 'parse-list-warm'):
    values = list(range(n))
    if name == 'parse-list':
      ctx.literal_serial += 1
      values[-1] = 100000000 + ctx.literal_serial
    source = '[' + ','.join(map(str, values)) + ']'
    if name == 'parse-list-warm':
      source += ' :: [Int]'
    shape['source_bytes'] = len(source)
    call = lambda: c.parse(source)
  elif name in ('constructor-scalar', 'term-scalar', 'char', 'free', 'references'):
    just = p.Just
    factory = {'constructor-scalar': lambda: just(7),
               'term-scalar': lambda: c.term(7), 'char': lambda: c.Char('x'),
               'free': lambda: c.free(type='Int'),
               'references': lambda: c.ref('x')}[name]
    call = lambda: repeat(n, factory)
  elif name == 'anonymous':
    values = [c.anonymous] * n
    call = lambda: c.term(values, type='[Int]')
  elif name == 'constructor-ratio':
    constructor = ctx.module.P
    call = lambda: [constructor(1, 1.0) for _ in range(n)]
  elif name == 'goal-list-ratio':
    values, goal = [float(i) for i in range(n)], ctx.module.lenFloat
    call = lambda: goal(values)
  elif name == 'qualified-traversal':
    call, check = traversal(n, ctx, qualified=True)
  elif name == 'goal-list':
    values, goal = list(range(n)), ctx.module.lenInt
    call = lambda: goal(values)
  elif name in ('module-attribute', 'instance-check'):
    module = ctx.populated(n)
    if name == 'module-attribute':
      call = lambda: module.Box
    elif name == 'instance-check':
      value = module.Box(1)
      call = lambda: isinstance(value, module.Box)
  elif name == 'modules':
    call = lambda: repeat(n, lambda: tuple(c.modules))
  elif name == 'held-application':
    value, apply = c.term(list(range(n))), p.id
    call = lambda: apply(value)
  elif name in ('shared-hash', 'shared-equality',
                'constructor-dag', 'dag-conversion', 'dag-hash'):
    m = ctx.module
    fork, leaf = m.Fork, m.Leaf
    def build(application=False):
      t = p.id(leaf(7)) if application else leaf(7)
      for _ in range(n):
        t = fork(t, t)
      return t
    application = int(name.startswith('shared-'))
    shape.update(unique_nodes=n + 2 + application,
                 edges=2 * n + 1 + application, expanded_leaves=2 ** n,
                 graph='output' if name in ('constructor-dag', 'dag-conversion') else 'input')
    if name == 'constructor-dag':
      call = build
    elif name == 'dag-conversion':
      goal = m.tower(n)
      call = lambda: c.eval(goal).one()
    else:
      value = build(name.startswith('shared-'))
      if name == 'shared-equality':
        other = build(True)
        call = lambda: value == other
        check = lambda result: require(result is True)
      else:
        call = lambda: hash(value)
  elif name in ('shared-records', 'fresh-records', 'stream'):
    m = ctx.module
    f = {'shared-records': m.records, 'fresh-records': m.freshrecs,
         'stream': m.emit}[name]
    goal = f(n)
    if name == 'stream':
      def call():
        stream = c.stream(goal)
        try:
          result = list(stream)
          return result, stream.result
        finally:
          stream.close()
      check = lambda result: require(result == (list(range(1, n + 1)), n))
    else:
      call = lambda: c.eval(goal).one()
      check = lambda result: require(len(result) == n)
  elif name == 'choice':
    values = tuple(range(n))
    call = lambda: c.choice(*values)
  elif name == 'cyclic-let':
    refs = [c.ref('x%d' % i) for i in range(n)]
    cons = p[':']
    bindings = {'x%d' % i: cons(1, refs[(i + 1) % n]) for i in range(n)}
    call = lambda: c.let(refs[0], **bindings)
  elif name == 'early-close':
    # Build fresh search objects outside the timer; time first demand and close.
    results = [c.eval(c.choice(1, 2)) for _ in range(n)]
    def call():
      for result in results:
        with result:
          require(next(result) in (1, 2))
    check = lambda result: require(all(list(r) == [] for r in results))
  elif name in ('typeof-defaulted', 'show-list', 'term-str'):
    value = c.term(list(range(n)))
    call = (lambda: c.typeof(value, defaulted=True)) if name == 'typeof-defaulted' \
           else (lambda: str(value)) if name == 'term-str' else (lambda: c.show(value))
  elif name == 'arithmetic':
    value = c.term(7, type='Int')
    call = lambda: repeat(n, lambda: (value + 1, 1 + value, value - 1,
        1 - value, value * 2, 2 * value, value // 2, 20 // value,
        value % 2, 20 % value, -value))
  elif name in ('values-equality', 'values-iterate'):
    m = ctx.module
    left = c.eval(m.bag(n)).one()
    require(len(left) == n)
    if name == 'values-equality':
      right = c.eval(m.revbag(n)).one()
      call = lambda: left == right
      check = lambda result: require(result is True)
    else:
      call = lambda: (list(left), len(left), bool(left), -1 in left)
  elif name in ('values-distinct', 'values-distinct-by'):
    sf = c.import_('Control.SetFunctions')
    values = c.eval(ctx.module.numbers(n)).one()
    descending = name == 'values-distinct-by'
    goal = sf.distinctValuesBy(p['>='], values) if descending else sf.distinctValues(values)
    call = lambda: c.eval(goal).one()
    check = lambda result: require(result == sorted(range(1, n + 1), reverse=descending))
  elif name.startswith('definition-'):
    call, check = definition_probe(name, n, ctx)
  elif name == 'metadata':
    ctx.module
    call = lambda: repeat(n, lambda: (c.symbol('ApiSweep.Leaf'),
        c.type('ApiSweep.Tree'), c.info(ctx.module)))
  elif name == 'import-loaded':
    call = lambda: repeat(n, lambda: c.import_('Prelude'))
  elif name == 'compile':
    call = lambda: repeat(n, lambda: c.compile('f :: Int\nf = 1'))
  elif name in ('save', 'load'):
    if not hasattr(ctx, 'saved_module'):
      ctx.saved_module = c.compile('f :: Int\nf = 1', name='ApiSaved')
    m = ctx.saved_module
    path = ctx.directory / 'ApiSaved.so'
    if name == 'save':
      call = lambda: repeat(n, lambda: c.save(m, path))
    else:
      if not path.exists():
        c.save(m, path)
        c.reset(**ctx.flags)
        c.load(path)
      call = lambda: repeat(n, lambda: c.load(path))
  elif name == 'reset':
    call = lambda: repeat(n, lambda: c.reset(**ctx.flags))
  else:
    raise ValueError(name)
  return call, check, shape


@dataclass
class PlainRecord:
  integer: int
  floating: float


def traversal(n, ctx, qualified):
  m = ctx.module
  Not, And, Or, T = m.Not, m.And, m.Or, m.T
  def build(k):
    return T if k == 1 else And(build(k // 2), build(k - k // 2))
  value = ctx.c.eval(build(n)).one()
  def count_q(v):
    match v:
      case m.Not(x): return 1 + count_q(x)
      case m.And(x, y): return 1 + count_q(x) + count_q(y)
      case m.Or(x, y): return 1 + count_q(x) + count_q(y)
      case _: return 1
  def count_c(v):
    match v:
      case Not(x): return 1 + count_c(x)
      case And(x, y): return 1 + count_c(x) + count_c(y)
      case Or(x, y): return 1 + count_c(x) + count_c(y)
      case _: return 1
  count = count_q if qualified else count_c
  return lambda: count(value), lambda result: require(result == 2 * n - 1)


def prepare_control(probe, n, ctx):
  if probe.name == 'constructor-ratio':
    return lambda: [PlainRecord(1, 1.0) for _ in range(n)], lambda r: require(len(r) == n), {}
  if probe.name == 'goal-list-ratio':
    values = [float(i) for i in range(n)]
    return lambda: values.copy(), lambda r: require(r == values), {}
  if probe.name == 'qualified-traversal':
    call, check = traversal(n, ctx, qualified=False)
    return call, check, {}
  raise ValueError('no control: ' + probe.name)


MIN_SAMPLE_SECONDS = 0.0002


def sample_floor(resolution):
  return max(MIN_SAMPLE_SECONDS, 100 * resolution)


def next_batch(batch, elapsed, floor):
  # Calibrate for twice the floor, leaving room for ordinary timing variation.
  return max(batch + 1, math.ceil(batch * 2 * floor / max(elapsed, 1e-12)))


def timed_batch(factory, batch):
  calls = [factory() for _ in range(batch)]
  start = time.perf_counter()
  results = [call() for call, _, _ in calls]
  elapsed = time.perf_counter() - start
  for value, (_, check, shape) in zip(results, calls):
    check(value)
  return elapsed, results[-1], shape


def measure_point(factory, initial_batch, repeat_count, warmup, resolution):
  floor = sample_floor(resolution)
  batch = initial_batch
  calibration = []
  while True:
    elapsed, _, _ = timed_batch(factory, batch)
    calibration.append(dict(batch=batch, elapsed=elapsed))
    if elapsed >= 2 * floor:
      break
    batch = next_batch(batch, elapsed, floor)
    if batch > 1000000:
      raise ValueError('timer calibration exceeded batch limit')
  raw, warm = [], []
  # A fast sample is rejected, never fitted; recalibrate and restart the point.
  for attempt in range(4):
    raw, warm = [], []
    for i in range(warmup + repeat_count):
      elapsed, result, shape = timed_batch(factory, batch)
      if elapsed < floor:
        calibration.append(dict(batch=batch, elapsed=elapsed, rejected=True))
        batch = next_batch(batch, elapsed, floor)
        break
      (warm if i < warmup else raw).append(elapsed)
    else:
      samples = [t / batch for t in raw]
      return dict(shape, samples=samples, median=statistics.median(samples),
                  first=calibration[0]['elapsed'] / calibration[0]['batch'],
                  warmup=[t / batch for t in warm], batch=batch,
                  batch_samples=raw, timer_resolution=resolution,
                  sample_floor=floor, calibration=calibration), result
  raise ValueError('quantized sample after calibration')


def require(condition):
  if not condition:
    raise AssertionError('API probe result check failed')


def label(code):
  if isinstance(code, str):
    return None
  path = Path(code.co_filename).as_posix()
  if '/curry/' not in path:
    return None
  # Source-relative identifiers only, never an installation path.
  return 'src/python/' + path.split('/curry/', 1)[1] + ':' + \
         str(code.co_firstlineno) + ':' + code.co_name


def count_definitions(stack, counts):
  from curry import inspect as inspection
  from curry.objects import definitions as dd
  from unittest.mock import patch

  def wrap(owner, attr):
    original = getattr(owner, attr)
    key = 'definition:' + attr
    counts[key] = 0
    def counted(*args, **kwargs):
      counts[key] += 1
      return original(*args, **kwargs)
    stack.enter_context(patch.object(owner, attr, counted))

  wrap(inspection, '_is_placeholder')
  wrap(dd, '_instance_head')
  wrap(dd, 'compilation')
  wrap(dd, 'metadata')
  wrap(dd, '_record')
  wrap(dd._Node, 'edges')


def profile(probe, n, ctx, control=False):
  runs = []
  for _ in range(2):
    call, check, _ = prepare_control(probe, n, ctx) if control else probe.prepare(n, ctx)
    profiler = cProfile.Profile()
    before = dict(ctx.c.stats()).get('steps', 0)
    # Count actual suffix bytes copied by this lexer path, not just calls.
    # Instrument only the untimed confirmation and restore on every exit.
    from curry.utility.readcurry import lex
    original = lex.tokenize_number
    suffix_bytes = 0
    counts_suffix = (probe.name == 'parse-list' and
                     're.match(NUMBER, text[i:])' in inspect.getsource(original))
    def counted_number(text, i, iend):
      nonlocal suffix_bytes
      if counts_suffix:
        suffix_bytes += len(text) - i
      return original(text, i, iend)
    if probe.name == 'parse-list':
      lex.tokenize_number = counted_number
    calls = {}
    try:
      with ExitStack() as stack:
        if probe.name.startswith('definition-'):
          count_definitions(stack, calls)
        value = profiler.runcall(call)
    finally:
      lex.tokenize_number = original
    after = dict(ctx.c.stats()).get('steps', 0)
    check(value)
    # Count callees, including builtins and the Python controls. Never depend
    # on a caller frame (comprehensions are inlined starting with 3.12).
    total = 0
    for entry in profiler.getstats():
      total += entry.callcount
      key = label(entry.code)
      if key:
        calls[key] = calls.get(key, 0) + entry.callcount
        if entry.code.co_qualname in ('TypedProblem.__init__', 'Problem._enter_lit'):
          calls[entry.code.co_qualname] = entry.callcount
    if suffix_bytes:
      calls[label(original.__code__) + ':suffix-bytes'] = suffix_bytes
    runs.append({'calls': calls, 'total': total, 'steps': after - before})
  result = {'size': n, 'runs': runs}
  if probe.output:
    result['output_size'] = len(value)
  return result


def mode(ctx):
  from curry.backends.cxx import jit
  from curry import config
  import subprocess
  backend = jit.backend(ctx.c._interpreter_)
  version = 'none'
  if backend == 'llvm':
    import llvmlite
    from llvmlite import binding
    version = llvmlite.__version__ + '/LLVM-' + '.'.join(map(str, binding.llvm_version_info))
  elif backend == 'cxx':
    result = subprocess.run([str(config.cxx_tool()), '--version'],
                            capture_output=True, text=True, timeout=30)
    version = result.stdout.splitlines()[0] if result.returncode == 0 else 'unknown'
  return dict(ctx.flags, jit_backend=backend or 'none', jit_version=version,
              search=ctx.c.flags['search'],
              jit_threshold=os.environ.get('SPRITE_JIT_THRESHOLD', '100'))


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('probe', choices=BY_NAME)
  parser.add_argument('--sizes', help='comma-separated sizes')
  parser.add_argument('--repeat', type=int, default=5)
  parser.add_argument('--warmup', type=int, default=1)
  parser.add_argument('--profile', action='store_true')
  parser.add_argument('--work-only', action='store_true')
  args = parser.parse_args(argv)
  probe = BY_NAME[args.probe]
  sizes = tuple(map(int, args.sizes.split(','))) if args.sizes else probe.sizes
  if args.repeat < 1 or args.warmup < 0 or len(sizes) < 2 or min(sizes) < 1:
    parser.error('use positive sizes and repeats, and nonnegative warm-up')
  if probe.name == 'parse-list':
    os.environ['SPRITE_CACHE_FILE'] = ''
  if probe.name == 'definition-rollup':
    # Keep the compiler from expanding the shared paths during setup.
    import curry
    curry.reset(inline_budget=0)
  with tempfile.TemporaryDirectory(prefix='api-sweep-') as directory:
    if probe.name == 'parse-list-warm' and not os.environ.get('SPRITE_CACHE_FILE'):
      os.environ['SPRITE_CACHE_FILE'] = str(Path(directory) / 'icurry.db')
    ctx = Context(directory)
    report = {'mode': mode(ctx), 'points': [], 'work': []}
    resolution = time.get_clock_info('perf_counter').resolution
    report['cache'] = dict(policy=probe.cache,
                           icurry_enabled=bool(os.environ.get('SPRITE_CACHE_FILE')))
    if args.work_only:
      for n in sizes:
        call, check, _ = probe.prepare(n, ctx)
        check(call())
        report['work'].append(profile(probe, n, ctx))
        if probe.ratio_limit:
          report.setdefault('control_work', []).append(profile(probe, n, ctx, True))
      print(json.dumps(report))
      return 0
    for index, n in enumerate(sizes):
      population_before = len(ctx.c.modules)
      factory = lambda: probe.prepare(n, ctx)
      control_factory = lambda: prepare_control(probe, n, ctx)
      # Alternate side order across sizes to avoid always favoring one side.
      control = None
      if probe.ratio_limit and index % 2:
        control, _ = measure_point(control_factory, 1, args.repeat, args.warmup, resolution)
      point, result = measure_point(factory, probe.batch, args.repeat, args.warmup, resolution)
      point['module_populations'] = [population_before, len(ctx.c.modules)]
      if probe.output:
        point['output_size'] = len(result)
      if probe.ratio_limit:
        if control is None:
          control, _ = measure_point(control_factory, 1, args.repeat, args.warmup, resolution)
        point['control'] = control
        point['comparison_ratio'] = point['median'] / control['median']
      report['points'].append(point)
    if args.profile:
      report['work'] = [profile(probe, n, ctx) for n in sizes[-2:]]
      if probe.ratio_limit:
        report['control_work'] = [profile(probe, n, ctx, True) for n in sizes[-2:]]
    print(json.dumps(report))
  return 0


if __name__ == '__main__':
  raise SystemExit(main())
