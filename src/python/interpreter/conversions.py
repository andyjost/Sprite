'''
Functions for working with Curry expresions.  Handles conversions between Curry
and Python.
'''

from .. import backends, exceptions, inspect
from ..toolchain.flat2icurry import flatcurry as fc
import numbers
from collections.abc import Mapping
from contextvars import ContextVar
from functools import cached_property

__all__ = ['currytype', 'topython', 'unbox']

LIST = ('Prelude', '[]')
CHAR = ('Prelude', 'Char')
_conversion = ContextVar('python_value_conversion', default=None)


class _FreeVars(Mapping):
  """Shared metadata edges; flatten only the map a caller actually reads."""
  def __init__(self, parts):
    self.parts = tuple(parts)
    self.flat = None

  def _leaves(self, reverse=False):
    seen, stack = set(), [self]
    while stack:
      part = stack.pop()
      if id(part) in seen:
        continue
      seen.add(id(part))
      if isinstance(part, _FreeVars):
        stack.extend(part.parts if reverse else reversed(part.parts))
      else:
        yield part

  def _materialize(self):
    if self.flat is None:
      # First occurrence fixes insertion order; last occurrence fixes value,
      # just as successive dict.update calls did. Each pass visits a shared
      # metadata node once, even when different variables have the same name.
      result = {}
      for leaf in self._leaves():
        result.update(leaf)
      last = {}
      for leaf in self._leaves(reverse=True):
        for name, value in leaf.items():
          last.setdefault(name, value)
      result.update(last)
      self.flat = result
    return self.flat

  def __iter__(self):
    return iter(self._materialize())

  def __len__(self):
    return len(self._materialize())

  def __getitem__(self, name):
    return self._materialize()[name]


class _TypeKeys:
  """Intern type structure once; result memo keys contain only small integers."""
  def __init__(self):
    self.seen = {}
    self.structures = {}

  def __call__(self, value):
    # Retain the type objects: an instantiated field type can otherwise die
    # between fallback calls and a different type can reuse its identity.
    seen, structures = self.seen, self.structures
    found = seen.get(id(value))
    if found is not None:
      return found[1]
    stack = [(value, False)]
    while stack:
      item, finish = stack.pop()
      identity = id(item)
      if identity in seen:
        continue
      if isinstance(item, fc.Term):
        tag, children = item._name_, item._args_
      elif isinstance(item, (list, tuple)):
        tag, children = type(item), item
      else:
        key = type(item), item
        seen[identity] = item, structures.setdefault(key, len(structures))
        continue
      if not finish:
        stack.append((item, True))
        stack.extend((child, False) for child in reversed(children))
      else:
        key = tag, tuple(seen[id(child)][1] for child in children)
        seen[identity] = item, structures.setdefault(key, len(structures))
    return seen[id(value)][1]


class _Memo(dict):
  def __init__(self, texts=None):
    super().__init__()
    self.texts = texts
    self.type_keys = _TypeKeys()
    self.arguments = {}
    self.sources = {}
    self.metadata = {}
    self.dependencies = {}


def _check_value_source(value, state):
  """Discover dependencies once; recheck their owners for each source memo."""
  from ..objects.terms import Data, check_term
  from ..utility.procfork import check
  check()
  memo = state[0].dependencies
  dependencies = memo.get(id(value))
  if dependencies is None:
    found, seen = {}, set()
    stack = [value]
    while stack:
      item = stack.pop()
      if id(item) in seen:
        continue
      seen.add(id(item))
      if isinstance(item, Data):
        # Only conversion-owned immutable results reach this walk. Their
        # forms contain their constructor and the same children as these
        # value arguments; literal wrappers add no dependencies. Keep the
        # first term for each owner/session, preserving stale diagnostics.
        symbol = getattr(item, '.symbol')
        key = id(item._interp), id(item._session), id(symbol._module)
        found.setdefault(key, item)
        stack.extend(reversed(item._value_args))
      elif isinstance(item, tuple):
        stack.extend(reversed(item))
    dependencies = memo[id(value)] = tuple(found.values())
  modules = set()
  for item in dependencies:
    check_term(item, modules)


def _value_source(interp, value, memo):
  """Rebuild source forms, sharing snapshots within one converted result."""
  from ..objects.terms import Term, ValueList, _ScalarValues, _convert
  state = _conversion.get()
  root = [None]
  stack = [(value, root, 0, False)]
  while stack:
    value, target, index, finish = stack.pop()
    if finish:
      if isinstance(value, tuple):
        target[index] = tuple(target[index])
      # Conversion owns its containers until publication. Outside that
      # scope a caller can mutate a list between snapshots.
      if state is not None or all(
          isinstance(x, Term) or type(x) in (bool, int, float, str)
          or id(x) in memo
          for x in value):
        memo[id(value)] = value, target[index]
    elif id(value) in memo:
      target[index] = memo[id(value)][1]
    elif isinstance(value, (tuple, list)):
      scalars = _ScalarValues.of(value)
      if scalars is not None:
        target[index] = scalars
        if state is not None:
          memo[id(value)] = value, scalars
        continue
      if isinstance(value, tuple) and (len(value) == 1 or len(value) > 15):
        # Keep the source converter's exact validation and error.
        target[index] = _convert(interp, value)
        continue
      children = ValueList([None] * len(value))
      target[index] = children
      if state is not None or isinstance(value, tuple):
        stack.append((value, target, index, True))
      stack.extend((value[i], children, i, False)
          for i in reversed(range(len(value))))
    elif isinstance(value, Term) and state is not None and id(value) in state[1]:
      _check_value_source(value, state)
      # Only this source memo can reuse a successful owner check.
      memo[id(value)] = value, value
      target[index] = value
    else:
      target[index] = _convert(interp, value, memo if state is not None else None)
  return root[0]


def _value_metadata(args, sources, retained):
  """Keep ordered edges, including repeated edges to shared containers."""
  from ..objects.terms import Term
  root = []
  memo = {}
  stack = [(arg, root, False) for arg in reversed(args)]
  while stack:
    arg, parts, finish = stack.pop()
    if finish:
      arg.parts = tuple(parts)
    elif isinstance(arg, Term):
      parts.append(arg._free_vars)
    elif isinstance(arg, (list, tuple)):
      key = id(arg)
      found = memo.get(key)
      if found is None and key in retained:
        found = retained[key][1]
      if found is not None:
        parts.append(found)
        continue
      children = []
      # Finish after the children, retaining a node for every container.
      found = _FreeVars(())
      memo[key] = found
      # Pin retained inputs. For borrowed snapshots only retain containers
      # whose source form is also reusable.
      if sources is None or key in sources:
        retained[key] = arg, found
      parts.append(found)
      stack.append((found, children, True))
      stack.extend((child, children, False) for child in reversed(arg))
  return _FreeVars(root)


def _immutable(value, completed):
  # Exact builtins cannot carry attributes. Char is a str subclass with
  # user-writable state, so neither it nor a container holding it is safe.
  if type(value) in (bool, int, float, str):
    return True
  from ..objects.terms import Data
  if isinstance(value, tuple):
    children = value
  elif isinstance(value, Data):
    from ..backends.cxx import curryrtbindings as curryrt
    if curryrt.is_io_ref(value._node.info):
      return False
    children = value._value_args
  else:
    return False
  return all(type(x) in (bool, int, float, str) or id(x) in completed
      for x in children)


def currytype(interp, ty):
  '''
  Gets the Curry type corresponding to a Python type.  For instance, for the
  Python ``bool`` type, this returns the type object for ``Prelude.Bool``.
  '''
  if issubclass(ty, bool):
    return interp._type('Prelude.Bool')
  elif issubclass(ty, str):
    return interp._type('Prelude.Char')
  elif issubclass(ty, numbers.Integral):
    return interp._type('Prelude.Int')
  elif issubclass(ty, numbers.Real):
    return interp._type('Prelude.Float')
  elif issubclass(ty, list):
    return interp._type('Prelude.[]')
  # raise TypeError('cannot convert %r to a Curry type' % ty.__name__)

def unbox(arg):
  '''Unbox a built-in primitive or IO type.'''
  assert isinstance(arg, backends.Node)
  assert inspect.isa_primitive(arg) or inspect.isa_io(arg)
  return arg.successor(0)

def _element_type(typeexpr):
  '''The element type of a list type, or None for an unknown type.'''
  if isinstance(typeexpr, fc.TCons) and typeexpr.name == LIST and typeexpr.args:
    return typeexpr.args[0]
  return None

def _component_types(typeexpr, n):
  '''The component types of a tuple type, or ``n`` unknown types.'''
  if isinstance(typeexpr, fc.TCons) and len(typeexpr.args) == n:
    return typeexpr.args
  return [None] * n

def _is_char(typeexpr):
  return isinstance(typeexpr, fc.TCons) and typeexpr.name == CHAR

def _is_known(typeexpr):
  '''Whether a type is a constructor type; a variable decides nothing.'''
  return isinstance(typeexpr, (fc.TCons, fc.FuncType))

def _native_list_type(typeexpr):
  elem = _element_type(typeexpr)
  return elem, 2 if _is_char(elem) else 0 if _is_known(elem) else 1

_SCALARS = {fc.prelude(name) for name in ('Int', 'Float', 'Char', 'Bool', '()')}

def _may_contain_string(ty):
  # Keep primitive results and flat numeric containers on the plain path.
  # Only inspect immediate components, never walk a shared type here.
  if not isinstance(ty, fc.TCons):
    return True
  if ty.name in _SCALARS:
    return False
  if ty.name == LIST:
    elem = _element_type(ty)
    return not isinstance(elem, fc.TCons) or elem.name == CHAR or elem.name not in _SCALARS
  if ty.name[0] == 'Prelude' and inspect.isa_tuple_name(ty.name[1]):
    return any(not isinstance(t, fc.TCons) or t.name not in _SCALARS for t in ty.args)
  return True

def _expression_symbols(interp):
  if interp is None:
    return {}
  while True:
    with interp._state_lock:
      table = getattr(interp, '_conversion_symbols', None)
      if table is not None:
        return table
      modules = tuple(interp._expression_modules)
      session = interp._session
    # Reading an info table may wait for the heap. Do it outside the lock.
    table = {id(symbol.info): symbol
        for module in modules
        for symbol in getattr(module, '.symbols').values()}
    with interp._state_lock:
      if session is interp._session and modules == tuple(interp._expression_modules):
        if interp._conversion_symbols is None:
          interp._conversion_symbols = table
        return interp._conversion_symbols

class ToPython(object):
  def __init__(self, convert_freevars=True, variable=None, interp=None, native=True):
    self.convert_freevars = convert_freevars
    self.variable = variable
    self.interp = interp
    self.native = native
    # Private, constant-cost route counters: native entries and Python calls.
    self._routes = [0, 0]

  @cached_property
  def expression_symbols(self):
    # Scalars and native containers never resolve a constructor. In particular,
    # parsing another scalar must not index all earlier expression modules.
    return _expression_symbols(self.interp)

  def _symbol(self, info):
    from ..typecheck.builder import symbol_map
    return self.expression_symbols.get(id(info)) or symbol_map(self.interp).get(id(info))

  def result(self, value, typeexpr):
    '''Consume one converted pull. Only the binding supplies this envelope.'''
    if type(value) is str:
      return value
    if type(value) is tuple:
      node, texts = value
      return self(node, typeexpr=typeexpr, _texts=texts)
    return self(value, typeexpr=typeexpr)

  def __call__(self, value, convert_strings=True, typeexpr=None, _texts=None):
    '''Convert one value.'''
    value = getattr(value, 'target', value)
    # One result (including its bindings) owns one memo. Nested conversions
    # get a separate context; native fallback shares this call's Python memo.
    token = _conversion.set(None if _texts is None else (_Memo(_texts), {}, {}))
    try:
      if self.native and isinstance(value, backends.Node):
        from ..backends.cxx import curryrtbindings as curryrt
        from ..objects.terms import Char
        self._routes[0] += 1
        return curryrt.convert_value(value, self._python, Char,
            _native_list_type, _component_types, convert_strings, typeexpr, _TypeKeys, _texts)
      return self._python(value, convert_strings, typeexpr)
    finally:
      _conversion.reset(token)

  def _python(self, value, convert_strings=True, typeexpr=None):
    '''The reference conversion, also used for unsupported native subterms.'''
    self._routes[1] += 1
    state = _conversion.get()
    if state is None:
      state = (_Memo(), {}, {})
      _conversion.set(state)
    memo, immutable, pins = state
    from ..common import T_FWD
    from ..objects.terms import Data, _write_term
    def frame(node, ty):
      node = getattr(node, 'target', node)
      key = None
      if isinstance(node, backends.Node):
        if self.variable is not None and node.info.tag == T_FWD:
          from ..typecheck.builder import _follow
          node = _follow(node)
        # A rooted parent keeps descendants alive, but MPS can still move
        # them. Retain each keyed node's own RootHolder until conversion
        # ends, including scalar/tuple sources no returned Data holds.
        identity = node.id()
        pins[identity] = node
        # A scalar's conversion does not depend on its enclosing type.
        # Keep its identity, without interning an unused field type.
        key = identity, None if node.info.is_primitive else memo.type_keys(ty)
      return key, self._steps(node, convert_strings, ty)
    first = frame(value, typeexpr)
    if first[0] in memo:
      return memo[first[0]]
    stack = [first]
    result, ready = None, False
    while stack:
      try:
        steps = stack[-1][1]
        child, childtype = steps.send(result) if ready else next(steps)
      except StopIteration as done:
        result, ready = done.value, True
        key, _ = stack.pop()
        safe = _immutable(result, immutable)
        if isinstance(result, Data):
          _write_term(result, '_value_immutable', safe)
        if safe:
          immutable[id(result)] = result
        if key is not None:
          memo[key] = result
      else:
        childframe = frame(child, childtype)
        if childframe[0] in memo:
          result, ready = memo[childframe[0]], True
        else:
          stack.append(childframe)
          ready = False
    return result

  def _steps(self, value, convert_strings=True, typeexpr=None):
    from ..objects.terms import _write_term
    value = getattr(value, 'target', value)
    # Native conversion stops at a user constructor. Its scalar fields need
    # neither the general expression inspections nor variable handling.
    if isinstance(value, backends.Node) and value.info.is_primitive:
      from ..objects.terms import Char
      return Char(value.successor(0)) if value.info.is_char else value.successor(0)
    if self.variable is not None:
      from ..typecheck.builder import _follow
      value = _follow(value)
      if inspect.isa_freevar(value):
        return self.variable(value)
    if inspect.isa_io(value):
      if isinstance(typeexpr, fc.TCons) and typeexpr.name == fc.prelude('IO') and typeexpr.args:
        typeexpr = typeexpr.args[0]
      return (yield unbox(value), typeexpr)
    if inspect.isa_boxed_primitive(value):
      from ..objects.terms import Char
      return Char(unbox(value)) if inspect.isa_boxed_char(value) else unbox(value)
    elif inspect.isa_bool(value):
      return inspect.isa_true(value)
    elif inspect.isa_list(value):
      elemtype = _element_type(typeexpr)
      elems, cells, tail = [], [], value
      from ..typecheck.builder import _follow
      from ..objects.terms import Data
      memo, _, pins = _conversion.get()
      if memo.texts is not None and (_is_char(elemtype) or not _is_known(elemtype)):
        saved = memo.texts.get(value.id())
        if saved is not None:
          return saved[1]
      # frame() already interned this root type for the conversion memo.
      typekey = memo.type_keys.seen[id(typeexpr)][1]
      shared_tail = None
      while inspect.isa_cons(tail):
        identity = tail.id()
        cached = memo.get((identity, typekey))
        if isinstance(cached, Data):
          shared_tail = cached
          break
        cells.append(tail)
        elems.append(_follow(tail.successor(0)))
        tail = _follow(tail.successor(1))
      if shared_tail is not None or not inspect.isa_nil(tail):
        if self.interp is None:
          raise exceptions.NotConstructorError(tail)
        result = shared_tail if shared_tail is not None else (yield tail, typeexpr)
        for cell, elem in zip(reversed(cells), reversed(elems)):
          converted = yield elem, elemtype
          result = self._value(cell, [converted, result], typeexpr)
          _write_term(result, '_value_immutable', False)
          identity = cell.id()
          pins[identity] = cell
          memo[identity, typekey] = result
        return result
      l = []
      for elem in elems:
        l.append((yield elem, elemtype))
      if convert_strings:
        # The static type decides when it is known: [Char] is a string,
        # also when it is empty.  Without a type, a list of characters is a
        # string, as it was before the types; a list of strings stays a
        # list.
        if _is_char(elemtype) and all(isinstance(x, str) for x in l):
          return ''.join(l)
        if not _is_known(elemtype) and l \
            and all(inspect.isa_boxed_char(elem) for elem in elems):
          return ''.join(l)
      return l
    elif inspect.isa_tuple(value) or inspect.info_of(value) is not None and inspect.isa_tuple_name(value.info.name):
      comps = _component_types(typeexpr, len(value.successors))
      items = []
      for x, t in zip(value.successors, comps):
        items.append((yield x, t))
      return tuple(items)
    else:
      if self.interp is None or not isinstance(value, backends.Node):
        return value
      if self.variable is not None and value.info is self.interp.backend.fundamental_symbols.PythonFree:
        # Recover a captured Var before symbol lookup presents the marker
        # as Prelude.unknown. Unowned markers keep that representation.
        var = self.variable(value)
        if var is not None:
          return var
      from ..typecheck.builder import _partial_parts
      head, stored = _partial_parts(value) if value.info.is_partial else (value.info, value.successors)
      from ..backends.cxx import curryrtbindings as curryrt
      if curryrt.is_handle(head):
        # These resources are external data with no public constructor symbol.
        module, name = ('Network.Socket', 'Socket') if curryrt.is_socket(head) else ('System.IO', 'Handle')
        from ..objects.terms import Term
        result = object.__new__(Term)
        _write_term(result, '_interp', self.interp)
        _write_term(result, '_session', self.interp._session)
        _write_term(result, '_node', value)
        _write_term(result, '_form', value)
        _write_term(result, '.symbol', None)
        _write_term(result, '_args', ())
        _write_term(result, '_free_vars', {})
        _write_term(result, '_text', '<' + name + '>')
        _write_term(result, '_typeexpr', fc.TCons((module, name), []))
        _write_term(result, '_annotation', result._typeexpr)
        _write_term(result, '_signature', name)
        _write_term(result, '_defaulted', name)
        return result
      symbol = self._symbol(head)
      if symbol is None:
        return value
      if symbol.fullname == 'Control.SetFunctions.Values':
        from ..objects.terms import Values
        inner = typeexpr.args[0] if isinstance(typeexpr, fc.TCons) and typeexpr.args else None
        items = []
        for x in _listiter(value.successor(0)):
          items.append((yield x, inner))
        result = self._value(value, [items], typeexpr, Values, symbol)
        _write_term(result, '_items', tuple(items))
        return result
      from ..backends.cxx import curryrtbindings as curryrt
      if curryrt.is_io_ref(head):
        result = self._value(value, [], typeexpr, symbol=symbol)
        _write_term(result, '_text', '<IORef>')
        return result
      scheme = symbol._get_scheme()
      # Function dictionaries are implementation arguments, absent from
      # the value's source application.
      from ..common import T_FUNC
      skip = scheme.ndicts if scheme is not None and head.tag == T_FUNC else 0
      stored = list(stored)[skip:]
      if head.tag == T_FUNC:
        stored = [x for x in stored if isinstance(x, backends.Node) and not _is_dictionary(x)]
      memo = _conversion.get()[0]
      key = id(scheme), memo.type_keys(typeexpr), len(stored), value.info.is_partial
      cached = memo.arguments.get(key)
      if cached is None:
        types = _argument_types(
            scheme, typeexpr, len(stored), value.info.is_partial)
        # Retain the scheme as well as the instantiated types: an id in
        # this per-conversion cache must not be reused by another scheme.
        memo.arguments[key] = scheme, types
      else:
        _, types = cached
      args = []
      for x, t in zip(stored, types):
        args.append((yield x, t))
      from ..objects.terms import Data, Function
      cls = Function if value.info.is_partial or head.tag == T_FUNC else Data
      return self._value(value, args, typeexpr, cls, symbol)

  def _value(self, node, args, typeexpr, cls=None, symbol=None):
    from ..objects.terms import Data, Symbol, Term, unqualify, _write_term
    from ..typecheck import builder
    if symbol is None:
      symbol = self._symbol(node.info)
    metadata = getattr(symbol.module, '.info')
    sym = metadata._symbols.get(symbol.name)
    if sym is None or sym._info is not symbol:
      sym = metadata._symbols[symbol.name] = Symbol(symbol, symbol.module)
    if cls is Data or cls is None:
      cls = metadata._classes.get(symbol.name, Data)
    result = object.__new__(Data if cls is None else cls)
    _write_term(result, '_interp', self.interp)
    _write_term(result, '_session', self.interp._session)
    _write_term(result, '_node', node)
    _write_term(result, '.symbol', sym)
    _write_term(result, '_value_args', tuple(args))
    # Child terms were just converted in this session. Reuse their metadata
    # without walking their whole subtrees at each enclosing constructor.
    memo = _conversion.get()[0]
    _write_term(result, '_args', tuple(a if isinstance(a, Term) else
        _value_source(self.interp, a, memo.sources) for a in args))
    _write_term(result, '_form', [symbol, *result._args])
    _write_term(result, '_free_vars', _field_variables(args, memo.metadata))
    interp = self.interp
    signature = (lambda: unqualify(builder.typeof(interp, node))) if typeexpr is None \
        else (lambda ty=typeexpr: unqualify(builder.show_type(ty)))
    _write_term(result, '_signature', signature)
    if typeexpr is None:
      b = builder.TypedBuilder(self.interp)
      problem = builder.TypedProblem(b, builder.Raw(node, walk=True))
      typeexpr = problem.typeexpr
    _write_term(result, '_typeexpr', typeexpr)
    _write_term(result, '_defaulted', signature)
    _write_term(result, '_annotation', typeexpr)
    return result


def _field_variables(args, memo):
  '''All containers in these unpublished fields belong to this conversion.'''
  return _value_metadata(args, None, memo)


def _is_dictionary(node):
  from ..typecheck.builder import _partial_parts, _follow
  node = _follow(node)
  if not isinstance(node, backends.Node):
    return False
  head = _partial_parts(node)[0] if node.info.is_partial else node.info
  return head is not None and head.name.startswith('_inst#')


def _argument_types(scheme, typeexpr, n, partial=False):
  '''Instantiate the constructor's fields from the enclosing value type.'''
  if scheme is None:
    return [None] * n
  params, result = [], scheme.typeexpr
  while isinstance(result, fc.FuncType) and (not partial or len(params) < n):
    params.append(result.domain)
    result = result.range
  mapping = {}
  stack, seen = [(result, typeexpr)], set()
  while stack:
    pattern, actual = stack.pop()
    key = id(pattern), id(actual)
    if key in seen:
      continue
    seen.add(key)
    if isinstance(pattern, fc.TVar) and actual is not None:
      mapping.setdefault(pattern.index, actual)
    elif isinstance(pattern, fc.TCons) and isinstance(actual, fc.TCons) and pattern.name == actual.name:
      stack.extend(reversed(list(zip(pattern.args, actual.args))))
    elif isinstance(pattern, fc.FuncType) and isinstance(actual, fc.FuncType):
      stack.append((pattern.range, actual.range))
      stack.append((pattern.domain, actual.domain))
  from ..typecheck.defaulting import substitute
  return [substitute(p, mapping) for p in params[:n]] + [None] * max(0, n - len(params))


_topython_converter_ = ToPython(convert_freevars=False)

def topython(interp, value, convert_strings=True, exprtype=None):
  '''
  Converts a Curry value to Python by substituting built-in types.

  Built-in values convert recursively to Python data. User constructors,
  functions and set-function results become Data, Function and Values.

  Args:
    value:
        The Curry value to convert.
    convert_strings:
        If True, then lists of characters are converted to Python strings.
    exprtype:
        The static type of the value, in Curry syntax or as a FlatCurry
        type, or None.  The type is threaded through the lists and the
        tuples: an empty list under ``[Char]`` converts to ``''``, while a
        list under a type variable or without a type converts to a string
        when it holds characters.  ``curry.eval`` passes the type of the
        goal it built.

  Raises:
    NotConstructorError:
      Non-ground data was encountered along a list spine.

  Returns:
    The value converted to Python.
  '''
  if isinstance(exprtype, str):
    from ..typecheck import exprtype as exprtype_mod
    exprtype, _ = exprtype_mod.parse_type(interp, exprtype)
  return ToPython(convert_freevars=False, interp=interp)(value, convert_strings, exprtype)

def _topython(value, convert_strings=True, typeexpr=None):
  '''Internal version of ``topython`` that takes no interpreter.'''
  # This conversion probably ought to depend on the interpreter.  The flags
  # could control how this conversion is performed.  For forward compatibility,
  # it is probably best to require an interpreter even if currently unused.
  value = getattr(value, 'target', value) # handle Variable
  return _topython_converter_(value, convert_strings, typeexpr)

def _listiter(arg):
  '''Iterate through a Curry list.'''
  while inspect.isa_cons(arg):
    yield arg.successor(0)
    arg = arg.successor(1)
  if not inspect.isa_nil(arg):
    raise exceptions.NotConstructorError(arg)
