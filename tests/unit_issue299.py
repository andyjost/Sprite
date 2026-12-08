'''Issue #299: comparing a partial set application crosses an unassigned guard.'''
import cytest # from ./lib; must be first
import unittest


class TestIssue299(cytest.TestCase):
  def test_compare_partial_set_application(self):
    child = cytest.run_in_subprocess('''
import curry
module = curry.compile("""
import Control.SetFunctions
import System.IO.Unsafe (compareAnyTerm)

nullGuardGoal :: Ordering
nullGuardGoal =
  let x = True ? False
      p = set id $> x
  in x `seq` compareAnyTerm p p
""")
print([curry.show(value) for value in curry.eval(module.nullGuardGoal)])
''', timeout=60)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    self.assertEqual(child.stdout.strip(), "['EQ', 'EQ']")

  def test_apply_partial_set_application_after_comparison(self):
    child = cytest.run_in_subprocess('''
import curry
module = curry.compile("""
import Control.SetFunctions
import System.IO.Unsafe (compareAnyTerm)

lateGoal :: (Bool, [Bool])
lateGoal =
  let x = True ? False
      p = set const $> x
  in x `seq`
     (compareAnyTerm p p `seq`
      (x, sortValues (evalS (p $> ()))))
""")
for value in curry.eval(module.lateGoal):
  print(curry.show(value))
''', timeout=60)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    self.assertEqual(set(child.stdout.splitlines()),
                     {'(True,[True])', '(False,[False])'})


if __name__ == '__main__':
  unittest.main()
