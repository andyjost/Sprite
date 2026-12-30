'''Typed Curry terms and the metadata of their names.'''
from ..utility.locking import RLock as _SpriteRLock

import builtins, threading, types
from ..typecheck.defaulting import DefaultingError
from ..typecheck.errors import ConversionError, MismatchError, ExprTypeMismatchError
from ..exceptions import StaleError
from ..expressions import typed as _TypedForm
from ..utility.locking import synchronized, entry
from ..utility import locking


from collections import ChainMap, Counter, UserString
from collections.abc import Collection, Iterator, Mapping, MappingView, Sequence
import re
from dataclasses import dataclass

from ..common import T_CTOR
from .. import exceptions
from ..typecheck import builder
from ..toolchain.flat2icurry import flatcurry as fc
from . import CurryNodeInfo, _raw_symbol
from . import definitions as _definitions
from .results import Bindings, Results

_QUALIFIER = re.compile(r"(?<![A-Za-z0-9_'.])(?:[A-Z][A-Za-z0-9_']*\.)+(?=[A-Z])")

# Only construction, conversion, type inference and state restoration write
# term storage.
# Keep the builtin writer so these paths also support slotted subclasses.
_write_term = object.__setattr__

def unqualify(text):
  return _QUALIFIER.sub('', text)

def _definition_property(field, *, datatype=False):
  @property
  @entry
  def read(self):
    return self._read(lambda item: _definitions.metadata(self._module, item, field, datatype))
  return read

class Symbol:
  '''The metadata of a function or constructor, separate from its term.'''
  def __init__(self, info, module):
    self._info = info
    self._module = module

  def _read(self, read):
    module = self._module
    check_module(module)
    try:
      return read(self._info)
    finally:
      check_module(module)

  name = property(lambda self: self._read(lambda info: info.name))
  fullname = property(lambda self: self._read(lambda info: info.fullname))
  def _set_module(self, value):
    previous = self._module
    self._module = value
    if previous is not None:
      from . import _invalidate_module_symbols
      _invalidate_module_symbols(previous)

  module = property(lambda self: self._read(lambda info: self._module), _set_module)
  kind = property(lambda self: self._read(lambda info:
      'constructor' if info.info.tag >= T_CTOR else 'function'))
  arity = property(entry(lambda self: self._read(lambda info:
      info.info.arity if info._get_scheme() is None else info._get_scheme().source_arity)))
  signature = property(entry(lambda self: self._read(lambda info:
      None if info._get_signature() is None else unqualify(info._get_signature()))))
  public = property(lambda self: self._read(lambda info: not getattr(info.icurry, 'is_private', False)))
  fields = property(lambda self: self._read(lambda info:
      getattr(self._module, '.info')._fields.get(info.name)))
  info = property(lambda self: self._read(lambda info: info.info))
  closure_digest = _definition_property('closure_digest')
  definition_digest = _definition_property('definition_digest')
  references = _definition_property('references')
  takes_dictionaries = _definition_property('takes_dictionaries')

  @property
  @entry
  def fixity(self):
    return self._read(self._fixity)

  def _fixity(self, info):
    from ..typecheck import exprtype
    interp = info.interpreter
    interface = interp.sigtable.interface(self._module.__name__)
    if interface is None:
      return None
    generation = getattr(getattr(self._module, '.icurry'), '_loaded_generation', None)
    metadata = getattr(self._module, '.info')
    with metadata._cache_lock:
      if generation is not None:
        source = generation.texts.get('.icurry', b'')
        cached = getattr(metadata, '_fixities', None)
        if cached is not None and cached[0] is generation and cached[1] is source:
          return cached[2].get(info.name)
        text = source.decode('utf-8')
      else:
        try:
          with open(exprtype.icurry_filename(interface.path), encoding='utf-8') as stream:
            text = stream.read()
        except OSError:
          return None
      index = {}
      for assoc, prec, names in re.findall(
          r'^(infixl|infixr|infix)\s+(\d+)\s+(.+?);\s*$', text, re.M
        ):
        for name in names.split(','):
          index.setdefault(name.strip().strip('`'), '%s %s' % (assoc, prec))
      if generation is not None:
        metadata._fixities = generation, source, index
      return index.get(info.name)

  def __eq__(self, other):
    return isinstance(other, Symbol) and self._info is other._info

  def __hash__(self):
    return hash(id(self._info))

  def __str__(self):
    return self.name

  def __repr__(self):
    try:
      return '<Symbol %s :: %s>' % (self.fullname, self.signature)
    except StaleError:
      return '<Symbol %s (stale)>' % self._info.fullname

class DataType:
  '''The metadata of a data type in one session.'''
  def __init__(self, datatype, module):
    self._datatype = datatype
    self._module = module

  def _read(self, read):
    module = self._module
    check_module(module)
    try:
      return read(self._datatype)
    finally:
      check_module(module)

  name = property(lambda self: self._read(lambda datatype: datatype.name))
  fullname = property(lambda self: self._read(lambda datatype: datatype.fullname))
  module = property(lambda self: self._read(lambda datatype: self._module),
      lambda self, value: setattr(self, '_module', value))
  constructors = property(lambda self: self._read(self._constructors))
  cls = property(lambda self: self._read(lambda datatype: self._cls),
      lambda self, value: setattr(self, '_cls', value))
  closure_digest = _definition_property('closure_digest', datatype=True)
  definition_digest = _definition_property('definition_digest', datatype=True)
  references = _definition_property('references', datatype=True)

  @entry
  def _constructors(self, datatype):
    metadata = getattr(self._module, '.info')
    symbols = getattr(self._module, '.symbols')
    return metadata._read(lambda current: tuple(
        current._symbol(c.name, symbols[c.name]) if c.name in symbols
        else current._symbols[c.name] for c in datatype.constructors
      ), cached=True)

  def __getattr__(self, name):
    return self._read(lambda datatype: getattr(datatype, name))

  def __eq__(self, other):
    if isinstance(other, DataType):
      other = other._datatype
    return self._datatype is other

  def __hash__(self):
    return hash(self._datatype)

class _Types(dict):
  def __missing__(self, name):
    from ..exceptions import TypeLookupError
    raise TypeLookupError('no type %r in the module' % name)

class ModuleInfo:
  '''Metadata in the module's dotted slot, outside its Curry namespace.'''
  def __init__(self, module):
    self._module = module
    self._symbols = {}
    self._types = _Types()
    self._classes = {}
    self._fields = {}
    self._terms = {}
    self._cache_lock = _SpriteRLock()

  def _read(self, read, *, cached=False):
    module = self._module
    check_module(module)
    if cached:
      with self._cache_lock:
        result = read(self)
    else:
      result = read(self)
    check_module(module)
    return result

  name = property(lambda self: self._read(lambda current: current._module.__name__))
  file = property(lambda self: self._read(ModuleInfo._file))
  compilation = property(entry(lambda self: self._read(_definitions.compilation)))
  definitions = property(entry(lambda self: self._read(_definitions.definitions)))

  def _file(self):
    source = getattr(self._module, '.source_file', None)
    if source is not None:
      return source
    icy = getattr(self._module, '.icurry')
    return None if icy.metadata.get('all.tmpd') is not None else icy.filename

  @property
  @entry
  def symbols(self):
    return self._read(ModuleInfo._symbol_cache, cached=True)

  def _symbol_cache(self):
    for name, info in getattr(self._module, '.symbols').items():
      if not name.startswith(('_impl#', '_inst#')):
        self._symbol(name, info)
    return self._symbols

  def _symbol(self, name, info):
    symbol = self._symbols.get(name)
    if symbol is None or symbol._info is not info:
      symbol = self._symbols[name] = Symbol(info, self._module)
    return symbol

  @property
  @entry
  def types(self):
    return self._read(ModuleInfo._type_cache, cached=True)

  def _type_cache(self):
    for name, datatype in getattr(self._module, '.types').items():
      if name not in self._types:
        self._types[name] = DataType(datatype, self._module)
    return self._types

class ValueList(list):
  '''A list value at the new door, including one headed by a symbol.'''

class Char(str):
  '''A Curry character, distinguished from a String.'''
  def __new__(cls, value):
    if not isinstance(value, str) or len(value) != 1:
      raise ValueError('Char takes a str of exactly one character, got %r' % (value,))
    return str.__new__(cls, value)

@dataclass(frozen=True)
class _ScalarValues(_TypedForm):
  '''An owned snapshot with no terms, variables or module dependencies.'''
  values: tuple
  kind: type
  exprtype = None

  @property
  def value(self):
    # Existing source-form readers understand typed wrappers. Expand only
    # when such a reader asks; construction uses the immutable snapshot.
    return self.forms()

  @staticmethod
  def of(value):
    if type(value) is not list or not value:
      return None
    values = tuple(value)
    kind = type(values[0])
    if kind not in (int, float, bool, Char) or any(type(v) is not kind for v in values):
      return None
    return _ScalarValues(values, kind)

  def forms(self):
    from ..expressions import typed
    annotation = {float: 'Float', bool: 'Bool', Char: 'Char'}.get(self.kind)
    return ValueList(self.values if annotation is None else
        (typed(value, annotation) for value in self.values))

class IteratorSource:
  '''The items of a held iterator, shared by its evaluations.'''
  def __init__(self, source):
    self.source = source
    self.items = []
    self.done = False
    self.record = None
    self._lock = _SpriteRLock()

  def __iter__(self):
    index = 0
    while True:
      if index == len(self.items):
        if self.done:
          return
        try:
          self.items.append(next(self.source))
        except StopIteration:
          self.done = True
          return
      yield self.items[index]
      index += 1

class _StoredSymbol:
  """Track private replacements without consulting public record fields."""

  def __get__(self, term, owner):
    if term is None:
      # This is instance metadata, not an attribute of the Term class.
      raise AttributeError('.symbol')
    return object.__getattribute__(term, '.stored_symbol')

  def __set__(self, term, symbol):
    state = object.__getattribute__(term, '__dict__')
    if '_construction_forms' in state and state['.stored_symbol'] is not symbol:
      # Public terms are immutable. A private rewrite breaks that guarantee
      # for existing parents, which can have coalesced any number of children
      # under the old symbol. Treat this session's forms as borrowed.
      if term._interp._session is term._session:
        term._interp._borrowed_forms_session = term._session
    state['.stored_symbol'] = symbol


class Term:
  '''A typed Curry expression held by Python.'''
  __match_args__ = ('symbol', 'args')
  # Record fields can shadow public metadata. Internal readers use the
  # dotted slot, which no Curry field can name, in the existing dictionary.

  def __setattr__(self, name, value):
    raise AttributeError('a Curry term is immutable')

  def __delattr__(self, name):
    raise AttributeError('a Curry term is immutable')

  def __copy__(self):
    result = object.__new__(type(self))
    _write_term(result, '__dict__', self.__dict__.copy())
    for cls in type(self).__mro__:
      for name, slot in vars(cls).items():
        if isinstance(slot, types.MemberDescriptorType):
          try:
            value = slot.__get__(self, type(self))
          except AttributeError:
            continue
          _write_term(result, name, value)
    return result

  def __reduce_ex__(self, protocol):
    import pickle
    if isinstance(self, Var):
      kind = 'free variable'
    elif isinstance(self, Function):
      kind = 'function or partial application'
    elif isinstance(self, Reference):
      kind = 'reference'
    else:
      from .. import inspect
      from ..typecheck.builder import _follow
      node = getattr(self, '_node', None)
      if node is None:
        # An uninitialized Python-only shell has no Curry ownership to
        # serialize. Preserve its existing dictionary/slot copy protocol.
        return object.__reduce_ex__(self, protocol)
      node = _follow(node)
      if inspect.isa_choice(node) or node.info.name == '?':
        kind = 'choice'
      elif node.info.is_partial:
        kind = 'function or partial application'
      else:
        kind = 'unevaluated application or function %s' % node.info.name
    raise pickle.PicklingError('cannot pickle Curry %s; evaluate to a constructor value first' % kind)

  def __setstate__(self, state):
    # Restoration is only for an empty allocation. Inspect actual slots across
    # the MRO, including hidden or name-mangled slots, without invoking getters.
    # Once state is present, the assignment/deletion guard keeps it present.
    if object.__getattribute__(self, '__dict__'):
      raise AttributeError('a Curry term is immutable')
    for cls in type(self).__mro__:
      for slot in vars(cls).values():
        if isinstance(slot, types.MemberDescriptorType):
          try:
            slot.__get__(self, type(self))
          except AttributeError:
            continue
          raise AttributeError('a Curry term is immutable')
    # Python's copy/pickle protocol restores dictionaries and slots separately.
    # Slot restoration must use the same private writer as construction.
    dictionary, slots = state if isinstance(state, tuple) else (state, {})
    if dictionary is not None:
      _write_term(self, '__dict__', {**self.__dict__, **dictionary})
    for name, value in slots.items():
      _write_term(self, name, value)

  @property
  def _signature(self):
    value = self._signature_value
    if callable(value):
      value = value()
      _write_term(self, '_signature_value', value)
    return value

  @_signature.setter
  def _signature(self, value):
    _write_term(self, '_signature_value', value)

  @property
  def _defaulted(self):
    value = self._defaulted_value
    if callable(value):
      value = value()
      _write_term(self, '_defaulted_value', value)
    return value

  @_defaulted.setter
  def _defaulted(self, value):
    _write_term(self, '_defaulted_value', value)

  @entry
  def __init__(self, interp, form, symbol=None, args=(), annotation=None,
               *, _owned_form=None, _call_plan=None):
    # Only the creating call site can hand over exclusive ownership. A copied
    # form supplied by a caller is borrowed, regardless of its Python class.
    owned = _owned_form is not None and form is _owned_form
    forms = _construction_summary(form, owned=owned)
    check_live(forms if owned else form)
    if owned and annotation is None and symbol is not None and args:
      plan = _call_plan if _call_plan is not None else builder.CallPlan.of(interp, symbol)
      node = None if plan is None else plan.build(interp, symbol, args)
      if node is not None:
        _write_term(self, '_interp', interp)
        _write_term(self, '_session', interp._session)
        _write_term(self, '_form', form)
        _write_term(self, '.symbol', symbol)
        _write_term(self, '_args', tuple(args))
        _write_term(self, '_annotation', None)
        _write_term(self, '_operator_modules', operator_modules(forms))
        _write_term(self, '_iterator_sessions', ())
        _write_term(self, '_held_vars', ())
        _write_term(self, '_free_vars', {})
        _write_term(self, '_has_refs', False)
        _write_term(self, '_construction_forms', forms)
        _write_term(self, '_node', node)
        _write_term(self, '_spec', None)
        _write_term(self, '_scheme', plan.scheme)
        _write_term(self, '_display_scheme', plan.scheme)
        _write_term(self, '_typeexpr', plan.result)
        _write_term(self, '_variable_types', ())
        _write_term(self, '_environment_types', ())
        _write_term(self, '_iterator_types', ())
        _write_term(self, '_signature', lambda: unqualify(str(plan.scheme)))
        _write_term(self, '_defaulted', lambda: unqualify(builder.show_type(plan.result)))
        _write_term(self, '_reused_nodes', True)
        builder.record_of(interp).put(node, plan.scheme, plan.result)
        _write_term(self, '__doc__', plan.doc)
        return
    _write_term(self, '_interp', interp)
    _write_term(self, '_session', interp._session)
    _write_term(self, '_form', form)
    _write_term(self, '.symbol', symbol)
    _write_term(self, '_args', tuple(args))
    _write_term(self, '_annotation', annotation)
    _write_term(self, '_operator_modules', operator_modules(forms))
    _write_term(self, '_iterator_sessions', iterator_sessions(forms))
    _write_term(self, '_held_vars', tuple(dict.fromkeys(v for v in walk_forms(forms) if isinstance(v, Var))))
    _write_term(self, '_free_vars', named_vars(forms))
    _write_term(self, '_has_refs', has_refs(forms))
    # An ascription owns the wrapper, not the child. Its summary already
    # retains a borrowed child as a live leaf.
    if type(self) is Term and (owned or isinstance(form, CurryNodeInfo)
                              or (annotation is not None and isinstance(form, Term))
                              or type(form) in (int, float, str, bool, Char)):
      _write_term(self, '_construction_forms', forms)
    if self._has_refs:
      _write_term(self, '_node', None)
      _write_term(self, '_signature', '?')
      _write_term(self, '_defaulted', None)
      return
    if annotation is None and symbol is not None and len(args) == 1 \
        and isinstance(args[0], Term) and self._unary_wrapper(args[0]):
      return
    if isinstance(form, CurryNodeInfo) and annotation is None \
        and (form._get_scheme() is None or not form._get_scheme().context):
      partial = interp.backend.fundamental_symbols.PartApplic if form.info.arity else None
      _write_term(self, '_node', interp.backend.make_node(form, partial_info=partial))
      _write_term(self, '_spec', None)
      _write_term(self, '_signature', '?' if form._get_signature() is None else unqualify(form._get_signature()))
      _write_term(self, '_defaulted', None)
      if form._get_scheme() is not None:
        original = form._get_scheme()
        _write_term(self, '_scheme', builder.Scheme('<expr>', 'expression', original.typevars,
            (), original.typeexpr, 0, 0))
        _write_term(self, '_display_scheme', original)
        _write_term(self, '_typeexpr', original.typeexpr)
        _write_term(self, '_variable_types', ())
        _write_term(self, '_environment_types', ())
        _write_term(self, '_iterator_types', ())
        _write_term(self, '_defaulted', lambda t=self._typeexpr: unqualify(builder.show_type(t)))
        _write_term(self, '_reused_nodes', True)
      _write_term(self, '__doc__', '%s :: %s' % (symbol.fullname, symbol.signature))
      return
    b = builder.TypedBuilder(interp, reuse_terms=True)
    _write_term(self, '_spec', b.specs((form,)))
    try:
      try:
        problem = builder.TypedProblem(b, self._spec, annotation)
      except exceptions.CurryTypeError:
        if not b._held:
          raise
        # Diagnose from the original form so nested argument positions
        # and the established exception sentences remain unchanged.
        b = builder.TypedBuilder(interp)
        b.reuse_terms = False
        _write_term(self, '_spec', b.specs((form,)))
        problem = builder.TypedProblem(b, self._spec, annotation)
    except ExprTypeMismatchError as err:
      if annotation is not None:
        raise
      error = MismatchError if _has_term(form) else ConversionError
      lines = err.lines
      if error is MismatchError and err.where:
        from ..typecheck.sigtable import show_type
        lines = 'type mismatch in %s: expected %s, got %s' % (
            err.where, show_type(err.expected), show_type(err.actual))
      raise error(
          lines, where=err.where, symbol=err.symbol
        , expected=err.expected, actual=err.actual, value=err.value
        ) from None
    fix_variable_types(problem)
    _write_term(self, '_signature', signature(problem, lazy=True))
    _write_term(self, '_display_scheme', problem.display_scheme)
    if not problem.frees and not problem._env_vars:
      _write_term(self, '_scheme', problem.scheme)
      naming = None
    else:
      scheme, naming = problem._make_scheme()
      _write_term(self, '_scheme', scheme)
    _write_term(self, '_variable_types', tuple((spec.payload,
        builder.terms.zonk(spec.type, naming, problem.arity)) for spec in problem.frees))
    _write_term(self, '_environment_types', tuple(builder.terms.zonk(t, naming, problem.arity)
        for t in problem._env_vars))
    _write_term(self, '_iterator_types', tuple(builder.terms.zonk(spec.elem, naming, problem.arity)
        for spec in problem.iters))
    _write_term(self, '_typeexpr', None)
    _write_term(self, '_ambiguous', getattr(problem, 'ambiguous', None))
    try:
      problem.solve()
    except DefaultingError:
      # The table applies at evaluation; the term keeps its constraints.
      b.record_predicates(problem)
      _write_term(self, '_node', b.raw_build(form))
      _write_term(self, '_defaulted', None)
    else:
      fix_variable_types(problem)
      _write_term(self, '_node', b.materialize(problem))
      _write_term(self, '_typeexpr', problem.typeexpr)
      _write_term(self, '_defaulted', lambda ty=self._typeexpr: unqualify(builder.show_type(ty)))
      builder.record_of(interp).put(self._node, problem.scheme, self._typeexpr)
    _write_term(self, '_iterator_sessions', tuple(dict.fromkeys((*self._iterator_sessions,
        *b._iterator_sessions))))
    _write_term(self, '_operator_modules', tuple(dict.fromkeys(
        (*self._operator_modules, *b.operator_modules))))
    _write_term(self, '_reused_nodes', not b._specialized)
    if isinstance(form, CurryNodeInfo) and annotation is None:
      # The raw-expression door exposes the unapplied symbol. Keep its
      # defaulted graph separately for the typed construction/eval path.
      _write_term(self, '_typed_node', self._node)
      partial = interp.backend.fundamental_symbols.PartApplic if form.info.arity else None
      _write_term(self, '_node', interp.backend.make_node(form, partial_info=partial))
    if symbol is not None:
      _write_term(self, '__doc__', '%s :: %s' % (symbol.fullname, symbol.signature))

  def _unary_wrapper(self, child):
    '''Extend a -> T a by one node and one persistent type constructor.

    No inference or traversal of the child's type is needed for this
    substitution. Type text is rendered only when the public API asks.
    '''
    if getattr(child, '_typeexpr', None) is None or getattr(child, '_scheme', None) is None:
      return False
    symbol = getattr(self, '.symbol')
    info = symbol._info
    scheme = info._get_scheme()
    if info.info.tag < T_CTOR or info.info.arity != 1 or scheme is None or scheme.context:
      return False
    t = scheme.typeexpr
    if not isinstance(t, fc.FuncType) or not isinstance(t.domain, fc.TVar) \
        or not isinstance(t.range, fc.TCons) or t.range.args != [t.domain]:
      return False
    if isinstance(self._interp.sigtable.type_decl('%s.%s' % t.range.name), fc.TypeNew):
      return False
    wrap = lambda value: fc.TCons(t.range.name, [value])
    original = child._scheme
    _write_term(self, '_scheme', builder.Scheme('<expr>', 'expression', original.typevars,
        original.context, wrap(original.typeexpr), 0, len(original.context)))
    display = child._display_scheme
    _write_term(self, '_display_scheme', builder.Scheme('<expr>', 'expression', display.typevars,
        display.context, wrap(display.typeexpr), 0, len(display.context)))
    _write_term(self, '_typeexpr', wrap(child._typeexpr))
    _write_term(self, '_variable_types', child._variable_types)
    _write_term(self, '_environment_types', child._environment_types)
    _write_term(self, '_iterator_types', child._iterator_types)
    _write_term(self, '_spec', None)
    _write_term(self, '_node', self._interp.backend.make_node(info, getattr(child, '_typed_node', child._node)))
    _write_term(self, '_signature', lambda scheme=self._display_scheme: unqualify(str(scheme)))
    _write_term(self, '_defaulted', lambda typeexpr=self._typeexpr: unqualify(builder.show_type(typeexpr)))
    _write_term(self, '_reused_nodes', True)
    builder.record_of(self._interp).put(self._node, self._scheme, self._typeexpr)
    _write_term(self, '__doc__', '%s :: %s' % (symbol.fullname, symbol.signature))
    return True

  free_vars = property(lambda self: dict(self._free_vars))

  @property
  @entry
  def args(self):
    check_term(self)
    if getattr(self, '.symbol') is not None:
      return tuple(a if isinstance(a, Term) else Term(self._interp, a) for a in self._args)
    from .. import inspect
    if inspect.isa_cons(self._node):
      return tuple(self._from_node(n) for n in self._node.successors)
    if inspect.isa_tuple(self._node):
      return tuple(self._from_node(n) for n in self._node.successors)
    return ()

  def _from_node(self, node):
    result = object.__new__(Term)
    _write_term(result, '_interp', self._interp)
    _write_term(result, '_session', self._session)
    _write_term(result, '_operator_modules', getattr(self, '_operator_modules', ()))
    _write_term(result, '_iterator_sessions', getattr(self, '_iterator_sessions', ()))
    _write_term(result, '_node', node)
    _write_term(result, '_form', node)
    _write_term(result, '.symbol', None)
    _write_term(result, '_args', ())
    _write_term(result, '_free_vars', {})
    _write_term(result, '_annotation', None)
    _write_term(result, '_signature', builder.typeof(self._interp, node))
    _write_term(result, '_defaulted', builder.typeof(self._interp, node, True))
    return result

  @classmethod
  def from_symbol(cls, info, module):
    locking.check_entry()
    metadata = getattr(module, '.info')
    name = info.name
    with metadata._cache_lock:
      check_module(module)
      held = metadata._terms.get(name)
      if held is None or getattr(held, '.symbol')._info is not info:
        sym = metadata._symbols.get(name)
        if sym is None or sym._info is not info:
          sym = metadata._symbols[name] = Symbol(info, module)
        held = None
    if held is None:
      candidate = cls(getattr(module, '.interp'), info, sym)
      scheme = info._get_scheme()
      arity = info.info.arity if scheme is None else scheme.source_arity
      _write_term(candidate, '_fresh_computation', info.info.tag < T_CTOR and arity == 0)
      with metadata._cache_lock:
        check_module(module)
        held = metadata._terms.get(name)
        if held is None or getattr(held, '.symbol')._info is not info:
          held = metadata._terms[name] = candidate
    # Native construction and copies can wait for the heap. Only cache
    # inspection/publication above holds the metadata lock.
    result = object.__new__(cls)
    _write_term(result, '__dict__', held.__dict__.copy())
    if held._fresh_computation:
      _write_term(result, '_node', held._node.copy())
      if hasattr(held, '_typed_node'):
        _write_term(result, '_typed_node', held._typed_node.copy())
    return result

  @entry
  def __call__(self, *args):
    check_live(_construction_summary(self))
    if not args:
      raise TypeError('a call needs at least one argument; %s alone is the term %s' % (self, self))
    symbol = getattr(self, '.symbol')
    if symbol is not None:
      return _call_symbol(self._interp, symbol, args, self._args)
    values = []
    for arg in args:
      values.append(_convert(self._interp, arg))
    values = tuple(values)
    apply_ = _raw_symbol(self._interp._prelude, 'apply')
    head = self
    for arg in values:
      form = [apply_, head, arg]
      head = Term(self._interp, form, _owned_form=form)
    return head

  @entry
  def __choice__(self, other):
    return choice(self._interp, self, other)

  @entry
  def __rchoice__(self, other):
    return choice(self._interp, other, self)

  @entry
  def _op(self, name, left, right):
    try:
      _convert(self._interp, left)
      _convert(self._interp, right)
    except _ContainerCycle:
      raise
    except ConversionError:
      return NotImplemented
    return self._interp._prelude[name](left, right)

  def __add__(self, other): return self._op('+', self, other)
  def __radd__(self, other): return self._op('+', other, self)
  def __sub__(self, other): return self._op('-', self, other)
  def __rsub__(self, other): return self._op('-', other, self)
  def __mul__(self, other): return self._op('*', self, other)
  def __rmul__(self, other): return self._op('*', other, self)
  def __truediv__(self, other): return self._op('/', self, other)
  def __rtruediv__(self, other): return self._op('/', other, self)
  def __floordiv__(self, other): return self._op('div', self, other)
  def __rfloordiv__(self, other): return self._op('div', other, self)
  def __mod__(self, other): return self._op('mod', self, other)
  def __rmod__(self, other): return self._op('mod', other, self)
  def __and__(self, other): return self._op('&', self, other)
  def __rand__(self, other): return self._op('&', other, self)
  @entry
  def __neg__(self): return self._interp._prelude.negate(self)

  def __infix__(self, op, other):
    return self._infix(op, other, False)

  def __rinfix__(self, op, other):
    return self._infix(op, other, True)

  @entry
  def _infix(self, op, other, reflected):
    modules = {self._interp._prelude: None}
    for value in walk_forms((self, other), construction=True):
      if isinstance(value, (Term, _TermDependencies)):
        symbol = getattr(value, '.symbol')
        if symbol is not None:
          modules[symbol.module] = None
        for module in getattr(value, '_operator_modules', ()):
          modules[module] = None
    for module in modules:
      if op in getattr(module, '.symbols'):
        try:
          _convert(self._interp, other)
        except _ContainerCycle:
          raise
        except ConversionError:
          return NotImplemented
        return module[op](other, self) if reflected else module[op](self, other)
    return NotImplemented

  def __bool__(self):
    raise TypeError('a Curry term has no truth value; evaluate it: curry.eval(t).one()')

  @entry
  def __str__(self):
    from .termshow import show
    check_live(self)
    return show(self)

  @entry
  def __repr__(self):
    try:
      return '<Term %s :: %s>' % (self, self._signature)
    except StaleError:
      return '<Term (stale)>'

  @entry
  def __eq__(self, other):
    from .classes import _ConstructorMeta
    if isinstance(other, _ConstructorMeta):
      return other == self
    if isinstance(other, Var):
      return self is other
    return isinstance(other, Term) and _graph_key(self._node, variable_nodes(self)) == _graph_key(other._node, variable_nodes(other))

  @entry
  def __hash__(self):
    return hash(_graph_key(self._node, variable_nodes(self)))

  # The old API reads symbol metadata directly until its removal task.
  def __getattr__(self, name):
    if name in ('successor', 'successors'):
      locking.check_entry()
      return getattr(self._node, name)
    try:
      symbol = object.__getattribute__(self, '.symbol')
    except AttributeError:
      raise AttributeError(name) from None
    if name == 'symbol':
      return symbol
    if symbol is not None:
      return getattr(symbol._info, name)
    raise AttributeError(name)


# A dotted instance slot is not a public class attribute for autodoc.
_stored_symbol = _StoredSymbol()
_stored_symbol.__doc__ = ':meta private:'
setattr(Term, '.symbol', _stored_symbol)


class Data(Term):
  '''A constructor value with converted arguments.'''
  args = property(lambda self: self._value_args)

  def __bool__(self):
    return True

  def __repr__(self):
    try:
      return str(self)
    except StaleError:
      return '<Data (stale)>'

  @entry
  def _compare(self, other, accepted):
    if not isinstance(other, Data):
      return NotImplemented
    from ..exceptions import CurryTypeError
    try:
      result = self._interp._eval(self._interp._prelude.compare(self, other)).one()
    except CurryTypeError:
      raise TypeError('ordering Data requires an Ord instance for its type') from None
    return getattr(result, '.symbol').name in accepted

  def __lt__(self, other): return self._compare(other, ('LT',))
  def __le__(self, other): return self._compare(other, ('LT', 'EQ'))
  def __gt__(self, other): return self._compare(other, ('GT',))
  def __ge__(self, other): return self._compare(other, ('GT', 'EQ'))


class Function(Term):
  '''A function value, including a partial constructor application.'''
  args = property(lambda self: self._value_args)

  @entry
  def __call__(self, *args):
    if not args:
      return super().__call__()
    check_live(self)
    apply_ = _raw_symbol(self._interp._prelude, 'apply')
    result = self
    for arg in args:
      result = Term(self._interp, [apply_, result, _convert(self._interp, arg)])
    return result

  def __bool__(self):
    return True

  def __repr__(self):
    try:
      return '<Function %s :: %s>' % (self, self._signature)
    except StaleError:
      return '<Function (stale)>'


class DataClass(Data):
  '''The base of the values of one loaded Curry data type.'''


class ConstructorClass(DataClass):
  '''The base of the values of one loaded Curry constructor.'''

  def __reduce_ex__(self, protocol):
    check_term(self)
    symbol = getattr(self, '.symbol')
    return _restore_constructor, (symbol._module.__name__, symbol.name,
        self._value_args, _pickle_type(self._typeexpr))

  def __copy__(self):
    check_term(self)
    return Term.__copy__(self)


@entry
def _restore_constructor(module_name, constructor_name, args, type_state=None):
  '''Resolve pickle's Curry names in the current session, never an old owner.'''
  import curry
  import pickle
  try:
    module = curry.import_(module_name)
  except exceptions.CurryError as error:
    raise pickle.UnpicklingError(
        'cannot load Curry module %s for a constructor value; make its source '
        'available on curry.path (text-only compiled modules must be supplied again)'
        % module_name) from error
  cls = getattr(module, '.info')._classes.get(constructor_name)
  if cls is None:
    raise pickle.UnpicklingError('Curry constructor %s.%s does not exist'
        % (module_name, constructor_name))
  arity = cls.symbol.arity
  if arity != len(args):
    raise pickle.UnpicklingError('Curry constructor %s.%s has arity %d; pickle has %d arguments'
        % (module_name, constructor_name, arity, len(args)))
  if type_state is None:
    raise pickle.UnpicklingError('Curry constructor pickle has no saved type')
  interp = getattr(module, '.interp')
  fields = _RestoreFields(interp)
  signature = fields.signature(cls, type_state)
  typeexpr = signature.type
  records = tuple(fields(value, ty) for value, ty in zip(args, signature.fields))
  from .classes import _newtype
  node = records[0].node if _newtype(cls) else interp.backend.make_node(
      cls.symbol._info, *(r.node for r in records))
  result = object.__new__(cls)
  _write_term(result, '_interp', interp)
  _write_term(result, '_session', getattr(module, '.session'))
  _write_term(result, '.symbol', cls.symbol)
  _write_term(result, '_node', node)
  _write_term(result, '_args', tuple(record.form for record in records))
  _write_term(result, '_form', [cls.symbol._info, *result._args])
  _write_term(result, '_value_args', args)
  _write_term(result, '_pickle_fields', records)
  _write_term(result, '_pickle_signature', signature)
  _write_term(result, '_value_immutable', False)
  _write_term(result, '.value_normalized', True)
  _write_term(result, '_free_vars', {})
  _write_term(result, '_typeexpr', typeexpr)
  _write_term(result, '_annotation', typeexpr)
  _write_term(result, '_signature', lambda: unqualify(builder.show_type(typeexpr)))
  _write_term(result, '_defaulted', lambda: unqualify(builder.show_type(typeexpr)))
  check_module(module)
  return result


def _pickle_type(root):
  '''A flat, address-free type graph; indices are local to this reduction.'''
  memo, records = {}, []
  stack = [(root, False)]
  while stack:
    ty, ready = stack.pop()
    if id(ty) in memo:
      continue
    if isinstance(ty, fc.TCons):
      tag, payload, children = 'cons', ty.name, ty.args
    elif isinstance(ty, fc.FuncType):
      tag, payload, children = 'arrow', None, (ty.domain, ty.range)
    elif isinstance(ty, fc.TVar):
      tag, payload, children = 'var', ty.index, ()
    else:
      import pickle
      raise pickle.PicklingError('cannot pickle a constructor with an unknown value type')
    if not ready:
      stack.append((ty, True))
      stack.extend((child, False) for child in reversed(children))
    else:
      memo[id(ty)] = len(records)
      records.append((tag, payload, tuple(memo[id(child)] for child in children)))
  return 1, tuple(records), memo[id(root)]


def _unpickle_type(state):
  import pickle
  version, records, root = state
  if version != 1:
    raise pickle.UnpicklingError('unsupported Curry constructor pickle version %r' % version)
  types_ = []
  for tag, payload, indices in records:
    args = [types_[index] for index in indices]
    if tag == 'cons':
      ty = fc.TCons(payload, args)
    elif tag == 'arrow':
      ty = fc.FuncType(*args)
    elif tag == 'var':
      ty = fc.TVar(payload)
    else:
      raise pickle.UnpicklingError('unknown Curry pickle type tag %r' % tag)
    types_.append(ty)
  return types_[root]


class _RestoredField:
  '''Keep a container, its native node and its immediate dependencies alive.'''
  def __init__(self, value, node, children, form, ty, type_keys):
    self.value, self.node, self.children, self.form = value, node, children, form
    self.type = ty
    self.type_keys = type_keys


class _PickleTypeKey:
  '''An identity token for one live, interned type structure.'''
  __slots__ = ('__weakref__',)


class _PickleTypeStructures:
  '''Share structural tokens, without keeping discarded schemas alive.

  This supplies _TypeKeys' interning table. Keys contain immediate child
  tokens, so hashing and equality never descend through a type graph.
  The weak values disappear when their last schema memo releases them.
  '''
  def __init__(self):
    import weakref
    self.entries = weakref.WeakValueDictionary()

  def __len__(self):
    return len(self.entries)

  def setdefault(self, key, default):
    found = self.entries.get(key)
    if found is None:
      found = self.entries[key] = _PickleTypeKey()
    return found


class _RestoredSignature:
  def __init__(self, cls, state, structures):
    from ..interpreter.conversions import _argument_types, _TypeKeys
    self.cls = cls
    self.type = _unpickle_type(state)
    self.fields = _argument_types(cls.symbol._info._get_scheme(), self.type, cls.symbol.arity)
    self.type_keys = _TypeKeys()
    self.type_keys.structures = structures


class _RestoreFields:
  '''Rebuild value containers once across pickle's constructor reductions.

  The interpreter's index is weak. Each restored constructor owns only its
  immediate field records, which own their children. Thus unrelated loads
  do not retain each other, and a live record pins its identity key's input.
  '''
  def __init__(self, interp):
    import weakref
    from ..interpreter.conversions import _TypeKeys
    self.interp = interp
    self.types = _TypeKeys()
    with interp._state_lock:
      cached = getattr(interp, '_pickle_field_cache', None)
      if cached is None or cached[0] is not interp._session:
        cached = interp._pickle_field_cache = (interp._session,
            weakref.WeakValueDictionary(), weakref.WeakValueDictionary(),
            _PickleTypeStructures())
      self.memo, self.signatures = cached[1:3]
      self.structures = cached[3]

  def signature(self, cls, state):
    key = id(cls), state
    with self.interp._state_lock:
      found = self.signatures.get(key)
    if found is None:
      found = _RestoredSignature(cls, state, self.structures)
      with self.interp._state_lock:
        self.signatures[key] = found
    self.field_types = found.type_keys
    return found

  def __call__(self, value, ty):
    import pickle
    def lookup(item, ty):
      if not isinstance(item, (list, tuple, str, Data)):
        return None
      with self.interp._state_lock:
        found = self.memo.get(id(item))
        if found is not None and found.type is not ty:
          # Fields and reductions of one signature share its traversal memo.
          # Compare canonical tokens without copying schemas between memos.
          if found.type_keys(found.type) is not self.field_types(ty):
            raise pickle.UnpicklingError('a shared Curry pickle field has incompatible types')
      return found
    found = lookup(value, ty)
    if found is not None:
      return found
    active = {id(value)}
    stack = [(value, self._steps(value, ty))]
    result, ready = None, False
    while stack:
      try:
        steps = stack[-1][1]
        item, ty = steps.send(result) if ready else next(steps)
      except StopIteration as done:
        result, ready = done.value, True
        item, _ = stack.pop()
        active.remove(id(item))
        if isinstance(item, (list, tuple, str, Data)):
          with self.interp._state_lock:
            self.memo[id(item)] = result
      else:
        result = lookup(item, ty)
        if result is not None:
          ready = True
        else:
          if id(item) in active:
            raise pickle.UnpicklingError('cannot restore a cyclic Python container as a Curry value')
          active.add(id(item))
          stack.append((item, self._steps(item, ty)))
          ready = False
    return result

  def _steps(self, value, ty):
    from ..interpreter.conversions import _element_type, _component_types
    children = []
    if isinstance(value, list):
      element = _element_type(ty)
      for item in value:
        children.append((yield item, element))
      form = ValueList(child.form for child in children)
    elif isinstance(value, tuple):
      for item, component in zip(value, _component_types(ty, len(value))):
        children.append((yield item, component))
      form = tuple(child.form for child in children)
    elif isinstance(value, (bool, float, str)):
      form = _TypedForm(value, ty)
    else:
      form = value
    children = tuple(children)
    return _RestoredField(value, self._node(value, ty, children), children, form,
                          ty, self.field_types)

  def _node(self, value, ty, children):
    import pickle
    interp = self.interp
    make = interp.backend.make_node
    prelude = interp._prelude
    name = ty.name if isinstance(ty, fc.TCons) else None
    if isinstance(value, Data):
      check_term(value)
      if self.types(value._typeexpr) == self.types(ty):
        return value._node
    elif isinstance(value, list) and name == ('Prelude', '[]'):
      node = make(_raw_symbol(prelude, 'Nil'))
      cons = _raw_symbol(prelude, 'Cons')
      for child in reversed(children):
        node = make(cons, child.node, node)
      return node
    elif isinstance(value, tuple):
      tuple_name = '()' if not value else '(' + ',' * (len(value) - 1) + ')'
      if name == ('Prelude', tuple_name) and len(ty.args) == len(children):
        return make(_raw_symbol(prelude, tuple_name), *(child.node for child in children))
    elif isinstance(value, bool) and name == ('Prelude', 'Bool'):
      return make(_raw_symbol(prelude, 'True_' if value else 'False_'))
    elif isinstance(value, Char) and name == ('Prelude', 'Char'):
      return make(_raw_symbol(prelude, 'Char'), value)
    elif isinstance(value, str) and name == ('Prelude', '[]') and ty.args \
        and isinstance(ty.args[0], fc.TCons) and ty.args[0].name == ('Prelude', 'Char'):
      return builder.scalar_list_node(interp, value, builder.CHAR)
    elif type(value) is int and name == ('Prelude', 'Int'):
      return make(_raw_symbol(prelude, 'Int'), value)
    elif type(value) in (int, float) and name == ('Prelude', 'Float'):
      return make(_raw_symbol(prelude, 'Float'), float(value))
    raise pickle.UnpicklingError('Curry pickle field %s does not match its saved type'
        % type(value).__name__)


class Values(Term, Collection):
  '''The finite multiset produced by a set function.'''
  def __len__(self): return len(self._items)
  def __iter__(self): return iter(self._items)
  def __contains__(self, value): return value in self._items
  def __bool__(self): return bool(self._items)
  def __repr__(self):
    try:
      return str(self)
    except StaleError:
      return '<Values (stale)>'

  def __eq__(self, other):
    if not isinstance(other, Values):
      return Term.__eq__(self, other)
    if len(self) != len(other):
      return False
    try:
      keys = _ValueKeys()
      return keys.counts(self) == keys.counts(other)
    except TypeError:
      # Lists and other unhashable values still match by equality alone.
      pass
    remaining = list(other)
    for item in self:
      for index, candidate in enumerate(remaining):
        if item == candidate:
          remaining.pop(index)
          break
      else:
        return False
    return not remaining

  __hash__ = None


class _ValueKeys:
  """One exact interning table for both multisets, never an expanded tuple."""
  def __init__(self):
    self.table = {}
    self.memo = {}
    self.constructors = {}

  def intern(self, key):
    return self.table.setdefault(key, len(self.table))

  def counts(self, values):
    counts = Counter()
    variables = None
    for item in values:
      if isinstance(item, float) and item != item:
        # Top-level comparison uses ==, not a dict's identity shortcut.
        counts[object()] += 1
        continue
      if not isinstance(item, (tuple, Term)):
        counts[self.intern(('scalar', item))] += 1
        continue
      stack, results = [(item, False)], []
      while stack:
        value, finish = stack.pop()
        identity = id(value)
        if finish:
          size = len(value)
          children = tuple(results[-size:]) if size else ()
          if size:
            del results[-size:]
          key = self.memo[identity] = self.intern(('tuple', children))
        elif identity in self.memo:
          key = self.memo[identity]
        elif isinstance(value, tuple):
          stack.append((value, True))
          stack.extend((child, False) for child in reversed(value))
          continue
        elif isinstance(value, Term) and not isinstance(value, (Var, Values)):
          if variables is None:
            variables = variable_nodes(values._items)
          key = self.memo[identity] = _graph_key(value._node, variables, pool=self)
        else:
          key = self.intern(('scalar', value))
        results.append(key)
      counts[results[0]] += 1
    return counts


def variable_nodes(term):
  from ..typecheck.builder import _follow
  out = {}
  for value in walk_forms(term, construction=True):
    if isinstance(value, Var):
      node = value._marker._shared(value._interp)
      if node is not None:
        out[node.id()] = id(value)
        out[_follow(node).id()] = id(value)
  return out


def _unapplied_key(info):
  '''The graph key of a symbol with no supplied arguments, without a node.'''
  if info.arity:
    # An empty partial application has two unboxed slots: the missing
    # argument count and the address of its head's info table.
    return (('node', ('partial', 2), 2),
            ('literal', int, info.arity), ('literal', int, info.address))
  return (('node', id(info), 0),)


def _graph_key(root, variables=None, *, pool=None):
  # Constructor classes compare against the same unapplied symbol without
  # needing to allocate a graph for it.
  from .. import backends
  if isinstance(root, backends.Node) and not (variables and root.id() in variables):
    if not root.info.arity:
      key = _unapplied_key(root.info)
    elif root.info.is_partial and root.info.arity == 2 \
        and root.successor(0) == root.partial_head.arity:
      key = _unapplied_key(root.partial_head)
    else:
      key = None
    if key is not None:
      return key if pool is None else pool.intern(('unapplied', key))
  return _graph_key_general(root, variables, pool=pool)


class _ConstructorKey:
  '''A postorder DAG, with sharing-independent hashes and exact equality.'''
  def __init__(self, records):
    self.records = records
    self.hash = self._fold(hash)

  def _fold(self, intern):
    ids = []
    for label, children in self.records:
      ids.append(intern((label, tuple(ids[i] for i in children))))
    return ids[-1]

  def __hash__(self):
    return self.hash

  def __eq__(self, other):
    if not isinstance(other, _ConstructorKey) or self.hash != other.hash:
      return False
    # Intern both DAGs in one table. Equal subtrees get the same integer,
    # regardless of sharing, without comparing expanded tuples or relying
    # on a hash collision being unlikely.
    table = {}
    def intern(key):
      return table.setdefault(key, len(table))
    return self._fold(intern) == other._fold(intern)


def _graph_key_general(root, variables=None, *, compress=True, pool=None):
  '''Postorder records for the first visit and for subsequent uses.

  Constructor sharing is invisible, but computation sharing is observable.
  On reuse of a constructor all computations below it have already been
  seen. Keep that version too, with references in place of computations,
  so neither version expands a shared subtree on acyclic inputs. On a
  cycle the old path-dependent traversal emits the same record format:
  a preorder reference can match even across these two cases.
  '''
  from .. import backends, inspect
  from ..backends.cxx import curryrtbindings as curryrt
  records, completed, seen, results = [], {}, {}, []
  ref_counts = {}
  # Computation references are local to one element. Only a subtree
  # containing neither computations nor their references can cross roots.
  computations = 0
  def record(label, children=()):
    if pool is not None:
      return pool.intern((label, children))
    records.append((label, children))
    return len(records) - 1

  pending = [(False, root)]
  while pending:
    leave, node = pending.pop()
    if leave:
      identity, label, size, constructor, before = node
      children = results[-size:] if size else ()
      if size:
        del results[-size:]
      first = tuple(a for a, b in children)
      if constructor:
        seen.pop(identity)
      if not compress:
        initial = repeat = record(label, first)
      elif constructor:
        later = tuple(b for a, b in children)
        repeat = record(label, later)
        initial = repeat if first == later else record(label, first)
      else:
        repeat = record(('ref', seen[identity]))
        initial = record(label, first)
      if compress:
        completed[identity] = repeat
        if pool is not None and constructor and computations == before:
          pool.constructors[identity] = repeat
      results.append((initial, repeat))
      continue
    if not isinstance(node, backends.Node):
      index = record(('literal', type(node), node))
    elif (identity := node.id()) in completed:
      index = completed[identity]
      if pool is not None and identity not in pool.constructors:
        computations += 1
    elif pool is not None and identity in pool.constructors:
      index = pool.constructors[identity]
    elif variables and identity in variables:
      index = record(('variable', variables[identity]))
    elif inspect.isa_freevar(node):
      index = record(('variable', identity))
    elif curryrt.is_handle(node.info):
      index = record(('Handle', node.successor(0)))
    elif curryrt.is_io_ref(node.info):
      index = record(('IORef', identity))
    elif identity in seen:
      if compress:
        # Seen but not completed: a back edge. Restart once with the
        # original preorder numbering, unfolding constructors along each
        # path. A reference into one ancestry cannot be reused in another.
        return _graph_key_general(root, variables, compress=False, pool=pool)
      index = record(('ref', seen[identity]))
    else:
      number = len(seen)
      children = tuple(node.successors)
      info = node.info
      head = ('partial', info.arity) if info.is_partial else id(info)
      label = ('node', head, len(children))
      constructor = inspect.isa_ctor(node)
      if not constructor:
        computations += 1
        if compress:
          # Leaving a constructor can return len(seen) to a number still
          # held by a computation. Keep its first use compatible with the
          # cyclic preorder key and distinguish each later computation.
          prior = ref_counts.get(number, 0)
          ref_counts[number] = prior + 1
          if prior:
            number = (number, prior)
      seen[identity] = number
      pending.append((True, (identity, label, len(children), constructor, computations)))
      pending.extend((False, child) for child in reversed(children))
      continue
    results.append((index, index))
  return _ConstructorKey(records) if pool is None else results[0][0]


def _has_term(value):
  pending, seen = [value], set()
  while pending:
    item = pending.pop()
    if isinstance(item, Term):
      return True
    if isinstance(item, (list, tuple)) and id(item) not in seen:
      seen.add(id(item))
      pending.extend(item)
  return False


def _call_symbol(interp, symbol, args, previous=(), plan=None):
  '''Apply a checked receiver without making an unapplied term first.'''
  values = []
  simple = plan is not None and all(
      type(arg) in (int, float, bool, Char) or
      (isinstance(arg, Term) and '_construction_forms' in arg.__dict__)
      for arg in args)
  if simple:
    # These conversions cannot call user code or fail. Compose and validate
    # their dependencies together in Term, before the plan builds any node.
    # Containers and borrowed forms keep the ordered conversion checks below.
    for arg in args:
      kind = type(arg)
      if kind in (float, bool, Char):
        annotation = {float: 'Float', bool: 'Bool', Char: 'Char'}[kind]
        values.append(_TypedForm(arg, annotation))
      else:
        values.append(arg)
  else:
    memo = {}
    for index, arg in enumerate(args, len(previous) + 1):
      try:
        values.append(_convert(interp, arg, memo))
      except ConversionError as error:
        if isinstance(error, _ContainerCycle):
          # repr(arg) can itself overflow the Python stack.
          raise
        where = 'argument %d of %s :: %s' % (
            index, symbol.fullname, symbol.signature)
        raise ConversionError('cannot convert %r at %s: %s' % (arg, where, error),
            where=where, symbol=symbol.fullname, value=arg) from None
  values = previous + tuple(values)
  form = [symbol._info, *values]
  try:
    return Term(interp, form, symbol, values, _owned_form=form, _call_plan=plan)
  except (ConversionError, MismatchError) as error:
    pattern = r'argument (\d+) of ' + re.escape(symbol.fullname) + r' :: '
    match = re.match(pattern, error.where or '')
    if match:
      index = int(match[1]) - 1
      inputs = (*previous, *args)
      if index < len(inputs):
        if isinstance(error, MismatchError) and not isinstance(inputs[index], float):
          raise
        raise _conversion_error(error, inputs[index]) from None
    raise


def _conversion_error(error, value):
  from ..typecheck.sigtable import show_type
  expected = show_type(error.expected) if error.expected is not None else None
  if expected is None:
    return error
  hint = None
  if isinstance(value, str) and not isinstance(value, Char):
    hint = 'a str is a String'
    if expected == 'Char':
      hint += '; write curry.Char(%r)' % value
  elif isinstance(value, bool):
    hint = 'a bool is a Bool'
  elif isinstance(value, int):
    hint = 'an int is a numeric literal'
    if expected == 'Bool':
      hint += '; write True or False'
  elif isinstance(value, float) and expected == 'Int':
    hint = 'a float is a Float; write an int for an Int slot'
  if hint is None:
    return error
  message = 'cannot convert %r to %s at %s: %s' % (value, expected, error.where, hint)
  symbol = error.symbol
  if symbol is None and error.where and ' of ' in error.where:
    symbol = error.where.split(' of ', 1)[1].split(' :: ', 1)[0]
  return ConversionError(message, where=error.where, symbol=symbol,
      expected=error.expected, actual=error.actual, value=value)


class _ContainerCycle(ConversionError):
  def __init__(self, active, index):
    # The ordered active map holds one incoming edge per ancestor. Render
    # only on failure; copying the path on descent would be quadratic.
    path = ['$']
    for key in (*active.values(), index):
      if isinstance(key, tuple):
        if len(key) == 1:
          path.append('.keys()[%d]' % key)
          continue
        number, name = key
        simple = type(name) in (str, float, bool, type(None)) or (
            type(name) is int and name.bit_length() <= 64)
        path.append('[%r]' % name if simple else '.values()[%d]' % number)
      elif key is not None:
        path.append('[%r]' % key)
    where = ''.join(path)
    super().__init__('cyclic Python container contains itself at ' + where, where=where)


def _convert(interp, value, memo=None):
  # Containers can be deeper than the Python call stack. Convert their
  # elements in source order and assemble tuples after their children.
  memo = {} if memo is None else memo
  active = {}
  root = [None]
  stack = [(value, root, 0, False)]
  while stack:
    value, target, index, finish = stack.pop()
    identity = id(value)
    if finish:
      converted = target[index]
      if isinstance(value, tuple):
        converted = target[index] = tuple(converted)
      memo[identity] = value, converted
      del active[identity]
    elif identity in active:
      raise _ContainerCycle(active, index)
    elif identity in memo:
      target[index] = memo[identity][1]
    elif isinstance(value, _ScalarValues):
      target[index] = value
    elif (scalars := _ScalarValues.of(value)) is not None:
      target[index] = scalars
      memo[identity] = value, scalars
    elif isinstance(value, (tuple, Sequence)) and not isinstance(value, (str, bytes)):
      if isinstance(value, tuple) and (len(value) == 1 or len(value) > 15):
        error = ConversionError('a Curry tuple has zero or 2 to 15 components')
        break
      converted = ValueList([None] * len(value))
      active[identity] = None if target is root else index
      target[index] = converted
      stack.append((value, target, index, True))
      stack.extend((child, converted, i, False)
          for i, child in zip(reversed(range(len(value))), reversed(value)))
    else:
      try:
        target[index] = _convert_leaf(interp, value)
      except ConversionError as exc:
        error = exc
        break
      # Bare iterators are streams: each occurrence consumes what remains.
      # A held IteratorSource, like a held term, still shares its source.
      if not isinstance(value, (bool, int, float, str, bytes, type(None), Iterator)) \
          and value is not anonymous:
        memo[identity] = value, target[index]
  else:
    return root[0]
  # An invalid element can contain or precede a back edge. Finish only
  # the pending container edges, without converting any more leaves.
  stack.append((value, target, None if target is root else index, False))
  for _ in _walk_construction_forms(None, unfinished=stack, active=active, converted=memo):
    pass
  raise error


def _convert_leaf(interp, value):
  from .classes import constructor_term
  value = constructor_term(value)
  from ..expressions import typed
  if value is anonymous:
    var = Var(interp)
    _write_term(var, '_anonymous', True)
    return var
  if isinstance(value, Term):
    check_live(_construction_summary(value))
    return value
  if isinstance(value, Results):
    raise ConversionError('cannot convert Results to a Curry list: write list(results)')
  choice_type = getattr(types, 'ChoiceType', ())
  if isinstance(value, choice_type):
    return choice(interp, value.lhs, value.rhs)
  if isinstance(value, Symbol):
    return Term.from_symbol(value._info, value.module)
  if value is None:
    raise ConversionError('cannot convert NoneType: write P.Nothing or P.Just(x)')
  if isinstance(value, bytes):
    raise ConversionError('cannot convert bytes: write b.decode() for the String')
  if isinstance(value, dict):
    raise ConversionError('cannot convert dict: write list(d.items())')
  if isinstance(value, str):
    return typed(value, 'Char' if isinstance(value, Char) else '[Char]')
  if isinstance(value, bool):
    return typed(value, 'Bool')
  if isinstance(value, float):
    return typed(value, 'Float')
  if isinstance(value, IteratorSource):
    return value
  if isinstance(value, Iterator):
    return IteratorSource(value)
  if isinstance(value, (int, CurryNodeInfo)):
    return value
  raise ConversionError('cannot convert %s to a Curry value' % type(value).__name__)


def term(interp, value, type=None):
  locking.check_entry()
  session = interp._session
  scalars = _ScalarValues.of(value)
  if scalars is not None:
    plans = getattr(interp, '_scalar_list_plans', None)
    if plans is None or plans[0] is not interp._session:
      plans = interp._scalar_list_plans = (interp._session, {})
    metadata = plans[1].get(scalars.kind) if type is None else None
    if metadata is not None:
      from ..utility.procfork import check
      check()
      kind = {int: builder.INT, float: builder.FLOAT,
              bool: builder.BOOL, Char: builder.CHAR}[scalars.kind]
      node = builder.scalar_list_node(interp, scalars.values, kind)
      return _from_literal_plan(interp, metadata, scalars, node)
    result = Term(interp, scalars, annotation=type, _owned_form=scalars)
    if type is None:
      plans[1][scalars.kind] = _literal_metadata(result)
    return result
  # Even a malformed tuple or an Answer can contain stale terms. Check
  # their owners before conversion, but let _convert be the sole reader
  # of user-defined sequences, including those inside lists and tuples.
  if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
    check_live(value, converting=True)
  else:
    check_live(value)
  check_refs(value)
  # An unannotated Python int keeps Num polymorphism. Cache that derivation,
  # not the node or value, and invalidate it with the interpreter session.
  integer = builtins.type(value) is int and type is None
  cached = getattr(interp, '_integer_term_plan', None) if integer else None
  if cached is not None and cached[0] is interp._session:
    node = interp.backend.make_node(_raw_symbol(interp._prelude, 'Int'), value)
    return _from_literal_plan(interp, cached[1], value, node)
  if isinstance(value, Term) and type is None:
    return value
  converted = _convert(interp, value)
  if isinstance(converted, Term) and type is None:
    return converted
  # Conversion owns the snapshot, including its nested containers. A form
  # supplied directly to Term still takes the borrowed-form path.
  owned = converted if isinstance(converted, (ValueList, tuple, _TypedForm, int)) else None
  result = Term(interp, converted, annotation=type, _owned_form=owned)
  if integer:
    metadata = _literal_metadata(result)
    with interp._state_lock:
      if interp._session is session and result._session is session:
        interp._integer_term_plan = (session, metadata)
  return result


def _literal_metadata(term):
  # Only type metadata and the empty dependency frontier survive the call.
  metadata = term.__dict__.copy()
  metadata.pop('_node')
  metadata.pop('_form')
  metadata['_spec'] = None
  return metadata


def _from_literal_plan(interp, metadata, form, node):
  result = object.__new__(Term)
  _write_term(result, '__dict__', metadata.copy())
  _write_term(result, '_form', form)
  _write_term(result, '_free_vars', {})
  _write_term(result, '_node', node)
  builder.record_of(interp).put(node, result._scheme, result._typeexpr)
  return result


class Anonymous:
  """A fresh variable at each occurrence in a term."""
  def __repr__(self):
    return 'curry.anonymous'

anonymous = Anonymous()

class Var(Term):
  """One Python object, one free variable, with a persistent static type."""
  @entry
  def __init__(self, interp, name=None, type=None):
    from ..expressions import free
    if name is not None and not re.fullmatch(r"[a-z_][A-Za-z0-9_']*", name):
      raise ValueError('%r is not a Curry variable name' % name)
    _write_term(self, 'name', name)
    _write_term(self, '_marker', free(exprtype=type))
    self._marker._var = self
    _write_term(self, '_interp', interp)
    _write_term(self, '_session', interp._session)
    _write_term(self, '_form', self._marker)
    _write_term(self, '_args', ())
    _write_term(self, '.symbol', None)
    _write_term(self, '_annotation', None)
    _write_term(self, '_free_vars', {} if name is None else {name: self})
    _write_term(self, '_signature', 'Data a => a' if type is None else type)
    _write_term(self, '_defaulted', None)
    if type is not None:
      b = builder.TypedBuilder(interp)
      builder.TypedProblem(b, b.specs((self,)))

  @property
  def _node(self):
    from ..expressions import untyped_expr
    return untyped_expr(self._interp, self._marker)

  def __eq__(self, other): return self is other
  def __hash__(self): return id(self)
  def __repr__(self):
    try:
      return str(self)
    except StaleError:
      return '<Var (stale)>'

@dataclass
class LetForm:
  body: object
  bindings: dict

class Reference(Term):
  """A binding reference, resolved only by its enclosing let."""
  @entry
  def __init__(self, interp, name):
    _write_term(self, '_interp', interp)
    _write_term(self, '_session', interp._session)
    _write_term(self, 'name', name)
    _write_term(self, '_form', self)
    _write_term(self, '_node', None)
    _write_term(self, '.symbol', None)
    _write_term(self, '_args', ())
    _write_term(self, '_annotation', None)
    _write_term(self, '_free_vars', {})
    _write_term(self, '_signature', '?')
    _write_term(self, '_defaulted', None)


class _ConstructionForms(tuple):
  """An immutable dependency frontier of records and live leaves."""
  __slots__ = ()


class _TermDependencies:
  """Structural provenance, not the result of a liveness check.

  Symbols and iterator records remain objects: their owners/dependencies can
  change. Var and externally supplied forms are never replaced by this record.
  No expression node is kept here, and no Term equality or hash is invoked.
  """
  def __init__(self, term, *, scoped=False):
    self._interp = term._interp
    self._session = term._session
    setattr(self, '.symbol', getattr(term, '.symbol'))
    self._operator_modules = getattr(term, '_operator_modules', ())
    self._iterator_sessions = getattr(term, '_iterator_sessions', ())
    self._has_refs = not scoped and term._has_refs
    self.key = (id(self._interp), id(self._session), id(getattr(self, '.symbol')),
        tuple(map(id, self._operator_modules)), tuple(map(id, self._iterator_sessions)),
        self._has_refs)


def _construction_summary(root, *, owned=False):
  """Compose the dependency frontier of the direct children of a new call.

  A stored frontier contains only dependency records and leaves. Unknown Terms
  and mutable containers remain leaves here; walk_forms will inspect their
  current contents on every use. In particular, held variables may acquire new
  dictionary owners, so they stay live objects rather than dependency records.
  Order is the original depth-first order, including the first stale diagnostic
  and named-variable identity. Equal provenance is checked only once.
  """
  from ..expressions import typed
  scoped = owned and isinstance(root, LetForm)
  if scoped:
    root = [root.body, *root.bindings.values()]
  found, seen = {}, set()
  pending = list(reversed(root)) if owned and isinstance(root, list) else [root]
  while pending:
    value = pending.pop()
    if id(value) in seen:
      continue
    seen.add(id(value))
    # Plain literals and our own literal wrappers carry no dependencies.
    # Borrowed typed forms remain opaque because their value is mutable.
    if type(value) in (int, float, str, bool, Char) or (
        owned and type(value) is typed
        and type(value.value) in (int, float, str, bool, Char)):
      continue
    if isinstance(value, _ScalarValues):
      continue
    if owned and isinstance(value, (ValueList, tuple)):
      pending.extend(reversed(value))
      continue
    if isinstance(value, Term) and '_construction_forms' in value.__dict__ \
        and getattr(value._interp, '_borrowed_forms_session', None) is not value._session:
      pending.extend(reversed(value._construction_forms))
      value = _TermDependencies(value, scoped=scoped)
    elif scoped:
      # A bound reference still depends on its session, but cannot expose
      # an unbound name to the parent. Merge that provenance like any other
      # dependency instead of nesting one summary per enclosing let.
      if isinstance(value, Reference) or isinstance(value, _TermDependencies) and value._has_refs:
        value = _TermDependencies(value, scoped=True)
      elif isinstance(value, Term) and not isinstance(value, Var):
        # A borrowed form may change. Keep its scope barrier and live reads.
        value = LetForm(value, {})
    key = (type(value), value.key if isinstance(value, _TermDependencies) else id(value))
    found.setdefault(key, value)
  return _ConstructionForms(found.values())


def walk_forms(root, *, construction=False):
  if construction:
    yield from _walk_construction_forms(root)
    return
  from ..expressions import typed
  seen = set()
  stack = [root]
  while stack:
    value = stack.pop()
    yield value
    if isinstance(value, Term):
      if id(value) in seen or isinstance(value, Reference):
        continue
      seen.add(id(value))
      if hasattr(value, '_text'):
        stack.extend(reversed(list(value._free_vars.values())))
      else:
        stack.append(value._form)
    elif isinstance(value, (list, tuple)):
      if id(value) in seen:
        continue
      seen.add(id(value))
      stack.extend(reversed(value))
    elif isinstance(value, Bindings):
      stack.extend(reversed(list(value.values())))
    elif isinstance(value, LetForm):
      stack.extend(reversed([value.body, *value.bindings.values()]))
    elif isinstance(value, typed) and not isinstance(value, _ScalarValues):
      stack.append(value.value)


def _walk_construction_forms(root, *, unfinished=None, active=None, converted=None,
                             converting=False):
  from ..expressions import typed
  # Dictionaries are not Curry inputs. Inspect only their container edges,
  # never treating their contents as terms or dependencies.
  seen, opaque = {}, {}
  active = {} if active is None else active
  leave = object()
  if unfinished is None:
    stack = [(root, None, False)]
  else:
    stack = [(leave, id(v), True) if finish else (v, i, True)
             for v, _, i, finish in unfinished]
  while stack:
    value, index, hidden = stack.pop()
    if value is leave:
      del active[index]
      continue
    if not hidden:
      yield value
    if isinstance(value, (int, float, str, bytes, bytearray, range, memoryview, UserString)):
      continue
    mapping = isinstance(value, Mapping)
    view = isinstance(value, MappingView)
    if mapping or view or isinstance(value, Sequence):
      if converting and not isinstance(value, (list, tuple, Bindings)):
        # Conversion checks these edges, including the unfinished stack
        # after a rejected mapping. No preliminary sample of a Sequence.
        continue
      identity = id(value)
      if identity in active:
        raise _ContainerCycle(active, index)
      if identity in seen or converted is not None and identity in converted:
        continue
      hidden = hidden or view or (mapping and not isinstance(value, Bindings))
      # A view can generate temporary tuples. Keep the objects alive so
      # their identities cannot be recycled during this walk.
      if hidden:
        if identity in opaque:
          continue
        opaque[identity] = value
      else:
        seen[identity] = value
      active[identity] = index
      stack.append((leave, identity, hidden))
      if mapping:
        if isinstance(value, ChainMap):
          # Resolve shadowing once instead of looking through all preceding
          # maps again for each key.
          merged = {}
          for layer in reversed(value.maps):
            merged.update(layer.items())
          value = merged
        for i, (key, child) in reversed(list(enumerate(value.items()))):
          stack.append((child, (i, key), hidden))
          stack.append((key, (i,), True))
      elif view:
        stack.extend((child, i, True) for i, child in reversed(list(enumerate(value))))
      else:
        stack.extend((child, i, hidden)
            for i, child in zip(reversed(range(len(value))), reversed(value)))
      continue
    if hidden:
      continue
    if isinstance(value, Term):
      if id(value) in seen or isinstance(value, Reference):
        continue
      seen[id(value)] = value
      if hasattr(value, '_text'):
        # Converted values can hold a forward-only Mapping (e.g. IORef).
        variables = value._free_vars
        values = variables.values()
        if type(variables) is not dict:
          values = list(values)
        stack.extend((v, None, False) for v in reversed(values))
      elif (forms := getattr(value, '_construction_forms', None)) is not None \
          and getattr(value._interp, '_borrowed_forms_session', None) is not value._session:
        stack.extend((v, None, False) for v in reversed(forms))
      else:
        stack.append((value._form, None, False))
    elif isinstance(value, LetForm):
      stack.extend((v, None, False) for v in reversed([value.body, *value.bindings.values()]))
    elif isinstance(value, typed) and not isinstance(value, _ScalarValues):
      stack.append((value.value, None, False))


def named_vars(root):
  from ..expressions import free
  from ..exceptions import CurryTypeError
  out = {}
  for value in walk_forms(root, construction=True):
    var = value if isinstance(value, Var) else getattr(value, '_var', None) if isinstance(value, free) else None
    if var is not None and var.name is not None:
      if var.name in out and out[var.name] is not var:
        raise CurryTypeError('two different variables named %r in one goal; name one differently' % var.name)
      out[var.name] = var
  return out


def check_module(module, seen=None):
  if seen is not None:
    if id(module) in seen:
      return
    seen.add(id(module))
  from ..utility.procfork import check
  check()
  interp = getattr(module, '.interp')
  name = module.__name__
  if getattr(module, '.session') is not interp._session:
    raise StaleError('module %s was held before curry.reset(); build it again from %s' % (name, name))
  if getattr(module, '.retired', False):
    raise StaleError('module %s was rolled back; import it again' % name)


def check_term(value, modules=None):
  symbol = getattr(value, '.symbol')
  if value._session is not value._interp._session:
    name = symbol._module.__name__ if symbol is not None else None
    rebuild = 'build it again' if name is None else 'build it again from %s' % name
    raise StaleError('the term%s was built before curry.reset(); %s'
        % ('' if name is None else ' of module %s' % name, rebuild))
  if symbol is not None:
    check_module(symbol._module, modules)
  for module in getattr(value, '_operator_modules', ()):
    check_module(module, modules)

  for record in getattr(value, '_iterator_sessions', ()):
    record.check()


def iterator_sessions(root):
  """The iterator sessions held by forms, including deferred sources."""
  found = {}
  for value in walk_forms(root):
    if isinstance(value, Term) or type(value) is _TermDependencies:
      for record in getattr(value, '_iterator_sessions', ()):
        found[id(record)] = record
    elif isinstance(value, IteratorSource):
      with value._lock:
        record = value.record
      if record is not None:
        found[id(record)] = record
  return tuple(found.values())


def operator_modules(root):
  """The distinct modules supplying operators to a form and its children."""
  found, checked = {}, set()
  for value in walk_forms(root):
    if isinstance(value, Term) or type(value) is _TermDependencies:
      modules = list(getattr(value, '_operator_modules', ()))
      symbol = getattr(value, '.symbol')
      if symbol is not None:
        modules.append(symbol._module)
    elif isinstance(value, CurryNodeInfo) and value.module is not None:
      modules = [value.module]
    else:
      continue
    # The frontier can mention the same owner through several children.
    # Read each once per operation, after any native construction wait.
    for module in modules:
      check_module(module, checked)
      found[module] = None
  return tuple(found)


def check_live(root, *, converting=False):
  from ..utility.procfork import check
  check()
  from . import CurryModule
  from .classes import constructor_term
  seen, modules = set(), set()
  # Recheck live owners on the dependency frontier. Borrowed forms remain
  # on it as objects, so their current contents are still inspected.
  forms = (_walk_construction_forms(root, converting=True) if converting
           else walk_forms(root, construction=True))
  for value in forms:
    if id(value) in seen:
      continue
    seen.add(id(value))
    value = constructor_term(value)
    if isinstance(value, (Term, _TermDependencies)):
      check_term(value, modules)
    elif isinstance(value, CurryModule):
      check_module(value, modules)
    elif isinstance(value, CurryNodeInfo) and value.module is not None:
      check_module(value.module, modules)


def has_refs(root):
  from ..expressions import typed
  stack, seen = [root], set()
  while stack:
    value = stack.pop()
    if isinstance(value, Reference):
      return True
    if isinstance(value, Term) or type(value) is _TermDependencies:
      if id(value) not in seen:
        seen.add(id(value))
        if hasattr(value, '_has_refs'):
          if value._has_refs:
            return True
        else:
          stack.append(value._form)
    elif isinstance(value, (list, tuple)):
      if id(value) in seen:
        continue
      seen.add(id(value))
      stack.extend(value)
    elif isinstance(value, typed) and not isinstance(value, _ScalarValues):
      stack.append(value.value)
  return False


def check_refs(root):
  from ..exceptions import CurryTypeError
  if has_refs(root):
    names = [v.name for v in walk_forms(root) if isinstance(v, Reference)]
    raise CurryTypeError('references %s need bindings in curry.let' % ', '.join(names))


def fix_variable_types(problem):
  '''Keep inferred type structure before defaulting chooses dictionaries.'''
  from ..typecheck import terms
  for spec in problem.frees:
    marker = spec.payload
    if getattr(marker, '_var', None) is not None:
      t = terms.whnf(spec.type, problem.arity)
      if not isinstance(t, terms.Var):
        # Type work stays private. Commit a compatible type under the
        # marker lock: two first uses cannot overwrite incompatible types.
        inferred = terms.zonk(t, arity=problem.arity)
        with marker._type_lock:
          previous = marker.exprtype
          if previous is not None and not isinstance(previous, str):
            from ..typecheck.unify import unify, UnifyError
            old = terms.instantiate(previous, {})
            new = terms.instantiate(inferred, {})
            try:
              unify(old, new)
            except UnifyError:
              from ..typecheck.sigtable import show_type
              raise MismatchError('type mismatch in shared free variable: expected %s, got %s'
                  % (show_type(previous), show_type(inferred))) from None
            inferred = terms.zonk(new)
          marker.exprtype = inferred
          from ..typecheck.sigtable import show_type
          _write_term(marker._var, '_signature', unqualify(show_type(inferred)))


def signature(problem, lazy=False):
  """Include Data for polymorphic free variables, as a free declaration does."""
  if not problem.frees:
    scheme, _ = problem._undefaulted()
    problem.scheme = problem.display_scheme = scheme
    return (lambda: unqualify(str(scheme))) if lazy else unqualify(str(scheme))
  from ..typecheck.instances import DATA_CLASS, Pred, NoInstance
  from ..typecheck import terms
  from ..toolchain.flat2icurry import flatcurry as fc
  from ..typecheck.errors import AmbiguousTypeError
  frees = [terms.prune(spec.type) for spec in problem.frees]
  env = problem._env_vars
  problem._env_vars = [v for v in env if all(terms.prune(v) is not fv for fv in frees)]
  try:
    problem._undefaulted()
  except AmbiguousTypeError as error:
    problem.ambiguous = error
    problem._env_vars = env
    problem._undefaulted()
  finally:
    problem._env_vars = env
  predicates = list(problem._live())
  seen = {(p.classname, id(terms.prune(p.term))) for p in predicates}
  for spec in problem.frees:
    if isinstance(terms.whnf(spec.type, problem.arity), fc.FuncType):
      continue
    try:
      residual = problem.env.reduce(Pred(DATA_CLASS, spec.type, spec))
    except NoInstance:
      continue
    for pred in residual:
      key = pred.classname, id(terms.prune(pred.term))
      if key not in seen:
        seen.add(key)
        predicates.append(pred)
  scheme, _ = problem._make_scheme(predicates)
  problem.display_scheme = scheme
  return unqualify(str(scheme))


def choice(interp, first, second, *more):
  values = (first, second, *more)
  result = values[-1]
  for value in reversed(values[:-1]):
    result = interp._prelude['?'](value, result)
  return result


def let(interp, body, bindings):
  memo = {}
  form = LetForm(_convert(interp, body, memo),
      {name: _convert(interp, value, memo) for name, value in bindings.items()})
  return Term(interp, form, _owned_form=form)


def parse(interp, text, imports=()):
  from ..interpreter import compile as compiler
  from ..exceptions import CompileError
  if not isinstance(text, str):
    raise TypeError('parse takes the text of a Curry expression')
  stmts, path = compiler.getImportSpecForExpr(interp, imports)
  try:
    func, names, module = compiler.compile_expression(interp, text, stmts, path)
  except CompileError as error:
    raise text_error(error, text, len(stmts), bool(names_in_text(text))) from None
  # A compiled expression keeps its module alive and its symbols typed even
  # after the expression compiler removes it from the session registry.
  variables = [Var(interp, name) for name in names]
  result = Term(interp, [func, *variables])
  _write_term(result, '_text', text)
  _write_term(result, '_text_module', module)
  _write_term(result, '_free_vars', dict(sorted(result._free_vars.items(), key=lambda item:
      re.search(r"(?<![A-Za-z0-9_'])%s(?![A-Za-z0-9_'])" % re.escape(item[0]), text).start())))
  return result


def names_in_text(text):
  from ..typecheck.goals import split_where_free
  return split_where_free(text)[1]


def text_error(error, text, imports, lifted):
  from ..exceptions import CompileError
  # A translation failure is Sprite's complete sentence, not a front-end report.
  from ..toolchain.flat2icurry.errors import Flat2ICurryError
  if isinstance(error, Flat2ICurryError):
    return error
  # Imports and the lifted-goal declaration precede the expression.
  report = error.report
  line, column = error.line, error.column
  if line is None or column is None:
    positions = re.findall(r':(\d+):(\d+)(?:[-:].*)?', report)
    line, column = (map(int, positions[0]) if positions else (1, 1))
  prefix_lines = imports + int(lifted)
  line = max(1, line - prefix_lines)
  if line == 1:
    from ..interpreter.compile import COMPILED_NAME
    from ..typecheck.goals import split_where_free
    _, names = split_where_free(text)
    column = max(1, column - len(COMPILED_NAME) - sum(len(n) + 1 for n in names) - 3)
  message = report.split('Error:', 1)[-1].strip().splitlines()[0]
  result = CompileError('%d:%d Error: %s' % (line, column, message))
  from ..exceptions import _diagnostic_blocks
  from ..interpreter.compile import COMPILED_NAME
  for index, (header, body) in enumerate(_diagnostic_blocks(report)):
    if index == 0 and header.endswith('Error:'):
      body = '\n'.join(body.splitlines()[1:])
    explanation = []
    for part in body.splitlines():
      if re.match(r'^\s*(?:\d+\s*)?\|', part):
        break
      explanation.append(part.replace(COMPILED_NAME, 'expression'))
    note = '\n'.join(explanation).strip('\n')
    if index:
      position = re.search(r':(\d+):(\d+).*?Error:(.*)', header)
      mapped_line = max(1, int(position[1]) - prefix_lines)
      mapped_column = int(position[2])
      if mapped_line == 1:
        from ..typecheck.goals import split_where_free
        _, names = split_where_free(text)
        mapped_column = max(1, mapped_column - len(COMPILED_NAME) - sum(len(n) + 1 for n in names) - 3)
      first = '%d:%d Error:%s' % (mapped_line, mapped_column, position[3])
      note = first + ('\n' + note if note else '')
    if note:
      result.add_note(note)
  result.report, result.line, result.column = report, line, column
  return result
