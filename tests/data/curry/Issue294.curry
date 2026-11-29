module Issue294 where

pulse :: Int -> Int
pulse external

spin :: Int -> Int
spin n = if n < 3 then spin (pulse n) else 0

goal :: Int
goal = spin 0 ? 42

work :: Int -> Int
work n = if n == 0 then 0 else work (n - 1)

empty :: Int -> Int
empty n = if work n == 0 then failed else 1

bad :: Int -> Int
bad n = if work n == 0 then error "inner evaluation" else 1

interrupt :: Int -> Int
interrupt external

unwind :: Int -> Int
unwind n = interrupt (work n)
