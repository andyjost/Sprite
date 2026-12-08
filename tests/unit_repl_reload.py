'''The prompt restarts its session when the program is reloaded.'''
import cytest # from ./lib; must be first
import contextlib, io, logging, os, pathlib, subprocess, sys, tempfile, time, unittest
from unittest import mock
import curry
from curry import config
from curry.tools.repl import commands
from curry.tools.repl.repl import REPL, trap


def setUpModule():
  global _logger_level
  _logger_level = logging.getLogger('curry').level


def tearDownModule():
  level = logging.getLogger('curry').level
  if level != _logger_level:
    raise AssertionError('curry logger level leaked: %r -> %r' % (_logger_level, level))


RULES = '''module Rules where
import Facts

grandparent :: String -> String
grandparent c = parent (parent c)
grandchild :: String -> String
grandchild g | grandparent c =:= g = c where c free
'''


def facts(changed=False):
  return '\n'.join(['module Facts where', 'parent :: String -> String'] + [
      'parent "p%d" = "p%d"' % (i, 7 if changed and i == 13 else (i-1)//3)
      for i in range(1, 31)]) + '\n'


class TestREPLReload(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='new', jit='off')
    self.directory = tempfile.TemporaryDirectory()
    self.root = pathlib.Path(self.directory.name)
    self.answers = []
    self.write('Facts', facts())
    self.write('Rules', RULES)
    self.write('Other', 'module Other where\nanswer :: Int\nanswer = 42\n')
    self.write('Extra', 'module Extra where\nextra :: Int\nextra = 17\n')
    self.repl = REPL([':load', str(self.root / 'Rules.curry')],
        action=lambda repl, value: self.answers.append(curry.show(value)))
    self.command(':add', 'Other')
    self.command(':add', 'Extra')

  def tearDown(self):
    try:
      super().tearDown()
    finally:
      self.directory.cleanup()

  def write(self, name, text):
    path = self.root / (name + '.curry')
    self.write_file(path, text)
    return path

  def write_file(self, path, text):
    before = path.stat().st_mtime_ns if path.exists() else None
    path.write_text(text, encoding='ascii')
    # Wait for a real filesystem tick on coarse filesystems. Future source
    # times would make newly translated products immediately stale.
    deadline = time.monotonic() + 30
    while before is not None:
      after = path.stat().st_mtime_ns
      if after > before:
        break
      if time.monotonic() >= deadline:  # timing-ok: timestamp wait guard
        self.fail('source modification time did not advance: '
            'before=%r, after=%r' % (before, after))
      time.sleep(0.01)
      path.write_text(text, encoding='ascii')

  def remove_products(self, name):
    from curry.toolchain import _filenames
    products = pathlib.Path(_filenames.icurryfilename(
        str(self.root / (name + '.curry')))).parent
    for path in products.glob(name + '.*'):
      path.unlink()

  def command(self, name, *args):
    self.repl.command, self.repl.args = name, list(args)
    self.repl.eval()

  def ask(self, text):
    self.answers.clear()
    self.command(':eval', text)
    return list(self.answers)

  def scope(self):
    return [module.__name__ for module in commands.imports(self.repl)]

  def load_rules(self):
    self.command(':load', str(self.root / 'Rules.curry'))

  def test_load_edited_import(self):
    self.write('Facts', facts(True))
    self.load_rules()
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])

  def test_load_edited_transitive_import(self):
    self.write('Bridge', 'module Bridge where\nimport Facts\n'
        'bridge :: String -> String\nbridge = parent\n')
    self.write('Rules', RULES.replace('import Facts', 'import Bridge')
        .replace('parent (parent c)', 'bridge (bridge c)'))
    self.command(':reload')
    self.write('Facts', facts(True))
    self.load_rules()
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])

  def test_load_edited_program(self):
    self.write('Rules', RULES.replace('parent (parent c)', 'parent c'))
    self.load_rules()
    self.assertCountEqual(self.ask('grandchild "p1"'), ['"p4"', '"p5"', '"p6"'])

  def test_load_other_program_reads_shared_import(self):
    self.write('Second', RULES.replace('module Rules', 'module Second'))
    self.write('Facts', facts(True))
    self.command(':load', str(self.root / 'Second.curry'))
    self.assertEqual(self.repl.module.__name__, 'Second')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])

  def test_load_invalidates_held_objects(self):
    module = self.repl.module
    term = curry.parse('grandchild "p1"', imports=[module])
    evaluation = curry.eval(term)
    self.load_rules()
    for use in (lambda: module.grandchild, lambda: curry.eval(term).one(),
        lambda: next(evaluation)):
      with self.assertRaises(curry.StaleError):
        use()

  def test_load_drops_added_scope_and_reload_keeps_new_program(self):
    old = self.repl.added[0]
    self.command(':load', str(self.root / 'Other.curry'))
    self.assertIsNot(self.repl.module, old)
    self.assertEqual(self.scope(), ['Other'])
    self.assertEqual(self.repl.added_names, [])
    self.write('Other', 'module Other where\nanswer :: Int\nanswer = 43\n')
    self.command(':reload')
    self.assertEqual(self.scope(), ['Other'])
    self.assertEqual(self.ask('answer'), ['43'])

  def test_settings_restore_logger(self):
    logger = logging.getLogger('curry')
    self.addCleanup(logger.setLevel, logger.level)
    for name in ('test_load_settings_survive', 'test_settings_and_options_survive'):
      with self.subTest(test=name):
        logger.setLevel(logging.INFO)
        result = unittest.TestResult()
        TestREPLReload(name).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual(logger.level, logging.INFO)

  def test_load_settings_survive(self):
    logger = logging.getLogger('curry')
    self.addCleanup(logger.setLevel, logger.level)
    self.command(':set', 'search', 'dfs')
    self.command(':set', '+time')
    self.command(':set', 'args', 'one "two words"')
    self.command(':set', 'v0')
    flags, path = dict(curry.flags), list(curry.path)
    options, pakcs = dict(self.repl.options.values), dict(self.repl.pakcs_options)
    action, batch = self.repl.action, self.repl.batch
    old = self.repl.module
    self.load_rules()
    self.assertIsNot(self.repl.module, old)
    self.assertEqual(dict(curry.flags), flags)
    self.assertEqual(list(curry.path), path)
    self.assertEqual(self.repl.options.values, options)
    self.assertEqual(self.repl.pakcs_options, pakcs)
    self.assertEqual(curry.program_arguments, ['one', 'two words'])
    self.assertEqual(curry.program_name, 'Rules')
    self.assertEqual(self.repl.verbosity, 0)
    self.assertIs(self.repl.action, action)
    self.assertEqual(self.repl.batch, batch)

  def fresh_repl(self):
    curry.reset(interpret='new', jit='off')
    curry.path.insert(0, str(self.root))
    self.repl = REPL([], action=lambda repl, value:
        self.answers.append(curry.show(value)))

  def test_load_first_keeps_session(self):
    curry.reset(interpret='new', jit='off')
    module = curry.import_(str(self.root / 'Other.curry'))
    self.repl = REPL([])
    with mock.patch.object(curry, 'reset', wraps=curry.reset) as reset:
      self.load_rules()
    reset.assert_not_called()
    self.assertEqual(curry.eval(module.answer).one(), 42)

  def test_load_after_only_added_scope_restarts(self):
    self.fresh_repl()
    self.command(':add', 'Other')
    old = self.repl.added[0]
    self.load_rules()
    self.assertEqual(self.scope(), ['Rules'])
    self.assertEqual(self.repl.added_names, [])
    with self.assertRaises(curry.StaleError):
      curry.eval(old.answer).one()

  def assert_load_pending(self, argument):
    self.assertEqual(self.scope(), ['Prelude'])
    self.assertIs(self.repl.module, curry.modules['Prelude'])
    self.assertEqual(self.repl.added_names, [])
    self.assertEqual(self.repl.loaded, str(argument))
    self.assertTrue(self.repl.reload_pending)
    with self.assertRaises(curry.CompileError):
      self.ask('grandchild "p1"')

  def assert_program_record(self, name):
    self.assertEqual(self.repl.loaded_name, name)
    self.assertEqual(self.repl.loaded_source, curry.info(self.repl.module).file)
    self.assertEqual(curry.program_name, name)
    self.assertIn(str(self.root), curry.path)

  def check_next_load(self, name, answer):
    self.assert_program_record(name)
    old = self.repl.module
    path = self.write(name,
        'module %s where\nanswer :: Int\nanswer = %d\n' % (name, answer))
    self.command(':load', str(path))
    self.assertEqual(self.ask('answer'), [str(answer)])
    self.assert_program_record(name)
    with self.assertRaises(curry.StaleError):
      curry.eval(old.answer).one()

  def check_load_compile_failure(self, fresh, retry=(':reload',)):
    old = self.repl.module
    if fresh:
      self.fresh_repl()
    path = self.write('Broken', 'module Broken where\nbroken = )\n')
    with self.assertRaisesRegex(curry.CompileError, r'Broken\.curry:\d+:\d+.*Error:'):
      self.command(':load', str(path))
    self.assert_load_pending(path)
    if not fresh:
      with self.assertRaises(curry.StaleError):
        curry.eval(old.grandchild('p1')).one()
    self.write('Broken', 'module Broken where\nanswer :: Int\nanswer = 19\n')
    self.command(*((':load', str(path)) if retry == (':load',) else retry))
    self.assertEqual(self.scope(), ['Broken'])
    self.assertEqual(self.ask('answer'), ['19'])
    self.check_next_load('Broken', 23)

  def test_load_compile_failure(self):
    self.check_load_compile_failure(False)

  def test_load_first_compile_failure(self):
    self.check_load_compile_failure(True)

  def test_load_compile_failure_set_retry(self):
    self.check_load_compile_failure(False, (':set', 'checker', 'True'))

  def test_load_compile_failure_load_retry(self):
    self.check_load_compile_failure(False, (':load',))

  def test_load_first_compile_failure_set_retry(self):
    self.check_load_compile_failure(True, (':set', 'checker', 'True'))

  def test_load_first_compile_failure_load_retry(self):
    self.check_load_compile_failure(True, (':load',))

  def test_retry_then_load_another_file_of_same_name(self):
    path = self.write('Broken', 'module Broken where\nbroken = )\n')
    with self.assertRaises(curry.CompileError):
      self.command(':load', str(path))
    self.write('Broken', 'module Broken where\nanswer :: Int\nanswer = 19\n')
    self.command(':reload')
    second = self.root / 'second'
    second.mkdir()
    path = second / 'Broken.curry'
    self.write_file(path, 'module Broken where\nanswer :: Int\nanswer = 24\n')
    self.command(':load', str(path))
    self.assertEqual(self.ask('answer'), ['24'])

  @cytest.skipUnlessObjectsLoad('the saved executable loads compiled objects')
  def test_save_after_load_retry(self):
    path = self.write('Broken', 'module Broken where\nbroken = )\n')
    with self.assertRaises(curry.CompileError):
      self.command(':load', str(path))
    self.write('Broken', 'module Broken where\nmain :: IO ()\n'
        'main = putStrLn "saved"\n')
    self.command(':reload')
    with contextlib.chdir(self.root):
      self.command(':save')
    program = self.root / 'Broken'
    self.assertTrue(program.is_file())
    if os.name == 'nt':
      self.assertEqual(program.read_bytes()[:2], b'MZ')
    else:
      self.assertTrue(program.stat().st_mode & 0o111)

  def test_add_interrupted_after_publication(self):
    self.fresh_repl()
    original = curry.import_
    def importing(name, *args, **kwargs):
      module = original(name, *args, **kwargs)
      if name == 'Other':
        raise KeyboardInterrupt()
      return module
    with mock.patch.object(curry, 'import_', side_effect=importing):
      with self.assertRaises(KeyboardInterrupt):
        self.command(':add', 'Other')
    self.assertIn('Other', curry.modules)
    self.check_partial_add_load()

  def test_add_failure_after_dependency(self):
    self.fresh_repl()
    self.write('Dependent', 'module Dependent where\nimport Other\n'
        'answer :: Int\nanswer = Other.answer\n')
    original = curry.import_
    def importing(name, *args, **kwargs):
      if name == 'Dependent':
        original('Other')
        raise curry.ModuleLookupError('injected failure after dependency')
      return original(name, *args, **kwargs)
    with mock.patch.object(curry, 'import_', side_effect=importing):
      with self.assertRaises(curry.ModuleLookupError):
        self.command(':add', 'Dependent')
    self.assertIn('Other', curry.modules)
    self.check_partial_add_load()

  def check_partial_add_load(self):
    old = curry.modules['Other']
    self.write('Other', 'module Other where\nanswer :: Int\nanswer = 43\n')
    path = self.write('UsesOther', 'module UsesOther where\nimport Other\n'
        'value :: Int\nvalue = answer\n')
    self.command(':load', str(path))
    self.assertEqual(self.ask('value'), ['43'])
    with self.assertRaises(curry.StaleError):
      curry.eval(old.answer).one()

  def test_first_load_interrupt_next_load_resets(self):
    self.fresh_repl()
    original = curry.import_
    def importing(name, *args, **kwargs):
      module = original(name, *args, **kwargs)
      if name == str(self.root / 'Other.curry'):
        raise KeyboardInterrupt()
      return module
    with mock.patch.object(curry, 'import_', side_effect=importing):
      with self.assertRaises(KeyboardInterrupt):
        self.command(':load', str(self.root / 'Other.curry'))
    with mock.patch.object(curry, 'reset', wraps=curry.reset) as reset:
      self.load_rules()
    reset.assert_called_once()

  def test_first_load_recovery_failure_next_load_resets(self):
    self.fresh_repl()
    original_import, original_reset = curry.import_, curry.reset
    def importing(name, *args, **kwargs):
      if name == str(self.root / 'Other.curry'):
        raise KeyboardInterrupt()
      return original_import(name, *args, **kwargs)
    def resetting(**flags):
      original_reset(**flags)
      raise RuntimeError('injected recovery failure')
    with mock.patch.object(curry, 'import_', side_effect=importing), \
        mock.patch.object(curry, 'reset', side_effect=resetting):
      with self.assertRaisesRegex(RuntimeError, 'injected recovery failure'):
        self.command(':load', str(self.root / 'Other.curry'))
    with mock.patch.object(curry, 'reset', wraps=curry.reset) as reset:
      self.load_rules()
    reset.assert_called_once()

  def test_load_missing_file(self):
    path = self.root / 'Missing.curry'
    with self.assertRaises(curry.ModuleLookupError):
      self.command(':load', str(path))
    self.assert_load_pending(path)
    self.write('Missing', 'module Missing where\nanswer :: Int\nanswer = 20\n')
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['20'])
    self.check_next_load('Missing', 25)

  def test_load_after_first_failure_starts_session(self):
    self.fresh_repl()
    before = curry.import_('Other')
    with self.assertRaises(curry.ModuleLookupError):
      self.command(':load', str(self.root / 'Missing.curry'))
    self.load_rules()
    self.assertFalse(self.repl.reload_pending)
    self.assertEqual(self.scope(), ['Rules'])
    with self.assertRaises(curry.StaleError):
      curry.eval(before.answer).one()

  def test_load_interrupt(self):
    original = curry.import_
    path = str(self.root / 'Other.curry')
    def interrupt(name, *args, **kwargs):
      if name == path:
        raise KeyboardInterrupt()
      return original(name, *args, **kwargs)
    with mock.patch.object(curry, 'import_', side_effect=interrupt):
      self.repl.command, self.repl.args = ':load', [path]
      trap()(commands.cmdLoad)(self.repl)
    self.assert_load_pending(path)
    self.assertEqual(self.ask('True'), ['True'])
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['42'])
    self.check_next_load('Other', 44)

  def test_edited_import(self):
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(13, 22)])
    old_module, old_added = self.repl.module, list(self.repl.added)
    old_term = curry.parse('grandchild "p1"', imports=commands.imports(self.repl))
    with mock.patch.object(curry, 'reload', create=True) as reload:
      self.write('Facts', facts(True))
      self.command(':r')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])
    reload.assert_not_called()
    self.assertIsNot(self.repl.module, old_module)
    self.assertTrue(all(new is not old for new, old in zip(self.repl.added, old_added)))
    with self.assertRaises(curry.StaleError):
      curry.eval(old_term).one()
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def test_edited_transitive_import(self):
    self.write('Bridge', 'module Bridge where\nimport Facts\n'
        'bridge :: String -> String\nbridge = parent\n')
    self.write('Rules', RULES.replace('import Facts', 'import Bridge')
        .replace('parent (parent c)', 'bridge (bridge c)'))
    self.command(':reload')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(13, 22)])
    self.write('Facts', facts(True))
    self.command(':reload')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])

  def test_edited_prompt_module(self):
    self.write('Rules', RULES.replace('parent (parent c)', 'parent c'))
    self.command(':reload')
    self.assertCountEqual(self.ask('grandchild "p1"'), ['"p4"', '"p5"', '"p6"'])

  def test_edited_add_module(self):
    self.write('Other', 'module Other where\nanswer :: Int\nanswer = 43\n')
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['43'])
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def test_import_added_and_removed(self):
    self.write('NewFacts', facts(True).replace('module Facts', 'module NewFacts'))
    self.write('Rules', RULES.replace('import Facts', 'import NewFacts'))
    self.command(':reload')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])
    self.assertIn('NewFacts', curry.modules)
    self.assertNotIn('Facts', curry.modules)
    self.write('Rules', 'module Rules where\nvalue :: Int\nvalue = 9\n')
    self.command(':reload')
    self.assertEqual(self.ask('value'), ['9'])
    self.assertNotIn('NewFacts', curry.modules)

  def test_settings_and_options_survive(self):
    logger = logging.getLogger('curry')
    self.addCleanup(logger.setLevel, logger.level)
    for name, value in [('inline_budget', '0'), ('rotation', 'steps:200'),
        ('checker', 'True'), ('search', 'dfs'), ('jit', 'off')]:
      self.command(':set', name, value)
    self.command(':set', 'v0')
    self.command(':set', '+time')
    self.command(':set', 'args', 'one "two words"')
    path = list(curry.path)
    flags = dict(curry.flags)
    options = dict(self.repl.options.values)
    pakcs = dict(self.repl.pakcs_options)
    loaded = self.repl.loaded, self.repl.loaded_name
    action, batch = self.repl.action, self.repl.batch
    self.command(':reload')
    self.assertEqual(dict(curry.flags), flags)
    self.assertEqual(self.repl.options.values, options)
    self.assertEqual(list(curry.path), path)
    self.assertEqual(curry.program_arguments, ['one', 'two words'])
    self.assertEqual(curry.program_name, 'Rules')
    self.assertEqual(self.repl.pakcs_options, pakcs)
    self.assertEqual(self.repl.verbosity, 0)
    self.assertEqual((self.repl.loaded, self.repl.loaded_name), loaded)
    self.assertIs(self.repl.action, action)
    self.assertEqual(self.repl.batch, batch)
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def broken(self, name='Facts'):
    self.write(name, 'module %s where\nbroken = )\n' % name)
    with self.assertRaisesRegex(curry.CompileError,
        r'%s\.curry:\d+:\d+.*Error:' % name):
      self.command(':reload')
    self.assert_pending()

  def assert_pending(self):
    self.assertIs(self.repl.module, curry.modules['Prelude'])
    self.assertEqual(self.scope(), ['Prelude'])
    self.assertEqual(self.repl.added, [])
    self.assertEqual(self.repl.loaded, str(self.root / 'Rules.curry'))
    self.assertEqual(self.repl.loaded_name, 'Rules')
    self.assertEqual(self.repl.added_names, ['Other', 'Extra'])
    self.assertEqual(curry.program_name, 'Rules')
    self.assertEqual(curry.flags['jit'], 'off')
    self.assertIn(str(self.root), curry.path)

  def test_failure_twice_and_retry(self):
    curry.program_arguments = ['kept']
    self.broken()
    self.broken()
    self.assertEqual(curry.program_arguments, ['kept'])
    self.assertEqual(self.ask('1 + 1 :: Int'), ['2'])
    with self.assertRaises(curry.CompileError):
      self.ask('grandchild "p1"')
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
      self.command(':type', 'True')
    self.assertEqual(output.getvalue(), 'True :: Bool\n')
    with self.assertRaises(curry.CompileError):
      self.command(':type', 'grandchild "p1"')
    self.write('Facts', facts(True))
    self.command(':reload')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])
    self.assertEqual(curry.program_arguments, ['kept'])

  def test_failed_prompt_and_add_module(self):
    self.broken('Rules')
    self.write('Rules', RULES)
    self.broken('Other')
    self.write('Other', 'module Other where\nanswer = True\n')
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['True'])
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def test_missing_file_and_load_exception(self):
    path = self.root / 'Rules.curry'
    path.unlink()
    self.remove_products('Rules')
    with self.assertRaises(curry.ModuleLookupError):
      self.command(':reload')
    self.assert_pending()
    self.write('Rules', RULES)
    original = curry.import_
    def fail(name, *args, **kwargs):
      if name == 'Extra':
        raise RuntimeError('injected load error')
      return original(name, *args, **kwargs)
    with mock.patch.object(curry, 'import_', side_effect=fail):
      with self.assertRaisesRegex(RuntimeError, 'injected load error'):
        self.command(':reload')
    self.assert_pending()
    self.command(':reload')
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def test_literate_reload(self):
    self.literate_restart(':reload')

  def test_literate_set(self):
    self.literate_restart(':set', 'jit', 'off')

  def literate_restart(self, *command):
    path = self.root / 'Literate.lcurry'
    text = '> module Literate where\n\n> value :: Int\n> value = %d\n'
    path.write_text(text % 1, encoding='ascii')
    self.command(':load', str(path))
    self.assertEqual(self.ask('value'), ['1'])
    self.write_file(path, text % 2)
    self.command(*command)
    self.assertEqual(self.ask('value'), ['2'])

  @cytest.posix_only("Windows resolves 'link\\..' by the text of the path")
  def test_symlink_parent_extensionless_restart(self):
    self.symlink_parent_restart('Program')

  @cytest.posix_only("Windows resolves 'link\\..' by the text of the path")
  def test_symlink_parent_literate_restart(self):
    self.symlink_parent_restart('Program.lcurry')

  def symlink_parent_restart(self, filename):
    work, target, second = [self.root / name
        for name in ('work', 'target', 'second')]
    work.mkdir()
    (target / 'sub').mkdir(parents=True)
    second.mkdir()
    try:
      (work / 'link').symlink_to(target / 'sub', target_is_directory=True)
    except (OSError, NotImplementedError) as error:
      self.skipTest('directory symbolic links unavailable: %s' % error)
    path = target / filename
    text = 'module Program where\nanswer :: Int\nanswer = %d\n'
    if filename.endswith('.lcurry'):
      text = ''.join('> ' + line + '\n' for line in text.splitlines())
    argument = os.path.join('link', '..', filename)
    for restart in ((':reload',), (':set', 'checker', 'True')):
      for changed_directory in (False, True):
        with self.subTest(restart=restart, changed_directory=changed_directory):
          curry.reset(interpret='new', jit='off')
          self.write_file(path, text % 1)
          with contextlib.chdir(work):
            self.command(':load', argument)
            self.assertEqual(self.ask('answer'), ['1'])
            # The directory as the process names it (a temporary directory
            # can lie behind a link); the argument is not collapsed.
            self.assertEqual(self.repl.loaded_target,
                os.path.join(os.getcwd(), argument))
            self.write_file(path, text % 2)
            with contextlib.chdir(second if changed_directory else work):
              self.command(':set', 'path', str(second))
              self.command(*restart)
              self.assertEqual(self.ask('answer'), ['2'])

  def test_file_selection_survives_path_and_directory_change(self):
    second = self.root / 'second'
    second.mkdir()
    (second / 'Other.curry').write_text(
        'module Other where\nanswer :: Int\nanswer = 99\n', encoding='ascii')
    with contextlib.chdir(self.root):
      self.command(':load', 'Other.curry')
    self.command(':set', 'path', str(second))
    with contextlib.chdir(second):
      self.command(':reload')
      self.assertEqual(self.ask('answer'), ['42'])
      self.command(':set', 'checker', 'True')
      self.assertEqual(self.ask('answer'), ['42'])

  def test_module_selection_follows_path(self):
    self.command(':load', 'Other')
    second = self.root / 'second'
    second.mkdir()
    (second / 'Other.curry').write_text(
        'module Other where\nanswer :: Int\nanswer = 99\n', encoding='ascii')
    self.command(':set', 'path', str(second))
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['99'])
    curry.reset(interpret='new', jit='off')
    self.command(':load', 'Other')
    self.assertEqual(self.ask('answer'), ['99'])

  def test_namespace_reload_and_set(self):
    self.command(':load', 'Data')
    for command in ((':set', 'jit', 'off'), (':reload',)):
      self.command(*command)
      self.assertEqual(self.scope(), ['Data'])
      self.assertFalse(self.repl.reload_pending)

  def test_source_free_products_reload(self):
    # Like the importer's source-free receipts, retain the products beside
    # the nominal source and remove only the source after translation.
    self.command(':load', 'Other')
    (self.root / 'Other.curry').unlink()
    curry.reset(interpret='new', jit='off')
    self.command(':load', 'Other')
    self.assertEqual(self.ask('answer'), ['42'])
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['42'])

  def test_source_free_relative_file_restart(self):
    self.command(':load', 'Other')
    (self.root / 'Other.curry').unlink()
    second = self.root / 'second'
    second.mkdir()
    (second / 'Other.curry').write_text(
        'module Other where\nanswer :: Int\nanswer = 99\n', encoding='ascii')
    for restart in ((':reload',), (':set', 'checker', 'True')):
      with self.subTest(restart=restart):
        curry.reset(interpret='new', jit='off')
        with contextlib.chdir(self.root):
          self.command(':load', 'Other.curry')
          self.assertEqual(self.ask('answer'), ['42'])
        with contextlib.chdir(second):
          self.command(*restart)
          self.assertEqual(self.ask('answer'), ['42'])

  def test_write_file_timestamp_deadline(self):
    path = mock.Mock()
    path.stat.return_value.st_mtime_ns = 10
    with mock.patch.object(time, 'monotonic', side_effect=[0, 30]):
      with self.assertRaisesRegex(AssertionError, 'before=10, after=10'):
        self.write_file(path, 'unchanged timestamp')

  def test_deleted_file_with_products_matches_load(self):
    path = self.root / 'Rules.curry'
    path.unlink()
    self.command(':reload')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(13, 22)])
    curry.reset(interpret='new', jit='off')
    self.command(':load', str(path))
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(13, 22)])

  def test_deleted_file_has_load_error_and_retries(self):
    path = self.root / 'Rules.curry'
    path.unlink()
    self.remove_products('Rules')
    with self.assertRaises(curry.ModuleLookupError) as reload_error:
      self.command(':reload')
    self.assert_pending()
    with self.assertRaises(curry.ModuleLookupError) as load_error:
      self.command(':load', str(path))
    self.assertEqual(str(reload_error.exception), str(load_error.exception))
    self.assertIn('Curry file does not exist:', str(reload_error.exception))
    self.assert_load_pending(path)
    self.write('Rules', RULES)
    self.command(':reload')
    self.assertEqual(self.scope(), ['Rules'])

  def test_failed_load_replaces_retry(self):
    self.broken()
    with self.assertRaises(curry.ModuleLookupError):
      self.command(':load', 'NoSuchReloadProgram')
    self.assert_load_pending('NoSuchReloadProgram')
    self.write('NoSuchReloadProgram',
        'module NoSuchReloadProgram where\nanswer :: Int\nanswer = 21\n')
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['21'])

  def run_off_recovery_case(self, method):
    # Keep mapped objects in a child; the parent can remove DLLs after it exits.
    code = r'''
from unit_repl_reload import TestREPLReload
case = TestREPLReload()
case.root = pathlib.Path(directory)
case.answers = []
case.repl = REPL([':load', str(case.root / 'Rules.curry')],
    action=lambda repl, value: case.answers.append(curry.show(value)))
for name in ('Other', 'Extra'):
  case.command(':add', name)
getattr(case, method)()
'''
    proc = subprocess.run([sys.executable, '-c',
        'import curry, pathlib\nfrom curry.tools.repl.repl import REPL\n'
        'curry.reset(interpret="new", jit="off")\n'
        'directory = %r\nmethod = %r\n' % (str(self.root), method) + code],
        text=True, capture_output=True, timeout=240)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

  def off_recovery_without_session(self):
    from curry.interpreter import session
    self.command(':load', str(self.root / 'Other.curry'))
    original = session._reset_session
    def resetting(interp, flags, **kwargs):
      with mock.patch.object(interp, '_import_',
          side_effect=RuntimeError('Prelude unavailable')):
        original(interp, flags, **kwargs)
    with mock.patch.object(session, '_reset_session', side_effect=resetting):
      with self.assertRaisesRegex(RuntimeError, 'Prelude unavailable'):
        self.command(':set', 'interpret', 'off')
    self.assertEqual(curry.flags['interpret'], 'off')
    self.assertIsNone(self.repl.module)
    self.assertTrue(self.repl.reload_pending)

  def remembered_record(self):
    return (self.repl.loaded, self.repl.loaded_target,
        self.repl.loaded_name, self.repl.loaded_source, curry.program_name)

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  def test_recovery_selection_interrupt_flag_retry_populates(self):
    self.run_off_recovery_case('check_recovery_selection_interrupt_flag_retry_populates')

  def check_recovery_selection_interrupt_flag_retry_populates(self):
    self.off_recovery_without_session()
    populated = self.repl.session_populated
    before = self.remembered_record()
    original = commands._program_selection
    def selecting(arg):
      if arg != 'Prelude':
        raise KeyboardInterrupt()
      return original(arg)
    with mock.patch.object(commands, '_program_selection', side_effect=selecting):
      with self.assertRaises(KeyboardInterrupt):
        self.command(':load', str(self.root / 'Other.curry'))
    self.assertEqual(self.repl.session_populated, populated)
    self.assertEqual(self.remembered_record(), before)
    self.command(':set', 'interpret', 'new')
    self.assertEqual(self.ask('answer'), ['42'])
    self.assertTrue(self.repl.session_populated)
    before = self.repl.module
    self.write('Other', 'module Other where\nanswer :: Int\nanswer = 43\n')
    self.command(':load', str(self.root / 'Other.curry'))
    self.assertEqual(self.ask('answer'), ['43'])
    with self.assertRaises(curry.StaleError):
      curry.info(before)

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  def test_off_recovery_missing_preserves_record_and_retry(self):
    self.run_off_recovery_case('check_off_recovery_missing_preserves_record_and_retry')

  def check_off_recovery_missing_preserves_record_and_retry(self):
    self.off_recovery_without_session()
    missing = self.root / 'Missing.curry'
    with self.assertRaises(curry.ModuleLookupError):
      self.command(':load', str(missing))
    self.assert_load_pending(missing)
    pending = self.remembered_record()
    self.write('Missing', 'module Missing where\nanswer = (\n')
    with self.assertRaises(curry.CompileError):
      self.command(':set', 'interpret', 'new')
    self.assertEqual(self.remembered_record(), pending)
    self.write('Missing', 'module Missing where\nanswer :: Int\nanswer = 43\n')
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['43'])
    self.assert_program_record('Missing')

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  def test_off_ordinary_missing_preserves_record(self):
    self.run_off_recovery_case('check_off_ordinary_missing_preserves_record')

  def check_off_ordinary_missing_preserves_record(self):
    self.command(':load', str(self.root / 'Other.curry'))
    self.command(':set', 'interpret', 'off')
    missing = self.root / 'Missing.curry'
    settings = dict(curry.flags), list(curry.path)
    module = self.repl.module
    with self.assertRaises(curry.ModuleLookupError):
      self.command(':load', str(missing))
    self.assert_load_pending(missing)
    self.assertEqual((dict(curry.flags), curry.path), settings)
    self.assertIsNone(self.repl.loaded_name)
    self.assertIsNone(self.repl.loaded_source)
    with self.assertRaises(curry.StaleError):
      curry.info(module)
    self.write('Missing', 'module Missing where\nanswer :: Int\nanswer = 43\n')
    self.command(':reload')
    self.assertEqual(self.ask('answer'), ['43'])
    self.assert_program_record('Missing')

  def test_recovery_reset_fails_after_prelude(self):
    original = curry.reset
    calls = []
    def resetting(**flags):
      calls.append(flags)
      original(**flags)
      if len(calls) == 1:
        raise KeyboardInterrupt()
      raise RuntimeError('injected recovery failure')
    with mock.patch.object(curry, 'reset', side_effect=resetting):
      with self.assertRaisesRegex(RuntimeError, 'injected recovery failure'):
        self.command(':set', 'checker', 'True')
    self.assertEqual(len(calls), 2)
    self.assert_pending()
    self.assertEqual(self.repl.options.values, dict(curry.flags))
    self.assertTrue(curry.flags['checker'])
    self.assertEqual(self.ask('True'), ['True'])
    self.command(':reload')
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def test_recovery_without_prelude_retries(self):
    from curry.interpreter import session
    for retry in ((':reload',), (':set', 'checker', 'True'),
        (':load', str(self.root / 'Other.curry'))):
      with self.subTest(retry=retry):
        self.command(':load', str(self.root / 'Rules.curry'))
        self.command(':add', 'Other')
        self.command(':add', 'Extra')
        original = session._reset_session
        def resetting(interp, flags, **kwargs):
          # The real reset invalidates the old session, but its Prelude
          # import fails before a current Prelude is available.
          with mock.patch.object(interp, '_import_',
              side_effect=RuntimeError('Prelude unavailable')):
            original(interp, flags, **kwargs)
        with mock.patch.object(session, '_reset_session', side_effect=resetting):
          with self.assertRaisesRegex(RuntimeError, 'Prelude unavailable'):
            self.command(':reload')
        self.assertIsNone(self.repl.module)
        self.assertTrue(self.repl.reload_pending)
        self.assertEqual(self.repl.added_names, ['Other', 'Extra'])
        self.assertEqual(self.repl.options.values, dict(curry.flags))
        for command in ((':eval', 'True'), (':type', 'True'),
            (':add', 'Other'), (':save', 'True')):
          with self.assertRaisesRegex(ValueError, ':reload'):
            self.command(*command)
        self.command(*retry)
        self.assertFalse(self.repl.reload_pending)
        self.assertEqual(self.scope(), ['Other'] if retry[0] == ':load'
            else ['Rules', 'Other', 'Extra'])

  def test_set_retries_after_failure(self):
    self.broken()
    with self.assertRaises(curry.CompileError):
      self.command(':set', 'inline_budget', '0')
    self.assert_pending()
    self.assertEqual(curry.flags['inline_budget'], 0)
    self.write('Facts', facts(True))
    self.command(':set', 'checker', 'True')
    self.assertCountEqual(self.ask('grandchild "p1"'),
        ['"p%d"' % i for i in range(14, 22)])
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def test_load_replaces_retry(self):
    self.broken()
    self.command(':load', str(self.root / 'Other.curry'))
    self.assertEqual(self.repl.loaded_name, 'Other')
    self.assertEqual(self.repl.added_names, [])
    self.command(':reload')
    self.assertEqual(self.scope(), ['Other'])
    self.assertEqual(self.ask('answer'), ['42'])

  def test_commands_between_failure_and_retry(self):
    self.broken()
    for command in (':add', ':save'):
      with self.assertRaisesRegex(ValueError, ':reload'):
        self.command(command, 'Other' if command == ':add' else 'True')
    with contextlib.redirect_stderr(io.StringIO()):
      self.command(':set')
    self.command(':set', 'args', 'retry')
    self.command(':set', 'path', str(self.root))
    self.command(':set', '+time')
    with self.assertRaises(ValueError):
      self.command(':reload', 'argument')
    self.assert_pending()
    with self.assertRaises(SystemExit):
      self.command(':quit')
    self.assert_pending()
    with mock.patch('builtins.input', return_value=':r'):
      self.repl.read()
    self.assertEqual(self.repl.command, ':reload')
    with mock.patch('builtins.input', side_effect=EOFError):
      with self.assertRaises(SystemExit):
        self.repl.read()
    self.assert_pending()

  def test_no_program_and_argument(self):
    curry.reset(interpret='new', jit='off')
    repl = REPL([])
    before = repl.module
    repl.args = []
    with self.assertRaisesRegex(curry.exceptions.LoadError, 'No program loaded'):
      commands.cmdReload(repl)
    self.assertIs(repl.module, before)
    with self.assertRaisesRegex(ValueError, 'takes no arguments'):
      self.command(':reload', 'Rules')

  def test_only_added_scope(self):
    curry.reset(interpret='new', jit='off')
    self.repl = REPL([], action=lambda repl, value:
        self.answers.append(curry.show(value)))
    self.command(':add', 'Other')
    self.write('Other', 'module Other where\nanswer :: Int\nanswer = 43\n')
    self.command(':reload')
    self.assertEqual(self.scope(), ['Prelude', 'Other'])
    self.assertEqual(self.ask('answer'), ['43'])
    self.write('Other', 'module Other where\nbroken = )\n')
    with self.assertRaises(curry.CompileError):
      self.command(':reload')
    self.assertEqual(self.scope(), ['Prelude'])
    self.assertEqual(self.repl.added_names, ['Other'])
    with self.assertRaisesRegex(ValueError, ':reload'):
      self.command(':add', 'Extra')
    self.write('Other', 'module Other where\nanswer :: Int\nanswer = 44\n')
    self.command(':set', 'checker', 'True')
    self.assertEqual(self.scope(), ['Prelude', 'Other'])
    self.assertEqual(self.ask('answer'), ['44'])

  def test_interrupt_during_import(self):
    original = curry.import_
    def interrupt(name, *args, **kwargs):
      if name == 'Extra':
        raise KeyboardInterrupt()
      return original(name, *args, **kwargs)
    with mock.patch.object(curry, 'import_', side_effect=interrupt):
      self.repl.args = []
      trap()(commands.cmdReload)(self.repl)
    self.assert_pending()
    self.assertEqual(self.ask('True'), ['True'])
    self.command(':reload')
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  def test_interrupt_during_error_recovery(self):
    self.write('Rules', 'module Rules where\nbroken = )\n')
    original = curry.import_
    interrupted = []
    def importing(name, *args, **kwargs):
      if name == 'Prelude' and not interrupted:
        interrupted.append(None)
        raise KeyboardInterrupt()
      return original(name, *args, **kwargs)
    with mock.patch.object(curry, 'import_', side_effect=importing):
      with self.assertRaises(KeyboardInterrupt):
        self.command(':reload')
    self.assert_pending()
    self.assertEqual(self.ask('True'), ['True'])
    self.write('Rules', RULES)
    self.command(':reload')
    self.assertEqual(self.scope(), ['Rules', 'Other', 'Extra'])

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  def test_off_refuses_without_change(self):
    self.off_restart('reload', changed=False)

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  def test_off_load_continues_without_notice(self):
    self.off_restart('load', changed=False)

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  @cytest.posix_only('rebuilds a compiled object while the process maps its path')
  def test_off_reload_changed_object_recovers(self):
    self.off_restart('reload', changed=True)

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  @cytest.posix_only('rebuilds a compiled object while the process maps its path')
  def test_off_load_changed_object_recovers(self):
    self.off_restart('load', changed=True)

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  @cytest.posix_only('rebuilds a compiled object while the process maps its path')
  def test_off_recovery_error_reports_refusal(self):
    self.off_restart('reload', changed=True, recovery='error')

  @unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
  @cytest.posix_only('rebuilds a compiled object while the process maps its path')
  def test_off_recovery_interrupt_reports_refusal(self):
    self.off_restart('reload', changed=True, recovery='interrupt')

  def test_compile_recovery_error_output(self):
    failure = curry.CompileError('original compile failure')
    failure.add_note('compiler detail')
    with mock.patch.object(commands, 'load_program', side_effect=failure), \
         mock.patch.object(curry, 'import_', side_effect=RuntimeError('recovery failed')), \
         contextlib.redirect_stderr(io.StringIO()) as err:
      trap()(REPL.set_flags)(self.repl)
    self.assertEqual(err.getvalue(),
        'ERROR: original compile failure\ncompiler detail\nERROR: recovery failed\n')

  def off_restart(self, route, changed, recovery=None):
    # The child owns the mapped objects; cleanup runs after it exits.
    code = r"""
import contextlib, io, os, warnings
from unittest import mock
import curry
from curry.backends.cxx import curryrtbindings as rt
from curry.tools.repl.repl import REPL, trap
from curry.tools.repl import commands
curry.reset(interpret='off', jit='off', checker=True)
path = root / 'Other.curry'
repl = REPL([':load', str(path)])
repl.command, repl.args = ':add', ['Extra']
repl.eval()
curry.program_arguments = ['kept', 'arguments']
repl.pakcs_options['time'] = True
repl.verbosity = 2
before = repl.module
old = before.answer
session = curry._interpreter_._session
record = rt.object_mappings('Other')
selection = repl.loaded, repl.loaded_target, repl.loaded_name, repl.loaded_source
settings = dict(curry.flags), list(curry.path), dict(repl.pakcs_options)
if changed:
  stamp = path.stat().st_mtime_ns
  path.write_text('module Other where\nanswer :: Int\nanswer = 43\n', encoding='ascii')
  os.utime(path, ns=(stamp + 1, stamp + 1))
repl.command = ':' + route
repl.args = [str(path)] if route == 'load' else []
out, err = io.StringIO(), io.StringIO()
original_import = curry.import_
recovery_calls = []
def importing(name, *args, **kwargs):
  if name == 'Prelude' and recovery and not recovery_calls:
    recovery_calls.append(name)
    if recovery == 'interrupt':
      raise KeyboardInterrupt()
    raise RuntimeError('recovery failed')
  return original_import(name, *args, **kwargs)
with mock.patch.object(curry, 'import_', side_effect=importing), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), warnings.catch_warnings(record=True) as notices:
  warnings.simplefilter('always', curry.CurryWarning)
  trap()(REPL.eval)(repl)
assert curry._interpreter_._session is not session
assert not notices, notices
assert dict(curry.flags) == settings[0]
assert curry.path == settings[1]
assert repl.pakcs_options == settings[2]
assert repl.verbosity == 2
assert curry.program_arguments == ['kept', 'arguments']
assert curry.program_name == 'Other'
assert rt.object_mappings('Other') == record
try:
  curry.eval(old).one()
except curry.StaleError:
  pass
else:
  raise AssertionError('old session remained usable')
if changed:
  expected = ("ERROR: Cannot load compiled object for module 'Other': "
      "this process already mapped a different object for that name. "
      "Start a new process; curry.reset() does not unload compiled objects.\n")
  if recovery:
    expected += ('KeyboardInterrupt during recovery\n' if recovery == 'interrupt'
                 else 'ERROR: recovery failed\n')
  assert err.getvalue() == expected, (out.getvalue(), err.getvalue())
  assert out.getvalue() == ''
  assert repl.status == 1
  assert repl.module.__name__ == 'Prelude'
  assert repl.added == []
  assert repl.reload_pending
  assert (repl.loaded, repl.loaded_target) == selection[:2]
  if route == 'reload':
    assert (repl.loaded_name, repl.loaded_source) == selection[2:]
    assert repl.added_names == ['Extra']
  else:
    assert repl.loaded_name is None and repl.loaded_source is None
    assert repl.added_names == []
  assert curry.eval(curry.parse('True', imports=commands.imports(repl))).one() is True
  # A setting change retries the remembered selection from its current image.
  repl.set_flags(interpret='new', jit='off')
  assert curry.eval(repl.module.answer).one() == 43
  assert not repl.reload_pending
  assert [m.__name__ for m in repl.added] == (['Extra'] if route == 'reload' else [])
  print(expected, end='')
else:
  assert out.getvalue() == err.getvalue() == ''
  assert repl.module is not before
  assert repl.status == 0 and not repl.reload_pending
  assert (repl.loaded, repl.loaded_target, repl.loaded_name, repl.loaded_source) == selection
  assert [m.__name__ for m in repl.added] == (['Extra'] if route == 'reload' else [])
  assert curry.eval(repl.module.answer).one() == 42
  print('unchanged object: new session, answer 42, no output')
"""
    prefix = 'import pathlib\nroot = pathlib.Path(%r)\nroute, changed, recovery = %r\n' % (
        str(self.root), (route, changed, recovery))
    proc = cytest.run_in_subprocess(prefix + code, timeout=240)
    print(proc.stdout, end='')
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

  def test_process_stdin(self):
    proc = subprocess.run([sys.executable, '-m', 'curry.tools.repl',
        ':set', 'interpret', 'new', ':set', 'jit', 'off'],
        input=':load %s\n:add Other\n:r\n:eval answer\n:quit\n' %
            (self.root / 'Rules.curry'),
        text=True, capture_output=True, timeout=120)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout, 'Prelude> Rules> Rules> Rules> 42\nRules> ')
    self.assertEqual(proc.stderr, '')


@unittest.skipUnless(config.cxx_tool(), 'a C++ compiler is required')
class TestCompiledReload(cytest.TestCase):
  def run_case(self, route, aot=False):
    # Each case owns a process: mapped native objects outlive curry.reset().
    code = r'''
import curry, os, pathlib, tempfile
from curry.backends.cxx import curryrtbindings as rt
from curry.tools.repl.repl import REPL
from curry.tools.repl import commands
root = pathlib.Path(directory)
leaf = root / 'ReloadLeaf.curry'
top = root / 'ReloadTop.curry'
leaf.write_text('module ReloadLeaf where\nvalue :: Int\nvalue = 1\n')
top.write_text('module ReloadTop where\nimport ReloadLeaf\nanswer :: Int\nanswer = value\n')
curry.reset(interpret='new', jit='hot' if AOT else 'eager',
    jit_backend='auto' if AOT else 'cxx')
curry.path.insert(0, directory)
if AOT:
  curry.reset(interpret='off', jit='off')
  from curry.toolchain import plans
  plan = plans.makeplan(curry._interpreter_, flags=plans.MAKE_ALL)
  for source in (leaf, top):
    curry.toolchain.makecurry(plan, str(source), curry.path, is_sourcefile=True)
  curry.reset(interpret='new', jit='hot', jit_backend='auto')
repl = REPL([':load', str(top)])
module = repl.module
assert curry.eval(module.answer).one() == 1
curry.wait()
assert not rt.icurry_is_interpreted(module.answer.info)
before = leaf.stat().st_mtime_ns
leaf.write_text('module ReloadLeaf where\nvalue :: Int\nvalue = 2\n')
stat = leaf.stat()
if stat.st_mtime_ns <= before:
  os.utime(leaf, ns=(stat.st_atime_ns, before + 1))
if ROUTE == 'reload':
  repl.args = []
  commands.cmdReload(repl)
  module = repl.module
elif ROUTE == 'set':
  repl.set_flags()
  module = repl.module
else:
  curry.reset(interpret='new', jit='eager', jit_backend='cxx')
  module = curry.import_('ReloadTop')
answer = curry.eval(module.answer).one()
print('route=%s aot=%s answer=%s' % (ROUTE, AOT, answer), flush=True)
assert answer == 2
if AOT:
  assert rt.icurry_is_interpreted(module.answer.info)
  assert rt.icurry_is_interpreted(curry.modules['ReloadLeaf'].value.info)
'''
    # The parent owns cleanup after the child exits: Windows keeps mapped
    # DLL files open for the process lifetime.
    with tempfile.TemporaryDirectory() as directory:
      proc = subprocess.run([sys.executable, '-c',
          'directory = %r\nROUTE = %r\nAOT = %r\n' % (directory, route, aot) + code],
          text=True, capture_output=True, timeout=240)
    print(proc.stdout.strip())
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

  def test_cxx_jit_reload_reads_edit(self):
    self.run_case('reload')

  def test_cxx_jit_set_reads_edit(self):
    self.run_case('set')

  def test_cxx_jit_reset_reads_edit(self):
    self.run_case('reset')

  def test_aot_import_edit(self):
    self.run_case('reload', aot=True)
