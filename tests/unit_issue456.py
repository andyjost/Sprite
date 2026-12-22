"""Lazy bindings preserve call-time choice and strict repeated variables."""
import cytest # from ./lib; must be first
import unittest
from unit_lazy_binding_sharing import install_tests


SOURCE = '''{-# LANGUAGE FunctionalPatterns #-}
import Control.SetFunctions
decidedBinding = let b = x =:<= False in
  (b &> True) ? (case not x of {False -> b &> True; True -> failed}) where x free
bindingAgainstBinding = let b = x =:<= False in
  (b &> True) ? ((x =:<= True) &> (b &> True)) where x free
'''

EXPECTED = {'decidedBinding': ['True'], 'bindingAgainstBinding': ['True']}

# decidedBinding: #456; observed today: True twice.
FAILURES = ['decidedBinding']


class TestLazyBinding456(cytest.TestCase):
  pass


install_tests(TestLazyBinding456, SOURCE, EXPECTED, FAILURES)


if __name__ == '__main__':
  unittest.main()
