'''Issue #343: a mapped object must not impersonate a newer disk generation.'''
import cytest # from ./lib; must be first
import pathlib, tempfile, unittest
from curry import config


FIXTURE = r'''
import pathlib, subprocess, sys, warnings
from unittest import mock
import curry
from curry import config
from curry.backends.cxx import loader, curryrtbindings as rt
from curry.interpreter import Interpreter, session
from curry.objects.handle import getHandle

OLD = """module Dep343 where
data Color = Red | Blue
make :: Color
make = Red
choose :: Color -> Bool
choose Red = True
choose Blue = False
revision :: Int
revision = 1
"""
NEW = OLD.replace('Red | Blue', 'Blue | Red').replace('revision = 1', 'revision = 2')
READER = """module Reader343 where
import Dep343
revisionRead :: Int
revisionRead = revision
chooseRead :: Color -> Bool
chooseRead Red = True
chooseRead Blue = False
"""
root = pathlib.Path(directory)
source = root / 'Dep343.curry'
consumer = root / 'Reader343.curry'
payload = root / ('saved' + config.module_object_suffix())

BUILD = """
import pathlib, curry
from curry.toolchain import plans
curry.reset(interpret='off', jit='off')
curry.path.insert(0, directory)
plan = plans.makeplan(curry._interpreter_, flags=plans.MAKE_ALL)
curry.toolchain.makecurry(plan, str(pathlib.Path(directory) / target),
                         [directory], is_sourcefile=True)
if saved:
  curry.reset(interpret='off', jit='off')
  destination = pathlib.Path(directory) / ('saved' + curry.config.module_object_suffix())
  temporary = destination.with_name('pending' + destination.suffix)
  curry.save(curry.import_(pathlib.Path(directory) / 'Dep343.curry'), temporary)
  temporary.replace(destination)
  pathlib.Path(str(temporary) + '.imports').replace(str(destination) + '.imports')
"""

def build(target='Dep343.curry', saved=False):
  code = 'directory, target, saved = %r\n' % ((directory, target, saved),) + BUILD
  subprocess.run([sys.executable, '-c', code], check=True, timeout=120)

def check_current(interp, module, revision=2):
  actual = next(interp.eval(module.revision))
  assert actual == revision, ('old revision after reset', actual, revision)
  constructors = getHandle(module).icurry.types['Color'].constructors
  expected = ['Blue', 'Red'] if revision % 2 == 0 else ['Red', 'Blue']
  assert [ctor.name for ctor in constructors] == expected, constructors
  assert next(interp.eval(module.choose(module.Red))) is True
  assert next(interp.eval(module.choose(module.Blue))) is False
  assert next(interp.eval(module.choose(module.make))) is True

'''

PREPARE = r'''
source.write_text(OLD, encoding='ascii')
consumer.write_text(READER, encoding='ascii')
build(saved=action == 'saved')
'''

SCENARIO = r'''
curry.reset(interpret='new', jit='off')
curry.path.insert(0, directory)
interp = curry._interpreter_
dep = curry.load(payload) if action == 'saved' else curry.import_(source)
old_native = getHandle(dep).backend_handle
assert getHandle(dep).sofilename is not None
if action == 'saved':
  assert pathlib.Path(getHandle(dep).sofilename) == payload
assert curry.eval(dep.revision).one() == 1
mapped = tuple(rt.object_mappings('Dep343')[0][key] for key in ('requested_path', 'sha256'))
source.write_text(NEW, encoding='ascii')
if action != 'unbuilt':
  build(saved=action == 'saved')
with warnings.catch_warnings(record=True) as notices:
  warnings.simplefilter('always', curry.CurryWarning)
  if action == 'reset_then_off':
    curry.reset(interpret='new', jit='off')
    adopted = curry.import_(source)
    assert len(notices) == 1, notices
    assert "Module 'Dep343' is using its current image" in str(notices[0].message)
    check_current(interp, adopted)
    assert getHandle(adopted).sofilename is None
  if action == 'second':
    interp = Interpreter(flags={'interpret': mode, 'jit': 'off'})
    interp.path.insert(0, directory)
  else:
    curry.reset(interpret=mode, jit='off')
  if action == 'saved' or mode == 'off':
    try:
      curry.load(payload) if action == 'saved' else session.import_(interp, source)
    except curry.LoadError as error:
      assert str(error) == ("Cannot load compiled object for module 'Dep343': "
          "this process already mapped a different object for that name. "
          "Start a new process; curry.reset() does not unload compiled objects."), error
    else:
      raise AssertionError('different object accepted')
    assert tuple(rt.object_mappings('Dep343')[0][key] for key in ('requested_path', 'sha256')) == mapped
    assert old_native.shlib is not None
    print('ok:', action, 'named refusal; first mapping retained')
    raise SystemExit(0)
  current = (curry.load(payload) if action == 'saved'
             else session.import_(interp, source))
  check_current(interp, current)
  assert getHandle(current).backend_handle is not old_native
  assert getHandle(current).sofilename is None
  if action == 'consumer_after':
    curry.reset(interpret=mode, jit='off')
    current = curry.import_(source)
    check_current(interp, current)
  if action.startswith('consumer'):
    # Build after selecting the current dependency, then exercise the
    # consumer's image pattern match against both current constructors.
    build('Reader343.curry')
    from curry.toolchain import _filenames
    sofile = _filenames.replacesuffix(str(consumer), config.module_object_suffix())
    assert 'Dep343' in loader.needed_modules(sofile)
    reader = curry.import_(consumer)
    assert getHandle(reader).sofilename is None
    assert curry.eval(reader.revisionRead).one() == 2
    assert curry.eval(reader.chooseRead(current.Red)).one() is True
    assert curry.eval(reader.chooseRead(current.Blue)).one() is False
    assert curry.eval(reader.chooseRead(current.make)).one() is True
  expected_notices = 0 if action == 'unbuilt' else 2 if action == 'consumer_after' else 1
  assert len(notices) == expected_notices, [str(notice.message) for notice in notices]
  assert all("Module 'Dep343' is using its current image" in str(n.message) for n in notices)
  if action in ('reset_then_off', 'consumer_after'):
    assert tuple(rt.object_mappings('Dep343')[0][key] for key in ('requested_path', 'sha256')) == (
        mapped[0], mapped[1])
print('ok:', action, 'revision 2 from current image')
'''

REVISIONS = r'''
curry.reset(interpret='new', jit='off')
curry.path.insert(0, directory)
interp = curry._interpreter_
dep = curry.import_(source)
check_current(interp, dep, 1)
assert getHandle(dep).sofilename is not None
for revision in (2, 3):
  text = (NEW if revision == 2 else OLD.replace('revision = 1', 'revision = 3'))
  source.write_text(text, encoding='ascii')
  build()
  curry.reset(interpret='new', jit='off')
  with warnings.catch_warnings(record=True) as notices:
    warnings.simplefilter('always', curry.CurryWarning)
    dep = curry.import_(source)
    check_current(interp, dep, revision)
    assert getHandle(dep).sofilename is None
    assert len(notices) == 1, notices
    assert "Module 'Dep343' is using its current image" in str(notices[0].message)
    notices.clear()
    assert curry.import_(source) is dep
    check_current(interp, dep, revision)
    assert not notices, notices
  assert len(rt.object_mappings('Dep343')) == 1
print('ok')
'''

UNCHANGED = r'''
for mode in ('new', 'off'):
  curry.reset(interpret=mode, jit='off')
  curry.path.insert(0, directory)
  dep = curry.import_(source)
  native = getHandle(dep).backend_handle
  sofile = getHandle(dep).sofilename
  assert sofile is not None
  curry.reset()
  reads = []
  def opening(*args, **kwds):
    if sys._getframe(1).f_code.co_name == '_open_module':
      reads.append(args)
    return open(*args, **kwds)
  with warnings.catch_warnings(record=True) as notices, \
       mock.patch.object(loader, 'open', opening, create=True):
    warnings.simplefilter('always', curry.CurryWarning)
    current = curry.import_(source)
  assert not notices, notices
  assert getHandle(current).sofilename == sofile
  assert getHandle(current).backend_handle is native
  assert curry.eval(current.revision).one() == 1
  assert reads == [(sofile, 'rb')], reads
print('ok')
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestOldObject(cytest.TestCase):
  def scenario(self, action, mode='new'):
    # Neither the parent nor cleanup owns a mapped DLL; children exit first.
    with tempfile.TemporaryDirectory() as directory:
      prefix = 'directory, action, mode = %r\n' % ((directory, action, mode),) + FIXTURE
      scenario = (UNCHANGED if action == 'unchanged' else
                  REVISIONS if action.startswith('revisions_') else SCENARIO)
      for code in (PREPARE, scenario):
        result = cytest.run_in_subprocess(prefix + code, 180, address_space=2_000_000_000)
        print(result.stdout, end='')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_compiled_consumer_after_reset_agrees_with_adopted_dependency(self):
    self.scenario('consumer_after')


  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_compiled_consumer_before_reset_agrees_with_adopted_dependency(self):
    self.scenario('consumer_before')


  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_reset_interpret_off_adopts_current_object(self):
    self.scenario('reset_then_off', mode='off')


  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_three_revisions_without_reloads_stay_compiled_and_current(self):
    self.scenario('revisions_reset')

  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_second_interpreter_adopts_current_object(self):
    self.scenario('second')

  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_rebuilt_without_reload_adopts_current_object(self):
    self.scenario('rebuilt')

  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_replaced_saved_object_is_adopted(self):
    self.scenario('saved')

  def test_changed_source_without_rebuild_runs_current_image(self):
    self.scenario('unbuilt')

  def test_unchanged_object_reuses_native_with_one_read_and_no_warning(self):
    self.scenario('unchanged')


SAVED_ABA = r'''
import shutil
source.write_text(OLD)
build(saved=True)
a = root / ('a' + payload.suffix)
shutil.copyfile(payload, a)
shutil.copyfile(str(payload) + '.imports', str(a) + '.imports')
source.write_text(NEW)
build(saved=True)
for path, expected in ((a, 1), (payload, 2), (a, 1)):
  curry.reset(interpret='new', jit='off')
  curry.path.insert(0, directory)
  if expected == 2:
    try:
      curry.load(path)
    except curry.LoadError as error:
      assert "module 'Dep343'" in str(error) and 'Start a new process' in str(error), error
    else:
      raise AssertionError('second object accepted')
    assert len(rt.object_mappings('Dep343')) == 1
    continue
  dep = curry.load(path)
  actual = curry.eval(dep.revision).one()
  print(path.name, actual, flush=True)
  assert actual == expected
  assert getHandle(dep).sofilename is not None
'''


SAVED_ABB = r'''
import shutil
source.write_text(OLD)
build(saved=True)
a = root / ('a' + payload.suffix)
shutil.copyfile(payload, a)
shutil.copyfile(str(payload) + '.imports', str(a) + '.imports')
source.write_text(NEW)
build(saved=True)
for index, (path, expected) in enumerate(((a, 1), (payload, 2), (payload, 2))):
  curry.reset(interpret='new', jit='off')
  curry.path.insert(0, directory)
  with mock.patch.object(rt, 'tiered_adopt', wraps=rt.tiered_adopt) as adopted:
    if expected == 2:
      try:
        curry.load(path)
      except curry.LoadError as error:
        assert "module 'Dep343'" in str(error) and 'Start a new process' in str(error), error
      else:
        raise AssertionError('second object accepted')
      adopted.assert_not_called()
      assert len(rt.object_mappings('Dep343')) == 1
      continue
    dep = curry.load(path)
  actual = curry.eval(dep.revision).one()
  print(path.name, actual, 'adoptions:', adopted.call_count, flush=True)
  assert actual == expected
  assert getHandle(dep).sofilename is not None
  assert adopted.call_count == 0, 'first A takes the ordinary open'
'''

RETURN_TO_FIRST = r'''
import hashlib
curry.reset(interpret='new', jit='off')
curry.path.insert(0, directory)
source.write_text(OLD)
build()
dep = curry.import_(source)
check_current(curry._interpreter_, dep, 1)
sofile = pathlib.Path(getHandle(dep).sofilename)
first_bytes = sofile.read_bytes()
source.write_text(NEW)
build()
curry.reset(interpret='new', jit='off')
with warnings.catch_warnings(record=True) as notices:
  warnings.simplefilter('always', curry.CurryWarning)
  dep = curry.import_(source)
assert len(notices) == 1, notices
assert "Module 'Dep343' is using its current image" in str(notices[0].message)
check_current(curry._interpreter_, dep, 2)
assert getHandle(dep).sofilename is None
curry.reset(interpret='new', jit='off')
source.write_text(OLD)
build()
# Restore the exact first object bytes by replacement after rebuilding its
# source products. Never write into an inode that this process has mapped.
pending = sofile.with_name('returning' + sofile.suffix)
pending.write_bytes(first_bytes)
pending.replace(sofile)
assert hashlib.sha256(sofile.read_bytes()).digest() == hashlib.sha256(first_bytes).digest()
with warnings.catch_warnings(record=True) as notices:
  warnings.simplefilter('always', curry.CurryWarning)
  dep = curry.import_(source)
  check_current(curry._interpreter_, dep, 1)
  assert getHandle(dep).sofilename is not None
  print('return to first bytes: compiled revision 1', flush=True)
  curry.reset(interpret='new', jit='off')
  source.write_text(NEW)
  build()
  dep = curry.import_(source)
  check_current(curry._interpreter_, dep, 2)
  assert getHandle(dep).sofilename is None
  print('second bytes again: image revision 2', flush=True)
  assert len(notices) == 1, notices
  assert len(rt.object_mappings('Dep343')) == 1
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestReviewedOldObject(cytest.TestCase):
  def scenario(self, code, action='', mode='new'):
    with tempfile.TemporaryDirectory() as directory:
      prefix = 'directory, action, mode = %r\n' % ((directory, action, mode),)
      result = cytest.run_in_subprocess(prefix + FIXTURE + code, 180,
                                       address_space=2_000_000_000)
      print(result.stdout, end='')
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


  @cytest.posix_only('the third load adopts a path that this process maps; '
      'the runtime refuses that on Windows')
  def test_saved_a_b_a_runs_each_file(self):
    self.scenario(SAVED_ABA)


  def test_saved_a_b_b_reuses_unchanged_b_by_ordinary_open(self):
    self.scenario(SAVED_ABB)

  @cytest.posix_only('replaces a compiled object while this process maps it')
  def test_return_to_first_bytes_then_second_stays_compiled_and_current(self):
    self.scenario(RETURN_TO_FIRST)
