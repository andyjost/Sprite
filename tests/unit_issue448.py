'''A shared choice must not hide a non-strict self-binding (#448).'''
import cytest # from ./lib; must be first
import unittest


class TestIssue448(cytest.TestCase):
  def check_goal(self, search, expression, expected,
                 definitions='f a b = (a =:<= b) &> not a'):
    code = '''
import os
os.environ['SPRITE_INTERPRETER_FLAGS'] = 'search:%s,jit:off'
os.environ['SPRITE_ROTATION'] = 'steps:65536'
import curry
curry.reset(checker=True)
module = curry.compile(%r)
for value in curry.eval(module.main):
  print(value, flush=True)
''' % (search, '{-# LANGUAGE FunctionalPatterns #-}\n'
              + 'import Control.SetFunctions\n' + definitions
              + '\nmain = ' + expression)
    child = cytest.run_in_subprocess(code, timeout=20, address_space=4 << 30)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
    self.assertCountEqual(child.stdout.splitlines(), expected)

  def test_shared_free_choice_fair(self):
    self.check_goal('fair', 'let r = (y ? False) in f r r where y free', ['True'])

  def test_shared_free_choice_dfs(self):
    self.check_goal('dfs', 'let r = (y ? False) in f r r where y free', ['True'])

  def test_free_fair(self):
    self.check_goal('fair', 'let r = y in f r r where y free', [])

  def test_free_dfs(self):
    self.check_goal('dfs', 'let r = y in f r r where y free', [])

  def test_constructor_choice_fair(self):
    self.check_goal('fair', 'let r = (False ? True) in f r r', ['True', 'False'])

  def test_constructor_choice_dfs(self):
    self.check_goal('dfs', 'let r = (False ? True) in f r r', ['True', 'False'])

  def check_both(self, expression, expected, **kwds):
    for search in ('fair', 'dfs'):
      with self.subTest(search=search):
        self.check_goal(search, expression, expected, **kwds)

  def test_free_on_right(self):
    self.check_both('let r = (False ? y) in f r r where y free', ['True'])

  def test_second_binding(self):
    self.check_both(
        '(x =:<= (y ? False)) &> f x x where x,y free', ['True'])

  def test_functional_pattern_binding(self):
    self.check_both('p (y ? False) where y free', ['True'], definitions='''
f a b = (a =:<= b) &> not a
p (id x) = f x x
''')

  def test_three_bindings(self):
    self.check_both(
        '(x =:<= (y ? False)) &> (z =:<= x) &> f z z where x,y,z free',
        ['True'])

  def test_normalize_binding(self):
    # Returning the bound variable demands it at the root, without not's
    # inductive argument.  PAKCS loops here; Sprite rejects the demanded
    # transparent cycle and keeps the concrete alternative.
    self.check_both(
        '(x =:<= (y ? False)) &> f x x where x,y free', ['False'],
        definitions='f a b = (a =:<= b) &> a')

  def test_normalize_constructor_field(self):
    # The constructor is produced before normalization demands its field,
    # exercising procN's use of the root overload of replace_freevar.
    self.check_both(
        '(x =:<= (y ? False)) &> g x x where x,y free', ['Just False'],
        definitions='g a b = (a =:<= b) &> Just a')

  def test_binding_values(self):
    self.check_both('(x =:<= (y ? False)) &> not x where x,y free',
                    ['True', 'True', 'False'])

  def test_unused_second_binding(self):
    self.check_both(
        '(x =:<= (y ? False)) &> f x x where x,y free', ['True', 'True'],
        definitions='f a b = (a =:<= b) &> True')

  def test_call_around_choice(self):
    self.check_both('let r = id (y ? False) in f r r where y free', ['True'])

  def test_later_constructor_demand(self):
    self.check_both('let r = y ? False in use (g r r) where y free',
                    ['True'], definitions='''
g a b = (a =:<= b) &> Just a
use (Just b) = not b
''')

  def test_outside_decision(self):
    self.check_both(
        'let {r = y ? False; s = sortValues (set2 f r r)} '
        'in (not r,s) where y free',
        ['(True, [True])', '(True, [True])', '(False, [False])'])

  def test_second_binding_inside_set(self):
    self.check_both('sortValues (set0 goal)', ['[True]'], definitions='''
f a b = (a =:<= b) &> not a
goal = (x =:<= (y ? False)) &> f x x where x,y free
''')

  def test_second_binding_set_argument(self):
    self.check_both(
        '(x =:<= (y ? False)) &> sortValues (set2 f x x) where x,y free',
        ['[True]'])

  def test_second_binding_nested_set_argument(self):
    self.check_both(
        '(x =:<= (y ? False)) &> sortValues (set2 inner x x) where x,y free',
        ['[[True]]'], definitions='''
f a b = (a =:<= b) &> not a
inner a b = sortValues (set2 f a b)
''')

  def test_constructor_around_variable(self):
    # Matching Just y with itself exposes an immediate self-binding: this
    # already terminates, unlike the variable below a decided choice.
    self.check_both('let r = (Just y ? Nothing) in f r r where y free',
                    ['Nothing'], definitions='f a b = (a =:<= b) &> a')

  def test_unused_binding(self):
    # Both alternatives succeed in Sprite and PAKCS.  An eager occurs check
    # at binding installation would incorrectly remove the variable branch.
    self.check_both('let r = (y ? False) in f r r where y free',
                    ['True', 'True'], definitions='f a b = (a =:<= b) &> True')

  def test_shared_call_returning_box(self):
    self.check_both('let r = fresh in join r r', ['True'], definitions='''
data Box = Box Bool
f a b = (a =:<= b) &> not a
fresh = Box (y ? False) where y free
join (Box a) (Box b) = f a b
''')

  def test_inside_set(self):
    self.check_both('sortValues (set0 goal)', ['[True]'], definitions='''
f a b = (a =:<= b) &> not a
goal = let r = (y ? False) in f r r where y free
''')

  def test_set_argument(self):
    # PAKCS suspends on an outside free variable.  Sprite escapes its
    # demand; the selected cycle fails outside, rather than yielding [].
    self.check_both(
        'let r = (y ? False) in sortValues (set2 f r r) where y free',
        ['[True]'])

  def test_nested_set_argument(self):
    self.check_both(
        'let r = (y ? False) in sortValues (set2 inner r r) where y free',
        ['[[True]]'], definitions='''
f a b = (a =:<= b) &> not a
inner a b = sortValues (set2 f a b)
''')

  def test_empty_internal_set(self):
    self.check_both('sortValues (set0 goal)', ['[]'], definitions='''
f a b = (a =:<= b) &> not a
goal = let r = (y ? y) in f r r where y free
''')

  def test_failed_set_argument(self):
    self.check_both(
        'let r = (y ? y) in sortValues (set2 f r r) where y free', [])


if __name__ == '__main__':
  unittest.main()
