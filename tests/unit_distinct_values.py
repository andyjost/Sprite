'''The distinct values of a set function, independent of multiplicities.'''
import cytest # from ./lib; must be first
import curry
from curry.backends.cxx import curryrtbindings as rt


class TestDistinctValues(cytest.TestCase):
  def test_issue522(self):
    # The choice can escape the inner set before the failing field is
    # demanded. In a3 the first alternative can already have forced it.
    m = curry.compile('''
import Control.SetFunctions
data P = Pair Bool Bool
bad :: Bool
bad = head []
coin :: Bool
coin = True ? False
a1, b1, a3 :: [Bool]
a1 = distinctValues (set0 (isEmpty (set1 (\\z -> Pair z bad) coin)))
b1 = distinctValues (set0 (isEmpty (set1 (\\z -> Pair bad z) coin)))
a3 = distinctValues (set0 (isEmpty (set1 shared coin)))
 where shared z = let t = bad in Pair t True ? Pair z t
''')
    for name in ('a1', 'b1', 'a3'):
      with self.subTest(name=name):
        self.assertEqual(curry.eval(m[name]).one(), [True])

  def test_empty_and_repeated(self):
    m = curry.compile('''
import Control.SetFunctions
empty :: [Int]
empty = distinctValues (set0 failed)
mixed :: [Int]
mixed = distinctValues (set0 (3 ? 1 ? 2 ? 1 ? 3))
''')
    self.assertEqual(curry.eval(m.empty).one(), [])
    self.assertEqual(curry.eval(m.mixed).one(), [1, 2, 3])

  def test_preorder(self):
    # Distinct records can tie. Do not assume which record represents a key.
    m = curry.compile('''
import Control.SetFunctions
keys :: [Int]
keys = map fst (distinctValuesBy (\\x y -> fst x >= fst y)
                 (set0 ((1,True) ? (2,False) ? (1,False))))
''')
    self.assertEqual(curry.eval(m.keys).one(), [2, 1])

  def test_ordering_requires_an_instance_not_groundness(self):
    m = curry.compile('''
import Control.SetFunctions
data Box = Box Int
boxes :: Values Box
boxes = set0 (Box x) where x free
single :: [Int]
single = distinctValues (set0 x) where x free
pair :: [Int]
pair = distinctValues (set0 (x ? 1)) where x free
''')
    sf = curry.import_('Control.SetFunctions')
    with self.assertRaisesRegex(curry.CurryTypeError, 'no instance for Ord .*Box'):
      sf.distinctValues(m.boxes)
    x, = curry.eval(m.single).one()
    self.assertIsInstance(x, curry.Var)
    with self.assertRaises(curry.SuspensionError):
      curry.eval(m.pair).one()

  def test_comparisons(self):
    comparisons = 0
    def leq(x, y):
      nonlocal comparisons
      comparisons += 1
      return x <= y
    rt.register_primitive('CountDistinct.leq', 2, leq)
    m = curry.compile('''
import Control.SetFunctions
leq :: Int -> Int -> Bool
leq external
data Key = Key Int deriving Eq
instance Ord Key where
  Key x <= Key y = leq x y

pick :: Int -> Int
pick n = if n == 1 then 1 else n ? pick (n-1)
sample :: Bool -> Int -> Values Int
sample same n = if same then mapValues (const 1) vs else vs
 where vs = set1 pick n

ordered :: Bool -> Int -> [Int]
ordered same n = map (\\(Key x) -> x) (distinctValues (mapValues Key (sample same n)))
by :: Bool -> Int -> [Int]
by same n = distinctValuesBy leq (sample same n)
sortedOnly :: Bool -> Int -> [Int]
sortedOnly same n = sortValuesBy leq (sample same n)
''', name='CountDistinct')
    for name, sizes in [('ordered', (50000, 100000)), ('by', (512, 1024))]:
      for same in (False, True):
        for n in sizes:
          with self.subTest(goal=name, same=same, n=n):
            comparisons = 0
            result = curry.eval(m[name](same, n)).one()
            self.assertEqual(result, [1] if same else list(range(1, n + 1)))
            # At most n comparisons per merge level, then one per remaining cell.
            self.assertGreaterEqual(comparisons, n - 1)
            self.assertLessEqual(comparisons, n * (n - 1).bit_length() + n - 1)
            if name == 'by':
              total = comparisons
              comparisons = 0
              self.assertEqual(len(curry.eval(m.sortedOnly(same, n)).one()), n)
              self.assertEqual(total - comparisons, n - 1)
