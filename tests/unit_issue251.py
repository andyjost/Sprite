"""Lazy bindings preserve call-time choice and strict repeated variables."""
import cytest # from ./lib; must be first
import unittest
from unit_lazy_binding_sharing import install_tests


SOURCE = '''{-# LANGUAGE FunctionalPatterns #-}
import Control.SetFunctions
pick :: Int -> Int
pick n = if n == 1 then 0 ? 1 else failed
sharedIntegerCall = let r = pick x in (x =:<= 1) &> (r,r) where x free
'''

EXPECTED = {'sharedIntegerCall': ['(0, 0)', '(1, 1)']}

# sharedIntegerCall: #251; observed today: (0,0), (0,1), (1,0), (1,1).
FAILURES = ['sharedIntegerCall']


class TestLazyBinding251(cytest.TestCase):
  pass


install_tests(TestLazyBinding251, SOURCE, EXPECTED, FAILURES)


if __name__ == '__main__':
  unittest.main()
