"""API sweep rules use synthetic data, never measured-time assertions."""
import cytest # from ./lib; must be first
import copy
import json
from pathlib import Path
import unittest
import curry
from benchmarks import api, records, run, suites
from benchmarks.api_probe import PROBES


class TestApiSweep(unittest.TestCase):
  def test_exponent(self):
    ns = [8, 16, 32, 64]
    for p in (0, 1, 1.5, 2):
      self.assertAlmostEqual(api.exponent(ns, [0.003 * n ** p for n in ns]), p)
    with self.assertRaises(ValueError):
      api.exponent([1, 1], [1, 2])
    with self.assertRaises(ValueError):
      api.exponent([1, 2], [0, 2])

  def points(self, ns, values):
    return [dict(size=n, median=v) for n, v in zip(ns, values)]

  def test_flag(self):
    ns = [16, 32, 64, 128]
    self.assertFalse(api.analyze(self.points(ns, ns), 'O(n)')['flagged'])
    self.assertTrue(api.analyze(self.points(ns, [n ** 1.21 for n in ns]), 'O(n)')['flagged'])
    # A large constant overhead can hide a final jump from the fitted slope.
    points = self.points(ns, [100, 1, 1, 4.01])
    result = api.analyze(points, 'O(n)')
    self.assertLess(result['exponent'], 1.2)
    self.assertTrue(result['flagged'])
    self.assertFalse(api.analyze(self.points(ns, [3]*4), 'O(1)')['flagged'])
    times = [api.expected('O(n log n)', n) for n in ns]
    self.assertFalse(api.analyze(self.points(ns, times), 'O(n log n)')['flagged'])

  def test_output_sensitive(self):
    points = [dict(size=n, output_size=2**n, median=2**n) for n in (1,2,4,8)]
    result = api.analyze(points, 'output-sensitive')
    self.assertFalse(result['flagged'])
    self.assertAlmostEqual(result['exponent'], 1)

  def test_inventory(self):
    stub = Path(curry.__file__).with_name('__init__.pyi').read_text()
    inventory = json.loads((api.DATA / 'api-inventory.json').read_text())
    api.check_inventory(stub, inventory)
    del inventory['eval']
    with self.assertRaisesRegex(ValueError, 'missing: eval'):
      api.check_inventory(stub, inventory)

  def test_inventory_new_signature(self):
    stub = "__all__ = ['Thing']\nclass Thing:\n  def new(self): ...\n"
    with self.assertRaisesRegex(ValueError, 'Thing.new'):
      api.check_inventory(stub, {'Thing': {'status':'exempt', 'reason':'test'}})

  def test_known_table(self):
    table = json.loads((api.DATA / 'api-bounds.json').read_text())
    api.check_bounds(table)
    table['held-eval'].pop('issue')
    with self.assertRaisesRegex(ValueError, 'issue number'):
      api.check_bounds(table)

  def test_confirmation(self):
    yes, no = {'flagged':True}, {'flagged':False}
    known, met = {'status':'known', 'issue':476}, {'status':'met'}
    self.assertEqual(api.verdict(yes, no, [1], known), 'not-repeated')
    self.assertEqual(api.verdict(yes, yes, [], known), 'candidate')
    self.assertEqual(api.verdict(yes, yes, [1], known), 'known')
    self.assertEqual(api.verdict(yes, yes, [1], met), 'new-defect')
    self.assertEqual(api.verdict(no, None, [], known), 'met')

  def test_work_counts(self):
    def point(n, a, b):
      return {'size':n, 'runs':[{'calls':{'f':k}, 'steps':0} for k in (a,b)]}
    self.assertTrue(api.work_evidence([point(16,100,100),point(32,400,400)], 'O(n)'))
    self.assertFalse(api.work_evidence([point(16,100,200),point(32,400,400)], 'O(n)'))
    self.assertFalse(api.work_evidence([point(16,100,100),point(32,200,200)], 'O(n)'))

  def test_output_work_counts(self):
    work = [dict(size=n, output_size=volume,
        runs=[dict(calls={'render':volume}, steps=0)] * 2)
        for n,volume in ((16,1000),(32,10000))]
    # Tenfold output growth is legitimate even when input only doubles.
    self.assertFalse(api.work_evidence(work, 'output-sensitive'))
    self.assertTrue(api.work_evidence(work, 'O(n)'))

  def test_declared_sizes(self):
    for probe in PROBES:
      self.assertGreaterEqual(len(probe.sizes), 4)
      self.assertTrue(all(b == 2*a for a,b in zip(probe.sizes, probe.sizes[1:])))
      self.assertTrue(probe.axis)

  def test_cli(self):
    args = run.parse_args(['-s', 'api', '--quick'])
    self.assertTrue(args.quick)
    self.assertEqual(suites.select('api', ['held-*']),
                     ['held-eval','held-solve','held-application'])

  def test_history_identity(self):
    meta = dict(cpu_model='processor model', cores=4, python='3',
                api_mode=dict(interpret='new',jit='hot',jit_backend='llvm',jit_version='1'),
                api_workload={'sizes':[1,2,4,8]},
                api_toolchain={'frontend_version':'3.1', 'compiler':'compiler 1'})
    first = dict(suite='api', program='p', backend='cxx', variant='v', meta=meta)
    first['meta']['api_identity'] = api.identity(meta, {'sizes':[1,2,4,8]})
    second = copy.deepcopy(first)
    second['meta']['cores'] = 8
    self.assertNotEqual(records.key(first), records.key(second))
    second = copy.deepcopy(first)
    second['meta']['api_mode']['jit'] = 'off'
    self.assertNotEqual(records.key(first), records.key(second))
    second = copy.deepcopy(first)
    second['meta']['api_mode']['jit_version'] = '2'
    self.assertNotEqual(records.key(first), records.key(second))
    second = copy.deepcopy(first)
    second['meta']['api_toolchain']['compiler'] = 'compiler 2'
    self.assertNotEqual(records.key(first), records.key(second))
    second['suite'] = first['suite'] = 'throughput'
    self.assertEqual(records.key(first), records.key(second))
    first['suite'] = 'api'
    first['meta']['api_mode']['jit_version'] = 'unknown'
    with self.assertRaisesRegex(ValueError, 'identity'):
      records.key(first)
    first['meta'] = {}
    with self.assertRaisesRegex(ValueError, 'identity'):
      records.key(first)


if __name__ == '__main__':
  unittest.main()
