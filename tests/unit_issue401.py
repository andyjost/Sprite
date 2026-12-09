"""Issue #401: temporary contexts restore the caller after one exit interrupt."""
import cytest # from ./lib; must be first
import contextlib, contextvars, inspect, itertools, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import curry
from curry.toolchain import _system, _destination, _curry2icurry, _frontend, plans, makecurry
from curry.objects import termshow


_names = itertools.count()


def source_file(test, prefix, body='value :: Int\nvalue = 17\n'):
  directory = tempfile.TemporaryDirectory(prefix='sprite-exit-')
  test.addCleanup(directory.cleanup)
  name = prefix + str(next(_names))
  source = Path(directory.name) / (name + '.curry')
  source.write_text('module %s where\n%s' % (name, body))
  return source


@contextlib.contextmanager
def tracing(trace):
  previous = sys.gettrace()
  try:
    sys.settrace(trace)
    yield
  finally:
    sys.settrace(previous)


class TestIssue401(cytest.TestCase):
  def check_exit(self, function, make_case, identity=True, all_lines=False):
    # These context generators yield exactly once and succeed in discovery.
    # Ordinary functions identify cleanup by its finally suite, not bytecode.
    code = function.__code__
    lines, start = inspect.getsourcelines(code)
    cleanup = {start + i for i, line in enumerate(lines)
        if line.strip() == 'finally:'}
    first = start - 1 if all_lines else min(cleanup, default=start - 1)
    boundaries, entered, resumed = [], set(), set()
    def record(frame, event, arg):
      if frame.f_code is code:
        if event == 'call':
          if frame in entered:
            resumed.add(frame)
          entered.add(frame)
        if event == 'line' and (frame in resumed or
            not inspect.isgeneratorfunction(function)) and frame.f_lineno > first:
          # A try header installs the guard; it is not a cleanup statement.
          if all_lines and lines[frame.f_lineno - start].strip() == 'try:':
            return record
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
    for explicit in (False, True):
      def make_case():
        source = source_file(self, 'Path401')
        caller = str(source.parent) if explicit else None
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
          # Run the user compiler command through the restored child path,
          # then import its product on this thread. The temporary path has no
          # module of this name, so it cannot produce this result.
          command = [sys.executable, '-m', 'curry.tools.make', '--icy', '--quiet',
              source.stem]
          with patch.dict(os.environ, CURRYPATH=str(source.parent)):
            _system.pexec(command)
          from curry.interpreter import Interpreter
          from curry.toolchain import _filenames
          self.assertTrue(os.path.isfile(_filenames.icurryfilename(str(source))))
          interp = Interpreter()
          interp.path = [str(source.parent)] + list(interp.path)
          self.assertEqual(list(interp.eval(interp.import_(source.stem).value)), [17])
        return action, _system._child_currypath, caller, observe
      self.check_exit(_system.bindCurryPath.__wrapped__, make_case)

  def test_publication(self):
    for factory, variable in ((_destination.stage_library, _destination._staging),
        (_destination.publication, _destination._importing)):
      for caller in (False, True):
        def make_case():
          source = source_file(self, 'Publication401')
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
            # Treat just this fixture as installed; keep real path selection,
            # front-end execution, and product publication.
            real = _destination._findcurry._installed_library_file
            def installed(filename):
              return (filename is not None and
                  Path(os.path.abspath(filename)).is_relative_to(source.parent)) or real(filename)
            with patch.object(_destination._findcurry,
                '_installed_library_file', installed):
              scope = (_destination.publication(True) if
                  factory is _destination.stage_library else contextlib.nullcontext())
              with scope:
                product = _frontend.curry2flat(str(source), list(curry.path))
            private = not Path(product).is_relative_to(source.parent)
            self.assertEqual(private, not caller if
                factory is _destination.stage_library else caller)
            self.assertTrue(os.path.isfile(product))
          return action, variable, caller, observe
        self.check_exit(factory.__wrapped__, make_case)

  def test_completions(self):
    for nondefault in (False, True):
      def make_case():
        scopes = []
        source = source_file(self, 'Completion401')
        plan = plans.makeplan(None, plans.MAKE_ICURRY)
        icy = makecurry(plan, str(source), list(curry.path), is_sourcefile=True)
        paths = (str(source), icy + '.source', icy, icy + '.imports',
            icy[:-4] + '.fint', icy[:-4] + '.icurry')
        key = (str(source), icy, False)
        @_curry2icurry.with_completion_checks
        def action():
          scope = _curry2icurry._load_completions.get()
          scope.checks['probe'] = True
          scope.checks[key] = _curry2icurry._completion_identity(paths), True
          scopes.append(scope)
          with patch.object(_curry2icurry, '_source_matches',
              wraps=_curry2icurry._source_matches) as checked:
            makecurry(plan, str(source), list(curry.path), is_sourcefile=True)
          self.assertFalse(any(call.args[0] == str(source)
              for call in checked.call_args_list))
        def observe():
          self.assertFalse(scopes[-1].active)
          self.assertFalse(scopes[-1].checks)
          real = _curry2icurry._source_matches
          with patch.object(_curry2icurry, '_source_matches', wraps=real) as checked:
            self.assertEqual(makecurry(plan, str(source), list(curry.path),
                is_sourcefile=True), icy)
          self.assertTrue(any(call.args[0] == str(source)
              for call in checked.call_args_list))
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
