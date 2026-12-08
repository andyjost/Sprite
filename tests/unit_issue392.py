'''Issue #392: constructor classes remain usable as keys after reset.'''
import cytest # from ./lib; must be first
import curry


class TestKeptConstructorClass(cytest.TestCase):
  def test_hash_and_containers(self):
    constructor = curry.compile('data Box = Box Int\n', name='HashGap').Box
    old_hash = hash(constructor)
    members = {constructor}
    index = {constructor: 'held'}
    curry.reset()
    self.assertEqual(hash(constructor), old_hash)
    self.assertIn(constructor, members)
    self.assertEqual(index.pop(constructor), 'held')
    members.remove(constructor)
    self.assertFalse(members)
    self.assertFalse(index)

  def test_comparison(self):
    source = 'data Box = Box Int\n'
    constructor = curry.compile(source, name='EqualityGap').Box
    term = curry.term(constructor)
    self.assertEqual(constructor, term)
    self.assertEqual(hash(constructor), hash(term))
    curry.reset()
    self.assertEqual(constructor, constructor)
    self.assertEqual(constructor, term)
    self.assertEqual(term, constructor)
    self.assertNotEqual(constructor, object())
    fresh = curry.compile(source, name='EqualityGap').Box
    self.assertNotEqual(constructor, fresh)
    self.assertNotEqual(fresh, constructor)
    self.assertNotEqual(constructor, curry.term(fresh))
    self.assertEqual(hash(constructor), hash(term))
    with self.assertRaises(curry.StaleError):
      curry.term(constructor)

  def test_first_hash_after_reset(self):
    constructor = curry.compile('data Box = Box Int\n', name='UnhashedGap').Box
    term = curry.term(constructor)
    curry.reset()
    self.assertEqual(hash(constructor), hash(term))
