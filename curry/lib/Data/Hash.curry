--- Sprite's experimental hash of a list of 64-bit words.
module Data.Hash (xxh3_128Words, wordHashScheme) where

--- Each integer must be in [-2^63, 2^64-1] and contributes its low 64 bits
--- as eight bytes, least significant first.
--- The bytes are concatenated in list order without prefix or padding.
--- Unseeded XXH3_128bits hashes those bytes, including the empty byte string.
--- The result is the nonnegative Int high64 * 2^64 + low64.
---
--- Integers congruent modulo 2^64 give the same bytes, for example -1 and
--- 2^64-1; a caller mixing signed labels and unsigned words must distinguish
--- them by position or tag. An out-of-range element raises EvaluationError
--- naming this primitive and its zero-based index. The list spine and every
--- element are demanded: choices remain correlated, failure has no result,
--- and a free element or tail suspends. An infinite list does not yield a hash.
---
--- This scheme is experimental. Results are reproducible under one
--- wordHashScheme; its name changes when results change. There is no promise
--- across releases yet.
xxh3_128Words :: [Int] -> Int
xxh3_128Words external

--- Identifies the draft byte, range and result contract.
wordHashScheme :: String
wordHashScheme = "sprite-words-xxh3-128-draft1"
