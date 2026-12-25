#!/usr/bin/env python3
"""Extract the carried source branches into a deterministic work-count harness.

Run from the built source's Stack environment; no source is modified.
Counts cover the list arm's accumulated predicate inputs, not substitution
chains or real predicate deduplication. Float conversion is checked by values
in check-patches.py; this harness does not model Haskell's read.
"""
import argparse
import os
from pathlib import Path
import subprocess

HARNESS = r'''
import Control.Monad (forM_, unless)
import Control.Monad.State.Strict
import Data.List (nub)
data Expr = List () Int [Expr] | Element Int deriving Show
freshTypeVar :: State (Int, Int) Int
freshTypeVar = return (0 :: Int)
listType, predType :: Int -> Int
listType = id
predType = id
pPrintPrec :: Int -> Expr -> String
pPrintPrec _ _ = "list"
getTypeSubst :: State (Int, Int) ()
getTypeSubst = return ()
subst :: () -> [Int] -> [Int]
subst _ = map (const 0)
tcArg :: () -> String -> String -> [Int] -> Int -> Expr
      -> State (Int, Int) ([Int], Expr)
tcArg _ _ _ prefix _ e@(Element n) = do
  modify (\(calls, volume) -> (calls+1, volume+length prefix))
  return (nub (prefix ++ [n]), e)
tcArg _ _ _ _ _ _ = error "unexpected nested expression"
tcExpr :: Expr -> State (Int, Int) ([Int], Int, Expr)
__LIST_ARM__
tcExpr _ = error "unexpected element"

main :: IO ()
main = do
  putStrLn "SCOPE: tcArg calls and accumulated predicate inputs; substitution is mocked."
  putStrLn "NOT MEASURED: float conversion, substitution chains, shared types or real predicate deduplication."
  forM_ [256,512] check

check :: Int -> IO ()
check n = do
  let ((predicates, _, _), (calls, volume)) =
        runState (tcExpr (List () 0 (map Element [1..n]))) (0,0)
  unless (calls == n && volume == 0 && predicates == [0]) $
    error (show (n, calls, volume, predicates))
  putStrLn ("PASS: n=" ++ show n ++ " elements=" ++ show calls ++
            " accumulated-predicate-inputs=0")
'''


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('--source', required=True, type=Path)
  parser.add_argument('--output', required=True, type=Path)
  args = parser.parse_args()
  source = args.source.resolve()
  text = (source / 'src/Curry/Frontend/Checks/TypeCheck.hs').read_text()
  start = text.index('tcExpr e@(List spi _ es) = do')
  end = text.index('tcExpr (ListCompr', start)
  harness = args.output.resolve()
  harness.parent.mkdir(parents=True, exist_ok=True)
  harness.write_text(HARNESS.replace('__LIST_ARM__', text[start:end]))
  subprocess.run(['stack', *(['--skip-msys'] if os.name == 'nt' else []), '--system-ghc', '--no-install-ghc', 'exec', '--',
                  'runghc', '-isrc', str(harness)], cwd=source, check=True, timeout=300)


if __name__ == '__main__':
  main()
