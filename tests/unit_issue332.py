'''Issue #332: a serial refresh must not reject its own product publication.'''
import cytest # from ./lib; must be first
from curry import config
import pathlib
import shutil
import tempfile
import textwrap


class TestRouteRefresh(cytest.TestCase):
  def setUp(self):
    if config.cxx_tool() is None or config.curry_frontend() is None:
      self.skipTest('route refresh needs the Curry front end and C++ compiler')
    self.work = tempfile.TemporaryDirectory()
    self.addCleanup(self.work.cleanup)
    self.root = pathlib.Path(self.work.name)
    self.reset_library()
    (self.root / 'Dependency332.curry').write_text(
        'module Dependency332 where\n'
        'import Control.SetFunctions\n'
        'answers :: [Bool]\n'
        'answers = sortValues (set0 True)\n')
    (self.root / 'Main332.curry').write_text(
        'module Main332 where\n'
        'import Dependency332\n'
        'main = answers\n')

  def reset_library(self):
    library = self.root / 'library'
    if library.exists():
      shutil.rmtree(library)
    shutil.copytree(config.system_curry_path(), library)

  def child(self, body):
    setup = r"""
        import os
        import pathlib
        import curry
        from curry import config
        library = str(pathlib.Path(root) / 'library')
        installed_path = config.installed_path
        def installed(*parts):
            relative = pathlib.Path(*parts)
            if relative.parts[:2] == ('curry', 'lib'):
                return str(pathlib.Path(library).joinpath(*relative.parts[2:]))
            return installed_path(*parts)
        config.installed_path = installed
        config.system_curry_path = lambda: library
        os.environ['CURRYPATH'] = root
        os.environ['SPRITE_PRODUCT_CACHE'] = ''
        os.environ['SPRITE_CPM_PATH'] = '0'
        config.currypath(reset=True)
        curry.path[:] = config.currypath()
        """
    code = 'root = %r\n' % str(self.root) + textwrap.dedent(setup) + textwrap.dedent(body)
    return cytest.run_in_subprocess(code, timeout=300, address_space=3000000000)

  def build(self, offset):
    result = self.child('''
        import os
        os.environ['SPRITE_PRODUCT_CACHE'] = ''
        from curry.toolchain import _frontend
        _frontend.ROUTE_VERSION += OFFSET
        from curry.backends.cxx import curryrtbindings as rt
        original = rt.SharedCurryModule
        def refuse(*args, **kwds):
            raise AssertionError('sprite-make mapped a compiled Curry object')
        refuse.find_sofilename = original.find_sofilename
        rt.SharedCurryModule = refuse
        rt.tiered_adopt = refuse
        from curry.tools import make
        if OFFSET == 1:
            # The prepare pass has already refreshed Prelude in an earlier
            # directory when it reaches its first set-function module.
            make.main('sprite-make', ['--so', library + '/Prelude.curry'])
        make.main('sprite-make', ['--so', root + '/Dependency332.curry',
                                root + '/Main332.curry'])
        from curry.backends.cxx import image, toolchain
        from curry.toolchain import _filenames
        from curry import config, interpreter
        checker = toolchain.Cpp2So(interpreter.Interpreter(
            flags={'interpret': 'all', 'jit': 'off'}))
        for name in ('Dependency332', 'Main332'):
            source = root + '/' + name + '.curry'
            stem = _filenames.icurryfilename(source)[:-4]
            header = image.read(stem + '.img')
            assert header['route'] == _frontend.ROUTE_VERSION, header
            imports = image._import_images(checker.interp, header['imports'], [root] + list(config.currypath()))
            image._check(checker.interp, source, stem + '.img', imports)
            record = toolchain.source_record(stem + '.cpp')
            assert record['route'] == _frontend.ROUTE_VERSION, record
            assert checker.stamp_is_current(
                stem + config.module_object_suffix(), [root]), name
        print('current images, generated code, and object stamps')
        '''.replace('OFFSET', str(offset)))
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_old_library_and_old_user_products(self):
    self.build(0)
    self.build(1)

  def test_current_library_and_old_user_products(self):
    self.build(-1)
    self.reset_library()
    self.build(0)

  def test_outside_replacement_is_rejected(self):
    self.build(0)
    result = self.child('''
        import os
        import pathlib
        import subprocess
        import sys
        import curry
        from curry.backends.cxx import image
        from curry.toolchain import _findcurry
        curry.reset(interpret='all', jit='off')
        curry.path.insert(0, root)
        curry.import_('Main332')
        generation = _findcurry.loaded_generation('Dependency332', curry._interpreter_)
        path = generation.image
        original = pathlib.Path(path).read_bytes()
        subprocess.run([sys.executable, '-c',
            'import pathlib, sys; p = pathlib.Path(sys.argv[1]); '
            'p.write_bytes(p.read_bytes() + b"outside replacement")', path], check=True, timeout=30)
        try:
            image.ensure(curry._interpreter_, generation.source, curry.path)
        except ValueError as exc:
            assert str(exc) == ('the products of module Dependency332 '
                               'changed since it was loaded; reset the interpreter and import again'), str(exc)
            print(str(exc))
        else:
            raise AssertionError('outside replacement was accepted')
        finally:
            pathlib.Path(path).write_bytes(original)
        ''')
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
  import unittest
  unittest.main()
