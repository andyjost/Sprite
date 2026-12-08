'''Restarting steps reach the collector without changing rewrite counts (#272).'''
import cytest # from ./lib; must be first
import json, os, unittest
from unittest import mock


CHILD = r'''
import curry, json
curry.reset(backend='cxx', jit='off', rotation='steps:65536')
m = curry.compile("""module RestartSafepoint where
import Control.SetFunctions
bound :: Int
bound = 1 + (id $## ((x =:= 41) &> x)) where x free
private :: Int
private = narrow x `seq` (const 42 $## (const x :: Bool -> Bool))
  where x free
narrow :: Bool -> Int
narrow True = 1
narrow False = 2
substitution :: Int
substitution = (x =:= 41) &> (1 + x) where x free
normal :: [Int]
normal = (x =:= 41) &> [x] where x free
capsule :: Int
capsule = head (sortValues (set0 bound))
nested :: Int
nested = head (sortValues (set0 capsule))
""")
results = {}
for name in ('bound', 'private', 'substitution', 'normal', 'capsule', 'nested'):
  before = curry.stats()
  values = list(curry.eval(getattr(m, name)))
  after = curry.stats()
  results[name] = dict(values=values, **{
      key: after[key] - before[key] for key in ('steps', 'forks', 'collections')})
print(json.dumps(results))
'''


class TestRestartSafepoint(cytest.TestCase):
  def test_restart_collections_and_counters(self):
    # Each child has a timeout: a lost restart can loop inside native code.
    # Leave interpret to the runner so the same test covers all and off.
    results = []
    for stress in ('0', '1'):
      with mock.patch.dict(os.environ, {'SPRITE_GC_STRESS': stress}):
        proc = cytest.run_in_subprocess(CHILD, timeout=120)
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      results.append(json.loads(proc.stdout))
    expected = dict(bound=[42], private=[42, 42], substitution=[42],
                    normal=[[41]], capsule=[42], nested=[42])
    for name, values in expected.items():
      plain, stress = (result[name] for result in results)
      print(name, 'plain', plain, 'stress', stress)
      with self.subTest(goal=name):
        self.assertEqual(plain['values'], values)
        self.assertEqual(stress['values'], values)
        self.assertGreater(plain['steps'], 0)
        self.assertEqual(stress['steps'], plain['steps'])
        self.assertEqual(stress['forks'], plain['forks'])
        self.assertGreaterEqual(stress['collections'], stress['steps'])


if __name__ == '__main__':
  unittest.main()
