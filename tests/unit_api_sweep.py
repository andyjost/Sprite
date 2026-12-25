"""Real work-count sweep and synthetic tests of the timing diagnostics."""
import cytest # from ./lib; must be first
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
import curry
from benchmarks import api, records, run, suites
from benchmarks.api_probe import PROBES, next_batch, sample_floor, measure_point
from unittest.mock import patch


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
    return [dict(size=n, median=v, batch_samples=[0.001], timer_resolution=1e-9)
            for n, v in zip(ns, values)]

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
    points = self.points((1,2,4,8), (2,4,16,256))
    for point in points:
      point['output_size'] = point['median']
    result = api.analyze(points, 'output-sensitive')
    self.assertFalse(result['flagged'])
    self.assertAlmostEqual(result['exponent'], 1)

  def test_inventory(self):
    stub = Path(curry.__file__).with_name('__init__.pyi').read_text()
    inventory = json.loads((api.DATA / 'api-inventory.json').read_text())
    api.check_inventory(stub, inventory)
    reasons = [v['reason'] for v in inventory.values() if v['status'] == 'deferred']
    self.assertEqual(len(reasons), len(set(reasons)))
    del inventory['eval']
    with self.assertRaisesRegex(ValueError, 'missing: eval'):
      api.check_inventory(stub, inventory)
    reasons = [v['reason'] for v in inventory.values() if v['status'] == 'deferred']
    self.assertEqual(len(reasons), len(set(reasons)))

  def test_inventory_new_signature(self):
    stub = "__all__ = ['Thing']\nclass Thing:\n  def new(self): ...\n"
    with self.assertRaisesRegex(ValueError, 'Thing.new'):
      api.check_inventory(stub, {'Thing': {'status':'exempt', 'reason':'test'}})

  def test_known_table(self):
    table = json.loads((api.DATA / 'api-bounds.json').read_text())
    api.check_bounds(table)
    table['held-eval']['status'] = 'known'
    with self.assertRaisesRegex(ValueError, 'issue number'):
      api.check_bounds(table)

  def test_confirmation(self):
    yes, no = {'flagged':True}, {'flagged':False}
    known, met = {'status':'known', 'issue':476}, {'status':'met'}
    self.assertEqual(api.verdict(yes, no, [1], known), 'unreproduced')
    self.assertEqual(api.verdict(yes, yes, [], known), 'unreproduced')
    self.assertEqual(api.verdict(yes, yes, [1], known), 'known')
    self.assertEqual(api.verdict(yes, yes, [1], met), 'new-defect')
    self.assertEqual(api.verdict(no, None, [], known), 'stale')

  def test_parser_windows(self):
    probe = next(p for p in PROBES if p.name == 'parse-list')
    self.assertEqual(api.size_windows(probe, False)[1], (128,256,512,1024))
    self.assertEqual(api.size_windows(probe, True), ((128,256), ()))

  def test_quick_sweep(self):
    states = {}
    def collect(out, record):
      states[record['program']] = record['api']['verdict']
      self.assertIsNone(record['eval_wall'])
      name = record['program']
      if name.startswith('definition-') and record['api']['windows']:
        for point in record['api']['windows'][0]['work']:
          n = point['size']
          for run in point['runs']:
            calls = run['calls']
            if name == 'definition-index':
              self.assertGreaterEqual(calls['definition:_instance_head'], n)
            elif name == 'definition-unavailable':
              self.assertGreaterEqual(calls['definition:_is_placeholder'], n)
            elif name == 'definition-rollup':
              self.assertEqual(calls['definition:edges'], n)
              self.assertEqual(calls['definition:_record'], 2*n)
            elif name == 'definition-warm':
              self.assertEqual(calls['definition:compilation'], 1)
              self.assertEqual(calls['definition:metadata'], 7)
              self.assertEqual(calls['definition:_record'], 0)
              self.assertEqual(calls['definition:edges'], 0)
    with tempfile.TemporaryDirectory(dir=api.DATA.parents[1] / '.cache') as tmp, \
         patch.dict(os.environ, TMPDIR=tmp), \
         patch.object(records, 'commit', return_value=None), \
         patch.object(records, 'write', collect):
      status = run.main(['-s', 'api', '--quick', '-e',
                         'SPRITE_INTERPRETER_FLAGS=interpret:new,jit:off'])
    self.assertEqual(set(states), {p.name for p in PROBES})
    self.assertEqual(status, 0, states)

  def test_small_work_counts(self):
    probe = api.BY_NAME['module-attribute']
    work = [dict(size=n, runs=[dict(total=k, calls={}, steps=0)] * 2)
            for n, k in ((128, 7), (256, 14))]
    self.assertTrue(api.analyze_work(dict(work=work), probe)['flagged'])
    work[1]['runs'][0]['total'] = 7
    self.assertFalse(api.analyze_work(dict(work=work), probe)['flagged'])

  def test_fast_path_counts(self):
    table = json.loads((api.DATA / 'api-bounds.json').read_text())
    for name, callee in [('constructor-ratio', 'TypedProblem.__init__'),
                         ('goal-list-ratio', 'Problem._enter_lit')]:
      probe = api.BY_NAME[name]
      work = [dict(size=n, runs=[dict(total=n, calls={callee:n}, steps=0)] * 2)
              for n in api.size_windows(probe, True)[0]]
      analysis = api.analyze_work(dict(work=work, control_work=work), probe)
      self.assertEqual(api.work_verdict(analysis, table[name]), 'new-defect')

  def test_ratio_rule(self):
    points = self.points([8,16,32,64], [800,1600,3200,6400])
    for p in points:
      p['control'] = self.points([p['size']], [p['median'] / 100])[0]
    self.assertTrue(api.analyze(points, 'O(n)', 2)['flagged'])
    self.assertFalse(api.analyze(points, 'O(n)', 100)['flagged'])
    # Only the largest size decides the paired gate, even for a flat curve.
    points[-1]['control']['median'] = points[-1]['median']
    self.assertFalse(api.analyze(points, 'O(n)', 2)['flagged'])

  def test_strict_known(self):
    self.assertFalse(api.fails('stale'))
    self.assertTrue(api.fails('stale', True))
    self.assertFalse(api.fails('unreproduced', True))
    self.assertTrue(api.fails('new-defect'))
    self.assertTrue(api.fails('error'))
    self.assertTrue(run.parse_args(['-s', 'api', '--strict-known']).strict_known)

  def test_quantized_sample(self):
    points = self.points([1,2,4,8], [1,2,4,8])
    points[0]['batch_samples'] = [0.000001]
    with self.assertRaisesRegex(ValueError, 'quantized'):
      api.analyze(points, 'O(n)')
    points[0]['batch_samples'] = [0.001]
    points[0]['timer_resolution'] = 0.001
    with self.assertRaisesRegex(ValueError, 'quantized'):
      api.analyze(points, 'O(n)')
    del points[0]['batch_samples']
    with self.assertRaisesRegex(ValueError, 'timer-resolution'):
      api.analyze(points, 'O(n)')

  def test_adaptive_batch(self):
    self.assertEqual(sample_floor(1e-9), 0.0002)
    self.assertGreaterEqual(next_batch(1, 0.000002, 0.0002), 200)
    # Synthetic calibration and sample durations; no wall-clock assertion.
    batches = []
    durations = iter([0.00001, 0.0008, 0.0001, 0.0008, 0.0009])
    def timed(factory, batch):
      batches.append(batch)
      return next(durations), None, {'size':1}
    with patch('benchmarks.api_probe.timed_batch', timed):
      point, _ = measure_point(None, 1, 2, 0, 1e-9)
    self.assertGreater(batches[1], batches[0])
    self.assertGreater(batches[3], batches[2])
    self.assertEqual(point['batch_samples'], [0.0008, 0.0009])
    self.assertTrue(point['calibration'][-1]['rejected'])

  def test_ratio_work(self):
    work = [dict(size=n, runs=[dict(calls={'f':n}, steps=0)] * 2) for n in (64,128)]
    control = [dict(size=n, runs=[dict(calls={}, steps=0)] * 2) for n in (64,128)]
    self.assertTrue(api.ratio_evidence(work, control))
    self.assertFalse(api.ratio_evidence(work, work))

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
    second['meta']['api_workload']['cache'] = {'icurry_enabled':False}
    self.assertNotEqual(records.key(first), records.key(second))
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
