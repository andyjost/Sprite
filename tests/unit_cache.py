import cytest # from ./lib; must be first
from cytest.logging import capture_log
from import_blocker import with_import_blocked
import curry
from curry import cache, config, toolchain
from curry.toolchain import _curry2icurry, _filenames, _frontend, _interfaces, _productcache, _system
from curry.utility.binding import binding
from unittest import mock
import contextlib, contextvars, importlib, json, os, re, shutil, sqlite3, tempfile, threading, unittest

SUBDIR = os.path.join('.curry', config.intermediate_subdir())

# A module with every kind of name the front end derives from the module
# name: qualified names, instance and superclass functions, a default method,
# local functions, and lambdas.  (An external function would need a runtime
# implementation to load; the rename test covers that name by hand.)  The
# type synonym reaches the Curry interface only.
MODULE_TEXT = '''
import Data.Maybe
type Pair = (Int, Int)
data T = A Int | B String
instance Show T where
  show (A n) = "A" ++ show n
  show (B s) = s
class Sized a where
  size :: a -> Int
  dflt :: a -> Int
  dflt _ = 0
class Show a => Pretty a where
  pretty :: a -> String
instance Sized T where
  size (A n) = n
  size (B s) = length s
instance Pretty T where
  pretty = show
f :: Int -> Int
f x = g x + h
  where g y = y * 2
        h = 1
mapf :: [Int] -> [Int]
mapf xs = map (\\y -> f y + 1) xs
main :: IO ()
main = putStrLn (show (A 1)) >> print (fromMaybe 0 (Just (size (B "ab"))))
'''

@contextlib.contextmanager
def cache_file(enabled=True):
  '''
  Binds SPRITE_CACHE_FILE to a new file in a temporary directory, or to the
  empty string, and resets the cache module.  The test starts with an empty
  cache and leaves no state behind.
  '''
  with tempfile.TemporaryDirectory() as tmpdir, contextlib.ExitStack() as stack:
    # reset invalidates cache generations; it leaves connections alive for
    # active slots. Close every fixture connection before removing its file.
    connect = sqlite3.connect
    def connection(*args, **kwds):
      return stack.enter_context(contextlib.closing(connect(*args, **kwds)))
    if cache.sqlite3 is not None:
      stack.enter_context(mock.patch.object(cache.sqlite3, 'connect', connection))
    value = os.path.join(tmpdir, 'cache.db') if enabled else ''
    with binding(os.environ, 'SPRITE_CACHE_FILE', value):
      cache.reset()
      try:
        yield value
      finally:
        cache.reset()

def frontend_tools():
  '''The programs of the routes from Curry to ICurry that are configured.'''
  return [t for t in (config.curry_frontend(), config.icurry_tool()) if t]

@contextlib.contextmanager
def frontend_calls():
  '''Collects the commands that run the Curry front end or icurry.'''
  calls = []
  pexec = _system.pexec
  tools = frontend_tools()
  def counting_pexec(cmd, *args, **kwds):
    if cmd[0] in tools:
      calls.append(cmd)
    return pexec(cmd, *args, **kwds)
  with mock.patch.object(_system, 'pexec', counting_pexec):
    yield calls

def icurry_text(module):
  '''The ICurry text of a module compiled from a string.'''
  filename = _filenames.icurryfilename(module.__file__)
  with open(filename, encoding='utf-8') as stream:
    return stream.read()

def interface_texts(module):
  '''
  The texts of the interface files beside the ICurry file of a module, by
  suffix.
  '''
  found = files(_filenames.icurryfilename(module.__file__))
  found.pop('.icy')
  return found

def files(icyfile):
  '''
  The texts of the ICurry file and of the interface files beside it, by
  suffix.  A missing file is left out.
  '''
  found = {}
  for suffix in ('.icy',) + cache.INTERFACE_SUFFIXES:
    filename = icyfile[:-len('.icy')] + suffix
    if os.path.exists(filename):
      found[suffix] = cytest.readfile(filename)
  return found

def write(path, text):
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, 'w', encoding='utf-8') as stream:
    stream.write(text)
  return path

def rows(cachefile):
  '''The (key, name, text, fint, icurry) rows of the ICurry cache.'''
  db = sqlite3.connect(cachefile)
  try:
    return db.execute(
        'SELECT key, name, text, fint, icurry FROM [%s] ORDER BY created'
            % cache.Curry2ICurryCache.TABLE
      ).fetchall()
  finally:
    db.close()


class TestRename(cytest.TestCase):
  '''The module name in an ICurry text.'''

  def test_rename_module(self):
    old, new = 'sprite__expression_1', 'sprite__interactive_42'
    # Every context the front end writes, and look-alikes that must stay: a
    # module whose name extends the old one, the Prelude, and the characters
    # of a string literal.
    template = (
        '(IProg "%(m)s" ["Prelude","Data.Maybe","%(o)s"] '
        '[(IDataType ("%(m)s","T",0) [(("%(m)s","A",0),1)])] '
        '[(IFunction ("%(m)s","_inst#Prelude.Show#%(m)s.T",0) 1 Public [0] '
        '(IFuncBody (IBlock [] [] (IReturn (ICCall ("Prelude",":",1) '
        '[(ILit (IChar \'s\')),(ICCall ("%(o)s","x",0) [])]))))),'
        '(IFunction ("%(m)s","_super#%(m)s.Pretty#Prelude.Show",1) 0 Public [] '
        '(IExternal "%(m)s.prim")),'
        '(IFunction ("%(m)s","_impl#show#Prelude.Show#%(m)s.T_CASE0",2) 1 '
        'Private [0] (IFuncBody (IBlock [] [] (IReturn (IFCall '
        '("%(m)s","f.g.2",3) [(IVar 1)])))))])\n'
      )
    other = old + '2'
    text = template % {'m': old, 'o': other}
    expected = template % {'m': new, 'o': other}
    self.assertEqual(cache.icurry_modulename(text), old)
    renamed = cache.rename_module(text, old, new)
    self.assertEqual(renamed, expected)
    self.assertEqual(cache.icurry_modulename(renamed), new)
    self.assertEqual(renamed.count(new), text.count(old) - text.count(other))
    self.assertEqual(renamed.count(other), text.count(other))
    # Renaming back gives the original text.
    self.assertEqual(cache.rename_module(renamed, new, old), text)
    self.assertIsNone(cache.icurry_modulename('not icurry'))

  def test_rename_interfaces(self):
    '''
    The same rule renames a FlatCurry interface, where the name follows a
    quote or a hash sign, and a Curry interface, which names its module in
    the header only.  A module whose name extends the old one stays.
    '''
    old, new = 'sprite__interactive_3', 'sprite__expression_9'
    other = old + '2'
    fint = (
        'Prog "%(m)s" ["Prelude","%(o)s"] [Type ("%(m)s","T") Public [] '
        '[Cons ("%(m)s","A") 1 Public [TCons ("Prelude","Int") []]],'
        'Type ("%(m)s","_Dict#Sized") Public [(0,KStar)] []] '
        '[Func ("%(m)s","_inst#Prelude.Show#%(m)s.T") 1 Public (FuncType '
        '(TCons ("Prelude","()") []) (TCons ("Prelude","_Dict#Show") '
        '[TCons ("%(m)s","T") []])) (Rule [] (Var 0)),'
        'Func ("%(m)s","_super#%(m)s.Pretty#Prelude.Show") 1 Public '
        '(TCons ("%(o)s","U") []) (Rule [] (Var 0))] []\n'
      )
    icurry = (
        'interface %(m)s where {\n'
        'import Prelude;\n'
        'import %(o)s;\n'
        'type Pair = (Prelude.Int, Prelude.Int);\n'
        'data T = A Prelude.Int;\n'
        'f 1 :: %(o)s.U -> Prelude.Int;\n'
        'instance Prelude.Show T {\n  show 1\n};\n'
        'hiding data Prelude.Int\n}'
      )
    for template in [fint, icurry]:
      text = template % {'m': old, 'o': other}
      expected = template % {'m': new, 'o': other}
      renamed = cache.rename_module(text, old, new)
      self.assertEqual(renamed, expected)
      self.assertEqual(cache.rename_module(renamed, new, old), text)
    # The header alone names the module of a Curry interface: the word
    # "interface" elsewhere is not a header.
    text = 'import %s;\n-- interface %s where\n' % (old, old)
    self.assertEqual(cache.rename_module(text, old, new), text)

  def test_anonymous_names(self):
    for name in ['sprite__interactive_0', 'sprite__expression_12']:
      self.assertTrue(config.is_anonymous_modname(name))
    for name in ['Prelude', 'Data.Maybe', 'hello', 'Or', 'sprite_expression_1']:
      self.assertFalse(config.is_anonymous_modname(name))


class TestKey(cytest.TestCase):
  '''The key of the ICurry cache follows the content of the sources.'''

  def setUp(self):
    self.tmpdir = tempfile.mkdtemp(prefix='cache-key-')
    self.addCleanup(shutil.rmtree, self.tmpdir)
    cache.reset()
    self.addCleanup(cache.reset)

  def key(self, relpath, text, currypath=(), options=(), tool=None):
    path = write(os.path.join(self.tmpdir, relpath), text)
    return cache.icurry_cache_key(path, currypath, options, tool)

  def test_frontend_version_is_part_of_the_key(self):
    keys = []
    for version in ('2.0.0', '3.1.0'):
      with mock.patch.object(config, 'frontend_version', return_value=version):
        keys.append(self.key('version/M.curry', 'f :: Int\nf = 1\n'))
    self.assertNotEqual(*keys)

  def test_installed_interfaces_are_part_of_the_key(self):
    '''Identical installed sources can have separately regenerated interfaces.'''
    system = os.path.join(self.tmpdir, 'system')
    stem = os.path.join(system, SUBDIR, 'Prelude')
    write(os.path.join(system, 'Prelude.curry'), 'module Prelude where\n')
    write(stem + '.fint', 'first')
    write(stem + '.icurry', 'types')
    with mock.patch.object(config, 'system_curry_path', return_value=system):
      before = self.key('src/M.curry', 'f = 1\n', [system])
      write(stem + '.fint', 'other')
      after = self.key('src/M.curry', 'f = 1\n', [system])
    self.assertNotEqual(before, after)

  def test_route_is_part_of_the_key(self):
    '''
    The key names the route from Curry to ICurry and carries the digest of
    its program and of the front-end flags; for the front end the digest
    covers the sources of the built-in translation too, for icurry the
    sources of the rewrite of the FlatCurry file.  So an entry written by
    one route is never served to the other, and new flags make a new key on
    either route.
    '''
    text = 'f :: Int\nf = 1\n'
    programs = {
        'frontend': config.curry_frontend(), 'icurry': config.icurry_tool()
      }
    digests = {}
    for tool in config.CURRY2ICURRY_TOOLS:
      digests[tool] = cache.frontend_digest(tool)
      self.assertEqual(len(digests[tool]), 64 if programs[tool] else 0, tool)
      # Memoized per route.
      self.assertEqual(cache.frontend_digest(tool), digests[tool])
    keys = {
        tool: self.key('route/M.curry', text, tool=tool)
            for tool in config.CURRY2ICURRY_TOOLS
      }
    self.assertNotEqual(keys['frontend'], keys['icurry'])
    # The default is the configured route.
    self.assertEqual(
        self.key('route/M.curry', text), keys[config.curry2icurry_tool()]
      )
    if programs['frontend'] is None:
      self.skipTest('the Curry front end is not configured')
    # New flags make a new digest, and so does a change to the translation.
    cache.reset()
    with mock.patch.object(config, 'frontend_flags', return_value='--other'):
      self.assertNotEqual(cache.frontend_digest('frontend'), digests['frontend'])
    cache.reset()
    with mock.patch.object(cache, 'PORT_DIR', self.tmpdir):
      self.assertNotEqual(cache.frontend_digest('frontend'), digests['frontend'])
    cache.reset()
    self.assertEqual(cache.frontend_digest('frontend'), digests['frontend'])
    # The icurry route translates the file that Sprite's run of the front
    # end wrote with the flags, so its digest covers them too.
    if programs['icurry'] is None:
      self.skipTest('icurry is not configured')
    cache.reset()
    with mock.patch.object(config, 'frontend_flags', return_value='--other'):
      self.assertNotEqual(cache.frontend_digest('icurry'), digests['icurry'])
    cache.reset()
    self.assertEqual(cache.frontend_digest('icurry'), digests['icurry'])

  def test_anonymous_name_is_not_part_of_the_key(self):
    text = 'f :: Int\nf = 1\n'
    key = self.key('one/sprite__interactive_0.curry', text)
    self.assertEqual(len(key), 64)
    self.assertEqual(key, self.key('two/sprite__expression_7.curry', text))
    # A changed text misses.
    self.assertNotEqual(
        key, self.key('three/sprite__interactive_0.curry', text + '\n')
      )

  def test_named_module_keeps_its_name(self):
    text = 'f :: Int\nf = 1\n'
    key = self.key('one/M.curry', text)
    # Another directory, the same key.
    self.assertEqual(key, self.key('two/M.curry', text))
    self.assertNotEqual(key, self.key('three/N.curry', text))
    self.assertNotEqual(
        key, self.key('four/M.curry', text, options=('--optvardecls',))
      )

  def test_imports_are_part_of_the_key(self):
    lib = os.path.join(self.tmpdir, 'lib')
    write(os.path.join(lib, 'A.curry'), 'a :: Int\na = 1\n')
    write(os.path.join(lib, 'B.curry'), 'import A\nb :: Int\nb = a\n')
    main = 'import B\nimport Nowhere\nmain :: Int\nmain = b\n'
    mainfile = os.path.join(self.tmpdir, 'app', 'Main.curry')
    key1 = self.key('app/Main.curry', main, currypath=[lib])
    # The closure holds the imports found in the path, two levels deep; the
    # Prelude and a module that is nowhere are left out.
    closure = cache.import_closure(mainfile, [lib])
    self.assertEqual(sorted(closure), ['A', 'B', 'Prelude'])
    # A change two imports away changes the key.
    write(os.path.join(lib, 'A.curry'), 'a :: Int\na = 2\n')
    key2 = self.key('app/Main.curry', main, currypath=[lib])
    self.assertNotEqual(key1, key2)
    # The same tree in another place gives the same key.
    other = os.path.join(self.tmpdir, 'elsewhere')
    for name in ['lib', 'app']:
      shutil.copytree(
          os.path.join(self.tmpdir, name), os.path.join(other, name)
        )
    key3 = cache.icurry_cache_key(
        os.path.join(other, 'app', 'Main.curry'), [os.path.join(other, 'lib')]
      )
    self.assertEqual(key2, key3)
    # The Prelude is an implicit import.
    write(os.path.join(lib, 'Prelude.curry'), '-- a Prelude\n')
    key4 = self.key('app/Main.curry', main, currypath=[lib])
    self.assertNotEqual(key2, key4)
    self.assertIn('Prelude', cache.import_closure(mainfile, [lib]))
    # A module beside the file is found without a path entry.
    write(
        os.path.join(self.tmpdir, 'app', 'Nowhere.curry'), 'n :: Int\nn = 0\n'
      )
    key5 = self.key('app/Main.curry', main, currypath=[lib])
    self.assertNotEqual(key4, key5)

  def test_dynamic_import_is_part_of_the_key(self):
    '''
    curry.compile prepends "import sprite__interactive_N" for a module given
    through its imports argument and puts the directory of that module first
    in the path.  The source of that module is part of the key: the same
    expression text against another module of the same name must miss.  The
    name of an anonymous module begins with a lowercase letter.
    '''
    dyn = os.path.join(self.tmpdir, 'dyn')
    module = os.path.join(dyn, 'sprite__interactive_0.curry')
    write(module, 'f :: Int -> Int\nf x = x + 1\n')
    text = (
        'import sprite__interactive_0\n'
        'compiled_expression :: String\n'
        'compiled_expression = show (f 3)\n'
      )
    key1 = self.key('one/sprite__expression_1.curry', text, currypath=[dyn])
    closure = cache.import_closure(
        os.path.join(self.tmpdir, 'one', 'sprite__expression_1.curry'), [dyn]
      )
    self.assertEqual(sorted(closure), ['Prelude', 'sprite__interactive_0'])
    write(module, 'f :: Int -> [Int]\nf x = [x, x]\n')
    key2 = self.key('two/sprite__expression_1.curry', text, currypath=[dyn])
    self.assertNotEqual(key1, key2)

  def test_hierarchical_dependency_keys(self):
    source = write(os.path.join(self.tmpdir, 'src', 'Parent', 'Leaf.curry'),
        'module Parent.Leaf where\nimport Leaf\nvalue = Leaf.value\n')
    dependency = write(os.path.join(self.tmpdir, 'deps', 'Leaf.curry'),
        'module Leaf where\nvalue = True\n')
    # The hierarchy root precedes the supplied path, including transitively.
    write(os.path.join(self.tmpdir, 'src', 'Helper.curry'),
        'module Helper where\nvalue = True\n')
    write(dependency, 'module Leaf where\nimport Helper\nvalue = Helper.value\n')
    path = [os.path.join(self.tmpdir, 'deps')]
    for closure in (cache.import_closure, _productcache.import_closure):
      imports = closure(source, path)
      self.assertEqual(imports['Leaf'].path, dependency)
      self.assertEqual(imports['Helper'].path,
          os.path.join(self.tmpdir, 'src', 'Helper.curry'))
    key = cache.icurry_cache_key(source, path)
    chain = _productcache.chain_digest(source, path)
    write(dependency, 'module Leaf where\nvalue = False\n')
    self.assertNotEqual(cache.icurry_cache_key(source, path), key)
    self.assertNotEqual(_productcache.chain_digest(source, path), chain)

  def test_import_scan(self):
    info = cache.SourceInfo('M.curry', (
        'module M where\n'
        'import qualified Data.Maybe as D\n'
        'import Data.List (nub)\n'
        'import Data.Maybe\n'
        "import Control.SetFunctions\n"
        '-- import Nope\n'
        'import sprite__interactive_0\n'
        'import hello\n'
        'important :: Int\n'
        'important = 1\n'
      ).encode('utf-8'))
    # Comments are skipped and duplicates drop.
    # A module name may begin with a lowercase letter.
    self.assertEqual(
        info.imports
      , [ 'Data.Maybe', 'Data.List', 'Control.SetFunctions'
        , 'sprite__interactive_0', 'hello'
        ]
      )
    self.assertEqual(len(info.digest), 64)


class TestSlot(cytest.TestCase):
  '''
  The cache slot without the front end.  A hand-written ICurry text stands for
  the front end's output.
  '''

  def setUp(self):
    self.stack = contextlib.ExitStack()
    self.addCleanup(self.stack.close)
    self.cachefile = self.stack.enter_context(cache_file())
    self.tmpdir = self.stack.enter_context(tempfile.TemporaryDirectory())

  def slot(self, name, text='f :: Int\nf = 1\n', subdir='src', **kwds):
    file_in = write(os.path.join(self.tmpdir, subdir, name + '.curry'), text)
    file_out = os.path.join(self.tmpdir, subdir, SUBDIR, name + '.icy')
    return cache.Curry2ICurryCache.Slot(file_in, file_out, **kwds)

  @staticmethod
  def products(name, version=''):
    '''
    The texts that stand for the output of the front end: the ICurry and the
    two interface files, by suffix.
    '''
    return {
        '.icy': '(IProg "%s" ["Prelude"] [] [])%s\n' % (name, version)
      , '.fint': 'Prog "%s" ["Prelude"] [] [] []%s\n' % (name, version)
      , '.icurry': 'interface %s where {\nimport Prelude%s\n}' % (name, version)
      }

  @staticmethod
  def convert(slot, products):
    '''Writes the products beside the output file of a slot and updates it.'''
    for suffix, content in products.items():
      write(slot.file_out[:-len('.icy')] + suffix, content)
    _interfaces.write(slot.file_out, slot.key_args[1])
    slot.update()

  def test_long_line_without_position(self):
    import subprocess
    import sys
    # A regression to retrying the whole suffix must not hang the runner.
    result = subprocess.run([sys.executable, '-c',
        "from curry import cache; "
        "assert list(cache.positioned_paths('x' * 100000)) == []"],
        capture_output=True, text=True, timeout=30)
    self.assertEqual(result.returncode, 0, result.stderr)

  def test_positioned_path_probe_budget(self):
    # Count filesystem questions, never elapsed time. Two positions share
    # one budget; the next line receives a new budget.
    line = 'word ' * 1000 + 'Other/Interactive_3 data/Dependency.curry:4:1'
    line += ' and Other/Second.curry:5:2'
    with mock.patch.object(cache.os.path, 'isfile', return_value=False) as probe:
      spans = list(cache.positioned_paths(line + '\n' + line))
    self.assertEqual(probe.call_count, 128)
    self.assertEqual([ (line + '\n' + line)[a:b] for a, b in spans],
        ['data/Dependency.curry', 'Other/Second.curry'] * 2)

  def test_compile_notes_shorten_spaced_positioned_paths(self):
    for separator in (('/', '\\') if os.name == 'nt' else ('/',)):
      with self.subTest(separator=separator):
        filename = write(os.path.join(self.tmpdir, 'Other',
            'Interactive_3 data', 'Dependency.curry'), '-- dependency\n')
        path = filename.replace(os.sep, separator)
        for quote in ('', "'", '"'):
          report = ('M.curry:1:1 Error: dependency\n'
              '    defined at ' + quote + path + quote + ':4:1\n')
          error = curry.CompileError(report)
          self.assertEqual(error.__notes__,
              ['    defined at ' + quote + 'Dependency.curry' + quote + ':4:1'])

  def test_program_error_requires_diagnostic_header(self):
    for text in [
        'Internal error: while processing M.curry:1:1 Error: temporary resource failure',
        'M.curry:1:1 Warning: example M.curry:2:3 Error: quoted',
        'see "M.curry:1:1 Error: example"',
        'see (M.curry:1:1 Error: example)',
        'see https://example.org/M.curry:1:1 Error: example']:
      with self.subTest(text=text):
        self.assertFalse(cache.is_program_error(text))
        slot = self.slot('M', text='f = 1\n-- ' + text)
        error = curry.CompileError(text)
        error.stderr = text
        slot.update_error(error)
        self.assertEqual(rows(self.cachefile), [])

  def test_compile_notes_keep_prose_between_paths(self):
    for separator in (('/', '\\') if os.name == 'nt' else ('/',)):
      prefix = self.tmpdir.replace(os.sep, separator)
      relative = 'Other' + separator + 'Dep.curry:4:1'
      outside = separator + 'outside' + separator + 'Dep.curry:4:1'
      for second, shortened in [
          (relative, relative), (outside, outside),
          (prefix + separator + 'Dep.curry:4:1', 'Dep.curry:4:1')]:
        with self.subTest(separator=separator, second=second):
          body = '    ' + prefix + separator + 'log refers to ' + second
          error = curry.CompileError('M.curry:1:1 Error: dependency\n' + body)
          self.assertEqual(error.__notes__, ['    log refers to ' + shortened])
      body = ('    ' + prefix + separator + 'One.curry:2:3 and '
          + prefix + separator + 'Two.curry:4:1')
      error = curry.CompileError('M.curry:1:1 Error: dependency\n' + body)
      self.assertEqual(error.__notes__, ['    One.curry:2:3 and Two.curry:4:1'])

  def test_compile_notes_missing_spaced_path_keeps_legacy_text(self):
    filename = write(os.path.join(self.tmpdir, 'Other',
        'Interactive_3 data', 'Dependency.curry'), '-- dependency\n')
    os.unlink(filename)
    for separator in (('/', '\\') if os.name == 'nt' else ('/',)):
      path = filename.replace(os.sep, separator)
      for quote in ('', "'", '"'):
        with self.subTest(separator=separator, quote=quote):
          body = '    defined at ' + quote + path + quote + ':4:1'
          error = curry.CompileError('M.curry:1:1 Error: dependency\n' + body)
          self.assertEqual(error.__notes__, ['    defined at ' + quote
              + 'Interactive_3 data' + separator + 'Dependency.curry' + quote + ':4:1'])

  def test_compile_notes_without_spaced_candidate_make_no_probe(self):
    with mock.patch.object(cache.os.path, 'isfile', return_value=False) as probe:
      error = curry.CompileError('M.curry:1:1 Error: dependency\n'
          '\tM.curry:2:1\n    "M.curry":3:1')
    self.assertEqual(error.__notes__, ['\tM.curry:2:1\n    "M.curry":3:1'])
    self.assertEqual(probe.call_count, 0)

  def test_compile_notes_use_replay_probe_budget(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    # A drive colon discards preceding prose candidates. Keep this relative
    # so both platforms must spend the budget before reaching the real file.
    path = write(os.path.join('Other', 'My data', 'Dependency.curry'),
        '-- dependency\n')
    line = '    ' + 'word ' * 1000 + path + ':4:1'
    # Both note lines exhaust the shared helper's budget before this file.
    with mock.patch.object(cache.os.path, 'isfile', wraps=os.path.isfile) as probe:
      error = curry.CompileError('M.curry:1:1 Error: dependency\n'
          + line + '\n' + line)
    # The basename-only header needs no filesystem question.
    self.assertEqual(probe.call_count, 128)
    expected = line
    self.assertEqual(error.__notes__, [expected + '\n' + expected])

  def test_compile_notes_drive_colon_resets_probe_candidates(self):
    import ntpath
    # Simulate Windows string handling without asking the local filesystem.
    root = r'C:\Temp'
    filename = root + r'\Other\Interactive_3 data\Dependency.curry'
    with mock.patch.object(os, 'path', ntpath), \
        mock.patch.object(os, 'sep', '\\'), \
        mock.patch.object(os, 'name', 'nt'), \
        mock.patch.object(os, 'getcwd', return_value=root), \
        mock.patch.object(tempfile, 'gettempdir', return_value=root), \
        mock.patch.object(config, 'installed_path', return_value=root), \
        mock.patch.object(ntpath, 'realpath', side_effect=lambda path: path), \
        mock.patch.object(ntpath, 'isfile',
            side_effect=lambda path: path == filename) as probe:
      for separator in ('/', '\\'):
        with self.subTest(separator=separator):
          path = filename.replace('\\', separator)
          line = '    ' + 'word ' * 1000 + path + ':4:1'
          probe.reset_mock()
          error = curry.CompileError('M.curry:1:1 Error: dependency\n'
              + line + '\n' + line)
          self.assertEqual(probe.call_count, 2)
          self.assertEqual(probe.call_args_list,
              [mock.call(filename), mock.call(filename)])
          expected = '    ' + 'word ' * 1000 + 'Dependency.curry:4:1'
          self.assertEqual(error.__notes__, [expected + '\n' + expected])
          self.assertEqual([line[a:b] for a, b in cache.positioned_paths(line)],
              [path])
          self.assertEqual(cache.rename_in_message(line,
              'Interactive_3', 'Interactive_4'), line)
          self.assertTrue(cache.is_program_error(path + ':4:1 Error: dependency'))

  def test_compile_notes_keep_non_native_prefix(self):
    if os.name == 'nt':
      self.skipTest('POSIX separator spelling')
    with mock.patch.object(tempfile, 'gettempdir', return_value='/tmp'):
      for body in [r'    see \tmp\file.txt', r'    see \tmp\Dep.curry:4:1']:
        with self.subTest(body=body):
          error = curry.CompileError('M.curry:1:1 Error: dependency\n' + body)
          self.assertEqual(error.__notes__, [body])

  def test_tab_only_path_keeps_legacy_diagnostic_behavior(self):
    path = '/tmp/Other/My\tdata/Dependency.curry'
    with self.subTest(consumer='recognition'):
      self.assertFalse(cache.is_program_error(path + ':4:1 Error: dependency'))
    with self.subTest(consumer='notes'), \
        mock.patch.object(tempfile, 'gettempdir', return_value='/tmp'):
      error = curry.CompileError('M.curry:1:1 Error: dependency\n    ' + path + ':4:1')
      self.assertEqual(error.__notes__, ['    My\tdata/Dependency.curry:4:1'])

  def test_positioned_path_budget_exhausted_before_existing_path(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    path = 'Other/Interactive_3 data/Dependency.curry'
    write(path, '-- dependency\n')
    line = 'word ' * 63 + 'A.curry:1:1 then ' + path + ':4:1'
    with mock.patch.object(cache.os.path, 'isfile', wraps=os.path.isfile) as probe:
      spans = list(cache.positioned_paths(line))
    self.assertEqual(probe.call_count, 64)
    self.assertEqual([line[a:b] for a, b in spans],
        ['A.curry', 'data/Dependency.curry'])
    self.assertEqual(cache.rename_in_message(line, 'Interactive_3', 'Interactive_4'),
        line.replace('Interactive_3 data', 'Interactive_4 data'))

  def test_positioned_path_budget_unsaturated(self):
    line = 'at Missing/One.curry:1:1 and Missing/Two.curry:2:3'
    with mock.patch.object(cache.os.path, 'isfile', return_value=False) as probe:
      spans = list(cache.positioned_paths(line))
    self.assertEqual(probe.call_count, 5)
    self.assertEqual([line[a:b] for a, b in spans],
        ['Missing/One.curry', 'Missing/Two.curry'])

  def test_spaced_only_error_is_cached(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    write('Other/My data/Dependency.curry', '-- dependency\n')
    stderr = 'Other/My data/Dependency.curry:4:1 Error: dependency\n'
    stats = dict(cache.Curry2ICurryCache.stats)
    slot = self.slot('M')
    err = curry.CompileError(stderr)
    err.stderr = stderr
    slot.update_error(err)
    self.assertEqual(len(rows(self.cachefile)), 1)
    self.assertEqual(self.slot('M').error, stderr)
    self.assertEqual(cache.Curry2ICurryCache.stats,
        {'hit': stats['hit'] + 1, 'miss': stats['miss'] + 1})

  def test_missing_spaced_only_error_is_not_cached(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    stderr = 'Other/My data/Dependency.curry:4:1 Error: dependency\n'
    slot = self.slot('M')
    err = curry.CompileError(stderr)
    err.stderr = stderr
    slot.update_error(err)
    self.assertEqual(rows(self.cachefile), [])
    self.assertIsNone(self.slot('M').error)

  def test_issue417_quoted_spaced_header_two_misses(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    for separator in ('/', '\\'):
      for quote in ("'", '"'):
        with self.subTest(separator=separator, quote=quote):
          native = write(os.path.join('Other', 'Interactive_3 data',
              'Dependency.curry'), '-- dependency\n')
          path = native.replace(os.sep, separator)
          source = 'f=x\n-- quoted header ' + repr((separator, quote))
          stats = dict(cache.Curry2ICurryCache.stats)
          first = self.slot('Interactive_3', text=source)
          report = quote + path + quote + ':4:1-4:2 Error: Interactive_3\n'
          self.assertEqual([report[a:b] for a, b in cache.positioned_paths(report)],
              [path])
          self.assertFalse(cache.is_program_error(report))
          err = curry.CompileError(report)
          err.stderr = report
          first.update_error(err)
          stored = first.db.execute('SELECT error FROM [%s] WHERE key=?' %
              cache.Curry2ICurryCache.TABLE, (first.key,)).fetchone()
          self.assertIsNone(stored)
          second = self.slot('Interactive_4', text=source)
          self.assertIsNone(second.error)
          self.assertEqual(cache.Curry2ICurryCache.stats,
              dict(stats, miss=stats['miss'] + 2))

  def test_issue417_quoted_input_path_relocation(self):
    # #422: front ends 3.1.0 and 2.0.0 stop at the input failure or the
    # positioned program error; the probed I/O reports are never cached.
    # This constructed combination pins the existing behavior, not a report
    # either front end emitted: only the positioned input path is rebound.
    stats = dict(cache.Curry2ICurryCache.stats)
    first = self.slot('Interactive_3', text='f=x\n', subdir='first data')
    report = (first.file_in + ':2:3 Error: undefined in Interactive_3\n'
        'Error:\n    Missing file "' + first.file_in + '"\n')
    self.assertTrue(cache.is_program_error(report))
    err = curry.CompileError(report)
    err.stderr = report
    first.update_error(err)
    stored = first.db.execute('SELECT error FROM [%s] WHERE key=?' %
        cache.Curry2ICurryCache.TABLE, (first.key,)).fetchone()
    self.assertEqual(json.loads(stored[0])['stderr'], report)
    second = self.slot('Interactive_4', text='f=x\n', subdir='second data')
    self.assertEqual(cache.Curry2ICurryCache.stats,
        {'hit': stats['hit'] + 1, 'miss': stats['miss'] + 1})
    expected = report.replace(first.file_in + ':2:3',
        second.file_in + ':2:3').replace(
        'undefined in Interactive_3', 'undefined in Interactive_4')
    self.assertEqual(second.error, expected)

  def assert_frontend_failure_not_cached(self, kind, reports):
    # Reports observed with front ends 3.1.0 and 2.0.0, for anonymous text
    # and module files. Keep their whitespace, including width-based wraps;
    # substitute paths only. No OS permission tricks are needed to pin the
    # cache's decision on these actual diagnostics on every platform.
    for index, report in enumerate(reports):
      with self.subTest(kind=kind, variant=index):
        source = 'main = True\n-- issue422 %s %d\n' % (kind, index)
        stats = dict(cache.Curry2ICurryCache.stats)
        first = self.slot('Interactive_3', text=source, subdir='first data')
        stderr = report.format(input=first.file_in, target=first.file_in[:-6],
            product=os.path.join(os.path.dirname(first.file_in), '.curry'))
        self.assertFalse(cache.is_program_error(stderr))
        err = curry.CompileError(stderr)
        err.stderr = stderr
        first.update_error(err)
        self.assertEqual(rows(self.cachefile), [])
        second = self.slot('Interactive_4', text=source, subdir='second data')
        self.assertIsNone(second.error)
        self.assertEqual(cache.Curry2ICurryCache.stats,
            dict(stats, miss=stats['miss'] + 2))

  def test_issue422_missing_import_is_not_cached(self):
    self.assert_frontend_failure_not_cached('missing_import', [
        '\n{input}:2:8-2:16 Error:\n'
        '    Interface for module Absent422 not found\n'
        '   | \n 2 | import Absent422\n   |        ^^^^^^^^^\n'])

  def test_issue422_unreadable_source_is_not_cached(self):
    self.assert_frontend_failure_not_cached('unreadable', [
        '\nError:\n    Missing file: {input}\n',
        '\nError:\n    Missing file:\n    {input}\n'])

  def test_issue422_removed_source_is_not_cached(self):
    self.assert_frontend_failure_not_cached('removed', [
        '\nError:\n    Missing file "{target}"\n',
        '\nError:\n    Missing\n    file\n    "{target}"\n'])

  def test_issue422_source_directory_is_not_cached(self):
    self.assert_frontend_failure_not_cached('directory', [
        '\nError:\n    Missing file "{target}"\n',
        '\nError:\n    Missing\n    file\n    "{target}"\n'])

  def test_issue422_unwritable_products_are_not_cached(self):
    self.assert_frontend_failure_not_cached('unwritable', [
        'curry-frontend: {product}/pakcs-3.10.0/Interactive_3.icurry: '
        'withFile: permission denied (Permission denied)\n',
        'pakcs-frontend: {product}/pakcs-3.4.1/Interactive_3.icurry: '
        'openFile: permission denied (Permission denied)\n'])

  def test_issue422_modification_time_failure_is_not_cached(self):
    self.assert_frontend_failure_not_cached('mtime', [
        '\nError:\n    Could not inspect modification time of file\n'
        '    "{input}"\n'])

  def test_issue417_quoted_header_boundaries_windows(self):
    import ntpath
    for separator in ('/', '\\'):
      for root in ('Other', 'C:/Temp', '//server/share'):
        path = (root + '/My data/Dependency.curry').replace('/', separator)
        for quote in ("'", '"'):
          header = quote + path + quote + ':4:1 Error: dependency'
          for exists in (False, True):
            with self.subTest(path=path, quote=quote, exists=exists), \
                mock.patch.object(os, 'path', ntpath), \
                mock.patch.object(os, 'sep', '\\'), \
                mock.patch.object(ntpath, 'isfile', side_effect=lambda p:
                    exists and p == path.replace('/', '\\')):
              self.assertFalse(cache.is_program_error(header))
              self.assertFalse(cache.is_program_error('  ' + header))
              for bad in ('see ' + header, '(' + header + ')',
                  header.replace(quote + ':4', ':4'),
                  header.replace(quote + ':4', ('"' if quote == "'" else "'") + ':4'),
                  header.replace(' Error:', ' Warning:'),
                  header + '\n    Interface for module Absent not found',
                  'Error:\n    Missing file ' + quote + path + quote,
                  header.replace('My data', 'Mydata')):
                self.assertFalse(cache.is_program_error(bad), bad)

  def test_issue417_unresolved_rows_windows(self):
    import ntpath
    path = r'Other\Interactive_3 data\Dependency.curry'
    # Missing, removed and relative-to-another-cwd all give the same probe
    # answers; test_spaced_path_replay_uses_current_files exercises them natively.
    with mock.patch.object(os, 'path', ntpath), \
        mock.patch.object(os, 'sep', '\\'), \
        mock.patch.object(ntpath, 'isfile', return_value=False) as probe:
      for prefix in ('', 'word ' * 65):
        report = prefix + path + ':4:1 Error: dependency'
        self.assertEqual([report[a:b] for a, b in cache.positioned_paths(report)],
            [r'data\Dependency.curry'])
        self.assertEqual(cache.rename_in_message(report, 'Interactive_3',
            'Interactive_4'), report.replace('Interactive_3', 'Interactive_4'))
        self.assertFalse(cache.is_program_error(report))
      probe.side_effect = lambda p: p == path
      report = 'word ' * 64 + 'A.curry:1:1 then ' + path + ':4:1'
      self.assertEqual(cache.rename_in_message(report, 'Interactive_3',
          'Interactive_4'), report.replace('Interactive_3', 'Interactive_4'))

  def test_issue417_quoted_environment_errors_are_not_cached(self):
    path = write(os.path.join(self.tmpdir, 'My data', 'Dependency.curry'), '')
    # These are the front end's quoted forms (CurryBuilder), without a
    # source position. Even an existing file cannot make them cacheable.
    for message in ('Missing file', 'Unrecognized input',
                    'Could not inspect modification time of file'):
      with self.subTest(message=message):
        source = 'f=x\n-- ' + message
        report = '\nError:\n    ' + message + ' "' + path + '"\n'
        first = self.slot('Interactive_3', text=source)
        err = curry.CompileError(report)
        err.stderr = report
        first.update_error(err)
        self.assertEqual(rows(self.cachefile), [])
        self.assertIsNone(self.slot('Interactive_4', text=source).error)

  def test_issue398_missing_notes_windows(self):
    import ntpath
    root = r'C:\Temp'
    with mock.patch.object(os, 'path', ntpath), \
        mock.patch.object(os, 'sep', '\\'), \
        mock.patch.object(os, 'name', 'nt'), \
        mock.patch.object(os, 'getcwd', return_value=root), \
        mock.patch.object(tempfile, 'gettempdir', return_value=root), \
        mock.patch.object(config, 'installed_path', return_value=root), \
        mock.patch.object(ntpath, 'realpath', side_effect=lambda p: p), \
        mock.patch.object(ntpath, 'isfile', return_value=False):
      for separator in ('/', '\\'):
        for quote in ('', "'", '"'):
          path = (root + r'\Other\Interactive_3 data\Dependency.curry'
              ).replace('\\', separator)
          report = 'M.curry:1:1 Error: dependency\n    ' + quote + path + quote + ':4:1'
          self.assertEqual(curry.CompileError(report).__notes__, ['    ' + quote
              + 'Interactive_3 data' + separator + 'Dependency.curry' + quote + ':4:1'])

  def test_spaced_header_uses_existing_file(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    path = 'see M.curry'
    write(os.path.join(self.tmpdir, path), '-- dependency\n')
    for exists in (True, False):
      if not exists:
        os.unlink(path)
      with self.subTest(exists=exists):
        for indent in ('', '    ', '\t'):
          with self.subTest(indent=indent):
            self.assertEqual(cache.is_program_error(
                indent + path + ':4:1 Error: dependency'), exists)

  def test_spaced_header_uses_working_directory(self):
    write(os.path.join(self.tmpdir, 'source', 'My data', 'M.curry'),
        '-- dependency\n')
    stderr = 'My data/M.curry:4:1 Error: dependency'
    with contextlib.chdir(os.path.join(self.tmpdir, 'source')):
      self.assertTrue(cache.is_program_error(stderr))
    with contextlib.chdir(self.tmpdir):
      self.assertFalse(cache.is_program_error(stderr))

  def test_spaced_header_uses_replay_probe_budget(self):
    line = 'word ' * 1000 + 'Other/My data/Dependency.curry:4:1 Error: dependency'
    with mock.patch.object(cache.os.path, 'isfile', return_value=False) as probe:
      recognized = cache.is_program_error(line + '\n' + line)
    self.assertEqual(probe.call_count, 128)
    self.assertFalse(recognized)

  def test_miss_update_hit(self):
    stats = dict(cache.Curry2ICurryCache.stats)
    slot = self.slot('M')
    self.assertFalse(slot)
    self.assertFalse(os.path.exists(slot.file_out))
    products = self.products('M')
    self.convert(slot, products)
    self.assertEqual(
        [row[1:] for row in rows(self.cachefile)]
      , [('M', products['.icy'], products['.fint'], products['.icurry'])]
      )
    # The same text in another directory is a hit: the three files are
    # written beside each other.
    again = self.slot('M', subdir='other')
    self.assertTrue(again)
    self.assertEqual(files(again.file_out), products)
    with open(again.file_out + '.source') as stream:
      self.assertEqual(json.load(stream)['source'], _curry2icurry.source_digest(again.file_in))
    self.assertEqual(
        cache.Curry2ICurryCache.stats
      , {'hit': stats['hit'] + 1, 'miss': stats['miss'] + 1}
      )
    # Another text is a miss.
    self.assertFalse(self.slot('M', text='f :: Int\nf = 2\n'))

  def test_update_rejects_source_changed_during_compile(self):
    slot = self.slot('M', text='f = 1\n')
    write(slot.file_in, 'f = 2\n')
    self.convert(slot, self.products('M'))
    self.assertFalse(self.slot('M', text='f = 2\n'),
        'old output stored under edited source key')

  def test_update_rejects_dependency_changed_during_compile(self):
    dependency = os.path.join(self.tmpdir, 'B.curry')
    write(dependency, 'module B where\nf = 1\n')
    slot = self.slot('M', text='import B\nf = B.f\n', currypath=[self.tmpdir])
    write(dependency, 'module B where\nf = 2\n')
    self.convert(slot, self.products('M'))
    self.assertFalse(self.slot('M', text='import B\nf = B.f\n', currypath=[self.tmpdir]))

  def test_interrupted_hit_then_source_revert(self):
    first = self.slot('M', text='f = 1\n')
    self.convert(first, self.products('M', 'one'))
    self.assertTrue(self.slot('M', text='f = 1\n'))
    second = self.slot('M', text='f = 2\n', subdir='other')
    self.convert(second, self.products('M', 'two'))
    write_file = cache.write_file
    def interrupt(path, content):
      write_file(path, content)
      if path == first.file_out:
        raise RuntimeError('interrupted after ICurry rename')
    with mock.patch.object(cache, 'write_file', side_effect=interrupt):
      with self.assertRaisesRegex(RuntimeError, 'interrupted'):
        self.slot('M', text='f = 2\n')
    write(first.file_in, 'f = 1\n')
    self.assertFalse(_curry2icurry.source_matches(first.file_in, first.file_out),
        'old receipt certified mixed publication')

  def test_completion_checks_are_local_to_load_and_follow_identity(self):
    slot = self.slot('M')
    self.convert(slot, self.products('M'))
    self.assertTrue(self.slot('M'))
    check = _curry2icurry._source_matches
    @_curry2icurry.with_completion_checks
    def load():
      self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))
      self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))
    with mock.patch.object(_curry2icurry, '_source_matches', wraps=check) as checks:
      load()
      self.assertEqual(checks.call_count, 1)
      load()
      self.assertEqual(checks.call_count, 2, 'a later load reused completion')
      @_curry2icurry.with_completion_checks
      def changed_load():
        self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))
        with open(slot.file_out, 'rb') as stream:
          original = stream.read()
        # Atomic replacement invalidates even a same-size, same-time member.
        stamp = os.stat(slot.file_out)
        cache.write_file(slot.file_out, b'X' + original[1:])
        os.utime(slot.file_out, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertFalse(_curry2icurry.source_matches(slot.file_in, slot.file_out))
      changed_load()
      self.assertEqual(checks.call_count, 4)
    self.assertIsNone(_curry2icurry._load_completions.get())

  def test_completion_checks_expire_in_copied_context(self):
    slot = self.slot('M')
    self.convert(slot, self.products('M'))
    self.assertTrue(self.slot('M'))
    @_curry2icurry.with_completion_checks
    def load():
      self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))
      return contextvars.copy_context()
    with mock.patch.object(_curry2icurry, '_source_matches',
        wraps=_curry2icurry._source_matches) as checks:
      copied = load()
      self.assertEqual(checks.call_count, 1)
      self.assertTrue(copied.run(_curry2icurry.source_matches, slot.file_in, slot.file_out))
      self.assertEqual(checks.call_count, 2, 'expired context reused completion')
      copied.run(load)
      self.assertEqual(checks.call_count, 3, 'later load reused copied completion')

  def test_completion_checks_reject_inherited_thread_context(self):
    slot = self.slot('M')
    self.convert(slot, self.products('M'))
    self.assertTrue(self.slot('M'))
    results = []
    @_curry2icurry.with_completion_checks
    def child_load():
      results.append(_curry2icurry.source_matches(slot.file_in, slot.file_out))
      results.append(_curry2icurry.source_matches(slot.file_in, slot.file_out))
    @_curry2icurry.with_completion_checks
    def load():
      self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))
      def child():
        results.append(_curry2icurry.source_matches(slot.file_in, slot.file_out))
        child_load()
      # Explicit inheritance also exercises Python versions without Thread(context=).
      copied = contextvars.copy_context()
      thread = threading.Thread(target=copied.run, args=(child,))
      thread.start()
      thread.join()
      self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))
    with mock.patch.object(_curry2icurry, '_source_matches',
        wraps=_curry2icurry._source_matches) as checks:
      load()
      self.assertEqual(results, [True, True, True])
      self.assertEqual(checks.call_count, 3, 'thread reused its parent completion')

  def test_completion_receipt_checks_every_member(self):
    slot = self.slot('M')
    self.convert(slot, self.products('M'))
    self.assertTrue(self.slot('M'))
    self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))
    for suffix in ('.icy', '.fint', '.icurry', '.icy.imports'):
      path = slot.file_out[:-4] + suffix
      with self.subTest(suffix=suffix):
        with open(path, 'rb') as stream:
          original = stream.read()
        stamp = os.stat(path)
        with open(path, 'wb') as stream:
          stream.write(b'X' + original[1:])
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertFalse(_curry2icurry.source_matches(slot.file_in, slot.file_out))
        with open(path, 'wb') as stream:
          stream.write(original)
        self.assertTrue(_curry2icurry.source_matches(slot.file_in, slot.file_out))

  def test_hit_after_a_miss_on_a_reverted_text(self):
    '''
    Two versions of a source miss in turn; the first version, restored, hits.
    The files beside the ICurry are then the ones of the first version, while
    the front end's own copy, written at the second miss, still holds the
    second.  So a reader of the types must use the copies beside the ICurry.
    '''
    frontend_copy = os.path.join(
        self.tmpdir, 'src', '.curry', config.frontend_subdir(), 'M.fint'
      )
    v1, v2 = self.products('M', ' -- v1'), self.products('M', ' -- v2')
    slot = self.slot('M', text='f = 1\n')
    self.assertFalse(slot)
    self.convert(slot, v1)
    write(frontend_copy, v1['.fint'])
    slot = self.slot('M', text='f = 2\n')
    self.assertFalse(slot)
    self.convert(slot, v2)
    write(frontend_copy, v2['.fint'])
    self.assertEqual(files(slot.file_out), v2)
    slot = self.slot('M', text='f = 1\n')
    self.assertTrue(slot)
    self.assertEqual(files(slot.file_out), v1)
    self.assertEqual(cytest.readfile(frontend_copy), v2['.fint'])
    self.assertEqual(len(rows(self.cachefile)), 2)

  def test_missing_interface_is_null(self):
    '''
    An interface file that is missing or empty after a conversion is stored
    as NULL.  A hit then writes an empty file in its place, over a stale copy
    of another version, so a reader finds no type rather than a wrong one.
    '''
    slot = self.slot('M')
    products = self.products('M')
    self.convert(slot, {'.icy': products['.icy'], '.icurry': ''})
    self.assertEqual(
        [row[1:] for row in rows(self.cachefile)]
      , [('M', products['.icy'], None, None)]
      )
    stale = os.path.join(self.tmpdir, 'other', SUBDIR, 'M.fint')
    write(
        stale
      , 'Prog "M" ["Prelude"] [] [Func ("M","f") 0 Public (TVar 0) '
        '(Rule [] (Var 0))] []\n'
      )
    again = self.slot('M', subdir='other')
    self.assertTrue(again)
    self.assertEqual(
        files(again.file_out)
      , {'.icy': products['.icy'], '.fint': '', '.icurry': ''}
      )
    # The empty files count as present: the ICurry is not made again.
    self.assertFalse(_curry2icurry.icurry_is_stale(again.file_out))

  def test_old_format_rows_stay(self):
    '''The rows of an earlier key format stay in their own table, unread.'''
    slot = self.slot('M')
    old_table = 'curry2icurry_%d' % (cache.KEY_FORMAT - 1)
    db = sqlite3.connect(self.cachefile)
    with db:
      db.execute(
          'CREATE TABLE [%s](key TEXT PRIMARY KEY, name TEXT NOT NULL'
          ', text TEXT NOT NULL, error TEXT, created REAL)' % old_table
        )
      db.execute(
          'INSERT INTO [%s](key, name, text, created) VALUES(?, ?, ?, 0)'
              % old_table
        , (slot.key, 'M', '(IProg "M" ["Prelude"] [] [])\n')
        )
    db.close()
    self.assertFalse(self.slot('M'))
    self.convert(self.slot('M'), self.products('M'))
    self.assertTrue(self.slot('M'))
    db = sqlite3.connect(self.cachefile)
    try:
      self.assertEqual(
          db.execute('SELECT name FROM [%s]' % old_table).fetchall(), [('M',)]
        )
    finally:
      db.close()

  def test_anonymous_entry_is_renamed(self):
    text = (
        '(IProg "%(m)s" ["Prelude"] [] [(IFunction ("%(m)s","f",0) 0 Public []'
        ' (IFuncBody (IBlock [] [] (IReturn (ILit (IInt 1))))))])\n'
      )
    fint = (
        'Prog "%(m)s" ["Prelude"] [] [Func ("%(m)s","f") 0 Public '
        '(TCons ("Prelude","Int") []) (Rule [] (Var 0))] []\n'
      )
    icurry = 'interface %(m)s where {\nimport Prelude;\nf 0 :: Prelude.Int\n}'
    products = lambda name: {
        '.icy': text % {'m': name}, '.fint': fint % {'m': name}
      , '.icurry': icurry % {'m': name}
      }
    slot = self.slot('sprite__interactive_3')
    self.assertFalse(slot)
    self.convert(slot, products('sprite__interactive_3'))
    other = self.slot('sprite__expression_9')
    self.assertTrue(other)
    # The three files carry the new name.
    self.assertEqual(files(other.file_out), products('sprite__expression_9'))
    # The stored row keeps the first name.
    self.assertEqual(rows(self.cachefile)[0][1], 'sprite__interactive_3')

  def test_entry_of_another_module_is_ignored(self):
    def insert(key, name, text):
      db = sqlite3.connect(self.cachefile)
      with db:
        db.execute(
            'INSERT OR REPLACE INTO [%s](key, name, text, created) '
            'VALUES(?, ?, ?, 0)' % cache.Curry2ICurryCache.TABLE
          , (key, name, text)
          )
      db.close()
    # A named module under the key of another name.
    slot = self.slot('M')
    insert(slot.key, 'N', '(IProg "N" ["Prelude"] [] [])\n')
    with capture_log('curry.cache') as log:
      self.assertFalse(self.slot('M'))
    log.checkMessages(self, warning='ignoring a cache entry of module')
    # A named module under the key of an anonymous one.
    slot = self.slot('sprite__interactive_0')
    insert(slot.key, 'M', '(IProg "M" ["Prelude"] [] [])\n')
    with capture_log('curry.cache') as log:
      self.assertFalse(self.slot('sprite__interactive_0'))
    log.checkMessages(self, warning='ignoring a cache entry of module')
    # A packaged module matches on its last component.
    slot = self.slot('Maybe')
    insert(slot.key, 'Data.Maybe', '(IProg "Data.Maybe" ["Prelude"] [] [])\n')
    # Supply the valid provenance needed by the reader, independently of the
    # packaged-name matching this test exercises.
    slot.db.execute('UPDATE [%s] SET imports=? WHERE key=?' % cache.Curry2ICurryCache.TABLE,
        (_interfaces.encode(_interfaces.snapshot(['Prelude'],
            _interfaces.search_path(slot.file_in))), slot.key))
    slot.db.commit()
    self.assertTrue(self.slot('Maybe'))
    # A text without a module name is not stored.
    slot = self.slot('Q')
    write(slot.file_out, 'garbage\n')
    with capture_log('curry.cache') as log:
      slot.update()
    log.checkMessages(self, warning='no module name found')
    self.assertFalse(self.slot('Q'))

  def test_program_error_keeps_source_identity(self):
    first = self.slot('T', text='f=x\n', subdir='first')
    foreign = os.path.join(os.path.dirname(first.file_in), 'Other', 'T.curry')
    report = (first.file_in + ':2:3 Error: undefined\n    previous at ' +
        first.file_in + ':2:1\n' + foreign + ':4:1 Error: dependency\n')
    error = curry.CompileError(report)
    error.stderr = report
    first.update_error(error)
    second = self.slot('T', text='f=x\n', subdir='second')
    self.assertEqual(second.error, report.replace(first.file_in, second.file_in))
    self.assertIn(foreign + ':4:1', second.error)
    # A legacy raw error cannot identify the input file unambiguously.
    first.db.execute('UPDATE [%s] SET error=? WHERE key=?' % cache.Curry2ICurryCache.TABLE,
        (report, first.key))
    first.db.commit()
    self.assertIsNone(self.slot('T', text='f=x\n', subdir='third').error)

  def test_issue429_position_spellings_keep_foreign_paths(self):
    # Message.ppAs/Span.ppCompactSpan and Position.ppPosition, including
    # their column-zero forms. Foreign files may share the input's basename.
    for position in (':2:1', ':2:1-3:4', ':2', ':2-3', ', line 2.1', ', line 2'):
      with self.subTest(position=position):
        first = self.slot('Interactive_4293', text='f=x\n', subdir='one')
        foreign = write(os.path.join(self.tmpdir, 'foreign files',
            'Interactive_4293.curry'), 'f=x\n')
        report = (first.file_in + ':2:1 Error: duplicate\n    '
            + first.file_in + position + '\n    ' + foreign + position + '\n')
        error = curry.CompileError(report)
        error.stderr = report
        first.update_error(error)
        second = self.slot('Interactive_4294', text='f=x\n', subdir='two')
        self.assertEqual(second.error, report.replace(first.file_in, second.file_in))

  def test_issue429_complete_position_delimiters(self):
    # The five rows of the position inventory; exercise all range endpoints.
    # Comma positions retain this branch's delimiter rule.
    rows = [
        ((':2',), True), ((':2:3',), True)
      , ((':2-4', ':2:3-4', ':2-4:5', ':2:3-4:5'), True)
      , ((', line 2',), False), ((', line 2.3',), False)
      ]
    endings = ('', ' message', ': Error:', ': Warning:', "'", '"', ')', ',')
    continuations = ('/Dep.curry', '\\Dep.curry', '.backup', 'x')
    for positions, colon_end in rows:
      for position in positions:
        # One more component than this spelling permits, with no digit
        # backtracking to a shorter position.
        extra = ':6:7' if position in (':2', ':2-4', ':2:3-4') else ':6'
        for ending in endings + continuations + (extra,):
          recognized = ending in endings and (not ending.startswith(':') or colon_end)
          with self.subTest(position=position, ending=ending):
            first = self.slot('M', text='f=x\n', subdir='one')
            reference = first.file_in + position + ending
            with self.subTest(operation='scan'):
              self.assertEqual(
                  [reference[a:b] for a, b in cache.positioned_paths(reference)],
                  [first.file_in] if recognized else [])
            header = first.file_in + ':1:1 Error: duplicate\n'
            report = header + reference + '\n'
            error = curry.CompileError(report)
            error.stderr = report
            first.update_error(error)
            second = self.slot('M', text='f=x\n', subdir='two')
            expected = header.replace(first.file_in, second.file_in)
            expected += (reference.replace(first.file_in, second.file_in)
                if recognized else reference) + '\n'
            with self.subTest(operation='rebind'):
              self.assertEqual(second.error, expected)

  def test_issue429_notes_shorten_comma_positions(self):
    for position in (', line 2.1', ', line 2'):
      with self.subTest(position=position):
        path = write(os.path.join(self.tmpdir, 'source files', 'M.curry'), '')
        error = curry.CompileError('M.curry:1:1 Error: duplicate\n    '
            + path + position + '\n')
        self.assertEqual(error.__notes__, ['    M.curry' + position])

  def test_issue429_colon_directory_is_not_a_position(self):
    if os.name == 'nt':
      self.skipTest('a colon is not a Windows filename character')
    for suffix in (':23', ':23:45'):
      with self.subTest(suffix=suffix):
        # Compile the foreign file directly: the front end splits -i paths
        # at colons. Store its real error under the importing slot's identity.
        own = os.path.join(self.tmpdir, 'one', 'M.curry')
        foreign = write(os.path.join(own + suffix, 'Dep.curry'),
            'module Dep where\nf = missing\n')
        with cache_file(enabled=False), self.assertRaises(curry.CompileError) as cm:
          toolchain.curry2icurry(foreign, list(curry.path), quiet=True)
        first = self.slot('M', text='import Dep\n-- ' + suffix, subdir='one')
        first.update_error(cm.exception)
        replay = self.slot('M', text='import Dep\n-- ' + suffix, subdir='two').error
        self.assertIsNotNone(replay)
        with cache_file(enabled=False), self.assertRaises(curry.CompileError) as fresh:
          toolchain.curry2icurry(foreign, list(curry.path), quiet=True)
        self.assertIn(foreign, replay)
        self.assertEqual(replay, fresh.exception.report)

  def test_anonymous_error_keeps_foreign_paths(self):
    stats = dict(cache.Curry2ICurryCache.stats)
    first = self.slot('Interactive_3', text='f=x\n', subdir='first')
    self.assertIsNone(first.error)
    self.assertEqual(cache.Curry2ICurryCache.stats['miss'], stats['miss'] + 1)
    foreign = ('Other/Interactive_3.curry', 'Other\\Interactive_3.curry',
        'Other/Interactive_3/Dependency.curry',
        'Other/Interactive_3 data/Dependency.curry',
        'Other\\Interactive_3 data\\Dependency.curry',
        'Interactive_3 data/Other/Dependency.curry',
        'Other/Interactive_3 data.curry')
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    for path in foreign:
      write(path.replace('\\', '/'), '-- dependency\n')
    report = (first.file_in + ':2:3 Error: undefined in Interactive_3\n' +
        ''.join(path + ':4:1 Error: dependency\n    previous at ' + path +
            ':3:1\n' for path in foreign))
    error = curry.CompileError(report)
    error.stderr = report
    first.update_error(error)
    # A miss stores the diagnostic unchanged, including the foreign paths.
    stored = first.db.execute(
        'SELECT error FROM [%s] WHERE key=?' % cache.Curry2ICurryCache.TABLE,
        (first.key,)).fetchone()[0]
    self.assertEqual(json.loads(stored)['stderr'], report)
    second = self.slot('Interactive_4', text='f=x\n', subdir='second')
    self.assertEqual(cache.Curry2ICurryCache.stats['hit'], stats['hit'] + 1)
    expected = report.replace(first.file_in, second.file_in).replace(
        'undefined in Interactive_3', 'undefined in Interactive_4')
    self.assertEqual(second.error, expected)

  def test_module_word_before_positioned_path(self):
    for separator in ['/', '\\']:
      with self.subTest(separator=separator):
        first = self.slot('Interactive_3', text='f=x\n' + separator)
        path = 'Other' + separator + 'Dependency.curry'
        report = 'M.curry:2:3 Error: undefined in Interactive_3 at ' + path + ':4:1'
        error = curry.CompileError(report)
        error.stderr = report
        first.update_error(error)
        second = self.slot('Interactive_4', text='f=x\n' + separator)
        self.assertEqual(second.error, report.replace(
            'undefined in Interactive_3', 'undefined in Interactive_4'))

  def test_spaced_path_replay_uses_current_files(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    for separator in ['/', '\\']:
      for state in ['exists', 'missing', 'removed', 'other-cwd']:
        for quote in ['', "'", '"']:
          with self.subTest(separator=separator, state=state, quote=quote):
            native = os.path.join('Other', 'Interactive_3 data', 'Dependency.curry')
            if state != 'missing':
              write(native, '-- dependency\n')
            path = native.replace(os.sep, separator)
            source = 'f=x\n-- ' + repr((separator, state, quote))
            first = self.slot('Interactive_3', text=source)
            report = ('M.curry:2:3 Error: undefined in Interactive_3 at ' +
                quote + path + quote + ':4:1-4:2\n')
            error = curry.CompileError(report)
            error.stderr = report
            first.update_error(error)
            if state == 'removed':
              os.unlink(native)
            elsewhere = os.path.join(self.tmpdir, 'elsewhere')
            os.makedirs(elsewhere, exist_ok=True)
            with contextlib.chdir(elsewhere if state == 'other-cwd' else self.tmpdir):
              second = self.slot('Interactive_4', text=source)
            expected = report.replace('undefined in Interactive_3',
                'undefined in Interactive_4')
            if state != 'exists':
              # Without a file the last whitespace-free run is protected;
              # the earlier component remains ambiguous prose and renames.
              expected = expected.replace('Interactive_3 data', 'Interactive_4 data')
            self.assertEqual(second.error, expected)
            if os.path.exists(native):
              os.unlink(native)

  def test_leading_space_paths_in_cached_error(self):
    self.stack.enter_context(contextlib.chdir(self.tmpdir))
    paths = [' Other/Interactive_3 data/Dependency.curry',
        ' Next/Interactive_3 data/Second.curry']
    for path in paths:
      write(path, '-- dependency\n')
      self.assertFalse(os.path.isfile(path.lstrip()))
    for separator in ['/', '\\']:
      first_path, second_path = [p.replace('/', separator) for p in paths]
      for case, references in [
          ('quoted', "at '" + first_path + "':4:1"),
          ('line-start', '\n' + first_path + ':4:1'),
          ('after-space', 'at ' + first_path + ':4:1'),
          ('two-paths', "at '" + first_path + "':4:1 and \"" +
              second_path + '\":5:2')]:
        with self.subTest(separator=separator, case=case):
          source = 'f=x\n-- ' + repr((separator, case))
          stats = dict(cache.Curry2ICurryCache.stats)
          first = self.slot('Interactive_3', text=source)
          self.assertIsNone(first.error)
          self.assertEqual(cache.Curry2ICurryCache.stats['miss'], stats['miss'] + 1)
          report = 'M.curry:2:3 Error: undefined in Interactive_3 ' + references
          error = curry.CompileError(report)
          error.stderr = report
          first.update_error(error)
          stored = first.db.execute(
              'SELECT error FROM [%s] WHERE key=?' % cache.Curry2ICurryCache.TABLE,
              (first.key,)).fetchone()[0]
          self.assertEqual(json.loads(stored)['stderr'], report)
          second = self.slot('Interactive_4', text=source)
          self.assertEqual(cache.Curry2ICurryCache.stats['hit'], stats['hit'] + 1)
          self.assertEqual(second.error, report.replace(
              'undefined in Interactive_3', 'undefined in Interactive_4'))

  def test_program_error(self):
    '''A positioned error of the front end is stored; another failure is not.'''
    def failure(stderr):
      err = curry.CompileError('while running icurry:\n' + stderr)
      err.stderr = stderr
      err.returncode = 1
      return err
    program_error = (
        "\nsprite__interactive_3.curry:2:3 Error:\n    `x' is undefined\n"
        "   | \n 2 | f=x\n   |   ^\nERROR: user error: Illegal source program\n"
      )
    # The front end reports a span for a name of more than one character.
    span_error = (
        "\nS.curry:2:8-2:10 Error:\n    `foo' is undefined\n"
        "   | \n 2 | main = foo\n   |        ^^^\n"
        "ERROR: user error: Illegal source program\n"
      )
    # A missing module has a position, but the module may appear later in
    # the path without a change to any source file.
    missing_module = (
        "\nP.curry:1:8-1:11 Error:\n    Interface for module Nope not found\n"
        "   | \n 1 | import Nope\n   |        ^^^^\n"
        "ERROR: user error: Illegal source program\n"
      )
    self.assertTrue(cache.is_program_error(program_error))
    self.assertTrue(cache.is_program_error(span_error))
    self.assertFalse(cache.is_program_error(missing_module))
    self.assertFalse(cache.is_program_error('ERROR: File nope.fcy not found\n'))
    self.assertFalse(cache.is_program_error(None))
    slot = self.slot('sprite__interactive_3', text='f=x\n')
    self.assertFalse(slot)
    self.assertIsNone(slot.error)
    slot.update_error(failure(program_error))
    # The same text under another anonymous name replays the error with the
    # new name; the file is not written.
    again = self.slot('sprite__interactive_31', text='f=x\n')
    self.assertFalse(again)
    self.assertEqual(
        again.error
      , program_error.replace('sprite__interactive_3', 'sprite__interactive_31')
      )
    self.assertFalse(os.path.exists(again.file_out))
    # An error with a span is stored as well.
    slot = self.slot('S', text='main = foo\n')
    slot.update_error(failure(span_error))
    self.assertEqual(self.slot('S', text='main = foo\n').error, span_error)
    # A missing module is not stored.
    slot = self.slot('P', text='import Nope\n')
    slot.update_error(failure(missing_module))
    self.assertIsNone(self.slot('P', text='import Nope\n').error)
    # A failure of the environment is not stored.
    slot = self.slot('M', text='f=y\n')
    slot.update_error(failure('ERROR: File nope.fcy not found\n'))
    self.assertFalse(self.slot('M', text='f=y\n'))
    slot = self.slot('N', text='f=y\n')
    slot.update_error(curry.CompileError('no stderr attribute'))
    self.assertFalse(self.slot('N', text='f=y\n'))
    self.assertEqual(
        [row[1] for row in rows(self.cachefile)], ['sprite__interactive_3', 'S']
      )

  def test_force_update(self):
    slot = self.slot('M')
    self.convert(slot, {'.icy': '(IProg "M" ["Prelude"] [] [])\n'})
    self.assertTrue(self.slot('M'))
    with binding(os.environ, 'SPRITE_CACHE_UPDATE', '*/M.curry'):
      cache.reset()
      with capture_log('curry.cache') as log:
        slot = self.slot('M')
      self.assertFalse(slot)
      log.checkMessages(self, info='forced to update')
      self.convert(slot, {'.icy': '(IProg "M" [] [] [])\n'})
      # Another file does not match the pattern.
      self.assertFalse(self.slot('N'))
    cache.reset()
    slot = self.slot('M')
    self.assertTrue(slot)
    self.assertEqual(cytest.readfile(slot.file_out), '(IProg "M" [] [] [])\n')
    with binding(os.environ, 'SPRITE_CACHE_UPDATE', '/M\\.curry$/'):
      cache.reset()
      self.assertFalse(self.slot('M'))
      self.assertFalse(self.slot('N'))

  def test_enabled_by_the_environment(self):
    self.assertTrue(cache.enabled())
    self.assertTrue(cache.icurry_cache_enabled())
    self.assertEqual(cache.filename(), self.cachefile)
    self.assertTrue(_curry2icurry.Curry2ICurryConverter().use_cache)
    self.assertFalse(
        _curry2icurry.Curry2ICurryConverter(use_cache=False).use_cache
      )

  def test_disabled_by_the_empty_string(self):
    with cache_file(enabled=False):
      self.assertFalse(cache.enabled())
      self.assertFalse(cache.icurry_cache_enabled())
      self.assertIsNone(cache.filename())
      self.assertFalse(_curry2icurry.Curry2ICurryConverter().use_cache)
      slot = self.slot('M')
      self.assertFalse(slot)
      self.assertIsNone(slot.db)
      slot.update() # no file to read, no error

  def test_unset_variable_follows_the_installation(self):
    '''
    Without SPRITE_CACHE_FILE, CMake decides, and nothing is created.
    '''
    from curry.utility.binding import del_
    with tempfile.TemporaryDirectory() as home:
      with binding(os.environ, 'HOME', home), \
           binding(os.environ, 'USERPROFILE', home), \
           binding(os.environ, 'LOCALAPPDATA', os.path.join(home, 'AppData', 'Local')), \
           binding(os.environ, 'XDG_CACHE_HOME', del_):
        with binding(os.environ, 'SPRITE_CACHE_FILE', del_):
          cache.reset()
          try:
            default = config.default_sprite_cache_file()
            self.assertEqual(default, os.path.join(home, 'AppData', 'Local', 'sprite', 'cache.db') if os.name == 'nt' else os.path.join(home, '.cache', 'sprite', 'cache.db'))
            if default:
              self.assertEqual(
                  cache.filename()
                , os.path.abspath(default.format(**os.environ))
                )
              self.assertTrue(cache.filename().startswith(home + os.sep))
            self.assertEqual(
                cache.icurry_cache_enabled()
              , bool(config.enable_icurry_cache()) and bool(default)
              )
            # Asking does not create the directory.
            self.assertEqual(os.listdir(home), [])
          finally:
            cache.reset()

  def test_default_cache_uses_user_cache_directory(self):
    from curry.utility.binding import del_
    with tempfile.TemporaryDirectory() as home:
      for xdg in [del_, '', os.path.join(home, 'xdg')]:
        for enabled in [False, True]:
          with self.subTest(xdg=xdg, enabled=enabled), \
               binding(os.environ, 'HOME', home), \
                   binding(os.environ, 'USERPROFILE', home), \
               binding(os.environ, 'LOCALAPPDATA', os.path.join(home, 'AppData', 'Local')), \
               binding(os.environ, 'XDG_CACHE_HOME', xdg), \
               binding(os.environ, 'SPRITE_CACHE_FILE', del_), \
               mock.patch.object(config, 'enable_icurry_cache', return_value=enabled):
            cache.reset()
            try:
              base = (os.path.join(home, 'AppData', 'Local') if os.name == 'nt' else
                  xdg if isinstance(xdg, str) and xdg else os.path.join(home, '.cache'))
              self.assertEqual(cache.filename(), os.path.join(base, 'sprite', 'cache.db'))
              self.assertEqual(cache.icurry_cache_enabled(), enabled)
              self.assertEqual(os.listdir(home), [])
            finally:
              cache.reset()

  def test_windows_cache_directory(self):
    with tempfile.TemporaryDirectory() as home, \
         mock.patch.object(config.sys, 'platform', 'win32'), \
         mock.patch.dict(os.environ, {'LOCALAPPDATA': home, 'XDG_CACHE_HOME': 'ignored'}):
      self.assertEqual(config.user_cache_dir(), os.path.join(home, 'sprite'))
      with mock.patch.dict(os.environ, {'LOCALAPPDATA': ''}), \
           mock.patch.object(os.path, 'expanduser', return_value=home):
        self.assertEqual(config.user_cache_dir(),
            os.path.join(home, 'AppData', 'Local', 'sprite'))

  def test_unusable_cache_file_is_a_warning(self):
    blocker = write(os.path.join(self.tmpdir, 'blocker'), '')
    unusable = os.path.join(blocker, 'cache.db')
    with binding(os.environ, 'SPRITE_CACHE_FILE', unusable):
      cache.reset()
      with capture_log('curry.cache') as log:
        slot = self.slot('M')
      self.assertFalse(slot)
      self.assertIsNone(slot.db)
      log.checkMessages(self, warning='cannot open the cache file')
      cache.reset()

  def test_nosqlite3(self):
    '''Checks the warning issued when sqlite3 is not available.'''
    @with_import_blocked('sqlite3')
    def check():
      with capture_log('curry.cache') as log:
        importlib.reload(cache)
      log.checkMessages(self, warning='Cannot import sqlite3.  Caching is disabled')
      self.assertFalse(cache.icurry_cache_enabled())
      return True
    try:
      self.assertTrue(check())
    finally:
      importlib.reload(cache)


class TestCompile(cytest.TestCase):
  '''The cache under curry.compile and the toolchain, with the front end.'''

  def test_issue429_body_positions_match_fresh_report(self):
    cases = [
        ('f x = x\nf x y = x\n', 'different arities')
      , ('f = \\x x -> x\n', 'more than one in pattern')
      , ('data T = A | A\n', 'Multiple definitions')
      , ('data T = T { f :: Bool }\nf = True\n', 'Multiple declarations')
      , ('f :: Bool\nf :: Bool\nf = True\n', 'type signature')
      , ('infixl 5 +++\ninfixr 6 +++\nx +++ y = x\n', 'fixity declaration')
      ]
    for index, (source, phrase) in enumerate(cases):
      with self.subTest(source=source):
        reports = self.issue429_reports(source, index)
        self.assertIn(phrase, reports[0])
        self.assertIn(', line ', reports[0])
        self.assertEqual(reports[1], reports[2])

  @unittest.skipIf(config.frontend_version() == '2.0.0',
      'front end 2.0.0 stops at the arity error before warning on the dependency')
  def test_issue429_shadowing_warning_beside_error(self):
    dependency = ('{-# OPTIONS_FRONTEND -Wname-shadowing #-}\n'
        'module Shadow429 where\nf x = let x = True in x\n')
    # Normal caching silences warnings. Enable this real front-end printer
    # while retaining the cache route, to exercise a mixed diagnostic stream.
    with mock.patch.object(_frontend, 'QUIET_FLAGS',
        ['--no-verb', '-W', 'none', '-W', 'name-shadowing']):
      reports = self.issue429_reports(
          'import Shadow429\nf x = x\nf x y = x\n', 10, dependency)
    self.assertIn('Warning:', reports[0])
    self.assertIn('Shadowing symbol', reports[0])
    self.assertEqual(reports[1], reports[2])

  @unittest.skipIf(config.frontend_version() == '2.0.0',
      'front end 2.0.0 stops at the arity error before warning on the dependency')
  def test_issue429_position_like_dependency_directories(self):
    for suffix in (', line 23', ', line 23.45'):
      with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as root, cache_file():
        first = os.path.join(root, 'one', 'M.curry')
        depdir = first + suffix
        dependency = ('{-# OPTIONS_FRONTEND -Wname-shadowing #-}\n'
            'module Shadow429 where\n'
            'f x = let x = True in x\n')
        foreign = write(os.path.join(depdir, 'Shadow429.curry'), dependency)
        reports = []
        with mock.patch.object(_frontend, 'QUIET_FLAGS',
            ['--no-verb', '-W', 'none', '-W', 'name-shadowing']), frontend_calls() as calls:
          for turn, directory in enumerate(('one', 'two', 'two')):
            path = write(os.path.join(root, directory, 'M.curry'),
                'module M where\nimport Shadow429\nf x = x\nf x y = x\n')
            with contextlib.ExitStack() as stack:
              if turn == 2:
                shutil.rmtree(os.path.join(depdir, '.curry'), ignore_errors=True)
                stack.enter_context(cache_file(enabled=False))
              with self.assertRaises(curry.CompileError) as cm:
                toolchain.curry2icurry(path, [depdir] + list(curry.path), quiet=True)
              reports.append(cm.exception.report)
            self.assertEqual(len(calls), (1, 1, 2)[turn])
        self.assertIn('Shadowing symbol', reports[0])
        self.assertIn(foreign, reports[1])
        self.assertEqual(reports[1], reports[2])

  def test_issue429_source_previews_stay_literal(self):
    for position in (':23:45', ', line 23.45'):
      with self.subTest(position=position):
        def source(first):
          return 'f = missing -- ' + first + position + '\n'
        reports = self.issue429_reports(source, 21)
        preview = next(line for line in reports[0].splitlines()
            if '| f = missing -- ' in line)
        self.assertIn(preview, reports[1])
        self.assertEqual(reports[1], reports[2])

  def issue429_reports(self, source, index, dependency=None):
    # Fix only the source directory so replay and fresh have identical paths;
    # the front end and its report are real, and call counts prove the hit.
    with tempfile.TemporaryDirectory() as root, cache_file():
      first = os.path.join(root, 'one', 'input',
          'Interactive_429%d1.curry' % index)
      if callable(source):
        source = source(first)
      depdir = os.path.join(root, 'dependency')
      if dependency:
        write(os.path.join(depdir, 'Shadow429.curry'), dependency)
      reports = []
      mkdtemp = tempfile.mkdtemp
      with frontend_calls() as calls:
        for turn, (directory, suffix) in enumerate(
            [('one', '1'), ('two', '2'), ('two', '2')]):
          folder = os.path.join(root, directory)
          os.makedirs(folder, exist_ok=True)
          def source_directory(*args, **kwds):
            if kwds.get('prefix') == 'sprite-':
              target = os.path.join(folder, 'input')
              os.mkdir(target)
              return target
            return mkdtemp(*args, **kwds)
          if turn == 2 and dependency:
            # A fresh dependency emits its warning again, as on the first run.
            shutil.rmtree(os.path.join(depdir, '.curry'))
          with contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.chdir(folder))
            stack.enter_context(mock.patch.object(tempfile, 'mkdtemp', source_directory))
            if dependency:
              curry.path.insert(0, depdir)
              stack.callback(curry.path.remove, depdir)
            if turn == 2:
              stack.enter_context(cache_file(enabled=False))
            with self.assertRaises(curry.CompileError) as cm:
              curry.compile(source, name='Interactive_429%d%s' % (index, suffix))
            reports.append(cm.exception.report)
          self.assertEqual(len(calls), (1, 1, 2)[turn])
      return reports

  def test_converter_retries_changed_source_until_settled(self):
    if config.curry2icurry_tool() != 'frontend':
      self.skipTest('the configured route is not the front end')
    from curry.interpreter import Interpreter
    with cache_file(), tempfile.TemporaryDirectory() as root:
      source = write(os.path.join(root, 'SettledInput.curry'),
          'module SettledInput where\nvalue :: Int\nvalue = 1\n')
      translate = _frontend.curry2icurry
      calls = []
      def change_once(file_in, file_out, currypath, quiet=False):
        calls.append(file_in)
        self.assertLessEqual(len(calls), 2, 'conversion did not settle')
        translate(file_in, file_out, currypath, quiet)
        if len(calls) == 1:
          write(source, 'module SettledInput where\nvalue :: Int\nvalue = 42\n')
      with mock.patch.object(_frontend, 'curry2icurry', side_effect=change_once):
        icy = toolchain.curry2icurry(source, [root])
      self.assertEqual(len(calls), 2)
      self.assertTrue(_curry2icurry.source_matches(source, icy))
      with open(icy + '.source') as stream:
        receipt = json.load(stream)
      self.assertEqual(receipt['source'], _curry2icurry.source_digest(source))
      self.assertEqual(receipt['products'], _curry2icurry.product_receipts(icy))
      interp = Interpreter(flags={'interpret': 'all', 'jit': 'off'})
      interp.path.insert(0, root)
      try:
        module = interp.import_('SettledInput')
        self.assertEqual(list(interp.eval(module.value)), [42])
      finally:
        interp.reset()

  def test_hierarchical_import_after_dependency_edit(self):
    from curry.interpreter import Interpreter
    with tempfile.TemporaryDirectory() as root:
      source = write(os.path.join(root, 'src', 'Parent', 'Leaf.curry'),
          'module Parent.Leaf where\nimport Leaf\nvalue = Leaf.value\n')
      dependency = write(os.path.join(root, 'deps', 'Leaf.curry'),
          'module Leaf where\nvalue :: Bool\nvalue = True\n')
      path = [os.path.join(root, 'src'), os.path.join(root, 'deps')]
      self.assertTrue(cache.icurry_cache_enabled())
      self.assertTrue(_curry2icurry.Curry2ICurryConverter().use_cache)
      def evaluate():
        interp = Interpreter(flags={'interpret': 'all', 'jit': 'off'})
        interp.path[:0] = path
        module = interp.import_('Parent.Leaf')
        return list(interp.eval(module.value))
      self.assertEqual(evaluate(), [True])
      key = cache.icurry_cache_key(source, path)
      # Keep the old interfaces in place when computing the next key. The
      # dependency's new source must suffice to invalidate the cached entry.
      stamp = os.stat(dependency)
      write(dependency, 'module Leaf where\nvalue :: Int\nvalue = 42\n')
      os.utime(dependency, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
      self.assertNotEqual(cache.icurry_cache_key(source, path), key)
      self.assertEqual(evaluate(), [42])


  def test_anonymous_module(self):
    '''
    The second compile of a text is a hit.  Its ICurry carries the new module
    name and is what the front end writes for that name.
    '''
    with cache_file() as cachefile:
      with frontend_calls() as calls:
        first = curry.compile(MODULE_TEXT)
        self.assertEqual(len(calls), 1)
        text1 = icurry_text(first)
        interfaces1 = interface_texts(first)
        second = curry.compile(MODULE_TEXT)
        self.assertEqual(len(calls), 1)
        text2 = icurry_text(second)
        interfaces2 = interface_texts(second)
      self.assertNotEqual(first.__name__, second.__name__)
      self.assertEqual(cache.icurry_modulename(text2), second.__name__)
      self.assertNotIn(first.__name__, text2)
      self.assertEqual(
          text2, cache.rename_module(text1, first.__name__, second.__name__)
        )
      # The interface files travel with the ICurry.  On the miss they are
      # copies of the front end's files; on the hit they come from the cache,
      # renamed, and the front end wrote nothing for the second module.
      self.assertEqual(sorted(interfaces1), sorted(cache.INTERFACE_SUFFIXES))
      for suffix in cache.INTERFACE_SUFFIXES:
        self.assertEqual(
            interfaces1[suffix]
          , cytest.readfile(_frontend.interfacefile(first.__file__, suffix))
          )
        self.assertEqual(
            interfaces2[suffix]
          , cache.rename_module(
                interfaces1[suffix], first.__name__, second.__name__
              )
          )
        self.assertFalse(
            os.path.exists(_frontend.interfacefile(second.__file__, suffix))
          )
      self.assertTrue(
          interfaces2['.fint'].startswith('Prog "%s" ' % second.__name__)
        )
      self.assertTrue(
          interfaces2['.icurry'].startswith(
              'interface %s where {' % second.__name__
            )
        )
      # The type synonym of the module is in the Curry interface of the hit.
      self.assertIn(
          'type Pair = (Prelude.Int, Prelude.Int);', interfaces2['.icurry']
        )
      self.assertEqual(len(rows(cachefile)), 1)
      # The module from the cache runs.
      self.assertEqual(next(curry.eval((second.f)(3))), 7)
      self.assertEqual(next(curry.eval((second.mapf)([1, 2]))), [4, 6])
      # A changed text misses.
      with frontend_calls() as calls:
        curry.compile(MODULE_TEXT + 'extra :: Int\nextra = 1\n')
        self.assertEqual(len(calls), 1)
      self.assertEqual(len(rows(cachefile)), 2)
    # Without the cache the front end writes, for a third name, the text the
    # rename gives, and the interface files are copied beside the ICurry.
    with cache_file(enabled=False):
      with frontend_calls() as calls:
        fourth = curry.compile(MODULE_TEXT)
        self.assertEqual(len(calls), 1)
      self.assertEqual(
          icurry_text(fourth)
        , cache.rename_module(text1, first.__name__, fourth.__name__)
        )
      self.assertEqual(
          interface_texts(fourth)
        , { suffix: cache.rename_module(content, first.__name__, fourth.__name__)
            for suffix, content in interfaces1.items()
          }
        )

  def test_second_process_compiles_nothing(self):
    '''
    A new process finds the module and the expression of this one in the
    cache, under its own module names, and the type of the expression in the
    interface beside its ICurry: no front end runs.
    '''
    with cache_file():
      with frontend_calls() as calls:
        module = curry.compile(MODULE_TEXT)
        curry.parse('(1 + 2) :: Int')
        self.assertEqual(len(calls), 2)
      code = '\n'.join([
          'import cytest, curry, json, re'
        , 'from curry import cache, config'
        , 'from curry.toolchain import _filenames, _system'
        , 'pexec = _system.pexec'
        , 'tools = [config.curry_frontend(), config.icurry_tool()]'
        , 'def checking_pexec(cmd, *args, **kwds):'
        , '  if cmd[0] in tools:'
        , '    raise AssertionError("the front end ran: %r" % (cmd,))'
        , '  return pexec(cmd, *args, **kwds)'
        , '_system.pexec = checking_pexec'
        , 'module = curry.compile(%r)' % MODULE_TEXT
        , 'expr = curry.parse("(1 + 2) :: Int")'
        , 'values = [next(curry.eval(module.f(3)))'
        , '         , next(curry.eval(expr))]'
        , 'stats = cache.Curry2ICurryCache.stats'
        , 'exprmodule = cytest.raw.interp()._expression_modules[-1]'
        , 'icy = _filenames.icurryfilename(exprmodule.__file__)'
        , 'fint = open(cache.interface_filename(icy, ".fint")).read()'
        , 'pattern = r\'Func \\("%s","compiled_expression"\\) 0 Public \\((.*?)\\) \\(Rule\''
        , 'entry = re.search(pattern % exprmodule.__name__, fint)'
        , 'icurry = open(cache.interface_filename(icy, ".icurry")).read()'
        , 'print(json.dumps([values, stats, module.__name__, entry.group(1)'
          ', icurry.splitlines()[0]]))'
        ])
      proc = cytest.run_in_subprocess(code, timeout=300)
      self.assertEqual(proc.returncode, 0, proc.stderr)
      values, stats, name, exprtype, header = json.loads(
          proc.stdout.strip().splitlines()[-1]
        )
      self.assertEqual(values, [7, 3])
      self.assertEqual(stats, {'hit': 2, 'miss': 0})
      self.assertNotEqual(name, module.__name__)
      self.assertEqual(exprtype, 'TCons ("Prelude","Int") []')
      self.assertRegex(header, r'^interface sprite__expression_\d+ where \{$')

  def test_route_without_interfaces_stores_null(self):
    '''
    A route that leaves no interface file gets an empty file beside the
    ICurry and a NULL in the cache, with a warning.  The hit writes empty
    files as well.  The pinned front end writes both files on both routes
    (see unit_curry2icurry.py); this covers the fallback.
    '''
    if config.curry2icurry_tool() != 'frontend':
      self.skipTest('the configured route is not the front end')
    frontend_curry2icurry = _frontend.curry2icurry
    def forgetful(file_in, file_out, currypath, quiet=False):
      frontend_curry2icurry(file_in, file_out, currypath, quiet)
      os.unlink(_frontend.interfacefile(file_in, '.fint'))
    text = 'f :: Int\nf = 1\n'
    with cache_file() as cachefile:
      with mock.patch.object(_frontend, 'curry2icurry', forgetful):
        with capture_log('curry.toolchain._curry2icurry') as log:
          first = curry.compile(text)
      log.checkMessages(self, warning='left no %s.fint' % first.__name__)
      interfaces = interface_texts(first)
      self.assertEqual(interfaces['.fint'], '')
      self.assertTrue(interfaces['.icurry'].startswith('interface '))
      self.assertEqual(
          [row[3:] for row in rows(cachefile)], [(None, interfaces['.icurry'])]
        )
      with frontend_calls() as calls:
        second = curry.compile(text)
      self.assertEqual(calls, [])
      self.assertEqual(interface_texts(second)['.fint'], '')
      self.assertEqual(
          interface_texts(second)['.icurry']
        , cache.rename_module(
              interfaces['.icurry'], first.__name__, second.__name__
            )
        )

  def test_expression_follows_its_dynamic_import(self):
    '''
    Two processes compile the same expression text against a module of the
    same anonymous name (the counter starts at zero in every process) but of
    another type.  The second must miss: the key holds the source of the
    dynamic import.  A third process with the texts of the second hits.
    '''
    def child(module_text):
      code = '\n'.join([
          'import cytest, curry, json'
        , 'from curry import cache'
        , 'module = curry.compile(%r)' % module_text
        , 'expr = curry.parse('
          '"show (f 3) :: String", imports=[module])'
        , 'value = next(curry.eval(expr))'
        , 'stats = cache.Curry2ICurryCache.stats'
        , 'print(json.dumps([module.__name__, value, stats]))'
        ])
      proc = cytest.run_in_subprocess(code, timeout=300)
      self.assertEqual(proc.returncode, 0, proc.stderr)
      return json.loads(proc.stdout.strip().splitlines()[-1])
    with cache_file():
      first = child('f :: Int -> Int\nf x = x + 1\n')
      second = child('f :: Int -> [Int]\nf x = [x, x]\n')
      third = child('f :: Int -> [Int]\nf x = [x, x]\n')
    misses = {'hit': 0, 'miss': 2}
    self.assertEqual(first, ['Interactive_0', '4', misses])
    self.assertEqual(second, ['Interactive_0', '[3,3]', misses])
    self.assertEqual(
        third, ['Interactive_0', '[3,3]', {'hit': 2, 'miss': 0}]
      )

  def test_program_error_is_cached(self):
    '''
    The second compile of a program the front end rejects runs no front end.
    '''
    with cache_file() as cachefile:
      messages = []
      for expected_calls in [1, 0]:
        with frontend_calls() as calls:
          with self.assertRaisesRegex(
              curry.CompileError, '.x. is undefined'
            ) as cm:
            curry.compile('f=x')
          self.assertEqual(len(calls), expected_calls)
        messages.append(str(cm.exception))
      names = [
          re.search(r'(Interactive_\d+)\.curry:', m).group(1)
              for m in messages
        ]
      self.assertNotEqual(names[0], names[1])
      for message, name in zip(messages, names):
        # The command of the route names the module (its file for icurry, its
        # name for the front end), and the error names its position.
        self.assertIn(name, message.splitlines()[0])
        self.assertIn('%s.curry:1:3 Error:' % name, message)
      self.assertNotIn(names[0], messages[1])
      self.assertEqual([row[2] for row in rows(cachefile)], [''])

  def test_named_module(self):
    '''
    A source file compiled through the toolchain hits from another directory.
    '''
    with cache_file():
      with tempfile.TemporaryDirectory() as tmpdir:
        texts = []
        with frontend_calls() as calls:
          for i, sub in enumerate(['one', 'two']):
            curryfile = os.path.join(tmpdir, sub, 'hello.curry')
            os.makedirs(os.path.dirname(curryfile))
            shutil.copy(
                os.path.join('data', 'curry', 'hello.curry'), curryfile
              )
            icyfile = toolchain.curry2icurry(
                curryfile, currypath=[], quiet=True
              )
            self.assertEqual(len(calls), 1)
            texts.append(cytest.readfile(icyfile))
        self.assertEqual(texts[0], texts[1])
        self.assertEqual(cache.icurry_modulename(texts[1]), 'hello')


class TestNotesDifferential(cytest.TestCase):
  def test_existing_path_cases_with_and_without_guard(self):
    from curry import exceptions
    import unittest
    positioned_paths = cache.positioned_paths
    compared = []

    def checking(text):
      # Reuse the actual inputs while their files, cwd and Windows simulation
      # still exist. Clone probe mocks so the comparison does not spend the
      # budget measured by the original tests.
      probe = os.path.isfile
      if isinstance(probe, mock.Mock):
        probe = mock.Mock(side_effect=probe.side_effect,
            wraps=probe._mock_wraps, return_value=probe._mock_return_value)
      with mock.patch.object(cache, 'positioned_paths', positioned_paths), \
           mock.patch.object(os.path, 'isfile', probe):
        for report in (text, 'M.curry:1:1 Error: dependency\n    ' + text):
          guarded = list(exceptions._diagnostic_blocks(report))
          with mock.patch.object(exceptions, '_note_positioned_paths',
                                 positioned_paths):
            unguarded = list(exceptions._diagnostic_blocks(report))
          self.assertEqual(guarded, unguarded, report)
          compared.append(report)
      yield from positioned_paths(text)

    names = [name for name in unittest.defaultTestLoader.getTestCaseNames(TestSlot)
        if any(word in name for word in
            ('space', 'position', 'notes', 'program_error', 'tab_only',
             'foreign_paths'))]
    suite = unittest.TestSuite(TestSlot(name) for name in names)
    result = unittest.TestResult()
    with mock.patch.object(cache, 'positioned_paths', checking):
      suite.run(result)
    self.assertEqual(result.errors, [])
    self.assertEqual(result.failures, [])
    self.assertGreater(len(compared), len(names))

  def test_lexical_boundaries_with_windows_paths(self):
    from curry import exceptions
    import ntpath
    for path in ('M.curry', 'My\tdata/M.curry', 'My\u00a0data/M.curry', 'My  data/M.curry',
                 ' M.curry', 'M.curry ', 'relative/My data/M.curry',
                 r'C:\Temp\My data\M.curry',
                 r'\\server\share\My data\M.curry'):
      for quote in ('', "'", '"'):
        for exists in (False, True):
          line = '    ' + quote + path + quote + ':4:1 message with spaces'
          with self.subTest(path=path, quote=quote, exists=exists), \
               mock.patch.object(os, 'path', ntpath), \
               mock.patch.object(os, 'sep', '\\'), \
               mock.patch.object(os, 'name', 'nt'), \
               mock.patch.object(os, 'getcwd', return_value=r'C:\Temp'), \
               mock.patch.object(tempfile, 'gettempdir', return_value=r'C:\Temp'), \
               mock.patch.object(config, 'installed_path', return_value=r'C:\Temp'), \
               mock.patch.object(ntpath, 'realpath', side_effect=lambda p: p), \
               mock.patch.object(ntpath, 'isfile', side_effect=lambda p:
                   exists and p == path.replace('/', '\\')):
            report = 'M.curry:1:1 Error: dependency\n' + line
            actual = list(exceptions._diagnostic_blocks(report))
            with mock.patch.object(exceptions, '_note_positioned_paths',
                                   cache.positioned_paths):
              self.assertEqual(actual, list(exceptions._diagnostic_blocks(report)))
