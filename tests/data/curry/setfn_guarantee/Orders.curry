{-# OPTIONS_FRONTEND -Wno-incomplete-patterns #-}
module Orders where

import Control.SetFunctions
import Data.List (nub)
import Data.Maybe (fromJust)

bad :: Bool
bad = head []
badInt :: Int
badInt = head []
g True True = True

-- Strong guarantee: the sweep supplies only values, including to the
-- inner calls. An inside failure can remove an alternative, not the set.
matchL x = isEmpty (set1 (\z -> g z bad) x)
matchR x = isEmpty (set1 (\z -> g bad z) x)
-- Generate concrete Int operands even in the free run: (+) waits on
-- an unbound Int, whereas a Boolean can be narrowed to either value.
number :: Bool -> Int
number False = 0
number True = 1
addL x = isEmpty (set1 (\z -> z + badInt) x)
addR x = isEmpty (set1 (\z -> badInt + z) x)
plusL x = addL (number x)
plusR x = addR (number x)
pairL :: Bool -> Bool
pairL x = isEmpty (set1 (\z -> (z,bad)) x)
pairR :: Bool -> Bool
pairR x = isEmpty (set1 (\z -> (bad,z)) x)
nestL x = sortValues (set1 matchL x)
nestR x = sortValues (set1 matchR x)
keepL x = nub (sortValues (set1 (\z -> g z bad ? not z) x))
keepR x = nub (sortValues (set1 (\z -> g bad z ? not z) x))
bothL x = nub (sortValues (set1 (\z -> z ? g z bad ? not z) x))
bothR x = nub (sortValues (set1 (\z -> z ? g bad z ? not z) x))

-- Outside failure: these pairs need not agree, except for fields.
failedMatchL = matchL failed
failedMatchR = matchR failed
failedPlusL = addL failed
failedPlusR = addR failed
failedPairL = pairL failed
failedPairR = pairR failed

-- Only the outer argument has a value. The failure of reject belongs
-- to the outer body and is an argument of the inner set function.
reject True = failed
reject False = False
outerL = sortValues (set1 (\x -> matchL (reject x)) True)
outerR = sortValues (set1 (\x -> matchR (reject x)) True)

h :: Bool -> Bool -> Bool
h a b = a ? b
g2 a = sortValues (set2 h a failed)
level = sortValues (set1 g2 failed)

-- Examples in the User guide. Keep the choice with the set it produced.
coinSets = let x = True ? False in (x, set1 not x)
bodyFailure = isEmpty (set1 (\_ -> bad) True)
bothOutside = isEmpty (set1 (\a -> not a ? id a) failed)
failedFunction = isEmpty (set1 (failed :: Bool -> Bool) True)
failedEntry = isEmpty (set1 (fromJust (lookup k t)) x)
  where
    k = True
    t = [(k, failed :: Bool -> Bool)]
    x = True
ignored = isEmpty (set1 (const True) bad)
force = isEmpty (set1 (const True) $! bad)
shallow = isEmpty (set1 (const True) $! [bad])
deep = isEmpty (set1 (const True) $!! [bad])

-- The function argument is a value, but its stored argument fails.
heldL = isEmpty (set1 (\f -> g (f True) bad) (const bad))
heldR = isEmpty (set1 (\f -> g bad (f True)) (const bad))
