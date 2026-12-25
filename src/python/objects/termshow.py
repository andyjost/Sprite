'''Print the source forms of terms without the runtime dictionaries.'''

from collections.abc import Iterator
from contextvars import ContextVar

_CONTEXT = ContextVar('term_print_context', default=None)
from ..toolchain.flat2icurry import flatcurry as fc
from ..typecheck.serialize import curry_literal
from ..show import show_float
from . import CurryNodeInfo

ATOM, APP, NEG = 'atom', 'app', 'neg'

class Context:
  '''The names of variables and shared terms in one text.'''
  def __init__(self):
    self.variables = {}
    self.used = set()
    self.next_variable = 0
    self.lets = {}
    self.defining = set()
    self.arities = {}


def _walk(root):
  from ..expressions import typed
  from .terms import Term, Var, Reference, LetForm, _ScalarValues
  seen, containers, stack = set(), {}, [root]
  while stack:
    value = stack.pop()
    yield value
    if isinstance(value, (Var, Reference)):
      continue
    if isinstance(value, Term):
      if id(value) in seen:
        continue
      seen.add(id(value))
      if hasattr(value, '_text'):
        stack.extend(reversed(list(value._free_vars.values())))
      else:
        stack.append(value._form)
    elif isinstance(value, (LetForm, list, tuple, typed)):
      # The first occurrence discovers names. A second must still mark
      # contained computations shared, but higher multiplicities add nothing.
      key = id(value)
      visits = containers.get(key, 0)
      if visits == 2 or isinstance(value, _ScalarValues):
        continue
      containers[key] = visits + 1
      if isinstance(value, LetForm):
        stack.extend(reversed([*value.bindings.values(), value.body]))
      elif isinstance(value, typed):
        stack.append(value.value)
      else:
        stack.extend(reversed(value))


def _is_reducible(value):
  from .terms import Term, ValueList
  from ..common import T_CTOR
  if not isinstance(value, Term):
    return False
  if hasattr(value, '_text'):
    return True
  if getattr(value, '.symbol') is not None:
    return getattr(value, '.symbol').kind == 'function'
  form = value._form
  # Applications of function results have an apply head and no symbol.
  return (isinstance(form, list) and not isinstance(form, ValueList)
      and bool(form) and isinstance(form[0], CurryNodeInfo)
      and form[0].info.tag < T_CTOR)


def _shared_reducible(root):
  from .terms import Term
  counts, order = {}, []
  for value in _walk(root):
    if isinstance(value, Term):
      key = id(value)
      if key not in counts:
        order.append(value)
      counts[key] = counts.get(key, 0) + 1
  return [value for value in order
      if counts[id(value)] > 1 and _is_reducible(value)]


def _used_names(root):
  from .terms import Var, Reference, LetForm
  names = set()
  for value in _walk(root):
    if isinstance(value, (Var, Reference)) and value.name is not None:
      names.add(value.name)
    elif isinstance(value, LetForm):
      names.update(value.bindings)
  return names


def argument(piece):
  text, kind = piece
  return text if kind == ATOM else ('(', text, ')')

def operand(piece, side, fixity):
  text, kind = piece
  if kind in (ATOM, APP):
    return text
  if kind == NEG:
    return '(', text, ')'
  assoc, prec = fixity
  child_assoc, child_prec = kind
  if child_prec > prec:
    return text
  if child_prec == prec and (
      side == 'L' and assoc == child_assoc == 'infixl'
      or side == 'R' and assoc == child_assoc == 'infixr'
    ):
    return text
  return '(', text, ')'


def _join(separator, pieces):
  fragments = []
  for piece in pieces:
    if fragments:
      fragments.append(separator)
    fragments.append(piece)
  return tuple(fragments)


def _fragments(text):
  # Tuple branches keep child text by reference until the final join. Visit
  # occurrences, not distinct nodes: a shared fragment prints at each use.
  pending = [text]
  while pending:
    piece = pending.pop()
    if isinstance(piece, str):
      yield piece
    else:
      pending.extend(reversed(piece))

def application(info, args, pieces=None):
  from .terms import Symbol
  sym = Symbol(info, info.module)
  name = sym.name
  if name.startswith('_impl#'):
    name = name.split('#')[1]
  pieces = [format_(arg) for arg in args] if pieces is None else pieces
  if name == '()' or name.startswith('(') and name.endswith(')') and set(name[1:-1]) == {','}:
    if len(pieces) == sym.arity:
      return ('(', _join(',', (p[0] for p in pieces)), ')'), ATOM
  arity = sym.arity
  scheme = info._get_scheme()
  if scheme is not None:
    context = _CONTEXT.get()
    cache = context.arities if context is not None else {}
    t, arrows = scheme.typeexpr, 0
    path = []
    # Distinct schemes can share a range chain. Retain each type node and
    # its suffix count for this print, including intermediate entry points.
    while isinstance(t, fc.FuncType):
      cached = cache.get(id(t))
      if cached is not None:
        arrows = cached[1]
        break
      path.append(t)
      t = t.range
    for node in reversed(path):
      arrows += 1
      cache[id(node)] = node, arrows
    arity = max(arity, arrows)
  direct, extra = pieces[:arity], pieces[arity:]
  operator = name and not (name[0].isalnum() or name[0] == '_' or name[0] in '([')
  head = '(%s)' % name if operator else name
  if operator and len(direct) == 2:
    assoc, prec = (sym.fixity or 'infixl 9').split()
    fixity = assoc, int(prec)
    piece = ((operand(direct[0], 'L', fixity), ' ', name, ' ',
        operand(direct[1], 'R', fixity)), fixity)
  elif direct:
    piece = _join(' ', [head, *(argument(p) for p in direct)]), APP
  else:
    piece = head, ATOM
  for arg in extra:
    piece = ('apply ', argument(piece), ' ', argument(arg)), APP
  return piece

def format_(value):
  # A converted value can be deeper than the Python call stack.
  stack = [_format(value)]
  result, ready = None, False
  while stack:
    try:
      child = stack[-1].send(result) if ready else next(stack[-1])
    except StopIteration as done:
      result, ready = done.value, True
      stack.pop()
    else:
      stack.append(_format(child))
      ready = False
  return result


def _format(value):
  from ..expressions import typed
  from .terms import Term, Data, ValueList, Var, Reference, LetForm, Char, Values, IteratorSource
  ctx = _CONTEXT.get()
  if isinstance(value, Term):
    name = ctx.lets.get(id(value))
    if name is not None and id(value) not in ctx.defining:
      return name, ATOM
  if isinstance(value, Var):
    names = ctx.variables
    if value.name is not None:
      return value.name, ATOM
    if id(value) not in names:
      while '_' + alpha(ctx.next_variable) in ctx.used:
        ctx.next_variable += 1
      names[id(value)] = '_' + alpha(ctx.next_variable)
      ctx.used.add(names[id(value)])
      ctx.next_variable += 1
    return names[id(value)], ATOM
  if isinstance(value, Reference):
    return value.name, ATOM
  if isinstance(value, LetForm):
    bindings = []
    for name, v in value.bindings.items():
      bindings.append((name, ' = ', (yield v)[0]))
    return ('let ', _join('; ', bindings), ' in ', (yield value.body)[0]), APP
  if isinstance(value, Values):
    pieces = []
    for v in value:
      pieces.append((yield v)[0])
    return ('Values [', _join(',', pieces), ']'), APP
  if isinstance(value, Term):
    if hasattr(value, '_text'):
      return value._text, APP
    if isinstance(value, Data) and getattr(value, '.symbol').name == ':':
      # A converted open list uses PAKCS's value syntax. Cons is built in;
      # its fixity need not be declared in the Prelude interface.
      fixity = 'infixr', 5
      head = yield value.args[0]
      tail = yield value.args[1]
      return (operand(head, 'L', fixity), ':', operand(tail, 'R', fixity)), fixity
    return (yield value._form)
  if isinstance(value, typed):
    if isinstance(value.value, str):
      return curry_literal(value.value, as_char=value.exprtype == 'Char'), ATOM
    return (yield value.value)
  if isinstance(value, CurryNodeInfo):
    return application(value, ())
  if isinstance(value, list) and not isinstance(value, ValueList) and value \
      and isinstance(value[0], CurryNodeInfo):
    pieces = []
    for v in value[1:]:
      pieces.append((yield v))
    return application(value[0], value[1:], pieces)
  if isinstance(value, list):
    pieces = []
    for v in value:
      pieces.append((yield v)[0])
    return ('[', _join(',', pieces), ']'), ATOM
  if isinstance(value, tuple):
    pieces = []
    for v in value:
      pieces.append((yield v)[0])
    return ('(', _join(',', pieces), ')'), ATOM
  if isinstance(value, float):
    text = show_float(value)
    return text, NEG if value < 0 else ATOM
  if isinstance(value, (bool, int, str)):
    text = curry_literal(value, as_char=isinstance(value, Char))
    if isinstance(value, int) and value < 0:
      return text[1:-1] if text.startswith('(') else text, NEG
    return text, ATOM
  if isinstance(value, (Iterator, IteratorSource)):
    return '<iterator>', ATOM
  return str(value), APP

def show(term, context=None):
  ctx = context if context is not None else Context()
  if context is not None:
    ctx.used.update(_used_names(term))
    lets, defining = ctx.lets, ctx.defining
    ctx.lets, ctx.defining = {}, set()
  arities, ctx.arities = ctx.arities, {}
  token = _CONTEXT.set(ctx)
  restored = False
  try:
    try:
      shared = _shared_reducible(term)
      if shared:
        used, i = _used_names(term), 1
        for value in shared:
          while 'x%d' % i in used:
            i += 1
          ctx.lets[id(value)] = 'x%d' % i
          i += 1
      text, kind = format_(term)
      if shared:
        declarations = []
        for value in shared:
          ctx.defining.add(id(value))
          declarations.append((ctx.lets[id(value)], ' = ', format_(value)[0]))
          ctx.defining.remove(id(value))
        text = 'let ', _join('; ', declarations), ' in ', text
      elif kind == NEG:
        text = '(', text, ')'
      return ''.join(_fragments(text))
    finally:
      _CONTEXT.reset(token)
      ctx.arities = arities
      if context is not None:
        ctx.lets, ctx.defining = lets, defining
      restored = True
  finally:
    # No cleanup object, lock or exception allocation on the normal path.
    if not restored:
      ctx.arities = arities
      try:
        _CONTEXT.reset(token)
      except RuntimeError: # This token was already reset.
        pass
      if context is not None:
        ctx.lets, ctx.defining = lets, defining


def alpha(n):
  chars = []
  while True:
    chars.append(chr(97 + n % 26))
    n = n // 26 - 1
    if n < 0:
      return ''.join(reversed(chars))
