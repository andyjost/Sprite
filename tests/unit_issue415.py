"""Interrupted clock exits and cache transactions must not poison later work."""
import cytest # from ./lib; must be first
import contextlib, sqlite3, unittest
from unittest.mock import patch
from curry import cache
from curry.interpreter import Interpreter
from curry.toolchain import _makecurry, _filenames, plans, makecurry
import unit_issue401
from unit_issue401 import source_file
from unit_issue413 import State
from unit_cache import cache_file


class TestIssue415(cytest.TestCase):
  check_exit = unit_issue401.TestIssue401.check_exit

  def test_clock(self):
    for nested in (False, True):
      def make_case():
        clock = _makecurry.CompileClock()
        interp = Interpreter()
        ticks = [10.0]
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(_makecurry, 'compile_clock', clock))
        stack.enter_context(patch.object(_makecurry.time, 'perf_counter', lambda: ticks[0]))
        clock._local.start = ticks[0]
        source = source_file(self, 'Clock415')
        clock._local.depth = int(nested)
        state = State(lambda: None, lambda value: None)
        def action():
          with clock:
            ticks[0] += 5
        def observe():
          if nested:
            self.assertEqual(clock.seconds, 0)
            clock.__exit__(None, None, None)
          # An interrupted sample may be omitted, but is never counted twice.
          self.assertIn(clock.seconds, (0, 5))
          before = interp.stats()['compile']
          plan = plans.makeplan(None, plans.MAKE_ICURRY)
          original = plan.stages[0].step
          def step(*args, **kwargs):
            result = original(*args, **kwargs)
            ticks[0] += 7
            return result
          plan.stages[0] = plans.Stage(plan.stages[0].suffixes, step)
          product = makecurry(plan, str(source), list(interp.path), is_sourcefile=True)
          self.assertEqual(product, _filenames.icurryfilename(str(source)))
          self.assertEqual(interp.stats()['compile'] - before, 7)
          self.assertEqual(clock._local.depth, 0)
        return action, state, None, observe
      self.check_exit(_makecurry.CompileClock.__exit__, make_case,
          identity=False, all_lines=True)

  def test_cache_transaction(self):
    def make_case():
      stack = contextlib.ExitStack()
      self.addCleanup(stack.close)
      database = stack.enter_context(cache_file())
      source = source_file(self, 'Transaction415')
      slot = cache.Curry2ICurryCache.Slot(str(source),
          _filenames.icurryfilename(str(source)))
      state = State(lambda: None, lambda value: None)
      statements = []
      slot.db.set_trace_callback(statements.append)
      def action():
        slot._store(source.stem, '', 'injected error record')
      def observe():
        # timeout=0 makes a leaked write lock fail immediately, without a sleep.
        with contextlib.closing(sqlite3.connect(database, timeout=0)) as other:
          other.execute('CREATE TABLE following_operation (value)')
          other.execute('INSERT INTO following_operation VALUES (29)')
          other.commit()
          self.assertEqual(other.execute('SELECT value FROM following_operation').fetchone(), (29,))
        self.assertFalse(slot.db.in_transaction)
        rows = slot.db.execute('SELECT count(*) FROM [%s]'
            % cache.Curry2ICurryCache.TABLE).fetchone()[0]
        self.assertEqual(rows, int('COMMIT' in statements))
        slot.key = 'following'
        slot._store(source.stem, '', 'following error record')
        with contextlib.closing(sqlite3.connect(database, timeout=0)) as reader:
          self.assertEqual(reader.execute('SELECT name FROM [%s] WHERE key=?'
              % cache.Curry2ICurryCache.TABLE, ('following',)).fetchone(), (source.stem,))
      return action, state, None, observe
    self.check_exit(cache.Curry2ICurryCache.Slot._store, make_case, all_lines=True)


if __name__ == '__main__':
  unittest.main()
