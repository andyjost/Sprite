"""Issue #413: binding and recursion-limit restoration after an interrupt."""
import cytest # from ./lib; must be first
import sys, unittest
import unit_issue401
from curry.utility import maxrecursion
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
          mapping = {}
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
          return action, state, caller, observe
        self.check_exit(Binding.__exit__, make_case)
        self.check_exit(Binding._restore, make_case)

  def test_committed_binding(self):
    mapping = {}
    with Binding(mapping, 'key', 7) as binding:
      binding.commit()
    self.assertEqual(mapping, {'key': 7})

  def test_recursion_limit(self):
    def make_case():
      caller = sys.getrecursionlimit()
      state = State(sys.getrecursionlimit, sys.setrecursionlimit)
      def action():
        with maxrecursion(caller + 100):
          pass
      def observe():
        with maxrecursion(caller + 200):
          pass
        self.assertEqual(sys.getrecursionlimit(), caller)
      return action, state, caller, observe
    self.check_exit(maxrecursion.__wrapped__, make_case, identity=False)


if __name__ == '__main__':
  unittest.main()
