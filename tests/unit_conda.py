import cytest # from ./lib; must be first
from cytest.git import isolated_git_env
import sys, unittest
if sys.platform == 'win32':
  raise unittest.SkipTest('POSIX shell fixtures and ELF object inspection')
if sys.platform == 'darwin':
  raise unittest.SkipTest(
      'reads ELF objects with readelf, which macOS has no form of'
    )
from curry import config, exceptions
from curry.utility.binding import binding, del_
from unittest import mock
import curry, hashlib, json, os, re, shutil, struct, subprocess, sys
import tempfile, unittest
import importlib.util
from pathlib import Path
import tarfile
from unit_modules_review import copytree_excluding_pch

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
CONDA = os.path.join(ROOT, 'conda')
RECIPE = os.path.join(CONDA, 'recipe')
FRONTEND_RECIPE = os.path.join(CONDA, 'curry-frontend')
ENV = {
    'PATH': os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')
  , 'HOME': os.environ.get('HOME', '/')
  , 'LC_ALL': 'C.UTF-8'
  , 'TMPDIR': os.environ.get('TMPDIR', tempfile.gettempdir())
  }
if 'PYTHON_GIL' in os.environ:
  ENV['PYTHON_GIL'] = os.environ['PYTHON_GIL']

def readfile(*parts):
  with open(os.path.join(*parts)) as istream:
    return istream.read()

def run(cmd, **kwds):
  kwds.setdefault('env', ENV)
  kwds.setdefault('stdout', subprocess.PIPE)
  kwds.setdefault('stderr', subprocess.STDOUT)
  kwds.setdefault('text', True)
  kwds.setdefault('timeout', 600)
  return subprocess.run(cmd, **kwds)

def heredoc(script, tag):
  '''The text of the here-document ``tag`` of a shell script.'''
  m = re.search(r"<<'?%s'?\n(.*?)\n%s\n" % (tag, tag), script, re.S)
  assert m is not None, tag
  return m.group(1)

def launcher_text(name):
  '''
  The launcher ``name`` as build.sh writes it: the here-document with the
  name filled in and the escaped dollar signs restored.
  '''
  text = heredoc(readfile(RECIPE, 'build.sh'), 'LAUNCHER_EOF')
  return text.replace('$name', name).replace('\\$', '$') + '\n'

def make_config_value(text, name):
  '''The value of a variable in a Make.config text.'''
  m = re.search(r'^%s[ \t]*:=[ \t]*(.*)$' % re.escape(name), text, re.M)
  assert m is not None, name
  return m.group(1).strip()

class TestCondaRecipe(cytest.TestCase):
  '''
  Tests for the conda recipe scaffold under conda/.  The recipes are not
  built here; see conda/README.md.  These tests check the files and the
  build options the recipe relies on.
  '''

  def test_files(self):
    '''The recipe files exist, and the shell scripts parse.'''
    for name in ['meta.yaml', 'build.sh', 'conda_build_config.yaml']:
      self.assertTrue(os.path.isfile(os.path.join(RECIPE, name)), name)
      self.assertTrue(os.path.isfile(os.path.join(FRONTEND_RECIPE, name)), name)
    self.assertTrue(os.path.isfile(os.path.join(CONDA, 'README.md')))
    self.assertTrue(
        os.path.isfile(os.path.join(FRONTEND_RECIPE, 'LICENSE.curry-frontend'))
      )
    for recipe in [RECIPE, FRONTEND_RECIPE]:
      script = os.path.join(recipe, 'build.sh')
      self.assertTrue(os.access(script, os.X_OK), script)
      result = run(['bash', '-n', script])
      self.assertEqual(result.returncode, 0, result.stdout)

  def test_sprite_recipe(self):
    '''The Sprite recipe names the dependencies and the layout of the task.'''
    meta = readfile(RECIPE, 'meta.yaml')
    self.assertIn('name: curry', meta)
    self.assertIn('path: ../..', meta)
    self.assertIn('skip: true  # [not linux64]', meta)
    for dep in ['python >=3.11.4,<3.16', 'curry-frontend 2.0.0.*', 'cxx-compiler']:
      self.assertIn(dep, meta)
    self.assertIn('python {{ python }}.*,>=3.11.4,<3.16', meta)
    variants = readfile(RECIPE, 'conda_build_config.yaml')
    self.assertIn('python:\n  - "3.14"\n', variants)
    self.assertIn("{{ compiler('cxx') }}", meta)
    # The runtime needs no Boost (the dependency cleanup of 2026-10-07).
    self.assertNotIn('libboost', meta)
    self.assertIn('opt/sprite/lib', meta)
    for notice in ['curry/lib/LICENSE', 'curry/lib/NOTICE', 'extern/pybind11/LICENSE']:
      self.assertIn(notice, meta)
    script = readfile(RECIPE, 'build.sh')
    self.assertIn('SPRITE_HOME="$PREFIX/opt/sprite"', script)
    self.assertIn("-DWITH_PAKCS=''", script)
    self.assertIn('-DWITH_CURRY_FRONTEND="$PREFIX/bin/pakcs-frontend"', script)
    self.assertIn('cmake --install object-root/cmake --prefix "$SPRITE_HOME"', script)
    self.assertIn('-ffile-prefix-map=$SRC_DIR=.', script)
    self.assertIn('rm -f "$SPRITE_HOME/lib/libcurryrt.a"', script)
    self.assertIn('sprite.pth', script)
    # The tool links are relative; the compiler is resolved at run time.
    self.assertIn('ln -s "../../../bin/python$pyver" "$tools/python"', script)
    self.assertIn('make stage PYTHON="$PYTHON" JOBS="${CPU_COUNT:-1}"', script)
    # A parallel build with the jobs conda-build grants; no ccache.
    self.assertIn('-DJOBS="${CPU_COUNT:-1}"', script)
    self.assertIn("-DWITH_CCACHE=''", script)
    # The prebuild step compiles with the compiler of the build.
    self.assertIn('-DWITH_CXX_POSTINSTALL="$CXX"', script)
    # The precompiled header of the build compiler goes to a cache directory
    # in the build tree, and the package holds none.
    self.assertIn('export XDG_CACHE_HOME="$SRC_DIR/cache"', script)
    self.assertIn('test ! -e "$SPRITE_HOME/include/curryrt/curryrt.hpp.gch"', script)
    # The launchers and the wrapper resolve their own location, so a link
    # to a launcher from another directory works.
    self.assertEqual(script.count('$(readlink -f "$0")'), 1)
    self.assertEqual(script.count('\\$(readlink -f "\\$0")'), 1)
    # The version is the VERSION file of the repository.
    self.assertIn('load_file_regex(load_file="../../VERSION"', meta)
    self.assertNotIn('set version = "', meta)
    # The file holds one version string; the regex of the recipe reads it
    # as conda render would.  The literal is not pinned here: a version
    # bump must not fail this test.
    version = readfile(ROOT, 'VERSION').strip()
    self.assertRegex(version, r'^\d[\w.]*$')
    pattern = re.search(r'regex_pattern="([^"]+)"', meta).group(1)
    self.assertEqual(re.search(pattern, readfile(ROOT, 'VERSION')).group(1), version)
    # The tests of the package check the writes: no header in the tree, no
    # prefix in a generated file, and the resolved source of the Prelude.
    self.assertIn('test ! -e "$PREFIX/opt/sprite/include/curryrt/curryrt.hpp.gch"', meta)
    self.assertIn('test -d "${XDG_CACHE_HOME:-$HOME/.cache}/sprite/pch"', meta)
    self.assertIn(
        "grep -rlF \"$PREFIX\" \"$PREFIX/opt/sprite/curry\" --include='*.py' --include='*.cpp'"
      , meta
      )
    self.assertIn("os.path.join(curry.config.prefix(), 'curry', 'lib', 'Prelude.curry')", meta)
    self.assertIn('ln -s ../../../bin/pakcs-frontend "$tools/curry-frontend"', script)
    self.assertIn('SPRITE_CXX', script)
    # No Boost variable and no include flag for it in the build.
    self.assertNotIn('-isystem', script)
    self.assertNotIn('boost', script.lower())
    # conda relocates the compiled library modules at install time.
    self.assertIn('detect_binary_files_with_prefix: true', meta)
    # The runtime is tested through the launcher and through the module.
    self.assertIn('      sprite-exec Smoke.curry | grep -x 42', meta)
    self.assertIn('      python -m curry Smoke.curry | grep -x 42', meta)
    self.assertNotIn('backend:cxx', meta)
    self.assertIn('sprite-make --so Smoke.curry &&', meta)
    self.assertEqual(meta.count('test -s .curry/sprite-pakcs-3.4.1/Smoke.so &&'), 1)
    self.assertEqual(meta.count('test -s .curry/sprite-pakcs-3.4.1/Smoke.so.abi'), 1)
    self.assertNotIn('Smoke.py', meta)
    self.assertNotIn('$SRC_DIR/', script.split('-ffile-prefix-map=$SRC_DIR=.')[-1])

  def test_frontend_recipe(self):
    '''The front-end recipe repackages the upstream binary with its notices.'''
    meta = readfile(FRONTEND_RECIPE, 'meta.yaml')
    self.assertIn('name: curry-frontend', meta)
    self.assertIn('pakcs-{{ pakcs_version }}-amd64-Linux.tar.gz', meta)
    self.assertIn('set pakcs_version = "3.4.1"', meta)
    self.assertIn('set version = "2.0.0"', meta)
    self.assertRegex(meta, r'sha256: [0-9a-f]{64}')
    self.assertIn('- gmp', meta)
    self.assertIn('license: BSD-3-Clause', meta)
    self.assertIn('- LICENSE\n', meta)
    self.assertIn('- LICENSE.curry-frontend', meta)
    notice = readfile(FRONTEND_RECIPE, 'LICENSE.curry-frontend')
    self.assertIn('Wolfgang Lux', notice)
    self.assertIn('Michael Hanus', notice)
    self.assertIn('Redistribution and use in source and binary forms', notice)
    script = readfile(FRONTEND_RECIPE, 'build.sh')
    self.assertIn('bin/pakcs-frontend', script)
    self.assertIn('curry-frontend', script)
    self.assertIn('SPRITE_FRONTEND_ARTIFACT', meta)
    self.assertIn('linux and aarch64', meta)
    self.assertIn('build-info.json', script)
    self.assertIn("patchelf --set-rpath '$ORIGIN/../lib'", script)

  def test_readme(self):
    '''The README covers the two recipes and the open questions.'''
    text = readfile(CONDA, 'README.md')
    for topic in [
        'curry-frontend', 'opt/sprite', 'macOS', 'Windows', 'compiler'
      , 'LICENSE', 'Nothing here is published', 'build-packages.sh'
      , 'XDG_CACHE_HOME', 'has_prefix', 'sysroot'
      , 'before publication'
      ]:
      self.assertIn(topic, text)



  def fake_tool(self, tmpdir, name, output, with_args=False):
    '''
    Writes an executable script that prints ``output``, followed by its
    arguments if ``with_args``.
    '''
    path = os.path.join(tmpdir, name)
    with open(path, 'w') as ostream:
      ostream.write('#!/bin/sh\necho %s%s\n' % (output, ' "$@"' if with_args else ''))
    os.chmod(path, 0o755)
    return path

  def test_cxx_wrapper(self):
    '''
    The tools/cxx wrapper of the package runs SPRITE_CXX when set, else the
    compiler of the environment.  An ambient CXX counts only when it names a
    file under the prefix of the wrapper.  The wrapper adds no flag.
    '''
    script = readfile(RECIPE, 'build.sh')
    m = re.search(r"<<'CXX_EOF'\n(.*?)\nCXX_EOF\n", script, re.S)
    self.assertIsNotNone(m)
    text = m.group(1).replace('@HOST@', 'fake-host')
    self.assertNotIn('@HOST@', text)
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      tmpdir = os.path.realpath(tmpdir)
      prefix = os.path.join(tmpdir, 'env')
      bindir = os.path.join(prefix, 'bin')
      tools = os.path.join(prefix, 'opt', 'sprite', 'tools')
      os.makedirs(bindir)
      os.makedirs(tools)
      wrapper = os.path.join(tools, 'cxx')
      with open(wrapper, 'w') as ostream:
        ostream.write(text + '\n')
      os.chmod(wrapper, 0o755)
      self.fake_tool(bindir, 'fake-host-g++', 'inside-default', with_args=True)
      other = self.fake_tool(bindir, 'other-c++', 'inside-other', with_args=True)
      outside = self.fake_tool(tmpdir, 'g++', 'outside', with_args=True)
      args = ['-c', 'x.cpp']  # the arguments of the call, as they are
      def compiler(**env):
        result = run([wrapper, '-c', 'x.cpp'], env=dict(ENV, **env))
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout.split()
      # No variable: the compiler of the environment.
      self.assertEqual(compiler(), ['inside-default'] + args)
      # SPRITE_CXX wins.
      self.assertEqual(compiler(SPRITE_CXX=outside, CXX=other), ['outside'] + args)
      # CXX counts when it names a file under the prefix, by path or by name.
      self.assertEqual(compiler(CXX=other), ['inside-other'] + args)
      self.assertEqual(
          compiler(CXX='other-c++', PATH=bindir + ':' + ENV['PATH'])
        , ['inside-other'] + args
        )
      # A CXX outside the prefix, a name with flags, or a missing file does
      # not.
      self.assertEqual(compiler(CXX=outside), ['inside-default'] + args)
      self.assertEqual(
          compiler(CXX='g++', PATH=tmpdir + ':' + ENV['PATH'])
        , ['inside-default'] + args
        )
      self.assertEqual(compiler(CXX='g++ -std=c++17'), ['inside-default'] + args)
      self.assertEqual(
          compiler(CXX=os.path.join(bindir, 'missing-c++')), ['inside-default'] + args
        )







  def test_overlay_archive(self):
    """The Python packer keeps names and deterministic tar/gzip metadata."""
    spec = importlib.util.spec_from_file_location('sprite_overlay',
        os.path.join(ROOT, 'scripts', 'overlay.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      names = ['tests/data/curry/.curry/sprite-pakcs-3.10.0/M.icy',
               'tests/data/curry/.curry/sprite-pakcs-3.10.0/M.icy.source',
               'tests/data/curry/.curry/sprite-pakcs-3.10.0/M.icy.imports',
               'tests/data/curry/.curry/pakcs-3.10.0/M.fcy',
               'install/curry/lib/.curry/pakcs-3.10.0/Prelude.fint',
               'install/curry/lib/.curry/sprite-pakcs-3.10.0/Prelude.icy']
      for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
      archive = root / 'overlay.tgz'
      products = module.archive_products(root)
      module.write_archive(archive, products)
      first = archive.read_bytes()
      for name in names:
        os.utime(root / name, (1, 1))
      module.write_archive(archive, module.archive_products(root))
      self.assertEqual(archive.read_bytes(), first)
      with tarfile.open(archive) as stream:
        self.assertIn('curry/lib/.curry/pakcs-3.10.0/Prelude.fint', stream.getnames())
        self.assertIn(names[2], stream.getnames())
        for member in stream:
          self.assertEqual((member.uid, member.gid, member.mtime), (0, 0, 946684800))
      # Both product trees can coexist. Packing selects only the configured
      # release and reads that installation's library interfaces.
      new = root / 'new-install'
      for name in names:
        target = name.replace('pakcs-3.10.0', 'pakcs-3.4.1')
        path = (new / target.removeprefix('install/') if target.startswith('install/')
                else root / target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(target)
      selected = module.archive_products(root, 'pakcs-3.4.1', new)
      self.assertEqual(len(selected), 6)
      self.assertTrue(all('pakcs-3.4.1' in name for name, _ in selected))

  def test_overlay_requires_source_receipts(self):
    """Extraction discards receipt-less products; packing names them."""
    spec = importlib.util.spec_from_file_location('sprite_overlay',
        os.path.join(ROOT, 'scripts', 'overlay.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      source = root / 'tests/Sub/M.curry'
      source.parent.mkdir(parents=True)
      source.write_text('module Sub.M where\nnewExport = True\n')
      flat = root / 'tests/.curry/pakcs-3.10.0/Sub/M.fcy'
      icy = root / 'tests/Sub/.curry/sprite-pakcs-3.10.0/M.icy'
      for product in (flat, icy):
        product.parent.mkdir(parents=True, exist_ok=True)
        product.write_text('old product without newExport')
      with self.assertRaisesRegex(RuntimeError, 'regenerate.*without source receipts') as error:
        module.archive_products(root)
      self.assertIn(str(icy.relative_to(root)), str(error.exception))
      archive = root / 'tests' / 'overlay' / 'overlay-pakcs-3.10.0.tgz'
      archive.parent.mkdir(parents=True, exist_ok=True)
      retired = root / 'tests/Other/.curry/sprite-pakcs-3.10.0/Old.json'
      compressed = Path(str(retired) + '.z')
      retired.parent.mkdir(parents=True)
      for product in (retired, compressed):
        product.write_bytes(b'obsolete module product')
      module.write_archive(archive, [(str(p.relative_to(root)), p)
          for p in (flat, icy, retired, compressed)])
      retired.unlink()
      compressed.unlink()
      # Run the actual extraction path without history or an installation.
      with mock.patch.object(module, 'ROOT', root), \
           mock.patch.object(module, 'git', return_value=''), \
           mock.patch('sys.argv', ['overlay.py', 'overlay', '--root', str(root),
                                   '--prefix', str(root / 'install')]):
        module.main()
      self.assertFalse(flat.exists())
      self.assertFalse(icy.exists())
      self.assertFalse(retired.exists())
      self.assertFalse(compressed.exists())
      self.assertFalse(Path(str(icy) + '.source').exists())
      self.assertTrue(source.is_file())
      # A removed source cannot leave a receipt-less orphan in the overlay.
      source.unlink()
      with tarfile.open(archive) as stream:
        stream.extractall(root, filter='data')
      module.prune_receipts(root, 'pakcs-3.10.0')
      self.assertFalse(flat.exists())
      self.assertFalse(icy.exists())

  def test_overlay_converter_completion_receipt(self):
    from curry import toolchain
    spec = importlib.util.spec_from_file_location('sprite_overlay',
        os.path.join(ROOT, 'scripts', 'overlay.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      source = root / 'tests/OverlayReceipt.curry'
      source.parent.mkdir()
      source.write_text('module OverlayReceipt where\nanswer = True\n')
      icy = Path(toolchain.curry2icurry(str(source), curry.path))
      receipt = Path(str(icy) + '.source')
      self.assertEqual(json.loads(receipt.read_text())['version'], 1)
      products = [(str(p.relative_to(root)), p)
          for p in icy.parent.iterdir() if p.suffix != '.lock']
      archive = root / 'tests/overlay' / ('overlay-' + config.frontend_subdir() + '.tgz')
      archive.parent.mkdir()
      module.write_archive(archive, products)
      with mock.patch.object(module, 'git', return_value=''):
        module.prune(root, config.frontend_subdir())
      self.assertTrue(icy.exists())
      for _, path in products:
        path.unlink()
      with mock.patch.object(module, 'ROOT', root), \
           mock.patch.object(module, 'git', return_value=''), \
           mock.patch('sys.argv', ['overlay.py', 'overlay', '--root', str(root),
                                   '--prefix', config.prefix()]):
        module.main()
      self.assertTrue(icy.exists())
      self.assertTrue(receipt.exists())
      # A manifest must validate products as well as the source.
      icy.write_text('corrupt')
      module.prune_receipts(root, config.frontend_subdir())
      self.assertFalse(icy.exists())

  def test_overlay_preserves_recorded_source_provenance(self):
    """An older product cannot acquire the packing commit's newer source."""
    spec = importlib.util.spec_from_file_location('sprite_overlay',
        os.path.join(ROOT, 'scripts', 'overlay.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      source = root / 'tests/M.curry'
      source.parent.mkdir()
      source.write_text('module M where\nnewExport = True\n')
      flat = root / 'tests/.curry/pakcs-3.10.0/M.fcy'
      icy = root / 'tests/.curry/sprite-pakcs-3.10.0/M.icy'
      for product in (flat, icy):
        product.parent.mkdir(parents=True, exist_ok=True)
        product.write_text('old product without newExport')
      receipt = Path(str(icy) + '.source')
      receipt.write_text(hashlib.sha256(source.read_bytes()).hexdigest())
      with mock.patch.object(module, 'git', return_value=''):
        module.prune(root)
      self.assertTrue(flat.is_file())
      self.assertTrue(icy.is_file())
      old_source = b'module M where\noldExport = True\n'
      receipt.write_text(hashlib.sha256(old_source).hexdigest())
      archive = root / 'tests' / 'overlay' / 'overlay-pakcs-3.10.0.tgz'
      archive.parent.mkdir(parents=True, exist_ok=True)
      module.write_archive(archive,
          [(str(p.relative_to(root)), p) for p in (flat, icy, receipt)])
      with mock.patch.object(module, 'ROOT', root), \
           mock.patch.object(module, 'git', return_value=''), \
           mock.patch('sys.argv', ['overlay.py', 'overlay', '--root', str(root),
                                   '--prefix', str(root / 'install')]):
        module.main()
      self.assertFalse(flat.exists())
      self.assertFalse(icy.exists())
      self.assertFalse(receipt.exists())
      self.assertIn('newExport', source.read_text())
      # A stale receipt also invalidates the module image when ICurry was tidied away.
      flat.write_text('old FlatCurry')
      imagefile = icy.with_suffix('.img')
      imagefile.write_bytes(b'old image')
      receipt.write_text(hashlib.sha256(old_source).hexdigest())
      module.prune_receipts(root, 'pakcs-3.10.0')
      for product in (flat, imagefile, receipt):
        self.assertFalse(product.exists())

  def test_overlay_in_a_shallow_clone(self):
    '''
    make overlay in a shallow clone extracts the products, checks source
    receipts and warns: history ends before the commit that packed the archive,
    and the warning names fetch-depth 0.  The build files of this tree are
    copied into the clone, so the test sees the Makefile of the working
    tree.  One run: the copies of the interfaces take most of its time.
    '''
    archive = os.path.join('tests', 'overlay', 'overlay-%s.tgz' % config.frontend_subdir())
    if not os.path.isfile(os.path.join(ROOT, archive)):
      raise unittest.SkipTest('%s is absent' % archive)
    git = shutil.which('git', path=ENV['PATH'])
    if git is None:
      raise unittest.SkipTest('git is absent')
    inside = run([git, '-C', ROOT, 'rev-parse', '--is-inside-work-tree'])
    if inside.returncode != 0 or inside.stdout.strip() != 'true':
      raise unittest.SkipTest('not a git work tree')
    history = run([git, '-C', ROOT, 'log', '-1', '--format=%H', '--', archive])
    if not history.stdout.strip():
      raise unittest.SkipTest('the selected archive has no committed history yet')
    with tempfile.TemporaryDirectory() as tmpdir:
      clone = os.path.join(tmpdir, 'clone')
      result = run([git, 'clone', '--quiet', '--depth', '1', 'file://' + ROOT, clone],
          env=isolated_git_env(ENV))
      self.assertEqual(result.returncode, 0, result.stdout)
      # The Makefile and the archive of the working tree, at their places.
      for name in ['Makefile', archive]:
        os.makedirs(os.path.dirname(os.path.join(clone, name)), exist_ok=True)
        shutil.copy(os.path.join(ROOT, name), os.path.join(clone, name))
      shutil.copy(
          os.path.join(ROOT, 'scripts', 'overlay.py')
        , os.path.join(clone, 'scripts')
        )
      result = run(['make', '-C', clone, 'overlay', 'PREFIX=' + config.prefix()])
      self.assertEqual(result.returncode, 0, result.stdout)
      self.assertIn('overlay-prune: WARNING: this is a shallow clone', result.stdout)
      self.assertIn('fetch-depth 0', result.stdout)
      # No member is listed, and the products are in place.
      self.assertNotRegex(result.stdout, r'(?m)^tests/')
      # The cap guards against a member listing, not overlay-prune's report
      # of each stale product it removes after checking source receipts.
      lines = [line for line in result.stdout.split('\n')
               if not line.startswith('rm ')]
      self.assertLess(len(lines), 20)
      product = os.path.join(
          clone, 'tests', 'data', 'curry', 'smap', '.curry', config.frontend_subdir()
        , 'poker_four_of_a_kind.fcy'
        )
      self.assertTrue(os.path.isfile(product), product)

  def test_sprite_home_default(self):
    '''
    The package finds its home from its own location when SPRITE_HOME is not
    set, and the extension module finds libcurryrt.so without LD_LIBRARY_PATH.
    '''
    home = config.prefix()
    env = dict(ENV, PYTHONPATH=os.path.join(home, 'python'))
    code = 'import curry, os\n' \
           'print(os.environ["SPRITE_HOME"])\n' \
           'print(curry.config.prefix())\n' \
           'import curry.backends.cxx.curryrtbindings\n'
    result = run([sys.executable, '-B', '-c', code], env=env)
    self.assertEqual(result.returncode, 0, result.stdout)
    lines = [line for line in result.stdout.splitlines()
        if 'The global interpreter lock (GIL) has been enabled' not in line]
    self.assertEqual(lines[:2], [home, home])
    # A SPRITE_HOME that is set wins, and a bad one is still rejected.
    result = run(
        [sys.executable, '-B', '-c', 'import curry']
      , env=dict(env, SPRITE_HOME='/nonexistent')
      )
    self.assertNotEqual(result.returncode, 0)
    self.assertIn('SPRITE_HOME is not a directory', result.stdout)

class TestBuildScript(cytest.TestCase):
  '''
  conda/build-packages.sh builds the two packages from an export of a
  commit, so that an uncommitted file never ships.  These tests run its dry
  run and its export; conda is not needed.
  '''
  SCRIPT = os.path.join(CONDA, 'build-packages.sh')

  def script(self, *args, **env):
    return run([self.SCRIPT] + list(args), env=dict(ENV, **env))

  def need_git(self):
    '''The plan and the export read the commit; skip outside a checkout.'''
    if run(['git', '-C', ROOT, 'rev-parse', 'HEAD']).returncode != 0:
      raise unittest.SkipTest('not a git checkout')

  def test_help_and_errors(self):
    result = self.script('--help')
    self.assertEqual(result.returncode, 0, result.stdout)
    for option in [
        '--build-root DIR', '--channel DIR', '--conda PATH', '--rev REV'
      , '--overlay PATH', '--jobs N', '--pakcs-archive FILE'
      , '--memory-limit GB', '--timeout SEC', '--skip-frontend'
      , '--export-only', '--dry-run'
      ]:
      self.assertIn(option, result.stdout)
    result = self.script('--dry-run')
    self.assertNotEqual(result.returncode, 0)
    self.assertIn('--build-root is required', result.stdout)
    result = self.script('--build-root', ENV['TMPDIR'], '--bogus')
    self.assertNotEqual(result.returncode, 0)
    self.assertIn('unknown option --bogus', result.stdout)

  def test_dry_run(self):
    '''
    The plan: the export of HEAD and of the pybind11 submodule, the source
    cache entry of the PAKCS archive under the name conda-build uses, the
    scrubbed environment, the limits, and the two conda builds with the
    local channel first.  The values of the passed variables stay out of
    the plan: a proxy variable can hold a credential.
    '''
    self.need_git()
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      archive = os.path.join(tmpdir, 'pakcs-3.4.1-amd64-Linux.tar.gz')
      result = self.script(
          '--build-root', tmpdir, '--dry-run', '--pakcs-archive', archive
        , '--memory-limit', '16', '--jobs', '3', '--timeout', '1234'
        , '--conda', '/opt/conda/bin/conda', '--overlay', 'conda'
        , HTTP_PROXY='http://user:secret-token@proxy.example:3128'
        , CONDA_PKGS_DIRS=os.path.join(tmpdir, 'pkgs')
        )
      self.assertEqual(result.returncode, 0, result.stdout)
      out = result.stdout
      self.assertFalse(os.path.exists(os.path.join(tmpdir, 'src')))
      self.assertIn('git -C %s archive --format=tar HEAD | tar -x -C ' % ROOT, out)
      self.assertIn('/extern/pybind11 archive --format=tar ', out)
      self.assertIn('%% cp -a %s/conda ' % ROOT, out)
      sha256 = re.search(
          r'sha256: ([0-9a-f]{64})', readfile(FRONTEND_RECIPE, 'meta.yaml')
        ).group(1)
      self.assertIn(
          'src_cache/pakcs-3.4.1-amd64-Linux_%s.tar.gz' % sha256[:10], out
        )
      self.assertIn('env -i PATH=', out)
      # The precompiled header of the test step goes under the build root,
      # not under the home directory of the builder.
      self.assertIn('CPU_COUNT=3 XDG_CACHE_HOME=%s/cache [' % tmpdir, out)
      self.assertIn('HTTP_PROXY', out)
      self.assertIn('CONDA_PKGS_DIRS', out)
      self.assertNotIn('secret-token', out)
      self.assertIn(
          'prlimit --as=%d timeout 1234 /opt/conda/bin/conda build' % (16 << 30), out
        )
      builds = [line for line in out.splitlines() if 'conda build' in line]
      self.assertEqual(len(builds), 2)
      self.assertIn('/conda/curry-frontend --croot %s/bld' % tmpdir, builds[0])
      self.assertIn('/conda/recipe --croot %s/bld' % tmpdir, builds[1])
      for line in builds:
        self.assertIn('--output-folder %s/channel' % tmpdir, line)
        self.assertIn(
            '--override-channels -c file://%s/channel -c conda-forge' % tmpdir, line
          )
        self.assertIn('--no-anaconda-upload', line)
      # --skip-frontend drops the first build; --channel moves the channel.
      result = self.script(
          '--build-root', tmpdir, '--dry-run', '--skip-frontend'
        , '--channel', os.path.join(tmpdir, 'out')
        )
      self.assertEqual(result.returncode, 0, result.stdout)
      builds = [line for line in result.stdout.splitlines() if 'conda build' in line]
      self.assertEqual(len(builds), 1)
      self.assertIn('/conda/recipe ', builds[0])
      self.assertIn('--output-folder %s/out' % tmpdir, builds[0])
      self.assertIn('timeout 3600 conda build', builds[0])
      self.assertNotIn('prlimit', builds[0])

  def test_overlay_paths(self):
    '''
    An overlay path is normalized, and a path that leaves the repository or
    names it is refused: "conda/.." would otherwise replace the whole export
    with the working tree, and ".." the whole src directory of the build
    root.
    '''
    self.need_git()
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      def plan(path):
        return self.script(
            '--build-root', tmpdir, '--dry-run', '--skip-frontend'
          , '--overlay', path
          )
      for path in ['conda/..', '..', '.', '', 'conda/../..', 'tests/../..']:
        result = plan(path)
        self.assertNotEqual(result.returncode, 0, path)
        self.assertIn('leaves the repository or names it', result.stdout, path)
        # Nothing is planned after the export.
        self.assertNotIn('rm -rf', result.stdout.split('tar -x -C')[-1], path)
      result = plan('/etc/passwd')
      self.assertNotEqual(result.returncode, 0)
      self.assertIn('a path relative to the repository is needed', result.stdout)
      result = plan('no/such/file')
      self.assertNotEqual(result.returncode, 0)
      self.assertIn('no such file in the working tree', result.stdout)
      # A path with . and .. components names the file it resolves to.
      result = plan('tests/../conda/./recipe/build.sh')
      self.assertEqual(result.returncode, 0, result.stdout)
      self.assertIn('%% cp -a %s/conda/recipe/build.sh ' % ROOT, result.stdout)
      self.assertNotIn('/./', result.stdout)
      self.assertNotIn('/../', result.stdout)

  def test_export(self):
    '''
    The export holds the tracked files of HEAD and the pybind11 headers,
    and nothing of the working tree that is not committed, unless an
    overlay names it.
    '''
    self.need_git()
    pybind11 = os.path.join(ROOT, 'extern', 'pybind11', 'include', 'pybind11', 'pybind11.h')
    if not os.path.isfile(pybind11):
      raise unittest.SkipTest('the pybind11 submodule is absent')
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      result = self.script(
          '--build-root', tmpdir, '--export-only', '--overlay', 'tests/unit_conda.py'
        )
      self.assertEqual(result.returncode, 0, result.stdout)
      exports = os.listdir(os.path.join(tmpdir, 'src'))
      self.assertEqual(len(exports), 1)
      self.assertRegex(exports[0], r'^sprite-[0-9a-f]{7,}$')
      src = os.path.join(tmpdir, 'src', exports[0])
      for name in [
          'VERSION', 'Makefile', 'conda/recipe/meta.yaml', 'conda/recipe/build.sh'
        , 'conda/curry-frontend/meta.yaml'
        , 'extern/pybind11/include/pybind11/pybind11.h'
        , 'src/python/config.py', 'curry/lib/Prelude.curry', 'tests/unit_conda.py'
        ]:
        self.assertTrue(os.path.isfile(os.path.join(src, name)), name)
      # The overlay is the file of the working tree.
      self.assertEqual(
          readfile(src, 'tests', 'unit_conda.py')
        , readfile(ROOT, 'tests', 'unit_conda.py')
        )
      # Nothing of the working tree that git does not track: the staging
      # links, the configuration, the repository itself.
      for name in ['.git', 'install', 'object-root', 'Make.config', 'configure.log']:
        self.assertFalse(os.path.lexists(os.path.join(src, name)), name)
      self.assertFalse(os.path.exists(os.path.join(tmpdir, 'bld')))

class TestPackageRules(cytest.TestCase):
  '''
  The rules of the code that make the package install clean: nothing is
  written into the package at run time, and the generated files of the
  library name no path of the build machine.
  '''

  def test_pch_root_rule(self):
    '''
    The precompiled header lives beside the installed headers, unless the
    include directory cannot be written or the installation lies in a conda
    environment; then it goes to a cache directory of the user, one
    directory per installation.  SPRITE_CXX_PCH_ROOT wins over the rule.
    '''
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      tmpdir = os.path.realpath(tmpdir)
      plain = os.path.join(tmpdir, 'plain')
      env = os.path.join(tmpdir, 'env')
      packaged = os.path.join(env, 'opt', 'sprite')
      cache = os.path.join(tmpdir, 'cache')
      os.makedirs(os.path.join(plain, 'include'))
      os.makedirs(os.path.join(env, 'conda-meta'))
      os.makedirs(os.path.join(packaged, 'include'))
      with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', del_), \
           binding(os.environ, 'XDG_CACHE_HOME', cache):
        self.assertEqual(config.user_cache_dir(), os.path.join(cache, 'sprite'))
        with binding(os.environ, 'SPRITE_HOME', plain):
          self.assertFalse(config.in_conda_prefix(os.path.join(plain, 'include')))
          self.assertEqual(config.cxx_pch_root(), os.path.join(plain, 'include'))
          # An include directory that cannot be written.
          with mock.patch.object(os, 'access', lambda path, mode: False):
            self.assertEqual(config.cxx_pch_root(), config.cxx_pch_cache_dir())
        with binding(os.environ, 'SPRITE_HOME', packaged):
          self.assertTrue(config.in_conda_prefix(os.path.join(packaged, 'include')))
          self.assertTrue(config.in_conda_prefix(env))
          key = hashlib.sha256(packaged.encode('utf-8')).hexdigest()[:16]
          self.assertEqual(config.installation_key(), key)
          self.assertEqual(
              config.cxx_pch_root(), os.path.join(cache, 'sprite', 'pch', key)
            )
          # Two installations get two directories.
          with binding(os.environ, 'SPRITE_HOME', plain):
            self.assertNotEqual(config.installation_key(), key)
          # The variable wins; the empty value disables the header.
          with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', tmpdir):
            self.assertEqual(config.cxx_pch_root(), tmpdir)
          with binding(os.environ, 'SPRITE_CXX_PCH_ROOT', ''):
            self.assertIsNone(config.cxx_pch_root())
      # Without XDG_CACHE_HOME the cache is under the home directory.
      for value in [del_, '']:
        with binding(os.environ, 'XDG_CACHE_HOME', value), \
             binding(os.environ, 'HOME', tmpdir):
          self.assertEqual(
              config.user_cache_dir(), os.path.join(tmpdir, '.cache', 'sprite')
            )

  def test_compile_into_read_only_directory(self):
    '''
    A source-free generated C++ input in a read-only product directory
    compiles privately without changing the original object or ABI stamp.
    '''
    if os.geteuid() == 0:
      raise unittest.SkipTest('root writes everywhere')
    from curry.backends.cxx import toolchain
    from curry.backends.cxx import compiler as cxxcompiler
    from curry.toolchain._frontend import ROUTE_VERSION
    step = toolchain.Cpp2So(cytest.raw.interp())
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      cppfile = os.path.join(tmpdir, 'M.cpp')
      sofile = os.path.join(tmpdir, 'M.so')
      with open(cppfile, 'w') as ostream:
        ostream.write('// FORMAT: %d\n// MODULE: M\n// IMPORTS: \n' % cxxcompiler.FORMAT_VERSION)
        ostream.write('// INTERFACES: {"version":1,"imports":{}}\n')
        ostream.write('// INPUT: {"registry":[],"route":%d,"source":null}\n' % ROUTE_VERSION)
      def compile_privately():
        os.chmod(tmpdir, 0o555)
        try:
          product = step(cppfile, config.currypath())
        finally:
          os.chmod(tmpdir, 0o755)
        self.assertFalse(product.startswith(tmpdir + os.sep))
        self.assertTrue(os.path.isfile(product))
        self.assertFalse(os.path.exists(sofile) and os.path.getsize(sofile) > 1)
      # No object; an object without a stamp; a stale object.
      compile_privately()
      open(sofile, 'w').close()
      compile_privately()
      with open(step.stampfile(sofile), 'w') as ostream:
        ostream.write('0123456789abcdef\n')
      compile_privately()
      # The stamp of a stale object is left as it is: nothing was written.
      self.assertEqual(step.read_stamp(sofile), '0123456789abcdef')

  def test_relocated_installation_loads_its_objects(self):
    '''
    A copy of the installation at another path, its stamps rewritten as a
    package manager rewrites the text files that hold the prefix: a process
    under the copy loads the library from the objects of the copy, compiles
    nothing, and maps no object of the original.  The objects name their
    imports by SONAME (format 13 of the generated code), so the copy of
    Data.List finds the copy of the Prelude; before, the NEEDED entries
    named the objects of the original by absolute path.  The precompiled
    header, the bytecode caches and the static archive stay out of the
    copy; the links of the tree are copied as links.
    '''
    from curry.backends.cxx import toolchain
    from curry.objects.handle import getHandle
    original = toolchain.installation_path()
    subdir = os.path.join('curry', 'lib', '.curry', config.intermediate_subdir())
    prelude_so = os.path.join(original, subdir, 'Prelude.so')
    step = toolchain.Cpp2So(cytest.raw.interp())
    if not os.path.isfile(prelude_so) or not step.stamp_is_current(prelude_so):
      raise unittest.SkipTest('the installed library has no current object')
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      copy = os.path.join(os.path.realpath(tmpdir), 'env', 'opt', 'sprite')
      copytree_excluding_pch(
          original, copy, symlinks=True
        , extra_ignore=('__pycache__', 'libcurryrt.a')
        )
      # The rewrite of the manager: the prefix of the environment in place
      # of the prefix of the build, in every stamp.
      rewritten = 0
      for dirpath, dirnames, filenames in os.walk(os.path.join(copy, 'curry')):
        for filename in filenames:
          if not filename.endswith('.so.abi'):
            continue
          path = os.path.join(dirpath, filename)
          lines = readfile(path).splitlines()
          if len(lines) == 3 and lines[1] == original:
            lines[1] = copy
            with open(path, 'w') as ostream:
              ostream.write('\n'.join(lines) + '\n')
            rewritten += 1
      self.assertGreater(rewritten, 0)
      code = '\n'.join([
          'import curry, json, os'
        , 'from curry.objects.handle import getHandle'
        , 'from curry.toolchain import _system'
        , 'commands = []'
        , 'pexec = _system.pexec'
        , 'def counting_pexec(cmd, *args, **kwds):'
        , '  commands.append(cmd)'
        , '  return pexec(cmd, *args, **kwds)'
        , '_system.pexec = counting_pexec'
        , 'from curry.lib import Prelude'
        , 'L = curry.import_("Data.List")'
        , 'value = list(curry.eval(L.last([1, 2, 3])))'
        , 'with open("/proc/self/maps") as stream:'
        , '  maps = stream.read()'
        , 'print(json.dumps({'
        , '    "commands": commands, "value": value'
        , '  , "package": os.path.realpath(curry.__file__)'
        , '  , "prefix": curry.config.prefix()'
        , '  , "prelude_file": Prelude.__file__'
        , '  , "prelude_object": getHandle(Prelude).sofilename'
        , '  , "list_object": getHandle(L).sofilename'
        , '  , "compile": curry.stats()["compile"]'
        , '  , "original_mapped": %r in maps' % (original + os.sep)
        , '  , "copy_mapped": %r in maps' % (copy + os.sep)
        , '  }))'
        ])
      def snapshot():
        files = {}
        for dirpath, dirnames, filenames in os.walk(os.path.join(copy, 'curry')):
          for filename in filenames:
            path = os.path.join(dirpath, filename)
            files[path] = os.lstat(path).st_mtime_ns
        return files
      before = snapshot()
      # The environment of the copy, as the launcher of the copy would set
      # it (bin/sprite-invoke puts python/ and lib/ of its installation
      # first): the entries of the original leave.
      def relocated(variable, subdir):
        entries = [
            entry for entry in os.environ.get(variable, '').split(os.pathsep)
                  if entry and not entry.startswith(original + os.sep)
          ]
        return os.pathsep.join([os.path.join(copy, subdir)] + entries)
      with mock.patch.dict(os.environ, {
          'SPRITE_HOME': copy
        , 'PYTHONPATH': relocated('PYTHONPATH', 'python')
        , 'LD_LIBRARY_PATH': relocated('LD_LIBRARY_PATH', 'lib')
        , 'CURRYPATH': relocated('CURRYPATH', 'curry/lib')
        , 'SPRITE_INTERPRETER_FLAGS': 'backend:cxx'
        }):
        proc = cytest.run_in_subprocess(code, timeout=300)
      self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
      result = json.loads(proc.stdout.strip().splitlines()[-1])
      self.assertEqual(result['commands'], [])
      self.assertEqual(result['value'], [3])
      self.assertEqual(result['prefix'], copy)
      self.assertEqual(result['prelude_file'], os.path.join(copy, 'curry', 'lib', 'Prelude.curry'))
      self.assertEqual(result['prelude_object'], os.path.join(copy, subdir, 'Prelude.so'))
      self.assertEqual(
          result['list_object']
        , os.path.join(copy, 'curry', 'lib', 'Data', '.curry', config.intermediate_subdir(), 'List.so')
        )
      self.assertEqual(result['compile'], 0)
      self.assertTrue(result['copy_mapped'])
      self.assertFalse(result['original_mapped'], proc.stdout)
      # Nothing was written into the copy by the run.
      self.assertEqual(snapshot(), before)

  def test_launcher(self):
    '''
    A launcher of the package sets SPRITE_HOME from its own real location,
    so a link to it from another directory works, and runs the script of
    the same name in the tree.
    '''
    text = launcher_text('sprite-exec')
    self.assertNotIn('$name', text)
    self.assertNotIn('\\$', text)
    with tempfile.TemporaryDirectory(dir=ENV['TMPDIR']) as tmpdir:
      tmpdir = os.path.realpath(tmpdir)
      prefix = os.path.join(tmpdir, 'env')
      bindir = os.path.join(prefix, 'bin')
      home = os.path.join(prefix, 'opt', 'sprite')
      os.makedirs(bindir)
      os.makedirs(os.path.join(home, 'bin'))
      launcher = os.path.join(bindir, 'sprite-exec')
      with open(launcher, 'w') as ostream:
        ostream.write(text)
      os.chmod(launcher, 0o755)
      target = os.path.join(home, 'bin', 'sprite-exec')
      with open(target, 'w') as ostream:
        ostream.write('#!/bin/sh\necho "$SPRITE_HOME" "$@"\n')
      os.chmod(target, 0o755)
      elsewhere = os.path.join(tmpdir, 'elsewhere')
      os.makedirs(elsewhere)
      link = os.path.join(elsewhere, 'sprite-exec')
      os.symlink(launcher, link)
      for program in [launcher, link]:
        for env in [ENV, dict(ENV, SPRITE_HOME='/nonexistent')]:
          result = run([program, 'Smoke.curry', '-x'], env=env, cwd=elsewhere)
          self.assertEqual(result.returncode, 0, result.stdout)
          self.assertEqual(result.stdout, '%s Smoke.curry -x\n' % home)

  def test_generated_files_name_no_prefix(self):
    '''
    A generated file of a library module names its source relative to the
    installation, and the module object resolves the name, so the package
    holds no path of the build machine and its bytecode caches stay valid
    after a relocation.  On the C++ backend a module outside the
    installation names its source relative to its object (format 13), and
    the loader resolves the name from the object; on the former runtime it
    keeps its path.
    '''
    from curry.toolchain import _filenames
    from curry.lib import Prelude
    home = config.prefix()
    relative = os.path.join('curry', 'lib', 'Prelude.curry')
    source = os.path.join(home, relative)
    self.assertEqual(_filenames.installed_relpath(source), relative)
    self.assertEqual(
        _filenames.installed_relpath(os.path.join(os.path.realpath(home), relative))
      , relative
      )
    self.assertIsNone(
        _filenames.installed_relpath(os.path.join(os.sep, 'nonexistent', 'M.curry'))
      )
    self.assertIsNone(_filenames.installed_relpath(None))
    self.assertIsNone(_filenames.installed_relpath(home + '-other' + os.sep + 'M.curry'))
    # The module object names the absolute path, so its interface is found.
    self.assertEqual(os.path.realpath(Prelude.__file__), os.path.realpath(source))
    self.assertEqual(str(curry.typeof(Prelude.length)), '[a] -> Int')
    # The generated file of the library carries the relative name, and no
    # path of the installation.
    text = curry._interpreter_.save(Prelude, module_main=False)
    if 'IModule.fromBOM' in text:
      self.assertIn(
          "filename=curry.config.installed_path('curry/lib/Prelude.curry')", text
        )
    else:
      self.assertIn('/*filename */ "curry/lib/Prelude.curry"', text)
    self.assertNotIn(home, text)
    self.assertNotIn(os.path.realpath(home), text)
    subdir = os.path.join(home, 'curry', 'lib', '.curry', config.intermediate_subdir())
    for name in ['Prelude.cpp']:
      path = os.path.join(subdir, name)
      if os.path.isfile(path):
        product = readfile(path)
        self.assertNotIn(home, product)
        self.assertNotIn(os.path.realpath(home), product)
    # A module outside the installation: one compiled from text, whose
    # source lies in a temporary directory.  The module object names the
    # absolute path.  The generated C++ names the source relative to the
    # object, "../../CondaProbe.curry", and holds no path of the machine;
    # the generated Python keeps the absolute path.
    Probe = curry.compile('main :: Int\nmain = 1\n', name='CondaProbe')
    self.assertTrue(os.path.isabs(Probe.__file__), Probe.__file__)
    self.assertIsNone(_filenames.installed_relpath(Probe.__file__))
    saved = curry._interpreter_.save(Probe, module_main=False)
    self.assertIn('/*filename */ "../../CondaProbe.curry"', saved)
    # The path of the source is gone from the record; the metadata of a
    # module from text keeps its temporary directory (all.tmpd).
    self.assertNotIn(Probe.__file__, saved)
