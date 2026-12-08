'''Issue #357: save publishes whole objects and dependency records.'''
import cytest # from ./lib; must be first
import os, pathlib, sys, tempfile, unittest
from curry import config


FIXTURE = r'''
import json, os, pathlib, shutil, subprocess, sys
from unittest import mock
import curry
from curry import cache
from curry.backends.cxx import curryrtbindings as rt
from curry.backends.cxx.toolchain import Cpp2So
from curry.interpreter import session, loadsave, Interpreter
root = pathlib.Path(directory)
payload = root / ('saved' + curry.config.module_object_suffix())
text = 'module Saved357 where\nrevision :: Int\nrevision = %d\n'
def compile_revision(revision):
  curry.reset(interpret='all', jit='off')
  return curry.compile(text % revision, name='Saved357')
def save_revision(revision, path=payload):
  curry.save(compile_revision(revision), path)
def fresh(expected, path=payload, identities=None):
  code = ''' + '"""' + r'''
import curry
curry.reset(interpret='new', jit='off')
try:
  value = curry.eval(curry.load(path).revision).one()
except curry.LoadError:
  value = 'LoadError'
assert value in expected, (value, expected)
if identities is not None:
  import json, pathlib
  record = json.loads(pathlib.Path(path + '.imports').read_text())
  assert record['identity'] == identities[value], (value, record)
print('fresh:', value)
''' + '"""' + r'''
  result = subprocess.run([sys.executable, '-c',
      'path, expected, identities = %r\n' % ((str(path), expected, identities),) + code],
      capture_output=True, text=True, timeout=120)
  assert result.returncode == 0, result.stdout + result.stderr
  print(result.stdout, end='')
def no_temporary():
  assert not list(root.glob('.sprite-save-*')), list(root.iterdir())
  assert not list(root.glob('.icurry-*.tmp')), list(root.iterdir())
'''

REPRODUCER = r'''
save_revision(1)
# An independent interpreter keeps the first module live across saving resets.
reader = Interpreter(flags={'interpret': 'new', 'jit': 'off'})
first = session.load(reader, payload)
assert next(reader.eval(first.revision)) == 1
save_revision(2)
assert next(reader.eval(first.revision)) == 1
curry.reset(interpret='new', jit='off')
try:
  current = curry.eval(curry.load(payload).revision).one()
except curry.LoadError as error:
  assert "module 'Saved357'" in str(error) and 'Start a new process' in str(error), error
  current = 'LoadError'
assert current == 'LoadError', current
assert next(reader.eval(first.revision)) == 1
fresh((2,))
print('loaded object still answers 1; second load:', current, flush=True)
'''

DESCRIPTORS = r'''
save_revision(1)
receipt = pathlib.Path(str(payload) + '.imports')
with payload.open('rb') as obj, receipt.open('rb') as rec:
  before_object, before_record = obj.read(), rec.read()
  inode = payload.stat().st_ino
  record_inode = receipt.stat().st_ino
  save_revision(2)
  obj.seek(0)
  rec.seek(0)
  changed = (obj.read() != before_object, rec.read() != before_record)
  assert changed == (False, False), ('object and record overwritten in place:', changed)
  if os.name == 'posix':
    assert payload.stat().st_ino != inode
    assert receipt.stat().st_ino != record_inode
fresh((2,))
no_temporary()
'''

INTERRUPT = r'''
save_revision(1)
module = compile_revision(2)
if stamp:
  original = loadsave.record_saved_imports
  def capture(interp, module, product):
    original(interp, module, product)
    shutil.copyfile(Cpp2So.stampfile(product), Cpp2So.stampfile(str(payload)))
else:
  capture = loadsave.record_saved_imports
original_unlink = os.unlink
original_publish = rt.publish_object
original_replace = os.replace
reached = []
def stop():
  reached.append(True)
  raise KeyboardInterrupt('injected publication interrupt')
def unlink(path, *args, **kwds):
  original_unlink(path, *args, **kwds)
  if str(path) == str(payload) + '.imports' and step == 'invalidate':
    stop()
def publish(source, target):
  original_publish(source, target)
  if str(target) == str(payload) and step == 'object':
    stop()
def replace(source, target):
  if str(target) == str(payload) + '.imports' and step == 'record':
    assert pathlib.Path(source).exists()
    stop()
  return original_replace(source, target)
with mock.patch.object(loadsave, 'record_saved_imports', capture), \
     mock.patch.object(os, 'unlink', unlink), \
     mock.patch.object(rt, 'publish_object', publish), \
     mock.patch.object(os, 'replace', replace):
  try:
    curry.save(module, payload)
  except KeyboardInterrupt:
    pass
assert reached, 'save did not use the publication step'
assert not pathlib.Path(str(payload) + '.imports').exists()
assert not pathlib.Path(Cpp2So.stampfile(str(payload))).exists()
fresh(('LoadError',))
no_temporary()
# A subsequent save can finish.
curry.save(module, payload)
fresh((2,))
'''

PROGRAM = r'''
# The sibling must use the actual destination directory through link/.. too.
target = root / 'target'
(target / 'child').mkdir(parents=True)
(root / 'link').symlink_to(target / 'child', target_is_directory=True)
program = root / 'link' / '..' / 'program'
original_replace = os.replace
def replace(source, destination):
  if str(destination) == str(program):
    assert pathlib.Path(source).parent.samefile(program.parent)
  return original_replace(source, destination)
with mock.patch.object(os, 'replace', replace):
  curry.save(compile_revision(1), program, main='revision')
  with program.open('rb') as old:
    before = old.read()
    inode = program.stat().st_ino
    curry.save(compile_revision(2), program, main='revision')
    old.seek(0)
    assert old.read() == before
    assert program.stat().st_ino != inode
assert os.access(program, os.X_OK)
result = subprocess.run([str(program)], capture_output=True, text=True, timeout=120,
    env=dict(os.environ,
        SPRITE_INTERPRETER_FLAGS='backend:cxx,interpret:new,jit:off'))
assert result.returncode == 0, result.stdout + result.stderr
assert result.stdout.strip() == '2', result.stdout
no_temporary()
'''

OBJECT_LINK = r'''
target_dir = root / 'objects'
target_dir.mkdir()
referent = target_dir / payload.name
save_revision(1, referent)
receipt = pathlib.Path(str(referent) + '.imports')
before = referent.read_bytes(), receipt.read_bytes()
if os.name == 'posix':
  referent.chmod(0o600)
payload.symlink_to(referent.relative_to(root))
module = compile_revision(2)
original_publish = rt.publish_object
reached = []
def publish(source, target):
  original_publish(source, target)
  if interrupted and str(target) in (str(payload), str(referent)):
    reached.append(True)
    raise KeyboardInterrupt('injected after object publication')
with mock.patch.object(rt, 'publish_object', publish):
  try:
    curry.save(module, payload)
  except KeyboardInterrupt:
    assert interrupted
  else:
    assert not interrupted
assert bool(reached) == interrupted
assert (referent.read_bytes(), receipt.read_bytes()) == before, 'referent changed'
fresh((1,), referent)
assert payload.is_file() and not payload.is_symlink(), 'object link survived'
if os.name == 'posix':
  assert payload.stat().st_mode & 0o7777 == 0o600
fresh(('LoadError',) if interrupted else (2,))
assert not list(target_dir.glob('.sprite-save-*'))
no_temporary()
'''

DIRECTORY = r'''
target = root / 'directory'
target.mkdir()
marker = target / 'keep'
marker.write_text('unchanged')
destination = root / 'link' if linked else target
if linked:
  destination.symlink_to(target.name, target_is_directory=True)
module = compile_revision(1)
# Refusal precedes even preparation, on every platform.
with mock.patch.object(session.tempfile, 'TemporaryDirectory',
    side_effect=AssertionError('prepared a directory destination')):
  try:
    curry.save(module, destination)
  except curry.LoadError as error:
    assert str(error).startswith('cannot save'), error
  else:
    raise AssertionError('directory destination accepted')
assert target.is_dir()
assert marker.read_text() == 'unchanged'
assert list(target.iterdir()) == [marker]
assert set(root.iterdir()) == ({target, destination} if linked else {target})
if linked:
  assert destination.is_symlink()
'''

WINDOWS = r'''
save_revision(1)
reader = Interpreter(flags={'interpret': 'new', 'jit': 'off'})
first = session.load(reader, payload)
try:
  save_revision(2)
except curry.LoadError:
  print('loaded target refused with LoadError')
else:
  fresh((2,))
assert next(reader.eval(first.revision)) == 1
no_temporary()
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestSavePublication(cytest.TestCase):
  def scenario(self, code, **settings):
    with tempfile.TemporaryDirectory() as directory:
      prefix = 'directory = %r\n' % directory
      prefix += ''.join('%s = %r\n' % item for item in settings.items())
      result = cytest.run_in_subprocess(prefix + FIXTURE + code, 290,
                                       address_space=2_000_000_000)
      print(result.stdout, end='')
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  @cytest.posix_only('replaces an object mapped by the child process')
  def test_loaded_object_survives(self):
    self.scenario(REPRODUCER)

  @cytest.posix_only('keeps descriptors open across replacement of both files')
  def test_old_descriptors_keep_bytes(self):
    self.scenario(DESCRIPTORS)

  def test_interrupt_after_invalidation(self):
    self.scenario(INTERRUPT, step='invalidate', stamp=False)

  def test_interrupt_after_object(self):
    self.scenario(INTERRUPT, step='object', stamp=False)

  def test_interrupt_inside_record(self):
    self.scenario(INTERRUPT, step='record', stamp=False)

  def test_stamp_interrupt_after_invalidation(self):
    self.scenario(INTERRUPT, step='invalidate', stamp=True)

  def test_stamp_interrupt_after_object(self):
    self.scenario(INTERRUPT, step='object', stamp=True)

  def test_stamp_interrupt_inside_record(self):
    self.scenario(INTERRUPT, step='record', stamp=True)

  def test_new_repeat_and_bad_directory(self):
    self.scenario(r'''
module = compile_revision(1)
curry.save(module, payload)
fresh((1,))
curry.save(module, payload)
fresh((1,))
for target in (root / 'absent' / 'saved', root):
  try:
    curry.save(module, target)
  except curry.LoadError as error:
    assert str(error).startswith('cannot save '), error
  else:
    raise AssertionError('save accepted an invalid destination')
if os.name == 'posix' and os.geteuid() != 0:
  blocked = root / 'blocked'
  blocked.mkdir(mode=0o555)
  try:
    try:
      curry.save(module, blocked / 'saved')
    except curry.LoadError as error:
      assert str(error).startswith('cannot save ')
    else:
      raise AssertionError('save accepted an unwritable directory')
  finally:
    blocked.chmod(0o755)
no_temporary()
''')

  @cytest.posix_only('POSIX permission bits and umask')
  def test_existing_object_modes(self):
    self.scenario(r'''
save_revision(1)
receipt = pathlib.Path(str(payload) + '.imports')
payload.chmod(0o600)
receipt.chmod(0o600)
save_revision(2)
assert payload.stat().st_mode & 0o7777 == 0o600
assert receipt.stat().st_mode & 0o7777 == 0o600
''')

  @cytest.posix_only('POSIX executable permissions')
  def test_existing_program_mode(self):
    self.scenario(r'''
program = root / 'program'
curry.save(compile_revision(1), program, main='revision')
program.chmod(0o600)
curry.save(compile_revision(2), program, main='revision')
assert program.stat().st_mode & 0o7777 == 0o711
''')

  @cytest.posix_only('POSIX creation permissions under an explicit umask')
  def test_new_modes(self):
    self.scenario(r'''
previous = os.umask(0o027)
try:
  save_revision(1)
  assert payload.stat().st_mode & 0o7777 == 0o640
  assert pathlib.Path(str(payload) + '.imports').stat().st_mode & 0o7777 == 0o640
  program = root / 'program'
  curry.save(compile_revision(1), program, main='revision')
  assert program.stat().st_mode & 0o7777 == 0o751
finally:
  os.umask(previous)
''')

  def test_only_pair_left(self):
    self.scenario(r'''
expected = sorted([payload.name, payload.name + '.imports'])
for revision in (1, 2):
  save_revision(revision)
  names = sorted(item.name for item in root.iterdir())
  assert names == expected, names
''')

  @cytest.posix_only('POSIX executable script publication')
  def test_program_replaced_whole(self):
    self.link_available(directory=True)
    self.scenario(PROGRAM)

  def link_available(self, directory=False):
    with tempfile.TemporaryDirectory() as work:
      try:
        os.symlink('target', pathlib.Path(work) / 'link',
                   target_is_directory=directory)
      except (OSError, NotImplementedError) as error:
        self.skipTest('symbolic links unavailable: %s' % error)

  def test_object_link(self):
    self.link_available()
    self.scenario(OBJECT_LINK, interrupted=False)

  def test_object_link_interrupted(self):
    self.link_available()
    self.scenario(OBJECT_LINK, interrupted=True)

  def test_record_link(self):
    self.link_available()
    self.scenario(r'''
save_revision(1)
receipt = pathlib.Path(str(payload) + '.imports')
target_dir = root / 'records'
target_dir.mkdir()
referent = target_dir / 'receipt'
receipt.rename(referent)
receipt.symlink_to(referent.relative_to(root))
before = referent.read_bytes()
if os.name == 'posix':
  referent.chmod(0o600)
save_revision(2)
assert receipt.is_file() and not receipt.is_symlink(), 'record link survived'
assert referent.read_bytes() == before
if os.name == 'posix':
  assert receipt.stat().st_mode & 0o7777 == 0o600
fresh((2,))
no_temporary()
''')

  @cytest.posix_only('POSIX executable scripts')
  def test_program_link(self):
    self.link_available()
    self.scenario(r'''
target_dir = root / 'programs'
target_dir.mkdir()
referent = target_dir / 'program'
program = root / 'program'
curry.save(compile_revision(1), referent, main='revision')
referent.chmod(0o600)
before = referent.read_bytes()
program.symlink_to(referent.relative_to(root))
curry.save(compile_revision(2), program, main='revision')
assert program.is_file() and not program.is_symlink(), 'program link survived'
assert referent.read_bytes() == before
assert program.stat().st_mode & 0o7777 == 0o711
result = subprocess.run([str(program)], capture_output=True, text=True, timeout=120,
    env=dict(os.environ, SPRITE_INTERPRETER_FLAGS='backend:cxx,interpret:new,jit:off'))
assert result.returncode == 0, result.stdout + result.stderr
assert result.stdout.strip() == '2', result.stdout
missing = target_dir / 'missing'
dangling = root / 'dangling-program'
dangling.symlink_to(missing.relative_to(root))
curry.save(compile_revision(2), dangling, main='revision')
assert dangling.is_file() and not dangling.is_symlink()
assert not missing.exists()
no_temporary()
''')

  def test_dangling_links(self):
    self.link_available()
    self.scenario(r'''
target_dir = root / 'new'
target_dir.mkdir()
receipt = pathlib.Path(str(payload) + '.imports')
for link in (payload, receipt):
  link.symlink_to(pathlib.Path('new') / link.name)
save_revision(2)
for link in (payload, receipt):
  assert link.is_file() and not link.is_symlink(), 'dangling link survived'
  assert not (target_dir / link.name).exists()
fresh((2,))
assert list(target_dir.iterdir()) == []
no_temporary()
''')

  def test_directory_destination(self):
    self.scenario(DIRECTORY, linked=False)

  def test_directory_link_destination(self):
    self.link_available(directory=True)
    self.scenario(DIRECTORY, linked=True)

  @cytest.posix_only('POSIX directory write permission bits')
  def test_writable_pair_in_unwritable_directory(self):
    with tempfile.TemporaryDirectory() as directory:
      blocked = pathlib.Path(directory)
      blocked.chmod(0o555)
      try:
        if os.access(blocked, os.W_OK):
          self.skipTest('directory permission bits do not bind this user')
      finally:
        blocked.chmod(0o755)
    self.scenario(r'''
save_revision(1)
receipt = pathlib.Path(str(payload) + '.imports')
payload.chmod(0o666)
receipt.chmod(0o666)
before = payload.read_bytes(), receipt.read_bytes()
module = compile_revision(2)
root.chmod(0o555)
try:
  try:
    curry.save(module, payload)
  except curry.LoadError as error:
    assert str(error).startswith('cannot save'), error
  else:
    raise AssertionError('save accepted an unwritable directory')
  assert (payload.read_bytes(), receipt.read_bytes()) == before
  fresh((1,))
  no_temporary()
finally:
  root.chmod(0o755)
''')

  @cytest.windows_only('Windows loaded-target publisher outcomes')
  def test_windows_loaded_target(self):
    self.scenario(WINDOWS)
