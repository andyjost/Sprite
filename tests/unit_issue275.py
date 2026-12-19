"""Python variable markers and Curry allocators stay on their capsule side."""
import cytest # from ./lib; must be first
from unit_cpm_primitives import NAMED_GLOBALS


GLOBALS = NAMED_GLOBALS + '''
unbound :: Int
unbound = x where x free
internal :: GlobalT Int
internal = globalT "Closed.internal" unbound
initial :: Bool
initial = (x =:= True) &> x where x free
reduced :: IO Bool
reduced = readGlobalT (globalT "Closed.reduced" initial)
unknownInitial :: Bool
unknownInitial = (x =:= True) &> x where x = unknown
unknownGoal :: IO Bool
unknownGoal = readGlobalT (globalT "Closed.unknown" unknownInitial)
caseInitial :: Bool -> Bool
caseInitial True = (x =:= True) &> x where x free
caseInitial False = False
caseGoal :: IO Bool
caseGoal = readGlobalT (globalT "Closed.case" (caseInitial True))
pin :: Bool -> Bool -> Bool
pin x _ = (x =:= True) &> x
f :: Bool -> Bool
f = pin unknown
run :: (Bool -> Bool) -> Bool
run p = p True
partialInitial :: Bool
partialInitial = run f
partialGoal :: IO Bool
partialGoal = readGlobalT (globalT "Closed.partial" partialInitial)
marker :: Data a => a
marker = id unknown
pinAlias :: Bool -> Bool
pinAlias x = (x =:= True) &> x
aliasGoal :: IO Bool
aliasGoal = readGlobalT (globalT "Closed.alias" (pinAlias marker))
caller :: IO Bool
caller = readGlobalT (globalT "Closed.caller" (pinAlias x)) where x free
python :: Bool -> IO Bool
python x = readGlobalT (globalT "Closed.python" (pinAlias x))
direct :: IO Bool
direct = readGlobalT (globalT "Closed.direct" (pinAlias unknown))
decorate :: Bool -> (Bool, Bool)
decorate x = (x, True)
mixedInitial :: (Bool, Bool)
mixedInitial = decorate initial
mixedGoal :: IO (Bool, Bool)
mixedGoal = readGlobalT (globalT "Closed.mixed" mixedInitial)
'''


def check_globals(budget, case, interpret):
  import curry
  curry.reset(inline_budget=budget, interpret=interpret, jit='off', checker=True)
  if case == 'mixedGoal':
    from unittest import mock
    from curry.icurry import analysis
    from unit_optimize import ifcalls
    rewrite = analysis.Inliner.rewrite
    inspected = []
    def inspect(inliner, function):
      count = rewrite(inliner, function)
      if function.name == 'mixedInitial':
        calls = ifcalls(function)
        assert function.modulename + '.initial' in calls, calls
        assert (function.modulename + '.decorate' in calls) == (budget == 0), calls
        assert inliner.fallbacks == 0, inliner.fallbacks
        inspected.append(True)
      return count
    with mock.patch.object(analysis.Inliner, 'rewrite', inspect):
      module = curry.compile(GLOBALS)
    # A zero budget can skip the inliner pass entirely.
    assert inspected or budget == 0
  else:
    module = curry.compile(GLOBALS)
  if case in ('python', 'anonymous', 'realized'):
    variable = curry.anonymous if case == 'anonymous' else curry.free('x', type='Bool')
    if case == 'realized':
      curry.eval(variable).one()
    goal = module.python(variable)
    key = 'python'
  else:
    goal, key = getattr(module, case), case
  if case == 'internal':
    try:
      list(curry.eval(goal))
    except curry.SuspensionError:
      pass
    else:
      raise AssertionError('internal variable must suspend')
  elif case in ('caller', 'python', 'anonymous', 'realized'):
    try:
      list(curry.eval(goal))
    except curry.EvaluationError as error:
      assert str(error) == ('Data.Global: the initial value of global Closed.'
                            + key + ' depends on its caller'), str(error)
    else:
      raise AssertionError('caller variable must be rejected')
  else:
    expected = (True, True) if case == 'mixedGoal' else True
    assert curry.eval(goal).one() == expected


class TestIssue275(cytest.TestCase):
  def check_budgets(self, case):
    for interpret in ('all', 'off'):
      for budget in (0, 4, 100):
        with self.subTest(budget=budget, interpret=interpret):
          proc = cytest.run_in_subprocess(
              'from unit_issue275 import check_globals\n'
              'check_globals(%r, %r, %r)' % (budget, case, interpret), timeout=90)
          self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

  def test_internal_variable_suspends(self):
    self.check_budgets('internal')

  def test_closed_initializer_binds_variable(self):
    self.check_budgets('reduced')

  def test_explicit_unknown(self):
    self.check_budgets('unknownGoal')

  def test_declaring_case(self):
    self.check_budgets('caseGoal')

  def test_partial_unfolding(self):
    self.check_budgets('partialGoal')

  def test_alias_elimination(self):
    self.check_budgets('aliasGoal')

  def test_direct_unknown_is_inside(self):
    self.check_budgets('direct')

  def test_declared_caller_variable(self):
    self.check_budgets('caller')

  def test_python_variable(self):
    self.check_budgets('python')

  def test_anonymous_variable(self):
    self.check_budgets('anonymous')

  def test_realized_python_variable(self):
    self.check_budgets('realized')

  def test_mixed_callees(self):
    self.check_budgets('mixedGoal')
