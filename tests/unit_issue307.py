'''An instance scan cannot publish into a session that reset replaced (#307).'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


class TestIssue307(cytest.TestCase):
  def scan_across_reset(self, during_unlink):
    code = r'''
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
table = interp.sigtable
module = curry.compile(''' + repr('''
module Instances307 where
instance Num Bool where
  (+) x y = x
  (-) x y = x
  (*) x y = x
  negate x = x
  abs x = x
  signum x = x
  fromInt x = True
''') + r''')
entry = table._entry(module)
assert entry.instances is None, 'user instance was already scanned'
assert table is interp.sigtable
old_session = interp._session
captured, reset_done = threading.Event(), threading.Event()
reset_started = threading.Event()
local = threading.local()
real_entry = table._entry
real_unlink = interp._unlink_modules

def unlink():
  # reset has already changed its session token, but still holds the old
  # registry. Start a second variant's scan in precisely that window.
  reset_started.set()
  assert captured.wait(60), 'scan did not capture entries during reset'
  return real_unlink()

def paused(module_arg):
  result = real_entry(module_arg)
  if getattr(local, 'active', False) and module_arg is module:
    assert result is entry and result.instances is None
    captured.set()
    assert reset_done.wait(60), 'reset did not finish'
  return result

def scan():
  if during_unlink:
    assert reset_started.wait(60), 'reset did not reach unlink'
  local.active = True
  try:
    return table.instances()
  finally:
    local.active = False

def reset():
  if not during_unlink:
    assert captured.wait(60), 'scan did not capture the user entry'
  try:
    curry.reset(interpret='all', jit='off')
    assert interp._session is not old_session
    assert 'Instances307' not in interp.modules
    assert table is interp.sigtable
  finally:
    reset_done.set()

with mock.patch.object(table, '_entry', paused):
  if during_unlink:
    with mock.patch.object(interp, '_unlink_modules', unlink):
      result, _ = together(scan, reset)
  else:
    result, _ = together(scan, reset)
key = ('Prelude.Num', 'Prelude.Bool')
# Check all three observations, even on the broken implementation, so the
# failure reports both the stale table and the user-visible consequence.
public_error = None
try:
  curry.import_('Prelude')['+'](True, False)
except Exception as error:
  public_error = error
current = table.instance(*key)
assert (key not in result and current is None
        and isinstance(public_error, curry.NoInstanceError)), (
    'old-session instance leaked', result.get(key), current,
    type(public_error).__name__, str(public_error))
assert 'Prelude.Int' in table.instances_of('Prelude.Num')
print('ok')
'''
    proc = cytest.run_in_subprocess(
        CHILD + 'during_unlink = %r\n' % during_unlink + code,
        180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_instances_scan_across_reset(self):
    self.scan_across_reset(False)

  def test_instances_scan_during_reset_unlink(self):
    self.scan_across_reset(True)

  def test_instances_after_failed_reset(self):
    code = r'''
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
table = interp.sigtable
old_session = interp._session
real_unlink = interp._unlink_modules
calls = []

def fail_once():
  calls.append(True)
  if len(calls) == 1:
    raise RuntimeError('injected reset failure before clear')
  return real_unlink()

with mock.patch.object(interp, '_unlink_modules', fail_once), \
     mock.patch.object(table, 'clear', wraps=table.clear) as clear:
  try:
    curry.reset(interpret='all', jit='off')
  except RuntimeError as error:
    assert str(error) == 'injected reset failure before clear'
  else:
    raise AssertionError('reset did not reach the injected failure')
  assert len(calls) == 1
  clear.assert_not_called()
assert interp is cytest.raw.interp() and table is interp.sigtable
assert interp._session is not old_session
results, errors = [], []

def scan():
  try:
    results.append(table.instances())
  except BaseException as error:
    errors.append(error)

worker = threading.Thread(target=scan, daemon=True)
worker.start()
try:
  worker.join(60)
  assert not worker.is_alive(), 'instance scan hung after failed reset'
  assert not errors, errors
  assert len(results) == 1 and isinstance(results[0], dict)
finally:
  # Repair the first-round implementation so its negative test also exits.
  table.clear()
  worker.join(60)
  assert not worker.is_alive(), 'instance scan did not stop after cleanup'
print('ok')
'''
    proc = cytest.run_in_subprocess(CHILD + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])


if __name__ == '__main__':
  unittest.main()
