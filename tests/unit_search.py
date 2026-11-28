'''The opt-in depth-first scheduler, beside the default Fair Scheme order.'''
import cytest # from ./lib; must be first
import curry, json, os, unittest
from curry.interpreter import flags

ADDRESS_SPACE = 2_000_000_000
TIMEOUT = 300

CHILD = '''
import curry, json
curry.reset(search=%r, rotation='steps:65536', jit='off')
M = curry.import_('Search')
'''


def child(test, mode, code, cap=ADDRESS_SPACE):
  proc = cytest.run_in_subprocess(CHILD % mode + code, TIMEOUT,
                                 address_space=cap)
  test.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
  return proc.stdout.strip()


class TestSearch(cytest.TestCase):
  def test_flag(self):
    self.assertEqual(flags.FLAG_INFO['search'][1], 'fair')
    with self.assertRaises(curry.FlagError):
      curry.reset(search='bogus')
    proc = cytest.run_in_subprocess('''
import os
os.environ.pop('SPRITE_INTERPRETER_FLAGS', None)
import curry
assert curry.flags['search'] == 'fair'
os.environ['SPRITE_INTERPRETER_FLAGS'] = 'search:dfs'
curry.reset(backend='cxx')
assert curry.flags['search'] == 'dfs'
print('ok')
''', TIMEOUT, address_space=ADDRESS_SPACE)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.strip(), 'ok')

  def test_tools(self):
    self.assertEqual(child(self, 'fair', """
import os, subprocess, sys, cytest
source = os.path.join('data', 'curry', 'Search.curry')
env = dict(os.environ, SPRITE_INTERPRETER_FLAGS='search:dfs')
commands = [
  (cytest.tool_command([curry.config.sprite_exec()]) + [source, '-g', 'order'], env),
  ([sys.executable, '-m', 'curry.tools.repl', ':set', 'search', 'dfs',
    ':load', source, ':eval', 'order', ':quit'], dict(os.environ,
    SPRITE_INTERPRETER_FLAGS='search:fair'))]
for command, environment in commands:
  proc = subprocess.run(command, env=environment, capture_output=True,
                        text=True, timeout=60)
  assert proc.returncode == 0, proc.stderr
  assert proc.stdout.splitlines() == ['0', '1', '2'], proc.stdout
print('ok')
"""), 'ok')

  def test_order(self):
    for mode, expected in [('fair', [2, 0, 1]), ('dfs', [0, 1, 2])]:
      self.assertEqual(json.loads(child(self, mode,
        "print(json.dumps(list(curry.eval(M.order))))")), expected)

  def test_keyword_order(self):
    for mode, expected in [('fair', [2, 0, 1]), ('dfs', [0, 1, 2])]:
      other = 'dfs' if mode == 'fair' else 'fair'
      self.assertEqual(json.loads(child(self, mode, """
assert list(curry.eval(M.order)) == %r
assert list(curry.eval(M.order, search=None)) == %r
assert [a.value for a in curry.solve(M.order)] == list(curry.eval(M.order))
assert [a.value for a in curry.solve(M.order, search=None)] == list(curry.eval(M.order))
print(json.dumps(list(curry.eval(M.order, search=%r))))
assert curry.flags['search'] == %r
""" % (expected, expected, other, mode))),
          [0, 1, 2] if other == 'dfs' else [2, 0, 1])

  def test_keyword_solve(self):
    self.assertEqual(child(self, 'fair', """
def answers(**kwds):
  goal = curry.parse('xs ++ ys =:= [1,2,3] where xs, ys free')
  return [(str(a.value), str(a.bindings['xs']), str(a.bindings['ys']))
          for a in curry.solve(goal, **kwds)]
dfs = answers(search='dfs')
assert [xs for _, xs, _ in dfs] == ['[1, 2, 3]', '[1, 2]', '[1]', '[]'], dfs
assert sorted(dfs) == sorted(answers(search='fair'))
assert answers(search=None) == answers()
assert curry.flags['search'] == 'fair'
print('ok')
"""), 'ok')

  def test_keyword_validation(self):
    self.assertEqual(child(self, 'fair', """
from unittest.mock import patch
from curry.interpreter.flags import check_flags
from curry.backends.cxx import curryrtbindings as native
# Validation precedes goal construction as well as any runtime step.
with patch.object(native.RuntimeState, '__init__',
                  side_effect=AssertionError('evaluation started')) as start:
  for evaluate in (curry.eval, curry.solve):
    for bad in ('bfs', 1, ''):
      try:
        check_flags({'search': bad})
      except curry.FlagError as error:
        expected = str(error)
      try:
        evaluate(object(), search=bad)
      except curry.FlagError as error:
        assert str(error) == expected, str(error)
      else:
        raise AssertionError('accepted invalid search')
      assert curry.flags['search'] == 'fair'
    try:
      evaluate(M.order, 'dfs')
    except TypeError:
      pass
    else:
      raise AssertionError('accepted positional search')
  start.assert_not_called()
print('ok')
"""), 'ok')

  def test_keyword_retained(self):
    self.assertEqual(child(self, 'dfs', """
import cytest
for evaluate in (curry.eval, curry.solve):
  results = evaluate(M.order, search='dfs')
  cytest.raw.interp().flags['search'] = 'fair'
  try:
    values = list(results)
    if evaluate is curry.solve:
      values = [a.value for a in values]
    assert values == [0, 1, 2], values
  finally:
    cytest.raw.interp().flags['search'] = 'dfs'
print('ok')
"""), 'ok')

  def test_keyword_default_deferred(self):
    self.assertEqual(child(self, 'fair', """
import cytest
for evaluate in (curry.eval, curry.solve):
  for kwds in ({}, {'search': None}):
    results = evaluate(M.order, **kwds)
    cytest.raw.interp().flags['search'] = 'dfs'
    try:
      values = list(results)
      if evaluate is curry.solve:
        values = [a.value for a in values]
      assert values == [0, 1, 2], values
    finally:
      cytest.raw.interp().flags['search'] = 'fair'
print('ok')
"""), 'ok')

  def test_keyword_nested_order(self):
    self.assertEqual(child(self, 'dfs', """
for evaluate in (curry.eval, curry.solve):
  for mode, expected in [('fair', [2, 0, 1]), ('dfs', [0, 1, 2])]:
    values = list(evaluate(M.nestedOrder, search=mode))
    if evaluate is curry.solve:
      values = [a.value for a in values]
    assert values == [expected], values
assert curry.flags['search'] == 'dfs'
print('ok')
"""), 'ok')

  def test_keyword_yield_printer_inherits_order(self):
    self.assertEqual(child(self, 'dfs', """
from unittest.mock import patch
from curry.backends.cxx import curryrtbindings as native
original = native.RuntimeState.__init__
orders = []
def observe(rts, interp, goal=None, *, search=None):
  original(rts, interp, goal, search=search)
  orders.append(rts._search)
for evaluate in (curry.eval, curry.solve):
  orders.clear()
  with patch.object(native.RuntimeState, '__init__', observe):
    list(evaluate(M.printerMain, search='fair'))
  assert orders == ['fair'] * 2, orders
assert curry.flags['search'] == 'dfs'
"""), 'value\nvalue')

  def test_search_named_anchor(self):
    self.assertEqual(child(self, 'fair', """
import cytest
from curry import expressions
from curry.interpreter.eval import eval_nodes
interp = cytest.raw.interp()
assert interp.eval(expressions.ref('search'), search=1).one() == 1
assert interp.eval(expressions.ref('search'), search='fair').one() == 'fair'
assert str(eval_nodes(interp, expressions.ref('search'), search=1).one()) == '1'
assert list(curry.eval(M.order, search='dfs')) == [0, 1, 2]
try:
  curry.stream(M.printerMain, search='dfs')
except TypeError:
  pass
else:
  raise AssertionError('stream accepted search')
print('ok')
"""), 'ok')

  @cytest.skipIfGcStress('279,936 leaves collect at every step')
  def test_keyword_memory(self):
    self.assertEqual(child(self, 'fair', """
from unittest.mock import patch
from curry.backends.cxx import curryrtbindings as native
original = native.RuntimeState.generate_values
largest = 0
def observe(rts):
  global largest
  for value in original(rts):
    largest = max(largest, rts.queue_size)
    yield value
with patch.object(native.RuntimeState, 'generate_values', observe):
  count = sum(1 for _ in curry.eval(M.main, search='dfs'))
assert count == 21875, count
assert largest <= 36, largest
assert curry.flags['search'] == 'fair'
print('ok')
"""), 'ok')

  def test_same_values(self):
    results = []
    for mode in ['fair', 'dfs']:
      result = json.loads(child(self, mode, '''
answers = curry.solve(curry.parse('xs ++ ys =:= [1,2,3] where xs, ys free'))
bindings = sorted((str(a.value), str(a.bindings['xs']), str(a.bindings['ys']))
                  for a in answers)
print(json.dumps({
  'permutations': sorted(str(x) for x in curry.eval(M.permutations)),
  'bindings': bindings,
  'capsule': sorted(str(x) for x in curry.eval(M.capsule)),
  'small': sorted(str(x) for x in curry.eval(M.small))}))
'''))
      self.assertEqual(len(result['permutations']), 120)
      self.assertEqual(len(result['bindings']), 4)
      self.assertEqual(len(result['small']), 20)
      self.assertEqual(result['capsule'], ['[11, 21]', '[12, 22]'])
      results.append(result)
    self.assertEqual(*results)

  @cytest.skipIfGcStress('279,936 leaves collect at every step')
  def test_memory(self):
    # curry.eval does not expose its running runtime state.  As in
    # test_suspended_front, use the native iterator to observe its queue.
    self.assertEqual(json.loads(child(self, 'dfs', """
from curry.backends.cxx import curryrtbindings as native
import cytest
rts = native.RuntimeState(cytest.raw.interp(), cytest.raw.expr(M.main))
count = largest = 0
try:
  for value in rts.generate_values():
    count += 1
    largest = max(largest, rts.queue_size)
  assert largest <= 36, largest
  print(json.dumps([count, largest <= 36]))
finally:
  rts.close()
""")), [21875, True])

  def test_nested_order(self):
    self.assertEqual(json.loads(child(self, 'dfs', """
print(json.dumps(list(curry.eval(M.nestedOrder))))
""")), [[0, 1, 2]])

  def test_pruned_alternatives(self):
    self.assertEqual(json.loads(child(self, 'dfs', """
print(json.dumps({
  'shared': list(curry.eval(M.sharedChoice)),
  'failed': list(curry.eval(M.failedChoice))}))
""")), {'shared': [[0, 0], [1, 1], [2, 2]], 'failed': [2]})

  def test_polling_order(self):
    results = []
    for rotation in ['steps:65536', 'steps:1']:
      results.append(json.loads(child(self, 'dfs', """
curry.reset(search='dfs', rotation=%r, jit='off')
M = curry.import_('Search')
print(json.dumps(list(curry.eval(M.permutations))))
""" % rotation)))
    self.assertEqual(len(results[0]), 120)
    self.assertEqual(*results)

  @cytest.posix_only('uses POSIX SIGINT delivery')
  def test_interruption(self):
    for rotation in ['steps:65536', 'time:10ms']:
      self.assertEqual(child(self, 'dfs', '''
import os, signal, threading, time
curry.reset(search='dfs', rotation=%r, jit='off')
M = curry.import_('Search')
# Construct before scheduling the signal; keep the state to check that
# cancellation happened with several alternatives pending.
from curry.backends.cxx import curryrtbindings as native
import cytest
rts = native.RuntimeState(cytest.raw.interp(), cytest.raw.expr(M.loops))
values = rts.generate_values()
timer = threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGINT))
try:
  started = time.monotonic()
  timer.start()
  next(values)
except KeyboardInterrupt:
  assert time.monotonic() - started >= 1.0  # timing-ok: SIGINT delay
  assert rts.queue_size >= 2, rts.queue_size
  print('ok')
else:
  raise AssertionError('the evaluation ignored SIGINT')
finally:
  timer.cancel()
  timer.join()
  rts.close()
''' % rotation), 'ok')

  def test_suspended_front(self):
    self.assertEqual(child(self, 'dfs', '''
from curry.backends.cxx import curryrtbindings as native
import cytest
x = curry.term(curry.free('x', type='Int'))._node
rts = native.RuntimeState(cytest.raw.interp(), cytest.raw.expr(M.suspended, x))
try:
  assert str(next(rts.generate_values())) == '[99]'
  assert rts.queue_size == 1
  try:
    next(rts.generate_values())
  except curry.SuspensionError:
    print('ok')
  else:
    raise AssertionError('expected suspension')
finally:
  rts.close()
'''), 'ok')
