'''Issue #330: a failed replacement resets the whole session.'''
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


def reset_checks(data):
  interp, source, consumers, dep, before, terms, state, flags = data
  assert interp._session is not state
  assert dict(curry.flags) == flags
  assert set(interp.modules) == {'Prelude'}, list(interp.modules)
  assert set(rt.Module.getall(interp._its)) == {'Prelude'}, rt.Module.getall(interp._its)
  for module in (dep, before):
    stale(lambda: module.choose)
    stale(lambda: curry.eval(module.choose(module.make)).one())
  for term in terms:
    stale(lambda: curry.eval(term).one())
  current = curry.import_(source)
  after = curry.import_(consumers[1])
  assert curry.eval(current.revision).one() == 2
  assert curry.eval(current.choose(current.make)).one() is True
  assert curry.eval(after.choose(after.make)).one() is True
  assert curry.eval(after.choose(current.Red)).one() is True
  assert curry.eval(after.choose(current.Blue)).one() is False


def load_error(action, cause=None):
  try:
    action()
  except curry.LoadError as error:
    assert type(error) is curry.LoadError
    if cause is not None:
      assert error.__cause__ is cause, repr(error.__cause__)
    assert str(error) == ("cannot reload 'Dep330': its previous code was already "
        'retired when the reload failed; the interpreter was reset; every '
        'module must be imported or compiled again'), str(error)
    return error
  else:
    raise AssertionError('reload did not raise LoadError')


@contextlib.contextmanager
def late_failure(error, retained=None, observe=None):
  previous = cytest.raw.interp().modules['Dep330']
  previous_native = getHandle(previous).backend_handle
  compile_module = session.compile
  class Replacement(dict):
    def __setitem__(self, key, value):
      if key == '.replacement':
        interp = cytest.raw.interp()
        native = rt.Module.getall(interp._its)['Dep330']
        assert native is not previous_native
        assert getattr(previous, '.retired')
        if retained is not None:
          retained.append(native)
        if observe is not None:
          observe(value)
        del native
        raise error
      return super().__setitem__(key, value)
  class Fields(dict):
    def copy(self):
      return Replacement(self)
  class FreshView:
    def __init__(self, fresh):
      object.__setattr__(self, '_fresh', fresh)
    def __getattribute__(self, key):
      fresh = object.__getattribute__(self, '_fresh')
      return Fields(vars(fresh)) if key == '__dict__' else getattr(fresh, key)
  def compiling(*args, **kwds):
    return FreshView(compile_module(*args, **kwds))
  with mock.patch.object(session, 'compile', compiling):
    yield


@contextlib.contextmanager
def at_line(fragment, error, last=False, function=None, when=None):
  # A one-shot signal between real publication stores, without replacing them.
  if function is None:
    functions = [session._publish_replacement, session._replace_module]
    if last:
      functions.reverse()
    function = next(fn for fn in functions
        if fragment in inspect.getsource(fn))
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

  def context_exit_interrupt(self, kind, private_path=False):
    self.child(FIXTURE + '\nKIND = %r\nPRIVATE_PATH = %r\n' %
        (kind, private_path) + r"""
import contextvars
from curry.toolchain import _findcurry, _frontend
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  caller, source = root / 'caller', root / 'source'
  caller.mkdir()
  source.mkdir()
  for name in ('Local330', 'Thread330'):
    for folder, value in ((caller, 11), (source, 22)):
      (folder / (name + '.curry')).write_text(
          'module %s where\nvalue :: Int\nvalue = %d\n' % (name, value),
          encoding='ascii')
  path = source / ('Dep330.lcurry' if KIND == 'path' else 'Dep330.curry')
  def write(text):
    if KIND == 'path':
      text = ''.join('> ' + line + '\n' for line in text.splitlines())
    path.write_text(text, encoding='ascii')
  write(OLD)
  curry.path.insert(0, str(caller))
  dep = curry.import_(path)
  write(NEW)
  signal = KeyboardInterrupt('replacement context exit')
  function = (type(interp)._using_path if KIND == 'path'
      else _frontend.effective_imports).__wrapped__
  fragment = ('self._path_view.reset(token)' if KIND == 'path'
      else '_effective_imports.reset(token)')
  def replacing(frame):
    if KIND == 'effective' and frame.f_locals['token'].old_value is True:
      return False
    caller = frame.f_back
    while caller is not None:
      if caller.f_code is session._replace_module.__code__:
        return True
      caller = caller.f_back
    return False
  scope = (interp._using_path(list(interp.path)) if PRIVATE_PATH
      else contextlib.nullcontext())
  with scope:
    variables = (interp._module_view, interp._path_view,
        _findcurry._loader_inputs, _findcurry._translation_interp,
        _frontend._effective_imports)
    entry = tuple(var.get() for var in variables)
    state = interp._session
    with at_line(fragment, signal, function=function, when=replacing):
      try:
        curry.reload(dep)
      except KeyboardInterrupt as error:
        assert error is signal
        assert any('interpreter was reset' in note for note in error.__notes__)
      else:
        raise AssertionError('context exit interrupt swallowed')
    assert interp._session is not state
    assert all(var.get() is value for var, value in zip(variables, entry)), (
        KIND, [var.name for var, value in zip(variables, entry)
            if var.get() is not value])
    assert set(interp.modules) == {'Prelude'}
    assert set(rt.Module.getall(interp._its)) == {'Prelude'}
    stale(lambda: dep.revision)
    ready, proceed = threading.Event(), threading.Event()
    def later(name):
      return curry.eval(curry.import_(name).value).one()
    def other():
      ready.set()
      assert proceed.wait(60), 'later import was not released'
      return later('Thread330')
    # Explicit empty context also tests Python builds that inherit contexts.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      future = pool.submit(contextvars.Context().run, other)
      assert ready.wait(60), 'other thread did not start'
      proceed.set()
      assert future.result(timeout=60) == 11
    assert later('Local330') == 11
  assert interp._path_view.get() is None
print('ok')
""")

  def test_path_exit_interrupt(self):
    self.context_exit_interrupt('path')

  def test_path_exit_interrupt_in_caller_view(self):
    self.context_exit_interrupt('path', private_path=True)

  def test_toolchain_exit_interrupt(self):
    self.context_exit_interrupt('effective')

  def test_private_exit_interrupt(self):
    self.child(FIXTURE + r"""
with fixture() as data:
  interp = data[0]
  error = KeyboardInterrupt('private view exit')
  def after_import(frame):
    caller = frame.f_back
    while caller is not None:
      if caller.f_code is session._publish_replacement.__code__:
        return 'fresh' in caller.f_locals
      caller = caller.f_back
    return False
  with at_line('self._module_view.reset(token)', error,
      function=type(interp)._private_modules.__wrapped__, when=after_import):
    try:
      curry.reload(data[3], text=NEW)
    except KeyboardInterrupt as caught:
      assert caught is error
      assert any('interpreter was reset' in n for n in caught.__notes__)
    else:
      raise AssertionError('exit interrupt swallowed')
  def snapshot():
    return {name: getattr(module, '.session') is interp._session
        for name, module in interp.modules.items()}
  local = snapshot()
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    other = pool.submit(snapshot).result(timeout=60)
  assert local == other == {'Prelude': True}, (local, other)
  assert interp._module_view.get() is None
  reset_checks(data)
print('ok')
""")

  def test_reset_return_interrupt(self):
    self.child(FIXTURE + r"""
with fixture() as data:
  interp = data[0]
  importlib.import_module('curry.lib.Dep330')
  original = RuntimeError('replacement failed')
  signal = KeyboardInterrupt('after session reset returned')
  armed, fired = [], []
  previous_trace = sys.gettrace()
  def trace(frame, event, arg):
    if frame.f_code is session._reset_session.__code__ and event == 'return':
      armed.append(True)
    if (armed and frame.f_code is session._replace_module.__code__
        and event == 'line'):
      fired.append(True)
      sys.settrace(None)
      raise signal
    return trace
  try:
    with late_failure(original):
      sys.settrace(trace)
      try:
        curry.reload(data[3], text=NEW)
      except KeyboardInterrupt as caught:
        assert caught is signal
      else:
        raise AssertionError('handoff interrupt swallowed')
  finally:
    sys.settrace(previous_trace)
  assert fired == [True], fired
  # Check both effects before reporting either failure.
  cleaned = 'curry.lib.Dep330' not in sys.modules and 'lib' not in vars(curry)
  noted = any('interpreter was reset' in n for n in getattr(signal, '__notes__', ()))
  assert cleaned and noted, (cleaned, noted)
  reset_checks(data)
print('ok')
""")

  def test_gate_release_interrupt(self):
    self.child(FIXTURE + r"""
from curry.utility import locking
with fixture() as data:
  interp = data[0]
  importlib.import_module('curry.lib.Dep330')
  original = RuntimeError('replacement failed')
  signal = KeyboardInterrupt('after gate release')
  decorate = locking.native_metadata
  fired = []
  def gate(function):
    wrapped = decorate(function)
    if function is not session._replace_module:
      return wrapped
    def call(*args, **kwargs):
      try:
        return wrapped(*args, **kwargs)
      finally:
        # Another thread acquiring the gate proves it has been released.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
          pool.submit(decorate(lambda: None)).result(timeout=60)
        fired.append(True)
        raise signal
    return call
  with late_failure(original), mock.patch.object(locking, 'native_metadata', gate):
    try:
      curry.reload(data[3], text=NEW)
    except KeyboardInterrupt as caught:
      assert caught is signal
      assert any('interpreter was reset' in n for n in caught.__notes__)
    else:
      raise AssertionError('gate interrupt swallowed')
  assert fired == [True]
  assert 'curry.lib.Dep330' not in sys.modules
  assert 'lib' not in vars(curry)
  reset_checks(data)
print('ok')
""")

  def test_tracer_restored(self):
    self.child(FIXTURE + r"""
with fixture() as data:
  error = RuntimeError('first clear')
  saved = sys.gettrace()
  def tracer(frame, event, arg):
    return tracer
  try:
    sys.settrace(tracer)
    with at_line('interp.sigtable.clear()', error):
      load_error(lambda: curry.reload(data[3], text=NEW), error)
    assert sys.gettrace() is tracer
  finally:
    sys.settrace(saved)
  reset_checks(data)
print('ok')
""")

  def test_private_caller_exit_interrupt(self):
    self.child(FIXTURE + r"""
with fixture() as data:
  interp = data[0]
  error = KeyboardInterrupt('nested private view exit')
  def after_import(frame):
    caller = frame.f_back
    while caller is not None:
      if caller.f_code is session._publish_replacement.__code__:
        return 'fresh' in caller.f_locals
      caller = caller.f_back
    return False
  with interp._private_modules():
    entry_view = interp._module_view.get()
    with at_line('self._module_view.reset(token)', error,
        function=type(interp)._private_modules.__wrapped__, when=after_import):
      try:
        curry.reload(data[3], text=NEW)
      except KeyboardInterrupt as caught:
        assert caught is error
        assert any('interpreter was reset' in n for n in caught.__notes__)
      else:
        raise AssertionError('exit interrupt swallowed')
    assert interp._module_view.get() is entry_view
    assert set(interp.modules) == {'Prelude'}
    assert getattr(interp.modules['Prelude'], '.session') is interp._session
  assert interp._module_view.get() is None
  # Reset in a caller-owned private view has the same scope as public reset
  # in that view. Its session changes globally; the enclosing view is private.
  assert all(getattr(m, '.session') is not interp._session
      for m in interp.modules.values())
  curry.reset()
  reset_checks(data)
print('ok')
""")

  def test_interrupt_inside_reset_has_no_completion_note(self):
    self.child(FIXTURE + r"""
with fixture() as data:
  signal = KeyboardInterrupt('inside reset before Prelude lookup')
  original = RuntimeError('replacement failed')
  with late_failure(original), at_line("interp._import_('Prelude')", signal,
      function=session._reset_session):
    try:
      curry.reload(data[3], text=NEW)
    except KeyboardInterrupt as caught:
      assert caught is signal
      assert caught.__context__ is original
      assert not getattr(caught, '__notes__', ())
    else:
      raise AssertionError('reset interrupt swallowed')
  curry.reset()
  reset_checks(data)
print('ok')
""")

  def compiled_reset(self, mapped_old, point):
    outcomes = []
    for failed_reload in (False, True):
      code = ('mapped_old, point, failed_reload = %r, %r, %r\n' %
          (mapped_old, point, failed_reload)) + r"""
curry.reset(interpret='new', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = pathlib.Path(directory)
  source, consumers = sources(root)
  curry.path.insert(0, directory)
  def build():
    # Compile in a separate process, so preparation cannot map the new object
    # in the process whose reload/reset is being compared.
    code = ('import curry\nfrom curry.toolchain import plans\n'
        "curry.reset(interpret='off', jit='off')\n"
        'interp = curry._interpreter_\n'
        'plan = plans.makeplan(interp, flags=plans.MAKE_ALL)\n'
        'curry.toolchain.makecurry(plan, %r, [%r], is_sourcefile=True)\n'
        % (str(source), directory))
    built = subprocess.run([sys.executable, '-c', code], capture_output=True,
        text=True, timeout=120)
    assert built.returncode == 0, built.stderr
  if mapped_old or point == 'clear':
    build()
  dep = curry.import_(source)
  before = curry.import_(consumers[0])
  old_native = getHandle(dep).backend_handle
  assert old_native.shared == (mapped_old or point == 'clear')
  assert curry.eval(dep.revision).one() == 1
  assert curry.eval(before.choose(before.make)).one() is True
  source.write_text(NEW, encoding='ascii')
  # The clear case fails before replacement loading. Leave the old object
  # current on disk for that case; late cases prepare a current NEW object.
  if point != 'clear':
    build()
  state = interp._session
  retained = []
  if failed_reload:
    error = RuntimeError('compiled replacement failed')
    def retain(frame):
      if point != 'clear':
        native = rt.Module.getall(interp._its)['Dep330']
        assert native.shared
        retained.append(native)
      return True
    fragment = 'interp.sigtable.clear()' if point == 'clear' else 'registry.update('
    with at_line(fragment, error, when=retain):
      load_error(lambda: curry.reload(dep), error)
    traceback.clear_frames(error.__traceback__)
  else:
    if point != 'clear':
      curry.reload(dep)
      retained.append(getHandle(dep).backend_handle)
      assert retained[-1].shared
    curry.reset()
  assert interp._session is not state
  assert set(interp.modules) == {'Prelude'}
  stale(lambda: dep.revision)
  stale(lambda: before.choose)
  listed = rt.Module.getall(interp._its)
  registered = listed.get('Dep330')
  after = curry.import_(source)
  consumer = curry.import_(consumers[1])
  current_native = getHandle(after).backend_handle
  result = dict(
      listed='Dep330' in listed,
      registered_old=registered is old_native,
      current_old=current_native is old_native,
      current_registered=current_native is registered,
      current_retained=bool(retained) and current_native is retained[0],
      revision=curry.eval(after.revision).one(),
      choose_make=curry.eval(consumer.choose(consumer.make)).one(),
      choose_red=curry.eval(consumer.choose(after.Red)).one(),
      choose_blue=curry.eval(consumer.choose(after.Blue)).one())
  assert rt.Module.getall(interp._its)['Dep330'] is current_native
  print(json.dumps(result, sort_keys=True))
"""
      proc = cytest.run_in_subprocess(concurrency.CHILD + FIXTURE + code,
          timeout=180, address_space=4 << 30)
      self.assertEqual(proc.returncode, 0, proc.stderr)
      outcomes.append(json.loads(proc.stdout))
    self.assertEqual(outcomes[0], outcomes[1])
    print('compiled %s mapped_old=%s: %s' % (point, mapped_old, outcomes[1]))

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_compiled_new_retained_matches_public_reset(self):
    self.compiled_reset(False, 'late')

  @cytest.posix_only('preparation replaces an object mapped in this process')
  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_compiled_mapped_retained_matches_public_reset(self):
    # Preparing NEW replaces an object already mapped by this process.
    self.compiled_reset(True, 'late')

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_compiled_first_clear_matches_public_reset(self):
    self.compiled_reset(True, 'clear')

  def late(self, retain=False, text=False):
    self.child(FIXTURE + 'retain, text = %r, %r\n' % (retain, text) + r'''
with fixture(text) as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  retained = [] if retain else None
  error = RuntimeError('issue 330 late replacement failure')
  with late_failure(error, retained):
    load_error(lambda: curry.reload(dep, text=NEW), error)
  if retain:
    assert len(retained) == 1
  # Keep the original cause, but do not let its traceback accidentally turn
  # the unretained variant into another retained-native-owner test.
  traceback.clear_frames(error.__traceback__)
  gc.collect()
  reset_checks(data)
print('ok')
''')

  def test_late_failure_unretained(self):
    self.late()

  def test_late_failure_retained(self):
    self.late(retain=True)

  def test_text_module(self):
    self.late(text=True)

  def test_image_publication_failure(self):
    self.child(FIXTURE + r'''
from curry.backends.cxx import image
with fixture() as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  target = pathlib.Path(image.filename(str(source)))
  target.unlink()
  target.mkdir()
  try:
    error = load_error(lambda: curry.reload(dep))
    assert isinstance(error.__cause__, OSError), repr(error.__cause__)
    frames = []
    trace = error.__cause__.__traceback__
    while trace is not None:
      frames.append(trace.tb_frame.f_code.co_name)
      trace = trace.tb_next
    assert {'_replace_module', '_write', 'write_file'} <= set(frames), frames
  finally:
    target.rmdir()
  reset_checks(data)
print('ok')
''')

  def test_interrupt(self):
    self.child(FIXTURE + r'''
with fixture() as data:
  error = KeyboardInterrupt('issue 330 interrupt')
  with late_failure(error):
    try:
      curry.reload(data[3], text=NEW)
    except KeyboardInterrupt as caught:
      assert caught is error
      assert any('interpreter was reset' in note for note in caught.__notes__)
    else:
      raise AssertionError('interrupt swallowed')
  reset_checks(data)
print('ok')
''')

  def test_failure_inside_unlink(self):
    self.child(FIXTURE + r'''
with fixture() as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  unlink = interp.backend.module_unlinked
  error = RuntimeError('unlink failed after retirement')
  fired = []
  def failing(owner, module):
    unlink(owner, module)
    if module is dep and not fired:
      fired.append(True)
      raise error
  with mock.patch.object(interp.backend, 'module_unlinked', failing):
    load_error(lambda: curry.reload(dep, text=NEW), error)
  assert fired == [True]
  reset_checks(data)
print('ok')
''')

  def line_failure(self, fragment, last=False, published=False):
    self.child(FIXTURE + 'fragment, last, published = %r, %r, %r\n' % (
        fragment, last, published) + r'''
with fixture() as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  error = RuntimeError('publication signal')
  with at_line(fragment, error, last):
    if published:
      try:
        curry.reload(dep, text=NEW)
      except RuntimeError as caught:
        assert caught is error
      else:
        raise AssertionError('late clear error swallowed')
    else:
      load_error(lambda: curry.reload(dep, text=NEW), error)
  if published:
    assert interp._session is state
    assert interp.modules['Dep330'] is dep
    assert rt.Module.getall(interp._its)['Dep330'] is getHandle(dep).backend_handle
    assert curry.eval(dep.revision).one() == 2
    assert curry.eval(dep.choose(dep.make)).one() is True
  else:
    reset_checks(data)
print('ok')
''')

  def test_first_signature_clear(self):
    self.line_failure('interp.sigtable.clear()')

  def test_between_publication_stores(self):
    self.line_failure("for key in old.keys() - replacement.keys():")

  def test_after_complete_publication(self):
    self.line_failure('interp.sigtable.clear()', last=True, published=True)

  def test_preflight_refusal(self):
    self.child(FIXTURE + r'''
with fixture() as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  native = getHandle(dep).backend_handle
  try:
    curry.reload(dep, text='revision = )')
  except curry.CompileError:
    pass
  else:
    raise AssertionError('bad source accepted')
  assert interp._session is state
  assert interp.modules['Dep330'] is dep
  assert rt.Module.getall(interp._its)['Dep330'] is native
  assert curry.eval(dep.revision).one() == 1
  assert all(curry.eval(term).one() is True for term in terms)
print('ok')
''')

  def test_second_interpreter(self):
    self.child(FIXTURE + r'''
from curry.interpreter import Interpreter
with fixture() as data:
  other = Interpreter(flags={'interpret': 'all', 'jit': 'off'})
  module = session.compile(other, 'revision :: Int\nrevision = 17', name='Other330')
  state, native = other._session, getHandle(module).backend_handle
  term = module.revision
  error = RuntimeError('late failure')
  with late_failure(error):
    load_error(lambda: curry.reload(data[3], text=NEW), error)
  assert other._session is state
  assert other.modules['Other330'] is module
  assert rt.Module.getall(other._its)['Other330'] is native
  assert other.eval(term).one() == 17
  reset_checks(data)
print('ok')
''')

  def test_reset_failure(self):
    self.child(FIXTURE + r'''
with fixture() as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  original = RuntimeError('reload failed')
  failure = RuntimeError('reset failed at signature clear')
  clear = interp.sigtable.clear
  def failing():
    if interp._session is not state:
      raise failure
    return clear()
  with late_failure(original), mock.patch.object(interp.sigtable, 'clear', failing):
    try:
      curry.reload(dep, text=NEW)
    except RuntimeError as caught:
      assert caught is failure
      assert caught.__context__ is original, repr(caught.__context__)
    else:
      raise AssertionError('reset failure swallowed')
  assert interp._session is not state
  curry.reset()
  reset_checks(data)
print('ok')
''')

  def test_pending_search_matches_public_reset(self):
    self.child(FIXTURE + r'''
outcomes = []
for failed_reload in (False, True):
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
        if failed_reload:
          error = RuntimeError('late failure')
          with late_failure(error):
            load_error(lambda: curry.reload(data[3], text=NEW), error)
        else:
          curry.reset()
      finally:
        changed.set()
      future.result(timeout=60)
    outcomes.append(outcome)
assert outcomes[0] == outcomes[1], outcomes
assert all(kind == 'StaleError' for kind, _ in outcomes[0]), outcomes
print('ok')
''')

  def test_import_in_flight_matches_public_reset(self):
    self.child(FIXTURE + r'''
importer = importlib.import_module('curry.interpreter.import_')
outcomes = []
for failed_reload in (False, True):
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
          if failed_reload:
            error = RuntimeError('late failure')
            with late_failure(error):
              load_error(lambda: curry.reload(data[3], text=NEW), error)
          else:
            curry.reset()
        finally:
          changed.set()
        outcomes.append(future.result(timeout=60))
assert outcomes[0] == outcomes[1], outcomes
assert outcomes[0][0] == 'StaleError', outcomes
print('ok')
''')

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

  def test_reset_cleanup_failure(self):
    self.child(FIXTURE + r'''
with fixture() as data:
  interp, source, consumers, dep, before, terms, state, flags = data
  importlib.import_module('curry.lib.Dep330')
  original = RuntimeError('reload failed')
  failure = OSError('Python import cleanup failed')
  def failing():
    raise failure
  with late_failure(original), at_import_cleanup(failing):
    try:
      curry.reload(dep, text=NEW)
    except OSError as caught:
      assert caught is failure
      assert caught.__context__ is original, repr(caught.__context__)
    else:
      raise AssertionError('cleanup failure swallowed')
  assert interp._session is not state
  assert set(interp.modules) == {'Prelude'}
  curry.reset()
  assert 'curry.lib.Dep330' not in sys.modules
  reset_checks(data)
print('ok')
''')

  def test_cleanup_interval_matches_public_reset(self):
    self.child(FIXTURE + r'''
from curry.utility.locking import native_metadata
for failed_reload in (False, True):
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
          if failed_reload:
            error = RuntimeError('late failure')
            with late_failure(error):
              load_error(lambda: curry.reload(data[3], text=NEW), error)
          else:
            curry.reset()
      finally:
        cleanup.set()
      future.result(timeout=60)
    assert 'curry.lib.Dep330' not in sys.modules
    assert 'lib' not in vars(curry)
print('ok')
''')

  def test_replacement_llvm_work_cannot_publish(self):
    from curry.backends.cxx import llvmjit
    if not llvmjit.available():
      self.skipTest('the JIT is unavailable in this installation')
    self.child(FIXTURE + r'''
from curry.backends.cxx import llvmjit
with fixture(jit='eager', jit_backend='llvm') as data:
  interp = data[0]
  error = RuntimeError('late failure with LLVM work')
  addresses, captured = {}, []
  set_step = rt.icurry_set_step
  def record(info, address, ticket):
    addresses[rt.icurry_address(info)] = address
    return set_step(info, address, ticket)
  def observe(fresh):
    info = rt.Module.getall(interp._its)['Dep330'].get_infotable('revision')
    ticket = rt.icurry_work(info)
    address = addresses[rt.icurry_address(info)]
    context = llvmjit._jit.modules[rt.icurry_address(info)]
    assert ticket.valid and context.items
    llvmjit.enqueue(info, 'Dep330.revision')
    assert any(work.info is info for work, _ in llvmjit._jit.pending)
    rt.icurry_post_step(ticket, address)
    captured.append((info, ticket, address, context))
  with mock.patch.object(rt, 'icurry_set_step', record), late_failure(error, observe=observe):
    load_error(lambda: curry.reload(data[3], text=NEW), error)
  assert len(captured) == 1
  info, ticket, address, context = captured[0]
  assert not ticket.valid
  assert not any(name.startswith('Dep330.') for _, name in llvmjit._jit.pending)
  rt.icurry_apply_posted()
  assert not rt.icurry_set_step(info, address, ticket)
  assert llvmjit._resolve_cached(rt.icurry_address(info)) == 0
  reset_checks(data)
print('ok')
''')

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_replacement_cxx_work_cannot_publish(self):
    self.child(FIXTURE + r'''
from curry.backends.cxx import tiered
with fixture(interpret='new', jit='hot', jit_backend='cxx') as data:
  interp = data[0]
  key = (interp._its.registry_id, 'Dep330')
  error = RuntimeError('late failure with armed C++ work')
  retained = []
  def observe(fresh):
    assert key in tiered._state.records
    assert key in tiered._state.pending
    retained.append(rt.Module.getall(interp._its)['Dep330'])
  with late_failure(error, observe=observe):
    load_error(lambda: curry.reload(data[3], text=NEW), error)
  assert retained
  assert key not in tiered._state.pending
  assert key not in tiered._state.modules
  # A retained record is harmless: session and native generation reject it.
  record = tiered._state.records.get(key)
  if record is not None and record.module() is not None:
    stale(lambda: record.module().revision)
  before = rt.tiered_status()
  interp.flags['jit'] = 'off'
  current = curry.import_(data[1])
  rt.icurry_set_hot_threshold(interp._its, 1, llvm=False)
  assert curry.eval(current.revision).one() == 2
  assert tiered.wait(timeout=60, interp=interp), 'cancelled work did not drain'
  assert rt.tiered_status() == before
print('ok')
''')


if __name__ == '__main__':
  unittest.main()
