'''CPM paths retain the platform's meaning of a link followed by '..'.'''
import cytest # from ./lib; must be first
import json, os, pathlib, subprocess, sys, tempfile, unittest
import curry


class TestCpmLinkPaths(cytest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.root = pathlib.Path(os.path.realpath(self.directory.name))
    self.addCleanup(os.chdir, os.getcwd())
    for directory in ('target/sub', 'project', 'work'):
      (self.root / directory).mkdir(parents=True)
    os.chdir(self.root)

  def link(self, target, name):
    try:
      os.symlink(target, name, target_is_directory=True)
    except (OSError, NotImplementedError) as error:
      self.skipTest('directory symlinks unavailable: %s' % error)

  def package(self, directory, sources):
    (directory / 'package.json').write_text(json.dumps(dict(
        name=directory.name, version='0.0.1', sourceDirs=sources)),
        encoding='ascii')

  def source_project(self):
    self.link(self.root / 'target' / 'sub', self.root / 'project' / 'link')
    self.package(self.root / 'project', [os.path.join('link', '..')])
    # Windows resolves link/.. lexically, so the source stays in project.
    source = self.root / ('project' if os.name == 'nt' else 'target')
    (source / 'Program.curry').write_text(
        'module Program where\nanswer :: Int\nanswer = 7\n', encoding='ascii')
    return source

  def test_source_directory(self):
    source = self.source_project()
    self.assertTrue((self.root / 'project' / 'link' / '..' / 'Program.curry').is_file())
    self.assertEqual(curry.cpm_path(self.root / 'project'), [str(source)])

  def test_discovered_import(self):
    source = self.source_project()
    script = '''import curry, os
from curry.toolchain import _filenames
m = curry.import_('Program')
assert curry.eval(m.answer).one() == 7
assert m.__file__ == os.path.join(os.environ['EXPECTED_SOURCE'], 'Program.curry')
icy = _filenames.icurryfilename(m.__file__)
assert os.path.isfile(icy) and os.path.isfile(icy[:-4] + '.img')
print('answer: 7; source and products: pass')
'''
    process = subprocess.run([sys.executable, '-c', script],
        cwd=self.root / 'project', text=True, capture_output=True, timeout=120,
        env=dict(os.environ, CURRYPATH='', SPRITE_CPM_PATH='1',
            EXPECTED_SOURCE=str(source)))
    self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
    self.assertIn('answer: 7', process.stdout)
    if os.name != 'nt':
      self.assertFalse((self.root / 'project' / '.curry').exists())

  def test_root_argument(self):
    self.link(self.root / 'target' / 'sub', self.root / 'project' / 'link')
    self.link(self.root / 'project' / 'link', self.root / 'work' / 'link')
    target = self.root / ('work' if os.name == 'nt' else 'target')
    self.package(target, ['sub'])
    os.chdir(self.root / 'work')
    argument = os.path.join('link', '..')
    self.assertTrue(os.path.isfile(os.path.join(argument, 'package.json')))
    for root in (argument, os.path.join(os.getcwd(), argument)):
      with self.subTest(root=root):
        self.assertEqual(curry.cpm_path(root), [str(target / 'sub')])

  def test_working_alias_spelling(self):
    self.link(self.root / 'project', self.root / 'alias')
    self.link(self.root / 'target', self.root / 'project' / 'source')
    self.package(self.root / 'project', ['source', 'source/sub/..', './extra'])
    dependency = self.root / 'project' / '.cpm' / 'packages' / 'dep-1.0.0'
    dependency.mkdir(parents=True)
    self.package(dependency, ['src'])
    expected = [os.path.abspath(os.path.join('alias', p)) for p in
        ('source', 'extra', '.cpm/packages/dep-1.0.0/src')]
    with self.assertLogs('curry.config', level='INFO') as log:
      self.assertEqual(curry.cpm_path('alias'), expected)
    self.assertEqual(log.output, ['INFO:curry.config:CPM packages found: dep-1.0.0'])

  def test_ordinary_spelling(self):
    self.package(self.root / 'project', ['./src', 'extra/../src', '../target'])
    for root in ('project', './project', os.path.join('work', '..', 'project')):
      with self.subTest(root=root):
        self.assertEqual(curry.cpm_path(root), [
            os.path.abspath(os.path.join(root, 'src')),
            os.path.abspath(os.path.join(root, '..', 'target'))])


if __name__ == '__main__':
  unittest.main()
