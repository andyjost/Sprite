'''Issue #308: saving an object keeps its compiler bindings private.'''
import cytest # from ./lib; must be first
from curry import config
from unit_free_threading import CHILD
import os, pathlib, subprocess, sys, tempfile
import unittest


class TestIssue308(cytest.TestCase):
  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_save_keeps_provisional_bindings_private(self):
    for name, reader in (('Save308', 'instances'),
                         ('Save308Pkg.Child', 'load'),
                         ('Save308Pkg.Child', 'package')):
      with self.subTest(module=name, reader=reader):
        child = cytest.run_in_subprocess(
            CHILD + 'name, reader = %r\n' % ((name, reader),) + r'''
from curry import icurry
from curry.backends.cxx.image import Resolver
from curry.icurry import analysis
from curry.interpreter.loadsave import _standing_in
from curry.toolchain import _findcurry
from curry.typecheck.builder import symbol_map

curry.reset(interpret='off', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  source = pathlib.Path(directory, name.replace('.', '/') + '.curry')
  source.parent.mkdir(parents=True, exist_ok=True)
  source.write_text('module %s where\nanswer :: Int\nanswer = 42\n' % name)
  curry.path.insert(0, directory)
  module = curry.import_(source)
  original = getHandle(module).icurry
  assert getHandle(module).sofilename is not None
  assert isinstance(original.functions['answer'].body.block, icurry.IExempt)
  registry = interp.modules
  parent = getHandle(module).package(interp)
  package_ir = None if parent is None else parent.icurry
  if package_ir is not None:
    assert package_ir[module.__name__.rpartition('.')[2]] is original
  entered, observed = threading.Event(), threading.Event()
  optimize = interp._optimize

  def paused(complete):
    assert complete.fullname == name and complete is not original
    assert interp.modules[name] is complete
    assert analysis.lookup_function(name + '.answer', interp.modules) \
        is complete.functions['answer']
    entered.set()
    assert observed.wait(60), 'reader did not finish during the binding'
    return optimize(complete)

  def save():
    curry.save(module, pathlib.Path(directory, 'saved.object'))

  def observe():
    assert entered.wait(60), 'save did not reach the provisional binding'
    try:
      # These are production readers, not a check that merely copies a dict.
      if reader == 'load':
        assert curry.load(getHandle(module).sofilename) is module
      elif reader == 'package':
        assert package_ir[getHandle(module).name] is original
      interp.sigtable.instances()
      assert curry.eval(curry.term(1)).one() == 1
      Resolver(interp, original)
      symbol_map(interp)
      with _findcurry.loader_inputs(interp=interp):
        assert _findcurry.loaded_generation(name, interp) is original._loaded_generation
      assert interp.modules is registry and registry[name] is module
      assert curry.modules[name] is module
      if package_ir is not None:
        assert package_ir[getHandle(module).name] is original
    finally:
      observed.set()

  with mock.patch.object(interp, '_optimize', paused):
    together(save, observe)
  assert pathlib.Path(directory, 'saved.object').is_file()
  assert interp.modules is registry and registry[name] is module
  if package_ir is not None:
    assert package_ir[getHandle(module).name] is original

  # Nested callers keep their view, including when optimization raises.
  with interp._private_modules():
    outer = interp.modules
    try:
      with _standing_in(interp, module, original):
        assert interp.modules is not outer
        raise ValueError('optimizer failed')
    except ValueError as error:
      assert str(error) == 'optimizer failed'
    else:
      raise AssertionError('optimizer exception was swallowed')
    assert interp.modules is outer and outer[name] is module
  assert interp.modules is registry and registry[name] is module
print('ok')
''', timeout=180, address_space=2000000000)
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertEqual(child.stdout.splitlines(), ['ok'])


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestSaveNamespacedObject(cytest.TestCase):
  '''The #113 saved-text contract also holds for both kinds of prefix.

  Separate children save A.B before and after sprite-make --so, with JIT
  off. The loaded object has only IExempt bodies; the save must rebuild
  them and analyze recursion against the complete module, not that record.
  Compare the entire C++ text, including its optimization metadata.
  '''
  TIMEOUT = 300
  ADDRESS_SPACE = 2000000000
  SOURCE = (
      'module A.B where\n\n'
      'data Color = Red | Green | Blue\n  deriving (Eq, Show)\n\n'
      'next :: Color -> Color\nnext Red = Green\nnext Green = Blue\n'
      'next Blue = Red\n\n'
      'twice :: (a -> a) -> a -> a\ntwice f x = f (f x)\n\n'
      'count :: Int -> Int\n'
      'count n = if n <= 0 then 0 else 1 + count (n - 1)\n\n'
      'main :: Color\nmain = twice next Red\n\n'
      'relay :: Color -> Color\nrelay x = next x\n'
    )
  CODE = r'''
import os
os.environ['SPRITE_INTERPRETER_FLAGS'] = 'backend:cxx,interpret:new,jit:off'
os.environ['SPRITE_PRODUCT_CACHE'] = ''
import curry
from curry import icurry
from curry.interpreter import loadsave
from curry.objects import CurryPackage
from curry.objects.handle import getHandle
from unittest import mock

curry.path.insert(0, %(directory)r)
if %(module_prefix)r:
  curry.import_('A')
module = curry.import_('A.B')
interp = curry._interpreter_
assert isinstance(interp.modules['A'], CurryPackage) == (not %(module_prefix)r)
handle = getHandle(module)
assert (handle.sofilename is not None) == %(compiled)r
if %(compiled)r:
  assert handle.icurry.functions
  assert all(isinstance(f.body.block, icurry.IExempt)
             for f in handle.icurry.functions.values()), 'object must have IExempt bodies'

compilable = loadsave.compilable_icurry
checked = []
def check_complete(*args):
  complete = compilable(*args)
  assert not isinstance(complete.functions['count'].body.block, icurry.IExempt)
  if %(compiled)r:
    assert 'all.inline_body' not in complete.functions['count'].metadata, \
        'recursive A.B.count must not have all.inline_body'
  checked.append(complete)
  return complete

with mock.patch.object(loadsave, 'compilable_icurry', side_effect=check_complete):
  text = interp.save(module, module_main=False)
assert len(checked) == 1, 'save must check its complete ICurry'
assert 'tag_type Cy' in text, 'saved text must contain step functions'
with open(%(out)r, 'w', encoding='utf-8') as stream:
  stream.write(text)
assert [str(v) for v in curry.eval(module.main)] == ['Blue']
print('ok')
'''

  def save_in_child(self, directory, module_prefix, compiled):
    out = str(pathlib.Path(directory, 'after.cpp' if compiled else 'before.cpp'))
    code = self.CODE % dict(directory=directory, module_prefix=module_prefix,
                            compiled=compiled, out=out)
    child = cytest.run_in_subprocess(
        code, self.TIMEOUT, address_space=self.ADDRESS_SPACE)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    self.assertEqual(child.stdout.splitlines(), ['ok'])
    return pathlib.Path(out).read_text(encoding='utf-8')

  def check_same_text(self, module_prefix):
    with tempfile.TemporaryDirectory(
        prefix='sprite-save308-', ignore_cleanup_errors=sys.platform == 'win32'
      ) as directory:
      root = pathlib.Path(directory)
      (root / 'A').mkdir()
      (root / 'A' / 'B.curry').write_text(self.SOURCE, encoding='utf-8')
      if module_prefix:
        (root / 'A.curry').write_text(
            'module A where\nanswer :: Int\nanswer = 42\n', encoding='utf-8')
      before = self.save_in_child(directory, module_prefix, compiled=False)
      env = dict(os.environ, CURRYPATH=directory, SPRITE_PRODUCT_CACHE='',
                 SPRITE_INTERPRETER_FLAGS='backend:cxx,interpret:new,jit:off')
      command = cytest.limit_prefix(self.ADDRESS_SPACE, self.TIMEOUT) + [
          sys.executable, '-m', 'curry.tools.make', '--so', 'A.B']
      build = subprocess.run(
          command, cwd=directory, env=env, capture_output=True, text=True)
      self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
      after = self.save_in_child(directory, module_prefix, compiled=True)
      self.assertEqual(after, before)

  def test_namespace_prefix(self):
    self.check_same_text(module_prefix=False)

  def test_module_prefix(self):
    self.check_same_text(module_prefix=True)
