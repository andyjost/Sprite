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


if __name__ == '__main__':
  unittest.main()
