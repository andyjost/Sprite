"""Issue #413: binding and recursion-limit restoration after an interrupt."""
import cytest # from ./lib; must be first
import sys, unittest
import unit_issue401
from curry.utility import maxrecursion
from curry.interpreter import Interpreter
from curry.toolchain import plans, makecurry
from curry.backends.cxx.toolchain import source_record
from curry.utility.binding import Binding, del_


class State:
  """Adapt a process setting to the shared exit tracer's get/set protocol."""
  def __init__(self, get, put):
    self.get, self.put = get, put

  def set(self, value):
    previous = self.get()
    self.put(value)
    return previous

  def reset(self, token):
    self.put(token)


class TestIssue413(cytest.TestCase):
  check_exit = unit_issue401.TestIssue401.check_exit

  def test_binding(self):
    for caller in (del_, 17):
      for temporary in (del_, 29):
        def make_case():
          interp = Interpreter()
          mapping = interp.flags
          source = unit_issue401.source_file(self, 'Binding413')
          def put(value):
            if value is del_:
              mapping.pop('inline_budget', None)
            else:
              mapping['inline_budget'] = value
          state = State(lambda: mapping.get('inline_budget', del_), put)
          def action():
            with Binding(mapping, 'inline_budget', temporary):
              pass
          def observe():
            with Binding(mapping, 'inline_budget', 41) as later:
              self.assertIs(later.prev, caller)
            self.assertIs(state.get(), caller)
            plan = plans.makeplan(interp, plans.MAKE_ICURRY | plans.MAKE_IMAGE |
                plans.MAKE_TARGET_SOURCE, disk=True)
            if caller is del_:
              with self.assertRaises(KeyError):
                makecurry(plan, str(source), list(interp.path), is_sourcefile=True)
            else:
              product = makecurry(plan, str(source), list(interp.path), is_sourcefile=True)
              self.assertEqual(source_record(product)['budget'], caller)
          return action, state, caller, observe
        self.check_exit(Binding.__exit__, make_case)
        if hasattr(Binding, '_restore'):
          self.check_exit(Binding._restore, make_case)

  def test_compilation_budget(self):
    def make_case():
      interp = Interpreter({'inline_budget': 3})
      source = unit_issue401.source_file(self, 'Budget413')
      state = State(lambda: interp.flags['inline_budget'],
          lambda value: interp.flags.__setitem__('inline_budget', value))
      def action():
        with Binding(interp.flags, 'inline_budget', 19):
          pass
      def observe():
        plan = plans.makeplan(interp, plans.MAKE_ICURRY | plans.MAKE_IMAGE |
            plans.MAKE_TARGET_SOURCE, disk=True)
        product = makecurry(plan, str(source), list(interp.path), is_sourcefile=True)
        self.assertEqual(source_record(product)['budget'], 3)
      return action, state, 3, observe
    self.check_exit(Binding.__exit__, make_case)
    if hasattr(Binding, '_restore'):
      self.check_exit(Binding._restore, make_case)

  def test_committed_binding(self):
    mapping = {}
    with Binding(mapping, 'key', 7) as binding:
      binding.commit()
    self.assertEqual(mapping, {'key': 7})

  def test_recursion_limit(self):
    def recurse(n):
      return 0 if n == 0 else 1 + recurse(n - 1)
    def make_case():
      caller = 250
      state = State(sys.getrecursionlimit, sys.setrecursionlimit)
      def action():
        with maxrecursion(caller + 1000):
          self.assertEqual(recurse(500), 500)
      def observe():
        with maxrecursion(caller + 200):
          pass
        self.assertEqual(sys.getrecursionlimit(), caller)
        with self.assertRaises(RecursionError):
          recurse(500)
      return action, state, caller, observe
    self.check_exit(maxrecursion.__wrapped__, make_case, identity=False)


if __name__ == '__main__':
  unittest.main()
