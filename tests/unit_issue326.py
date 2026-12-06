'''Issue #326: the REPL restarts its program and added scope.'''
import cytest # from ./lib; must be first
import os, pathlib, tempfile
import curry

OLD = 'module Dep326 where\ndata Color = Red | Blue\nmake :: Color\nmake = Red\n'
NEW = OLD.replace('Red | Blue', 'Blue | Red').replace('make = Red', 'make = Blue')
READER = '''module Reader326 where
import Dep326
choose :: Color -> Bool
choose Red = True
choose Blue = False
makeReader :: Color
makeReader = make
colors :: [Color]
colors = [make]
'''


class TestReloadImporters(cytest.TestCase):
  def setUp(self):
    super().setUp()
    curry.reset(interpret='all', jit='off', inline_budget=1000)
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.root = pathlib.Path(self.directory.name)
    curry.path.insert(0, str(self.root))
    self.write('Dep326', OLD)
    self.dep = curry.import_('Dep326')

  def write(self, name, text):
    path = self.root / (name + '.curry')
    path.write_text(text, encoding='ascii')
    return path


  def value(self, goal):
    return curry.eval(goal).one()


  def test_repl_add_keeps_scope(self):
    from curry.tools.repl import repl, commands
    self.write('Reader326', READER)
    prompt = repl.REPL([':load', str(self.root / 'Dep326.curry')])
    prompt.args = ['Reader326']
    commands.cmdAdd(prompt)
    reader, = prompt.added
    scope = commands.imports(prompt)
    path = self.root / 'Dep326.curry'
    before = path.stat().st_mtime_ns
    self.write('Dep326', NEW)
    stat = path.stat()
    if stat.st_mtime_ns <= before:
      os.utime(path, ns=(stat.st_atime_ns, before + 1))
    prompt.args = []
    commands.cmdReload(prompt)
    self.assertIsNot(prompt.module, self.dep)
    self.assertIsNot(prompt.added[0], reader)
    self.assertEqual([m.__name__ for m in commands.imports(prompt)],
        [m.__name__ for m in scope])
    with self.assertRaises(curry.StaleError):
      self.value(reader.choose(self.dep.Red))
    reader = prompt.added[0]
    self.assertIs(self.value(reader.choose(prompt.module.Red)), True)
    self.assertEqual(curry.show(self.value(curry.parse('colors',
        imports=commands.imports(prompt)))), '[Blue]')


  def test_retained_metadata_after_reset_is_stale(self):
    self.write('Reader326', READER)
    reader = curry.import_('Reader326')
    records = [curry.info(module) for module in (self.dep, reader)]
    curry.reset(interpret='all', jit='off')
    for record in records:
      for field in ('symbols', 'types', 'name', 'file'):
        with self.subTest(field=field):
          with self.assertRaisesRegex(curry.StaleError, 'reset'):
            getattr(record, field)


  def test_inlined_importer(self):
    self.write('Reader326', READER)
    reader = curry.import_('Reader326')
    impl = curry.inspect.getimpl(reader.colors)
    self.assertIn('<Red>', impl)
    self.assertNotIn('<make>', impl)
    self.assertEqual(curry.show(self.value(reader.colors)), '[Red]')


if __name__ == '__main__':
  unittest.main()
