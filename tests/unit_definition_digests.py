"""Experimental identity of definitions, before any goal is evaluated."""
import cytest  # from ./lib; must be first
from collections import Counter
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import curry
from curry import icurry, inspect
from curry.objects import definitions as dd


def load(text, search='fair'):
  curry.reset(interpret='all', jit='off', search=search)
  return curry.compile(text, name='DigestTest')


def pair(item):
  return item.closure_digest, item.definition_digest


class TestDefinitionDigests(cytest.TestCase):
  def test_transitive_cross_module_and_generation(self):
    def snapshot(value, order):
      curry.reset(interpret='all', jit='off')
      with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sources = {
            'DigestLeaf': 'leaf :: Int\nleaf = %d' % value,
            'DigestMiddle': 'import DigestLeaf\nmiddle = leaf',
            'DigestTop': 'import DigestMiddle\ntop = middle'}
        for name, source in sources.items():
          (root / (name + '.curry')).write_text(
              'module %s where\n%s\n' % (name, source), encoding='ascii')
        curry.path.insert(0, directory)
        for name in order:
          curry.import_(name)
        symbol = curry.import_('DigestTop').top.symbol
        self.assertIn('DigestMiddle.middle', symbol.references)
        return pair(symbol)

    first = snapshot(1, [])
    self.assertEqual(first, snapshot(1, ['Prelude', 'DigestLeaf']))
    changed = snapshot(2, ['DigestMiddle'])
    self.assertNotEqual(first[0], changed[0])
    self.assertEqual(first[1], changed[1])

  def test_local_names_helpers_paths_and_search(self):
    stable = r'''
stable :: [Int] -> [Int]
stable xs = map (\x -> local x) xs where local x = x * 3
capsule x = set0 (x + 1)
'''
    other = 'other :: Int -> Int\nother x = x + 1\n'
    def snapshot(text, search='fair'):
      m = load('import Control.SetFunctions\n' + text, search)
      return pair(m.stable.symbol), pair(m.capsule.symbol)
    first = snapshot(other + stable)
    self.assertEqual(first, snapshot(other + stable, 'dfs'))
    self.assertEqual(first, snapshot('-- comment\n' + stable + other))
    self.assertEqual(first, snapshot(other + stable.replace('xs', 'values')))
    added = 'extra :: Int -> Int\nextra x = (\\y -> y + 2) x\n'
    self.assertEqual(first, snapshot(added + other + stable))
    self.assertEqual(first, snapshot(added + stable.replace('local', 'helper')))
    changed = snapshot(stable.replace('* 3', '* 4').replace('+ 1', '+ 2'))
    for before, after in zip(first, changed):
      self.assertNotEqual(before[0], after[0])
      self.assertNotEqual(before[1], after[1])

  def test_helper_disambiguation(self):
    source = r'''module DigestTest (f, g) where
f :: [Int] -> [Int]
f xs = map (\x -> x + 1) (map (\x -> x + 2) xs)
g x = g_CASE0 x
g_CASE0 x = x
'''
    m = load(source)
    defs = curry.info(m).definitions
    helpers = [defs[n] for n in m.f.symbol.references if '._#lambda' in n]
    self.assertEqual(len(helpers), 2)
    self.assertNotEqual(helpers[0].definition_digest, helpers[1].definition_digest)
    before = pair(m.g.symbol)
    after = pair(load(source.replace('g_CASE0 x = x', 'g_CASE0 x = id x')).g.symbol)
    self.assertEqual(before[1], after[1])  # private, but a source function
    self.assertNotEqual(before[0], after[0])

  def test_local_ids(self):
    def canonical(vid):
      block = icurry.IBlock([icurry.IVarDecl(vid)],
          [icurry.IVarAssign(vid, icurry.IVarAccess(0, [0]))],
          icurry.IReturn(icurry.IVar(vid)))
      return dd._record(icurry.IFunction('M.f', 1, body=icurry.IBody(block)), str)
    self.assertEqual(canonical(1), canonical(137))

  def test_recursion_and_visit_order(self):
    source = '''
f x = g x
g x = f (h x)
h x = x
loop x = loop x
'''
    def snapshot(text, order):
      info = curry.info(load(text))
      return {name: pair(info.symbols[name]) for name in order}
    first = snapshot(source, ['f', 'g', 'h', 'loop'])
    self.assertEqual(first, snapshot(source, ['loop', 'h', 'g', 'f']))
    self.assertEqual(first['f'][0], first['g'][0])
    self.assertNotEqual(first['f'][1], first['g'][1])
    changed = snapshot(source.replace('h x = x', 'h x = id x'), ['g', 'f', 'loop'])
    for name in ('f', 'g'):
      self.assertNotEqual(first[name][0], changed[name][0])
      self.assertEqual(first[name][1], changed[name][1])
    self.assertEqual(first['loop'], changed['loop'])

  def test_declarations(self):
    def snapshot(constructors):
      m = load('data Token = ' + constructors + '''
data Wrapper = W Token
make = A
match (A _) = True
match B = False
keep :: Token -> Token
keep x = x
''')
      info = curry.info(m)
      t = info.types['Token']
      self.assertEqual(pair(t), pair(info.symbols['A']))
      self.assertIn('DigestTest.Token', info.types['Wrapper'].references)
      self.assertIn('DigestTest.A', m.match.symbol.references)
      return (pair(t), info.types['Wrapper'].closure_digest,
              *(info.symbols[n].closure_digest for n in ('make', 'match', 'keep')))
    first = snapshot('A Int | B')
    for constructors in ('B | A Int', 'A Char | B'):
      changed = snapshot(constructors)
      self.assertNotEqual(first[0][1], changed[0][1])
      for before, after in zip(first, changed):
        self.assertNotEqual(before, after)

  def test_instance_dictionary(self):
    def snapshot(number):
      m = load('''
data Token = A | B
class Measure a where
  value :: a -> Int
instance Measure Token where
  value _ = %d
use :: Measure a => a -> Int
use x = value x
entry :: Token -> Int
entry x = use x
''' % number)
      info = curry.info(m)
      t = info.types['Token']
      dictionary, = [s for s in m.entry.symbol.references if '._inst#' in s]
      self.assertIn(dictionary, t.references)
      self.assertIn(dictionary, info.definitions)
      self.assertNotIn(info.definitions[dictionary].name, info.symbols)
      self.assertTrue(any('._impl#value#' in s for s in t.references))
      return pair(m.entry.symbol), pair(t)
    (closure, own), t = snapshot(1)
    (changed, same), u = snapshot(2)
    self.assertEqual(own, same)
    self.assertNotEqual(closure, changed)
    self.assertNotEqual(t[1], u[1])

  def test_caller_dictionaries(self):
    def snapshot(factor, boolean):
      curry.reset(interpret='all', jit='off')
      with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / 'DigestArea.curry').write_text('''module DigestArea where
class Area a where area :: a -> Int
total :: Area a => [a] -> Int
total xs = foldr (+) 0 (map area xs)
data Shape = Circle Int
instance Area Shape where area (Circle r) = %d * r
shapeTotal :: [Shape] -> Int
shapeTotal xs = total xs
''' % factor, encoding='ascii')
        (root / 'DigestOrphan.curry').write_text('''module DigestOrphan where
import DigestArea
instance Area Bool where area _ = %d
boolTotal :: [Bool] -> Int
boolTotal xs = total xs
''' % boolean, encoding='ascii')
        curry.path.insert(0, directory)
        orphan = curry.import_('DigestOrphan')
        area = curry.import_('DigestArea')
        self.assertIs(area.total.symbol.takes_dictionaries, True)
        self.assertIs(area.area.symbol.takes_dictionaries, True)
        self.assertIs(area.Circle.symbol.takes_dictionaries, False)
        def keys(module, wrapper, argument, expected):
          self.assertIs(wrapper.symbol.takes_dictionaries, False)
          self.assertEqual(list(curry.eval(area.total(argument))), [expected])
          self.assertEqual(list(curry.eval(wrapper(argument))), [expected])
          name, = [n for n in wrapper.symbol.references if '._inst#' in n]
          dictionary = curry.info(module).definitions[name]
          self.assertIs(dictionary.takes_dictionaries, False)
          return wrapper.symbol.closure_digest, dictionary.closure_digest
        return (area.total.symbol.closure_digest,
                curry.info(curry.import_('Prelude')).types['Bool'].closure_digest,
                keys(area, area.shapeTotal, [area.Circle(2)], 2 * factor),
                keys(orphan, orphan.boolTotal, [True], boolean))

    total, bool_type, shape, orphan = snapshot(3, 10)
    for factor, boolean in ((4, 10), (3, 11)):
      with self.subTest(factor=factor, boolean=boolean):
        entry, typ, local, remote = snapshot(factor, boolean)
        self.assertEqual(entry, total)
        self.assertEqual(typ, bool_type)
        for before, after, changed in ((shape, local, factor != 3),
                                       (orphan, remote, boolean != 10)):
          for old, new in zip(before, after):
            self.assertEqual(old != new, changed)

  def test_dictionary_reads(self):
    for size in (8, 32):
      m = load(''.join(
          'f%d :: (Eq a, Show a) => a -> String\nf%d x = if x == x then show x else ""\n'
          % (i, i) for i in range(size)))
      definitions = curry.info(m).definitions
      with patch.object(dd, '_takes_dictionaries', wraps=dd._takes_dictionaries) as check, \
           patch.object(dd, '_record', wraps=dd._record) as record:
        flagged = {name for name, sym in definitions.items() if sym.takes_dictionaries}
        self.assertEqual(flagged, {'DigestTest.f%d' % i for i in range(size)})
        self.assertEqual(check.call_count, len(definitions))
        record.assert_not_called()

  def test_compilation_and_staleness(self):
    m = load('data Token = A\nentry = A')
    info = curry.info(m)
    context = info.compilation
    self.assertIs(context, info.compilation)
    self.assertEqual(context.scheme, 'sprite-definitions-sha256-draft1')
    self.assertRegex(context.build_digest, '^[0-9a-f]{64}$')
    self.assertEqual(context.options, ())
    with self.assertRaises(AttributeError):
      context.route = 'other'
    with self.assertRaises(TypeError):
      info.definitions['DigestTest.entry'] = None
    symbol = info.definitions['DigestTest.entry']
    t = info.types['Token']
    before = pair(symbol)
    new = load('data Token = A | B\nentry = A')
    self.assertNotEqual(before[0], new.entry.symbol.closure_digest)
    with self.assertRaises(curry.StaleError):
      symbol.takes_dictionaries
    for item in (symbol, t):
      for field in ('definition_digest', 'closure_digest', 'references'):
        with self.assertRaises(curry.StaleError):
          getattr(item, field)
    for field in ('compilation', 'definitions'):
      with self.assertRaises(curry.StaleError):
        getattr(info, field)

  def test_missing_text(self):
    m = load('entry x = id x')
    entry = m.entry.symbol
    texts = getattr(m, '.icurry')._loaded_generation.texts
    with patch.dict(texts, {'.fint': b''}):
      with self.assertRaisesRegex(curry.DefinitionUnavailableError, 'DigestTest'):
        entry.definition_digest
    self.assertIn('Prelude.id', entry.references)
    # Simulate the inspection reader's documented bill-of-materials fallback.
    raw = getattr(curry.import_('Prelude'), '.icurry')
    with patch.object(inspect, 'geticurry', return_value=raw):
      with self.assertRaisesRegex(curry.DefinitionUnavailableError, 'Prelude'):
        entry.closure_digest
    self.assertRegex(entry.closure_digest, '^[0-9a-f]{64}$')

  def test_external_build_identity(self):
    def snapshot(build):
      curry.reset(interpret='all', jit='off')
      with patch.object(dd, '_build_digest', return_value=build):
        info = curry.info(curry.import_('Data.Hash'))
        self.assertEqual(info.compilation.build_digest, build)
        return (pair(info.symbols['xxh3_128Words']), pair(info.symbols['wordHashScheme']))
    first, pure = snapshot('a'*64)
    second, same = snapshot('b'*64)
    self.assertNotEqual(first[0], second[0])
    self.assertNotEqual(first[1], second[1])
    self.assertEqual(pure[1], same[1])

  def test_build_inputs_once(self):
    from curry.backends.cxx import toolchain
    # Catch new package sources here, without scanning the installation
    # (which may contain unrelated files) in the public API.
    root = Path(__file__).resolve().parents[1] / 'src' / 'python'
    sources = {p.relative_to(root).as_posix() for p in root.rglob('*.py')}
    covered = Counter(dd._BUILD_SOURCES)
    covered.update(Path(name).as_posix() for name, _ in toolchain.generator_files())
    covered['backends/cxx/curryrtbindings/__init__.py'] += 1
    self.assertEqual(covered, Counter(sources))
    self.addCleanup(dd._build_digest.cache_clear)
    def snapshot(size, bitcode='curryrt-helpers.bc', changed=None):
      dd._build_digest.cache_clear()
      reads = Counter()
      def source(path, mode):
        path = Path(path)
        reads[path] += 1
        return BytesIO((b'y' if changed and path.match(changed) else b'x') * size)
      with patch.object(dd, 'open', source, create=True), \
           patch.object(curry.config, 'jit_bitcode', return_value=bitcode), \
           patch.object(toolchain, 'generator_digest', return_value='generator') as generator, \
           patch.object(dd.hashlib, 'file_digest', wraps=dd.hashlib.file_digest) as hashed:
        build = dd._build_digest()
        for _ in range(size):
          self.assertEqual(dd._build_digest(), build)
        generator.assert_called_once_with()
        self.assertEqual(hashed.call_count, len(dd._BUILD_SOURCES) + 3 + (bitcode is not None))
        self.assertEqual(len(reads), hashed.call_count)
        self.assertEqual(set(reads.values()), {1})
        self.assertTrue({'image.py', 'bytecode.py', 'llvmjit.py', 'strings.py',
                         'procfork.py', 'windowsjob.py'} <= {p.name for p in reads})
        self.assertEqual(Path('curryrt-helpers.bc') in reads, bitcode is not None)
        return build
    for size in (16, 64):
      build = snapshot(size)
      self.assertNotEqual(build, snapshot(size, bitcode=None))
      for name in ('image.py', 'bytecode.py', 'llvmjit.py', 'curryrt-helpers.bc', 'strings.py',
                   'generic/currylib/prelude.py', 'generic/currylib/setfunctions.py',
                   'generic/currylib/stream.py', 'generic/eval/control.py',
                   'generic/eval/evaluator.py', 'cxx/interface.py', 'cxx/loader.py',
                   'typecheck/defaulting.py', 'typecheck/instances.py', 'cxx/jit.py'):
        self.assertNotEqual(build, snapshot(size, changed=name))

  @unittest.skipUnless(curry.config.frontend_version() == '3.1.0', 'shipped Prelude')
  def test_pinned_prelude_roll_ups(self):
    # From 523bedb3. asTypeOf reaches const; none reaches an external.
    curry.reset(interpret='all', jit='off')
    definitions = curry.info(curry.import_('Prelude')).definitions
    for name, expected in (
        ('id', 'ac6623bbd1d43fc91fff87d2fa96130417751cf7eaf59db1f78f13658503d961'),
        ('const', '77981f08ef14296f66d92f590b481c656f8f2ebf6822410c758ae0f7f44b3e7d'),
        ('asTypeOf', 'f57968b1b75d51d66c6cc7fe238c4a69eb68023fb5f1c76512f593921dd5bacc')):
      self.assertEqual(definitions['Prelude.' + name].closure_digest, expected)

  def test_lazy_prelude(self):
    curry.reset(interpret='all', jit='off')
    p = curry.import_('Prelude')
    info = curry.info(p)
    first = p.id.symbol
    before = curry.stats()['steps']
    with patch.object(dd, '_record', wraps=dd._record) as record:
      self.assertRegex(first.closure_digest, '^[0-9a-f]{64}$')
      self.assertEqual([c.args[0].fullname for c in record.call_args_list
                        if isinstance(c.args[0], icurry.IFunction)], ['Prelude.id'])
      defs = info.definitions
      for f in defs.values():
        self.assertEqual(len(f.closure_digest), 64)
      for t in info.types.values():
        self.assertEqual(len(t.closure_digest), 64)
      calls = record.call_count
      for f in defs.values():
        pair(f)
      self.assertEqual(record.call_count, calls)
    self.assertEqual(before, curry.stats()['steps'])

  def test_linear_work(self):
    for size in (40, 160):
      # Two paths to the same child at every level. No dependency on Prelude.
      source = 'f0 x = x\n' + ''.join(
          'f%d x = f%d (f%d x)\n' % (i, i-1, i-1) for i in range(1, size))
      # Do not expand the doubling call tree in the compiler's inliner.
      curry.reset(interpret='all', jit='off', inline_budget=0)
      m = curry.compile(source, name='DigestWork')
      info = curry.info(m)
      counts = Counter()
      original = dd._Node.edges
      def edges(node):
        counts['nodes'] += 1
        for child in original(node):
          counts['edges'] += 1
          yield child
      with patch.object(dd._Node, 'edges', edges), \
           patch.object(dd, '_record', wraps=dd._record) as record, \
           patch.object(dd, '_digest', wraps=dd._digest) as digest:
        defs = info.definitions
        defs['DigestWork.f%d' % (size-1)].closure_digest
        for f in defs.values():
          pair(f)
          self.assertIs(defs, info.definitions)
        self.assertEqual(counts, {'nodes': size, 'edges': size-1})
        self.assertEqual(record.call_count, 2*size)  # ICurry and interface
        self.assertEqual(digest.call_count, 2*size)  # own and component

  def test_type_work(self):
    for size in (5, 20):
      m = load(''.join('data T%d = C%d\n' % (i, i) for i in range(size)))
      info = curry.info(m)
      types = list(info.types.values())
      with patch.object(dd, '_record', wraps=dd._record) as record:
        for t in types:
          t.definition_digest
          self.assertEqual(t.references, tuple(sorted(set(t.references))))
        calls = record.call_count
        for t in types:
          t.definition_digest
        self.assertEqual(record.call_count, calls)
        roots = Counter(type(c.args[0]) for c in record.call_args_list)
        self.assertEqual(roots[icurry.IDataType], size)
        self.assertEqual(roots[dd.fc.Type], size)
        self.assertEqual(roots[icurry.IFunction], len(info.definitions))


if __name__ == '__main__':
  unittest.main()
