'''Issue #347: repeated resets do not rediscover a missing LLVM package.'''
import cytest # from ./lib; must be first
import unittest


MISSING = '''
import importlib.abc, sys
attempts = []
class Missing(importlib.abc.MetaPathFinder):
  def find_spec(self, name, path=None, target=None):
    if name == 'llvmlite':
      attempts.append(name)
      raise ModuleNotFoundError(name)
# cytest's subprocess starts a fresh Python, before curry imports llvmlite.
sys.meta_path.insert(0, Missing())
import curry
from importlib import _bootstrap
locks = []
lookup = _bootstrap._get_module_lock
def spy(name):
  if name == 'llvmlite':
    locks.append(name)
  return lookup(name)
_bootstrap._get_module_lock = spy
'''


class TestIssue347(cytest.TestCase):
  def test_missing_package_is_not_retried_by_reset(self):
    proc = cytest.run_in_subprocess(MISSING + '''
assert attempts, 'discovery was not attempted'
counts = []
for _ in range(3):
  before = len(locks)
  curry.reset()
  counts.append(len(locks) - before)
assert counts == [0, 0, 0], counts
print('ok')
''', timeout=60)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_explicit_import_discovers_newly_available_package(self):
    proc = cytest.run_in_subprocess(MISSING + '''
import importlib.util
import types
from curry.backends.cxx import jit
class Available(importlib.abc.MetaPathFinder, importlib.abc.Loader):
  def find_spec(self, name, path=None, target=None):
    if name == 'llvmlite':
      return importlib.util.spec_from_loader(name, self)
  def create_module(self, spec):
    return None
  def exec_module(self, module):
    module.__version__ = '0.50.0'
sys.meta_path[0] = Available()
curry.reset(jit='off', jit_backend='auto')
assert locks == [], locks
# A module being imported by another thread is not a successful discovery.
# Retrying it would take that thread's import lock under the native gate.
partial = types.ModuleType('llvmlite')
partial.__spec__ = importlib.util.spec_from_loader('llvmlite', Available())
partial.__spec__._initializing = True
sys.modules['llvmlite'] = partial
curry.reset(jit='off', jit_backend='auto')
assert locks == [], locks
del sys.modules['llvmlite']
import llvmlite
curry.reset(jit='off', jit_backend='auto')
assert jit.backend(curry._interpreter_) == 'llvm'
print('ok')
''', timeout=60)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])


if __name__ == '__main__':
  unittest.main()
