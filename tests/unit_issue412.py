"""Issue #412: private modules and diagnostics survive one exit interrupt."""
import cytest # from ./lib; must be first
import os, unittest
from unittest.mock import patch
import curry
import unit_issue401
from curry.interpreter import Interpreter
from curry.toolchain import _frontend


class TestIssue412(cytest.TestCase):
  check_exit = unit_issue401.TestIssue401.check_exit

  def test_private_modules(self):
    for nested in (False, True):
      def make_case():
        interp = Interpreter()
        interp.import_('Prelude')
        caller = dict(interp.modules) if nested else None
        registry = interp.modules if caller is None else caller
        source = unit_issue401.source_file(self, 'Registry412')
        abandoned = []
        def action():
          with interp._private_modules():
            interp.modules['Temporary'] = object()
            abandoned.append(interp.modules)
        def observe():
          self.assertIs(interp.modules, registry)
          self.assertNotIn('Temporary', interp.modules)
          with interp._private_modules():
            self.assertEqual(interp.modules, registry)
          interp.path = [str(source.parent)] + list(interp.path)
          module = interp.import_(source.stem)
          self.assertIs(registry[source.stem], module)
          self.assertIs(interp.import_(source.stem), module)
          self.assertNotIn(source.stem, abandoned[0])
          self.assertEqual(list(interp.eval(module.value)), [17])
        return action, interp._module_view, caller, observe
      self.check_exit(Interpreter._private_modules.__wrapped__, make_case)

  def test_diagnostic_mapping(self):
    for nested in (False, True):
      def make_case():
        caller = (_frontend._DiagnosticScope('caller', lambda text, path: path + text)
            if nested else None)
        scopes = []
        source = unit_issue401.source_file(self, 'Diagnostic412',
            'f :: Int -> Int\nf 0 = 0\nf _ = 1\n')
        def action():
          with _frontend.diagnostic_mapping('temporary', lambda text, path: path):
            scopes.append(_frontend._diagnostic_mapper.get())
        def observe():
          self.assertFalse(scopes[-1].active)
          self.assertIsNone(scopes[-1].mapper)
          scope = _frontend._diagnostic_mapper.get()
          self.assertIs(scope, caller)
          if scope is not None:
            self.assertEqual(scope.transform(' report'), 'caller report')
          with _frontend.diagnostic_mapping('later', None):
            pass
          self.assertIs(_frontend._diagnostic_mapper.get(), caller)
          with patch.dict(os.environ, SPRITE_FRONTEND_WARNINGS='1'), \
              self.assertWarns(curry.CurryWarning) as warning:
            _frontend.curry2flat(str(source), list(curry.path))
          message = str(warning.warning)
          self.assertIn('Warning:', message)
          self.assertEqual(message.startswith('caller'), nested)
          self.assertNotEqual(message, 'temporary')
        return action, _frontend._diagnostic_mapper, caller, observe
      self.check_exit(_frontend.diagnostic_mapping.__wrapped__, make_case)


if __name__ == '__main__':
  unittest.main()
