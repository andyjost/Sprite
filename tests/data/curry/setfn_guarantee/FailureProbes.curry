{-# OPTIONS_FRONTEND -Wno-incomplete-patterns #-}
module FailureProbes where

import Control.SetFunctions
import Data.List (nub)
import System.IO.Unsafe (spawnConstraint)

data Pair = Pair Bool Bool
bad :: Bool
bad = head []
loop :: Bool
loop = loop
slow :: Int -> a -> a
slow n x = if n == 0 then x else slow (n-1) x
v = Pair True True
u = Pair (slow 40 True) True
stuck :: Bool
stuck = ensureNotFree x where x free
count s = length (valuesOf s)
distinct s = nub (sortValues s)

-- Early stops and blocked alternatives from REVFIX520D.
r1 y = isEmpty (set2 (\z a -> v ? Pair z (not a)) bad y)
r2 y = isEmpty (set2 (\z a -> Pair z (not a) ? v) bad y)
r3 y = head (valuesOf (set2 (\z a -> u ? Pair z (not a)) bad y))
r4 = distinct (set1 (\a -> r3empty (a ? False)) True)
r3empty y = isEmpty (set2 (\z a -> u ? Pair z (not a)) bad y)
r5 y = isEmpty (set2 (\z a -> Pair z (not a) ? u ? Pair z a) bad y)
w1 c = count (set2 (\z a -> v ? Pair z (not a) ? Pair (slow 20 z) a) bad c)
w2 c y = count (set3 (\z a b -> v ? Pair z (not a) ? Pair (slow 20 z) (not b)) bad c y)
w3 c = isEmpty (set2 (\z a -> Pair z (not a) ? Pair (slow 20 z) stuck) bad c)
w4 y = isEmpty (set2 (\z b -> Pair (slow 20 z) (not b) ? Pair z loop) bad y)
w5 y = isEmpty (set2 (\z a -> u ? Pair z (not a) ? Pair (slow 20 z) a) bad y)
w6 c y = count (set3 (\z a b -> v ? Pair z (not a) ? Pair (slow 20 z) (not b)
                                   ? Pair z (True ? False)) bad c y)
w7 c y = isEmpty (set3 (\z a b -> Pair z (not a) ? Pair (slow 20 z) (not b)
                                   ? Pair z stuck) bad c y)
w8 c y = isEmpty (set3 (\z a b -> Pair z (not a) ? Pair (slow 20 z) (not b)
                                   ? Pair z loop) bad c y)
w9 = distinct (set1 (\a -> count (set3 (\z c b -> v ? Pair z (not c)
                  ? Pair (slow 20 z) c ? Pair z (not b)) bad (a ? False) a)) True)
w10 c = isEmpty (set2 (\z a -> Pair z (not a) ? Pair (slow 20 z) failed ? Pair z a) bad c)
w11 y = r3empty y
w12 y = isEmpty (set1 (\a -> u ? Pair True (not a)) y)
w13 = isEmpty (set1 (\z -> u ? Pair z stuck) bad)
w14 = isEmpty (set1 (\z -> u ? Pair z loop) bad)
w15 c = [r3empty c]
w16 c = [w12 c]
w17 = isEmpty (set1 (\z -> u ? Pair z stuck) True)
topOne c = count (set2 (\z a -> v ? Pair z (not a)) bad c)
topA c = count (set2 (\z a -> v ? Pair (slow 30 z) True ? Pair z (not a)) bad c)
topB c = count (set2 (\z a -> v ? Pair z (not a) ? Pair (slow 30 z) True) bad c)
fvOne y = topOne y
fvA y = topA y
fvB y = topB y
nestOne = distinct (set1 (\a -> topOne (a ? False)) True)
nestA = distinct (set1 (\a -> topA (a ? False)) True)
nestB = distinct (set1 (\a -> topB (a ? False)) True)
sumAB x y = topA x + topB y
susA = isEmpty (set1 (\z -> Pair (slow 30 z) True ? Pair z stuck) bad)
susB = isEmpty (set1 (\z -> Pair z stuck ? Pair (slow 30 z) True) bad)
susC = isEmpty (set1 (\z -> Pair z True ? Pair z stuck) bad)
susD = isEmpty (set1 (\z -> Pair z stuck ? Pair z True) bad)
susOne = isEmpty (set1 (\z -> Pair z stuck) bad)
lpA = isEmpty (set1 (\z -> Pair (slow 30 z) True ? Pair z loop) bad)
lpB = isEmpty (set1 (\z -> Pair z loop ? Pair (slow 30 z) True) bad)
settled = isEmpty (set1 (\z -> Pair z True ? Pair z loop) bad)
nin1 = sortValues (set1 (\a -> isEmpty (set2 (\z b -> Pair z True ? Pair b True) bad a)) bad)
nin2 = sortValues (set1 (\a -> isEmpty (set2 (\z b -> Pair b True ? Pair z True) bad a)) bad)
nin3 = sortValues (set1 (\a -> isEmpty (set2 (\z b -> Pair z True ? Pair b (not b)) bad a)) bad)
nin4 = sortValues (set1 (\a -> isEmpty (set2 (\z b -> Pair b (not b) ? Pair z True) bad a)) bad)
pending z = v ? Pair z loop
first = case head (valuesOf (set1 pending bad)) of Pair a _ -> a
empty = isEmpty (set1 pending bad)
emptyFair = isEmpty (set1 (\z -> Pair z loop ? v) bad)
settledValue = isEmpty (set1 (\z -> Pair z True ? Pair z loop ? v) bad)
exhaust = null (tail (valuesOf (set1 pending bad)))
cnt = count (set1 (\z -> [True] ? [z,loop]) bad)
cntRec = count (set1 (\z -> [True] ? [z] ? [z,loop]) bad)
cntSus = count (set1 (\z -> [True] ? [z,ensureNotFree x]) bad) where x free
cntRev = count (set1 (\z -> [True] ? [loop,z]) bad)
ch :: Int -> [Bool]
ch n = if n == 0 then [] else (True ? False) : ch (n-1)
choices = isEmpty (set1 (\z -> (z,ch 8)) bad)
alts :: Int -> a -> a
alts n x = if n == 1 then x else x ? alts (n-1) x
sharedBad = let t=replicate 32 True in count (set1 (\z -> alts 32 (z,t)) bad)
sharedTrue = let t=replicate 32 True in count (set1 (\z -> alts 32 (z,t)) True)

-- Field order and provenance controls. Two failing fields in the same
-- alternative differ from failures on opposite sides of a choice.
left z = Pair z bad
right z = Pair bad z
both True y = y
both False _ = failed
fieldA = isEmpty (set1 (\z -> (z,bad)) (failed :: Bool))
fa :: Bool -> Bool
fa x = isEmpty (set1 (\z -> (z,bad)) x)
argFirst = isEmpty (set1 (\z -> both z bad) failed)
badFirst = isEmpty (set1 (\z -> both bad z) (failed :: Bool))
cj x = isEmpty (set1 (\z -> z & True) x)
spawn x = isEmpty (set1 (\z -> spawnConstraint z True) x)
m4 = isEmpty (set1 right failed)
m5 = isEmpty (set1 left failed)
outside = isEmpty (set1 id (failed :: Bool))
eq21 = isEmpty (set1 (const True) (failed :: Bool))
vals = sortValues (set1 (const True) (failed :: Bool))
d2a = sortValues (set1 (\a -> isEmpty (set1 left a)) failed)
d2b = sortValues (set1 (\a -> isEmpty (set1 right a)) failed)
lazyA b = isEmpty (set2 Pair b bad)
lazyB b = isEmpty (set2 Pair bad b)
strictA b = isEmpty (set2 (\x y -> id $!! Pair x y) b bad)
strictB b = isEmpty (set2 (\x y -> id $!! Pair x y) bad b)
middle f = sortValues (set1 (\a -> isEmpty (set1 f a)) failed)
d3a = middle lazyA
d3b = middle lazyB
d3c = middle (\b -> isEmpty (set1 left b))
d3d = middle (\b -> isEmpty (set1 right b))
d3strictA = middle strictA
d3strictB = middle strictB
two1 = sortValues (set1 strictA failed)
two2 = sortValues (set1 strictB failed)
s1 = isEmpty (set1 (\z -> let t=not z in Pair t bad ? Pair bad t) bad)
s2 = isEmpty (set1 (\z -> let t=not z in Pair bad t ? Pair t bad) bad)
s3 = isEmpty (set1 (\z -> let t=not z in Pair t bad ? Pair True t) bad)
s4 = isEmpty (set1 (\z -> let t=not z in Pair True t ? Pair t bad) bad)
c1 c = [isEmpty (set1 left c)]
c2 c = [isEmpty (set1 right c)]
c3 c = isEmpty (set1 left c)
c4 c = isEmpty (set1 right c)
t1 = isEmpty (set1 (\z -> Pair (not (not z)) bad) bad)
t2 = isEmpty (set1 (\z -> Pair bad (not (not z))) bad)
t3 = isEmpty (set1 (\z -> let a=not z; b=not a in Pair b bad ? Pair bad a) bad)
t4 = isEmpty (set1 (\z -> not (not z)) bad)
e1 = isEmpty (set1 (\z -> z ? failed) bad)
e2 = isEmpty (set1 (\z -> failed ? z) bad)
e3 = isEmpty (set1 (\z -> Pair z bad ? Pair z True) bad)
k1 = isEmpty (set1 (\z -> (z,[True,bad])) bad)
k2 = isEmpty (set1 (\z -> ([True,bad],z)) bad)
b1 = (x =:<= failed) &> isEmpty (set1 left x) where x free
b2 = (x =:<= failed) &> isEmpty (set1 right x) where x free
bind z = (y =:<= z) &> y where y free
b3 = isEmpty (set1 (\z -> Pair (bind z) bad) bad)
b4 = isEmpty (set1 (\z -> Pair bad (bind z)) bad)
p1 = isEmpty (set1 (\z -> z & True) False)
p2 = isEmpty (set1 (\z -> z =:= False) True)
p3 = isEmpty (set1 (\z -> if z then True else failed) False)
p4 = isEmpty (set1 (\z -> Pair (z & True) bad) False)
o1 = False & True
o2 = (True =:= False) &> True
o3 = id $!! bad
o4 = [x | x <- [bad]]
o5 = (True,bad)
q1 = isEmpty (set1 (\z -> z == bad) bad)
q2 = isEmpty (set1 (\z -> bad == z) bad)
q3 = isEmpty (set1 (\z -> z && bad) bad)
q4 = isEmpty (set1 (\z -> bad && z) bad)
l1 = isEmpty (set1 (\z -> Pair z loop) bad)
l2 = isEmpty (set1 (\z -> Pair loop z) bad)
oldR1 = isEmpty (set1 (\z -> Pair z stuck) bad)
oldR2 = isEmpty (set1 (\z -> Pair stuck z) bad)
