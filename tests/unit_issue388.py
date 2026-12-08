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
              assert str(stamp.resolve()) in generation.digests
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
              assert outside, str(exc)
              assert 'products of module Dependency388 changed' in str(exc), str(exc)
              print('outside replacement refused:', exc)
          else:
              assert not outside, 'outside replacement was accepted'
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

  def test_compile_rejects_outside_replacement(self):
    self.run_batch('off', outside=True)

  def test_restore_rejects_outside_replacement(self):
    self.run_batch('hit', outside=True)


if __name__ == '__main__':
  import unittest
  unittest.main()
