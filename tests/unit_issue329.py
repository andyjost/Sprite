'''Issue #329: optimized code records its indirect symbol dependencies.'''
import cytest # from ./lib; must be first
from curry import config
import json
import pathlib
import tempfile
import unittest


def constant_modules(constants):
  '''Owners of symbolic references and implicit runtime literal references.'''
  owners = set()
  for value in constants:
    kind = value[0]
    if kind in ('R', 'T'):
      owners.add(value[1])
    elif kind == 'P':
      # Partial constants hold a nested ('R', module, name), then arity.
      owners.update(constant_modules([value[1]]))
    elif kind in ('I', 'C', 'F', 'S', 'V'):
      # S carries text, not a symbol triple: MAKE_STRING/RET_STRING use
      # Prelude._biString. The other literal kinds also use Prelude tables.
      owners.add('Prelude')
    else:
      raise AssertionError('unexamined bytecode constant kind: %r' % kind)
  return owners


def missing_bytecode_imports(imodule, resolver, constants=None):
  '''Ask the emitter, independently of the optimizer's reference walk.'''
  from curry.backends.cxx import bytecode
  from curry.icurry import IBuiltin
  if constants is None:
    constants = []
  for fun in imodule.functions.values():
    if not isinstance(fun.body, IBuiltin):
      constants.extend(bytecode.compile_function(fun, resolver).consts)
  return constant_modules(constants) - set(imodule.imports) - {imodule.fullname}


def missing_cxx_imports(interp, imodule):
  '''Compare actual symbol/type import calls with the emitted // IMPORTS.'''
  from curry.backends.cxx.compiler import CxxCompiler
  compiler = CxxCompiler(interp, imodule)
  owners = set()
  def observe(method):
    def imported(symbol):
      # String dispatch resolves to an ISymbol and calls this hook again.
      # Use its owner: a local function name can itself contain dots.
      if not isinstance(symbol, str):
        owners.add(symbol.modulename)
      return method(symbol)
    return imported
  compiler.importSymbol = observe(compiler.importSymbol)
  compiler.importDataType = observe(compiler.importDataType)
  target = compiler.compile()
  imports, = [line[len('// IMPORTS: '):].split()
              for line in target['.header'] if line.startswith('// IMPORTS: ')]
  return owners - set(imports) - {imodule.fullname}


FIRST = 'module Dep329 where\ndata Color = Red | Blue\n'
SECOND = 'module Dep329 where\ndata Color = Blue | Red\n'
MID = '''module Mid329 where
import Dep329
class Pick a where
  pick :: a -> Bool -> Bool
  pick _ b = case make b of { Red -> True; Blue -> False }
instance Pick Bool where
make :: Bool -> Color
make True = Red
make False = Blue
'''
TOP = '''module Top329 where
import Mid329
chooseTop :: Bool -> Bool
chooseTop b = pick True b
makeTop :: Bool
makeTop = True
'''
ACCEPT = '''accept :: Color -> Bool -> Bool
accept color b = if b then accept color False
                 else case color of { Red -> True; Blue -> False }
'''
CHILD = '''
import cytest, curry, json, pathlib
from unittest import mock
from curry.backends.cxx import image, bytecode
from curry.objects.handle import getHandle
from curry.toolchain import _loadcurry
from unit_issue329 import missing_bytecode_imports, missing_cxx_imports
curry.reset(interpret='all', jit='off')
curry.path.insert(0, str(root))
source = root / 'Top329.curry'
emitted_modules = []
original_write = image._write
def checked_write(owner, raw, *args, **kwds):
  if raw.fullname == 'Top329':
    missing = missing_bytecode_imports(raw, image.Resolver(owner, raw))
    assert not missing, ('bytecode imports', sorted(missing))
    emitted_modules.append((owner, raw))
  return original_write(owner, raw, *args, **kwds)
image._write = checked_write
'''


class TestIssue329(cytest.TestCase):
  def check_prelude_before(self, imports):
    # Front end 2.0.0 keeps Prelude in these fixtures' source imports.
    if config.frontend_version() == '2.0.0':
      self.assertIn('Prelude', imports)
    else:
      self.assertNotIn('Prelude', imports)

  def fixture(self, root, mid=MID, top=TOP):
    for name, text in [('Dep329', FIRST), ('Mid329', mid), ('Top329', top)]:
      (root / (name + '.curry')).write_text(text, encoding='ascii')

  def child(self, root, code):
    prefix = 'import pathlib\nroot = pathlib.Path(%r)\n' % str(root)
    suffix = '''
for owner, emitted in emitted_modules:
  missing = missing_cxx_imports(owner, emitted)
  assert not missing, ('C++ imports', sorted(missing))
'''
    proc = cytest.run_in_subprocess(prefix + CHILD + code + suffix,
        120, address_space=2000000000)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    return proc.stdout

  def check_symbols(self, mid, top, kind):
    with tempfile.TemporaryDirectory() as directory:
      root = pathlib.Path(directory)
      self.fixture(root, mid, top)
      output = self.child(root, '''
records = []
source_imports = []
write = image._write
def writing(owner, raw, path, imports, builtins, registry, resolver):
  if raw.fullname == 'Top329':
    source_imports.extend(_loadcurry.loadicurry(raw.filename).imports)
    missing = missing_bytecode_imports(raw, resolver, records)
    assert not missing, ('bytecode imports', sorted(missing), records)
  return write(owner, raw, path, imports, builtins, registry, resolver)
with mock.patch.object(image, '_write', writing):
  top = curry.import_(source)
raw = getHandle(top).icurry
header = image.read(raw._loaded_generation.image)
print(json.dumps(dict(imports=list(header['imports']), constants=records,
                     source_imports=source_imports)))
''')
      result = json.loads(output)
      self.assertNotIn('Dep329', result['source_imports'])
      self.assertIn([kind, 'Dep329', 'Red'], result['constants'])
      self.assertIn('Dep329', result['imports'])

  def test_choice_references(self):
    from curry.icurry import types
    from curry.interpreter.optimize import referenced_symbols
    # Check the implicit reference independently of module import completion.
    body = types.IBlock([], [], types.IReturn(
        types.IOr(types.IVar(1), types.IVar(2))))
    self.assertEqual(referenced_symbols(body), {'Prelude.?'})

  def test_external_references(self):
    from curry.icurry import types
    from curry.interpreter.optimize import referenced_symbols
    # Unresolved externals emit this fallback; registered ones need no call.
    self.assertEqual(referenced_symbols(types.IExternal('Top329.external')),
                     {'Prelude.prim_error'})

  def test_string_references(self):
    from curry.icurry import types
    from curry.interpreter.optimize import referenced_symbols
    for expr in (types.IString('static'), types.ILit(types.IString('static'))):
      with self.subTest(expr=expr):
        self.assertEqual(referenced_symbols(expr), {'Prelude._biString'})

  def test_external_emission(self):
    with tempfile.TemporaryDirectory() as directory:
      self.child(pathlib.Path(directory), '''
from curry import icurry
interp = cytest.raw.interp()
curry.import_('Prelude')
# The source loader adds Prelude to external declarations. Use a synthetic
# module to check the optimizer's rule without that preexisting import.
raw = icurry.IModule('External329', [], [], [icurry.IFunction(
    'External329.external', 1, body=icurry.IExternal('External329.external'))])
assert not raw.imports
interp._optimize(raw)
constants = []
missing = missing_bytecode_imports(raw, image.Resolver(interp, raw), constants)
assert not missing, ('bytecode imports', sorted(missing), constants)
assert ('R', 'Prelude', 'prim_error') in constants, constants
assert raw.imports == ('Prelude',), raw.imports
assert not missing_cxx_imports(interp, raw)
''')

  def test_library_emitted_imports(self):
    with tempfile.TemporaryDirectory() as directory:
      output = self.child(pathlib.Path(directory), '''
from curry import config
from curry.toolchain import _filenames
interp = cytest.raw.interp()
library = pathlib.Path(config.system_curry_path())
names = []
for source in sorted(library.rglob('*.curry')):
  if not source.is_file() or '.curry' in source.relative_to(library).parts:
    continue
  name = '.'.join(source.relative_to(library).with_suffix('').parts)
  curry.import_(name)
  raw = _loadcurry.loadicurry(_filenames.icurryfilename(str(source)))
  curry.toolchain.mergebuiltins(raw, interp.backend)
  image.optimize(interp, raw)
  missing = missing_bytecode_imports(raw, image.Resolver(interp, raw))
  assert not missing, (name, 'bytecode imports', sorted(missing))
  missing = missing_cxx_imports(interp, raw)
  assert not missing, (name, 'C++ imports', sorted(missing))
  names.append(name)
print(json.dumps(names))
''')
      names = json.loads(output)
      self.assertEqual(len(names), 32)
      self.assertIn('Data.Hash', names)
      self.assertIn('Data.FloatBits', names)

  def test_inlined_choice(self):
    with tempfile.TemporaryDirectory() as directory:
      root = pathlib.Path(directory)
      self.fixture(root, '''module Mid329 where
pick :: a -> a -> a
pick x y = x
pick x y = y
''', '''module Top329 where
import Mid329
choose :: a -> a -> a
choose x y = pick y x
''')
      output = self.child(root, '''
constants = []
write = image._write
def writing(owner, raw, path, imports, builtins, registry, resolver):
  if raw.fullname == 'Top329':
    missing = missing_bytecode_imports(raw, resolver, constants)
    assert not missing, ('bytecode imports', sorted(missing), constants)
  return write(owner, raw, path, imports, builtins, registry, resolver)
with mock.patch.object(image, '_write', writing):
  top = curry.import_(source)
raw = getHandle(top).icurry
before = _loadcurry.loadicurry(raw.filename)
header = image.read(raw._loaded_generation.image)
print(json.dumps(dict(before=list(before.imports), after=list(raw.imports),
                     header=list(header['imports']), constants=constants)))
''')
      result = json.loads(output)
      self.check_prelude_before(result['before'])
      self.assertIn(['R', 'Prelude', '?'], result['constants'])
      self.assertIn('Prelude', result['after'])
      self.assertIn('Prelude', result['header'])

  def test_inlined_string(self):
    with tempfile.TemporaryDirectory() as directory:
      root = pathlib.Path(directory)
      self.fixture(root, '''module Mid329 where
data Box a = Box String a
pack :: a -> a -> Box a
pack x y = Box "static" x
''', '''module Top329 where
import Mid329
choose :: a -> a -> Box a
choose x y = pack y x
''')
      output = self.child(root, '''
constants = []
write = image._write
def writing(owner, raw, path, imports, builtins, registry, resolver):
  if raw.fullname == 'Top329':
    missing = missing_bytecode_imports(raw, resolver, constants)
    assert not missing, ('bytecode imports', sorted(missing), constants)
  return write(owner, raw, path, imports, builtins, registry, resolver)
with mock.patch.object(image, '_write', writing):
  top = curry.import_(source)
raw = getHandle(top).icurry
before = _loadcurry.loadicurry(raw.filename)
header = image.read(raw._loaded_generation.image)
prelude = getHandle(curry.modules['Prelude']).icurry
assert '_biString' not in prelude.functions
assert '_PyString' not in prelude.functions
print(json.dumps(dict(before=list(before.imports), after=list(raw.imports),
                     header=list(header['imports']), constants=constants)))
''')
      result = json.loads(output)
      self.check_prelude_before(result['before'])
      self.assertIn(['S', 'static'], result['constants'])
      self.assertIn('Prelude', result['after'])
      self.assertIn('Prelude', result['header'])

  def test_specialized_case_constructor(self):
    self.check_symbols(MID, TOP, 'T')

  def test_specialized_constructor_call(self):
    # Keep Color out of Top's inferred interface, and prevent accept from
    # inlining away the constructor argument before we inspect its import.
    mid = MID.replace(
        'case make b of { Red -> True; Blue -> False }',
        'case b of { True -> accept Red b; False -> accept Blue b }')
    self.check_symbols(mid + ACCEPT, TOP, 'R')

  def test_inlined_constructor_call(self):
    mid = MID + ACCEPT + 'wrapped :: Bool -> Bool\nwrapped b = accept Red b\n'
    top = TOP.replace('chooseTop b = pick True b', 'chooseTop b = wrapped b && b')
    self.check_symbols(mid, top, 'R')

  def test_public_replacement_image_in_fresh_process(self):
    with tempfile.TemporaryDirectory() as directory:
      root = pathlib.Path(directory)
      self.fixture(root)
      self.child(root, '''
mid = curry.import_('Mid329')
dep = curry.modules['Dep329']
old_mid = getHandle(mid).icurry
old_module = mid
assert curry.eval(mid.pick(True, True)).one() is True
curry.reset()
dep = curry.compile(%r, name='Dep329')
mid = curry.import_('Mid329')
assert curry.modules['Mid329'] is mid
assert mid is not old_module
try:
  old_module.pick
except curry.StaleError as error:
  assert "reset" in str(error)
else:
  raise AssertionError("old module remained usable")
assert getHandle(mid).icurry is not old_mid
recorded = dict(getHandle(mid).icurry._loaded_generation.imports)['Dep329']
assert recorded is getHandle(dep).icurry._loaded_generation
assert curry.eval(mid.pick(True, True)).one() is True
assert not pathlib.Path(image.filename(str(source))).exists()
top = curry.import_(source)
raw = getHandle(top).icurry
assert pathlib.Path(raw._loaded_generation.image) == pathlib.Path(image.filename(str(source)))
# Import rebuilds Mid, so specialization uses the new Dep generation.
value = curry.eval(top.chooseTop(top.makeTop)).one()
assert value is True, value
assert 'Dep329' not in _loadcurry.loadicurry(raw.filename).imports
header = image.read(raw._loaded_generation.image)
assert header['imports']['Dep329'] == image.generation_digest(recorded)
''' % SECOND)
      self.child(root, '''
# The public image was specialized against the text replacement. This
# process loads the original Dep source, so that image must be rebuilt.
public_image = pathlib.Path(image.filename(str(source)))
before = image.read(str(public_image))
assert 'Dep329' in before['imports'], before
top = curry.import_(source)
raw = getHandle(top).icurry
assert pathlib.Path(raw._loaded_generation.image) == public_image
assert any(emitted.fullname == 'Top329' for owner, emitted in emitted_modules)
after = image.read(str(public_image))
dep = getHandle(curry.modules['Dep329']).icurry._loaded_generation
assert after['imports']['Dep329'] == image.generation_digest(dep)
assert after['imports']['Dep329'] != before['imports']['Dep329']
assert curry.eval(top.chooseTop(top.makeTop)).one() is True
''')

  def test_old_route_image_is_rebuilt(self):
    with tempfile.TemporaryDirectory() as directory:
      root = pathlib.Path(directory)
      self.fixture(root)
      self.child(root, '''
top = curry.import_(source)
raw = getHandle(top).icurry
path = pathlib.Path(raw._loaded_generation.image)
data = path.read_bytes()
magic, version, size = image.PREFIX.unpack_from(data)
header = image.read(str(path))
# Route 11 allowed specialized case constructors without their import.
header['route'] = 11
header['imports'].pop('Dep329', None)
encoded = json.dumps(header, sort_keys=True, separators=(',', ':')).encode('ascii')
path.write_bytes(image.PREFIX.pack(magic, version, len(encoded)) + encoded + data[image.PREFIX.size + size:])
''')
      self.child(root, '''
writes = []
write = image._write
def writing(owner, raw, *args, **kwds):
  writes.append(raw.fullname)
  return write(owner, raw, *args, **kwds)
with mock.patch.object(image, '_write', writing):
  top = curry.import_(source)
assert 'Top329' in writes, writes
header = image.read(getHandle(top).icurry._loaded_generation.image)
assert header['route'] > 11, header
assert 'Dep329' in header['imports'], header
assert curry.eval(top.chooseTop(top.makeTop)).one() is True
''')


if __name__ == '__main__':
  unittest.main()
