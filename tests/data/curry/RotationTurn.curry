-- Deep and shallow turns for the time-rotation scheduler (#290).
module RotationTurn where
import Control.SetFunctions

-- The test registers a primitive that sleeps briefly before returning.
-- The sleep need not span a tick; ticker scheduling is independent.
pulse :: Int -> Int
pulse external

slow :: Int -> Int
slow n = if n == 0 then 0 else slow (pulse n)

pad :: Int -> Int -> Int
pad n x = if n == 0 then x else 1 + pad (n - 1) x

paced :: Int -> Int
paced depth = pad depth (slow 128) ? pad depth (slow 129)

deepen :: Int -> Int
deepen n = 1 + deepen (n + 1)

fairDeep :: Int
fairDeep = deepen 0 ? 42

inner :: Int -> Int
inner n = pad n 1 ? pad n 2

nested :: Int -> [Int]
nested n = sortValues (set1 inner n) ? [99]

-- Decide the twelve alternatives before constructing their separate lists.
oneOf :: [a] -> a
oneOf (x:xs) = x ? oneOf xs

body :: Int -> Int -> Int
body n a = let w = [a .. a + n]
           in if length w > 0 && length w < 0 then a else failed

retain :: Int -> Int
retain n = body n $! oneOf [1 .. 12]

innerLive :: Int -> Int
innerLive n = deepen n ? n

nestedLive :: Int -> Bool
nestedLive n = notEmpty (set1 innerLive n) ? False
