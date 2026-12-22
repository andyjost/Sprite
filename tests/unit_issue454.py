"""Lazy bindings preserve call-time choice and strict repeated variables."""
import cytest # from ./lib; must be first
import unittest
from unit_lazy_binding_sharing import install_tests


SOURCE = '''{-# LANGUAGE FunctionalPatterns #-}
import Control.SetFunctions
idpair :: a -> (a,a)
idpair x = (x,x)
f :: (Bool,Bool) -> Bool
f (idpair _) = True
g :: (Bool,Bool) -> Bool
g (idpair x) = x
differ = f (True,False)
freeFailed = f (y, failed) where y free
differNamed = g (True,False)
freeFailedNamed = g (y, failed) where y free
same = f (True,True)
freeFalse = f (y,False) where y free
unusedFailure = (x =:<= (failed :: Bool)) &> True where x free
primitiveRepeated = ((x,x) =:<= (y,(failed :: Bool))) &> True where x,y free
'''

# Definition 3 requires strict equality at repeated positions. PAKCS also
# accepts differ and freeFailed; the semantic expectation remains no value.
EXPECTED = {'differ': [],
 'freeFailed': [],
 'differNamed': [],
 'freeFailedNamed': [],
 'same': ['True'],
 'freeFalse': ['True'],
 'unusedFailure': ['True'],
 'primitiveRepeated': []}

# freeFailed: #454; observed today: True.
FAILURES = ['freeFailed']


class TestLazyBinding454(cytest.TestCase):
  pass


install_tests(TestLazyBinding454, SOURCE, EXPECTED, FAILURES)


if __name__ == '__main__':
  unittest.main()
