'''Typed registry readers tolerate expression modules removed mid-lookup (#306).'''
import cytest # from ./lib; must be first
import unittest
from unit_free_threading import CHILD


class TestIssue306(cytest.TestCase):
  def removal(self, reader):
    code = r'''
from curry.typecheck import exprtype, instances
from curry.typecheck.errors import UnknownTypeConstructorError
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
module = curry.compile(''' + repr('''
module Reader306 where
f :: (Num a, Show a) => a -> String
f x = show (x + x)
''') + r''')
ready, resolving, removed, reached = (threading.Event() for _ in range(4))
local = threading.local()
temporary = []
environments = []
real_compile = curry.toolchain.str2module
real_interface = interp.sigtable.interface
owner = instances.InstanceEnv if reader == 'superclasses' else exprtype._Env
method = 'entry' if reader == 'entry' else reader
real_reader = getattr(owner, method)

def published(*args, **kwds):
  result = real_compile(*args, **kwds)
  temporary.append(result[1].name)
  assert temporary[0] in interp.modules
  ready.set()
  assert resolving.wait(60), 'reader did not reach its lookup'
  return result

def reading(self, *args, **kwds):
  local.active = True
  local.lookups = 0
  checking = reader == 'superclasses' and not reached.is_set()
  if checking:
    old_super, old_modules = self._super, self._modules
  try:
    result = real_reader(self, *args, **kwds)
    if checking:
      assert reached.is_set(), 'superclass lookup was not exercised'
      assert self._super is old_super and self._modules is old_modules
      assert 'Prelude.Num' in result['Prelude.Fractional']
      rebuilt = real_reader(self)
      assert rebuilt == result and rebuilt is not result
      assert self._super is rebuilt
      assert self._modules == tuple(interp.modules.copy())
      assert temporary[0] not in self._modules
      assert 'Prelude.Num' in rebuilt['Prelude.Fractional']
      environments.append(self)
    return result
  finally:
    local.active = False

def interface(name):
  if getattr(local, 'active', False) and name == temporary[0]:
    local.lookups += 1
    # entry first resolves the interface, then asks synonyms_of to resolve
    # the same name again. The latter must tolerate removal too.
    if local.lookups == (2 if reader == 'entry' else 1):
      reached.set()
      resolving.set()
      assert removed.wait(60), 'expression cleanup did not finish'
  return real_interface(name)

def writer():
  try:
    term = curry.parse('True')
    assert temporary[0] not in interp.modules
    return term
  finally:
    removed.set()

def observe():
  assert ready.wait(60), 'expression module was not published'
  try:
    if reader == 'superclasses':
      term = module.f(curry.anonymous)
      assert curry.typeof(term) == '[Char]'
      assert environments, 'superclass cache was not checked'
    else:
      annotation = 'Missing306.Type' if reader == 'searched' else 'Missing306'
      try:
        curry.free(type=annotation)
      except UnknownTypeConstructorError as error:
        assert 'Prelude' in str(error)
        assert temporary[0] not in str(error)
      else:
        raise AssertionError('unknown annotation was accepted')
  finally:
    resolving.set()

with mock.patch.object(curry.toolchain, 'str2module', published), \
     mock.patch.object(owner, method, reading), \
     mock.patch.object(interp.sigtable, 'interface', interface):
  together(observe, writer)
assert reached.is_set(), 'selected lookup was not exercised'
assert removed.is_set()
print('ok')
'''
    proc = cytest.run_in_subprocess(
        CHILD + 'reader = %r\n' % reader + code, 180, address_space=2 << 30)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_superclasses_during_expression_cleanup(self):
    self.removal('superclasses')

  def test_searched_during_expression_cleanup(self):
    self.removal('searched')

  def test_entry_synonyms_during_expression_cleanup(self):
    self.removal('entry')


if __name__ == '__main__':
  unittest.main()
