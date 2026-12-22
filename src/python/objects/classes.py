'''Classes for the constructors of a loaded Curry module.'''

import re
from ..exceptions import NoValueError, StaleError
from ..utility import locking

from .terms import (
    ConstructorClass, Data, DataClass, Function, Term, Values
  , check_module, _convert, _graph_key, _unapplied_key, variable_nodes, _write_term
  )


def constructor_term(value):
  '''Read a constructor class as its unapplied term.'''
  if isinstance(value, _ConstructorMeta):
    check_module(value.symbol.module)
    return Term.from_symbol(value.symbol._info, value.symbol.module)
  return value


class _ConstructorMeta(type):
  def __getattr__(cls, name):
    # Node builders still read the symbol metadata through a held term.
    return getattr(cls.symbol._info, name)

  def __call__(cls, *args):
    # A stale owner must fail before the term cache's reentrant-entry check.
    module = cls.symbol._module
    check_module(module)
    term = Term.from_symbol(cls.symbol._info, module)
    if args:
      term = term(*args)
    elif cls.symbol.arity:
      return term()
    if args and all(isinstance(arg, Data) and
        getattr(arg, '_value_immutable', False) for arg in args) \
        and getattr(term, '_typeexpr', None) is not None and term._reused_nodes:
      result = object.__new__(cls)
      _write_term(result, '__dict__', {**result.__dict__, **term.__dict__})
      _write_term(result, '_value_args', tuple(args))
      _write_term(result, '_value_immutable', not _newtype(cls) and all(
          getattr(arg, '_value_immutable', False) for arg in args))
      return result
    if len(args) == cls.symbol.arity and _values(args):
      # Reduce fromInt/fromRational at the field's inferred type. Existing
      # values need no evaluation, even when another field is a literal.
      # Keep the source constructor for newtypes; evaluation still erases it.
      from ..interpreter.conversions import _argument_types
      types = _argument_types(cls.symbol._info._get_scheme(), term._typeexpr, len(args))
      normalize = _LiteralFields(term._interp)
      try:
        fields = tuple(normalize(arg, ty) for arg, ty in zip(args, types))
      except NoValueError:
        # Keep the diagnostic of evaluating the enclosing constructor.
        raise NoValueError('No value found: %s' % term) from None
      result = object.__new__(cls)
      _write_term(result, '_value_args', fields)
      _write_term(result, '_value_immutable', not _newtype(cls) and normalize.immutable(fields))
      # Construction keeps literal polymorphism. Only an evaluated value
      # fixes its type, as it did before constructor classes.
      _write_term(result, '__dict__', {**result.__dict__, **term.__dict__})
      return result
    return term

  def __str__(cls): return str(constructor_term(cls))
  def __repr__(cls):
    try:
      return repr(constructor_term(cls))
    except StaleError:
      return '<Constructor %s (stale)>' % cls.__name__
  def __hash__(cls): return hash(getattr(cls, '.comparison_key'))
  def __eq__(cls, other):
    # Type comparisons, the ABC caches among them, never read a held class
    # as a Curry term: with the Prelude's tables owned by the process, a
    # class held before a reset hashes like the current one.
    if isinstance(other, _ConstructorMeta):
      return cls is other
    if not isinstance(other, Term):
      return False
    if other._session is not getattr(cls.symbol._module, '.session'):
      return False
    return getattr(cls, '.comparison_key') == _graph_key(other._node, variable_nodes(other))
  def __bool__(cls): return bool(constructor_term(cls))


def _forward(name):
  def method(cls, *args):
    return getattr(constructor_term(cls), name)(*args)
  return method


for _name in (
    '__add__', '__radd__', '__sub__', '__rsub__', '__mul__', '__rmul__'
  , '__truediv__', '__rtruediv__', '__floordiv__', '__rfloordiv__'
  , '__mod__', '__rmod__', '__neg__', '__and__', '__rand__'
  , '__choice__', '__rchoice__', '__infix__', '__rinfix__'
  ):
  setattr(_ConstructorMeta, _name, _forward(_name))


# The inspection visitor accepts constructor terms in its second slot.
from ..inspect import _isa

@_isa.when(_ConstructorMeta)
def _constructor_isa(addr, cls):
  return _isa(addr, constructor_term(cls).symbol._info)


def _newtype(cls):
  '''Whether a source constructor wrapper erases when used as a value.'''
  if not isinstance(cls, _ConstructorMeta):
    return False
  if '.newtype' not in cls.__dict__:
    from ..toolchain.flat2icurry import flatcurry as fc
    interp = getattr(cls.symbol._module, '.interp')
    setattr(cls, '.newtype', isinstance(interp.sigtable.type_decl(cls.datatype.fullname), fc.TypeNew))
  return cls.__dict__['.newtype']


class _LiteralFields:
  '''Normalize literals without evaluating the terms beside them.'''
  def __init__(self, interp):
    self.interp = interp
    self.memo = {}

  def immutable(self, value):
    pending = [value]
    while pending:
      value = pending.pop()
      if isinstance(value, tuple):
        pending.extend(value)
      elif type(value) not in (bool, int, float, str) and not (
          isinstance(value, Data) and getattr(value, '_value_immutable', False)):
        return False
    return True

  def __call__(self, arg, typeexpr):
    stack = [self._steps(arg, typeexpr)]
    result, ready = None, False
    while stack:
      try:
        child, ty = stack[-1].send(result) if ready else next(stack[-1])
      except StopIteration as done:
        result, ready = done.value, True
        stack.pop()
      else:
        stack.append(self._steps(child, ty))
        ready = False
    return result

  def _steps(self, arg, typeexpr):
    from ..expressions import typed
    from ..interpreter.conversions import _argument_types, _component_types, _element_type
    from ..toolchain.flat2icurry import flatcurry as fc
    if isinstance(arg, typed):
      arg = arg.value
    if isinstance(arg, (Data, Function, Values)):
      if _newtype(type(arg)):
        # Source newtype wrappers are immutable but are not yet in their
        # converted shape. Erase the wrapper, without evaluating its term.
        ty = _argument_types(getattr(arg, '.symbol')._info._get_scheme(), typeexpr, 1)[0]
        return (yield arg._args[0], ty)
      # A literal sibling used to force the child's class constraints at
      # evaluation. Preserve that fixed field type, even at the same graph
      # type, while the enclosing constructor keeps its source signature.
      same = getattr(arg, '_typeexpr', None) == typeexpr and not getattr(
          getattr(arg, '_scheme', None), 'context', ())
      if same and self.immutable(arg):
        return arg
      key = id(arg), fc.show(typeexpr)
      if key in self.memo:
        return self.memo[key]
      # Specialization rebuilds the typed application, but only literal
      # leaves are evaluated below.
      term = arg if same else Term(self.interp, arg, annotation=typeexpr)
      symbol = getattr(arg, '.symbol')
      if isinstance(arg, Values):
        # Values are fixed by evaluation; a compatible use keeps that type.
        fields = arg._args
        types = [fc.TCons(('Prelude', '[]'), [typeexpr.args[0]])]
      else:
        # Public lists may have been mutated since conversion. The source
        # snapshot still describes the Curry value, as evaluation did.
        fields = arg._args
        types = _argument_types(symbol._info._get_scheme(), typeexpr,
            len(fields), isinstance(arg, Function))
      converted = []
      for value, ty in zip(fields, types):
        converted.append((yield value, ty))
      converted = tuple(converted)
      result = object.__new__(type(arg))
      _write_term(result, '__dict__', {**arg.__dict__, **term.__dict__})
      # The annotated Term supplies the specialized graph and type, but
      # has no constructor metadata. Keep the constructor and snapshot its
      # normalized fields for display and later uses, independent of mutable
      # public fields.
      _write_term(result, '.symbol', symbol)
      fields = arg._args if same else tuple(
          value if isinstance(value, Term) else _convert(self.interp, value)
          for value in converted)
      _write_term(result, '_args', fields)
      _write_term(result, '_form', arg._form if same else [symbol._info, *fields])
      _write_term(result, '_value_args', converted)
      if isinstance(arg, Values):
        _write_term(result, '_items', tuple(converted[0]))
      safe = isinstance(arg, Data) and self.immutable(converted)
      _write_term(result, '_value_immutable', safe)
      if safe:
        self.memo[key] = result
      return result
    if isinstance(arg, tuple):
      values = []
      for x, t in zip(arg, _component_types(typeexpr, len(arg))):
        values.append((yield x, t))
      return tuple(values)
    if isinstance(arg, list):
      # A list of Char has the same String conversion as a literal string.
      values = []
      for x in arg:
        values.append((yield x, _element_type(typeexpr)))
      from ..interpreter.conversions import _is_char
      return ''.join(values) if _is_char(_element_type(typeexpr)) else values
    return self.interp._eval(Term(self.interp, arg, annotation=typeexpr)).one()


def _values(args):
  pending = list(args)
  while pending:
    arg = pending.pop()
    if isinstance(arg, (list, tuple)):
      pending.extend(arg)
    elif isinstance(arg, Term):
      if not isinstance(arg, (Data, Function, Values)):
        return False
    elif not isinstance(arg, (bool, int, float, str)):
      return False
  return True


def _record_fields(module):
  from ..typecheck.exprtype import icurry_filename
  from ..typecheck.sigtable import find_interface
  icy = getattr(module, '.icurry')
  text = icy.metadata.get('all.interface')
  generation = getattr(icy, '_loaded_generation', None)
  if generation is not None:
    data = generation.texts.get('.icurry')
    text = data.decode('utf-8') if data is not None else ''
  if text is None:
    path = getattr(module, '.interface_file', None)
    if path is None and icy.filename is not None:
      path = find_interface(icy.filename, module.__name__)
    if path is None:
      return {}
    try:
      with open(icurry_filename(path), encoding='utf-8') as stream:
        text = stream.read()
    except OSError:
      return {}
  # The saved Curry interface retains record labels; FlatCurry erases them.
  result = {}
  for declaration in re.findall(r'(?m)^(?:data|newtype)\s+[^;]+;', text):
    for name, body in re.findall(r"([A-Z][A-Za-z0-9_']*)\s*\{([^{}]*)\}", declaration):
      fields = re.findall(r"(?:^|,)\s*([a-z_][A-Za-z0-9_']*(?:\s*,\s*[a-z_][A-Za-z0-9_']*)*)\s*::", body)
      result[name] = tuple(n.strip() for group in fields for n in group.split(','))
  return result


class _MetadataField(property):
  '''A record field that also keeps metadata for reads through its class.'''
  def __get__(self, instance, owner=None):
    if instance is None:
      return self.class_value
    return super().__get__(instance, owner)


def build_classes(interp, module):
  '''Build once per module, before the import returns.'''
  metadata = getattr(module, '.info')
  if not getattr(module, '.types'):
    return
  metadata._fields = _record_fields(module)
  for datatype in metadata.types.values():
    # These types cross as Python data or as the result of an IO action.
    if module.__name__ == 'Prelude' and (
        datatype.name in ('Bool', 'Int', 'Float', 'Char', 'IO', '[]', '(->)')
        or datatype.name.startswith('(')
      ):
      datatype.cls = None
      continue
    datatype.cls = type(datatype.name, (DataClass,), {'__module__': module.__name__})
    for symbol in datatype.constructors:
      names = symbol.fields or tuple('_%d' % i for i in range(symbol._info.info.arity))
      attrs = {
          '__module__': module.__name__, '__match_args__': names
        , 'symbol': symbol, 'datatype': datatype
        }
      # Share the term graph's key calculation, without allocating a node.
      # Keep it now so hashing never reads a stale symbol after reset.
      attrs['.comparison_key'] = _unapplied_key(symbol._info.info)
      for index, name in enumerate(names):
        field = property(lambda self, index=index: self._value_args[index])
        if name in attrs:
          # Keep class metadata separate from the value's field.
          field = _MetadataField(field.fget, field.fset)
          field.class_value = symbol if name == 'symbol' else attrs[name]
        attrs[name] = field
      cls = _ConstructorMeta(symbol.name, (ConstructorClass, datatype.cls), attrs)
      metadata._classes[symbol.name] = cls


def module_symbol(info, module):
  '''Return the constructor class, nullary value, or ordinary term.'''
  locking.check_entry()
  cls = getattr(module, '.info')._classes.get(info.name)
  if cls is None:
    return Term.from_symbol(info, module)
  if cls.symbol.arity:
    return cls
  # A nullary constructor is already in normal form. No evaluation runs.
  from ..interpreter.conversions import ToPython
  term = Term.from_symbol(info, module)
  result = ToPython(interp=term._interp)(term._node)
  _write_term(result, '__dict__', {**result.__dict__, **term.__dict__})
  return result
