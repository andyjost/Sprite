"""Issue #412: private modules and diagnostics survive one exit interrupt."""
import cytest # from ./lib; must be first
import unittest
import unit_issue401
from curry.interpreter import Interpreter
from curry.toolchain import _frontend


class TestIssue412(cytest.TestCase):
  check_exit = unit_issue401.TestIssue401.check_exit

  def test_private_modules(self):
    for nested in (False, True):
      def make_case():
        interp = Interpreter()
        caller = {'Caller': object()} if nested else None
        registry = interp.modules if caller is None else caller
        def action():
          with interp._private_modules():
            interp.modules['Temporary'] = object()
        def observe():
          self.assertIs(interp.modules, registry)
          self.assertNotIn('Temporary', interp.modules)
          with interp._private_modules():
            self.assertEqual(interp.modules, registry)
        return action, interp._module_view, caller, observe
      self.check_exit(Interpreter._private_modules.__wrapped__, make_case)

  def test_diagnostic_mapping(self):
    for nested in (False, True):
      def make_case():
        caller = (_frontend._DiagnosticScope('caller', lambda text, path: path + text)
            if nested else None)
        scopes = []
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
        return action, _frontend._diagnostic_mapper, caller, observe
      self.check_exit(_frontend.diagnostic_mapping.__wrapped__, make_case)


if __name__ == '__main__':
  unittest.main()
