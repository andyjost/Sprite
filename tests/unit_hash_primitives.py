import cytest  # from ./lib; must be first
import curry
from curry import config
from cytest.buildtools import runtime_test_command, runtime_test_environment
import os
from pathlib import Path
import random
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import unittest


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
lazyWords :: Int -> [Int]
lazyWords n = map (+1) [1..n]
batch :: ([Int] -> Int) -> [[Int]] -> Int
batch hash = foldl (flip ((+) . hash)) 0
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

  @cytest.with_flags(interpret='new', jit='off')
  def test_lazy_list_steps(self):
    H, _ = self.modules()
    M = curry.compile(SOURCE)
    counts = []
    for n in (50000, 100000):
      goal = H.xxh3_128Words(M.lazyWords(n))
      evaluation = curry.eval(goal)
      before = curry.stats()['steps']
      start = time.perf_counter()
      result = evaluation.one()
      elapsed = time.perf_counter() - start
      steps = curry.stats()['steps'] - before
      counts.append(steps)
      self.assertEqual(result, curry.eval(
          H.xxh3_128Words(list(range(2, n + 2)))).one())
      print('hashprim lazy map (+1): words=%d steps=%d seconds=%.6f' %
            (n, steps, elapsed))
    self.assertLess(abs(counts[1] - 2 * counts[0]), 100)

  def test_measurements(self):
    # One evaluation per batch of 1,000 distinct lists. Exclude construction
    # and evaluation setup; take three batches after a warm-up batch.
    for jit in ('hot', 'off'):
      curry.reset(interpret='new', jit=jit)
      H, _ = self.modules()
      M = curry.compile(SOURCE)
      for n in (4, 8, 12):
        digest = curry.eval(H.xxh3_128Words(list(range(n)))).one()
        P = curry.import_('Prelude')
        timings = {}
        for name, function in [('native', H.xxh3_128Words),
                               ('arithmetic', M.arithmetic),
                               ('baseline', P.const(digest))]:
          times, steps_seen = [], []
          for repeat in range(4):
            goal = M.batch(function, [list(range(n)) for _ in range(1000)])
            evaluation = curry.eval(goal)
            before = curry.stats()['steps']
            start = time.perf_counter()
            result = evaluation.one()
            elapsed = time.perf_counter() - start
            steps = curry.stats()['steps'] - before
            if name != 'arithmetic':
              self.assertEqual(result, 1000 * digest)
            if repeat:
              times.append(elapsed)
              steps_seen.append(steps)
          self.assertEqual(len(set(steps_seen)), 1)
          timings[name] = statistics.median(times)
          print('hashprim batch interpret=new jit=%s words=%d method=%s '
                'calls=1000 steps=%d median_ms=%.3f' %
                (jit, n, name, steps_seen[0], timings[name] * 1000))
        print('hashprim paired jit=%s words=%d incremental_ns=%.1f' %
              (jit, n, (timings['native'] - timings['baseline']) * 1e6))
      goal = H.xxh3_128Words(list(range(12)))
      before = curry.stats()['steps']
      self.assertEqual(curry.eval(goal).one(), VECTORS[-2][1])
      steps = curry.stats()['steps'] - before
      self.assertEqual(steps, 4)
      print('hashprim 12 ground words: %d rewrite step; constructor demands '
            'perform no rewrites' % steps)

  @unittest.skipIf(config.cxx_tool() is None, 'needs a C++ compiler')
  def test_native_work_counts(self):
    # Compile the actual private implementation with test-only call counters.
    # No instrumentation or diagnostic API is added to the shipped runtime.
    root = Path(__file__).resolve().parent.parent
    from curry.backends.cxx import toolchain
    with tempfile.TemporaryDirectory(prefix='sprite-hash-cost-') as tmp:
      source = Path(tmp) / 'hash_cost.cpp'
      source.write_text(COST_PROBE, encoding='ascii')
      exe = str(Path(tmp) / 'hash_cost')
      libdir = config.installed_path('lib')
      includes = [str(root / 'src'), str(root / 'extern' / 'xxhash')]
      command = [config.cxx_tool(), '-std=c++17', '-O2', '-fno-strict-aliasing',
                 *toolchain.gc_flags(), '-I' + config.installed_path('include'),
                 *['-I' + path for path in includes], str(source), '-o', exe,
                 '-L' + libdir, '-lcurryrt', '-Wl,-rpath,' + libdir]
      if os.name == 'nt':
        exe += '.exe'
        command = runtime_test_command(str(source), exe)
        command[1:1] = ['/I' + path for path in includes]
      compiled = subprocess.run(command, capture_output=True, text=True, timeout=120)
      self.assertEqual(compiled.returncode, 0, compiled.stdout + compiled.stderr)
      result = subprocess.run([exe], capture_output=True, text=True, timeout=120,
                              env=runtime_test_environment())
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      print(result.stdout, end='')

  def test_lazy_collection(self):
    code = '''
import cytest, curry
from curry.backends.cxx import curryrtbindings as rt
curry.reset(interpret='all', jit='off')
H = curry.import_('Data.Hash')
P = curry.import_('Prelude')
expected = curry.eval(H.xxh3_128Words([0] * 200)).one()
goal = H.xxh3_128Words(P.map(P.id, P.replicate(200, 0)))
before = rt.gc_collections()
assert curry.eval(goal).one() == expected
assert rt.gc_collections() > before
print('hashprim lazy collection: value preserved across collection safepoints')
'''
    result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                            text=True, timeout=120,
                            env=dict(os.environ, SPRITE_GC_STRESS='1'))
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    print(result.stdout, end='')


COST_PROBE = r'''
#include "curryrt/curryrt.hpp"
#include "curryrt/bigint.hpp"
#include "curryrt/currylib/prelude.hpp"
#include "curryrt/module.hpp"
#include <cstdio>
#include <cstdlib>
#include <stdexcept>
#define XXH_INLINE_ALL
#include "xxhash.h"
using namespace curryrt;

#define CHECK(x) do { if(!(x)) { std::fprintf(stderr, "failed: %s at %d\n", \
    #x, __LINE__); std::exit(1); } } while(0)
static size_t demand_paths, decimal_calls, comparisons, encoded_bytes;
static bool forbid_decimal = false;
static Variable * count_demand(Variable * var)
{
  // Scan::push visits this many entries when hnf demands a function.
  if(var->target->info->tag == T_FUNC)
    demand_paths += var->realpath.size();
  return var;
}
static std::string count_decimal(Node * node)
{
  ++decimal_calls;
  if(forbid_decimal) throw std::runtime_error("unexpected decimal conversion");
  return integer_string(node);
}
static int count_compare(Node * x, Node * y)
{
  ++comparisons;
  return integer_compare(x, y);
}
static XXH_errorcode count_update(XXH3_state_t * state, void const * data, size_t n)
{
  encoded_bytes += n;
  return XXH3_128bits_update(state, data, n);
}
#define hnf(C, V) hnf(C, count_demand(V))
#define integer_string count_decimal
#define integer_compare count_compare
#undef XXH3_128bits_update
#define XXH3_128bits_update count_update
#define register_primitive(name, info) register_primitive("HashCost." name, info)
#include "curryrt/currylib/hash.cpp"
#undef register_primitive
#undef XXH3_128bits_update
#undef integer_compare
#undef integer_string
#undef hnf

static tag_type increment(RuntimeState *, Configuration * C)
{
  Cursor root = C->cursor();
  return root->rewrite(&Int_Info, NodeU{root[0].target}.int_->value + 1);
}
static InfoTable const increment_info {T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
    "increment", "p", increment, nullptr};
extern InfoTable const lazy_info;
static tag_type lazy(RuntimeState *, Configuration * C)
{
  Cursor root = C->cursor();
  auto n = NodeU{root[0].target}.int_->value;
  if(!n) { root->forward_to(nil()); return T_FWD; }
  root->forward_to(Node::create(&Cons_Info,
      Node::create(&increment_info, int_(n)),
      Node::create(&lazy_info, int_(n - 1))));
  return T_FWD;
}
InfoTable const lazy_info {T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
    "lazy", "p", lazy, nullptr};

static Node * power_of_two(size_t exponent)
{
  Node * result = int_(1);
  Node * base = int_(2);
  for(; exponent; exponent >>= 1)
  {
    if(exponent & 1) result = integer_binary('*', result, base);
    if(exponent > 1) base = integer_binary('*', base, base);
  }
  return result;
}

int main()
{
  HeapScope heap;
  GcClamp clamp;
  InterpreterState istate;
  for(size_t n: {0u, 127u, 128u, 129u, 5000u, 10000u})
  {
    Node * goal = Node::create(&hash_info, Node::create(&lazy_info, int_(n)));
    demand_paths = decimal_calls = comparisons = encoded_bytes = 0;
    RuntimeState rts(istate, goal, false, DEFAULT_STACK_LIMIT, 65536);
    Expr result = rts.procD();
    CHECK(result);
    CHECK(demand_paths <= 4 * n);
    CHECK(encoded_bytes == 8 * n);
    CHECK(decimal_calls == 0);
    CHECK(rts.steps_total == 2 * n + 5);
    std::printf("native lazy n=%zu steps=%zu demanded_path_entries=%zu bytes=%zu\n",
        n, rts.steps_total, demand_paths, encoded_bytes);
    // Independent one-shot reference, including either side of the stream
    // buffer boundary and the exact full-buffer case.
    std::vector<unsigned char> bytes;
    for(size_t i = n; i; --i)
      for(unsigned shift = 0; shift < 64; shift += 8)
        bytes.push_back(static_cast<unsigned char>(uint64_t(i + 1) >> shift));
    auto reference = XXH3_128bits(bytes.data(), bytes.size());
    Node * expected = integer_binary('+', box_word(reference.low64),
        integer_binary('*', box_word(reference.high64), power_of_two(64)));
    CHECK(integer_compare(result.arg.node, expected) == 0);
  }
  for(size_t bits: {500000u, 1000000u})
  {
    // Construct in binary through arithmetic, outside the rejection counters;
    // neither the Python boundary nor an error formatter sees decimal digits.
    Node * positive = power_of_two(bits - 1);
    Node * negative = integer_binary('*', positive, int_(-1));
    for(Node * value: {positive, negative})
      for(bool hash: {true, false})
      {
        Node * arg = hash ? cons(int_(0), cons(value, nil())) : value;
        Node * goal = Node::create(hash ? &hash_info : &from_bits_info, arg);
        decimal_calls = comparisons = 0;
        forbid_decimal = true;
        RuntimeState rts(istate, goal, false, DEFAULT_STACK_LIMIT, 65536);
        bool rejected = false;
        try { rts.procD(); }
        catch(EvaluationError const & error)
        {
          std::string message = error.what();
          CHECK(message.find(hash ? "index 1" : "bitsToFloat") != std::string::npos);
          CHECK(message.find(value == positive ? "positive" : "negative")
                != std::string::npos);
          CHECK(message.size() < 200);
          rejected = true;
        }
        forbid_decimal = false;
        CHECK(rejected);
        CHECK(decimal_calls == 0);
        CHECK(comparisons == (value == positive ? 3u : 2u));
        std::printf("reject bits=%zu sign=%s primitive=%s comparisons=%zu decimal_calls=%zu\n",
            bits, value == positive ? "+" : "-", hash ? "hash" : "float",
            comparisons, decimal_calls);
      }
  }
}
'''
