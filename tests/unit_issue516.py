"""A hot compile can outlive the goal that triggered it (#516)."""
import cytest  # from ./lib; must be first
from pathlib import Path
from unit_cxx_tiered import ProgramTestCase


class TestLateCompile(ProgramTestCase):
  def test_failure_at_end_of_goal(self):
    steps = []
    for n in (8, 16):
      name = 'LateCompile%d' % n
      Path(self.tmpdir, name + '.curry').write_text('''
loop :: Int -> Int
loop n = if n == 0 then 42 else loop (n - 1)
main = loop %d
''' % n)
      # Start the worker on the last decrement. Compile the reference
      # last so interpret:new cannot load its object instead of going hot.
      results = [self.run_failed_compile(name, mode, SPRITE_JIT_THRESHOLD=str(n))
                 for mode in ('new', 'all')]
      expected = self.run_child(name, 'off', self.tmpdir)
      self.assertEqual(expected[0], '42')
      self.assertEqual(results, [expected, expected])
      steps.append(expected[1])
    self.assertGreater(steps[1], steps[0])
    self.assertLessEqual(steps[1], 2 * steps[0])
