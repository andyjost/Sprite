"""A Python-built set1 must keep const True as a function value (#453)."""
import cytest  # from ./lib; must be first
import unittest


PROGRAM = '''
import os
os.environ['SPRITE_INTERPRETER_FLAGS'] = %r
import curry
P = curry.import_('Prelude')
S = curry.import_('Control.SetFunctions')
t = curry.term(S.set1(P.const, True), type='Values (Bool -> Bool)')
print(list(curry.eval(t)))
'''


class TestIssue453(cytest.TestCase):
  def test_set1_const(self):
    for flags in ('', 'interpret:all,jit:off', 'interpret:off', 'jit:eager'):
      with self.subTest(flags=flags or 'default'):
        child = cytest.run_in_subprocess(PROGRAM % flags, timeout=60, address_space=4 << 30)
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertEqual(child.stdout.splitlines(), ['[Values [const True]]'])


if __name__ == '__main__':
  unittest.main()
