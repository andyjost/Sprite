import cytest  # from ./lib; must be first
import curry
import random
import struct
import time


MASK = (1 << 64) - 1
VECTORS = [
    ([], 0x99aa06d3014798d86001c324468d497f),
    ([0], 0x2c0a8a99dc147d5445c3b49d035665b2),
    ([1], 0xbdc94bce2eda264dbc08dc21994df8a2),
    ([-1], 0xdc6b20d207425aa58b3249d34c2ef0b0),
    ([MASK], 0xdc6b20d207425aa58b3249d34c2ef0b0),
    ([-(1 << 63)], 0x5e7cddf0bb0f028812de6347328b719b),
    ([1 << 63], 0x5e7cddf0bb0f028812de6347328b719b),
    ([0, 1, -1, MASK], 0xf14e57772ce1f38360de5711dcc443a8),
    (list(range(12)), 0xe45cf10b1af62eebd62534dab1a83fdf),
    ([0x3ff0000000000000, 0x8000000000000000],
     0x779891e2f582f9400e894443f92f1192),
]

SOURCE = '''
import Data.Hash
import Data.FloatBits
three :: Int
three = xxh3_128Words [1,2,3]
coin :: Int
coin = xxh3_128Words [1 ? 2,3]
shared :: Int
shared = xxh3_128Words [x,x] where x = 1 ? 2
spine :: Int
spine = xxh3_128Words ([1] ? [2,3])
failure :: Int
failure = xxh3_128Words [1,Prelude.failed]
failedTail :: Int
failedTail = xxh3_128Words (1:Prelude.failed)
freeWord :: Int
freeWord = xxh3_128Words [x] where x free
freeTail :: Int
freeTail = xxh3_128Words (1:xs) where xs free
floatWords :: Int
floatWords = xxh3_128Words [floatToBits (read "1.0"),
                            floatToBits (bitsToFloat 9223372036854775808)]
arithmetic :: [Int] -> Int
arithmetic = foldl mix 17
  where mix h x = (h * 1000003 + x) `mod` 170141183460469231731687303715884105727
'''


class TestHashPrimitives(cytest.TestCase):
  def modules(self):
    return curry.import_('Data.Hash'), curry.import_('Data.FloatBits')

  def check_contract(self):
    H, F = self.modules()
    M = curry.compile(SOURCE)
    digest = lambda words: curry.eval(H.xxh3_128Words(words)).one()
    self.assertEqual(curry.eval(H.wordHashScheme).one(),
                     'sprite-words-xxh3-128-draft1')
    for words, expected in VECTORS:
      with self.subTest(words=words):
        self.assertEqual(digest(words), expected)
        text = '[' + ','.join('(%d)' % n if n < 0 else str(n)
                              for n in words) + ']'
        self.assertEqual(curry.eval(curry.parse(
            'xxh3_128Words ' + text, imports=[H])).one(), expected)
    for value in (1 << 64, -(1 << 63) - 1):
      with self.assertRaisesRegex(curry.EvaluationError,
          r'Data\.Hash\.xxh3_128Words.*index 1'):
        digest([0, value])
    self.assertEqual(digest([1, 2, 3]), curry.eval(M.three).one())
    self.assertEqual(curry.eval(M.floatWords).one(), VECTORS[-1][1])
    self.assertCountEqual(curry.eval(M.coin), [digest([1, 3]), digest([2, 3])])
    self.assertCountEqual(curry.eval(M.shared), [digest([1, 1]), digest([2, 2])])
    self.assertCountEqual(curry.eval(M.spine), [digest([1]), digest([2, 3])])
    x = curry.choice(1, 2)
    self.assertCountEqual(curry.eval(H.xxh3_128Words([x, 3])),
                          [digest([1, 3]), digest([2, 3])])
    x = curry.choice(1, 2)
    self.assertCountEqual(curry.eval(H.xxh3_128Words([x, x])),
                          [digest([1, 1]), digest([2, 2])])
    self.assertCountEqual(curry.eval(H.xxh3_128Words(
        curry.choice([1], [2, 3]))), [digest([1]), digest([2, 3])])
    P = curry.import_('Prelude')
    for goal in (M.failure, M.failedTail,
                 H.xxh3_128Words([1, P.failed]),
                 H.xxh3_128Words(P[':'](1, P.failed))):
      self.assertEqual(list(curry.eval(goal)), [])
    for goal in (M.freeWord, M.freeTail,
                 H.xxh3_128Words([curry.free(type='Int')]),
                 H.xxh3_128Words(P[':'](1, curry.free(type='[Int]')))):
      with self.assertRaises(curry.SuspensionError):
        curry.eval(goal).one()
    with self.assertRaises(curry.CurryTypeError):
      H.xxh3_128Words([1.0])

    # Build Float values from bits: the front end misreads some literals (#475).
    bits_cases = [0, 1 << 63, 0x3ff0000000000000, 0x7ff0000000000000,
                  0xfff0000000000000, 1, 0x7fefffffffffffff,
                  0x7ff8000000000042, 0xfff8000000000042, 0x7ff0000000000001,
                  MASK]
    for bits in bits_cases:
      with self.subTest(bits=hex(bits)):
        value = struct.unpack('>d', bits.to_bytes(8, 'big'))[0]
        self.assertEqual(curry.eval(F.floatToBits(value)).one(), bits)
        self.assertEqual(curry.eval(F.floatToBits(F.bitsToFloat(bits))).one(), bits)
        result = curry.eval(F.bitsToFloat(bits)).one()
        self.assertEqual(int.from_bytes(struct.pack('>d', result), 'big'), bits)
    for value in (-1, 1 << 64):
      with self.assertRaisesRegex(curry.EvaluationError, r'Data\.FloatBits\.bitsToFloat'):
        curry.eval(F.bitsToFloat(value)).one()

  @cytest.with_flags(interpret='off', jit='off')
  def test_compiled(self):
    self.check_contract()

  @cytest.with_flags(interpret='all', jit='off')
  def test_interpreted(self):
    self.check_contract()

  def test_random_reference(self):
    try:
      import xxhash
    except ImportError:
      self.skipTest('optional Python xxhash is not installed')
    H, _ = self.modules()
    rng = random.Random(473)
    for _ in range(200):
      words = [rng.randrange(-(1 << 63), 1 << 64)
               for _ in range(rng.randrange(100))]
      data = b''.join((word & MASK).to_bytes(8, 'little') for word in words)
      self.assertEqual(curry.eval(H.xxh3_128Words(words)).one(),
                       xxhash.xxh3_128(data).intdigest())

  def test_measurements(self):
    # Same arithmetic model and 1,000 separately built goals as the memo.
    # Times are observations, never assertions. Construction is timed separately.
    for jit in ('hot', 'off'):
      curry.reset(interpret='new', jit=jit)
      H, _ = self.modules()
      M = curry.compile(SOURCE)
      for n in (4, 8, 12):
        words = list(range(n))
        for name, function in [('native', H.xxh3_128Words),
                               ('arithmetic', M.arithmetic)]:
          start = time.perf_counter()
          goals = [function(words) for _ in range(1000)]
          construction = time.perf_counter() - start
          before = curry.stats()['steps']
          start = time.perf_counter()
          results = [curry.eval(goal).one() for goal in goals]
          elapsed = time.perf_counter() - start
          steps = curry.stats()['steps'] - before
          self.assertEqual(len(set(results)), 1)
          if name == 'native' and n == 12:
            self.assertEqual(results[0], VECTORS[-2][1])
          print('hashprim interpret=new jit=%s words=%d method=%s calls=1000 '
                'steps=%d eval_ms=%.3f build_ms=%.3f' %
                (jit, n, name, steps, elapsed * 1000, construction * 1000))
      goal = H.xxh3_128Words(list(range(12)))
      before = curry.stats()['steps']
      self.assertEqual(curry.eval(goal).one(), VECTORS[-2][1])
      steps = curry.stats()['steps'] - before
      self.assertEqual(steps, 1)
      print('hashprim 12 ground words: %d rewrite step; constructor demands '
            'perform no rewrites' % steps)
