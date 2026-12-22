"""Lazy bindings preserve call-time choice and strict repeated variables."""
import cytest # from ./lib; must be first
import unittest
from unit_lazy_binding_sharing import install_tests


SOURCE = '''{-# LANGUAGE FunctionalPatterns #-}
import Control.SetFunctions
strictSharedFailure = let b = x =:= y; z = (failed :: Bool) in
  (b &> True) ? ((x =:<= z) &> ((y =:<= z) &> (b &> True))) where x,y free
'''

EXPECTED = {'strictSharedFailure': ['True']}

# strictSharedFailure: #457; observed today: True twice.
FAILURES = ['strictSharedFailure']


class TestLazyBinding457(cytest.TestCase):
  pass


install_tests(TestLazyBinding457, SOURCE, EXPECTED, FAILURES)


if __name__ == '__main__':
  unittest.main()
