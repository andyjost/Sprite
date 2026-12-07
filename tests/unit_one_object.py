"""One compiled object per module name, for the life of the process."""
import cytest
from curry import config
import tempfile, unittest
from unit_first_mapping import FIXTURE


CHECKS = r'''
import logging, shutil, warnings
from unittest import mock
native = rt._curryrtbindings

def refusal(name):
    return ("Cannot load compiled object for module '%s': this process already mapped "
        "a different object for that name. Start a new process; curry.reset() does not "
        "unload compiled objects." % name)

def notice(name):
    return ("Module '%s' is using its current image because this process already mapped "
        "a different compiled object for that name. Start a new process to use the "
        "current compiled object." % name)

def refused(name, action):
    try:
        action()
        assert False, name
    except curry.LoadError as error:
        assert type(error) is curry.LoadError and str(error) == refusal(name), error
        assert native._is_mapping_refusal(error), error

class Notices(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []
    def emit(self, record):
        self.messages.append(record.getMessage())

def copy_product(path, obj, destination):
    destination.mkdir()
    shutil.copyfile(path, destination / path.name)
    shutil.copytree(path.parent / '.curry', destination / '.curry')
    return destination / pathlib.Path(obj).relative_to(path.parent)

logs = Notices()
logging.getLogger('curry').addHandler(logs)
warnings.simplefilter('ignore', curry.CurryWarning)

def revisions(name):
    path = source(name, 7)
    path.write_text(path.read_text() + 'other :: Int\nother = answer + 1\n')
    obj = build(path)
    a = copy_product(path, obj, root / 'first-copy')
    curry.reset(interpret='new', jit='off')
    module = curry.import_(path)
    assert curry.eval(module.answer).one() == 7
    row = entry(name, obj)
    source(name, 9)
    path.write_text(path.read_text() + 'other :: Int\nother = answer + 1\n')
    build(path)
    assert not rt.first_object_matches(name, obj)
    return path, obj, a, module, row
'''


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestOneObject(cytest.TestCase):
  def scenario(self, code):
    with tempfile.TemporaryDirectory(prefix='sprite-one-object-') as directory:
      result = cytest.run_in_subprocess(
          'directory = %r\n' % directory + FIXTURE + CHECKS + code + '\ncomplete()\n',
          240, address_space=2_000_000_000)
      print(result.stdout, end='')
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_same_bytes_at_another_path_and_interpreter(self):
    self.scenario(r'''
name = 'OneSame'
path = source(name)
obj = build(path)
curry.reset(interpret='new', jit='off')
first = curry.import_(path)
row = entry(name, obj)
copy = copy_product(path, obj, root / 'another')
curry.reset(interpret='new', jit='off')
second = curry.load(copy)
assert curry.eval(second.answer).one() == 7
other = Interpreter(flags={'interpret':'new', 'jit':'off'})
third = session.load(other, str(copy))
assert other.eval(third.answer).one() == 7
assert rt.object_mappings(name) == [row]
assert not logs.messages or not any('current image because' in m for m in logs.messages)
''')

  def test_conflict_image_notice_is_per_session(self):
    self.scenario(r'''
name = 'OneImage'
path, obj, a, old, row = revisions(name)
curry.reset(interpret='new', jit='hot', jit_backend='cxx')
module = curry.import_(path)
assert getHandle(module).sofilename is None
assert curry.eval(module.answer).one() == 9
assert curry.import_(path) is module
assert curry.eval(module.other).one() == 10
assert not tiered.submit(curry._interpreter_, module, [directory], hot=True)
assert not tiered.submit(curry._interpreter_, module, [directory], hot=True)
assert logs.messages.count(notice(name)) == 1, logs.messages
assert rt.object_mappings(name) == [row]
curry.reset(interpret='new', jit='off')
assert curry.eval(curry.import_(path).answer).one() == 9
assert logs.messages.count(notice(name)) == 2, logs.messages
''')

  def test_consumer_of_refused_dependency_uses_image(self):
    self.scenario(r'''
dep = 'OneConsumerDep'
path, obj, a, old, row = revisions(dep)
consumer = root / 'OneConsumer.curry'
consumer.write_text('module OneConsumer where\nimport OneConsumerDep\n'
    'current :: Int\ncurrent = answer\nother :: Int\nother = answer + 1\n')
consumer_object = build(consumer)
curry.reset(interpret='new', jit='hot', jit_backend='cxx')
module = curry.import_(consumer)
assert getHandle(module).sofilename is None
assert curry.eval(module.current).one() == 9
assert curry.eval(module.other).one() == 10
assert not mapped(consumer_object)
assert rt.object_mappings(dep) == [row]
assert not rt.object_mappings('OneConsumer')
assert logs.messages.count(notice(dep)) == 1, logs.messages
assert logs.messages.count(notice('OneConsumer')) == 1, logs.messages
assert curry.import_(consumer) is module
assert logs.messages.count(notice('OneConsumer')) == 1, logs.messages
''')

  def test_strict_and_explicit_conflicts_preserve_first_reader(self):
    self.scenario(r'''
name = 'OneStrict'
path, obj, a, old, row = revisions(name)
held = Interpreter(flags={'interpret':'new', 'jit':'off'})
held_module = session.load(held, str(a))
payload = root / 'saved-object'
script = ('import curry; curry.reset(interpret="new", jit="off"); '
          'curry.save(curry.import_(%r), %r)' % (str(path), str(payload)))
subprocess.run([sys.executable, '-c', script], check=True, timeout=120)
for route in ('off', 'saved', 'program', 'native'):
    curry.reset(interpret='off' if route == 'off' else 'new', jit='off')
    action = {'off': lambda: curry.import_(path),
              'saved': lambda: curry.load(payload),
              'program': lambda: session._load_saved(curry._interpreter_, str(payload)),
              'native': lambda: rt.SharedCurryModule(obj, name=name)}[route]
    refused(name, action)
    assert rt.object_mappings(name) == [row]
    assert held.eval(held_module.answer).one() == 7
''')

  def test_a_b_a_returns_to_first_compiled_bytes(self):
    self.scenario(r'''
name = 'OneABA'
path, obj, a, old, row = revisions(name)
curry.reset(interpret='new', jit='off')
assert curry.eval(curry.import_(path).answer).one() == 9
curry.reset(interpret='new', jit='off')
module = curry.load(a)
assert getHandle(module).sofilename is not None
assert curry.eval(module.answer).one() == 7
assert rt.object_mappings(name) == [row]
''')

  def test_digest_handover_checks_file_identity(self):
    self.scenario(r'''
for accepted in (True, False):
    name = 'OneDigest' + str(int(accepted))
    path = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
    data = pathlib.Path(path).read_bytes()
    other = root / 'other-evidence'
    other.write_bytes(b'another file')
    identity = os.stat(path if accepted else other)
    digest = hashlib.sha256(data if accepted else other.read_bytes()).hexdigest()
    with native._ObjectEvidence(digest, identity.st_dev, identity.st_ino,
                                 identity.st_size, identity.st_mtime_ns):
        owner = rt.SharedCurryModule(path, name=name)
    row = entry(name, path)
    assert row['digest_supplied'] is accepted, row
    if accepted:
        assert row['digest_seconds'] == 0, row
''')

  def test_uncertain_uses_image_or_strict_error(self):
    self.scenario(r'''
name = 'OneUncertain'
path = source(name)
obj = build(path)
bad = handmade('OneUncertainBad', 'EXPORT int no_bom = 1;')
try:
    rt.SharedCurryModule(bad, name=name)
    assert False
except curry.LoadError:
    pass
row, = rt.object_mappings(name)
assert row['state'] == 'uncertain'
curry.reset(interpret='new', jit='off')
module = curry.import_(path)
assert getHandle(module).sofilename is None
assert curry.eval(module.answer).one() == 7
expected = ("Module '%s' is using its current image because the first load of its "
    "compiled object in this process failed. Start a new process to use the compiled object." % name)
assert logs.messages.count(expected) == 1, logs.messages
curry.reset(interpret='off', jit='off')
try:
    curry.import_(path)
    assert False
except curry.LoadError as error:
    assert type(error) is curry.LoadError and row['failure'] in str(error), error
    assert 'first load of its compiled object failed' in str(error), error
assert rt.object_mappings(name) == [row]
''')

  def test_first_use_conflict_repeats_as_load_error(self):
    self.scenario(r'''
name = 'OneFirstUse'
path, obj, a, old, row = revisions(name)
curry.reset(interpret='off', jit='off')
plan = plans.makeplan(None, flags=plans.MAKE_ICURRY)
icy = curry.toolchain.makecurry(plan, str(path), [directory], is_sourcefile=True)
module = curry._interpreter_.import_(curry.toolchain.loadicurry(icy))
for attempt in range(2):
    refused(name, lambda: curry.eval(module.answer).one())
    assert rt.is_trapped(getHandle(module).symbols['answer'].info)
assert rt.object_mappings(name) == [row]
''')

  def test_late_promotion_is_declined_without_mutating_steps(self):
    self.scenario(r'''
name = 'OneLate'
path = source(name, 9)
obj = build(path)
# Prepare the interpreted owner before another caller takes the name.
curry.reset(interpret='all', jit='off')
module = curry.import_(path)
steps = tiered.prepare_adoption(curry._interpreter_, name)
other = handmade('OneLateOther', RECORD % ('bom::VERSION', '"OneLate"', ''))
owner = rt.SharedCurryModule(other, name=name)
row = entry(name, other)
result = rt.tiered_adopt(curry._interpreter_._its, name, obj, steps)
assert not result['ok'] and result['error'] == refusal(name), result
assert curry.eval(module.answer).one() == 9
assert getHandle(module).sofilename is None
assert rt.object_mappings(name) == [row]
''')

  def test_interpret_all_never_opens_the_changed_object(self):
    self.scenario(r'''
name = 'OneAll'
path, obj, a, old, row = revisions(name)
curry.reset(interpret='all', jit='off')
module = curry.import_(path)
assert curry.eval(module.answer).one() == 9
assert getHandle(module).sofilename is None
assert rt.object_mappings(name) == [row]
assert logs.messages.count(notice(name)) == 0
''')

  @cytest.posix_only('the compile rendezvous uses named pipes')
  def test_job_finishing_after_name_is_taken(self):
    self.scenario(r'''
name = 'OneLateJob'
path = source(name, 9)
curry.reset(interpret='new', jit='hot', jit_backend='cxx')
module = curry.import_(path)
ready, proceed = root / 'ready', root / 'proceed'
os.mkfifo(ready)
os.mkfifo(proceed)
submit = rt.tiered_submit
shim = ('import os, sys\n'
        'with open(%r, "wb", buffering=0) as f: f.write(b"1")\n'
        'with open(%r, "rb", buffering=0) as f: assert f.read(1) == b"1"\n'
        'os.execv(sys.argv[1], sys.argv[1:])\n' % (str(ready), str(proceed)))
def blocked(*args):
    args = list(args)
    args[2] = [sys.executable, '-c', shim] + args[2]
    return submit(*args)
with mock.patch.object(rt, 'tiered_submit', side_effect=blocked):
    assert tiered.submit(curry._interpreter_, module, [directory], hot=False)
with open(ready, 'rb', buffering=0) as stream:
    assert stream.read(1) == b'1'
other = handmade('OtherLateJob', RECORD % ('bom::VERSION', '"OneLateJob"', ''))
owner = rt.SharedCurryModule(other, name=name)
row = entry(name, other)
with open(proceed, 'wb', buffering=0) as stream:
    stream.write(b'1')
assert rt.tiered_wait(120), 'compile did not finish'
tiered.poll(curry._interpreter_)
assert curry.eval(module.answer).one() == 9
assert getHandle(module).sofilename is None
assert logs.messages.count(notice(name)) == 1, logs.messages
assert rt.object_mappings(name) == [row]
''')

  def test_same_bytes_cannot_adopt_into_another_owner(self):
    self.scenario(r'''
name = 'OneOwner'
path = source(name)
obj = build(path)
curry.reset(interpret='new', jit='off')
module = curry.import_(path)
row = entry(name, obj)
other = Interpreter(flags={'interpret':'all', 'jit':'off'})
interpreted = session.import_(other, str(path))
steps = tiered.prepare_adoption(other, name)
result = rt.tiered_adopt(other._its, name, obj, steps)
assert not result['ok'] and result['error'] == refusal(name), result
assert other.eval(interpreted.answer).one() == 7
assert curry.eval(module.answer).one() == 7
assert getHandle(interpreted).sofilename is None
assert rt.object_mappings(name) == [row]
''')

  @cytest.posix_only('saved POSIX programs have a Python entry point')
  def test_saved_program_entry_refuses_changed_payload(self):
    self.scenario(r'''
import runpy
name = 'OneProgram'
path, obj, a, old, row = revisions(name)
program = root / 'program'
script = ('import curry; curry.reset(interpret="off", jit="off"); '
          'module=curry.import_(%r); curry.save(module, %r, main=module.answer)' %
          (str(path), str(program)))
subprocess.run([sys.executable, '-c', script], check=True, timeout=120)
refused(name, lambda: runpy.run_path(str(program), run_name='__main__'))
assert rt.object_mappings(name) == [row]
''')
