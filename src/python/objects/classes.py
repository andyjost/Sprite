'''Classes for the constructors of a loaded Curry module.'''

import re
from ..exceptions import StaleError
from ..utility import locking
from ..typecheck import builder
from ..toolchain.flat2icurry import flatcurry as fc
from ..interpreter.conversions import _argument_types, _component_types, _element_type, _is_char

from .terms import (
    Char, ConstructorClass, Data, DataClass, Function, Term, Values
  , check_module, _graph_key, _unapplied_key, variable_nodes, _write_term
  , _call_symbol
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
    locking.check_entry()
    interp = getattr(module, '.interp')
    plan = builder.CallPlan.of(interp, cls.symbol)
    arity = len(plan.params) if plan is not None else cls.symbol.arity
    if args and plan is not None:
      term = _call_symbol(interp, cls.symbol, args, plan=plan)
    else:
      term = Term.from_symbol(cls.symbol._info, module)
      if args:
        term = term(*args)
      elif arity:
        return term()
    if args and all(isinstance(arg, Data) for arg in args) \
        and getattr(term, '_typeexpr', None) is not None and term._reused_nodes:
      result = object.__new__(cls)
      _write_term(result, '__dict__', {**result.__dict__, **term.__dict__})
      _write_term(result, '_value_args', tuple(args))
      _write_term(result, '_value_immutable', (plan is not None or not _newtype(cls)) and all(
          getattr(arg, '_value_immutable', False) for arg in args))
      types = plan.params if plan is not None else _argument_types(
          cls.symbol._info._get_scheme(), term._typeexpr, len(args))
      normalize = _LiteralFields(term._interp)
      # A fixed parent can still contain a polymorphic child retained by
      # this released shortcut. Such a parent must be evaluated beside a
      # literal, even though its converted fields are immutable.
      _write_term(result, '.value_normalized', len(args) == arity and all(
          normalize.safe(arg, ty) for arg, ty in zip(args, types)))
      return result
    if len(args) == arity and _values(args):
      types = plan.params if plan is not None else _argument_types(
          cls.symbol._info._get_scheme(), term._typeexpr, len(args))
      normalize = _LiteralFields(term._interp)
      # A class-constrained expression, a specialized child or an opaque
      # value needs the released whole-goal cardinality and type semantics.
      if (plan is not None or not _newtype(cls)) and not getattr(term._scheme, 'context', ()) and all(
          normalize.safe(arg, ty) for arg, ty in zip(args, types)):
        fields = tuple(normalize(arg, ty) for arg, ty in zip(args, types))
        result = object.__new__(cls)
        _write_term(result, '_value_args', fields)
        _write_term(result, '_value_immutable', normalize.immutable(fields))
        _write_term(result, '.value_normalized', True)
      else:
        value = term._interp._eval(term).one()
        if type(value) is not cls:
          # Preserve the source wrapper of an erased newtype.
          result = object.__new__(cls)
          _write_term(result, '_value_args', (value,))
          _write_term(result, '_value_immutable', False)
        else:
          result = value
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

  def __setattr__(cls, name, value):
    owner = None
    if name == 'symbol':
      symbol = getattr(cls, 'symbol', None)
      owner = getattr(symbol, '_module', None)
    type.__setattr__(cls, name, value)
    if owner is not None:
      from . import _invalidate_module_symbols
      _invalidate_module_symbols(owner)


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

from . import _set_constructor_meta
_set_constructor_meta(_ConstructorMeta)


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
    interp = getattr(cls.symbol._module, '.interp')
    setattr(cls, '.newtype', isinstance(interp.sigtable.type_decl(cls.datatype.fullname), fc.TypeNew))
  return cls.__dict__['.newtype']


class _LiteralFields:
  '''Normalize only total builtin literals beside unchanged immutable data.'''
  def __init__(self, interp):
    self.interp = interp
    self.memo = {}
    self.builtin_types = {}

  def immutable(self, value):
    pending, seen = [value], set()
    while pending:
      value = pending.pop()
      if id(value) in seen:
        continue
      seen.add(id(value))
      if isinstance(value, tuple):
        pending.extend(value)
      elif type(value) not in (bool, int, float, str) and not (
          isinstance(value, Data) and getattr(value, '_value_immutable', False)):
        return False
    return True

  def safe(self, arg, typeexpr):
    seen = set()
    pending = [(arg, typeexpr, True)]
    while pending:
      value, ty, data_allowed = pending.pop()
      key = id(value), id(ty), data_allowed
      if key in seen:
        continue
      seen.add(key)
      if data_allowed and isinstance(value, Data):
        if not (getattr(value, '.value_normalized', False)
            and getattr(value, '_value_immutable', False)
            and not _newtype(type(value))
            and getattr(value, '_typeexpr', None) == ty
            and not getattr(getattr(value, '_scheme', None), 'context', ())):
          return False
      elif not isinstance(ty, fc.TCons):
        return False
      elif type(value) is tuple:
        name = '()' if not value else '(' + ',' * (len(value) - 1) + ')'
        if ty.name != ('Prelude', name) or len(ty.args) != len(value):
          return False
        pending.extend((v, t, False) for v, t in zip(value, ty.args))
      elif type(value) is list:
        elem = _element_type(ty)
        # Even empty lists require a known builtin element type.
        if not self.builtin_type(elem):
          return False
        pending.extend((v, elem, False) for v in value)
      elif type(value) is str:
        if ty != fc.TCons(('Prelude', '[]'), [fc.TCons(('Prelude', 'Char'), [])]):
          return False
      elif type(value) is Char:
        if ty.name != ('Prelude', 'Char'):
          return False
      elif type(value) is bool:
        if ty.name != ('Prelude', 'Bool'):
          return False
      elif type(value) is int:
        if ty.name not in (('Prelude', 'Int'), ('Prelude', 'Float')):
          return False
      elif type(value) is float:
        if ty.name != ('Prelude', 'Float'):
          return False
      else:
        return False
    return True

  def builtin_type(self, ty):
    # Cache every descendant, not just the root: safe() asks about each
    # nested list's element type in the same normalization operation.
    memo = self.builtin_types
    pending = [(ty, False)]
    while pending:
      item, finish = pending.pop()
      key = id(item)
      if key in memo:
        continue
      children = None
      if isinstance(item, fc.TCons) and item.name[0] == 'Prelude':
        name = item.name[1]
        if name in ('Int', 'Float', 'Char', 'Bool') and not item.args:
          children = ()
        elif (name == '[]' and len(item.args) == 1) or (
            name == '(' + ',' * (len(item.args) - 1) + ')'
            and len(item.args) != 1):
          children = item.args
      if children is None:
        memo[key] = item, False
      elif not finish:
        pending.append((item, True))
        pending.extend((child, False) for child in children)
      else:
        memo[key] = item, all(memo[id(child)][1] for child in children)
    return memo[id(ty)][1]

  def __call__(self, arg, typeexpr):
    from ..interpreter.conversions import _TypeKeys
    if not hasattr(self, 'type_keys'):
      self.type_keys = _TypeKeys()
    def frame(value, ty):
      return (id(value), self.type_keys(ty)), value, self._steps(value, ty)
    first = frame(arg, typeexpr)
    if first[0] in self.memo:
      return self.memo[first[0]][1]
    stack = [first]
    result, ready = None, False
    while stack:
      try:
        steps = stack[-1][2]
        child, ty = steps.send(result) if ready else next(steps)
      except StopIteration as done:
        result, ready = done.value, True
        key, value, _ = stack.pop()
        self.memo[key] = value, result
      else:
        childframe = frame(child, ty)
        if childframe[0] in self.memo:
          result, ready = self.memo[childframe[0]][1], True
        else:
          stack.append(childframe)
          ready = False
    return result

  def _steps(self, arg, typeexpr):
    if isinstance(arg, Data):
      return arg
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
      return ''.join(values) if _is_char(_element_type(typeexpr)) else values
    return self._literal(arg, typeexpr)

  def _literal(self, arg, typeexpr):
    # safe() already checked these exact builtin literals and their types.
    # Evaluating another typed goal per scalar repeats construction, defaulting
    # and conversion without changing its value.
    if type(arg) in (bool, int, float, str, Char):
      if isinstance(typeexpr, fc.TCons):
        if typeexpr.name == ('Prelude', 'Float'):
          return float(arg)
        if typeexpr.name == ('Prelude', 'Char'):
          return Char(arg)
        return arg
    return self.interp._eval(Term(self.interp, arg, annotation=typeexpr)).one()


def _values(args):
  pending, seen = list(args), set()
  while pending:
    arg = pending.pop()
    if id(arg) in seen:
      continue
    seen.add(id(arg))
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
  # A deliberate rebuild must not serve classes or values from the old table.
  # Invalidate before any class is replaced, including a partial rebuild.
  from . import _invalidate_module_symbols
  _invalidate_module_symbols(module)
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
  from . import _copy_module_value
  cache = getattr(module, '.public_symbols')
  cls = getattr(module, '.info')._classes.get(info.name)
  if cls is None:
    result = Term.from_symbol(info, module)
    cache[info] = (result, getattr(result, '.symbol'), None)
    return _copy_module_value(result)
  if cls.symbol.arity:
    cache[info] = (cls, cls.symbol, cls)
    return cls
  # A nullary constructor is already in normal form. No evaluation runs.
  from ..interpreter.conversions import ToPython
  term = Term.from_symbol(info, module)
  result = ToPython(interp=term._interp)(term._node)
  _write_term(result, '__dict__', {**result.__dict__, **term.__dict__})
  _write_term(result, '.value_normalized', True)
  cache[info] = (result, getattr(result, '.symbol'), cls)
  return _copy_module_value(result)
