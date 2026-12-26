{-# OPTIONS_FRONTEND -Wno-incomplete-patterns #-}
module GateProbes where

-- Finite reductions of the additional REVNARROW5 gate table. No saved
-- prefixes: the last four goals ask about one ground witness at a time.
import Control.SetFunctions

ka, kb, kc, one, oddGate :: Int -> Int
ka 1 = 0
ka 6 = 0
kb 6 = 0
kb (-3) = 0
kb 2 = 0
kc 0 = 0
kc 7 = 0
one 1 = 0
oddGate 3 = 0
oddGate 5 = 0
gA x = isEmpty (set1 ka x)
gB x = isEmpty (set1 kb x)
gC x = isEmpty (set1 kc x)

vvR x y = isEmpty (set1 one x) &> (x =:= y)
vvS x y = vvR x y &> (y =:= 1)
vv x y = vvR x y &> isEmpty (set1 oddGate y)
bothRead x y = gA x &> (gB y &> (x =:= y))
oneRead x y = gA x &> ((x =:= y) &> (y == 6 || y == 4))
neitherRead x y = (x =:= y) &> (gA x &> (gB y &> True))
insideRead x y = gA x &> (gB y &>
    (notEmpty (set2 (\a b -> a =:= b) x y) &> (x == 4)))
outsideRead x y = gA x &> ((x =:= y) &> sortValues (set1 kb y))
local a = (a =:= b) &> kc b where b free
localB a = (b =:= a) &> kc b where b free
p7 x = gA x &> sortValues (set1 local x)
p7b x = gA x &> sortValues (set1 localB x)
p8 x y z = bothRead x y &> ((y =:= z) &> (gC z &> True))
p8b x y z w = p8 x y z &> (z =:= w)
p8c x y z w = (w =:= z) &> ((y =:= w) &> (bothRead x y &> (gC z &> True)))
p9d x y = bothRead x y &> case y of { 4 -> True; _ -> False }
p11 x y = let eq = x =:= y in (gA x &> eq) ? (gB y &> eq)
p13 x y = gA x &> ((x =:<= y) &> gB y)
p14 x y = bothRead x y &> (y =:= x)
concurrent x y = gA x & (x =:= y) & gB y & gC x
concurrentL x y z = gA x & (x =:= y) & gB y & (y =:= z) & gC z
concurrentR x y z = gC z & (y =:= z) & gB y & (x =:= y) & gA x

local1 a = bothRead x y &> (y =:= a) where x,y free
local2 a = neitherRead x y &> (y =:= a) where x,y free
local3 a = (y =:= a) &> bothRead x y where x,y free
local4 a = (a =:= x) &> bothRead x y where x,y free
o1 n = notEmpty (set1 local1 n)
o2 n = notEmpty (set1 local2 n)
o3 n = notEmpty (set1 local3 n)
o4 n = notEmpty (set1 local4 n)
