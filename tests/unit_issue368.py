'''Issue #368: linked LLVM steps must match the current constant bindings.'''
import cytest # from ./lib; must be first
import os
import subprocess
import sys
import unittest


SCENARIO = r'''
import contextlib
import os
from pathlib import Path
import tempfile
import time
from unittest import mock
import curry
from curry.backends.cxx import curryrtbindings as rt, llvmjit

os.environ['SPRITE_JIT_THRESHOLD'] = '2'
flags = dict(interpret=mode, jit=tier, jit_backend='llvm')

def write(path, text):
  before = path.stat().st_mtime_ns if path.exists() else 0
  path.write_text(text, encoding='ascii')
  if path.stat().st_mtime_ns <= before:
    os.utime(path, ns=(before + 10000000, before + 10000000))

def source(phase):
  if case in ('order', 'added'):
    order = ('Red | Blue' if not phase else
             'Blue | Red' if case == 'order' else 'Green | Red | Blue')
    dep = ('data Color = ' + order + '\nisRed :: Color -> Bool\n'
           'isRed Red = True\nisRed Blue = False\n' +
           ('isRed Green = False\n' if case == 'added' and phase else ''))
    body = 'make :: Color\nmake = Red\n'
  elif case == 'arity':
    dep = 'f :: Int -> Int -> Int\n' + (
        'f x = (+ x)\n' if not phase else 'f x y = x + y\n')
    body = 'make :: Int\nmake = f 7 5\n'
  elif case == 'constant':
    dep = 'value :: Int\nvalue = %d\n' % (9 if phase else 7)
    body = 'make :: Int\nmake = value\n'
  else:
    dep = 'data Color = Red | Blue\n'
    body = 'make :: Color\nmake = Red\n'
  return 'module Dep368 where\n' + dep, (
      'module Reader368 where\nimport Dep368\n' + body +
      'identity :: Bool -> Bool\nidentity x = x\n')

def check(owner, dep, module, phase):
  if case in ('order', 'added'):
    value, expected = owner.eval(dep.isRed(module.make)).one(), True
  elif case == 'arity':
    value, expected = owner.eval(module.make).one(), 12
  elif case == 'constant':
    value, expected = owner.eval(module.make).one(), 9 if phase else 7
  else:
    value, expected = str(owner.eval(module.make).one()), 'Red'
  assert value == expected, (case, mode, tier, phase, value, expected)

def await_native(info, evaluate):
  # Observe installation too: wait leaves posted swaps to the next evaluation.
  deadline = time.monotonic() + 120
  while not rt.icurry_is_jit(info):
    evaluate()
    if time.monotonic() > deadline:
      raise TimeoutError('hot function did not reach its native step')
    time.sleep(.01)

with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory, \
     contextlib.ExitStack() as patches, contextlib.ExitStack() as hot_tier:
  if tier == 'hot':
    # Finish publication before restoring patches or removing the products.
    def finish_hot():
      curry.wait()
      llvmjit._stop_hot_tier()
      stats = llvmjit.statistics()
      assert stats['errors'] == 0, stats['last_error']
    hot_tier.callback(finish_hot)
  root = Path(directory)
  os.environ['SPRITE_JIT_CACHE'] = str(root / 'private')
  deptext, body = source(0)
  write(root / 'Dep368.curry', deptext)
  write(root / 'Reader368.curry', body)
  curry.reset(**flags)
  curry.path.insert(0, directory)
  dep, module = curry.import_('Dep368'), curry.import_('Reader368')
  for i in range(4):
    check(curry, dep, module, 0)
    if wait_each:
      curry.wait()
  if wait_each:
    curry.wait()
  await_native(module.make.info, lambda: check(curry, dep, module, 0))
  assert rt.icurry_is_jit(module.make.info), 'initial function never compiled'
  old = llvmjit._jit.modules[rt.icurry_address(module.make.info)]
  old_key = old.runtime_key
  old_make = [tracker for tracker, records in llvmjit._jit.generations[old_key]
              if records[0][0] == 'Reader368.make'][-1]
  # Force the unchanged control into native code too, using public calls.
  for i in range(4):
    assert curry.eval(module.identity(True)).one() is True
  if wait_each:
    curry.wait()
  await_native(module.identity.info, lambda: curry.eval(module.identity(True)).one())
  assert rt.icurry_is_jit(module.identity.info)
  linked = [tracker for tracker, records in llvmjit._jit.generations[old_key]
            if records[0][0] == 'Reader368.identity'][-1]
  if peer:
    other = curry.interpreter.Interpreter(flags=flags)
    other.path.insert(0, directory)
    other_dep, other_module = other.import_('Dep368'), other.import_('Reader368')
    check(other, other_dep, other_module, 0)
    other_context = llvmjit._jit.modules[rt.icurry_address(other_module.make.info)]
    assert other_context.runtime_key != old_key, 'interpreters shared native tables'
  deptext, _ = source(1)
  if case != 'unchanged':
    write(root / 'Dep368.curry', deptext)
  # Cover eager fill during import as well as lazy and hot resolution.
  emit = llvmjit._Batch.emit
  def emitting(batch, name, *args, **kwds):
    assert not (case in ('order', 'added', 'unchanged') and
                name.startswith('Reader368.')), 'cache hit compiled'
    return emit(batch, name, *args, **kwds)
  patches.enter_context(mock.patch.object(llvmjit._Batch, 'emit', emitting))
  curry.reset(**flags)
  dep, module = curry.import_('Dep368'), curry.import_('Reader368')
  new = llvmjit._jit.modules[rt.icurry_address(module.make.info)]
  if case in ('order', 'added', 'unchanged'):
    assert new.runtime_key == old_key, 'regression did not exercise the same key'
  before = llvmjit.statistics()['functions']
  check(curry, dep, module, 1)  # The first call after reset.
  for i in range(4):
    check(curry, dep, module, 1)
    if wait_each:
      curry.wait()
  if wait_each:
    curry.wait()
  await_native(module.make.info, lambda: check(curry, dep, module, 1))
  assert rt.icurry_is_jit(module.make.info), 'replacement function never compiled'
  check(curry, dep, module, 1)
  assert curry.eval(module.identity(False)).one() is False
  if case in ('order', 'added'):
    assert new.resolved['Reader368.make'][0] is not old_make, 'changed constants kept their link'
  elif case == 'unchanged' or (case == 'constant' and new.runtime_key == old_key):
    assert new.resolved['Reader368.make'][0] is old_make, 'unchanged constants relinked'
  if new.runtime_key == old_key:
    current = new.resolved.get('Reader368.identity')
    assert current is not None and current[0] is linked, 'unchanged function relinked'
  if case == 'unchanged':
    assert llvmjit.statistics()['functions'] == before, 'cache hit compiled'
  if peer:
    check(other, other_dep, other_module, 0)
  if inject_late_error:
    import threading
    attempted = threading.Event()
    def broken(batch, name, *args, **kwds):
      if name == 'Late374.late':
        attempted.set()
        raise RuntimeError('late batch sentinel #374')
      return emit(batch, name, *args, **kwds)
    patches.enter_context(mock.patch.object(llvmjit._Batch, 'emit', broken))
    write(root / 'Late374.curry',
        'module Late374 where\nlate :: Bool -> Bool\nlate x = x\n')
    late = curry.import_('Late374')
    for i in range(4):
      assert curry.eval(late.late(True)).one() is True
    assert attempted.wait(60), 'late batch did not attempt emission'
print('ok')
'''


class TestIssue368(cytest.TestCase):
  @classmethod
  def setUpClass(cls):
    from curry.backends.cxx import llvmjit
    if not llvmjit.available():
      raise unittest.SkipTest('the JIT is unavailable in this installation')

  def scenario(self, case, mode='new', tier='eager', wait_each=True, peer=False, inject_late_error=False):
    env = dict(os.environ)
    env.pop('SPRITE_INTERPRETER_FLAGS', None)
    code = ('import sys\ncase, mode, tier, wait_each, peer, inject_late_error = %r\n' %
            ((case, mode, tier, wait_each, peer, inject_late_error),)) + SCENARIO
    result = subprocess.run([sys.executable, '-c', code], env=env,
        capture_output=True, text=True, timeout=300)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    self.assertEqual(result.stdout.splitlines()[-1:], ['ok'])

  def test_late_hot_batch_error_is_reported(self):
    with self.assertRaisesRegex(AssertionError, 'late batch sentinel #374'):
      self.scenario('unchanged', tier='hot', inject_late_error=True)

  def test_constructor_order(self):
    for mode in ('new', 'all'):
      with self.subTest(mode=mode):
        self.scenario('order', mode)

  def test_constructor_added(self):
    for mode in ('new', 'all'):
      with self.subTest(mode=mode):
        self.scenario('added', mode)

  def test_changed_imported_arity(self):
    self.scenario('arity')

  def test_changed_imported_constant(self):
    self.scenario('constant')

  def test_hot_before_and_after_reset(self):
    for mode in ('new', 'all'):
      for wait_each in (True, False):
        with self.subTest(mode=mode, wait_each=wait_each):
          self.scenario('order', mode, 'hot', wait_each)

  def test_unchanged_constants_keep_linked_code(self):
    for tier in ('eager', 'hot'):
      with self.subTest(tier=tier):
        self.scenario('unchanged', tier=tier)

  def test_other_interpreter_keeps_its_bindings(self):
    self.scenario('order', peer=True)


if __name__ == '__main__':
  unittest.main()
