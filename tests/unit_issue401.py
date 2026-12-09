"""Issue #401: temporary contexts restore the caller after one exit interrupt."""
import cytest # from ./lib; must be first
import contextlib, contextvars, inspect, sys, unittest
import curry
from curry.toolchain import _system, _destination, _curry2icurry
from curry.objects import termshow


@contextlib.contextmanager
def tracing(trace):
  previous = sys.gettrace()
  try:
    sys.settrace(trace)
    yield
  finally:
    sys.settrace(previous)


class TestIssue401(cytest.TestCase):
  def check_exit(self, function, make_case, identity=True):
    # These context generators yield exactly once and succeed in discovery.
    # Ordinary functions identify cleanup by its finally suite, not bytecode.
    code = function.__code__
    lines, start = inspect.getsourcelines(code)
    cleanup = {start + i for i, line in enumerate(lines)
        if line.strip() == 'finally:'}
    first = min(cleanup, default=start - 1)
    boundaries, entered, resumed = [], set(), set()
    def record(frame, event, arg):
      if frame.f_code is code:
        if event == 'call':
          if frame in entered:
            resumed.add(frame)
          entered.add(frame)
        if event == 'line' and (frame in resumed or
            not inspect.isgeneratorfunction(function)) and frame.f_lineno > first:
          if frame.f_lineno not in boundaries:
            boundaries.append(frame.f_lineno)
      return record
    def run_case(trace, interrupted=False):
      action, variable, caller, observe = make_case()
      token = variable.set(caller)
      try:
        if interrupted:
          with self.assertRaises(KeyboardInterrupt) as caught:
            with tracing(trace):
              action()
          self.assertIs(caught.exception, error)
          (self.assertIs if identity else self.assertEqual)(variable.get(), caller)
          observe()
        else:
          with tracing(trace):
            action()
      finally:
        variable.reset(token)

    # Discovery and every target get fresh ContextVars and mutable fixtures.
    try:
      contextvars.Context().run(run_case, record)
    finally:
      entered.clear()
      resumed.clear()
    self.assertTrue(boundaries)
    for target in boundaries:
      with self.subTest(exit=function.__qualname__, line=target):
        error = KeyboardInterrupt('context exit')
        def inject(frame, event, arg):
          if frame.f_code is code and event == 'line' and frame.f_lineno == target:
            sys.settrace(None)
            raise error
          return inject
        contextvars.Context().run(run_case, inject, True)

  def test_currypath(self):
    for caller in (None, 'caller'):
      def make_case():
        def action():
          with _system.bindCurryPath(['temporary']):
            pass
        def observe():
          from unittest.mock import patch
          with patch.object(_system.sp, 'Popen') as popen:
            popen.return_value.communicate.return_value = ('', '')
            popen.return_value.wait.return_value = 0
            _system.pexec(['unused'])
            import os
            self.assertEqual(popen.call_args.kwargs['env'].get('CURRYPATH'),
                caller if caller is not None else os.environ.get('CURRYPATH'))
        return action, _system._child_currypath, caller, observe
      self.check_exit(_system.bindCurryPath.__wrapped__, make_case)

  def test_publication(self):
    for factory, variable in ((_destination.stage_library, _destination._staging),
        (_destination.publication, _destination._importing)):
      for caller in (False, True):
        def make_case():
          def action():
            with factory(not caller):
              pass
          def observe():
            from unittest.mock import patch
            if factory is _destination.stage_library:
              with _destination.publication(True):
                self.assertIs(_destination._importing.get(), not caller)
            else:
              with patch.object(_destination, 'writable', return_value=True), \
                  patch.object(_destination._findcurry, '_installed_library_file',
                      return_value=True):
                self.assertEqual(_destination.needs_private('Probe.icy', ()), caller)
          return action, variable, caller, observe
        self.check_exit(factory.__wrapped__, make_case)

  def test_completions(self):
    for nondefault in (False, True):
      def make_case():
        scopes = []
        @_curry2icurry.with_completion_checks
        def action():
          scope = _curry2icurry._load_completions.get()
          scope.checks['probe'] = True
          scopes.append(scope)
        def observe():
          self.assertFalse(scopes[-1].active)
          self.assertFalse(scopes[-1].checks)
          previous = scopes[-1]
          action()
          self.assertIsNot(scopes[-1], previous)
        caller = _curry2icurry._CompletionScope() if nondefault else None
        if caller is not None:
          caller.active = False
        return action, _curry2icurry._load_completions, caller, observe
      function = make_case()[0]
      self.check_exit(function, make_case)

  def test_show(self):
    value = curry.term(1)
    for nondefault in (False, True):
      for explicit_context in (False, True):
        def make_case():
          caller = termshow.Context() if nondefault else None
          explicit = termshow.Context() if explicit_context else None
          if explicit is not None:
            lets, defining = explicit.lets, explicit.defining
          def observe():
            self.assertEqual(curry.show(value), '1')
            if explicit is not None:
              self.assertIs(explicit.lets, lets)
              self.assertIs(explicit.defining, defining)
          return (lambda: termshow.show(value, explicit),
              termshow._CONTEXT, caller, observe)
        self.check_exit(termshow.show, make_case)


if __name__ == '__main__':
  unittest.main()
