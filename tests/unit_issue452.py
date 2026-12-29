"""Under $## an IORef is a leaf; a free variable of type IORef still waits."""
import cytest # from ./lib; must be first
from cytest.buildtools import runtime_test_command, runtime_test_environment
from curry import config
from curry.backends.cxx import toolchain
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SOURCE = '''module RefRace where
import Data.IORef
import System.IO.Unsafe

hidden :: Int -> Bool
hidden n = if n == 0 then x else hidden (n-1) where x free

pause :: Int -> ()
pause n = if n == 0 then () else pause (n-1)

refRace :: Int
refRace = let c = hidden 0
              r = unsafePerformIO (newIORef c)
          in r `seq` ((pause 20 `seq` (const 1 $## r)) ? (c `seq` failed))

freeRef :: Int
freeRef = const 1 $## (r :: IORef Bool) where r free
storedFree :: Int
storedFree = x `seq` (const 1 $## unsafePerformIO (newIORef (x :: Bool)))
  where x free
storedFailure :: Int
storedFailure = const 1 $## unsafePerformIO (newIORef (failed :: Bool))
nested :: Int
nested = x `seq` (const 1 $## Just (unsafePerformIO (newIORef (x :: Bool))))
  where x free
visibleFree :: Int
visibleFree = x `seq` (const 1 $## (unsafePerformIO (newIORef x), x :: Bool))
  where x free
visibleFailure :: Int
visibleFailure = const 1 $## Just (failed :: Bool)
visibleChoice :: Int
visibleChoice = const 1 $## Just (True ? False)

-- An explicit read must still see the same undecided variable.
alias :: Bool
alias = x `seq`
  (let r = unsafePerformIO (newIORef (x :: Bool))
   in (const () $## r) `seq` identicalVar x (unsafePerformIO (readIORef r)))
  where x free

-- Computing the stored read during the check would capture False.
lazyRead :: IO Bool
lazyRead = do flag <- newIORef False
              r <- newIORef (unsafePerformIO (readIORef flag))
              (const () $## r) `seq` writeIORef flag True
              readIORef r
'''

EXPECTED = {
    'refRace': (['1'], 'end'),
    'freeRef': ([], 'suspend'),
    'storedFree': (['1'], 'end'),
    'storedFailure': (['1'], 'end'),
    'nested': (['1'], 'end'),
    'visibleFree': ([], 'suspend'),
    'visibleFailure': ([], 'end'),
    'visibleChoice': (['1', '1'], 'end'),
    'alias': (['True'], 'end'),
    'lazyRead': (['True'], 'end'),
}


def observe(mode, search, rotation):
  import curry
  flags = dict(interpret=mode, search=search, jit='off', checker=True)
  if rotation is None:
    # Undo the test driver's step rotation for the runtime default.
    os.environ.pop('SPRITE_ROTATION', None)
  else:
    flags['rotation'] = rotation
  curry.reset(**flags)
  module = curry.compile(SOURCE)
  observations = {}
  for name in EXPECTED:
    values = []
    try:
      for value in curry.eval(getattr(module, name)):
        values.append(str(value))
    except curry.SuspensionError:
      ending = 'suspend'
    else:
      ending = 'end'
    observations[name] = (values, ending)
  print(json.dumps([cytest.raw.interp().flags['rotation'], observations]))


WORK_PROBE = r'''
#include "curryrt/curryrt.hpp"
#include "curryrt/graph/walk.hpp"
#include "curryrt/inspect.hpp"
#include "curryrt/module.hpp"
#include <cstdio>
using namespace curryrt;
static size_t checks;
// VISITOR

int main()
{
  HeapScope heap;
  GcClamp clamp;
  InterpreterState state;
  auto info = Module::builtin_symbol("Data.IORef", "IORef");
  if(!info) return 1;
  for(size_t n: {50000u, 100000u})
  {
    Node * payload = nil();
    for(size_t i = 0; i < n; ++i) payload = cons(unit(), payload);
    Node * ref = Node::create(info, payload);
    Node * list = nil();
    for(size_t i = 0; i < n; ++i) list = cons(ref, list);
    RuntimeState rts(state, list, false, DEFAULT_STACK_LIMIT, 65536);
    bool depends = false;
    checks = 0;
    if(!wait_for_ground(&rts, rts.C(), ref, depends) || depends) return 2;
    size_t alone = checks;
    checks = 0;
    if(!wait_for_ground(&rts, rts.C(), list, depends) || depends) return 3;
    std::printf("n=%zu ref=%zu list=%zu\n", n, alone, checks);
    // Only the cons cells, the single shared ref and nil are visible.
    if(alone != 1 || checks != n + 2) return 4;
  }
}
'''


class TestGroundRefs(cytest.TestCase):
  def test_orders_and_rotations(self):
    for mode in ('all', 'off'):
      for search in ('fair', 'dfs'):
        for rotation in ('steps:1', 'steps:1000', 'steps:65536', None):
          with self.subTest(mode=mode, search=search, rotation=rotation):
            child = cytest.run_in_subprocess(
                'from unit_issue452 import observe\nobserve(%r, %r, %r)'
                % (mode, search, rotation),
                timeout=60, address_space=2000000000)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
            actual, observed = json.loads(child.stdout)
            print(mode, search, actual, observed['refRace'], flush=True)
            self.assertEqual(actual, rotation or 'time:10ms')
            for name, (values, ending) in EXPECTED.items():
              with self.subTest(goal=name):
                self.assertEqual(observed[name], [values, ending])

  @unittest.skipIf(config.cxx_tool() is None, 'needs a C++ compiler')
  def test_ground_work(self):
    # Count the flag tests in a private copy of the real visitor. Neither
    # rewrite steps nor procN's own visit counter would see a field scan.
    src = Path(__file__).resolve().parents[1] / 'src'
    apply = (src / 'curryrt/currylib/prelude/apply.cpp').read_text()
    start = apply.index('  static bool wait_for_ground(')
    visitor = apply[start:apply.index('  static tag_type applynormal_step(', start)]
    flag = 'cur->info->flags'
    self.assertEqual(visitor.count(flag), 1)
    visitor = visitor.replace(flag, '(++checks, cur->info->flags)')
    with tempfile.TemporaryDirectory() as tmp:
      source = Path(tmp) / 'ground.cpp'
      source.write_text(WORK_PROBE.replace('// VISITOR', visitor), encoding='ascii')
      exe = str(Path(tmp) / 'ground')
      if os.name == 'nt':
        exe += '.exe'
        command = runtime_test_command(str(source), exe)
        command.insert(1, '/I' + str(src))
      else:
        lib = config.installed_path('lib')
        command = [config.cxx_tool(), '-std=c++17', '-O2', '-fno-strict-aliasing',
                   *toolchain.gc_flags(), '-I' + config.installed_path('include'),
                   '-I' + str(src), str(source), '-o', exe, '-L' + lib,
                   '-lcurryrt', '-Wl,-rpath,' + lib]
      for cmd in (command, [exe]):
        result = subprocess.run(cytest.limit_prefix(2000000000, 60) + cmd,
            capture_output=True, text=True, timeout=65, env=runtime_test_environment())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        print(result.stdout, end='')


if __name__ == '__main__':
  unittest.main()
