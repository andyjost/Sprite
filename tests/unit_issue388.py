'''Issue #388: a warm disk build must accept its own native publication.'''
import cytest # from ./lib; must be first
from curry import config
import tempfile
import textwrap


class TestOwnPublication(cytest.TestCase):
  def run_batch(self, route, outside=False):
    if config.cxx_tool() is None or config.curry_frontend() is None:
      self.skipTest('warm native builds need the Curry front end and C++ compiler')
    with tempfile.TemporaryDirectory() as root:
      code = 'root, route, outside = %r, %r, %r\n' % (root, route, outside)
      code += textwrap.dedent(r'''
          import os
          import pathlib
          import shutil
          from unittest import mock
          import curry
          from curry import config, interpreter
          from curry.backends.cxx import curryrtbindings as rt
          from curry.backends.cxx.toolchain import Cpp2So, ICurry2Cpp
          from curry.toolchain import _filenames, _findcurry, _productcache
          from curry.tools import make
          os.environ['CURRYPATH'] = root
          os.environ['SPRITE_CPM_PATH'] = '0'
          os.environ['SPRITE_PRODUCT_CACHE'] = '' if route == 'off' else root + '/cache'
          config.currypath(reset=True)
          curry.path[:] = config.currypath()
          # Temporary test modules normally stay out of the product cache.
          _productcache.excluded = lambda source: False
          dep = root + '/Dependency388.curry'
          main = root + '/Main388.curry'
          pathlib.Path(dep).write_text('module Dependency388 where\nvalue = True\n')
          pathlib.Path(main).write_text(
              'module Main388 where\nimport Dependency388\nmain = value\n')
          def refuse_mapping(*args, **kwds):
              raise AssertionError('disk build mapped a native module')
          refuse_mapping.find_sofilename = rt.SharedCurryModule.find_sofilename
          rt.SharedCurryModule = rt.tiered_adopt = refuse_mapping
          make.main('sprite-make', ['-k', '--so', main])
          if route != 'off':
              assert _productcache.counts['stored'] == 2, _productcache.counts
          if route == 'miss':
              shutil.rmtree(root + '/cache')
          cpp = {}
          for source in (dep, main):
              path = pathlib.Path(_filenames.replacesuffix(source, '.cpp'))
              cpp[str(path)] = path.read_bytes()
              stamp = pathlib.Path(Cpp2So.stampfile(
                  _filenames.replacesuffix(source, config.module_object_suffix())))
              lines = stamp.read_text().splitlines()
              lines[0] = 'stale-runtime'
              stamp.write_text('\n'.join(lines) + '\n')
          compiled = []
          observed = []
          compile_object = Cpp2So.__call__
          restore_object = Cpp2So.restore
          def observe(compiler, filename):
              if observed or _filenames.module_name(filename) != 'Dependency388':
                  return
              generation = _findcurry.generation_for_source(filename, compiler.interp)
              assert generation is not None, 'planning did not load the dependency'
              assert generation.object is None, 'dependency was loaded natively'
              stamp = pathlib.Path(Cpp2So.stampfile(
                  _filenames.replacesuffix(filename, config.module_object_suffix())))
              assert str(stamp.resolve()) not in generation.digests
              assert stamp.read_text().splitlines()[0] == 'stale-runtime'
              observed.append(generation.name)
              if outside:
                  stamp.write_bytes(stamp.read_bytes() + b'outside replacement\n')
          def compile(compiler, filename, *args, **kwds):
              observe(compiler, filename)
              result = compile_object(compiler, filename, *args, **kwds)
              compiled.append(_filenames.module_name(result))
              return result
          def restore(compiler, filename, *args, **kwds):
              if filename.endswith('.cpp'):
                  observe(compiler, filename)
              return restore_object(compiler, filename, *args, **kwds)
          def refuse_generation(*args, **kwds):
              raise AssertionError('warm generated C++ was unnecessarily replaced')
          try:
              with mock.patch.object(Cpp2So, '__call__', compile), \
                   mock.patch.object(Cpp2So, 'restore', restore), \
                   mock.patch.object(config, 'debugging', return_value=True), \
                   mock.patch.object(ICurry2Cpp, '__call__', refuse_generation):
                  make.main('sprite-make', ['--so', main])
          except ValueError as exc:
              raise AssertionError(str(exc)) from exc
          else:
              assert observed == ['Dependency388'], observed
              assert compiled == ([] if route == 'hit' else ['Dependency388', 'Main388']), compiled
              expected = dict(restored=2 if route == 'hit' else 0,
                  stored=2 if route == 'miss' else 0)
              assert _productcache.counts == expected, _productcache.counts
              checker = Cpp2So(interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'}))
              for source in (dep, main):
                  assert checker.stamp_is_current(
                      _filenames.replacesuffix(source, config.module_object_suffix()), [root])
              print('warm batch:', route, 'compiled:', compiled, 'cache:', expected)
          assert observed, 'the loaded dependency was never exercised'
          for filename, before in cpp.items():
              assert pathlib.Path(filename).read_bytes() == before
          ''')
      result = cytest.run_in_subprocess(code, timeout=120, address_space=3000000000)
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_compile_without_cache(self):
    self.run_batch('off')

  def test_compile_with_cache_miss(self):
    self.run_batch('miss')

  def test_restore_from_cache(self):
    self.run_batch('hit')

  def test_compile_replaces_stale_native_output(self):
    self.run_batch('off', outside=True)

  def test_restore_replaces_stale_native_output(self):
    self.run_batch('hit', outside=True)


class TestNativeInputs(cytest.TestCase):
  def run_child(self, body, route='off'):
    if config.cxx_tool() is None or config.curry_frontend() is None:
      self.skipTest('warm native builds need the Curry front end and C++ compiler')
    with tempfile.TemporaryDirectory() as root:
      code = 'root, route = %r, %r\n' % (root, route)
      code += textwrap.dedent(r'''
          import os
          import pathlib
          import shutil
          from unittest import mock
          import curry
          from curry import config, interpreter, toolchain
          from curry.backends.cxx.toolchain import Cpp2So, DiskBuild, ICurry2Cpp
          from curry.toolchain import _filenames, _findcurry, _productcache
          from curry.tools import make
          os.environ['CURRYPATH'] = root
          os.environ['SPRITE_CPM_PATH'] = '0'
          os.environ['SPRITE_PRODUCT_CACHE'] = '' if route == 'off' else root + '/cache'
          config.currypath(reset=True)
          curry.path[:] = config.currypath()
          _productcache.excluded = lambda source: False
          def source(name, text):
              path = root + '/' + name + '.curry'
              pathlib.Path(path).write_text('module ' + name + ' where\n' + text)
              return path
          def stale(path):
              stamp = pathlib.Path(Cpp2So.stampfile(
                  _filenames.replacesuffix(path, config.module_object_suffix())))
              lines = stamp.read_text().splitlines()
              lines[0] = 'stale-runtime'
              stamp.write_text('\n'.join(lines) + '\n')
          ''')
      code += textwrap.dedent(body)
      result = cytest.run_in_subprocess(code, timeout=120, address_space=3000000000)
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def run_replacement(self, route):
    self.run_child(r'''
        leaf = source('Leaf388', 'value = True\n')
        dep = source('Dependency388', 'import Leaf388\nvalueD = value\n')
        main = source('Main388', 'import Dependency388\nmain = valueD\n')
        make.main('sprite-make', ['--so', main])
        for path in (dep, main):
            stale(path)
        replaced = []
        select = Cpp2So._sofilename
        def replace_between_uses(compiler, name, *args, **kwds):
            result = select(compiler, name, *args, **kwds)
            if name == 'Leaf388' and not replaced:
                generation = _findcurry.loaded_generation(name, compiler.interp)
                assert generation is not None
                obj = pathlib.Path(result)
                stamp = pathlib.Path(Cpp2So.stampfile(result)).read_bytes()
                assert compiler.stamp_is_current(result, [root])
                replacement = obj.with_name(obj.name + '.replacement')
                replacement.write_bytes(obj.read_bytes() + b'outside replacement\n')
                os.replace(replacement, obj)
                assert pathlib.Path(Cpp2So.stampfile(result)).read_bytes() == stamp
                replaced.append(result)
                select(compiler, name, *args, **kwds)
            return result
        try:
            with mock.patch.object(Cpp2So, '_sofilename', replace_between_uses), \
                 mock.patch.object(config, 'debugging', return_value=True):
                make.main('sprite-make', ['--so', main])
        except ValueError as exc:
            assert 'products of module Leaf388 changed since it was loaded' in str(exc), str(exc)
            print('native replacement between uses refused:', exc)
        else:
            raise AssertionError('replacement between uses was accepted on ' + route)
        assert len(replaced) == 1, replaced
        ''', route)

  def test_compile_rejects_replacement_between_uses(self):
    self.run_replacement('off')

  def test_restore_rejects_replacement_between_uses(self):
    self.run_replacement('hit')

  def test_shared_dependency(self):
    self.run_child(r"""
        dep = source('Dependency388', 'value = True\n')
        mains = [source(name, 'import Dependency388\nmain = value\n')
            for name in ('Main388', 'Other388')]
        make.main('sprite-make', ['--so'] + mains)
        for path in [dep] + mains:
            stale(path)
        make.main('sprite-make', ['--so'] + mains)
        checker = Cpp2So(interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'}))
        for path in [dep] + mains:
            assert checker.stamp_is_current(
                _filenames.replacesuffix(path, config.module_object_suffix()), [root])
        print('both targets share a current rebuilt dependency')
        """)

  def test_cooperating_builders(self):
    self.run_child(r"""
        import subprocess, sys, time
        dep = source('Dependency388', 'value = True\n')
        main = source('Main388', 'import Dependency388\nmain = value\n')
        make.main('sprite-make', ['--so', main])
        for path in (dep, main):
            stale(path)
        worker = __import__('textwrap').dedent(r'''
        import os, pathlib, sys, time
        from curry import config
        from curry.backends.cxx.toolchain import Cpp2So
        from curry.toolchain import _filenames
        from curry.tools import make
        root, main, number = sys.argv[1:]
        def wait(name):
            end = time.monotonic() + 60
            while not pathlib.Path(root, name).exists():
                assert time.monotonic() < end, name
                time.sleep(.01)
        command, compile = Cpp2So._compileCommand, Cpp2So.__call__
        def prepare(self, *args, **kwds):
            result = list(command(self, *args, **kwds))
            # The private compiler input still carries the original module name.
            if self._moduleName(args[0]) == 'Dependency388':
                pathlib.Path(root, 'ready' + number).touch()
                wait('ready' + str(1 - int(number)))
                if number == '1':
                    wait('published')
            return iter(result)
        def publish(self, filename, *args, **kwds):
            result = compile(self, filename, *args, **kwds)
            if number == '0' and _filenames.module_name(filename) == 'Dependency388':
                pathlib.Path(root, 'published').touch()
            return result
        Cpp2So._compileCommand, Cpp2So.__call__ = prepare, publish
        make.main('sprite-make', ['--so', main])
        ''')
        children = [subprocess.Popen([sys.executable, '-c', worker, root, main, str(n)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for n in range(2)]
        try:
            results = [(p.communicate(timeout=90)[0], p.returncode) for p in children]
        finally:
            for p in children:
                if p.poll() is None:
                    p.kill()
                p.wait()
        assert all(code == 0 for _, code in results), results
        assert pathlib.Path(root, 'published').exists()
        checker = Cpp2So(interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'}))
        for path in (dep, main):
            assert checker.stamp_is_current(
                _filenames.replacesuffix(path, config.module_object_suffix()), [root])
        print('both cooperating builders passed; shared tree is current')
        """)

  def run_first_use(self, route):
    self.run_child(r'''
        from curry.objects.handle import getHandle
        from curry.backends.cxx import curryrtbindings as rt
        path = source('FirstUse388', 'value :: Int\nvalue = 42\n')
        make.main('sprite-make', ['--so', path])
        assert _productcache.counts['stored'] == 1, _productcache.counts
        if route == 'miss':
            shutil.rmtree(root + '/cache')
        stale(path)
        obj = pathlib.Path(_filenames.replacesuffix(path, config.module_object_suffix()))
        replacement = obj.with_name(obj.name + '.replacement')
        replacement.write_bytes(obj.read_bytes() + b'old native product\n')
        os.replace(replacement, obj)
        interp = interpreter.Interpreter(flags={'interpret': 'off', 'jit': 'off'})
        interp.path.insert(0, root)
        module = interp.import_(toolchain.loadicurry(_filenames.icurryfilename(path)),
            currypath=list(interp.path))
        generation = _findcurry.loaded_generation('FirstUse388', interp)
        assert generation is not None
        assert rt.is_trapped(getHandle(module).symbols['value'].info)
        assert interp.eval(module.value).one() == 42
        assert interp.modules['FirstUse388'] is module, 'execution session was reset'
        assert _findcurry.loaded_generation('FirstUse388', interp) is generation
        assert not rt.is_trapped(getHandle(module).symbols['value'].info)
        assert _productcache.counts == dict(
            stored=2 if route == 'miss' else 1,
            restored=1 if route == 'hit' else 0), _productcache.counts
        obj = _filenames.replacesuffix(path, config.module_object_suffix())
        assert Cpp2So(interp).stamp_is_current(obj, [root])
        print('first use accepted its own publication and kept the execution session')
        ''', route)

  def test_first_use_accepts_own_compile(self):
    self.run_first_use('miss')

  def test_first_use_accepts_own_restore(self):
    self.run_first_use('hit')


if __name__ == '__main__':
  import unittest
  unittest.main()
