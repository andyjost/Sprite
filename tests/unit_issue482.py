'''Issue #482: hash and equality fold shared terms in distinct-node work.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.objects import terms


SOURCE = 'data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula'


def fold_work(operation):
  # Count actual record visits, including the exact comparison after hashing.
  fold = terms._ConstructorKey._fold
  visits = 0
  def counted(key, intern):
    def visit(record):
      nonlocal visits
      visits += 1
      return intern(record)
    return fold(key, visit)
  with patch.object(terms._ConstructorKey, '_fold', counted):
    result = operation()
  return result, visits


class TestIssue482(cytest.TestCase):
  def test_default(self):
    self.check_shared_terms()

  def test_interpreted(self):
    curry.reset(interpret='all', jit='off')
    self.check_shared_terms()

  def check_shared_terms(self):
    m = curry.compile(SOURCE, name='Sharing482')
    p = curry.import_('Prelude')
    x = curry.free('x', type='Sharing482.Formula')
    def tower(value, depth):
      for _ in range(depth):
        value = m.And(value, value)
      return value

    for name, leaf in (('id T', lambda: p.id(m.T)), ('variable', lambda: x),
                       ('choice', lambda: curry.choice(m.T, m.F))):
      with self.subTest(leaf=name):
        counts = []
        for depth in (8, 16):
          a, b = tower(leaf(), depth), tower(leaf(), depth)
          digest, hashing = fold_work(lambda: hash(a))
          equal, comparing = fold_work(lambda: a == b)
          self.assertTrue(equal)
          self.assertEqual(digest, hash(b))
          # At most two records per node (first and repeat). Equality
          # folds each operand once to hash and once to compare exactly.
          nodes = depth + 3  # And nodes plus at most a choice and two leaves
          self.assertLessEqual(hashing, 2 * nodes)
          self.assertLessEqual(comparing, 8 * nodes)
          counts.append((hashing, comparing))
        print(name, '(hash, equality) visits', counts)
        for small, large in zip(*counts):
          self.assertGreater(small, 0)
          self.assertLessEqual(large, 2 * small)

    # Copying the enclosing constructor is invisible; copying the
    # computation or substituting a different free variable is not.
    for leaf in (lambda: p.id(m.T), lambda: curry.choice(m.T, m.F)):
      value = leaf()
      part = m.Not(value)
      shared = m.And(part, part)
      copied = m.And(m.Not(value), m.Not(value))
      self.assertEqual(shared, copied)
      self.assertEqual(hash(shared), hash(copied))
      self.assertNotEqual(shared, m.And(part, m.Not(leaf())))
    self.assertNotEqual(tower(x, 2), tower(curry.free('x', type='Sharing482.Formula'), 2))


if __name__ == '__main__':
  unittest.main()
