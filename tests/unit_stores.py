'''Persistent configuration stores: isolation, semantics and bounded work.'''
import cytest # from ./lib; must be first
import curry
from curry import config
from cytest.buildtools import runtime_test_command, runtime_test_environment
import json, os, subprocess, tempfile, unittest


PROGRAM = '''
import Control.SetFunctions
f :: Int -> Bool
f n = if n == 0 then True else (x =:= y) &> ((y =:= True) &> f (n-1))
  where x,y free
g :: Int -> Bool
g n = if n == 0 then True else (x =:<= True) &> ((True ? failed) &> g (n-1))
  where x free
pick :: Int -> Int
pick n = if n == 0 then 0 else pick (n-1) ? failed
escape :: Int -> Bool
escape n = notEmpty (set1 id (pick n))
forked :: Int -> Bool
forked 0 = ((z =:<= True) &> z) ? ((z =:<= False) &> z) where z free
forked n | n > 0 = (x =:= y) &> ((y =:= True) &> ((b =:<= True) &> forked (n-1)))
  where x,y,b free
inside :: Bool -> Bool
inside b = (x =:<= b) &> x where x free
outside :: [Bool]
outside = (x =:<= (True ? False)) &> sortValues (set1 inside x) where x free
'''

NATIVE = r'''
#include "curryrt/densemap.hpp"
#include "curryrt/unionfind.hpp"
#include <cstdio>
#include <cstdlib>
#include <random>
#include <unordered_map>
#include <vector>
using namespace curryrt;
#define CHECK(x) do { if(!(x)) { std::fprintf(stderr, "line %d\n", __LINE__); std::abort(); } } while(0)

// Independent model of the former representative policy, including replay
// and unsigned overflow. This is deliberately not union by rank.
struct Model
{
  struct Item { xid_type parent; size_t weight; };
  std::unordered_map<xid_type, Item> data;
  xid_type root(xid_type i) const
  {
    auto p = data.find(i);
    while(p != data.end() && p->second.parent != i)
      { i = p->second.parent; p = data.find(i); }
    return i;
  }
  void unite(xid_type p, xid_type q)
  {
    auto i = root(p), j = root(q);
    auto & a = data.try_emplace(i, Item{i,1}).first->second;
    auto & b = data.try_emplace(j, Item{j,1}).first->second;
    if(a.weight < b.weight) { a.parent = j; b.weight += a.weight; }
    else { b.parent = i; a.weight += b.weight; }
  }
};

void run(size_t n)
{
  DenseMap<xid_type> map;
  for(size_t i=0; i<n; ++i) map[i] = i;
  auto before = store_counters;
  auto left = map, right = map;
  CHECK(store_counters.copied_blocks == before.copied_blocks);
  for(size_t i=0; i<n; ++i)
  {
    left[i] = n+i;
    CHECK(right.at(i) == i && map.at(i) == i);
    right.erase(i);
  }
  CHECK(right.empty() && right.begin() == right.end());
  before = store_counters;
  size_t next = 0;
  for(auto const & pair: left) CHECK(pair.first == next && pair.second == n+next++);
  CHECK(next == n);
  size_t const iterated = store_counters.iterated_blocks - before.iterated_blocks;
  CHECK(iterated <= n && iterated >= n/16);
  // Every update is made with a live sibling: the worst COW path, rather
  // than a stream that becomes unique after its first write.
  size_t const copies = store_counters.copied_blocks;
  for(size_t i=0; i<n; ++i)
  {
    auto sibling = map;
    map[i] = n+i;
    CHECK(sibling.at(i) == i);
  }
  size_t const copied = store_counters.copied_blocks - copies;
  CHECK(copied <= n * 4 && copied >= n);
  // Highest ids, missing keys, gaps, erase, and iterator leaf transitions.
  map[NOXID] = 11;
  map[NOXID-16] = 12;
  CHECK(map.at(NOXID) == 11 && !map.count(NOXID-1));
  auto sparse = map;
  for(size_t i=0; i<n; ++i) sparse.erase(i);
  CHECK(sparse.size() == 2);
  auto p = sparse.begin(); CHECK(p->first == NOXID-16);
  ++p; CHECK(p->first == NOXID); ++p; CHECK(p == sparse.end());
  sparse.erase(NOXID); sparse.erase(NOXID-16);
  CHECK(sparse.empty() && sparse.begin() == sparse.end());
  // A moving collector relocates one logical value in all sharers.
  DenseMap<xid_type> reloc; reloc[1] = 10;
  auto shared = reloc;
  for(auto & entry: reloc.gc_entries()) entry.second = 20;
  CHECK(shared.at(1) == 20);
  before = store_counters;
  {
    DenseMap<xid_type> owned;
    for(size_t i=0; i<n; ++i) owned[i] = i;
    auto copy = owned;
    for(size_t i=0; i<n; ++i) copy[i] = i+1;
  }
  size_t const released = store_counters.released_blocks - before.released_blocks;
  CHECK(released == store_counters.allocated_blocks - before.allocated_blocks);
  CHECK(released <= n);

  // Retain every root: most subtrees are shared even though the roots
  // differ. A memo of map objects or roots alone cannot bound this walk.
  before = store_counters;
  DenseMap<xid_type> versions;
  for(size_t i=0; i<n; ++i) versions[i] = i;
  std::vector<DenseMap<xid_type>> history;
  for(size_t i=0; i<n; ++i)
  {
    history.push_back(versions);
    versions[i] = n+i;
  }
  history.push_back(versions);
  size_t const blocks = store_counters.allocated_blocks - before.allocated_blocks;
  StoreScanMemo memo;
  size_t entries = 0;
  before = store_counters;
  for(auto & version: history)
    CHECK(version.gc_scan(memo, [&](auto & pair)
      { ++entries; ++pair.second; return true; }));
  size_t const scanned = store_counters.iterated_blocks - before.iterated_blocks;
  CHECK(memo.size() == blocks);
  CHECK(scanned <= 16*blocks + history.size());
  CHECK(entries <= 16*blocks);
  for(size_t k=0; k<=n; ++k)
    for(size_t i: {size_t(0), n/2, n-1})
      CHECK(history[k].at(i) == (i < k ? n+i : i)+1);
  // A failed moving scan discards its memo. A fresh invocation must see
  // every leaf again, including a partially visited one.
  StoreScanMemo interrupted;
  size_t attempts = 0;
  CHECK(!versions.gc_scan(interrupted, [&](auto &)
    { return ++attempts != n/2+1; }));
  StoreScanMemo retry;
  size_t retried = 0;
  CHECK(versions.scan(retry, [&](auto const &) { ++retried; return true; }));
  CHECK(retried == n);
  CHECK(versions.scan(retry, [&](auto const &) { CHECK(false); return true; }));

  StoreLog endpoints;
  for(size_t i=0; i<n; ++i) endpoints.push_back(i);
  std::vector<StoreLog> logs;
  before = store_counters;
  for(size_t i=0; i<n; ++i)
  {
    logs.push_back(endpoints);
    endpoints.push_back(n+i);
  }
  logs.push_back(endpoints);
  StoreScanMemo logged;
  std::vector<bool> seen(2*n, false);
  size_t logged_entries = 0;
  for(auto const & log: logs)
    CHECK(log.scan(logged, [&](xid_type id)
      { CHECK(id < 2*n); seen[id] = true; ++logged_entries; return true; }));
  size_t const log_scans = store_counters.iterated_blocks - before.iterated_blocks;
  for(bool value: seen) CHECK(value);
  CHECK(log_scans <= 16*logged.size() + logs.size());
  CHECK(logged_entries <= 16*logged.size());
  std::printf("%zu scan_blocks=%zu scan_visits=%zu log_blocks=%zu log_visits=%zu\n",
              n, blocks, scanned, logged.size(), log_scans);

  UnionFind uf; Model model;
  auto unite = [&](xid_type a, xid_type b)
  {
    uf.unite(a,b); model.unite(a,b);
    CHECK(uf.root(a) == model.root(a));
    CHECK(uf.root(b) == model.root(b));
  };
  // Replay until the historical weight wraps at every step. This used to
  // permit a linear parent chain, despite the apparent union-by-size rule.
  for(size_t i=1; i<n; ++i)
  {
    unite(i-1,i);
    for(size_t k=0; k<sizeof(size_t)*8; ++k) unite(i,i);
  }
  auto fork = uf;
  auto log = std::vector<xid_type>(uf.united.begin(), uf.united.end());
  CHECK(log.size() == 2*(n-1));
  for(size_t i=1; i<n; ++i)
    CHECK(log[2*(i-1)] == i-1 && log[2*(i-1)+1] == i);
  before = store_counters;
  for(size_t repeat=0; repeat<8; ++repeat)
    for(size_t i=0; i<n; ++i) CHECK(fork.root(i) == model.root(i));
  size_t const hops = store_counters.union_hops - before.union_hops;
  CHECK(hops <= 8*n*12);
  CHECK(store_counters.copied_blocks == before.copied_blocks);
  CHECK(store_counters.allocated_blocks == before.allocated_blocks);
  UnionFind balanced;
  size_t levels = 0;
  for(size_t stride=1; stride<n; stride*=2, ++levels)
    for(size_t i=0; i<n; i+=2*stride) balanced.unite(i,i+stride);
  auto balanced_fork = balanced;
  before = store_counters;
  for(size_t repeat=0; repeat<8; ++repeat)
    for(size_t i=0; i<n; ++i) CHECK(balanced_fork.root(i) == 0);
  size_t const balanced_hops = store_counters.union_hops - before.union_hops;
  CHECK(balanced_hops <= 8*n*(levels+1));
  CHECK(balanced_hops >= 4*n*levels);
  CHECK(store_counters.copied_blocks == before.copied_blocks);
  CHECK(store_counters.allocated_blocks == before.allocated_blocks);
  uf.unite(0,n); fork.unite(0,n+1);
  CHECK(!uf.find(0,n+1) && !fork.find(0,n));
  auto parent_log = log, child_log = log;
  parent_log.push_back(0); parent_log.push_back(n);
  child_log.push_back(0); child_log.push_back(n+1);
  CHECK(std::vector<xid_type>(uf.united.begin(), uf.united.end()) == parent_log);
  CHECK(std::vector<xid_type>(fork.united.begin(), fork.united.end()) == child_log);

  UnionFind random; Model reference; std::mt19937 gen(123);
  for(size_t k=0; k<4*n; ++k)
  {
    xid_type a=gen()%n, b=gen()%n;
    random.unite(a,b); reference.unite(a,b);
    for(int j=0; j<4; ++j)
    {
      xid_type id=gen()%n;
      CHECK(random.root(id) == reference.root(id));
    }
  }
  std::printf("%zu copies=%zu find_hops=%zu balanced_hops=%zu iteration=%zu released=%zu\n",
              n, copied, hops, balanced_hops, iterated, released);
}
int main() { run(1024); run(2048); }
'''


class TestStores(cytest.TestCase):
  def child(self, code):
    prefix = '''
import curry, json
from curry.backends.cxx import curryrtbindings as rt
curry.reset(interpret='new', rotation='steps:65536')
M = curry.compile(%r, name='Stores')
''' % PROGRAM
    result = cytest.run_in_subprocess(prefix + code, timeout=60,
                                     address_space=2 << 30)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    return result.stdout.strip()

  def check_work(self, name, multiplier, extra, forks):
    rows = json.loads(self.child('''
rows = []
for n in (1024, 2048):
    goal = getattr(M, %r)(n)
    before, work = curry.stats(), rt.store_counters()
    assert list(curry.eval(goal)) == [True]
    after, end = curry.stats(), rt.store_counters()
    rows.append([n, after['steps']-before['steps'],
        after['forks']-before['forks'],
        {k: end[k]-work[k] for k in work}])
print(json.dumps(rows))
''' % name))
    for n, steps, nforks, work in rows:
      self.assertEqual(steps, multiplier*n + extra)
      self.assertEqual(nforks, forks*n)
      self.assertGreater(work['copied_blocks'], 0)
      self.assertLessEqual(work['copied_blocks'], 32*n)
    self.assertLess(rows[1][3]['copied_blocks'],
                    3 * rows[0][3]['copied_blocks'])
    self.assertLess(rows[1][3]['read_blocks'], 3 * rows[0][3]['read_blocks'])
    print(name, rows, flush=True)

  def test_strict_constraints_work(self):
    self.check_work('f', 11, 1, 1)

  def test_bindings_work(self):
    self.check_work('g', 10, 1, 1)

  def test_escaped_choice_work(self):
    self.check_work('escape', 10, 11, 3)

  def test_collection_shared_stores_work(self):
    rows = json.loads(self.child('''
from curry import expressions as e
rows = []
for n, depth in ((1024, 10), (2048, 11)):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    interp = curry._interpreter_
    prelude = interp.prelude
    guard = getattr(prelude, '&>')
    true = e.raw_expr(interp, True)
    goal = true
    for k in range(depth):
        goal = e.raw_expr(interp, e.choice(n+k, goal, goal))
    for k in range(n):
        var = e.raw_expr(interp, e.free(k))
        goal = rt.make_node(guard, rt.make_node(prelude.nonstrictEq, var, true), goal)
    state = rt.RuntimeState(interp, goal)
    assert str(state.next()) == 'True'
    assert state.queue_size == n-1
    steps, forks = state.steps_total, state.forks_total
    work = rt.store_counters()
    rt.gc_collect()
    end = rt.store_counters()
    assert (state.steps_total, state.forks_total) == (steps, forks)
    rows.append([n, end['iterated_blocks']-work['iterated_blocks']])
    assert [str(v) for v in state.generate_values()] == ['True']*(n-1)
    assert state.forks_total == n-1
    state.close()
    del state, goal, var, true
    rt.gc_collect()
print(json.dumps(rows))
'''))
    print('shared collection', rows, flush=True)
    for n, visits in rows:
      self.assertGreater(visits, 0)
      self.assertLessEqual(visits, 4*n)
    self.assertLess(rows[1][1], 3*rows[0][1])

  @cytest.skipUnlessGcBackend('wdgc', 'the queue scan counters belong to wdgc')
  def test_collection_shared_queue_work(self):
    rows = json.loads(self.child('''
from curry import expressions as e

def sample(n, collect):
    curry.reset(interpret='all', jit='off', rotation='steps:65536')
    interp = curry._interpreter_
    prelude = interp.prelude
    sets = interp.import_('Control.SetFunctions')
    true = e.raw_expr(interp, True)
    goal = true
    for k in range(n.bit_length()-1):
        goal = e.raw_expr(interp, e.choice(n+k, goal, goal))
    var = e.raw_expr(interp, e.free(0))
    goal = rt.make_node(getattr(prelude, '&>'),
        rt.make_node(prelude.nonstrictEq, var, true), goal)
    values = rt.make_node(sets.valuesOf, rt.make_node(sets.set0, goal))
    state = rt.RuntimeState(interp, rt.make_node(prelude.head, values))
    assert str(state.next()) == 'True'
    # copy_node preserves the queue pointer of each copied SetEval. Find
    # the original without revisiting shared graph nodes.
    pending, seen = [values], set()
    while pending:
        node = pending.pop()
        if node.id() in seen:
            continue
        seen.add(node.id())
        if node.info.name == 'SetEval':
            break
        pending.extend(node.successor(k)
            for k, field in enumerate(node.info.format) if field == 'p')
    assert node.info.name == 'SetEval'
    copies = [node.copy() for _ in range(n-1)]
    counters = (state.steps_total, state.forks_total)
    scans = []
    if collect:
        # The sweep must clear the queue memo for the next collection.
        for repeat in range(2):
            before = rt.store_counters()['iterated_blocks']
            rt.gc_collect()
            scans.append([rt.gc_last_collection()['configurations_pushed'],
                rt.store_counters()['iterated_blocks']-before])
            assert (state.steps_total, state.forks_total) == counters
    state.close()
    rest = rt.RuntimeState(interp, rt.make_node(prelude.tail, values))
    answers = [interp.topython(value) for value in rest.generate_values()]
    assert answers == [[True]*(n-1)]
    counters += (rest.steps_total, rest.forks_total)
    rest.close()
    return scans, counters

rows = []
for n in (1024, 2048):
    unused, baseline = sample(n, False)
    rt.gc_collect()
    scans, counters = sample(n, True)
    assert counters == baseline, (counters, baseline)
    rows.append([n, scans, counters])
    rt.gc_collect()
print(json.dumps(rows))
'''))
    print('shared queue collection', rows, flush=True)
    for n, scans, counters in rows:
      for configurations, blocks in scans:
        self.assertEqual(configurations, n-1)
        self.assertEqual(blocks, n-1)
    self.assertLess(rows[1][1][0][0], 3*rows[0][1][0][0])

  @cytest.skipUnlessGcBackend('wdgc', 'the queue scan counters belong to wdgc')
  @cytest.linux_only('allocation failure uses RLIMIT_AS and /proc/self/statm')
  def test_collection_retry_queue_work(self):
    for depth in (17, 18):
      with self.subTest(depth=depth):
        # A fresh process keeps the mark stack at its initial capacity for
        # each size. No Python node handle retains the queue's list root.
        result = cytest.run_in_subprocess('''
import ctypes, json, os, resource
import curry
from curry import expressions as e
from curry.backends.cxx import curryrtbindings as rt

curry.reset(interpret='all', jit='off', rotation='steps:65536')
interp = curry._interpreter_
rt.gc_collect()
rt.gc_set_threshold(100000000)
goal = e.raw_expr(interp, [True])
for k in range(%d):
    goal = e.raw_expr(interp, e.choice(200000+k, goal, goal))
state = rt.RuntimeState(interp, goal)
del goal
assert interp.topython(state.next()) == [True]
pending = state.queue_size
counters = (state.steps_total, state.forks_total)

ctypes.CDLL(None).malloc_trim(0)
with open('/proc/self/statm') as stream:
    vm = int(stream.read().split()[0]) * os.sysconf('SC_PAGE_SIZE')
old = resource.getrlimit(resource.RLIMIT_AS)
resource.setrlimit(resource.RLIMIT_AS, (vm, old[1]))
failed = False
try:
    rt.gc_collect()
except MemoryError:
    failed = True
finally:
    resource.setrlimit(resource.RLIMIT_AS, old)
failure = rt.gc_last_collection()
assert failed and failure['marked'] == 0, (failed, failure)
assert 0 < failure['configurations_pushed'] < pending, failure

rt.gc_collect()
retry = rt.gc_last_collection()
assert (state.steps_total, state.forks_total) == counters
junk = [e.raw_expr(interp, [False]) for _ in range(1024)]
answer = interp.topython(state.next())
state.close()
print(json.dumps([pending, failure['configurations_pushed'],
    retry['configurations_pushed'], retry['marked'], answer]))
''' % depth, timeout=60, address_space=2 << 30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        row = json.loads(result.stdout)
        print('collection retry', row, flush=True)
        pending, failed_visits, visits, marked, answer = row
        self.assertEqual(pending, (1 << depth)-1)
        self.assertEqual(visits, pending)
        self.assertGreater(marked, 0)
        self.assertEqual(answer, [True])

  @cytest.skipUnlessGcBackend('wdgc', 'the queue scan counters belong to wdgc')
  @cytest.linux_only('allocation failure uses RLIMIT_AS and /proc/self/statm')
  def test_collection_retry_after_heap_marking_work(self):
    rows = []
    for depth in (17, 18):
      with self.subTest(depth=depth):
        # The queue is reachable only through a SetEval node. Fail while
        # pushing its roots, after the trace has marked that owning node.
        result = cytest.run_in_subprocess('''
import ctypes, json, os, resource
import curry
from curry import expressions as e
from curry.backends.cxx import curryrtbindings as rt

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
curry.reset(interpret='all', jit='off', rotation='steps:65536')
interp = curry._interpreter_
prelude = interp.prelude
sets = interp.import_('Control.SetFunctions')
rt.gc_collect()
rt.gc_set_threshold(100000000)
goal = e.raw_expr(interp, True)
for k in range(%d):
    goal = e.raw_expr(interp, e.choice(200000+k, goal, goal))
values = rt.make_node(sets.valuesOf, rt.make_node(sets.set0, goal))
state = rt.RuntimeState(interp, rt.make_node(prelude.head, values))
assert interp.topython(state.next()) is True
state.close()
del goal, state
pending = rt.gc_configuration_count()
# Stress has already grown the persistent mark stack to fit this queue.
# Leave a second, ordinary queue on the runtime root list. Bare choices
# fork without rewrite safepoints, so its roots take up that spare capacity
# before the trace reaches SetEval, without priming a still larger stack.
extra = 0
if os.environ.get('SPRITE_GC_STRESS') == '1':
    goal = e.raw_expr(interp, [True])
    for k in range(pending.bit_length()):
        goal = e.raw_expr(interp, e.choice(300000+k, goal, goal))
    other = rt.RuntimeState(interp, goal)
    del goal
    assert interp.topython(other.next()) == [True]
    extra = other.queue_size
    assert extra == pending
before = curry.stats()

ctypes.CDLL(None).malloc_trim(0)
with open('/proc/self/statm') as stream:
    vm = int(stream.read().split()[0]) * os.sysconf('SC_PAGE_SIZE')
old = resource.getrlimit(resource.RLIMIT_AS)
resource.setrlimit(resource.RLIMIT_AS, (vm, old[1]))
failed = False
try:
    rt.gc_collect()
except MemoryError:
    failed = True
finally:
    resource.setrlimit(resource.RLIMIT_AS, old)
failure = rt.gc_last_collection()
assert failed and failure['marked'] > 0, (failed, failure)
assert extra < failure['configurations_pushed'] < extra + pending, failure

scans = []
for _ in range(2):
    rt.gc_collect()
    retry = rt.gc_last_collection()
    row = [pending, failure['marked'], failure['configurations_pushed'] - extra,
        retry['marked'], retry['configurations_pushed'] - extra,
        retry['queues_destroyed'], retry['configurations_destroyed']]
    print(json.dumps(row), flush=True)
    # Stop before dereferencing the freed queue on a broken collector.
    assert retry['configurations_pushed'] == extra + pending, row
    assert retry['queues_destroyed'] == retry['configurations_destroyed'] == 0, row
    scans.append(row)
assert scans[0] == scans[1], scans
after = curry.stats()
assert (before['steps'], before['forks']) == (after['steps'], after['forks'])
if extra:
    other.close()
state = rt.RuntimeState(interp, rt.make_node(prelude.head,
    rt.make_node(prelude.tail, values)))
assert interp.topython(state.next()) is True
state.close()
''' % depth, timeout=60, address_space=2 << 30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        scans = [json.loads(line) for line in result.stdout.splitlines()]
        print('collection retry after heap marking', scans, flush=True)
        self.assertEqual(len(scans), 2)
        for pending, failed_marks, failed_visits, marked, visits, queues, configs in scans:
          self.assertEqual(pending, (1 << depth)-1)
          self.assertGreater(failed_marks, 0)
          self.assertEqual(visits, pending)
          self.assertGreater(marked, 0)
          self.assertEqual((queues, configs), (0, 0))
        rows.append(scans[0])
    if len(rows) == 2:
      self.assertLess(rows[1][4], 3*rows[0][4])

  def test_large_fork_isolation(self):
    for size in (128, 1024):
      values, steps, forks = json.loads(self.child('''
goal = M.forked(%d)
before = curry.stats()
values = list(curry.eval(goal))
after = curry.stats()
print(json.dumps([values, after['steps']-before['steps'],
    after['forks']-before['forks']]))
''' % size))
      self.assertEqual(values, [True, False])
      self.assertEqual(steps, 20*size + 15)
      self.assertEqual(forks, 2*size + 2)

  def test_capsule_bindings(self):
    self.assertEqual(json.loads(self.child('''
existing = curry.import_('SetFunctionsBindings')
rows = []
for goal in (M.outside, existing.sharedNested):
    before = curry.stats()
    values = list(curry.eval(goal))
    after = curry.stats()
    rows.append([values, after['steps']-before['steps'],
        after['forks']-before['forks']])
print(json.dumps(rows))
''')), [[[[False, True]], 28, 1], [[[0, 1], [0, 2]], 67, 2]])

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_00_native_stores(self):
    with tempfile.TemporaryDirectory() as directory:
      source = os.path.join(directory, 'stores.cpp')
      target = os.path.join(directory, 'stores')
      with open(source, 'w') as stream:
        stream.write(NATIVE)
      libdir = config.installed_path('lib')
      command = [config.cxx_tool(), '-std=c++17', '-O2', '-Wall',
          '-fno-strict-aliasing', '-I' + config.installed_path('include'),
          source, '-o', target, '-L' + libdir, '-lcurryrt', '-Wl,-rpath,' + libdir]
      if os.name == 'nt':
        target += '.exe'
        command = runtime_test_command(source, target)
      result = subprocess.run(command, capture_output=True, text=True, timeout=60)
      self.assertEqual(result.returncode, 0, result.stderr)
      self.assertEqual(result.stderr, '')
      result = subprocess.run([target], capture_output=True, text=True,
          timeout=60, env=runtime_test_environment())
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      print(result.stdout.strip(), flush=True)


if __name__ == '__main__':
  unittest.main()
