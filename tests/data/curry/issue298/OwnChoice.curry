module OwnChoice where

(?) :: a -> a -> a
x ? _ = x
_ ? y = y

pick :: a -> a -> a
pick x y = x ? y
