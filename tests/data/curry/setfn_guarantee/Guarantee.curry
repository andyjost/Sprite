{-# LANGUAGE FunctionalPatterns #-}
{-# OPTIONS_FRONTEND -Wno-incomplete-patterns -Wno-overlapping #-}
module Guarantee where

import Control.SetFunctions
import Data.List (nub)

data Pair = Pair Bool Bool
data Light = Red | Amber | Green

bad :: Bool
bad = head []
slow :: Int -> a -> a
slow n z = if n == 0 then z else slow (n-1) z
ok :: Bool -> Bool
ok a = if a then True else failed
loop :: Bool
loop = loop

-- Race, Esc and the escape-last probes. solve supplies the trailing
-- coordinates of the original tuples. Observe sets, not copy counts.
race y = Pair True (not y) ? Pair True True
r2m x = isEmpty (set1 race x)
raceTuple x = (isEmpty (set1 race x),x)
r4m = nub (sortValues (set1 (\a -> isEmpty (set1
        (\c -> Pair (slow 40 True) True ? Pair True (not c)) (a ? False))) True))
rawR4m = length (valuesOf (set1 (\a -> isEmpty (set1
        (\c -> Pair (slow 40 True) True ? Pair True (not c)) (a ? False))) True))
mem2 :: Bool -> Bool
mem2 x = valueOf True (set1 (\a -> (True ? True) ? a) x)
local _ = mem2 x where x free
sizeM = nub (sortValues (set1 local True))
rawSizeM = length (valuesOf (set1 local True))
failA x = isEmpty (set1 (\a -> let t=bad in Pair (not a) t ? Pair t True) x)
failB x = isEmpty (set1 (\a -> let t=bad in Pair t True ? Pair (not a) t) x)
failAdeep x = isEmpty (set1 (\a -> let t=bad in (not a,[t]) ? (t,[True])) x)
xy x y = isEmpty (set2 (\a b -> slow 40 (ok a) ? ok b) x y)
yx x y = isEmpty (set2 (\a b -> ok b ? slow 40 (ok a)) x y)
e1 = isEmpty (set2 (\a b -> ok a ? ok b) (False ? False) failed)
dead x = isEmpty (set1 not x)
zero x = isEmpty (set1 (\a -> Pair (not a) bad) x)
lost x = isEmpty (set1 (\a -> not a ? loop) x)
lostC :: Bool -> Bool
lostC x = isEmpty (set1 (\a -> a ? loop) x)
found x = isEmpty (set1 (\a -> not a ? (loop ? True)) x)
wait x = isEmpty (set1 (\a -> not a ? ensureNotFree y) x) where y free
wake x = isEmpty (set1 (\a -> ensureNotFree a ? not a) x)
onlyWait :: Bool -> Bool
onlyWait x = isEmpty (set1 ensureNotFree x)
inner x = isEmpty (set1 (\a -> isEmpty (set1 not a) ? slow 40 True) x)
twice x = let s = set1 (\a -> not a ? True) x in (isEmpty s,nub (sortValues s))
cross x = let t = not x in (isEmpty (set1 (\a -> a ? True) t),isEmpty (set1 id t))
arg x = let t = not x in (isEmpty (set1 (\a -> a ? True) t),t)
bound x = (x =:<= False) &> isEmpty (set1 (\a -> not a ? True) x)
member x = valueOf True (set1 (\a -> slow 40 True ? a) x)
memberLocal _ = member x where x free
countMember = nub (sortValues (set1 memberLocal True))
rawCountMember = length (valuesOf (set1 memberLocal True))
late x = isEmpty (set1 (\a -> let t=bad in
           Pair (slow 40 t) True ? Pair (not a) t) x)
lateBoth x y = isEmpty (set2 (\a b -> let t=bad in
           Pair (slow 40 t) True ? Pair (not a) t ? Pair (not b) True) x y)
split = nub (sortValues (set1 (\b -> failA (b ? False)) True))
rawSplit = length (valuesOf (set1 (\b -> failA (b ? False)) True))
twoCaps x = (isEmpty (set1 race x), isEmpty (set1 race x))
topC :: Bool -> Bool
topC c = isEmpty (set1 race c)

-- The raw order observations are diagnostic controls, not laws.
three _ = (True ? True) ? False
hd2 = head (valuesOf (set1 three True))
headN x = head (valuesOf (set1 (\a -> not a ? True) x))
reader = let s = set1 (\_ -> slow 40 True ? False) True
         in (head (valuesOf s),head (valuesOf s))
selB = selectValue (set1 three True)
v2l = do xs <- values2list (set1 three True)
         return (nub xs)
loopOnly = isEmpty (set1 (\_ -> loop) True)
loopL = isEmpty (set1 (\_ -> loop ? True) True)
budget = True ? loop

-- #520, #528. Keep both orders and both readings of the caller.
h z = let t=bad in Pair z t ? Pair t True
n1 = isEmpty (set1 (\z -> let t=bad in Pair t True ? Pair z t) bad)
n2 = isEmpty (set1 h bad)
n2slow = isEmpty (set1 (\z -> let t=bad in slow 40 (Pair z t) ? Pair t True) bad)
n2nest = sortValues (set1 (\w -> isEmpty (set1 h w)) bad)
n2cnt = length (valuesOf (set1 h bad))
body z a = let t=bad in (not a,z,t) ? (t,True,True)
failZ x = isEmpty (set2 body bad x)
failZT = isEmpty (set2 body bad True)
failZF = isEmpty (set2 body bad False)
failZpre x = (x =:= (True ? False)) &> isEmpty (set2 body bad x)
failZpreR x = (x =:= (False ? True)) &> isEmpty (set2 body bad x)
failZc c = isEmpty (set2 body bad c)

-- REVNARROW5. No prefix interpretation: sample whole integers.
pin :: Int -> Int -> [Bool]
pin x y = sortValues (set2 (\a b -> a =:= b) x y)
pinE :: Int -> Int -> Bool
pinE x y = isEmpty (set2 (\a b -> a =:= b) x y)
mixBody :: Int -> Int -> Int
mixBody a b = 1 ? ((a =:= b) &> 2)
mix x y = sortValues (set2 mixBody x y)
mixMin :: Int -> Int -> Int
mixMin x y = minValue (set2 (\a b -> 5 ? ((a =:= b) &> 2)) x y)
mixFold x y = foldValues (+) 0 (set2 mixBody x y)
mixEmpty x y = isEmpty (set2 mixBody x y)
mixChoose x y = chooseValue (set2 mixBody x y)
mixSelect x y = selectValue (set2 mixBody x y)
equalB :: Bool -> Bool -> Bool
equalB x y = isEmpty (set2 (=:=) x y)
notB x y = isEmpty (set2 (\a b -> (a =:= b) &> not a) x y)
one :: Int -> Bool
one 1 = True
plainOne x = isEmpty (set1 one x)
unifyOne x = (isEmpty (set1 (\z -> z =:= (1::Int)) x), x)
pz x y = isEmpty (set1 one x) &> pin x y
ka :: Int -> Int
ka 1 = 0
ka 6 = 0
kb :: Int -> Int
kb 6 = 0
kb (-3) = 0
kb 2 = 0
gA x = isEmpty (set1 ka x)
pinG x y = gA x &> pinE x y
p16 x y = gA x &> sortValues (set2 (\a b -> ((a =:= b) &> ka b) ? kb a) x y)

-- NestedShare and Reopen. The gate excludes the spinning world.
use s = isEmpty s
g :: Bool -> Bool
g u = let s=set1 id u in isEmpty s ? isEmpty (set1 use s)
g2 :: Bool -> Bool
g2 u = let s=set1 id u in isEmpty (set1 use s) ? isEmpty s
main1 = isEmpty (set1 g failed)
main2 = isEmpty (set1 g2 failed)
main3 = isEmpty (set1 g True)
spin False = loop
spin True = failed
outer y = isEmpty (set1 spin y)
gate False _ = failed
gate True y = isEmpty (set1 outer y)
gate1 False _ = failed
gate1 True y = isEmpty (set1 spin y)
reopen1 x = gate x x
reopen2 x = let b=not x in gate b b
reopen3 x = let b = if x then False else True in gate b b
reopen4 x = gate1 x x

-- LateRet and #251; keep sharing in the Curry source.
nt True = False
nt False = True
both x = (nt x,x)
f (both x) = x
lateRet1 = f (False,True)
lateRet2 = f (True,False)
lateRet3 = f (True,True)
lateRet x y = f (x,y)
pick :: Int -> Int
pick n = if n == 1 then 0 ? 1 else failed
pickB True = False ? True
idpair a = (a,a)
unpair (idpair a) = a
sharedIntegerCall x = let r=pick x in (x =:<= 1) &> (r,r)
sharedBooleanCall x = let r=pickB x in (x =:<= True) &> (r,r)
mergedClassCall x y = let r=pickB y in (x =:= y) &> ((x =:<= True) &> (r,r))
openBindingCall x y = let r=pickB x in (x =:<= y) &> ((y =:<= True) &> (r,r))
strictApplyCall x = let r=pickB $! x in (x =:<= True) &> (r,r)
normalApplyCall x = let r=pickB $!! x in (x =:<= True) &> (r,r)
patternCall x = let r=pickB (unpair (x,x)) in (x =:<= True) &> (r,r)
sharedCallCapsule x = (x =:<= True) &> sortValues (set1 (idpair . pickB) x)

-- Apply the member outside the capsule. The call must still share x
-- with solve's binding and with the tag of the caller's choice (#530).
pv x = selectValue (set1 (\c -> (&&) c) x) True
pvLambda x = selectValue (set1 (\c u -> c && u) x) True
pvLazy x = selectValue (set1 (\c -> (&&) (not c)) x) True
pvNested x = sortValues (set1 pv x)

-- The caller can also supply the function, directly or inside data.
viaId x = selectValue (set1 id ((&&) x)) True
viaLam x = selectValue (set1 (\f -> f) (\u -> x && u)) True
viaJust x = case selectValue (set1 Just ((&&) x)) of Just f -> f True
viaData x = case selectValue (set1 id (Just ((&&) x))) of Just f -> f True
viaSnd x = selectValue (set1 snd (x, (&&) x)) True

-- New controls: no, some or all alternatives need the outside;
-- repeated arguments share their choice. Use idempotent observations.
none :: Bool -> [Bool]
none x = sortValues (set1 (\_ -> True ? False) x)
some x = nub (sortValues (set1 (\a -> not a ? True) x))
cover x = (isEmpty (set1 (\a -> not a ? True) x), x)
allNeed x = sortValues (set1 (\a -> not a ? a) x)
shared x = sortValues (set2 (\a b -> (not a,not b)) x x)
nested = isEmpty (set1 (\b -> notEmpty (set1 not b)) True)
mixed x = isEmpty (set1 (\a -> not a ? failed) x)
inside x = isEmpty (set1 (\a -> (failed :: Bool,not a)) x)
signal Red = False
signal Amber = False
signal Green = True
lights x = notEmpty (set1 (ok . signal) x)
integer :: Int -> Bool
integer x = isEmpty (set1 (\_ -> True) x)
signed :: Int -> (Int,Bool)
signed x = (x,integer x)
ordering :: Ordering -> Bool
ordering x = isEmpty (set1 (\a -> a =:= EQ) x)
direct x = set1 (\a -> (True ? True) ? not a) x
vt x = (set1 (\a -> a ? not a) x, x)
vv x = set1 (\a -> set1 (\b -> b ? not b) a) x
data Box = Box (Values Bool)
boxed x = Box (set1 (\a -> a ? a ? not a) x)
pairResult x = Pair (r2m x) x
same :: Bool -> Bool -> Bool
same x y = x =:= y
emptyNow = isEmpty (set0 (True ? loop))
nonemptyNow = notEmpty (set0 (True ? loop))
single x = set1 not x
chooseOne x = fst (choose (single x))
chooseAny x = chooseValue (single x)
selectOne x = fst (select (single x))
selectAny x = selectValue (single x)
mapped x = sortValues (mapValues not (single x))
folded x = foldValues (||) False (single x)
filtered x = notEmpty (filterValues id (single x))
minimumOf x = minValue (single x)
maximumOf x = maxValue (single x)
minimumBy x = minValueBy compare (single x)
maximumBy x = maxValueBy compare (single x)
sortedBy x = sortValuesBy (>=) (single x)
asList = values2list (single False)
printed = printValues (set0 (failed :: Bool))
