module Apply298 where

applyTo :: (a -> b) -> a -> b
applyTo f x = f x

identity :: a -> a
identity x = x
