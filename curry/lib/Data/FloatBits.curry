--- Sprite's IEEE binary64 bit-copy conversions, preserving NaN payloads.
module Data.FloatBits (floatToBits, bitsToFloat) where

--- Copy a Float's bits to an unsigned word in [0, 2^64-1].
--- In particular, negative zero gives 2^63. Arithmetic or foreign float
--- conversions between the two bit-copy calls need not preserve NaN payloads.
floatToBits :: Float -> Int
floatToBits external

--- Copy a word's bits to a Float; inverse of floatToBits.
--- An Int outside [0, 2^64-1] raises EvaluationError naming this primitive.
bitsToFloat :: Int -> Float
bitsToFloat external
