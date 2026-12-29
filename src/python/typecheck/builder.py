'''
The typed builder of ``expressions.expr`` (item Y7 of the typed boundary, epic
#48).

``expressions.expr`` describes its arguments as a tree of specs, types the tree
with the engine (:mod:`.engine`), defaults the class constraints, resolves
the dictionaries, and then builds the nodes through ``make_node`` of the
backend.  The conversion of the arguments, the typing and the
materialization each walk the tree with an explicit stack, so the depth of
a description is not bounded by the recursion limit.  Python values convert
by the expected type: an ``int`` under ``Float`` is a ``Float``, a ``str``
under ``[Char]`` is one string, a list converts in a loop under its element
type, and the items of an iterator convert when the list is demanded.  A
Curry node that fills a parameter is typed by a walk of its content, capped
at :data:`VALUE_WALK_CAP` nodes; a bare node alone passes through untouched.
The walk types a node without successors, such as ``[]``, at every position
it holds, because the runtime shares one such node between positions of
different types (:meth:`TypedProblem._walk`).

The result type of a node the builder returns is kept in a weak record
(:class:`TypeRecord`) keyed by the identity of the node, so ``curry.typeof``
answers for it and ``curry.eval`` hands the static type of a goal to the
converter.  :class:`Description` holds a tree of specs for the DSL and types
it only when a consumer asks for nodes.
'''
from ..objects import _raw_symbol
from ..utility.locking import Lock as _SpriteLock

import threading
from ..utility.locking import native_metadata


from .. import backends, exceptions, inspect
from ..common import T_FUNC
from ..objects import CurryNodeInfo
from ..objects import terms as surface
from ..objects.results import Results
from ..objects.handle import getHandle
from ..toolchain.flat2icurry import flatcurry as fc
from ..utility import strings
from . import engine, errors, terms
from .engine import (
    App, Free, Iter, Known, List, Lit, Problem, Spec, Tuple, Typed, describe
  )
from .instances import DATA_CLASS, Pred
from .sigtable import INST_PREFIX, Scheme, show_type
from .terms import Rigid, Var, tcons, whnf
import collections.abc, itertools, numbers, weakref

__all__ = [
    'Description', 'Group', 'Raw', 'Ref', 'TypeRecord', 'TypedBuilder'
  , 'TypedProblem', 'Unboxed', 'VALUE_WALK_CAP', 'Wrap', 'build'
  , 'build_description', 'record_of', 'recorded', 'result_type', 'symbol_map'
  , 'typeof'
  ]

# The number of nodes the walk that types a Curry value visits before it
# stops with ValueTooLargeError; expressions.typed(node, 'T') states the type
# instead.
VALUE_WALK_CAP = 100000

BOOL, INT, FLOAT, CHAR = (fc.prelude(n) for n in ('Bool', 'Int', 'Float', 'Char'))
LIST = fc.prelude('[]')
GENERATOR_NODE = '_biGenerator'

class CallPlan:
  '''A saturated, monomorphic call, owned by its loaded symbol.

  Only exact matches take this path. Anything needing inference, including
  an error, goes through TypedProblem with its original diagnostic context.
  The plan contains types, not an instantiated unifier or argument nodes.
  '''
  def __init__(self, scheme, params, result):
    self.params = tuple(params)
    self.result = result
    self.scheme = Scheme('<expr>', 'expression', (), (), result, 0, 0)
    self.doc = '%s :: %s' % (scheme.fullname, surface.unqualify(str(scheme)))

  @staticmethod
  def of(interp, symbol):
    if '_call_plan' not in symbol.__dict__:
      scheme = symbol._info._get_scheme()
      plan = None
      if scheme is not None and not scheme.typevars and not scheme.context:
        params, result = [], scheme.typeexpr
        for _ in range(scheme.source_arity):
          if not isinstance(result, fc.FuncType):
            break
          params.append(result.domain)
          result = result.range
        pending = [result, *params]
        fixed = True
        while pending:
          ty = pending.pop()
          if isinstance(ty, fc.TCons):
            pending.extend(ty.args)
          elif isinstance(ty, fc.FuncType):
            pending.extend((ty.domain, ty.range))
          else:
            fixed = False
            break
        if fixed and len(params) == scheme.source_arity:
          erased = scheme.is_constructor and isinstance(result, fc.TCons) and isinstance(
              interp.sigtable.type_decl('%s.%s' % result.name), fc.TypeNew)
          if not erased:
            plan = CallPlan(scheme, params, result)
      symbol._call_plan = plan
    return symbol._call_plan

  def build(self, interp, symbol, args):
    from ..expressions import typed
    if len(args) != len(self.params):
      return None
    converters = []
    shared_types = {}
    for arg, ty in zip(args, self.params):
      if isinstance(arg, surface._ScalarValues):
        if not isinstance(ty, fc.TCons) or ty.name != LIST or len(ty.args) != 1:
          return None
        elem = ty.args[0]
        if not isinstance(elem, fc.TCons) or elem.args:
          return None
        accepted = {INT: (int,), FLOAT: (int, float), BOOL: (bool,), CHAR: (surface.Char,)}
        if arg.kind not in accepted.get(elem.name, ()):
          return None
        previous = shared_types.setdefault(id(arg), elem.name)
        if previous != elem.name:
          return None
        converters.append((elem.name, arg.values))
        continue
      if isinstance(arg, surface.Term):
        scheme = getattr(arg, '_scheme', None)
        if (scheme is None or scheme.typevars or scheme.context
            or arg._has_refs or arg._held_vars or arg._iterator_sessions
            or isinstance(arg, surface.Function)
            or getattr(arg, '_typeexpr', None) != ty):
          return None
        converters.append((None, arg))
        continue
      if isinstance(arg, typed):
        expected = {float: 'Float', bool: 'Bool', str: 'Char', surface.Char: 'Char'}.get(type(arg.value))
        if arg.exprtype != expected:
          return None
        arg = arg.value
      if not isinstance(ty, fc.TCons) or ty.args:
        return None
      kind = ty.name
      if kind == INT and type(arg) is int:
        converters.append(('Int', arg))
      elif kind == FLOAT and type(arg) in (int, float):
        converters.append(('Float', arg))
      elif kind == BOOL and type(arg) is bool:
        converters.append(('True_' if arg else 'False_', None))
      elif kind == CHAR and isinstance(arg, str) and len(arg) == 1:
        converters.append(('Char', arg))
      else:
        return None
    make = interp.backend.make_node
    nodes = []
    memo = {}
    for original, (name, value) in zip(args, converters):
      key = id(value) if isinstance(name, str) else id(original), name
      if not isinstance(name, str) and key in memo:
        nodes.append(memo[key])
        continue
      if name is None:
        nodes.append(getattr(value, '_typed_node', value._node))
      elif isinstance(name, tuple):
        nodes.append(scalar_list_node(interp, value, name))
      else:
        info = _raw_symbol(interp._prelude, name)
        if name == 'Float':
          value = float(value)
        nodes.append(make(info) if value is None else make(info, value))
      if not isinstance(name, str):
        memo[key] = nodes[-1]
    return make(symbol._info, *nodes)

def scalar_list_node(interp, values, kind, target=None):
  '''Build already checked builtin scalars without per-element inference.'''
  from ..backends.cxx import curryrtbindings as native
  if kind == CHAR:
    try:
      text = values if isinstance(values, str) else ''.join(values)
      return native.Node.create_string(text, getattr(target, 'target', target))
    except UnicodeEncodeError:
      # Python Char permits isolated surrogates; the UTF-8 bulk route does not.
      pass
  make = interp.backend.make_node
  prelude = interp._prelude
  node = make(_raw_symbol(prelude, 'Nil'))
  cons = _raw_symbol(prelude, 'Cons').info
  create, arg = native.Node.create, native.Arg
  if kind == BOOL:
    false = make(_raw_symbol(prelude, 'False_'))
    true = make(_raw_symbol(prelude, 'True_'))
    for value in reversed(values):
      node = create(cons, [arg(true if value else false), arg(node)], None, False)
  else:
    info = _raw_symbol(prelude, 'Char' if kind == CHAR else
                       'Float' if kind == FLOAT else 'Int')
    table = info.info
    for value in reversed(values):
      if kind == CHAR:
        head = make(info, value)
      elif kind == FLOAT:
        head = create(table, [arg(float(value))], None, False)
      elif -2 ** 63 <= value < 2 ** 63:
        head = create(table, [arg(value)], None, False)
      else:
        # Keep the arbitrary-precision route of the ordinary node builder.
        head = make(info, value)
      node = create(cons, [arg(head), arg(node)], None, False)
  if target is not None:
    target = getattr(target, 'target', target)
    target.forward_to(node)
    return target
  return node

class Held(App):
  '''A typed term's scheme, with its graph shared until evaluation.'''
  __slots__ = ('term',)

  def __init__(self, term):
    App.__init__(self, term._scheme)
    self.term = term

class ScalarList(List):
  '''A homogeneous list whose literals can share one typing derivation.

  Keep all specs for the diagnostic printer. Only the representative is
  inferred and materialized separately; its solved type converts the rest.
  '''
  __slots__ = ('bulk',)

  def __init__(self, size):
    List.__init__(self, [])
    self.items = [None] * size
    self.bulk = False

  def representative(self):
    first = self.items[0] if self.items else None
    annotation = first.text if isinstance(first, Typed) else None
    lit = first.spec if isinstance(first, Typed) else first
    if not isinstance(lit, Lit) or type(lit.value) not in (int, float, bool, str):
      return None
    # Strings stay on the existing string path; only explicit Char is bulk.
    if type(lit.value) is str and annotation != 'Char':
      return None
    for item in self.items[1:]:
      if isinstance(item, Typed):
        if item.text != annotation:
          return None
        item = item.spec
      elif annotation is not None:
        return None
      if not isinstance(item, Lit) or type(item.value) is not type(lit.value):
        return None
    return lit

# The specs of the builder
# ========================
# The engine knows App, Lit, Free, Known, List, Tuple, Iter and Typed.  The
# builder adds the forms of expressions.expr that have no type of their own.
class Raw(Spec):
  '''
  A part the typed builder makes untyped.  With ``walk`` set, the payload is
  a Curry node typed by a walk of its content.  Otherwise the payload is
  built by the untyped builder: the ``fail`` marker, a list headed by an
  InfoTable, the application of a class dictionary (an ``_inst#`` symbol),
  or a boxed literal over an unboxed value; its type is ``typeexpr`` when
  given, else a fresh variable.
  '''
  __slots__ = ('walk', 'typeexpr')

  def __init__(self, payload, walk=False, typeexpr=None):
    Spec.__init__(self, payload)
    self.walk = walk
    self.typeexpr = typeexpr

  def __repr__(self):
    return '<value>'

class Wrap(Spec):
  '''
  A node around one typed child.  The kinds: ``anchor`` (``extra`` is the
  variable of the anchor, shared with its references), ``fwd``, ``setgrd``
  (``extra`` is the set id), ``strict``, ``nonstrict`` and ``binding``
  (``extra`` is the pair, built untyped).
  '''
  __slots__ = ('kind', 'items', 'extra')

  def __init__(self, kind, extra=None):
    Spec.__init__(self)
    self.kind = kind
    self.items = [None]
    self.extra = extra

  def __repr__(self):
    return describe(self.items[0])

class Ref(Spec):
  '''A reference to an anchor; ``payload`` is the variable of the anchor.'''
  __slots__ = ()

  def __init__(self, var):
    Spec.__init__(self, var)

  def __repr__(self):
    return '<ref>'

class Unboxed(Spec):
  '''
  An :class:`unboxed <expressions.expressions.unboxed>` marker the problem
  refuses; ``payload`` is the Python value.  The payload of a primitive,
  ``[Int, unboxed(3)]``, is a :class:`Raw` part instead
  (:meth:`TypedBuilder._application`), so this spec stands alone, in a list
  or a tuple, or as an argument, where a node is expected (issue #107); or,
  with ``primitive`` set to ``'Int'``, ``'Char'`` or ``'Float'``, it is a
  payload that does not fit that primitive, such as ``[Int, unboxed(2.5)]``.
  A description prints the payload.
  '''
  __slots__ = ('primitive',)

  def __init__(self, payload, primitive=None):
    Spec.__init__(self, payload)
    self.primitive = primitive

  def __repr__(self):
    return repr(self.payload)

class Group(Spec):
  '''
  The anchors of the keyword arguments followed by the expression.  The
  type and the node of the group are those of the last item; the anchors
  are built first, so a reference to one of them finds its node.
  '''
  __slots__ = ('items',)

  def __init__(self):
    Spec.__init__(self)
    self.items = []

  def __repr__(self):
    return describe(self.items[-1])

def _app(symbol, nargs):
  app = App(symbol)
  app.args = [None] * nargs
  return app

def _list(n):
  spec = List([])
  spec.items = [None] * n
  return spec

def _tuple(n):
  spec = Tuple([])
  spec.items = [None] * n
  return spec

def _typed(text):
  spec = Typed(Lit(0), text)
  spec.spec = None
  return spec

def _children(spec):
  if isinstance(spec, ScalarList) and spec.bulk:
    return spec.items[:1]
  if isinstance(spec, App):
    return spec.args
  if isinstance(spec, (List, Tuple, Wrap, Group)):
    return spec.items
  if isinstance(spec, Typed):
    return [spec.spec]
  return ()

def _place(container, index, spec):
  if isinstance(container, list):
    container[index] = spec
  else:
    setattr(container, index, spec)

def _follow(node):
  while inspect.isa_fwd(node):
    node = node.successor(0)
  return node

def _partial_parts(node):
  '''
  The info table of the head of a partial application and the arguments it
  holds: the count, the head (``Node.partial_head``) and the arguments.
  '''
  successors = list(node.successors)
  head = getattr(node, 'partial_head', None)
  return head, successors[2:]

def _symbol_name(symbol):
  '''
  The name of a symbol from its ICurry object.  The info table of the
  backend holds the name too, but the C++ backend has a latent defect: after
  a reset that unloaded modules, the name of a Prelude symbol can be read
  through a dangling pointer (see tests/unit_typed_expr.py,
  TestForms.test_symbol_names).
  '''
  icur = symbol.icurry
  return symbol.name if icur is None else icur.name

# The symbol of an info table
# ===========================
def symbol_map(interp):
  '''
  A dict from the id of an info table to its symbol, over the loaded
  modules of an interpreter.  The map is built again when a module was
  loaded or released since the last call.
  '''
  modules = interp.modules.copy()
  names = tuple((name, id(module), getattr(module, '.version', None))
      for name, module in modules.items())
  cache = getattr(interp, '_info_symbols', None)
  if cache is None or cache[0] != names:
    # Capture each package edge and symbol once. Registry roots can overlap
    # (a package and its descendants are all registered), so recursive walks
    # both overflow deep namespaces and expand the same subtree repeatedly.
    table, children, symbols = {}, {}, {}
    seen = set()
    pending = list(reversed(modules.values()))
    while pending:
      module = pending.pop()
      identity = id(module)
      if identity in seen:
        continue
      seen.add(identity)
      handle = getHandle(module)
      if handle.is_package:
        children[identity] = tuple(handle.itervalues())
        pending.extend(reversed(children[identity]))
      else:
        entries = getattr(module, '.symbols', None)
        symbols[identity] = tuple((id(symbol.info), symbol)
            for symbol in entries.values()) if entries else ()
        for key, symbol in symbols[identity]:
          table.setdefault(key, symbol)
    # Preserve both parts of dict assignment order: first occurrence chooses
    # key order, last occurrence chooses the symbol for an aliased info table.
    # Reverse DFS finds those last occurrences without re-expanding subtrees.
    seen.clear()
    assigned = set()
    pending = list(modules.values())
    while pending:
      identity = id(pending.pop())
      if identity in seen:
        continue
      seen.add(identity)
      if identity in children:
        pending.extend(children[identity])
      else:
        for key, symbol in reversed(symbols[identity]):
          if key not in assigned:
            assigned.add(key)
            table[key] = symbol
    # A private Python marker retains unknown's type and Python display,
    # including when held unevaluated in a returned partial application.
    # This is metadata only: the node keeps its private descriptor, which
    # is never registered in a Curry module or emitted by the compiler.
    prelude = modules.get('Prelude')
    if prelude is not None:
      unknown = getattr(prelude, '.symbols').get('unknown')
      if unknown is not None:
        table[id(interp.backend.fundamental_symbols.PythonFree)] = unknown
    cache = interp._info_symbols = (names, table)
  return cache[1]

# The record of result types
# ==========================
class TypeRecord:
  '''
  The result types of the nodes ``expressions.expr`` returned: the undefaulted
  scheme and the defaulted type.  An entry is keyed by the identity of the
  node and held by a weak reference, so it goes when the node goes and is
  never lent to a node that took the same id later.
  '''
  def __init__(self):
    self._entries = {}
    self._pending_removals = []
    self._lock = _SpriteLock()

  def _purge(self):
    while self._pending_removals:
      key, ref = self._pending_removals.pop()
      entry = self._entries.get(key)
      if entry is not None and entry[0] is ref:
        del self._entries[key]

  def put(self, node, scheme, typeexpr):
    key = node.id()
    def forget(ref):
      self._pending_removals.append((key, ref))
    try:
      ref = weakref.ref(node, forget)
    except TypeError:
      return
    with self._lock:
      self._purge()
      self._entries[key] = (ref, scheme, typeexpr)

  def get(self, node):
    '''The pair of the scheme and the type of a recorded node, or None.'''
    key = node.id() # resolve native identity before taking the record lock
    with self._lock:
      self._purge()
      entry = self._entries.get(key)
    if entry is None or entry[0]() is not node:
      return None
    return entry[1], entry[2]

  def __len__(self):
    with self._lock:
      self._purge()
      return len(self._entries)

def record_of(interp):
  with interp._state_lock:
    record = getattr(interp, '_typed_results', None)
    if record is None:
      record = interp._typed_results = TypeRecord()
    return record

def recorded(interp, node):
  '''The recorded scheme and type of a node, or None.'''
  return record_of(interp).get(node)

def result_type(interp, node):
  '''The defaulted result type of a node ``expressions.expr`` built, or None.'''
  if not isinstance(node, backends.Node):
    return None
  entry = record_of(interp).get(node)
  return None if entry is None else entry[1]

# The builder
# ===========
class TypedBuilder:
  '''
  Builds one expression: converts the arguments of ``expressions.expr`` to specs
  (:meth:`specs`), types them (:class:`TypedProblem`) and makes the nodes
  (:meth:`materialize`).
  '''
  def __init__(self, interp, target=None, reuse_terms=False):
    from .. import expressions
    self.X = expressions
    self.interp = interp
    self.target = target
    self.prelude = interp._prelude
    self.fsyms = interp.backend.fundamental_symbols
    self._mknode = interp.backend.make_node
    self.counter = itertools.count(1)
    self.anchor_vars = {}  # name -> the key of the anchor
    self.anchors = {}      # the key -> its node, None until built
    self._declared = set() # the keyword anchors not yet converted
    self.brokenrefs = {}
    self._raw = None
    self._dicts = {}
    self._dict_modules = {}
    self.operator_modules = {}
    self._iterator_sessions = {}
    self._term_specs = {}
    self._term_counts = {}
    self._form_counts = {}
    self._form_specs = {}
    self._function_nodes = {}
    self._specialized = False
    self.reuse_terms = reuse_terms
    self._held = False

  # The untyped builder, for the parts without a type.
  @property
  def raw(self):
    if self._raw is None:
      self._raw = self.X.ExpressionBuilder(self.interp, raw=False)
    return self._raw

  def raw_build(self, form, target=None):
    from ..objects.terms import IteratorSource, ValueList
    # An overloaded term still needs a graph while defaulting is deferred.
    # Keep value lists distinct from application descriptions, and expose
    # cached iterator sources through their replaying iterators.
    root = [None]
    pending = [(form, root, 0, False)]
    while pending:
      value, owner, index, finish = pending.pop()
      if isinstance(value, surface._ScalarValues):
        value = value.forms()
      if finish:
        kind, items = value
        if kind is ValueList:
          result = self.X.nil
          for item in reversed(items):
            result = self.X.cons(item, result)
        else:
          result = kind(items)
        owner[index] = result
      elif isinstance(value, (list, tuple)):
        items = [None] * len(value)
        pending.append(((type(value), items), owner, index, True))
        pending.extend((value[i], items, i, False)
            for i in reversed(range(len(value))))
      else:
        owner[index] = iter(value) if isinstance(value, IteratorSource) else value
    form = root[0]
    builder = self.raw
    builder.target = target
    try:
      if isinstance(form, list):
        return builder(*form)
      return builder(form)
    finally:
      builder.target = None

  # Specs
  # -----
  def specs(self, args, anchors=()):
    '''
    The spec tree of the arguments of ``expressions.expr``.  ``anchors`` are the
    keyword arguments, pairs of a name and a value; they come first in a
    :class:`Group`.
    '''
    X = self.X
    anchors = dict(anchors)
    surface.named_vars((args, tuple(anchors.values())))
    # Every keyword anchor is declared before any value is converted, so
    # that an anchor may refer to one that comes later.
    for name in anchors:
      self._declare_anchor(name)
    forms = [X.anchor(value, name=name) for name, value in anchors.items()]
    forms.append(self._form(args))
    Term, LetForm = surface.Term, surface.LetForm
    pending = [] if getattr(self, '_precounted', False) else list(forms)
    while pending:
      value = pending.pop()
      if not isinstance(value, Term):
        key = id(value)
        self._form_counts[key] = self._form_counts.get(key, 0) + 1
        if self._form_counts[key] > 1:
          continue
      if isinstance(value, Term):
        key = id(value)
        self._term_counts[key] = self._term_counts.get(key, 0) + 1
        if self._term_counts[key] == 1 and not (
            self.reuse_terms and getattr(value, '_typeexpr', None) is not None):
          pending.append(value._form)
      elif isinstance(value, LetForm):
        pending.extend((value.body, *value.bindings.values()))
      elif isinstance(value, surface._ScalarValues):
        pass
      elif isinstance(value, (list, tuple)):
        pending.extend(value)
      elif isinstance(value, (X.typed, X.anchor, X.fwd, X._setgrd,
          X._strictconstr, X._nonstrictconstr, X._valuebinding)):
        pending.append(value.value)
      elif isinstance(value, X.choice):
        pending.extend((value.lhs, value.rhs))
      elif isinstance(value, X.cons):
        pending.extend((value.head, value.tail))
    items = [None] * len(forms)
    stack = [(form, items, i) for i, form in reversed(list(enumerate(forms)))]
    while stack:
      value, container, index = stack.pop()
      shared = isinstance(value, (surface.ValueList, tuple, X.typed)) \
          and self._form_counts.get(id(value), 0) > 1
      key = self._form_specs.get(id(value)) if shared else None
      if key is not None:
        spec, children = Ref(key), ()
      else:
        spec, children = self.spec_of(value)
        if shared:
          key = self._form_specs[id(value)] = Var()
          self.anchors[key] = None
          wrapper = Wrap('anchor', key)
          wrapper.items[0] = spec
          spec = wrapper
      _place(container, index, spec)
      stack.extend(reversed(children))
    if len(items) == 1:
      return items[0]
    group = Group()
    group.items = items
    return group

  def _form(self, args):
    '''One Python value for the positional arguments of ``expressions.expr``.'''
    if len(args) == 1:
      return args[0]
    if not args:
      raise exceptions.CurryTypeError('expressions.expr takes an expression; none given')
    head = args[0]
    from ..objects.classes import constructor_term
    head = constructor_term(head)
    if isinstance(head, surface.Term) and getattr(head, '.symbol') is not None:
      surface.check_term(head)
      return [getattr(head, '.symbol')._info, *head._args, *args[1:]]
    if isinstance(head, (CurryNodeInfo, backends.InfoTable)):
      return list(args)
    raise exceptions.CurryTypeError('invalid arguments after %r' % (head,))

  def spec_of(self, arg):
    '''
    The spec of one argument and the children to convert, as triples of a
    value, a container and an index.
    '''
    from ..objects.classes import constructor_term
    arg = constructor_term(arg)
    X = self.X
    if isinstance(arg, surface._ScalarValues):
      spec = ScalarList(len(arg.values))
      annotation = {float: 'Float', bool: 'Bool', surface.Char: 'Char'}.get(arg.kind)
      spec.items = [Lit(value) for value in arg.values]
      if annotation is not None:
        spec.items = [Typed(item, annotation) for item in spec.items]
      return spec, ()
    if isinstance(arg, Results):
      from .errors import ConversionError
      raise ConversionError('cannot convert Results to a Curry list: write list(results)')
    Term, Function, ValueList, TermVar, Reference, LetForm, IteratorSource = (
        surface.Term, surface.Function, surface.ValueList, surface.Var,
        surface.Reference, surface.LetForm, surface.IteratorSource)
    if isinstance(arg, Term):
      surface.check_term(arg)
    if isinstance(arg, TermVar):
      return self.spec_of(arg._marker)
    if isinstance(arg, Function):
      spec = _typed(arg._typeexpr)
      spec.spec = Raw(self._copy_function(arg._node))
      return spec, ()
    if isinstance(arg, Reference):
      try:
        return Ref(self._ref_var(arg.name)), ()
      except ValueError:
        raise exceptions.CurryTypeError(
            'reference %r needs a binding; available bindings: %s'
                % (arg.name, ', '.join(self.anchor_vars) or '(none)')
          ) from None
    if isinstance(arg, LetForm):
      nested = TypedBuilder(self.interp)
      if hasattr(self, '_iterator_session'):
        nested._iterator_session = self._iterator_session
      nested.reuse_terms = self.reuse_terms
      nested._precounted = True
      nested._term_counts = self._term_counts
      nested._term_specs = self._term_specs
      # The outer count already included these bindings and the body.
      # Keep _form_specs local: a reference in a container resolves in
      # this let, not in another scope that happens to use the same form.
      nested._form_counts = self._form_counts
      nested.anchors = self.anchors
      spec = nested.specs((arg.body,), arg.bindings.items())
      self._iterator_sessions.update(nested._iterator_sessions)
      self.anchors.update(nested.anchors)
      return spec, ()
    if isinstance(arg, Term):
      self._iterator_sessions.update(dict.fromkeys(
          getattr(arg, '_iterator_sessions', ())))
      if isinstance(arg._form, collections.abc.Iterator):
        return Raw(arg._node, walk=True), ()
      if self.reuse_terms and getattr(arg, '_typeexpr', None) is not None \
          and getattr(arg, '_scheme', None) is not None:
        self._held = True
        if self._term_counts.get(id(arg), 0) < 2:
          return Held(arg), ()
        key = self._term_specs.get(id(arg))
        if key is not None:
          return Ref(key), ()
        key = self._term_specs[id(arg)] = Var()
        self.anchors[key] = None
        spec = Wrap('anchor', key)
        spec.items[0] = Held(arg)
        return spec, ()
      if self.reuse_terms and getattr(arg, '_typeexpr', None) is not None:
        self._held = True
        spec = Known(arg._typeexpr, arg._node)
        if self._term_counts.get(id(arg), 0) < 2:
          return spec, ()
        key = self._term_specs.get(id(arg))
        if key is not None:
          return Ref(key), ()
        key = self._term_specs[id(arg)] = Var()
        self.anchors[key] = None
        wrapper = Wrap('anchor', key)
        wrapper.items[0] = spec
        return wrapper, ()
      form = arg._form if arg._annotation is None else X.typed(arg._form, arg._annotation)
      if self._term_counts.get(id(arg), 0) < 2:
        return self.spec_of(form)
      key = self._term_specs.get(id(arg))
      if key is not None:
        return Ref(key), ()
      key = self._term_specs[id(arg)] = Var()
      self.anchors[key] = None
      spec = Wrap('anchor', key)
      return spec, [(form, spec.items, 0)]
    if isinstance(arg, ValueList):
      spec = ScalarList(len(arg))
      return spec, [(item, spec.items, i) for i, item in enumerate(arg)]
    if isinstance(arg, IteratorSource):
      self.iterator_session(arg)
      return Iter(arg), ()
    if hasattr(arg, 'rvalue'):
      arg = arg.rvalue
    if isinstance(arg, Spec):
      return arg, ()
    if isinstance(arg, Description):
      # The anchors of the description join this build, by their keys; the
      # names stay with the description.
      for key in arg.builder.anchors:
        self.anchors.setdefault(key, None)
      if arg.exprtype is None:
        return arg.root, ()
      annotated = _typed(arg.exprtype)
      annotated.spec = arg.root
      return annotated, ()
    if isinstance(arg, (str, bytes)):
      return Lit(strings.ensure_str(arg)), ()
    if arg is None or isinstance(arg, (bool, numbers.Real)):
      return Lit(arg), ()
    if isinstance(arg, CurryNodeInfo):
      return self._application(arg, ())
    if isinstance(arg, list):
      if arg:
        head = constructor_term(arg[0])
        if isinstance(head, Term) and getattr(head, '.symbol') is not None and not head._args:
          surface.check_term(head)
          return self._application(getattr(head, '.symbol')._info, arg[1:])
        if isinstance(head, CurryNodeInfo):
          return self._application(head, arg[1:])
        if isinstance(head, backends.InfoTable):
          return Raw(list(arg)), ()
      spec = _list(len(arg))
      return spec, [(item, spec.items, i) for i, item in enumerate(arg)]
    if isinstance(arg, tuple):
      spec = _tuple(len(arg))
      return spec, [(item, spec.items, i) for i, item in enumerate(arg)]
    if isinstance(arg, backends.Node):
      return Raw(arg, walk=True), ()
    if isinstance(arg, X.free):
      spec = Free(arg)
      if arg.exprtype is None:
        return spec, ()
      annotated = _typed(arg.exprtype)
      annotated.spec = spec
      return annotated, ()
    if isinstance(arg, X.choice):
      return self._application(_raw_symbol(self.prelude, '?'), [arg.lhs, arg.rhs])
    if isinstance(arg, X.typed):
      spec = _typed(arg.exprtype)
      return spec, [(arg.value, spec, 'spec')]
    if isinstance(arg, X.anchor):
      spec = Wrap('anchor', self._anchor_var(arg.name))
      return spec, [(arg.value, spec.items, 0)]
    if isinstance(arg, X.ref):
      return Ref(self._ref_var(arg.name)), ()
    if isinstance(arg, X.cons):
      return self._application(_raw_symbol(self.prelude, 'Cons'), [arg.head, arg.tail])
    if arg is X.nil:
      return self._application(_raw_symbol(self.prelude, 'Nil'), ())
    if arg is X.fail:
      return Raw(arg), ()
    if isinstance(arg, X.fwd):
      spec = Wrap('fwd')
      return spec, [(arg.value, spec.items, 0)]
    if isinstance(arg, X._setgrd):
      spec = Wrap('setgrd', arg.sid)
      return spec, [(arg.value, spec.items, 0)]
    if isinstance(arg, X._strictconstr):
      spec = Wrap('strict', arg.pair)
      return spec, [(arg.value, spec.items, 0)]
    if isinstance(arg, X._nonstrictconstr):
      spec = Wrap('nonstrict', arg.pair)
      return spec, [(arg.value, spec.items, 0)]
    if isinstance(arg, X._valuebinding):
      spec = Wrap('binding', arg.pair)
      return spec, [(arg.value, spec.items, 0)]
    if isinstance(arg, X.unboxed):
      return Unboxed(arg.value), ()
    if isinstance(arg, collections.abc.Iterator):
      return Iter(arg), ()
    raise exceptions.CurryTypeError(
        'cannot build a Curry expression from type %r' % type(arg).__name__
      )

  def _application(self, symbol, args):
    '''
    The spec of a symbol applied to arguments.  A class dictionary (an
    ``_inst#`` symbol) is built untyped.  Dictionaries given explicitly
    before the value arguments fill the dictionary parameters of the
    symbol; the typing then takes the scheme without its context.
    '''
    args = list(args)
    if _symbol_name(symbol).startswith(INST_PREFIX):
      return Raw([symbol] + args), ()
    info = symbol.info
    if info.is_primitive and len(args) == 1 and isinstance(args[0], self.X.unboxed):
      # A boxed literal over its unboxed payload, [Int, unboxed(3)].  A
      # payload that does not fit the primitive is refused at its position.
      typename = self.X.primitive_name(info)
      if not self.X.unboxed_fits(typename, args[0].value):
        return Unboxed(args[0].value, typename), ()
      return Raw([symbol] + args, typeexpr=tcons(typename)), ()
    scheme = symbol._get_scheme()
    if scheme is None and not args:
      # A symbol without a scheme, alone: the goal of a module without a
      # FlatCurry interface, such as a module loaded from a saved file.  It
      # is built untyped, as before the typed boundary.  With arguments the
      # engine raises the error that names the module and raw_expr.
      return Raw([symbol]), ()
    if scheme is not None and scheme.ndicts and args and self.is_dictionary(args[0]):
      n = scheme.ndicts
      if len(args) < n or not all(self.is_dictionary(a) for a in args[:n]):
        raise exceptions.CurryTypeError(
            '%s :: %s takes %d class %s before its value parameters; pass '
            'all of them or none'
                % (scheme.fullname, scheme, n, 'dictionary' if n == 1 else 'dictionaries')
          )
      explicit, args = args[:n], args[n:]
      stripped = Scheme(
          scheme.modulename, scheme.name, scheme.typevars, (), scheme.typeexpr
        , scheme.arity, 0, scheme.flat_typeexpr, scheme.is_constructor
        )
      app = _app(stripped, len(args))
      app.payload = (symbol, tuple(explicit))
    else:
      app = _app(symbol, len(args))
    return app, [(arg, app.args, i) for i, arg in enumerate(args)]

  @staticmethod
  def is_dictionary(arg):
    '''
    Whether an argument is a class dictionary: the symbol of an instance
    function, a node of one, or a list that starts with one.
    '''
    from ..objects.terms import Term
    if isinstance(arg, Term):
      return getattr(arg, '.symbol') is not None and TypedBuilder.is_dictionary(getattr(arg, '.symbol')._info)
    if isinstance(arg, list):
      return bool(arg) and TypedBuilder.is_dictionary(arg[0])
    if isinstance(arg, CurryNodeInfo):
      return _symbol_name(arg).startswith(INST_PREFIX)
    if isinstance(arg, backends.Node):
      info = arg.info
      if info.name.startswith(INST_PREFIX):
        return True
      # A partial application prints its head; it is a small node.
      return bool(info.is_partial) and str(arg).lstrip('(').startswith(INST_PREFIX)
    return False

  def _declare_anchor(self, name):
    '''Registers the key of a keyword anchor before its value is converted.'''
    if name in self.anchor_vars:
      raise ValueError('multiple definitions of anchor %r' % name)
    key = self.anchor_vars[name] = Var()
    self.anchors[key] = None
    self._declared.add(name)
    return key

  def _anchor_var(self, name):
    '''
    The key of an anchor: an object shared by the anchor and its references.
    The problem gives each key a type variable of its own
    (:meth:`TypedProblem.anchor_type`), so a description typed twice starts
    afresh.
    '''
    if name is None:
      while True:
        name = '_%s' % next(self.counter)
        if name not in self.anchor_vars:
          break
    elif name in self._declared:
      self._declared.discard(name)
      return self.anchor_vars[name]
    elif name in self.anchor_vars:
      raise ValueError('multiple definitions of anchor %r' % name)
    key = self.anchor_vars[name] = Var()
    self.anchors[key] = None
    return key

  def _ref_var(self, name):
    if name is None:
      if len(self.anchor_vars) != 1:
        raise ValueError(
            "invalid use of unqualified 'ref' with %s anchors defined"
                % len(self.anchor_vars)
          )
      name = next(iter(self.anchor_vars))
    var = self.anchor_vars.get(name)
    if var is None:
      raise ValueError('reference to the undefined anchor %r' % name)
    return var

  # Typing and building
  # -------------------
  def run(self, root, exprtype=None):
    '''Types a spec tree, builds its node and records the result type.'''
    problem = TypedProblem(self, root, exprtype)
    problem.solve()
    surface.fix_variable_types(problem)
    # Low-level free markers share a runtime node too.  Keep its concrete
    # type across builds, just as the public Var does.
    for spec in problem.frees:
      marker = spec.payload
      if marker is not None and getattr(marker, '_var', None) is None:
        inferred = problem.type_of(spec)
        with marker._type_lock:
          if marker.exprtype is not None:
            old = problem._parse(marker.exprtype)
            problem._unify(old, problem._parse(inferred), spec)
          marker.exprtype = inferred
    node = self.materialize(problem)
    if isinstance(node, backends.Node):
      record_of(self.interp).put(node, problem.scheme, problem.typeexpr)
    return node

  def materialize(self, problem):
    '''The node of a solved problem: a post-order walk with an explicit stack.'''
    root = problem.root
    main = root.items[-1] if isinstance(root, Group) else root
    nodes = {}
    stack = [(root, False)]
    while stack:
      spec, ready = stack.pop()
      if id(spec) in nodes:
        continue
      children = _children(spec)
      if ready:
        args = [nodes[id(child)] for child in children]
        target = self.target if spec is main else None
        nodes[id(spec)] = self.finish(problem, spec, args, target)
        continue
      stack.append((spec, True))
      for child in reversed(children):
        if id(child) not in nodes:
          stack.append((child, False))
    node = nodes[id(root)]
    return self.X.fix_references(node, self.brokenrefs, self.anchors)

  def finish(self, problem, spec, args, target):
    '''The node of a spec whose children are the nodes ``args``.'''
    make = self._mknode
    if isinstance(spec, Held):
      term = spec.term
      typeexpr = problem.type_of(spec)
      if typeexpr == term._typeexpr:
        return self._forward(getattr(term, '_typed_node', term._node), target)
      # A context can specialize a literal differently from its first
      # default (Just 1 can subsequently be used at Maybe Float).
      self._specialized = True
      nested = TypedBuilder(self.interp, reuse_terms=True)
      if hasattr(self, '_iterator_session'):
        nested._iterator_session = self._iterator_session
      node = nested.run(nested.specs((term._form,)), typeexpr)
      self._iterator_sessions.update(nested._iterator_sessions)
      self.operator_modules.update(nested.operator_modules)
      return self._forward(node, target)
    if isinstance(spec, App):
      return self._app_node(problem, spec, args, target)
    if isinstance(spec, Lit):
      return self._literal_node(problem, spec, target)
    if isinstance(spec, ScalarList) and spec.bulk:
      literal = spec.representative()
      ty = whnf(literal.type, problem.arity)
      name = ty.name if isinstance(ty, fc.TCons) and not ty.args else None
      prelude = self.prelude
      cons = _raw_symbol(prelude, 'Cons')
      node = make(_raw_symbol(prelude, 'Nil'))
      primitive = {INT: 'Int', FLOAT: 'Float', CHAR: 'Char'}.get(name)
      info = _raw_symbol(prelude, primitive) if primitive else None
      for item in reversed(spec.items[1:]):
        value = item.spec.value if isinstance(item, Typed) else item.value
        if name == BOOL:
          head = make(_raw_symbol(prelude, 'True_' if value else 'False_'))
        elif info is not None:
          head = make(info, float(value) if name == FLOAT else value)
        else:
          # An enclosing polymorphic context may choose a user Num instance.
          other = Lit(value)
          other.type, other.pred = literal.type, literal.pred
          head = self._literal_node(problem, other, None)
        node = make(cons, head, node)
      return make(cons, args[0], node, target=target)
    if isinstance(spec, List):
      if not args:
        return make(_raw_symbol(self.prelude, 'Nil'), target=target)
      node = make(_raw_symbol(self.prelude, 'Nil'))
      cons = _raw_symbol(self.prelude, 'Cons')
      for item in reversed(args[1:]):
        node = make(cons, item, node)
      return make(cons, args[0], node, target=target)
    if isinstance(spec, Tuple):
      n = len(args)
      name = 'Prelude.()' if n == 0 else 'Prelude.(%s)' % (',' * (n - 1))
      return make(self.interp._symbol(name), *args, target=target)
    if isinstance(spec, Free):
      return self._forward(self._free_node(problem, spec), target)
    if isinstance(spec, Iter):
      return self._iterator_node(problem, spec, target)
    if isinstance(spec, Typed):
      return self._forward(args[0], target)
    if isinstance(spec, Known):
      return self._forward(spec.payload, target)
    if isinstance(spec, Raw):
      if spec.walk:
        return self._forward(spec.payload, target)
      return self.raw_build(spec.payload, target)
    if isinstance(spec, Wrap):
      return self._wrap_node(spec, args[0], target)
    if isinstance(spec, Ref):
      node = self.anchors[spec.payload]
      if node is None:
        # The anchor is built later: a placeholder that fix_references
        # replaces.  It must be a fresh node that can be forwarded.
        node = make(self.fsyms.Fwd, make(self.fsyms.Failure))
        self.brokenrefs[node.id()] = spec.payload
      return self._forward(node, target)
    if isinstance(spec, Group):
      return args[-1]
    raise TypeError('not a spec: %r' % (spec,))

  def _forward(self, node, target):
    if target is None:
      return node
    return self._mknode(self.fsyms.Fwd, node, target=target)

  def _app_node(self, problem, app, args, target):
    make = self._mknode
    if isinstance(app.payload, tuple):
      symbol, explicit = app.payload
      dicts = [self.raw_build(d) for d in explicit]
    else:
      symbol = app.symbol
      if not isinstance(symbol, CurryNodeInfo):
        symbol = self.interp._symbol(app.scheme.fullname)
      dicts = [self.dict_node(d) for d in app.dicts]
    apply_ = _raw_symbol(self.prelude, 'apply')
    if app.erased:
      # A newtype constructor is erased by the ICurry translation: C e is e
      # and a bare C is the identity.
      if not args:
        return make(_raw_symbol(self.prelude, 'id'), partial_info=self.fsyms.PartApplic, target=target)
      node, rest = args[0], args[1:]
      if not rest:
        return self._forward(node, target)
    else:
      direct = dicts + args
      n = symbol.info.arity
      head, rest = direct[:n], direct[n:]
      partial = self.fsyms.PartApplic if len(head) < n else None
      node = make(
          symbol, *head, partial_info=partial
        , target=target if not rest else None
        )
    for i, extra in enumerate(rest):
      node = make(
          apply_, node, extra, target=target if i == len(rest) - 1 else None
        )
    return node

  def record_module(self, module):
    record = getattr(self, '_iterator_session', None)
    if record is not None:
      record.validate(module)
    else:
      surface.check_module(module)
    self.operator_modules[module] = None

  def record_symbol(self, symbol, version, modulename):
    owner = symbol.module
    if owner is None:
      raise exceptions.StaleError('the dictionary selection of module %s '
          'changed; call curry.reset() and build it again' % modulename)
    self.record_module(owner)
    # The name lookup can now refer to a retry of the selected import.
    if getattr(owner, '.version') is not version:
      raise exceptions.StaleError('the dictionary selection of module %s '
          'changed; call curry.reset() and build it again' % modulename)
    # Retain the single weak-reference read through the caller's node build.
    return (owner,)

  def dictionary_symbol(self, instance):
    module = self.interp.modules[instance.modulename]
    surface.check_module(module)
    try:
      # A failed import can publish an instance, roll back, and retry with
      # another module object without starting a new session.
      if getattr(module, '.version') is not instance.version:
        raise exceptions.StaleError('the dictionary selection of module %s '
            'changed; call curry.reset() and build it again' % module.__name__)
      return self.interp._symbol(instance.fullname), instance.version
    finally:
      surface.check_module(module)

  def record_predicates(self, problem):
    # Defaulting may defer the graph, but inference already selected the
    # concrete instances. Keep those owners before a later build resolves
    # the remaining constraints against the current instance environment.
    pending = [p for app in problem.apps for p in app.preds]
    pending.extend(lit.pred for lit in problem.lits if lit.pred is not None)
    seen = set()
    while pending:
      pred = pending.pop()
      if pred.instance is not None and id(pred) not in seen:
        seen.add(id(pred))
        symbol, version = self.dictionary_symbol(pred.instance)
        self.record_symbol(symbol, version, pred.instance.modulename)
        pending.extend(pred.subpreds)

  def dict_node(self, d):
    '''
    The node of a dictionary term: the instance function applied to the
    dictionaries of its context, a partial application with one missing
    argument.  One node per distinct term within one expression.
    '''
    node = self._dicts.get(d)
    if node is None:
      symbol, version = self.dictionary_symbol(d.instance)
      args = [self.dict_node(a) for a in d.args]
      @native_metadata
      def make():
        # Reset cannot retire the attachment between validation and make.
        entries = self.record_symbol(symbol, version, d.instance.modulename)
        self._dict_modules[d] = tuple(dict.fromkeys((*entries,
            *(entry for a in d.args for entry in self._dict_modules[a]))))
        return self._mknode(symbol, *args, partial_info=self.fsyms.PartApplic)
      node = self._dicts[d] = make()
    return node

  def _literal_node(self, problem, lit, target):
    # Python may intern literals. Their identities do not denote sharing.
    return self._literal_value_node(problem, lit, target)

  def _literal_value_node(self, problem, lit, target):
    make = self._mknode
    prelude = self.prelude
    t = whnf(lit.type, problem.arity)
    value = lit.value
    name = t.name if isinstance(t, fc.TCons) else None
    if name == BOOL:
      return make(_raw_symbol(prelude, 'True_' if value else 'False_'), target=target)
    if name == INT:
      return make(_raw_symbol(prelude, 'Int'), int(value), target=target)
    if name == FLOAT:
      return make(_raw_symbol(prelude, 'Float'), float(value), target=target)
    if name == CHAR:
      return make(_raw_symbol(prelude, 'Char'), value, target=target)
    if name == LIST:
      return self.string_node(value, target)
    # A type with a Num or a Fractional instance of its own: the literal
    # goes through the conversion method of the class, as compiled code
    # does in a polymorphic context.
    dictionary = problem.literal_dictionary(lit)
    if dictionary is not None and isinstance(value, numbers.Integral):
      method = make(_raw_symbol(prelude, 'fromInt'), self.dict_node(dictionary))
      return make(_raw_symbol(prelude, 'apply'), method,
          make(_raw_symbol(prelude, 'Int'), int(value)), target=target)
    if dictionary is not None and isinstance(value, numbers.Real):
      method = make(_raw_symbol(prelude, 'fromFloat'), self.dict_node(dictionary))
      return make(_raw_symbol(prelude, 'apply'), method,
          make(_raw_symbol(prelude, 'Float'), float(value)), target=target)
    raise exceptions.CurryTypeError(
        'cannot build the literal %r at type %s' % (value, problem.show(lit.type))
      )

  def string_node(self, text, target=None):
    '''
    A Python string at type ``[Char]``, built natively in one call
    (``Node.create_string``).  The empty string is ``[]``.
    '''
    if not text:
      return self._mknode(_raw_symbol(self.prelude, 'Nil'), target=target)
    from ..backends.cxx import curryrtbindings
    target = getattr(target, 'target', target)
    return curryrtbindings.Node.create_string(text, target)

  @native_metadata
  def _free_node(self, problem, spec):
    '''
    The shared node of a free marker: a private allocator applied
    to the ``Data`` dictionary of its type, made at the first occurrence of
    the marker under this interpreter and reused at every later one.  See
    :class:`expressions.expressions.free`.
    '''
    marker = spec.payload
    node = None if marker is None else marker._shared(self.interp)
    if node is None:
      selected = problem.free_dictionary(spec)
      dictionary = self.dict_node(selected)
      node = self._mknode(self.fsyms.PythonFree, dictionary)
      if marker is not None:
        marker._dictionary_modules = self._dict_modules[selected]
        marker._share(self.interp, node)
    elif marker is not None:
      modules = getattr(marker, '_dictionary_modules', ())
      for module in modules:
        self.record_module(module)
    if marker is not None and getattr(marker, '_var', None) is not None:
      from ..objects.terms import _write_term
      var = marker._var
      _write_term(var, '_operator_modules', tuple(dict.fromkeys((*getattr(var, '_operator_modules', ()),
          *getattr(marker, '_dictionary_modules', ())))))
    self.count_freevar()
    return node

  @native_metadata
  def count_freevar(self):
    '''Counts a free variable made outside an evaluation; see ``RuntimeState.set_goal``.'''
    istate = self.interp.backend.get_interpreter_state(self.interp)
    istate.external_freevars += 1

  def iterator_session(self, source=None):
    # Only an item conversion lends its record to a newly created source.
    # Existing sources keep theirs; this builder merely retains references.
    record = getattr(self, '_iterator_session', None)
    if source is not None:
      with source._lock:
        if source.record is None:
          source.record = record or _IteratorSession(self.interp)
        record = source.record
    if record is None:
      record = _IteratorSession(self.interp)
    self._iterator_sessions[record] = None
    return record

  def _iterator_node(self, problem, spec, target):
    elemtype = problem.type_of(spec).args[0]
    from ..objects.terms import IteratorSource
    cursor = IteratorCursor if isinstance(spec.payload, IteratorSource) else iterate_typed
    record = self.iterator_session(spec.payload if cursor is IteratorCursor else None)
    items = cursor(self.interp, spec.payload, elemtype, problem.location(spec),
        record=record)
    return self._mknode(_raw_symbol(self.prelude, '_biGenerator'), items, target=target)

  def _copy_function(self, root, variables=()):
    '''A fresh captured graph, with replayable iterator cursors.'''
    copies = self._function_nodes
    shared = {node.id() for var in variables
        if (node := var._marker._shared(self.interp)) is not None}
    pending = [root]
    while pending:
      node = pending.pop()
      if node.id() in copies:
        continue
      # A returned Function can be an argument before the enclosing goal
      # supplies its variables. Its private allocators still belong to it.
      if node.id() in shared or inspect.isa_freevar(node) or node.info is self.fsyms.PythonFree:
        copies[node.id()] = node
      elif node.info.name == GENERATOR_NODE and IteratorCursor.of_node(node) is not None:
        cursor = IteratorCursor.of_node(node).fork()
        copies[node.id()] = self._mknode(_raw_symbol(self.prelude, '_biGenerator'), cursor)
      else:
        copies[node.id()] = node.copy()
        pending.extend(x for x in node.successors if isinstance(x, backends.Node))
    pending, seen = [root], set()
    while pending:
      node = pending.pop()
      if node.id() in seen:
        continue
      seen.add(node.id())
      copy = copies[node.id()]
      if copy.id() == node.id():
        continue
      for index, child in enumerate(node.successors):
        if isinstance(child, backends.Node):
          copy.set_successor(index, copies[child.id()])
          pending.append(child)
    return copies[root.id()]

  def _wrap_node(self, spec, child, target):
    make = self._mknode
    kind = spec.kind
    if kind == 'anchor':
      self.anchors[spec.extra] = child
      return self._forward(child, target)
    if kind == 'fwd':
      return make(self.fsyms.Fwd, child, target=target)
    if kind == 'setgrd':
      return make(self.fsyms.SetGuard, spec.extra, child, target=target)
    info = {
        'strict': self.fsyms.StrictConstraint
      , 'nonstrict': self.fsyms.NonStrictConstraint
      , 'binding': self.fsyms.ValueBinding
      }[kind]
    return make(info, child, self.raw_build(spec.extra), target=target)

# Iterators
# =========
class _IteratorSession:
  """The session of a conversion and the sessions of its nested sources."""
  def __init__(self, interp):
    self.interp = interp
    self.session = interp._session
    self._lock = _SpriteLock()
    self._references = {}
    self._modules = {}

  def check_session(self):
    if self.session is not self.interp._session:
      raise exceptions.StaleError('the iterator was built before curry.reset(); '
          'build it again')

  def check(self):
    pending, seen = [self], set()
    while pending:
      record = pending.pop()
      if record in seen:
        continue
      seen.add(record)
      # Never hold two records' locks at once. Existing sources can be
      # contained in later items without merging or changing their records.
      with record._lock:
        record.check_session()
        for module in record._modules:
          surface.check_module(module)
        pending.extend(record._references)

  def retain(self, records):
    with self._lock:
      self._references.update((record, None) for record in records
          if record is not self)

  def validate(self, module):
    with self._lock:
      self.check_session()
      surface.check_module(module)
      self._modules[module] = None


class IteratorCursor:
  '''One evaluation's position in a held Python iterator.'''
  _live = {}
  _pending_removals = []
  _live_lock = _SpriteLock()

  def __init__(self, interp, source, elemtype, where, index=0, record=None):
    self.interp, self.source = interp, source
    self.record = (_IteratorSession(interp) if record is None
        and interp is not None else record)
    self.elemtype, self.where = elemtype, where
    self.index = index
    self.items = itertools.islice(iterate_typed(interp, source, elemtype, where,
        record=self.record), index, None)
    key = id(self)
    cls = type(self)
    def forget(ref):
      cls._pending_removals.append((key, ref))
    with self._live_lock:
      self._purge()
      self._live[key] = weakref.ref(self, forget)

  @classmethod
  def _purge(cls):
    while cls._pending_removals:
      key, ref = cls._pending_removals.pop()
      if cls._live.get(key) is ref:
        del cls._live[key]

  @classmethod
  def of_node(cls, node):
    payload = node.successor(0)
    # C++ exposes an opaque Python payload as its address. The runtime
    # owns its reference; the weak registry recovers our own cursors.
    if isinstance(payload, cls):
      return payload
    with cls._live_lock:
      cls._purge()
      ref = cls._live.get(payload)
    return None if ref is None else ref()

  def __iter__(self): return self

  def __next__(self):
    if self.record is not None:
      self.record.check()
    item = next(self.items)
    self.index += 1
    return item

  def fork(self):
    return IteratorCursor(self.interp, self.source, self.elemtype, self.where,
        self.index, self.record)


def iterate_typed(interp, iterator, elemtype, where, record=None):
  '''
  Converts the items of ``iterator`` at ``elemtype`` as the list is
  demanded.  An item that does not convert ends the evaluation with an
  ``ConversionError`` that names the item, the position and the type.
  '''
  from ..objects.terms import IteratorSource
  surface = isinstance(iterator, IteratorSource)
  convert = item_converter(interp, elemtype, surface, record)
  for item in iterator:
    try:
      if record is not None:
        record.check()
      if surface and isinstance(item, int):
        from ..objects.terms import _convert
        _convert(interp, item)
      yield convert(item)
    except exceptions.CurryTypeError as err:
      from .errors import ConversionError
      error = ConversionError if surface else exceptions.EvaluationError
      raise error(
          'cannot convert item %r of the iterator at %s to %s'
              % (item, where, show_type(elemtype))
        ) from err

def item_converter(interp, elemtype, surface=False, record=None):
  '''
  A function from a Python item to its node at ``elemtype``: a direct
  conversion for the ground types ``Int``, ``Float``, ``Char``, ``Bool`` and
  ``[Char]``, and the typed builder for everything else.
  '''
  session = interp._session
  make = interp.backend.make_node
  prelude = interp._prelude
  name = None
  if isinstance(elemtype, fc.TCons):
    if not elemtype.args:
      name = elemtype.name
    elif elemtype.name == LIST and elemtype.args == [fc.TCons(CHAR, [])]:
      name = LIST
  from ..objects.terms import _convert
  from .terms import instantiate, zonk
  expected = instantiate(elemtype, {})
  # Primitive calls need only the captured session until a general
  # conversion retains nested sources. Supplied cursor records also check
  # the sessions of sources reached by earlier items.
  def check_session():
    if session is not interp._session:
      raise exceptions.StaleError('the iterator was built before curry.reset(); '
          'build it again')
  def general(item):
    nonlocal record
    check_session()
    if record is None:
      record = _IteratorSession(interp)
    record.check()
    b = TypedBuilder(interp)
    b._iterator_session = record
    value = _convert(interp, item) if surface else item
    specs = b.specs((value,))
    # Keep directional references to independent sources already held by an
    # item. Retain the sessions of sources reached by this conversion.
    record.retain(b._iterator_sessions)
    node = b.run(specs, zonk(expected))
    record.retain(b._iterator_sessions)
    # Retain the element type chosen by earlier items, including nested
    # positions. An iterator is one homogeneous Curry list.
    from .unify import unify
    unify(expected, instantiate(result_type(interp, node), {}))
    return node
  def reject(item, what):
    raise exceptions.CurryTypeError(
        'cannot convert %r to %s' % (item, what)
      )
  if name == INT:
    def convert(item):
      if isinstance(item, numbers.Integral) and not isinstance(item, bool):
        return make(_raw_symbol(prelude, 'Int'), int(item))
      return general(item)
  elif name == FLOAT:
    def convert(item):
      if isinstance(item, numbers.Real) and not isinstance(item, bool):
        return make(_raw_symbol(prelude, 'Float'), float(item))
      return general(item)
  elif name == CHAR:
    def convert(item):
      from ..objects.terms import Char
      if isinstance(item, Char) or not surface and isinstance(item, str) and len(item) == 1:
        return make(_raw_symbol(prelude, 'Char'), item)
      return general(item)
  elif name == BOOL:
    def convert(item):
      if isinstance(item, bool):
        return make(_raw_symbol(prelude, 'True_' if item else 'False_'))
      return general(item)
  elif name == LIST:
    strings_ = TypedBuilder(interp)
    def convert(item):
      from ..objects.terms import Char
      if isinstance(item, (str, bytes)) and (not surface
          or isinstance(item, str) and not isinstance(item, Char)):
        return strings_.string_node(strings.ensure_str(item))
      return general(item)
  else:
    return general
  def checked(item):
    if record is None:
      if session is not interp._session:
        check_session()
    else:
      record.check()
    return convert(item)
  return checked

# The problem
# ===========
class TypedProblem(Problem):
  '''
  The engine's problem with the specs of the builder: a value typed by a
  walk of its content, the wrappers, the references and the groups.
  '''
  def __init__(self, builder, root, exprtype=None):
    self.builder = builder
    self._anchor_types = {}
    self._anchor_sites = {}
    Problem.__init__(self, builder.interp, root, exprtype=exprtype)

  def anchor_type(self, key):
    '''The type variable of an anchor in this problem, shared with its references.'''
    var = self._anchor_types.get(key)
    if var is None:
      var = self._anchor_types[key] = Var()
    return var

  def _enter(self, spec, expected):
    if isinstance(spec, ScalarList) and spec.representative() is not None:
      # First let the ordinary list rule check its context. A mismatch keeps
      # the original list and its element positions in the error message.
      children = Problem._enter(self, spec, expected)
      spec.bulk = True
      return children[:1]
    if isinstance(spec, Held):
      scheme = spec.scheme = spec.term._scheme
      mapping, kinds = {}, dict(scheme.typevars)
      spec.type = terms.instantiate(scheme.typeexpr, mapping, kinds)
      spec.preds = [Pred(p.classname,
          terms.instantiate(p.typeexpr, mapping, kinds), spec, None, i)
          for i, p in enumerate(scheme.context)]
      for pred in spec.preds:
        self._attach(pred)
      self.apps.append(spec)
      self._env_vars.extend(terms.instantiate(t, mapping, kinds)
          for t in spec.term._environment_types)
      for typeexpr in spec.term._iterator_types:
        iterator = Iter()
        iterator.elem = Var()
        self._unify(iterator.elem, terms.instantiate(typeexpr, mapping, kinds), spec)
        self.iters.append(iterator)
      for marker, typeexpr in spec.term._variable_types:
        free = Free(marker)
        free.parent = spec.parent
        free.index = spec.index
        self._enter_free(free, terms.instantiate(typeexpr, mapping, kinds))
        if marker.exprtype is not None:
          self._expect(free, self._parse(marker.exprtype))
      self._expect(spec, expected)
      return ()
    if isinstance(spec, Raw):
      entry = recorded(self.interp, spec.payload) if spec.walk else None
      if spec.walk and (entry is not None or not isinstance(spec.parent, Typed)):
        spec.type = self._walk(spec, spec.payload)
      elif spec.typeexpr is not None:
        spec.type = spec.typeexpr
      else:
        spec.type = Var()
        self._env_vars.append(spec.type)
      self._expect(spec, expected)
      return ()
    if isinstance(spec, Wrap):
      if spec.kind == 'anchor':
        self._anchor_sites.setdefault(spec.extra, spec)
      spec.type = self.anchor_type(spec.extra) if spec.kind == 'anchor' else Var()
      self._expect(spec, expected)
      return [(spec.items[0], spec.type)]
    if isinstance(spec, Group):
      spec.type = Var()
      self._expect(spec, expected)
      children = [(item, None) for item in spec.items[:-1]]
      children.append((spec.items[-1], spec.type))
      return children
    if isinstance(spec, Ref):
      spec.type = self.anchor_type(spec.payload)
      self._expect(spec, expected)
      return ()
    if isinstance(spec, Unboxed):
      # The marker outside the payload of a primitive, or a payload that
      # does not fit its primitive (the class says where it stands).  A
      # node is expected at the position of the marker, and the raw value
      # in its place is an ill-formed node, which ended the process on the
      # C++ backend; a payload of the wrong Python type is a node whose
      # bits mean another value there (issue #107).
      where = self.location(spec)
      raise errors.ConversionError(
          self.builder.X.unboxed_message(spec.payload, where, spec.primitive)
        , where=where, value=spec.payload
        )
    return Problem._enter(self, spec, expected)

  def _mismatch(self, spec, actual, expected, err):
    first = self._anchor_sites.get(spec.payload) if isinstance(spec, Ref) else None
    if first is not None:
      return errors.MismatchError([
          'type mismatch: a shared object requires incompatible types'
        , '  %s requires %s' % (self.location(first), self.show(actual))
        , '  %s requires %s' % (self.location(spec), self.show(expected))
        ], where=self.location(spec), symbol=self._symbol_of(spec),
        expected=self.type_of_term(expected), actual=self.type_of_term(actual))
    return Problem._mismatch(self, spec, actual, expected, err)

  def _no_instance(self, err):
    error = Problem._no_instance(self, err)
    current = self._current
    first = self._anchor_sites.get(current.payload) if isinstance(current, Ref) else None
    if first is not None and isinstance(error, errors.MismatchError):
      # A shared numeric container can fail in the predicate callback rather
      # than structural unification (for example Num meeting a list type).
      return errors.MismatchError([
          'type mismatch: a shared object requires incompatible types'
        , '  first use: %s' % self.location(first)
        , '  conflicting use: %s' % self.location(current)
        , *error.lines[1:]
        ], where=error.where, symbol=error.symbol, expected=error.expected,
        actual=error.actual)
    return error

  def _resolve(self, pred):
    # A free variable under a rigid type variable of exprtype stays
    # polymorphic: it gets the placeholder dictionary, as a variable the
    # defaulting left polymorphic does.
    if pred.instance is None and pred.classname == DATA_CLASS \
        and isinstance(whnf(pred.term, self.arity), Rigid):
      return self.placeholder()
    return Problem._resolve(self, pred)

  def _walk(self, spec, root):
    '''
    The type of a Curry value: a walk of its content, to the leaves, with
    an explicit stack.  A constructor or function node is typed by the
    scheme of its symbol unified with the types of its arguments; a partial
    application by the scheme of its head unified with the arguments it
    holds, which leaves the function type of the missing ones; a node
    without a scheme, a free variable and a failure are opaque leaves.

    A memo per node serves the nodes with node successors, the primitives,
    the strings, the generators and the free variables, so a shared
    subgraph is visited once, a cycle ends, and a variable has one type.  A
    node without node successors, such as ``[]``, ``Nothing``, ``id`` or a
    failure, is not in the memo: it is typed at every position it holds,
    with a fresh instance of its scheme, because the runtime shares one
    such node between positions of different types (on the C++ backend one
    ``[]`` serves every empty list, and compiled code spells a constant
    once on either backend), so the sharing says nothing about the type
    (issue #108).  Every position of such a node counts towards the cap;
    a node of the memo counts once.

    The walk stops at :data:`VALUE_WALK_CAP` nodes, and a type that would
    print with more than that many nodes is refused as well: the type of a
    value that shares a node between the components of a pair at every
    level is exponential in its size.
    '''
    interp = self.interp
    # The record is the shortcut for a node expressions.expr returned: its type
    # holds after an evaluation, which rewrites the node to its value.
    entry = record_of(interp).get(root)
    if entry is not None:
      mapping = {}
      t = terms.instantiate(entry[1], mapping)
      self._env_vars.extend(mapping.values())
      return t
    symbols = symbol_map(interp)
    table = interp.sigtable
    cap = VALUE_WALK_CAP
    memo = {}  # the id of a node -> its type variable, at its first visit
    count = 0
    rootvar = Var()
    # An entry of the stack is a node with its type variable, and None
    # before its children are typed, else the frame that types it: the
    # parameter types, the result type and the variables of the children.
    # A child is pushed with a fresh variable; the visit decides whether
    # the node enters the memo, from the successors it reads anyway.
    stack = [(_follow(root), rootvar, None)]
    while stack:
      node, var, frame = stack.pop()
      if frame is not None:
        params, restype, childvars = frame
        for childvar, param in zip(childvars, params):
          self._unify(childvar, param, spec)
        self._unify(var, restype, spec)
        continue
      known = memo.get(node.id())
      if known is not None:
        # A shared node pushed twice before its first visit: one type.
        self._unify(var, known, spec)
        continue
      count += 1
      if count > cap:
        raise errors.ValueTooLargeError(self.location(spec), cap)
      info = node.info
      children = ()
      params = ()
      restype = var
      shared = True  # whether the node enters the memo
      if info.is_primitive:
        if info.is_int:
          restype = tcons('Int')
        elif info.is_char:
          restype = tcons('Char')
        else:
          restype = tcons('Float')
      elif inspect.isa_freevar(node):
        memo[node.id()] = var
        self._env_vars.append(var)
        continue
      elif inspect.isa_failure(node):
        self._env_vars.append(var)
        continue
      elif inspect.isa_choice(node):
        children = [_follow(node.successor(1)), _follow(node.successor(2))]
        params = [var, var]
      elif inspect.isa_setguard(node):
        children = [_follow(node.successor(1))]
        params = [var]
      elif inspect.isa_constraint(node):
        children = [_follow(node.successor(0))]
        params = [var]
      elif info.is_io:
        inner = Var()
        children = [_follow(node.successor(0))]
        params = [inner]
        restype = tcons('IO', inner)
      elif info.name == GENERATOR_NODE:
        inner = Var()
        self._env_vars.append(inner)
        restype = tcons('[]', inner)
      else:
        head, stored = info, node.successors
        if info.is_partial:
          head, stored = _partial_parts(node)
        stored = [s for s in stored if isinstance(s, backends.Node)]
        shared = bool(stored)
        if shared:
          memo[node.id()] = var
        symbol = None if head is None else symbols.get(id(head))
        scheme = None if symbol is None else table.lookup(symbol)
        skip = scheme.ndicts if scheme is not None and head.tag == T_FUNC else 0
        if scheme is not None and info.is_partial and len(stored) < skip:
          raise errors.ConversionError(
              'partial application of %s is missing a class dictionary'
                  % scheme.fullname, where=self.location(spec)
            )
        if scheme is None:
          # A node without a scheme is an opaque leaf.
          self._env_vars.append(var)
          continue
        mapping = {}
        kinds = dict(scheme.typevars)
        t = terms.instantiate(scheme.typeexpr, mapping, kinds)
        values = stored[skip:]
        params = []
        for _ in values:
          t = whnf(t, self.arity)
          if isinstance(t, fc.FuncType):
            params.append(t.domain)
            t = t.range
          elif isinstance(t, Var):
            domain, range_ = Var(), Var()
            self._unify(t, fc.FuncType(domain, range_), spec)
            params.append(domain)
            t = range_
          else:
            break
        children = [_follow(child) for child in values[:len(params)]]
        restype = t
      if shared:
        memo[node.id()] = var
      # A child in the memo has its variable already and is not visited
      # again; any other child gets a fresh variable at this position.
      childvars = []
      pending = []
      for child in children:
        childvar = memo.get(child.id())
        if childvar is None:
          childvar = Var()
          pending.append((child, childvar, None))
        childvars.append(childvar)
      stack.append((node, var, (params, restype, childvars)))
      stack.extend(reversed(pending))
    t = rootvar
    if terms.tree_size(t, cap) > cap:
      raise errors.ValueTooLargeError(
          self.location(spec), cap, what='type of the value'
        )
    return t

# The entry points
# ================
def build(interp, args, anchors, exprtype=None, target=None):
  '''
  ``expressions.expr`` on the typed path.  A bare node alone passes through
  untouched when no type is asked of it.
  '''
  if len(args) == 1 and not anchors and exprtype is None:
    arg = args[0]
    arg = getattr(arg, 'rvalue', arg)
    if isinstance(arg, backends.Node):
      if target is not None:
        return interp.backend.make_node(
            interp.backend.fundamental_symbols.Fwd, arg, target=target
          )
      return arg
  builder = TypedBuilder(interp, target=target, reuse_terms=True)
  root = builder.specs(args, anchors)
  try:
    return builder.run(root, exprtype)
  except exceptions.CurryTypeError:
    if not builder._held:
      raise
    builder = TypedBuilder(interp, target=target)
    builder.reuse_terms = False
    return builder.run(builder.specs(args, anchors), exprtype)

class Description:
  '''
  The description of an expression: the spec tree of the arguments of
  ``expressions.expr``, with the anchors of its keyword arguments and its
  ``exprtype``.  It is typed when a consumer asks: ``expressions.expr(description)``
  or ``curry.eval(description)`` build its node, :meth:`typeof` gives its
  type, and each typing starts afresh.  A description may be an argument of
  a larger one; its anchors travel with it, and a reference outside the
  description cannot name them.  ``str`` prints it in Curry syntax.
  '''
  def __init__(self, interp, args, anchors=None, exprtype=None):
    self.interp = interp
    self.exprtype = exprtype
    self.builder = TypedBuilder(interp)
    self.root = self.builder.specs(args, anchors or {})

  def __str__(self):
    return describe(self.root)

  def __repr__(self):
    return '<curry description %s>' % self

  def typeof(self, defaulted=False):
    '''The type of the expression in Curry syntax; see :func:`typeof`.'''
    return typeof(self.interp, self, defaulted)

  def build(self, exprtype=None, target=None):
    '''The node of the expression; ``exprtype`` overrides the description's.'''
    return build_description(self, exprtype, target)

def build_description(description, exprtype=None, target=None):
  if exprtype is None:
    exprtype = description.exprtype
  builder = TypedBuilder(description.interp, target=target)
  builder.anchor_vars = description.builder.anchor_vars
  builder.anchors = dict.fromkeys(description.builder.anchors)
  return builder.run(description.root, exprtype)

def typeof(interp, e, defaulted=False):
  '''
  The type of an expression in Curry syntax: the undefaulted scheme, what
  ``:type`` prints, or the defaulted type.  ``e`` is a node ``expressions.expr``
  returned (its recorded type) or any other Curry node (typed by its
  content), a symbol, a :class:`Description`, or any argument of
  ``expressions.expr``.
  '''
  from ..objects.terms import Term, Var as TermVar, check_live, signature, term
  from ..objects.results import Answer
  if isinstance(e, collections.abc.Sequence) and not isinstance(e, (str, Answer)):
    return typeof(interp, term(interp, e), defaulted)
  check_live(e)
  if isinstance(e, Answer):
    return typeof(interp, term(interp, e.value), True)
  if isinstance(e, TermVar) and not defaulted:
    b = TypedBuilder(interp)
    problem = TypedProblem(b, b.specs((e,)))
    return signature(problem)
  if isinstance(e, Term):
    if getattr(e, '_ambiguous', None) is not None:
      message = 'Ambiguous type variable in type %s' % e._signature
      if hasattr(e, '_text'):
        error = exceptions.CompileError('1:1 Error: ' + message)
        error.line, error.column, error.report = 1, 1, message
        raise error
      raise exceptions.CurryTypeError(message)
    if e._signature == '?' and getattr(e, '.symbol') is not None:
      interp.sigtable.lookup(getattr(e, '.symbol')._info, required=True)
    if not defaulted:
      return e._signature
    if e._defaulted is not None:
      return e._defaulted
    b = TypedBuilder(interp)
    problem = TypedProblem(b, b.specs((e,)))
    problem.solve()
    return problem.defaulted_signature
  e = getattr(e, 'rvalue', e)
  if isinstance(e, backends.Node):
    entry = record_of(interp).get(e)
    if entry is not None:
      scheme, typeexpr = entry
      return show_type(typeexpr) if defaulted else str(scheme)
    problem = TypedProblem(TypedBuilder(interp), Raw(e, walk=True))
  elif isinstance(e, Description):
    problem = TypedProblem(e.builder, e.root, e.exprtype)
  elif isinstance(e, CurryNodeInfo) and e._get_scheme() is None:
    # expressions.expr builds a lone symbol without a scheme untyped; its type is
    # unknown, not a variable.
    interp.sigtable.lookup(e, required=True)
    raise exceptions.CurryTypeError('no type for %s' % _symbol_name(e))
  else:
    from .. import expressions
    internal = isinstance(e, (CurryNodeInfo, backends.InfoTable)) \
        or type(e).__module__ == expressions.__name__
    if not internal:
      return typeof(interp, term(interp, e), defaulted)
    builder = TypedBuilder(interp)
    problem = TypedProblem(builder, builder.specs((e,)))
  if defaulted:
    problem.solve()
    return problem.defaulted_signature
  return problem.signature
