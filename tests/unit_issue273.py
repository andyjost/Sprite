"""Ground normalization accepts function values unchanged (#273, reading A)."""
import cytest # from ./lib; must be first
import json
import unittest


SOURCE = '''module GroundFunctions where
import Control.SetFunctions
import System.IO.Unsafe (isVar)

hidden :: Int -> Bool
hidden n = if n == 0 then x else hidden (n-1) where x free
pause :: Int -> ()
pause n = if n == 0 then () else pause (n-1)
small :: Int
small = let c = hidden 0 in
  (pause 20 `seq` (const 1 $## (const c :: Bool -> Bool))) ? (c `seq` failed)

g :: [Bool] -> Int
g x = 0 ? (const 1 $## (const x :: Bool -> [Bool]))
goal :: Int
goal = x `seq`
  (let (first, rest) = select (set1 g x)
   in first `seq`
        (((x =:<= []) &> selectValue rest) ? selectValue rest))
  where x free
narrowGoal :: Int
narrowGoal = x `seq`
  (let (first, rest) = select (set1 g x)
   in first `seq`
        (((x =:= []) &> selectValue rest) ? selectValue rest))
  where x free
choiceGoal :: Int
choiceGoal = let x = [] ? y in y `seq`
  (let (first, rest) = select (set1 g x)
   in first `seq`
        (((x =:= []) &> selectValue rest) ? selectValue rest))
  where y free
localProbe :: Bool -> Int
localProbe x = let y = True ? False in y `seq`
  ((x =:<= y) &> (const 1 $## (const x :: Bool -> Bool)))
localGoal :: [Int]
localGoal = x `seq` sortValues (set1 localProbe x) where x free

test :: Bool -> Int
test x = x `seq` (const 1 $## (const (True ? x) :: Bool -> Bool))
mixed :: Int
mixed = test x where x free
direct :: Int
direct = x `seq` (const 1 $## (const x :: Bool -> Bool)) where x free
storedFailure :: Int
storedFailure = const 1 $## (const failed :: Bool -> Bool)
storedCycle :: Int
storedCycle = const 1 $## (const xs :: Bool -> [Bool]) where xs = True:xs
preserved :: Bool
preserved = x `seq`
  (let f = const x :: () -> Bool
   in (const 1 $## f) `seq`
        (if isVar x then (x =:= True) &> f () else False))
  where x free
nested :: Int
nested = x `seq` (const 1 $## Just (const x :: Bool -> Bool)) where x free
dataWait :: Int
dataWait = x `seq`
  (const 1 $## (Just (const x :: Bool -> Bool), y :: Bool)) where x,y free
dataReady :: Int
dataReady = x `seq`
  (const 1 $## (Just (const x :: Bool -> Bool), True)) where x free
dataChoice :: Int
dataChoice = const 1 $## Just (True ? False)
dataMixed :: Int
dataMixed = x `seq` (const 1 $## Just (True ? x)) where x free
dataFailure :: Int
dataFailure = const 1 $## (True, failed :: Bool)
constructorFunction :: Int
constructorFunction = x `seq` (const 1 $## ((:) x :: [Bool] -> [Bool]))
  where x free
groundAlias :: Int
groundAlias = x `seq` (groundNormalForm (const x :: Bool -> Bool) `seq` 1)
  where x free
normalAlias :: Int
normalAlias = x `seq` (normalForm (const x :: Bool -> Bool) `seq` 1)
  where x free
normalApply :: Int
normalApply = x `seq` (const 1 $!! (const x :: Bool -> Bool)) where x free
setApply :: Int
setApply = x `seq` selectValue (evalS (set (const 1) $##> (const x :: Bool -> Bool)))
  where x free
setCapture :: Int
setCapture = x `seq` selectValue (evalS (set (const 1) $##< (const x :: Bool -> Bool)))
  where x free
inside :: [Int]
inside = x `seq` sortValues (set1 test x) where x free
'''


# Reading A: a stored free variable or computation is not a ground demand.
# The issue's former one-answer-then-wait expectation becomes two answers.
EXPECTED = {
    'small': (['1'], 'end'),
    'goal': (['1', '1'], 'end'),
    'narrowGoal': (['1', '1'], 'end'),
    'choiceGoal': (['1', '1', '1'], 'end'),
    'localGoal': (['[1, 1]'], 'end'),
    'mixed': (['1'], 'end'),
    'direct': (['1'], 'end'),
    'storedFailure': (['1'], 'end'),
    'storedCycle': (['1'], 'end'),
    'preserved': (['True'], 'end'),
    'nested': (['1'], 'end'),
    'dataWait': ([], 'suspend'),
    'dataReady': (['1'], 'end'),
    'dataChoice': (['1', '1'], 'end'),
    'dataMixed': (['1'], 'suspend'),
    'dataFailure': ([], 'end'),
    'constructorFunction': (['1'], 'end'),
    'groundAlias': (['1'], 'end'),
    'normalAlias': (['1'], 'end'),
    'normalApply': (['1'], 'end'),
    'setApply': (['1'], 'end'),
    'setCapture': (['1'], 'end'),
    'inside': (['[1]'], 'end'),
}


def observe(search, rotation, jit, budget):
  import curry
  flags = dict(search=search, rotation=rotation, inline_budget=budget,
               checker=True)
  if jit != 'default':
    flags['jit'] = jit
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
    observations[name] = (sorted(values), ending)
  print(json.dumps(observations), flush=True)


GLOBAL_SOURCE = '''
keep :: Int -> Bool -> Bool
keep n x = if n == 0 then x else keep (n-1) x
nested :: Int
nested = x `seq`
  (globalT "GroundFunctions.nested" (Just (const x :: Bool -> Bool)) `seq` 1)
  where x free
operand :: Int
operand = x `seq`
  (globalT "GroundFunctions.operand" (const (keep 20 x) :: Bool -> Bool) `seq` 1)
  where x free
lazyFailure :: Int
lazyFailure = globalT "GroundFunctions.failure"
  (const failed :: Bool -> Bool) `seq` 1
cycleValue :: Int
cycleValue = globalT "GroundFunctions.cycle"
  (const xs :: Bool -> [Bool]) `seq` 1 where xs = True:xs
makeFunction :: Int -> (Bool -> Bool)
makeFunction n = if n == 0 then x `seq` const x else makeFunction (n-1)
  where x free
internal :: Int
internal = globalT "GroundFunctions.internal" (makeFunction 20) `seq` 1
'''


def check_globals(search, rotation, mode):
  import curry
  from unit_cpm_primitives import NAMED_GLOBALS
  curry.reset(search=search, rotation=rotation, interpret=mode, jit='off',
              checker=True)
  module = curry.compile(NAMED_GLOBALS + GLOBAL_SOURCE)
  # #266 retains its separate closure check; #273's reading A applies to
  # ground normalization, not to the definition of shared global state.
  for name in ('nested', 'operand'):
    try:
      list(curry.eval(getattr(module, name)))
    except curry.EvaluationError as error:
      assert str(error) == ('Data.Global: the initial value of global '
                            'GroundFunctions.' + name + ' depends on its caller')
    else:
      raise AssertionError('caller-dependent global initializer succeeded')
  # Structural inspection must neither demand stored failure nor unfold a
  # cycle; an internal free capture still waits without a caller error.
  for name in ('lazyFailure', 'cycleValue'):
    assert list(curry.eval(getattr(module, name))) == [1], name
  try:
    list(curry.eval(module.internal))
  except curry.SuspensionError:
    pass
  else:
    raise AssertionError('internal free capture did not suspend')


class TestGroundFunctions(cytest.TestCase):
  def test_global_initialization_keeps_capture_validation(self):
    for mode in ('all', 'off'):
      for search, rotation in (('fair', 'steps:1'),
                               ('fair', 'steps:65536'),
                               ('dfs', 'steps:65536')):
        with self.subTest(mode=mode, search=search, rotation=rotation):
          child = cytest.run_in_subprocess(
              'from unit_issue273 import check_globals\ncheck_globals(%r, %r, %r)'
              % (search, rotation, mode),
              timeout=60, address_space=4194304 * 1024)
          self.assertEqual(child.returncode, 0, child.stdout + child.stderr)

  def test_orders_budgets_and_jit(self):
    # The two fair rotations reproduce the original shared-call race;
    # depth-first search supplies its original successful ordering.
    for budget in (0, 4, 100):
      for jit in ('off', 'default'):
        for search, rotation in (('fair', 'steps:1'),
                                 ('fair', 'steps:65536'),
                                 ('dfs', 'steps:65536')):
          with self.subTest(budget=budget, jit=jit, search=search,
                            rotation=rotation):
            child = cytest.run_in_subprocess(
                'from unit_issue273 import observe\nobserve(%r, %r, %r, %r)'
                % (search, rotation, jit, budget),
                timeout=60, address_space=4194304 * 1024)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
            observed = json.loads(child.stdout)
            # Keep observations in the verbose log even on the unchanged head.
            print(budget, jit, search, rotation, child.stdout.strip(), flush=True)
            for name, (values, ending) in EXPECTED.items():
              with self.subTest(goal=name):
                self.assertEqual(observed[name], [values, ending])


if __name__ == '__main__':
  unittest.main()
