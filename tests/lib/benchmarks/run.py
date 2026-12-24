'''
The run command: runs the items of a suite and writes one record per item.

The records go to standard output, or to the file of -o (appended); the
progress table goes to standard error.  When perf is available, every item
whose measured repetitions succeeded gets one more repetition under perf,
which counts the instructions (see measure.py); --no-perf leaves it out.
An item that cannot run on this machine (Item.unavailable: a tool of the
applications suite is missing) is skipped: its row says why, and no record
is written. An unavailable source preprocessor instead writes an excluded
record, so the baseline retains the reason and eligible coverage.
A run that times out ends the repetitions of its item, so a
program past the limit costs one timeout, not one per repetition; the
record holds that sample.
'''

import argparse, os, shutil, sys, tempfile
from . import BACKENDS, CURRYDIR, DEFAULT_SPRITE_HOME, OPPONENTS, ROOTDIR
from . import SUITES
from . import aot, measure, records, suites

__all__ = ['main', 'parse_args', 'parse_cap']

COLUMNS = '%-10s %-16s %-7s %-13s %9s %9s %9s %8s %10s %9s  %s'
HEADINGS = (
    'suite', 'program', 'backend', 'variant', 'wall', 'cpu', 'eval', 'rss_mb'
  , 'steps', 'instr_m', 'status'
  )
EPILOG = '''
Other commands: "compare OLD NEW" compares two record files (see
"compare -h"); "counters FILE" tabulates the scheduler counters of a record
file; "split FILE" tabulates the records of the split suite; "history DIR
FILE..." appends record files to the history of the nightly job (see
"history -h"); "list" lists the programs of a suite.  Records are JSON
Lines; the fields are documented in benchmarks/records.py.  The column
instr_m of the table is the instructions in millions.
'''


def parse_cap(text):
  '''A size in bytes with an optional suffix K, M, or G (binary).'''
  units = {'k': 1024, 'm': 1024 ** 2, 'g': 1024 ** 3}
  text = text.strip().lower()
  factor = units.get(text[-1:], 1)
  digits = text[:-1] if text[-1:] in units else text
  try:
    value = int(digits) * factor
  except ValueError:
    raise argparse.ArgumentTypeError('not a size: %r' % text)
  if value < 0:
    raise argparse.ArgumentTypeError('a size is not negative: %r' % text)
  return value


def parse_env(text):
  '''A NAME=VALUE pair.'''
  name, sep, value = text.partition('=')
  if not sep or not name:
    raise argparse.ArgumentTypeError('not NAME=VALUE: %r' % text)
  return name, value


def parse_args(argv):
  parser = argparse.ArgumentParser(
      prog='run_benchmarks', epilog=EPILOG
    , description='Run a suite of the benchmark harness and write one JSON '
                  'record per program and backend.  Times are in seconds.'
    )
  parser.add_argument(
      'program', nargs='*', metavar='PROGRAM'
    , help='program or item to run (shell-style patterns allowed) '
           '[default: the dissertation programs, or every item of the suite]'
    )
  parser.add_argument(
      '-s', '--suite', choices=SUITES, default='throughput'
    , help='the suite to run [default: throughput]'
    )
  parser.add_argument(
      '-b', '--backend', action='append', choices=BACKENDS + OPPONENTS
    , default=None
    , help='backend to measure; repeat for several; resolvelib, python and '
           'clang are the opponents of the applications suite; python also '
           'runs checked throughput counterparts [default: '
           'cxx; in the applications suite cxx, resolvelib, python]'
    )
  parser.add_argument(
      '--variant', action='append', default=None, metavar='NAME'
    , help='run the items of this variant only (cold, warm, collector=on, '
           'collector=off, whole, 2/0, 50/solvable ...); repeat for several'
    )
  parser.add_argument(
      '-r', '--repeat', type=int, default=None, metavar='N'
    , help='measured repetitions per item [default: throughput 5, compile 3, '
           'import 5, memory 1, split 3, applications 3, community 5, api 5]'
    )
  parser.add_argument(
      '-w', '--warmup', type=int, default=1, metavar='N'
    , help='runs before the measured ones; API retains warm-up samples [default: 1]'
    )
  parser.add_argument(
      '--timeout', type=float, default=600, metavar='SEC'
    , help='kill a run after SEC seconds and record a timeout [default: 600]'
    )
  parser.add_argument(
      '--cap', type=parse_cap, default='6G', metavar='SIZE'
    , help='cap on the address space of a run; suffixes K, M, G; 0 for no '
           'cap [default: 6G]'
    )
  parser.add_argument(
      '--no-perf', action='store_true'
    , help='do not count the instructions: skip the repetition under perf '
           'that follows the measured ones'
    )
  parser.add_argument(
      '--pakcs', metavar='EXE', default=None
    , help='PAKCS executable [default: tools/pakcs of the installation]'
    )
  parser.add_argument(
      '--sprite-home', metavar='DIR', default=None
    , help='Sprite installation [default: $SPRITE_HOME or the staged install/]'
    )
  parser.add_argument(
      '--label', default='', metavar='TEXT'
    , help='a label for the machine or the run, stored in every record'
    )
  parser.add_argument(
      '-e', '--env', action='append', type=parse_env, default=[]
    , metavar='NAME=VALUE'
    , help='set a variable in the environment of every run; repeatable'
    )
  parser.add_argument(
      '-o', '--output', metavar='FILE', default=None
    , help='append the records to FILE [default: standard output]'
    )
  parser.add_argument(
      '-l', '--list', action='store_true'
    , help='list the programs of the suite and exit'
    )
  parser.add_argument(
      '--nightly', action='store_true'
    , help='run the fixed set of the nightly performance job: ten programs '
           '(with the expression item in the compile suite), every item of '
           'the import suite, or the applications at the sizes of the job; '
           'a PROGRAM pattern then selects among them'
    )
  parser.add_argument('--strict-inline-budget', action='store_true',
      help='fail a run when a loaded AOT budget differs or is unknown')
  parser.add_argument('--strict-known', action='store_true',
      help='api suite: fail when a known entry meets its measured bound')
  parser.add_argument('--quick', action='store_true',
      help='api suite: smaller sizes, three samples, under two minutes')
  args = parser.parse_args(argv)
  if args.strict_known and args.suite != 'api':
    parser.error('--strict-known is only for the api suite')
  if args.quick and args.suite != 'api':
    parser.error('--quick is only for the api suite')
  if args.backend is None:
    args.backend = suites.backends_for_suite(args.suite)
  if args.repeat is None:
    args.repeat = suites.DEFAULT_REPEAT[args.suite]
  if args.repeat < 1:
    parser.error('--repeat must be at least 1')
  if args.warmup < 0:
    parser.error('--warmup must not be negative')
  if args.timeout <= 0:
    parser.error('--timeout must be positive')
  return args


def default_pakcs(home):
  '''The PAKCS of the installation, or None.'''
  pakcs = os.path.join(home, 'tools', 'pakcs')
  return pakcs if os.access(pakcs, os.X_OK) else None


def seconds(value):
  return '-' if value is None else '%.3f' % value


def megabytes(value):
  return '-' if value is None else '%.1f' % (value / 1048576.0)


def millions(value):
  return '-' if value is None else '%.1f' % (value / 1e6)


def count(value):
  return '-' if value is None else str(value)


def write_row(stream, record, program_width=16):
  columns = COLUMNS.replace('%-16s', '%%-%ds' % program_width)
  stream.write(columns % (
      record['suite'], record['program'][:program_width], record['backend']
    , record['variant'] or '-', seconds(record['wall']), seconds(record['cpu'])
    , seconds(record['eval_wall']), megabytes(record['peak_rss'])
    , count(record['steps']), millions(record['instructions'])
    , record['status']
    ) + '\n')
  for warning in record['warnings']:
    stream.write('    warning: %s\n' % warning)
  if record['error']:
    stream.write('    %s\n' % record['error'])
  stream.flush()


def write_skip(stream, item, reason, status='skipped', *, program_width=16):
  '''The row of an item that cannot run on this machine.'''
  columns = COLUMNS.replace('%-16s', '%%-%ds' % program_width)
  stream.write(columns % (
      item.suite, item.program[:program_width], item.backend, item.variant or '-'
    , '-', '-', '-', '-', '-', '-', status
    ) + '\n')
  stream.write('    %s\n' % reason)
  stream.flush()


def measure_item(item, repeat, perf):
  '''
  The samples of one item: the warm-up runs (not returned), the measured
  repetitions, and, with ``perf`` and when every measured repetition
  succeeded, one repetition under perf.  A run that times out ends the
  item: a warm-up that timed out is the one sample, and no repetition
  follows a measured one that timed out.
  '''
  validate = getattr(item, 'validate_counterpart', None)
  invalid = validate() if validate else None
  if invalid is not None:
    return [invalid]
  for _ in range(item.warmup()):
    sample = item.measure()
    if sample['status'] == 'timeout':
      return [sample]
  probe = None
  fresh = {}
  def probe_item():
    nonlocal probe
    cmd, env, cwd = item.command()
    try:
      probe = item.settings.probe(cmd, env, cwd)
      if isinstance(item, suites.CacheVariant) and probe is not None:
        # These objects are rebuilt in a different empty directory per run.
        # macOS may report the canonical path of an aliased temp directory.
        workdir = aot.canonical_path(cwd)
        for name, obj in list(probe.items()):
          path = aot.canonical_path(obj['path'])
          try:
            local = os.path.commonpath([path, workdir]) == workdir
          except ValueError: # Different drives on Windows.
            local = False
          if local:
            fresh[name] = item.requested_inline_budget
            del probe[name]
    finally:
      item.cleanup()
  cxx = getattr(item, 'backend', None) == 'cxx'
  if cxx and item.warmup():
    probe_item()
  before = None
  if cxx and not item.warmup():
    _, env, cwd = item.command()
    try:
      # Include application sources as well as the command's search path:
      # application children add their example directory at runtime.
      directories = [ROOTDIR, item.settings.sprite_home, cwd]
      directories.extend(os.path.join(cwd, path)
          for path in env.get('CURRYPATH', '').split(os.pathsep) if path)
      if env.get('SPRITE_CPM_PATH') != '0':
        from curry.config import cpm_path
        directories.extend(cpm_path(cwd))
      before = aot.snapshot(directories)
    finally:
      item.cleanup()
  started = aot.measurement_mark() if cxx and not item.warmup() else None
  samples = []
  for _ in range(repeat):
    samples.append(item.measure())
    if samples[-1]['status'] == 'timeout':
      break
  if perf and all(s['status'] == 'ok' for s in samples):
    samples.append(item.measure(perf=True))
  if cxx:
    if not item.warmup():
      probe_item()
    budgets, warnings = aot.checked_budgets(probe,
        since=started if not item.warmup() else None, before=before)
    if budgets is not None:
      budgets.update(fresh)
      binding_warnings = aot.binding_changes(before)
      if binding_warnings:
        budgets = {name: None for name in budgets}
        warnings = sorted(set(warnings + binding_warnings))
    # Keep paths private to the identity check; records carry no local paths.
    for sample in samples:
      sample['aot_inline_budgets'] = budgets
      sample['aot_object_identities'] = None if probe is None else {
          name: {k: v for k, v in obj.items() if k in ('identity', 'stamp_identity')}
          for name, obj in probe.items()}
    item.aot_probe_warnings = warnings
  return samples


def main(argv=None):
  args = parse_args(sys.argv[1:] if argv is None else argv)
  try:
    programs = suites.select(args.suite, args.program, nightly=args.nightly)
  except ValueError as exc:
    sys.exit('run_benchmarks: %s' % exc)
  if args.list:
    print('\n'.join(programs))
    return 0
  home = args.sprite_home or os.environ.get('SPRITE_HOME') \
                          or DEFAULT_SPRITE_HOME
  if args.suite == 'api':
    perf, source = None, 'not measured: API timing protocol'
  elif args.no_perf:
    perf, source = None, 'not measured: --no-perf'
  else:
    perf, source = measure.perf(), measure.instructions_source()
  settings = suites.Settings(
      home, pakcs=args.pakcs or default_pakcs(home), timeout=args.timeout
    , cap=args.cap or None, env=dict(args.env), label=args.label
    , warmup=args.warmup, perf=perf, instructions_source=source
    )
  if not os.access(settings.sprite_exec, os.X_OK):
    sys.exit(
        'run_benchmarks: sprite-exec not found at %s' % settings.sprite_exec
      )
  if args.suite == 'api':
    from . import api
    try:
      return api.run(args, settings, programs)
    except ValueError as exc:
      sys.exit('run_benchmarks: %s' % exc)
  workdir = tempfile.mkdtemp(prefix='sprite-benchmarks-')
  try:
    try:
      items = suites.build(
          args.suite, programs, args.backend, settings, workdir
        , nightly=args.nightly
        )
    except ValueError as exc:
      sys.exit('run_benchmarks: %s' % exc)
    if args.variant:
      items = [item for item in items if item.variant in args.variant]
      if not items:
        sys.exit('run_benchmarks: no item of the %s suite has a variant in %s'
                 % (args.suite, args.variant))
    meta = settings.metadata()
    commit = records.commit(ROOTDIR)
    out = open(args.output, 'a') if args.output else sys.stdout
    log = sys.stderr
    log.write('programs: %s\n' % CURRYDIR)
    log.write('commit: %s\n' % (commit or 'unknown'))
    log.write('machine: %s, %s cores, %s GiB%s\n' % (
        meta['cpu_model'] or 'unknown processor', meta['cores'] or '?'
      , meta['mem_gb'] if meta['mem_gb'] is not None else '?'
      , ', label %r' % args.label if args.label else ''
      ))
    log.write('instructions: %s%s\n' % (
        source, ', in one repetition after the measured ones' if perf else ''
      ))
    log.write('records: %s\n' % (args.output or 'standard output'))
    program_width = records.program_width([
        {'suite': args.suite, 'program': p} for p in programs
      ])
    columns = COLUMNS.replace('%-16s', '%%-%ds' % program_width)
    log.write(columns % HEADINGS + '\n')
    failures = 0
    covered = excluded = eligible = 0
    completed = []
    pending = []
    def flush_program():
      records.add_ratios(pending)
      for record in pending:
        records.write(out, record)
      out.flush()
      pending.clear()
    try:
      for item in items:
        if pending and pending[0]['program'] != item.program:
          flush_program()
        item_meta = dict(meta)
        if item.backend == 'pakcs':
          item_meta['timeout'] = min(settings.timeout, 60)
        # Use the command's actual environment, including suite overrides.
        _, mode_env, _ = item.command()
        item.cleanup()
        item_meta['env'] = {k: mode_env[k] for k in
            ('SPRITE_INTERPRETER_FLAGS', 'SPRITE_ROTATION') if k in mode_env}
        item_meta['mode'] = settings.mode(mode_env) if item.backend == 'cxx' else {
            'flags': None, 'backend': item.backend, 'llvmlite': None}
        item.requested_inline_budget = (item_meta['mode'].get('flags') or {}).get('inline_budget')
        reason = item.unavailable()
        if reason:
          preprocessor = 'needs the preprocessor ' in reason
          write_skip(log, item, reason, 'excluded' if preprocessor else 'skipped',
                     program_width=program_width)
          if preprocessor:
            record = records.exclusion(
                item.suite, item.program, item.backend, item.variant, reason,
                item_meta, label=settings.label, commit=commit
              )
            pending.append(record)
            excluded += 1
          continue
        eligible += 1
        samples = measure_item(item, args.repeat, perf)
        record = records.summarize(
            item.suite, item.program, item.backend, item.variant, samples
          , item_meta, label=settings.label, warmup=item.warmup(), commit=commit
          )
        if item.backend == 'cxx':
          item_meta['requested_inline_budget'] = (
              item_meta['mode'].get('flags', {}).get('inline_budget'))
          item_meta['aot_inline_budgets'] = [
              s.get('aot_inline_budgets') for s in samples]
          item_meta['aot_probe_warnings'] = getattr(item, 'aot_probe_warnings', [])
          item_meta['aot_adoption_possible'] = aot.adoption_possible(item_meta['mode'])
          item_meta['aot_provenance'] = ('fresh-products'
              if isinstance(item, suites.CacheVariant) else 'untimed-probe')
          budget_messages = aot.record_messages(record)
          record['warnings'].extend(budget_messages)
          if args.strict_inline_budget and budget_messages:
            record.update(status='fail', error='AOT inline budget check failed')
        completed.append(record)
        pending.append(record)
        records.add_ratios(completed)
        write_row(log, record, program_width)
        failures += item.backend == 'cxx' and record['status'] != 'ok'
        covered += record['status'] == 'ok'
      log.write('%d of %d covered, %d excluded\n' % (covered, eligible, excluded))
      records.write_ratios(log, completed)
    finally:
      flush_program()
      if out is not sys.stdout:
        out.close()
  finally:
    shutil.rmtree(workdir, ignore_errors=True)
  return 1 if failures else 0


if __name__ == '__main__':
  sys.exit(main())
