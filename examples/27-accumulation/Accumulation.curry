module Accumulation where

data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula

render :: Formula -> String
render T = "T"
render F = "F"
render (Not p) = "!" ++ render p
render (And p q) = "(" ++ render p ++ " & " ++ render q ++ ")"
render (Or p q) = "(" ++ render p ++ " | " ++ render q ++ ")"

renderAcc :: Formula -> String
renderAcc p = renderOnto p []

-- renderOnto p rest writes p in front of the remaining text.
renderOnto :: Formula -> String -> String
renderOnto T rest = 'T':rest
renderOnto F rest = 'F':rest
renderOnto (Not p) rest = '!':renderOnto p rest
renderOnto (And p q) rest = '(':renderOnto p (' ':'&':' ':renderOnto q (')':rest))
renderOnto (Or p q) rest = '(':renderOnto p (' ':'|':' ':renderOnto q (')':rest))

-- The same functional pattern parses with either renderer.
parse :: String -> Formula
parse (render p) = p

parseAcc :: String -> Formula
parseAcc (renderAcc p) = p
