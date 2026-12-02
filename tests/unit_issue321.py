'''Issue #321: every image capture must describe one dependency generation.'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


class TestIssue321(cytest.TestCase):
  def check_reload(self, phase):
    code = r'''
from curry.backends.cxx import image
from curry.objects.handle import Handle
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
reader = threading.local()
resolver, write = image.Resolver, image._write
summaries = image._summaries
captured, published = [], []
real_symbols = Handle.symbols.fget

def pause():
  if not paused.is_set():
    paused.set()
    assert changed.wait(60), 'reload did not finish'

def symbols(handle):
  if phase == 'symbols' and handle.obj is dep and getattr(reader, 'resolving', False):
    pause()
  return real_symbols(handle)

def summarize(owner, module, *args, **kwds):
  if module.fullname == 'Reader321' and phase == 'before_summary':
    pause()
  result = summaries(owner, module, *args, **kwds)
  if module.fullname == 'Reader321':
    reader.summary = dict((raw.fullname, raw) for _, raw in result)['Dep321']
    if phase == 'after_summary':
      pause()
  return result

def resolve(owner, module):
  if module.fullname != 'Reader321':
    return resolver(owner, module)
  if phase in ('resolver', 'write'):
    pause()
  reader.resolving = True
  try:
    return resolver(owner, module)
  finally:
    reader.resolving = False

def publish(owner, module, path, imports, builtins, registry, symbols):
  if module.fullname == 'Reader321':
    summary = reader.summary
    tags = {ctor.name: i for i, ctor in enumerate(summary.types['Color'].constructors)}
    actual = {name: symbols.tags['Dep321.' + name] for name in tags}
    record = (imports['Dep321'],
        image.generation_digest(summary._loaded_generation), tags, actual)
    captured.append(record)
    result = write(owner, module, path, imports, builtins, registry, symbols)
    published.append(image.read(result)['imports']['Dep321'])
    assert record[0] == record[1] and tags == actual, ('mixed generations', record)
    return result
  return write(owner, module, path, imports, builtins, registry, symbols)

with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source = root / 'Dep321.curry'
  dep_source.write_text('module Dep321 where\ndata Color = Red | Blue\n', encoding='ascii')
  source = root / 'Reader321.curry'
  source.write_text('module Reader321 where\nimport Dep321\n'
      'choose :: Color -> Bool\nchoose Red = True\nchoose Blue = False\n'
      'make :: Color\nmake = Red\n', encoding='ascii')
  curry.path.insert(0, directory)
  dep = curry.import_('Dep321')
  old = getHandle(dep).icurry
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  def build():
    if phase == 'write':
      try:
        toolchain.ICurry2Cpp(interp)(icyfile, [directory])
      except curry.CompileError as exc:
        assert 'Dep321' in str(exc) and 'changed' in str(exc), str(exc)
        assert not published, published
        return
      raise AssertionError('write accepted changed dependency')
    module = curry.import_(source)
    assert curry.eval(module.choose(module.make)).one() is True
    assert captured and published == [record[0] for record in captured], captured
    if phase != 'before_summary':
      assert len(captured) == 1, captured
  def replace():
    assert paused.wait(60), 'writer did not reach resolver'
    try:
      curry.reload(dep, text='module Dep321 where\ndata Color = Blue | Red\n')
      assert getHandle(dep).icurry is not old
    finally:
      changed.set()
  with mock.patch.object(image, '_summaries', summarize), \
       mock.patch.object(image, 'Resolver', resolve), \
       mock.patch.object(image, '_write', publish), \
       mock.patch.object(Handle, 'symbols', property(symbols)):
    together(build, replace)
assert paused.is_set() and changed.is_set()
print('ok')
'''
    proc = cytest.run_in_subprocess(
        CHILD + 'phase = %r\n' % phase + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_reload_before_summary(self):
    self.check_reload('before_summary')

  def test_reload_after_summary(self):
    self.check_reload('after_summary')

  def test_reload_before_resolver(self):
    self.check_reload('resolver')

  def test_reload_during_symbol_capture(self):
    self.check_reload('symbols')

  def test_write_rejects_reload(self):
    self.check_reload('write')

  def test_partial_publication(self):
    code = r'''
from curry.backends.cxx import image
failures = []
for order in (('.icurry', '.symbols'), ('.symbols', '.icurry')):
  curry.reset(interpret='all', jit='off')
  interp = cytest.raw.interp()
  with tempfile.TemporaryDirectory() as directory:
    source = pathlib.Path(directory) / 'Dep321.curry'
    source.write_text('module Dep321 where\ndata Color = Red | Blue\n', encoding='ascii')
    curry.path.insert(0, directory)
    dep = curry.import_(source)
    old = dep.__dict__.copy()
    curry.reload(dep, text='module Dep321 where\ndata Color = Blue | Red\n')
    # Reload made this fresh module privately and adjusted its symbol owners.
    fresh = getattr(dep, '.replacement')
    replacement = fresh.__dict__.copy()
    replacement['.replacement'] = fresh
    assert replacement['.icurry'] is not old['.icurry']
    assert replacement['.symbols'] is not old['.symbols']
    dep.__dict__.clear()
    dep.__dict__.update(old)

    def capture(stage, expected, tags):
      resolver = image.Resolver(interp, old['.icurry'])
      if resolver.inputs['Dep321'] is not expected:
        failures.append((order, stage, 'uncertified generation accepted'))
      actual = {name: resolver.tags['Dep321.' + name] for name in tags}
      assert actual == tags, (order, stage, actual, tags)

    old_tags, new_tags = {'Red': 0, 'Blue': 1}, {'Red': 1, 'Blue': 0}
    capture('before retirement', old['.icurry'], old_tags)
    # Replay publication one store at a time: dict.update cannot be paused.
    setattr(dep, '.retired', True) # Handle.unlink sets this before any store.
    setattr(dep, '.version', object())
    capture('retired', None, old_tags)
    tags = old_tags
    keys = list(order) + [key for key in replacement if key not in order]
    for key in keys:
      dep.__dict__[key] = replacement[key]
      if key == '.symbols':
        tags = new_tags
      capture('stored ' + key, None, tags)
    for key in old.keys() - replacement.keys():
      if key != '.retired':
        dep.__dict__.pop(key, None)
        capture('removed ' + key, None, new_tags)
    dep.__dict__.pop('.retired', None)
    capture('published', replacement['.icurry'], new_tags)
assert not failures, failures
print('ok')
'''
    proc = cytest.run_in_subprocess(CHILD + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])


if __name__ == '__main__':
  unittest.main()
