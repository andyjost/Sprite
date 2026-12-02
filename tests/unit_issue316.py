'''An explicitly named Interactive_ module keeps its instances usable (#316).'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


SOURCE = '''
instance Num Bool where
  (+) x y = x
  (-) x y = x
  (*) x y = x
  negate x = x
  abs x = x
  signum x = x
  fromInt x = True
f :: Num a => a -> a
f x = x + x
'''


class TestIssue316(cytest.TestCase):
  def compile_interactive(self, scan, header):
    code = r'''
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
table = interp.sigtable
published, scanned = threading.Event(), threading.Event()
real_compile = curry.toolchain.str2module

def pause(*args, **kwds):
  result = real_compile(*args, **kwds)
  assert result[0] is interp.modules['Interactive_']
  # The compiler did not need to scan instances to publish this module.
  assert table._entry(result[0]).instances is None
  published.set()
  assert scanned.wait(60), 'instance reader did not finish'
  return result

def compile():
  if header:
    return curry.compile('module Interactive_ where\n' + source)
  return curry.compile(source, name='Interactive_')

def read():
  assert published.wait(60), 'compiler did not publish'
  try:
    instance = table.instance('Prelude.Num', 'Prelude.Bool')
    assert instance.modulename == 'Interactive_'
  finally:
    scanned.set()

if scan:
  with mock.patch.object(curry.toolchain, 'str2module', pause):
    module, _ = together(compile, read)
else:
  module = compile()
  assert table._entry(module).instances is None

# Exercise selection before the registry assertion: the old implementation
# raises ModuleLookupError after a scan, NoInstanceError without a scan.
term = module.f(True)
assert curry.typeof(term) == 'Bool'
assert curry.eval(term).one() is True
assert curry.modules['Interactive_'] is module
try:
  compile()
except curry.ModuleExistsError:
  pass
else:
  raise AssertionError('explicit module name was silently reused')
print('ok')
'''
    proc = cytest.run_in_subprocess(
        CHILD + 'source = %r\nscan = %r\nheader = %r\n'
        % (SOURCE, scan, header) + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_named_module_without_scan(self):
    self.compile_interactive(False, False)

  def test_header_module_without_scan(self):
    self.compile_interactive(False, True)

  def test_instance_scan_before_compile_returns(self):
    self.compile_interactive(True, False)


if __name__ == '__main__':
  unittest.main()
