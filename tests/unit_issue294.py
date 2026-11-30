'''Issue #294: nested host evaluations return the tick they consumed.'''
import cytest # from ./lib; must be first
import unittest


CHILD = r'''
import cytest
import curry
from curry.backends.cxx import curryrtbindings as rt
curry.reset(backend='cxx', rotation='time:3600s', jit='off')
print('interpret', cytest.raw.interp().flags['interpret'], flush=True)
calls = 0
returned = 0
unfinished = []
def pulse(n):
    global calls, returned
    calls += 1
    assert calls <= 3, calls
    assert rt.ticker_status()['active'] == 1
    if inject:
        rt.ticker_test_tick(True)
    if exit_kind in ('cancel', 'exception'):
        exception = KeyboardInterrupt if exit_kind == 'cancel' else SystemExit
        try:
            list(curry.eval(M.unwind(5)))
        except exception:
            pass
        else:
            raise AssertionError('missing host exception')
    elif exit_kind == 'error':
        try:
            list(curry.eval(M.bad(5)))
        except curry.EvaluationError:
            pass
        else:
            raise AssertionError('missing inner error')
    elif exit_kind == 'empty':
        assert list(curry.eval(M.empty(5))) == []
    elif exit_kind == 'value':
        values = curry.eval(M.work(5))
        assert next(values) == 0
        unfinished.append(values)
    else:
        assert list(curry.eval(M.work(5))) == [0]
    assert rt.ticker_test_tick() == inject, (exit_kind, inject)
    returned += 1
    return n + 1
def interrupt(n):
    assert rt.ticker_status()['active'] == 2
    assert not rt.ticker_test_tick(), 'inner did not consume tick'
    raise (KeyboardInterrupt if exit_kind == 'cancel' else SystemExit)()
rt.register_primitive('Issue294.interrupt', 1, interrupt)
rt.register_primitive('Issue294.pulse', 1, pulse)
M = curry.import_('Issue294')
rts = rt.RuntimeState(cytest.raw.interp(), cytest.raw.expr(M.goal))
try:
    first = int(str(next(rts.generate_values())))
    print('mode', exit_kind, 'inject', inject, 'first', first, 'calls', calls,
          'returned', returned, 'rotations', rts.time_rotations,
          'deferred', rts.time_rotation_deferred,
          'minimum', rts.time_turn_maximum, 'depth', rts.time_stack_maximum,
          flush=True)
    assert returned == calls, (returned, calls)
    if inject:
        assert rts.time_rotations + rts.time_rotation_deferred == returned
        if rts.time_turn_maximum == 1:
            assert first == 42 and calls == 1, (first, calls)
    else:
        assert rts.time_rotations == rts.time_rotation_deferred == 0
        assert first == 0 and calls == 3, (first, calls)
finally:
    rts.close()
assert rt.ticker_status()['active'] == 0
assert not rt.ticker_test_tick()
# A new pull must forget consumption on the previous pull. With a synthetic
# caller, exhausting the unfinished iterator must return no tick.
if unfinished:
    rt.ticker_enter(3600 * 10**9)
    try:
        assert list(unfinished[0]) == []
        assert not rt.ticker_test_tick()
    finally:
        rt.ticker_leave()
# A top-level evaluation consumes a tick without leaving it set while idle.
rt.ticker_test_tick(True)
assert list(curry.eval(M.work(5))) == [0]
assert not rt.ticker_test_tick()
print('first', first, 'calls', calls)
'''


class TestIssue294(cytest.TestCase):
  def run_child(self, code):
    child = cytest.run_in_subprocess(code, timeout=180, address_space=2000000000)
    print(child.stdout, end="", flush=True)
    self.assertEqual(child.returncode, 0, child.stdout + child.stderr)

  def test_consumed_tick(self):
    for kind in ('value', 'exhausted', 'empty', 'error', 'cancel', 'exception'):
      with self.subTest(exit_kind=kind):
        self.run_child('inject = True\nexit_kind = %r\n' % kind + CHILD)

  def test_no_consumed_tick(self):
    self.run_child("inject = False\nexit_kind = 'exhausted'\n" + CHILD)

  def test_unwind_to_top(self):
    for exception in ('KeyboardInterrupt', 'SystemExit'):
      with self.subTest(exception=exception):
        self.run_child('exception = %s\n' % exception + r'''
import cytest
import curry
from curry.backends.cxx import curryrtbindings as rt
curry.reset(backend='cxx', rotation='time:3600s', jit='off')
print('interpret', cytest.raw.interp().flags['interpret'], flush=True)
def pulse(n):
    rt.ticker_test_tick(True)
    list(curry.eval(M.unwind(5)))
    return n + 1
def interrupt(n):
    assert not rt.ticker_test_tick()
    raise exception()
rt.register_primitive('Issue294.interrupt', 1, interrupt)
rt.register_primitive('Issue294.pulse', 1, pulse)
M = curry.import_('Issue294')
try:
    next(curry.eval(M.goal))
except exception:
    pass
else:
    raise AssertionError('missing host exception')
active = rt.ticker_status()['active']
tick = rt.ticker_test_tick()
print(exception.__name__, 'active', active, 'tick', tick, flush=True)
assert active == 0
assert not tick
''')

  def test_ticker_nested(self):
    self.run_child(r'''
import cytest
import curry
from curry.backends.cxx import curryrtbindings as rt
curry.reset(backend='cxx', rotation='time:1ms', jit='off')
print('interpret', cytest.raw.interp().flags['interpret'], flush=True)
calls = 0
returned = 0
def pulse(n):
    global calls, returned
    calls += 1
    # Keep evaluating until the ticker has advanced, then let the inner
    # scheduler observe it. The timeout guards a stalled ticker.
    ticks = rt.ticker_status()['ticks']
    while rt.ticker_status()['ticks'] == ticks:
        list(curry.eval(M.work(1000)))
    list(curry.eval(M.work(1000)))
    returned += 1
    return n + 1
rt.register_primitive('Issue294.pulse', 1, pulse)
M = curry.import_('Issue294')
rts = rt.RuntimeState(cytest.raw.interp(), cytest.raw.expr(M.goal))
try:
    first = int(str(next(rts.generate_values())))
    print('real ticker first', first, 'calls', calls, 'returned', returned,
          'rotations', rts.time_rotations, 'deferred', rts.time_rotation_deferred,
          'minimum', rts.time_turn_maximum, 'depth', rts.time_stack_maximum,
          flush=True)
    assert returned == calls, (returned, calls)
    assert first in (42, 0), first
    if first == 0:
        assert rts.time_rotations == 0
    assert rts.time_rotations + rts.time_rotation_deferred >= returned
finally:
    rts.close()
''')


if __name__ == '__main__':
  unittest.main()
