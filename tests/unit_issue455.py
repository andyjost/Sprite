"""Lazy bindings preserve call-time choice and strict repeated variables."""
import cytest # from ./lib; must be first
import unittest
from unit_lazy_binding_sharing import install_tests


SOURCE = '''{-# LANGUAGE FunctionalPatterns #-}
import Control.SetFunctions
normalSharedStructure = let r = id $!! Just x in
  ((x =:<= False) &> (r,r)) ? ((x =:<= True) &> (r,r)) where x free
'''

EXPECTED = {'normalSharedStructure': ['(Just False, Just False)', '(Just True, Just True)']}

# normalSharedStructure: #455; observed today: (Just False, Just False) twice.
FAILURES = ['normalSharedStructure']


class TestLazyBinding455(cytest.TestCase):
  pass


install_tests(TestLazyBinding455, SOURCE, EXPECTED, FAILURES)


if __name__ == '__main__':
  unittest.main()
