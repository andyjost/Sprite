"""Issue #407: an interrupted tracer releases generator frames."""
import cytest # from ./lib; must be first
import contextlib, inspect, sys, unittest
from unit_issue345 import FIXTURE


class TestIssue407(cytest.TestCase):
  def test_injection_releases_frames(self):
    namespace = {}
    exec(FIXTURE, namespace)
    @contextlib.contextmanager
    def context():
      try:
        yield
      finally:
        pass
    function = context.__wrapped__
    lines, start = inspect.getsourcelines(function)
    target = start + next(i for i, line in enumerate(lines) if line.strip() == 'pass')
    saved = []
    with namespace['inject'](function, target):
      with context():
        saved.append(sys.gettrace())
    sets = [cell.cell_contents for cell in saved[0].__closure__
        if isinstance(cell.cell_contents, set)]
    self.assertTrue(sets)
    self.assertTrue(all(not value for value in sets), 'tracer retains frames')


if __name__ == '__main__':
  unittest.main()
