module SharedChoiceCost where

data Tree = Tip Int | Fork [Tree]

grow :: Int -> Int -> Int -> Tree
grow d r x = if d == 0 then Tip x
             else Fork (take r (repeat (grow (d-1) r x)))

tree :: Int -> Int -> Tree
tree d r = grow d r (1 ? 2)

pick :: Int -> Int
pick n = if n == 1 then 1 else pick (n-1) ? n

use :: Int -> [Int] -> Int
use k xs = iterate (\x -> x+x) (head xs) !! k

doubles :: Int -> Int -> Int
doubles k n = use k [pick n]
