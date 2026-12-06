'''Issue #330: the REPL recovers after a failed or interrupted reset.'''
import cytest # from ./lib; must be first
import json, unittest
import unit_free_threading as concurrency
from curry import config


FIXTURE = r'''
from curry.backends.cxx import curryrtbindings as rt
from curry.interpreter import session
import gc, inspect, traceback

OLD = """module Dep330 where
data Color = Red | Blue
make :: Color
make = Red
choose :: Color -> Bool
choose Red = True
choose Blue = False
value :: Bool
value = choose make
revision :: Int
revision = 1
"""
NEW = OLD.replace('Red | Blue', 'Blue | Red').replace('revision = 1', 'revision = 2')

def sources(root):
  dep = root / 'Dep330.curry'
  dep.write_text(OLD, encoding='ascii')
  consumers = []
  for name in ('Before330', 'After330'):
    path = root / (name + '.curry')
    path.write_text('module %s where\nimport Dep330\n'
        'make :: Color\nmake = Red\nchoose :: Color -> Bool\n'
        'choose Red = True\nchoose Blue = False\n' % name, encoding='ascii')
    consumers.append(path)
  return dep, consumers


def stale(action):
  try:
    action()
  except curry.StaleError as error:
    assert 'reset()' in str(error), str(error)
  else:
    raise AssertionError('old-session object stayed usable')

@contextlib.contextmanager
def fixture(text=False, **settings):
  curry.reset(**dict(dict(interpret='all', jit='off'), **settings))
  interp = cytest.raw.interp()
  with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
    root = pathlib.Path(directory)
    source, consumers = sources(root)
    curry.path.insert(0, directory)
    dep = curry.compile(OLD, name='Dep330') if text else curry.import_(source)
    before = curry.import_(consumers[0])
    terms = [dep.choose(dep.make), before.choose(before.make)]
    assert all(curry.eval(term).one() is True for term in terms)
    state = interp._session
    flags = dict(curry.flags)
    source.write_text(NEW, encoding='ascii')
    yield interp, source, consumers, dep, before, terms, state, flags


@contextlib.contextmanager
def at_line(fragment, error, last=False, function=None, when=None):
  # A one-shot signal between real publication stores, without replacing them.
  lines, start = inspect.getsourcelines(function)
  matches = [start + n for n, line in enumerate(lines) if fragment in line]
  assert matches, fragment
  target = matches[-1 if last else 0]
  reached = []
  def trace(frame, event, arg):
    if (frame.f_code is function.__code__ and event == 'line'
        and frame.f_lineno == target and (when is None or when(frame))):
      reached.append(True)
      sys.settrace(None)
      raise error
    return trace
  # Temporarily replace tracing; do not compose the injection with it.
  previous_trace = sys.gettrace()
  sys.settrace(trace)
  try:
    yield
  finally:
    sys.settrace(previous_trace)
  assert reached == [True], reached


@contextlib.contextmanager
def at_import_cleanup(action):
  # Backend selection can import optional packages during the session reset.
  # Intercept only the tracked name requested directly by import cleanup.
  from importlib import _bootstrap
  get_lock = _bootstrap._get_module_lock
  reached = []
  def lock(name):
    if (name == 'curry.lib.Dep330'
        and sys._getframe(1).f_code is session._reset_imports.__code__):
      reached.append(name)
      action()
    return get_lock(name)
  with mock.patch.object(_bootstrap, '_get_module_lock', lock):
    yield
  assert reached == ['curry.lib.Dep330'], reached
'''


class TestIssue330(cytest.TestCase):
  child = concurrency.TestFreeThreading.child


  def repl_failure(self, interrupt):
    self.child(FIXTURE + 'interrupt = %r\n' % interrupt + r'''
from curry.tools.repl.repl import REPL, trap
from curry.tools.repl import commands
import io
with fixture() as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  repl = REPL([])
  commands.load(repl, str(source))
  repl.args = [before.__name__]
  commands.cmdAdd(repl)
  repl.command, repl.args = ':reload', []
  # Interrupt/fail reset after it invalidates the old session, before clear.
  error = (KeyboardInterrupt if interrupt else RuntimeError)('REPL reload failed')
  output = io.StringIO()
  with at_line('self._sigtable.clear()', error, function=type(interp)._reset_state), contextlib.redirect_stderr(output):
    trap()(commands.cmdReload)(repl)
  assert ('REPL reload failed' in output.getvalue()) is not interrupt, output.getvalue()
  assert repl.module is curry.modules['Prelude']
  assert repl.added == []
  assert repl.loaded_name == 'Dep330'
  assert repl.added_names == [before.__name__]
  assert commands.imports(repl) == [repl.module]
  commands.cmdReload(repl)
  assert curry.eval(repl.module.revision).one() == 2
  assert [m.__name__ for m in repl.added] == [before.__name__]
print('ok')
''')

  def test_repl_recovers(self):
    self.repl_failure(False)

  def test_repl_interrupt(self):
    self.repl_failure(True)


  def test_cleanup_interval_matches_public_reset(self):
    self.child(FIXTURE + r'''
from curry.utility.locking import native_metadata
with fixture() as data:
  interp = data[0]
  importlib.import_module('curry.lib.Dep330')
  cleanup, observed = threading.Event(), threading.Event()
  def outside():
    cleanup.set()
    assert observed.wait(60), 'new session was not visible during cleanup'
  def observe():
    assert cleanup.wait(60), 'cleanup not reached'
    def inspect_state():
      assert interp._session is not data[6]
      assert set(interp.modules) == {'Prelude'}
      assert set(rt.Module.getall(interp._its)) == {'Prelude'}
    native_metadata(inspect_state)()
    observed.set()
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    future = pool.submit(observe)
    try:
      with at_import_cleanup(outside):
        curry.reset()
    finally:
      cleanup.set()
    future.result(timeout=60)
  assert 'curry.lib.Dep330' not in sys.modules
  assert 'lib' not in vars(curry)
print('ok')
''')


  def test_pending_search_matches_public_reset(self):
    self.child(FIXTURE + r'''
with fixture() as data:
  ready, changed = threading.Event(), threading.Event()
  outcome = []
  def searching():
    pending = curry.eval(data[3].value)
    started = curry.eval(curry.choice(True, False))
    assert next(started) in (True, False)
    ready.set()
    assert changed.wait(60), 'reset never completed'
    for stream in (pending, started):
      try:
        outcome.append(('value', next(stream)))
      except BaseException as error:
        outcome.append((type(error).__name__, str(error)))
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    future = pool.submit(searching)
    try:
      assert ready.wait(60), 'search never paused'
      curry.reset()
    finally:
      changed.set()
    future.result(timeout=60)
assert all(kind == 'StaleError' for kind, _ in outcome), outcome
print('ok')
''')


  def test_import_in_flight_matches_public_reset(self):
    self.child(FIXTURE + r'''
importer = importlib.import_module('curry.interpreter.import_')
with fixture() as data:
  ready, changed = threading.Event(), threading.Event()
  decorate = importer.native_metadata
  def gate(action):
    wrapped = decorate(action)
    def call(*args, **kwargs):
      if action.__name__ == '_finish_image' and args[0].fullname == 'After330':
        ready.set()
        assert changed.wait(60), 'reset never completed'
      return wrapped(*args, **kwargs)
    return call
  def importing():
    try:
      curry.import_(data[2][1])
    except BaseException as error:
      return type(error).__name__, str(error)
    return 'loaded', None
  with mock.patch.object(importer, 'native_metadata', gate):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      future = pool.submit(importing)
      try:
        assert ready.wait(60), 'import never reached gate'
        curry.reset()
      finally:
        changed.set()
      outcome = future.result(timeout=60)
assert outcome[0] == 'StaleError', outcome
print('ok')
''')


if __name__ == '__main__':
  unittest.main()
