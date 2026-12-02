'''Reload cannot leave a signature entry from the old module content (#315).'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


OLD = '''
module Reload315 where
f :: Int -> Int
f x = x
instance Num Bool where
  (+) x y = x
  (-) x y = x
  (*) x y = x
  negate x = x
  abs x = x
  signum x = x
  fromInt x = True
'''
NEW = '''
module Reload315 where
f :: Bool -> Bool
f x = x
'''


class TestIssue315(cytest.TestCase):
  def reload_window(self, after_clear):
    code = r'''
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
table = interp.sigtable
module = curry.compile(old_source)
symbol = curry.info(module).symbols['f']
table.clear()
captured, cleared, read_done, reload_done = (
    threading.Event() for _ in range(4))
local = threading.local()
real_find, real_clear, real_entry = table._find, table.clear, table._entry
old_icurry = getHandle(module).icurry

def entry(current):
  result = real_entry(current)
  if after_clear and current is module and getattr(local, 'reader', False):
    # Let replacement proceed as soon as the entry is published, before
    # lookup can read the native symbol tag or decode the scheme.
    read_done.set()
  return result

def find(current):
  result = real_find(current)
  if current is module and getattr(local, 'reader', False):
    captured.set()
    if not after_clear:
      assert reload_done.wait(60), 'reload did not finish'
  return result

def clear():
  real_clear()
  if not cleared.is_set():
    assert getHandle(module).icurry is old_icurry
    assert module.__name__ not in interp.modules
    cleared.set()
    if after_clear:
      assert read_done.wait(60), 'reader did not publish during replacement'

def read():
  if after_clear:
    assert cleared.wait(60), 'reload did not clear'
  local.reader = True
  try:
    # A saved public Symbol reaches _entry without acquiring the heap.
    return symbol.signature
  finally:
    local.reader = False
    read_done.set()

def reload():
  if not after_clear:
    assert captured.wait(60), 'reader did not find the old interface'
  try:
    assert curry.reload(module, text=new_source) is module
  finally:
    reload_done.set()

with mock.patch.object(table, '_entry', entry), \
     mock.patch.object(table, '_find', find), \
     mock.patch.object(table, 'clear', clear):
  prior, _ = together(read, reload)
assert captured.is_set() and cleared.is_set()
assert prior in ('Int -> Int', 'Bool -> Bool'), prior
signature = curry.info(module).symbols['f'].signature
key = ('Prelude.Num', 'Prelude.Bool')
instance = table.instance(*key)
error = None
try:
  curry.import_('Prelude')['+'](True, False)
except Exception as caught:
  error = caught
assert (signature == 'Bool -> Bool' and instance is None
        and isinstance(error, curry.NoInstanceError)), (
    'old reload entry leaked', signature, instance, type(error).__name__)
assert curry.typeof(module.f(True)) == 'Bool'
assert curry.eval(module.f(True)).one() is True
print('ok')
'''
    proc = cytest.run_in_subprocess(
        CHILD + 'old_source = %r\nnew_source = %r\nafter_clear = %r\n'
        % (OLD, NEW, after_clear) + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_entry_found_before_clear_published_after_reload(self):
    self.reload_window(False)

  def test_entry_found_after_clear_before_replacement(self):
    self.reload_window(True)


if __name__ == '__main__':
  unittest.main()
