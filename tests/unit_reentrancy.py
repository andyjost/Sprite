'''Reentrant host calls obey the same boundary at every Sprite lock.'''
import cytest # from ./lib; must be first
import unittest

CHILD = '''
import cytest, curry, logging, os, signal, sys, tempfile, threading
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
from curry.backends.cxx import llvmjit, curryrtbindings
from curry.toolchain import _productlock
# Guard hangs well below the 120-second child limit.
WAIT = 60
curry.reset(backend='cxx', interpret='all', jit='off')
term = curry.term(7)
'''

class TestReentrancy(cytest.TestCase):
  def child(self, code, timeout=120):
    prelude = 'import faulthandler\nfaulthandler.dump_traceback_later(%r)\n' % max(
        timeout - 5, timeout / 2)
    proc = cytest.run_in_subprocess(prelude + CHILD + code, timeout)
    message = 'child status %s\n%s\n%s' % (proc.returncode, proc.stdout, proc.stderr)
    self.assertEqual(proc.returncode, 0, message)
    self.assertEqual(proc.stdout.splitlines(), ['ok'], message)
    return proc

  @cytest.posix_only('forces a signal inside real term construction')
  def test_signal_during_term_signature_lookup(self):
    for action in ('P.id.signature', 'P["id"].signature',
                   'held.scheme', 'held.signature', 'constructor.scheme',
                   'constructor.signature'):
      with self.subTest(action=action):
        self.child('action = %r\n' % action + '''
P = curry.import_('Prelude')
held, constructor = P.id, P.Just
received = []
def handler(*args):
  try:
    eval(action)
  except curry.ReentrancyError:
    received.append(action)
  else:
    raise AssertionError('metadata entry was accepted')
signal.signal(signal.SIGUSR1, handler)
# The native hook dispatches after acquisition, before returning to the
# signature table. The interrupted operation is ordinary typed construction;
# the stated type keeps it off the cached derivation of a plain integer.
cytest.raw.interp().sigtable._lock._signal_at_transition('acquire', signal.SIGUSR1)
assert curry.eval(curry.term(7, type='Int')).one() == 7
assert received == [action], received
print('ok')
''')

  @cytest.posix_only('forces a signal during signature-table lock acquisition')
  def test_construction_fast_paths_reject_signal_reentry(self):
    for warm in (False, True):
      with self.subTest(warm=warm):
        self.child('warm = %r\n' % warm + '''
from curry.objects import terms
m = curry.compile('data Box = Box Int\\nkeep :: Int -> Int\\nkeep x = x',
                  name='ReviewReentry')
Box, keep = m.Box, m.keep
interp = cytest.raw.interp()
interp._integer_term_plan = None
interp._scalar_list_plans = None
Box.symbol.__dict__.pop('_call_plan', None)
keep.symbol.__dict__.pop('_call_plan', None)
actions = [lambda: Box(1), lambda: keep(1), lambda: curry.term(1),
           lambda: terms.term(interp, 1)]
for values in ([1], [1.0], [True], [curry.Char('x')]):
  actions.extend((lambda values=values: curry.term(values),
                  lambda values=values: terms.term(interp, values)))
if warm:
  for action in actions:
    action()
received = []
def handler(*_):
  try:
    action()
  except curry.ReentrancyError:
    received.append('rejected')
  else:
    raise AssertionError('reentrant construction was accepted')
signal.signal(signal.SIGUSR1, handler)
for action in actions:
  interp.sigtable._lock._signal_at_transition('acquire', signal.SIGUSR1)
  curry.term(7, type='Int')
assert received == ['rejected'] * len(actions), received
# A retired constructor still reports its stale owner before reentrancy.
setattr(m, '.retired', True)
def stale_handler(*_):
  try:
    Box(1)
  except curry.StaleError:
    received.append('stale')
  else:
    raise AssertionError('stale constructor was accepted')
signal.signal(signal.SIGUSR1, stale_handler)
interp.sigtable._lock._signal_at_transition('acquire', signal.SIGUSR1)
curry.term(7, type='Int')
assert received[-1] == 'stale', received
print('ok')
''')

  def test_recursive_logging_drain_terminates(self):
    proc = self.child('''
from curry.utility import locking
records = []
class Handler(logging.Handler):
  def emit(self, record):
    assert not locking._held()
    records.append(record.getMessage())
    # Deliberately unconditional: draining this new record would never end.
    with locking.Lock():
      locking.log(logger, logging.INFO, 'recursive')
logger = logging.getLogger('recursive-drain-test')
logger.setLevel(logging.INFO)
logger.addHandler(Handler())
with locking.Lock():
  locking.log(logger, logging.INFO, 'first')
  locking.log(logger, logging.INFO, 'second')
assert records == ['first', 'second'], records
assert not locking._held()
assert curry.eval(term).one() == 7
print('ok')
''')
    self.assertIn('Sprite logging: suppressed 2 recursive records', proc.stderr)

  def test_empty_release_stays_native(self):
    self.child('''
import sys
from curry.utility import locking
calls = []
def profile(frame, event, arg):
  if event == 'call' and frame.f_code is locking._drain.__code__:
    calls.append('drain')
sys.setprofile(profile)
try:
  with locking.Lock():
    pass
  with locking.holding():
    pass
finally:
  sys.setprofile(None)
assert calls == [], calls
assert locking.check_entry is native._check_reentrancy
print('ok')
''')

  @cytest.posix_only('forces a signal immediately after enqueueing a record')
  def test_signal_during_log_enqueue(self):
    self.child('''
import sys
from curry.utility import locking
records, received = [], []
class Interrupted(BaseException): pass
class Handler(logging.Handler):
  def emit(self, record):
    assert not locking._held()
    records.append(record.getMessage())
logger = logging.getLogger('signal-enqueue-test')
logger.setLevel(logging.INFO)
logger.addHandler(Handler())
def handler(*args):
  received.append('signal')
  try:
    curry.stats()
  except curry.ReentrancyError:
    raise Interrupted()
  raise AssertionError('reentrant entry was accepted')
signal.signal(signal.SIGUSR1, handler)
def profile(frame, event, arg):
  if frame.f_code is locking.log.__code__ and event == 'c_return' \\
      and getattr(arg, '__name__', None) == 'append':
    sys.setprofile(None)
    signal.raise_signal(signal.SIGUSR1)
try:
  with locking.Lock():
    sys.setprofile(profile)
    locking.log(logger, logging.INFO, 'queued')
except Interrupted:
  pass
finally:
  sys.setprofile(None)
assert received == ['signal'], received
assert records == ['queued'], records
assert not locking._held()
print('ok')
''')

  @cytest.posix_only('forces a signal after detaching the drain snapshot')
  def test_signal_at_drain_snapshot(self):
    self.interrupted_drain('snapshot')

  @cytest.posix_only('forces a signal between two deferred records')
  def test_signal_between_drain_records(self):
    self.interrupted_drain('between')

  def interrupted_drain(self, transition):
    self.child('transition = %r\n' % transition + '''
import inspect, re, sys
from curry.utility import locking
records, received, propagated, errors = [], [], [], []
class Handler(logging.Handler):
  def emit(self, record):
    assert not locking._held()
    records.append(record.getMessage())
logger = logging.getLogger('interrupted-drain-test')
logger.setLevel(logging.INFO)
logger.addHandler(Handler())
def handler(*args):
  received.append('signal')
  raise KeyboardInterrupt('interrupted drain')
signal.signal(signal.SIGUSR1, handler)
if hasattr(native, '_signal_at_drain_transition'):
  native._signal_at_drain_transition(transition, signal.SIGUSR1)
else:
  # Round 3: dispatch at snapshot detachment or the next loop iteration,
  # outside the per-record exception handler in both cases.
  lines, first = inspect.getsourcelines(locking._drain)
  step = first + next(i for i, line in enumerate(lines)
      if 'for logger, level, message, args in messages:' in line)
  def profile(frame, event, arg):
    if frame.f_code is locking._drain.__code__ and event == 'c_return' \\
        and arg is locking._set_logs_pending:
      sys.setprofile(None)
      signal.raise_signal(signal.SIGUSR1)
  def trace(frame, event, arg):
    if frame.f_code is locking._drain.__code__ and event == 'line' \\
        and frame.f_lineno == step and records == ['first']:
      sys.settrace(None)
      signal.raise_signal(signal.SIGUSR1)
    return trace
  if transition == 'snapshot': sys.setprofile(profile)
  else: sys.settrace(trace)
with tempfile.TemporaryFile() as diagnostics:
  saved = os.dup(2)
  try:
    os.dup2(diagnostics.fileno(), 2)
    lock = locking.Lock()
    try:
      with lock:
        locking.log(logger, logging.INFO, 'first')
        locking.log(logger, logging.INFO, 'second')
    except KeyboardInterrupt as exc:
      propagated.append(str(exc))
    finally:
      sys.setprofile(None)
      sys.settrace(None)
    if getattr(locking._local, 'draining', False):
      errors.append('drain state remains set')
    # This empty release must notice the retained pending snapshot.
    with lock:
      pass
    original = list(records)
    locking.log(logger, logging.INFO, 'later direct')
    with lock:
      locking.log(logger, logging.INFO, 'later queued')
  finally:
    os.dup2(saved, 2)
    os.close(saved)
  diagnostics.seek(0)
  counts = re.findall(rb'Sprite logging: suppressed ([0-9]+) recursive records',
      diagnostics.read())
if len(original) + sum(map(int, counts)) != 2:
  errors.append(('unaccounted records', original, counts))
if records[-2:] != ['later direct', 'later queued']:
  errors.append(('later logging failed', records))
assert not errors, errors
assert original == [name for name in ('first', 'second') if name in original], original
assert received == ['signal'], received
assert propagated == ['interrupted drain'], propagated
assert not locking._held()
assert curry.eval(term).one() == 7
print('ok')
''')

  @cytest.posix_only('uses a POSIX signal during the worker handoff')
  def test_signal_during_worker_handoff(self):
    for action in ('curry.stats()', 'str(term._node)',
                   'curry.eval(term).one()'):
      with self.subTest(action=action):
        self.child('action = %r\n' % action + '''
from curry.backends.generic.eval.evaluator import Evaluator
curry.reset(backend='cxx', interpret='all', jit='off', stack_limit=65536)
term = curry.term(7)
M = curry.import_('StackGuard')
finish = threading.Event()
received = []
def handler(signum, frame):
  try:
    eval(action)
  except curry.ReentrancyError as exc:
    received.append(str(exc))
  finally:
    finish.set()
signal.signal(signal.SIGUSR1, handler)
def callback():
  sent = False
  for i in range(3000):
    if not sent and threading.current_thread() is not threading.main_thread():
      sent = True
      os.kill(os.getpid(), signal.SIGUSR1)
      assert finish.wait(WAIT), 'handler did not finish'
    yield 1
ev = Evaluator(cytest.raw.interp(), cytest.raw.expr(M.lengthInts, callback(), typed=True))
assert [cytest.raw.interp().topython(v) for v in ev.evaluate()] == [3000]
assert ev.rts._escalated and len(received) == 1, received
assert 'Sprite' in received[0]
assert curry.eval(term).one() == 7
print('ok')
''')

  def test_frontend_and_cache_logs_release_product_lock(self):
    for source in ('cache', 'toolchain._curry2icurry', 'toolchain._frontend'):
      with self.subTest(source=source):
        self.child('source = %r\n' % source + '''
from curry import cache
from curry.toolchain import _curry2icurry
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  path = os.path.join(directory, 'ReentrantLog.curry')
  with open(path, 'w') as stream:
    stream.write('module ReentrantLog where\\nf :: Int\\nf = 7\\n')
  os.environ['SPRITE_CACHE_FILE'] = os.path.join(directory, 'cache.db')
  cache.reset()
  entered, owned = threading.Event(), threading.Event()
  errors, records = [], []
  def owner():
    assert entered.wait(WAIT), 'first conversion log record did not arrive'
    def callback():
      owned.set()
      with _productlock.locked(path):
        pass
    try:
      native._metadata_call(callback)
    except BaseException as exc:
      errors.append(exc)
  class Handler(logging.Handler):
    def emit(self, record):
      if records:
        return
      records.append(record.getMessage())
      entered.set()
      assert owned.wait(WAIT), 'owner metadata callback did not start'
      assert curry.eval(term).one() == 7
      assert not getattr(_productlock._local, 'held', {})
  logger = logging.getLogger('curry.' + source)
  logger.setLevel(logging.DEBUG)
  logger.addHandler(Handler())
  thread = threading.Thread(target=owner)
  thread.start()
  try:
    _curry2icurry.curry2icurry(path, [directory] + list(curry.path), use_cache=True)
  finally:
    thread.join()
  assert records and not errors, (records, errors)
print('ok')
''')

  def test_logging_handler_under_lock_gets_error(self):
    self.lock_handler(False)

  @cytest.posix_only('uses synchronous POSIX signal delivery')
  def test_signal_handler_under_lock_gets_error(self):
    self.lock_handler(True)

  def lock_handler(self, use_signal):
    self.child('use_signal = %r\n' % use_signal + '''
# Include both the JIT and module caches, and nested product ownership.
P = curry.import_('Prelude')
locks = [llvmjit._lock, llvmjit._group_lock, curry.info(P)._cache_lock,
         cytest.raw.interp().sigtable._lock]
errors = []
metadata = curry.info(P)
symbol = metadata.symbols['id']
results = curry.eval(term)
from curry.interpreter import Interpreter
from curry.objects.results import Stream
interpreters = [cytest.raw.interp(), Interpreter({'backend': 'cxx', 'jit': 'off'})]
stream = Stream(iter(()))
actions = [lambda: curry.eval(term).one(), lambda: next(results),
           lambda: metadata.symbols, lambda: metadata.types,
           lambda: symbol.signature, lambda: symbol.arity, lambda: symbol.fixity,
           lambda: term + 1, lambda: -term, lambda: str(term), lambda: repr(term),
           lambda: hash(term), lambda: term == term, lambda: term.args,
           lambda: P.Just, lambda: P['id'], lambda: results.one(),
           lambda: results.close(), lambda: results.__exit__(),
           lambda: next(stream), lambda: stream.close(),
           lambda: Interpreter({'backend': 'cxx', 'jit': 'off'})]
for name in ('import_', 'compile', 'reset', 'save', 'load', 'wait',
             'cpm_path', 'stats', 'term', 'parse', 'free', 'choice', 'let',
             'ref', 'symbol', 'type', 'eval', 'solve', 'stream', 'typeof',
             'show', 'info'):
  actions.append(getattr(curry, name))
for interp in interpreters:
  actions.extend((lambda interp=interp: interp.prelude,
                  lambda interp=interp: interp.setfunctions))
  for name in ('reset', 'module', 'symbol', 'type', 'compile', 'currytype',
               'topython', 'describe', 'expr', 'raw_expr', 'typeof', 'eval',
               'eval_nodes', 'solve', 'stream', 'import_', 'load', 'save',
               'optimize', 'stats', 'unbox'):
    actions.append(getattr(interp, name))
def callback(*args):
  for action in actions:
    try:
      action()
    except curry.ReentrancyError as exc:
      errors.append(str(exc))
    else:
      raise AssertionError('reentrant entry was accepted')
class Handler(logging.Handler):
  def emit(self, record): callback()
logger = logging.getLogger('reentrancy-test')
logger.setLevel(logging.INFO)
logger.addHandler(Handler())
if use_signal:
  signal.signal(signal.SIGUSR1, callback)
with tempfile.TemporaryDirectory() as directory:
  contexts = locks + [_productlock.locked(os.path.join(directory, 'M.icy'))]
  for lock in contexts:
    with lock:
      if use_signal: signal.raise_signal(signal.SIGUSR1)
      else: logger.info('host record')
assert len(errors) == len(contexts) * len(actions), errors
assert next(results) == 7
results.close()
assert len(set(errors)) == 1, errors
assert curry.eval(term).one() == 7
print('ok')
''')

  def test_primitive_callback_can_evaluate(self):
    self.child('''
curryrtbindings.register_primitive('ReentrantCallback.f', 0,
    lambda: curry.eval(term).one())
M = curry.compile('f :: Int\\nf external', name='ReentrantCallback')
assert curry.eval(M.f).one() == 7
print('ok')
''')

  def test_nested_deferral_and_exception_release(self):
    self.child('''
from curry.utility import locking
from types import SimpleNamespace
records = []
class Handler(logging.Handler):
  def emit(self, record):
    assert not locking._held()
    assert curry.eval(term).one() == 7
    records.append(record.getMessage())
logger = logging.getLogger('nested-deferral-test')
logger.setLevel(logging.INFO)
logger.addHandler(Handler())
llvmjit.logger.addHandler(Handler())
llvmjit.logger.setLevel(logging.INFO)
with tempfile.TemporaryDirectory() as directory:
  try:
    with llvmjit._lock:
      with _productlock.locked(os.path.join(directory, 'M.icy')):
        _productlock.log(logger, logging.INFO, 'product %s', 1)
        context = object.__new__(llvmjit._CachedModule)
        context.slot, context._key = 'missing', 'key'
        context.name, context.root = 'QueueOrder', None
        context.local = os.path.join(directory, 'missing.jit')
        assert not context.load(SimpleNamespace(object_generations={}))
        locking.log(logger, logging.INFO, 'cache %s', 2)
        assert not records
      assert not records
      raise ValueError('release both scopes')
  except ValueError:
    pass
assert records == ['product 1', 'jit cache: module QueueOrder, miss', 'cache 2'], records
assert curry.eval(term).one() == 7
print('ok')
''')

  @cytest.posix_only('forces a signal at each mutex transition')
  def test_signal_at_lock_transitions(self):
    for transition in ('acquire', 'release'):
      with self.subTest(transition=transition):
        self.child('transition = %r\n' % transition + '''
import sys
from curry.utility import locking
lock = locking.Lock()
received = []
class Interrupted(BaseException): pass
def handler(*args):
  received.append(locking._held())
  try:
    curry.stats()
  except curry.ReentrancyError:
    raise Interrupted()
  raise Interrupted()
signal.signal(signal.SIGUSR1, handler)
if hasattr(lock, '_signal_at_transition'):
  lock._signal_at_transition(transition, signal.SIGUSR1)
else:
  # On round 1, stop on the first bytecode after the underlying mutex call.
  import inspect
  method = getattr(locking.Lock, transition)
  lines, first = inspect.getsourcelines(method)
  marker = 'if acquired:' if transition == 'acquire' else 'self._scopes.held.pop()'
  step = first + next(i for i, line in enumerate(lines) if marker in line)
  def trace(frame, event, arg):
    if frame.f_code is method.__code__ and event == 'line' and frame.f_lineno == step:
      sys.settrace(None)
      signal.raise_signal(signal.SIGUSR1)
    return trace
  sys.settrace(trace)
try:
  with lock:
    pass
except Interrupted:
  pass
finally:
  sys.settrace(None)
assert len(received) == 1, received
assert not lock.locked(), 'mutex remains locked'
assert not locking._held(), 'thread still marked'
assert lock.acquire(False), 'mutex cannot be acquired again'
lock.release()
assert not locking._held()
assert curry.stats()
if hasattr(lock, '_signal_at_transition'):
  # Existing recursive locks must keep the outer acquisition on interruption.
  recursive = locking.RLock()
  with recursive:
    recursive._signal_at_transition(transition, signal.SIGUSR1)
    try:
      with recursive:
        pass
    except Interrupted:
      pass
    assert recursive.locked() and locking._held()
  assert not recursive.locked() and not locking._held()
  assert len(received) == 2
print('ok')
''')

  @cytest.posix_only('forces the handler while evaluation totals are locked')
  def test_interpreter_stats_signal(self):
    self.child('''
from curry.interpreter import Interpreter
from curry.utility import locking
interpreters = [cytest.raw.interp(), Interpreter({'backend': 'cxx', 'jit': 'off'})]
received = []
def handler(*args):
  for interp in interpreters:
    try:
      interp.stats()
    except curry.ReentrancyError:
      received.append(interp)
    else:
      raise AssertionError('instance entry was accepted')
signal.signal(signal.SIGUSR1, handler)
for interp in interpreters:
  with interp._evaluation_totals._lock:
    signal.raise_signal(signal.SIGUSR1)
assert len(received) == 4
assert not locking._held()
print('ok')
''')

  def test_failing_handler_drains_queue(self):
    for failure in ('ValueError', 'SystemExit'):
      with self.subTest(failure=failure):
        proc = self.child('failure = %s\n' % failure + '''
from curry.utility import locking
records, errors = [], []
class Handler(logging.Handler):
  def emit(self, record):
    assert not locking._held()
    records.append(record.getMessage())
    if record.msg == 'first':
      with locking.Lock():
        locking.log(logger, logging.INFO, 'last')
    if record.msg in ('first', 'second'):
      raise failure(record.msg)
logger = logging.getLogger('drain-test')
logger.setLevel(logging.INFO)
logger.addHandler(Handler())
def run():
  with locking.Lock():
    for message in ('first', 'second', 'third'):
      locking.log(logger, logging.INFO, message)
    raise LookupError('locked body')
threading.excepthook = lambda args: errors.append(args.exc_value)
thread = threading.Thread(target=run)
thread.start()
thread.join(WAIT)
assert not thread.is_alive(), 'thread did not exit'
assert records == ['first', 'second', 'third'], records
assert len(errors) == 1 and type(errors[0]) is failure and str(errors[0]) == 'first', errors
assert isinstance(errors[0].__context__, LookupError)
print('ok')
''')
        self.assertIn('Sprite logging: suppressed 1 recursive records', proc.stderr)

  def test_deferred_records_on_body_error_and_thread_exit(self):
    for failure in ('ValueError', 'SystemExit'):
      with self.subTest(failure=failure):
        self.child('failure = %s\n' % failure + '''
from curry.utility import locking
records, errors = [], []
class Handler(logging.Handler):
  def emit(self, record):
    assert not locking._held()
    records.append(record.getMessage())
logger = logging.getLogger('body-unwind-test')
logger.setLevel(logging.INFO)
logger.addHandler(Handler())
def run():
  with locking.Lock():
    locking.log(logger, logging.INFO, 'first')
    locking.log(logger, logging.INFO, 'second')
    raise failure('locked body')
threading.excepthook = lambda args: errors.append(args.exc_value)
thread = threading.Thread(target=run)
thread.start()
thread.join(WAIT)
assert not thread.is_alive(), 'thread did not exit'
assert records == ['first', 'second'], records
assert len(errors) == 1 and type(errors[0]) is failure, errors
print('ok')
''')
