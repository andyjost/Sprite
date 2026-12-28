'''The lazy searches returned by Interpreter.eval and Interpreter.solve.'''

from . import conversions, flags
from .. import backends, expressions, inspect
from ..objects import CurryNodeInfo
from ..objects.results import Answer, Bindings, Results, Stream
from ..objects.terms import Char, Term, Var, check_live, named_vars, term, walk_forms
from ..toolchain.flat2icurry import flatcurry as fc
from ..typecheck import goals
from ..typecheck.builder import _follow
from ..typecheck.builder import Description
from ..typecheck.engine import _LazyText
from ..exceptions import (
    CurryFileNotFoundError, CurryIOError, CurryTypeError, StackLimitError, StaleError
  )

IO = fc.prelude('IO')


def _legacy_description(value, legacy):
  stack, seen = [value], set()
  while stack:
    value = stack.pop()
    if isinstance(value, legacy):
      return True
    if isinstance(value, (list, tuple)) and id(value) not in seen:
      seen.add(id(value))
      stack.extend(value)
  return False


def _arguments(interp, args, kwds):
  if len(args) == 1:
    value = args[0]
    if isinstance(value, str) and not isinstance(value, Char):
      from ..typecheck.errors import ConversionError
      raise ConversionError('a str goal needs curry.parse(text) for code or curry.term(text) for a String')
    legacy = (
        Description, expressions.free, expressions.ref, expressions.typed
      , expressions.cons, expressions.unboxed, expressions.fwd, expressions.choice
      , expressions.anchor
      )
    if not isinstance(value, (Term, backends.Node, CurryNodeInfo, goals.Goal, *legacy)) \
        and not kwds and not _legacy_description(value, (*legacy, backends.Node)):
      # Raw symbol descriptions remain at the old door.
      application = isinstance(value, list) and value and isinstance(value[0], CurryNodeInfo)
      if isinstance(value, list) and any(isinstance(v, expressions.unboxed) for v in value):
        application = True
      if not application:
        # Ordinary conversion checks the snapshot as it is built.
        return (term(interp, value),)
  check_live(args[0] if len(args) == 1 else args)
  return args


def _text(value):
  if isinstance(value, goals.Goal):
    return value.text or _text(value.expr)
  if isinstance(value, backends.Node):
    # A raw graph can be cyclic or enormous. Its head names the old door.
    return value.info.name
  try:
    return str(value)
  except RecursionError:
    return '<term>'


def _lazy_text(value):
  if isinstance(value, goals.Goal):
    return value.text or _lazy_text(value.expr)
  if isinstance(value, backends.Node):
    # The raw door lends the graph to the runtime. Preserve its head name
    # before the graph is rewritten; no term rendering is involved.
    return value.info.name
  if _legacy_description(value, (
      backends.Node, Description, expressions.free, expressions.ref,
      expressions.typed, expressions.cons, expressions.unboxed, expressions.fwd,
      expressions.choice, expressions.anchor)):
    # Legacy descriptions can lend nested raw graphs to the runtime too.
    return _text(value)
  return _LazyText(lambda: _text(value))


def _under_io(typeexpr):
  if isinstance(typeexpr, fc.TCons) and typeexpr.name == IO and len(typeexpr.args) == 1:
    return typeexpr.args[0]
  return typeexpr


class _Variables:
  '''Resolve runtime variables to their Python identities within one run.'''
  def __init__(self, interp, source):
    self.interp = interp
    self.source = tuple(v for v in source if not getattr(v, '_anonymous', False))
    self.foreign = {}
    self.begin_value()

  def begin_value(self):
    # A later answer (or stream event) can realize another PythonFree
    # allocator. Defer the index until conversion actually needs a variable.
    self.held = None

  def _index(self):
    held_vars = {}
    for var in self.source:
      held = var._marker._shared(self.interp)
      if held is not None:
        held = _follow(held)
        if inspect.isa_freevar(held):
          # Preserve the first source identity when markers share an id.
          held_vars.setdefault(inspect.get_freevar_id(held), var)
        elif held.info is self.interp.backend.fundamental_symbols.PythonFree:
          # An undemanded marker has no runtime variable id yet.
          held_vars.setdefault(('marker', held.id()), var)
    self.held = held_vars

  def __call__(self, node):
    vid = inspect.get_freevar_id(node)
    if self.held is None:
      self._index()
    if vid is None:
      return self.held.get(('marker', node.id()))
    if vid in self.held:
      return self.held[vid]
    if vid not in self.foreign:
      var = Var(self.interp)
      var._marker._share(self.interp, node)
      self.foreign[vid] = var
    return self.foreign[vid]


def _converter(interp, typeexpr, variables):
  variables = _Variables(interp, variables)
  to_python = conversions.ToPython(variable=variables, interp=interp)
  typeexpr = _under_io(typeexpr)
  def convert(ip, value):
    variables.begin_value()
    return to_python.result(value, typeexpr)
  convert.string_results = conversions._may_contain_string(typeexpr)
  return convert


def _live_values(interp, session, values):
  """Check the session on both sides of every deferred native step."""
  while True:
    if session is not interp._session:
      raise StaleError('the interpreter was reset while consuming results')
    try:
      value = next(values)
    except StopIteration:
      if session is not interp._session:
        raise StaleError('the interpreter was reset while consuming results')
      return
    if session is not interp._session:
      raise StaleError('the interpreter was reset while consuming results')
    yield value


def _results_check(interp, session):
  started = False
  def check():
    nonlocal started
    if session is not interp._session:
      raise StaleError('the interpreter was reset while consuming results' if started
          else 'the interpreter was reset before consuming the results')
    started = True
  return check


def _run(interp, goal, convert, answer=False, session=None, search=None):
  if session is None:
    session = interp._session
  if interp._session is not session:
    raise StaleError('the interpreter was reset before consuming the results')
  # Creating a runtime state can inspect the root. Defer it until next().
  interp.backend.before_evaluation(interp)
  values = goal.evaluate(interp, search=search,
                         string_results=convert is not None and convert.string_results)
  try:
    for value in _live_values(interp, session, values):
      bindings = Bindings() if answer else None
      if convert is not None:
        value = convert(interp, value)
      yield Answer(value, bindings) if answer else value
  except FileNotFoundError as error:
    if isinstance(error, CurryFileNotFoundError):
      raise
    exc = CurryFileNotFoundError('i/o error: %s: %s' % (error.strerror, error.filename))
    exc.filename = error.filename
    raise exc from None
  except OSError as error:
    from ..backends.cxx.curryrtbindings import _curryrtbindings
    if isinstance(error, CurryIOError) or _curryrtbindings._is_mapping_refusal(error):
      raise
    raise CurryIOError('i/o error: %s' % error.strerror) from None
  except RecursionError as error:
    raise StackLimitError(str(error)) from None
  finally:
    values.close()


def eval(interp, *args, **kwds):
  """Return the converted values of an internal goal description."""
  return _evaluate(interp, args, kwds, raw=False)


def _eval_search(interp, goal, search):
  """Public evaluation entry, separate from the internal anchor keywords."""
  if search is not None:
    flags.check_flags({'search': search})
  return _evaluate(interp, (goal,), {}, raw=False, search=search)


def eval_nodes(interp, *args, **kwds):
  """Return runtime nodes for internal callers."""
  return _evaluate(interp, args, kwds, raw=True)


def _evaluate(interp, args, kwds, raw, search=None):
  session = interp._session
  args = _arguments(interp, args, kwds)
  variables = [v for v in walk_forms(args, construction=True) if isinstance(v, Var)]
  goal = goals.make_goal(interp, args, exprtype=kwds.pop('exprtype', None), anchors=kwds)
  text = goal.text or _lazy_text(args[0])
  convert = None if raw else _converter(interp, expressions.result_type(interp, goal.expr), variables)
  return Results(_run(interp, goal, convert, session=session, search=search), text,
      check=_results_check(interp, session))


def solve(interp, goal, *, search=None):
  '''Return a Results of Answer(value, bindings), reporting every held Var.'''
  if search is not None:
    flags.check_flags({'search': search})
  session = interp._session
  args = _arguments(interp, (goal,), {})
  value = args[0]
  named_vars(value)  # Retain the duplicate-name check.
  all_vars = tuple(dict.fromkeys(v for v in walk_forms(value, construction=True)
                                if isinstance(v, Var)))
  variables = tuple(v for v in all_vars if not getattr(v, '_anonymous', False))
  if variables:
    bindings = ()
    for var in reversed(variables):
      bindings = (var, bindings)
    goal = goals.make_goal(interp, ((value, bindings),))
    convert = _converter(interp, expressions.result_type(interp, goal.expr), variables)
    def answers():
      values = _run(interp, goal, convert, session=session, search=search)
      try:
        for result, bindings in values:
          parts = []
          for var in variables:
            part, bindings = bindings
            parts.append((var, part))
          yield Answer(result, Bindings(parts, variables))
      finally:
        values.close()
    values = answers()
  else:
    goal = goals.make_goal(interp, args)
    convert = _converter(interp, expressions.result_type(interp, goal.expr), all_vars)
    values = _run(interp, goal, convert, answer=True, session=session, search=search)
  return Results(values, _lazy_text(value), check=_results_check(interp, session))


def _yield_type(interp, printer):
  # The printer supplies the type information its dictionaries retain.
  from ..typecheck.stream import output_type
  return output_type(interp, printer)


def _print_yield(interp, event, search=None):
  value, printer = event.successors
  text = interp._expr(interp._symbol('Prelude.apply'), printer, value)
  text = interp._expr(interp._symbol('Prelude.$##'),
      interp._symbol('Prelude.returnIO'), text)
  typeexpr = expressions.result_type(interp, text)
  values = _evaluate(interp, (text,), {}, raw=True, search=search)
  try:
    line = conversions.ToPython(interp=interp)(next(values), typeexpr=typeexpr)
    print(line, flush=True)
    with interp._state_lock:
      interp._stream_outputs = getattr(interp, '_stream_outputs', 0) + 1
  finally:
    values.close()


def stream(interp, action):
  '''The output events of an IO goal, with its final value as the result.'''
  session = interp._session
  args = _arguments(interp, (action,), {})
  variables = [v for v in walk_forms(args, construction=True) if isinstance(v, Var)]
  goal = goals.make_goal(interp, args)
  typeexpr = expressions.result_type(interp, goal.expr)
  if isinstance(typeexpr, fc.TVar):
    goal = goals.make_goal(interp, args, exprtype='IO a')
    typeexpr = expressions.result_type(interp, goal.expr)
  if not isinstance(typeexpr, fc.TCons) or typeexpr.name != IO:
    raise CurryTypeError('curry.stream needs an IO action; use curry.eval for a pure goal')
  # Normalize the action on behalf of a monadic function. This applies the
  # ordinary I/O choice rule at the root too, and to the action's result.
  make = interp.backend.make_node
  return_io = make(interp._symbol('Prelude.returnIO'),
      partial_info=interp.backend.fundamental_symbols.PartApplic)
  goal._expr = make(interp._symbol('Prelude.$!!'), return_io, goal.expr)
  variables = _Variables(interp, variables)
  convert = conversions.ToPython(variable=variables, interp=interp)
  def run():
    if interp._session is not session:
      raise StaleError('the interpreter was reset before consuming the stream')
    interp.backend.before_evaluation(interp)
    expr, goal._expr = goal._expr, None
    rts = interp.backend.create_evaluation_rts(interp, expr)
    # Only the final result goes through make_value. Output events still
    # carry their printer and are converted using its type below.
    rts._string_results = conversions._may_contain_string(_under_io(typeexpr))
    del expr
    events = interp._evaluation_totals.track(rts, rts.generate_events())
    abandoned = False
    try:
      for output, value in _live_values(interp, session, events):
        variables.begin_value()
        if output:
          item, printer = value.successors
          yield convert(item, typeexpr=_yield_type(interp, printer))
        else:
          return convert.result(value, typeexpr)
    except GeneratorExit:
      abandoned = True
      raise
    finally:
      try:
        events.close()
      finally:
        if not abandoned:
          # Retained errors must not keep a live evaluation queue.
          rts.close()
          interp.backend.after_evaluation(interp)
        # Generator closure can run under a JIT lock. The native holder
        # disposes without waiting; backend polling resumes at ordinary use.
        events = rts = None
  return Stream(run())
