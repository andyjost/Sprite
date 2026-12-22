"""Lazy bindings preserve call-time choice and strict repeated variables."""
import cytest # from ./lib; must be first
import json
import unittest


SOURCE = '''{-# LANGUAGE FunctionalPatterns #-}
import Control.SetFunctions
pickB :: Bool -> Bool
pickB True = False ? True
idpair :: a -> (a,a)
idpair a = (a,a)
g :: (Bool,Bool) -> Bool
g (idpair a) = a
data Box = Box Bool
unbox (Box v) = v
lazyBinderFirst = let r = not x in ((x =:<= False) &> (True,r)) ? (False,r) where x free
lazyBinderLast = let r = not x in (False,r) ? ((x =:<= False) &> (True,r)) where x free
strictBinderFirst = let r = not x in ((x =:= False) &> (True,r)) ? (False,r) where x free
strictBinderLast = let r = not x in (False,r) ? ((x =:= False) &> (True,r)) where x free
readerBeforeLazy = let r = not x in case r of {True -> (x =:<= False) &> (True,r); False -> (x =:<= False) &> (False,r)} where x free
readerBeforeStrict = let r = not x in case r of {True -> (x =:= False) &> (True,r); False -> (x =:= False) &> (False,r)} where x free
sharedNegation = let r = not x in ((x =:<= False) &> (r,r)) ? ((x =:<= True) &> (r,r)) where x free
repeatUnusedBinding = let b = x =:<= (failed :: Bool) in b &> (b &> True) where x free
singleConstructor = let r = unbox x in (x =:<= Box False) &> r where x free
sharedBooleanCall = let r = pickB x in (x =:<= True) &> (r,r) where x free
mergedClassCall = let r = pickB y in (x =:= y) &> ((x =:<= True) &> (r,r)) where x,y free
consumedBinding = (x =:<= False) &> (not x,not x) where x free
boundCapsule = (x =:<= False) &> sortValues (set1 not x) where x free
classSibling = let r = not y in ((x =:= y) &> ((x =:<= False) &> (r,r))) ? ((x =:<= False) &> (r,r)) where x,y free
mutualCycle = (x =:<= y) &> ((y =:<= x) &> not x) where x,y free
functionCycle = (x =:<= id x) &> not x where x free
selfHelper a b = (a =:<= b) &> not a
choiceSelf = let r = y ? False in selfHelper r r where y free
strictGuardCall = let r = (x =:= True) &> (False ? True) in (x =:<= True) &> (r,r) where x free
separateCycleSibling = ((x =:<= True) &> not x) ? ((x =:<= y) &> ((y =:<= x) &> not x)) where x,y free
sharedCycle = let r = not x in ((x =:<= True) &> r) ? ((x =:<= y) &> ((y =:<= x) &> r)) where x,y free
openBindingCall = let r = pickB x in (x =:<= y) &> ((y =:<= True) &> (r,r)) where x,y free
strictApplyCall = let r = pickB $! x in (x =:<= True) &> (r,r) where x free
normalApplyCall = let r = pickB $!! x in (x =:<= True) &> (r,r) where x free
patternCall = let r = pickB (g (x,x)) in (x =:<= True) &> (r,r) where x free
sharedCallCapsule = (x =:<= True) &> sortValues (set1 (idpair . pickB) x) where x free
mergedConsumed = (x =:= y) &> ((x =:<= False) &> (not x,not y)) where x,y free
lastFP :: Data a => [a] -> a
lastFP (_ ++ [x]) = x
view [] = []
view (x:xs) = x : view xs
plainBool :: Bool
plainBool = lastFP (replicate 4 True)
boundBool :: Bool
boundBool = (xs =:<= replicate 4 True) &> lastFP xs where xs free
viewedBool :: Bool
viewedBool = (xs =:<= replicate 4 True) &> lastFP (view xs) where xs free
plainInt :: Int
plainInt = lastFP (replicate 4 1)
boundInt :: Int
boundInt = (xs =:<= replicate 4 1) &> lastFP xs where xs free
viewedInt :: Int
viewedInt = (xs =:<= replicate 4 1) &> lastFP (view xs) where xs free
'''

# Shared calls make one choice per answer, so pairs are diagonal.
# Cyclic demands fail; unused lazy bindings need not demand their RHS.
# Duplicate goals from the probe sources live in the issue test files.
EXPECTED = {'lazyBinderFirst': ['(False, False)', '(False, True)', '(True, True)'],
 'lazyBinderLast': ['(False, False)', '(False, True)', '(True, True)'],
 'strictBinderFirst': ['(False, False)', '(False, True)', '(True, True)'],
 'strictBinderLast': ['(False, False)', '(False, True)', '(True, True)'],
 'readerBeforeLazy': ['(True, True)'],
 'readerBeforeStrict': ['(True, True)'],
 'sharedNegation': ['(False, False)', '(True, True)'],
 'repeatUnusedBinding': ['True'],
 'singleConstructor': ['False'],
 'sharedBooleanCall': ['(False, False)', '(True, True)'],
 'mergedClassCall': ['(False, False)', '(True, True)'],
 'consumedBinding': ['(True, True)'],
 'boundCapsule': ['[True]'],
 'classSibling': ['(True, True)', '(True, True)', '(False, False)'],
 'mutualCycle': [],
 'functionCycle': [],
 'choiceSelf': ['True'],
 'strictGuardCall': ['(False, False)', '(True, True)'],
 'separateCycleSibling': ['False'],
 'sharedCycle': ['False'],
 'openBindingCall': ['(False, False)', '(True, True)'],
 'strictApplyCall': ['(False, False)', '(True, True)'],
 'normalApplyCall': ['(False, False)', '(True, True)'],
 'patternCall': ['(False, False)', '(True, True)'],
 'sharedCallCapsule': ['[(False, False), (True, True)]'],
 'mergedConsumed': ['(True, True)'],
 'plainBool': ['True'],
 'boundBool': ['True'],
 'viewedBool': ['True'],
 'plainInt': ['1'],
 'boundInt': ['1'],
 'viewedInt': ['1']}

# sharedBooleanCall: #251; observed today: (False, False), (False, True), (True, False), (True, True).
# mergedClassCall: #251; observed today: (False, False), (False, True), (True, False), (True, True).
# openBindingCall: #251; observed today: (False, False), (False, True), (True, False), (True, True).
# strictApplyCall: #251; observed today: (False, False), (False, True), (True, False), (True, True).
# normalApplyCall: #251; observed today: (False, False), (False, True), (True, False), (True, True).
# patternCall: #251; observed today: (False, False), (False, True), (True, False), (True, True).
# sharedCallCapsule: #251; observed today: one list of all four pairs.
FAILURES = ['sharedBooleanCall', 'mergedClassCall', 'openBindingCall', 'strictApplyCall', 'normalApplyCall', 'patternCall', 'sharedCallCapsule']


def observe(source, names, search, mode):
  import curry
  results = []
  for repeat in range(3):
    curry.reset(search=search, interpret=mode, jit='off',
                rotation='steps:65536', checker=True)
    module = curry.compile(source)
    results.append({name: [str(v) for v in curry.eval(getattr(module, name))]
                    for name in names})
  print(json.dumps(results), flush=True)


def install_tests(cls, source, expected, failures):
  # One child per setting; assertions remain separate per goal and setting.
  @classmethod
  def setUpClass(cls):
    cls.observed = {}
    for search in ('fair', 'dfs'):
      for mode in ('new', 'all'):
        child = cytest.run_in_subprocess(
            'from unit_lazy_binding_sharing import observe\n'
            'observe(%r, %r, %r, %r)' %
            (source, list(expected), search, mode),
            timeout=60, address_space=4 << 30)
        if child.returncode:
          raise AssertionError(child.stdout + child.stderr)
        cls.observed[search, mode] = json.loads(child.stdout)
        print(search, mode, child.stdout.strip(), flush=True)
  cls.setUpClass = setUpClass
  for name, answers in expected.items():
    for search in ('fair', 'dfs'):
      for mode in ('new', 'all'):
        for repeat in range(3):
          def test(self, name=name, answers=answers, search=search,
                   mode=mode, repeat=repeat):
            self.assertCountEqual(self.observed[search, mode][repeat][name], answers)
          if name in failures:
            test = unittest.expectedFailure(test)
          setattr(cls, 'test_%s_%s_%s_repeat%d' %
                  (name, search, mode, repeat), test)


class TestLazyBindinglazybindingsharing(cytest.TestCase):
  pass


install_tests(TestLazyBindinglazybindingsharing, SOURCE, EXPECTED, FAILURES)


if __name__ == '__main__':
  unittest.main()
