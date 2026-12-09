"""An interrupted tidy exit must not leave a later loader input behind."""
import cytest # from ./lib; must be first
import inspect, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import curry
from curry.interpreter import Interpreter
from curry.objects.handle import getHandle
from curry.toolchain import plans, makecurry, _filenames, _makecurry
from curry.backends.cxx import loader, toolchain
import unit_issue401
from unit_issue401 import tracing, source_file
from unit_issue413 import State


class TestTidy(cytest.TestCase):
  check_exit = unit_issue401.TestIssue401.check_exit

  def test_removal_boundaries(self):
    def make_case():
      source = source_file(self, 'TidyBoundary413')
      builder = Interpreter({'interpret': 'off', 'jit': 'off'})
      product = makecurry(plans.makeplan(builder, plans.MAKE_ALL, disk=True),
          str(source), list(builder.path), is_sourcefile=True)
      cpp = _filenames.replacesuffix(product, '.cpp')
      python = source.with_suffix('.py')
      python.write_text('value = 17\n')
      import importlib.util
      bytecode = Path(importlib.util.cache_from_source(str(python)))
      bytecode.parent.mkdir(exist_ok=True)
      bytecode.write_bytes(b'fixture')
      context = _makecurry.ToolchainContext(tidy=True)
      context.intermediates = [cpp, cpp, str(python),
          _filenames.replacesuffix(product, '.icy'),
          _filenames.replacesuffix(product, '.img')]
      state = State(lambda: None, lambda value: None)
      def action():
        context.__exit__(None, None, None)
      def observe():
        later = Interpreter({'interpret': 'new', 'jit': 'off'})
        later.path = [str(source.parent)] + list(later.path)
        with patch.object(loader, 'needed_modules', wraps=loader.needed_modules) as reads:
          module = later.import_(source.stem)
        self.assertEqual(list(later.eval(module.value)), [17])
        self.assertEqual(getHandle(module).sofilename, product)
        self.assertTrue(any(call.args == (product,) for call in reads.call_args_list))
        for path in (cpp, python, bytecode):
          self.assertFalse(os.path.exists(path))
      return action, state, None, observe
    function = getattr(_makecurry.ToolchainContext, '_tidy',
        _makecurry.ToolchainContext.__exit__)
    self.check_exit(function, make_case, all_lines=True)

  def test_later_import(self):
    # Compare the dependency readers through actual imports, including a
    # dependency with no current object. Every case owns its native name.
    for stale in (False, True):
      for interrupted in (False, True):
        with self.subTest(stale=stale, interrupted=interrupted), \
            tempfile.TemporaryDirectory() as directory:
          name = 'Tidy413S%dI%d' % (stale, interrupted)
          dep = name + 'Dep'
          root = Path(directory)
          (root / (dep + '.curry')).write_text(
              'module %s where\nvalue :: Int\nvalue = 23\n' % dep)
          source = root / (name + '.curry')
          source.write_text('module %s where\nimport %s\nvalue :: Int\nvalue = %s.value\n'
              % (name, dep, dep))
          interp = Interpreter({'interpret': 'off', 'jit': 'off'})
          path = [directory] + list(interp.path)
          plan = plans.makeplan(interp, plans.MAKE_ALL, disk=True)
          product = makecurry(plan, str(source), path, is_sourcefile=True)
          cpp = _filenames.replacesuffix(product, '.cpp')
          expected = toolchain.Cpp2So(interp)._importedModules(cpp)
          self.assertEqual(expected, loader.needed_modules(product))
          if stale:
            dep_object = _filenames.replacesuffix(str(root / (dep + '.curry')),
                curry.config.module_object_suffix())
            os.unlink(toolchain.Cpp2So.stampfile(dep_object))
          context = _makecurry.ToolchainContext(tidy=True)
          context.intermediates = [cpp]
          error = KeyboardInterrupt('tidy exit')
          def inject(frame, event, arg):
            if (event == 'line' and frame.f_code.co_filename ==
                _makecurry.__file__ and
                inspect.getframeinfo(frame).code_context[0].strip() ==
                    'os.unlink(intermediate)'):
              import sys
              sys.settrace(None)
              raise error
            return inject
          if interrupted:
            with self.assertRaises(KeyboardInterrupt) as caught:
              with tracing(inject):
                context.__exit__(None, None, None)
            self.assertIs(caught.exception, error)
          else:
            context.__exit__(None, None, None)
          later = Interpreter({'interpret': 'new', 'jit': 'off'})
          later.path = path
          reads = []
          original = loader.needed_modules
          def needed(filename):
            reads.append(filename)
            return original(filename)
          with patch.object(loader, 'needed_modules', needed):
            module = later.import_(name, currypath=path)
          self.assertEqual(list(later.eval(module.value)), [23])
          selected = getHandle(module).sofilename
          self.assertEqual(selected, None if stale else product)
          print('tidy', stale, interrupted, 'cpp remains', os.path.exists(cpp),
              'object reader', product in reads, 'native', selected is not None,
              'value', 23)
          # The selected product and value agree, but --tidy has a visible
          # leftover which this next import actually reads.
          self.assertFalse(os.path.exists(cpp))
          self.assertIn(product, reads)


if __name__ == '__main__':
  unittest.main()
