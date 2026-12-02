'''Issue #322: a summary dependency can leave the shared registry.'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


class TestIssue322(cytest.TestCase):
  def check_reset(self, standalone=False):
    code = r'''
from curry.backends.cxx import image
from curry.toolchain import _loadcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
reader = threading.local()
imports, summaries = image._import_images, image._summaries
attempts = []

def capture(owner, module, *args, **kwds):
  if module.fullname == 'Reader322':
    attempts.append(module)
    reader.summary = True
    try:
      return summaries(owner, module, *args, **kwds)
    finally:
      reader.summary = False
  return summaries(owner, module, *args, **kwds)

def imported(*args, **kwds):
  result = imports(*args, **kwds)
  if getattr(reader, 'summary', False) and not paused.is_set():
    paused.set()
    assert changed.wait(60), 'reset did not finish'
  return result

with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  (root / 'Dep322.curry').write_text(
      'module Dep322 where\nvalue :: Bool\nvalue = True\n', encoding='ascii')
  source = root / 'Reader322.curry'
  source.write_text('module Reader322 where\nimport Dep322\n'
      'answer :: Bool\nanswer = value\n', encoding='ascii')
  curry.path.insert(0, directory)
  curry.import_('Dep322')
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  def build():
    if standalone:
      raw = _loadcurry.loadicurry(icyfile)
      try:
        image.optimize(interp, raw)
      except curry.CompileError as exc:
        assert 'Dep322' in str(exc) and 'left the registry' in str(exc), str(exc)
        return
      raise AssertionError('optimizer accepted missing dependency')
    module = curry.import_(source)
    assert curry.eval(module.answer).one() is True
    assert len(attempts) == 2, len(attempts)
    assert 'Dep322' in interp.modules
  def replace():
    assert paused.wait(60), 'summary did not import dependencies'
    try:
      curry.reset(interpret='all', jit='off')
      assert 'Dep322' not in interp.modules
    finally:
      changed.set()
  with mock.patch.object(image, '_summaries', capture), \
       mock.patch.object(image, '_import_images', imported):
    together(build, replace)
assert paused.is_set() and changed.is_set()
print('ok')
'''
    proc = cytest.run_in_subprocess(
        CHILD + 'standalone = %r\n' % standalone + code,
        180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_import_retries_after_reset(self):
    self.check_reset()

  def test_standalone_optimizer_names_missing_dependency(self):
    self.check_reset(standalone=True)

  def test_prefix_import_rechecks_existing_module(self):
    code = r'''
from curry import icurry
from curry.backends.cxx import image
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
import_ = interp._import_
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  parent = root / 'Prefix322.curry'
  parent.write_text('module Prefix322 where\nvalue = True\n', encoding='ascii')
  child = root / 'Prefix322' / 'Child.curry'
  child.parent.mkdir()
  child.write_text('module Prefix322.Child where\nvalue = True\n', encoding='ascii')
  curry.path.insert(0, directory)
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(child), [directory], is_sourcefile=True)
  curry.toolchain.makecurry(plan, str(parent), [directory], is_sourcefile=True)
  installed = []
  def imported(arg, *args, **kwds):
    if isinstance(arg, icurry.IPackage) and arg.fullname == 'Prefix322' and not paused.is_set():
      paused.set()
      assert changed.wait(60), 'prefix replacement did not finish'
    return import_(arg, *args, **kwds)
  def build():
    image.ensure(interp, icyfile)
    assert interp.modules['Prefix322'] is installed[0]
    assert curry.eval(installed[0].value).one() is True
  def replace():
    assert paused.wait(60), 'writer did not test absent prefix'
    try:
      installed.append(curry.import_(parent))
    finally:
      changed.set()
  with mock.patch.object(interp, '_import_', imported):
    together(build, replace)
print('ok')
'''
    proc = cytest.run_in_subprocess(CHILD + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])


  def test_nested_prefix_retries_after_reset(self):
    code = r'''
from curry import icurry
from curry.backends.cxx import image
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
paused, changed = threading.Event(), threading.Event()
import_ = interp._import_
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  source = root / 'Nested322' / 'Inner' / 'Child.curry'
  source.parent.mkdir(parents=True)
  source.write_text('module Nested322.Inner.Child where\nvalue = True\n', encoding='ascii')
  curry.path.insert(0, directory)
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  def imported(arg, *args, **kwds):
    if isinstance(arg, icurry.IPackage) and arg.fullname == 'Nested322.Inner' and not paused.is_set():
      assert 'Nested322' in interp.modules
      paused.set()
      assert changed.wait(60), 'reset did not finish'
    return import_(arg, *args, **kwds)
  def build():
    module = curry.import_(source)
    assert curry.eval(module.value).one() is True
    assert interp.modules['Nested322.Inner'].Child is module
  def replace():
    assert paused.wait(60), 'writer did not reach nested prefix'
    try:
      curry.reset(interpret='all', jit='off')
      assert 'Nested322' not in interp.modules
    finally:
      changed.set()
  with mock.patch.object(interp, '_import_', imported):
    together(build, replace)
assert paused.is_set() and changed.is_set()
print('ok')
'''
    proc = cytest.run_in_subprocess(CHILD + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])


if __name__ == '__main__':
  unittest.main()
