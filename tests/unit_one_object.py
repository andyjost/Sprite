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
logging.getLogger('curry').setLevel(logging.INFO)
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
      if result.returncode == 77:
        self.skipTest(result.stdout.strip().splitlines()[-1])
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_stated_name_is_checked_before_open(self):
    self.scenario(r'''
name = 'OwnName'
obj = build(source(name))
curry.reset(interpret='new', jit='off')
curry.import_('Prelude')
first = rt.SharedCurryModule(obj, name=name)
before = rt.object_mappings()
other = copy_product(root / (name + '.curry'), obj, root / 'copy')
try:
    rt.SharedCurryModule(str(other), name='IncorrectName')
    assert False
except curry.LoadError as error:
    assert name in str(error) and 'IncorrectName' in str(error), error
assert not mapped(str(other))
assert rt.object_mappings() == before
assert rt.SharedCurryModule(obj, name=name).bom.fullname == name
''')

  def test_native_first_tables_refuse_adoption(self):
    self.scenario(r'''
name = 'NativeFirstTables'
obj = build(source(name))
curry.reset(interpret='new', jit='off')
curry.import_('Prelude')
# Reach the raw import path with no runtime owner for the dependency.
state = curry._interpreter_._its
consumer = 'NativeFirstConsumer'
keep = rt.Module.find_or_create(state, consumer)
target = handmade(consumer, RECORD % ('bom::VERSION', '"' + consumer + '"', ''))
rt.tiered_submit(state, consumer, [sys.executable, '-c', 'pass'],
    [key + '=' + value for key, value in os.environ.items()], str(root / 'native-first.log'),
    target, steps=[], imports=[(name, obj, '', '', '')])
assert rt.tiered_wait(120)
rt.tiered_poll()
result = rt.tiered_results()[-1]
assert result['ok'] and name in result['mapped'], result
# Native-first binding still has no module owner; its own tables are static.
lib = rt.SharedCurryModule(obj, name=name)
curry.reset(interpret='all', jit='off', inline_budget=0)
module = curry.import_(root / (name + '.curry'))
owner = getHandle(module).backend_handle
before = owner.get_infotable('answer').step
result = rt.tiered_adopt(curry._interpreter_._its, name, obj,
                        tiered.prepare_adoption(curry._interpreter_, name))
assert not result['ok'], result
assert 'Start a new process' in result['error'], result
assert owner.get_infotable('answer').step == before
assert owner.shlib is None
assert curry.eval(module.answer).one() == 7
''')

  def test_fault_context_rejects_reentry_and_foreign_exit(self):
    self.scenario(r'''
value = native._MappingFault('unused')
value.__enter__()
try:
    value.__enter__()
    assert False, 'active reentry accepted'
except RuntimeError:
    pass
errors = []
def leave():
    try:
        value.__exit__(None, None, None)
    except RuntimeError as error:
        errors.append(str(error))
thread = threading.Thread(target=leave)
thread.start(); thread.join(30)
assert not thread.is_alive() and errors, errors
value.__exit__(None, None, None)
''')

  def test_fault_context_rejects_foreign_exit(self):
    self.scenario(r'''
value = native._MappingFault('unused')
value.__enter__()
errors = []
def leave():
    try:
        value.__exit__(None, None, None)
    except RuntimeError as error:
        errors.append(str(error))
thread = threading.Thread(target=leave)
thread.start(); thread.join(30)
assert not thread.is_alive() and errors, errors
value.__exit__(None, None, None)
''')

  def test_unattached_reservation_unwinds(self):
    self.scenario(r'''
name = 'ReservationUnwind'
obj = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
with native._MappingFault('loader error'):
    try:
        rt.SharedCurryModule(obj, name=name)
        assert False, 'fault did not fire'
    except curry.LoadError as error:
        assert 'loader error' in str(error), error
assert not rt.object_mappings(name)
assert not mapped(obj)
assert rt.SharedCurryModule(obj, name=name).bom.fullname == name
''')

  def test_later_adoption_failure_keeps_bound_entry(self):
    self.scenario(r'''
name = 'BoundAdoptionAgain'
owner = rt.Module.find_or_create(curry._interpreter_._its, name)
obj = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
def adopt():
    return rt.tiered_adopt(curry._interpreter_._its, name, obj, [])
assert adopt()['ok']
before = rt.object_mappings(name)
with native._MappingFault('adoption steps'):
    result = adopt()
assert not result['ok'] and 'adoption steps' in result['error'], result
assert rt.object_mappings(name) == before
assert adopt()['ok']
''')

  def test_partial_import_success_survives_refusal(self):
    self.scenario(r'''
state = curry._interpreter_._its
name = 'PartialConsumer'
owner = rt.Module.find_or_create(state, name)
target = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
a = handmade('PartialA', RECORD % ('bom::VERSION', '"PartialA"', ''))
b = handmade('PartialB', RECORD % ('bom::VERSION', '"PartialB"', ''))
rt.SharedCurryModule(b, name='PartialB')
changed = handmade('PartialChanged', RECORD % ('bom::VERSION', '"PartialB"', '') + '\nint other = 1;')
rt.tiered_submit(state, name, [sys.executable, '-c', 'pass'],
    [key + '=' + value for key, value in os.environ.items()], str(root / 'partial.log'),
    target, steps=[], imports=[('PartialA', a, '', '', ''), ('PartialB', changed, '', '', '')])
assert rt.tiered_wait(120)
rt.tiered_poll()
result = rt.tiered_results()[-1]
assert not result['ok'] and 'PartialB' in result['error'], result
assert result['mapped'] == ['PartialA'], result
assert not mapped(target)
''')

  def test_tier_same_recipe_dependency_first(self):
    self.recipe_scenario(False)

  def test_tier_same_recipe_consumer_first(self):
    self.recipe_scenario(True)

  def test_tier_different_budget_is_not_same(self):
    self.recipe_scenario(False, different_budget=True)

  def test_tier_edited_dependency_has_only_import_notice(self):
    self.recipe_scenario(False, edited=True)

  def recipe_scenario(self, consumer_first, different_budget=False, edited=False):
    self.scenario('consumer_first, different_budget, edited = %r\n' % ((consumer_first, different_budget, edited),) + r'''
(root/'RecipeDep.curry').write_text('module RecipeDep where\nf :: Int -> Int\nf x = x + 1\n')
(root/'RecipeUser.curry').write_text('module RecipeUser where\nimport RecipeDep\ng :: Int -> Int\ng x = f x + 10\n')
curry.reset(interpret='new', jit='hot', jit_backend='cxx', inline_budget=0)
curry.path.insert(0, directory)
jobs = {}
original = rt.cxx_arm
def capture(state, name, *args):
    if name in ('RecipeDep', 'RecipeUser'):
        jobs[name] = (state, name, *args)
    else:
        original(state, name, *args)
rt.cxx_arm = capture
module = curry.import_('RecipeUser')
assert set(jobs) == {'RecipeDep', 'RecipeUser'}, jobs
order = ['RecipeUser', 'RecipeDep'] if consumer_first else ['RecipeDep', 'RecipeUser']
if different_budget or edited:
    rt.tiered_submit(*jobs['RecipeDep'])
    assert tiered.wait(120, interp=curry._interpreter_)
    # A new interpreter captures a different recipe for its import.
    if edited:
        (root/'RecipeDep.curry').write_text('module RecipeDep where\nf :: Int -> Int\nf x = x + 2\n')
        build(root/'RecipeDep.curry')
    # Keep the unchanged Prelude on its original compiled owner; the
    # changed recipe under test belongs to RecipeDep, not to Prelude.
    curry.reset(interpret='new', jit='hot', jit_backend='cxx',
                inline_budget=1 if different_budget else 0)
    curry.path.insert(0, directory)
    module = curry.import_('RecipeUser')
    assert 'RecipeUser' in jobs
    prefix = '_SPRITE_RECIPE_RecipeDep='
    request_recipe = next(value[len(prefix):].split(':', 1)[0]
                          for value in jobs['RecipeUser'][3] if value.startswith(prefix))
    first_recipe = rt.object_mappings('RecipeDep')[0]['recipe']
    assert first_recipe and request_recipe and first_recipe != request_recipe
    refused('RecipeDep', lambda: native._mapping_require_recipe(
        'RecipeDep', '', request_recipe))
    rt.tiered_submit(*jobs['RecipeUser'])
    assert tiered.wait(120, interp=curry._interpreter_)
    assert getHandle(module).sofilename is None
    assert curry.eval(module.g(1)).one() == (13 if edited else 12)
    assert not any(notice('RecipeUser') == m for m in logs.messages), logs.messages
    assert any('its import RecipeDep runs without a compiled object' in m and
               'Start a new process' in m for m in logs.messages), logs.messages
    assert len(rt.object_mappings('RecipeDep')) == 1
    assert not rt.object_mappings('RecipeUser')
    sys.exit(0)
first_mapping = None
for name in order:
    rt.tiered_submit(*jobs[name])
    # Wait for compilation only; inspect the candidate before adoption.
    assert rt.tiered_wait(120)
    if first_mapping is not None:
        job = jobs[name]
        candidate = job[5] if name == 'RecipeDep' else next(
            item[1] for item in job[10] if item[0] == 'RecipeDep')
        prefix = '_SPRITE_RECIPE_RecipeDep='
        request_recipe = next(value[len(prefix):].split(':', 1)[0]
                              for value in job[3] if value.startswith(prefix))
        assert first_mapping['recipe'] and request_recipe == first_mapping['recipe']
        candidate_digest = hashlib.sha256(pathlib.Path(candidate).read_bytes()).hexdigest()
        if candidate_digest == first_mapping['sha256']:
            print('SKIP: both builds produced identical bytes; recipe reuse was not exercised')
            sys.exit(77)
        assert candidate_digest != first_mapping['sha256']
        print('RecipeDep: different candidate bytes and equal nonempty recipes before adoption')
    tiered.poll(curry._interpreter_)
    current = entry('RecipeDep')
    if first_mapping is None:
        first_mapping = current
    else:
        assert current['handle'] == first_mapping['handle']
        assert current['sha256'] == first_mapping['sha256']
assert getHandle(module).sofilename is not None
assert getHandle(curry.import_('RecipeDep')).sofilename is not None
assert tiered.status()['failed_modules'] == 0, tiered.status()
assert curry.eval(module.g(1)).one() == 12
assert all(len(rt.object_mappings(name)) == 1 for name in order)
assert not any('current image because' in message for message in logs.messages), logs.messages
''')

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
assert logs.messages.count(notice('OneConsumer')) == 0, logs.messages
assert any('its import OneConsumerDep runs without a compiled object' in m and refusal(dep) in m for m in logs.messages), logs.messages
assert curry.import_(consumer) is module
assert logs.messages.count(notice('OneConsumer')) == 0, logs.messages
assert any('its import OneConsumerDep runs without a compiled object' in m and refusal(dep) in m for m in logs.messages), logs.messages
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

  def test_digest_descriptor_stays_open_through_native_call(self):
    self.scenario(r'''
from curry.backends.cxx import loader
name = 'PinnedDescriptor'
obj = build(source(name))
curry.reset(interpret='new', jit='off')
real_digest = hashlib.file_digest
seen = []
def remember(stream, algorithm):
    seen.append(stream)
    return real_digest(stream, algorithm)
# The old evidence context was entered after the stream was closed.
if hasattr(native, '_load_object'):
    original = native._load_object
    def check(*args):
        assert seen and not seen[-1].closed, 'digest descriptor closed before native open'
        return original(*args)
    patch = mock.patch.object(native, '_load_object', side_effect=check)
else:
    original = native._ObjectEvidence
    def check(*args):
        assert seen and not seen[-1].closed, 'digest descriptor closed before native open'
        return original(*args)
    patch = mock.patch.object(native, '_ObjectEvidence', side_effect=check)
with mock.patch.object(hashlib, 'file_digest', side_effect=remember), patch:
    module = curry.import_(root / (name + '.curry'))
assert seen and all(stream.closed for stream in seen)
assert curry.eval(module.answer).one() == 7
''')

  def test_digest_handover_checks_file_identity(self):
    self.scenario(r'''
for accepted in (True, False):
    name = 'OneDigest' + str(int(accepted))
    path = handmade(name, RECORD % ('bom::VERSION', '"' + name + '"', ''))
    data = pathlib.Path(path).read_bytes()
    other = root / 'other-evidence'
    other.write_bytes(b'another file')
    digest = hashlib.sha256(data if accepted else other.read_bytes()).hexdigest()
    with open(path if accepted else other, 'rb') as stream:
        descriptor = stream.fileno()
        if os.name == 'nt':
            import msvcrt
            descriptor = msvcrt.get_osfhandle(descriptor)
        owner = native._load_object(path, curry._interpreter_._its, name,
                                    digest, descriptor, False, [])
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
# A saved program resets from the environment. This fixture exercises its
# compiled entry; interpret:all's earlier AOT refusal has separate coverage.
flags = os.environ.get('SPRITE_INTERPRETER_FLAGS', '')
with mock.patch.dict(os.environ, SPRITE_INTERPRETER_FLAGS=flags.replace(
        'interpret:all', 'interpret:new')):
    refused(name, lambda: runpy.run_path(str(program), run_name='__main__'))
assert rt.object_mappings(name) == [row]
''')
