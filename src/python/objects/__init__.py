'''
Python wrappers for Curry objects.

These objects constitute the primary user interface to Curry from Python, and,
as such, merge the Python and Curry worlds.  A CurryModule, for example,
contains not only attributes for all of the Curry objects in that module, but
also special Python attributes such as __name__, __file__, and __path__, which
are needed to convince Python to treat the object as a Python module.

When the interest is to interact with Curry -- e.g., get symbols, form Curry
expressions, and evaluate Curry goals -- the objects in this module should be
used directly.  Alternatively, when the focus is on system-level activities, such
as finding submodules, getting the ICurry, and so on, these objects should be
wrapped in handle.Handle.
'''

from ..common import T_FAIL, T_CONSTR, T_FREE, T_FWD, T_CHOICE, T_FUNC, T_CTOR
from .. import icurry
from ..utility import locking
import abc, os, types, weakref

_constructor_meta = None


def _set_constructor_meta(cls):
  global _constructor_meta
  _constructor_meta = cls


__all__ = ['CurryModule', 'CurryPackage', 'CurryDataType', 'CurryNodeInfo']

# Note: artibrary symbols imported from Curry are added to Curry modules,
# risking name clashes.  Therefore, only hidden attributes are allowed here,
# and all must begin with a dot.  The exceptions are Python special names,
# which are unavoidable.
class CurryModule(types.ModuleType):
  '''
  A Python module for interfacing with Curry modules.

  This type of object is produced when Curry code is imported into Python.
  The public functions and constructors are attached as module attributes
  under their Curry names, operators included.  A name that is not a Python
  identifier, or is a Python keyword, is reached with ``getattr``.  A
  private function is reached through ``curry.symbol``, and a type through
  ``curry.type``.

  Special attributes beginning with '.' (so as not to conflict with Curry
  names) contain information used by the Curry system.  These should generally
  be accessed by other means, such as curry.symbol, curry.type, or
  curry.inspect.icurry.
  '''
  def __new__(cls, interp, imodule):
    assert not isinstance(imodule, icurry.IPackage) or cls is CurryPackage
    assert not isinstance(imodule, icurry.IModule) or cls is CurryModule
    module_type = type(cls.__name__, (cls,), {
        '__getattribute__': types.ModuleType.__getattribute__
      })
    self = types.ModuleType.__new__(module_type, imodule.name)
    setattr(self, '.icurry', imodule)
    setattr(self, '.symbols', {})
    # Public wrappers own their module; raw symbol metadata must stay weak.
    setattr(self, '.public_symbols', {})
    setattr(self, '.types', {})
    setattr(self, '.backend_handle', None)
    setattr(self, '.interp', interp)
    setattr(self, '.session', interp._session)
    setattr(self, '.version', object())
    facades = getattr(interp, '_module_facades', None)
    if facades is not None:
      facades.add(self)
    from .terms import ModuleInfo
    setattr(self, '.info', ModuleInfo(self))
    return self

  def __init__(self, interp, imodule):
    types.ModuleType.__init__(self, imodule.fullname)
    self.__file__ = imodule.filename
    self.__package__ = self.__name__.rpartition('.')[0]
    setattr(self, '.backend_handle'
      , interp.backend.find_or_create_internal_module(self)
      )

  def __repr__(self):
    return '<curry module %r>' % self.__name__

  __str__ = __repr__

  def __setattr__(self, name, value):
    object.__setattr__(self, name, value)
    if name in ('.interp', '.session', '.retired'):
      _invalidate_module_symbols(self)

  def __delattr__(self, name):
    object.__delattr__(self, name)
    if name in ('.interp', '.session', '.retired'):
      _invalidate_module_symbols(self)

  def __getattribute__(self, name):
    value = types.ModuleType.__getattribute__(self, name)
    if isinstance(value, CurryNodeInfo):
      return _read_symbol_descriptor(self, value)
    return value

  def __getattr__(self, name):
    if name.startswith('.') or name.startswith('__') and name.endswith('__'):
      raise AttributeError(name)
    symbols = getattr(self, '.symbols')
    if name in symbols:
      info = symbols[name]
      public = _read_module_symbol(self, info)
      if not getattr(info.icurry, 'is_private', False):
        # Apostrophized names can use the ordinary attribute path too.
        # Store metadata so later reads still pass through the lifetime guard.
        state = types.ModuleType.__getattribute__(self, '__dict__')
        state.setdefault(name, info)
        fast_type = (vars(type(self)).get('__getattribute__')
            is types.ModuleType.__getattribute__)
        if fast_type and vars(type(self)).get(name) is None:
          setattr(type(self), name, _make_symbol_descriptor(name, info))
      return public
    from ..exceptions import SymbolLookupError
    if name in getattr(self, '.types'):
      raise SymbolLookupError(
          "%r is a type: curry.info(%s).types[%r]" % (name, self.__name__, name)
        )
    from ..interpreter.import_ import missing_symbol_message
    raise SymbolLookupError(missing_symbol_message(self, name))

  def __getitem__(self, name):
    return getattr(self, name)



class CurryPackage(CurryModule):
  '''
  A Curry package.  Submodules are available as module attributes.
  '''
  def __init__(self, interp, imodule):
    CurryModule.__init__(self, interp, imodule)
    self.__file__ = os.path.join(self.__file__, '<virtual>')
    self.__path__ = [os.path.dirname(self.__file__)]
    self.__package__ = self.__name__

  def __repr__(self):
    return '<curry package %r>' % self.__name__

  __str__ = __repr__



class CurryDataType(object):
  '''
  Static information for a Curry data type.
  '''
  # This class wraps whatever datatype object is provided by the backend, providing
  # client interface.
  def __init__(self, datatype, constructors, icurry=None):
    self.datatype = datatype # Specific to the backend.
    self.constructors = tuple(constructors)
    self.icurry = icurry

  @property
  def name(self):
    return self.datatype.name

  @property
  def fullname(self):
    return self.icurry.fullname

  def __repr__(self):
    return '<curry type %r>' % self.name


class CurryNodeInfo(object):
  '''
  Static information for a Curry function or constructor symbol.
  '''
  # This class wraps whatever info object is provided by the backend, providing
  # client interface.
  def __init__(self, info, icurry=None, typename=None, interp=None, module=None):
    self.info = info # Specific to the backend.
    self.icurry = icurry
    self.typename = typename
    # The interpreter and the module that loaded the symbol, as weak
    # references.  The scheme of the symbol comes from the signature table of
    # the interpreter, which finds the interface through the module.
    self._interp = None if interp is None else weakref.ref(interp)
    self._module = None if module is None else weakref.ref(module)

  @property
  def name(self):
    return self.info.name

  @property
  def fullname(self):
    return self.icurry.fullname

  @property
  def interpreter(self):
    '''The interpreter that loaded this symbol, or None.'''
    return None if self._interp is None else self._interp()

  @property
  def module(self):
    '''The module object that loaded this symbol, or None.'''
    return None if self._module is None else self._module()

  @property
  def scheme(self):
    '''
    The type scheme of this symbol, a :class:`Scheme
    <curry.typecheck.Scheme>` read from the FlatCurry interface of its
    module, or None when the symbol has none.  See :mod:`curry.typecheck`.
    '''
    locking.check_entry()
    return self._get_scheme()

  def _get_scheme(self):
    interp = None if self._interp is None else self._interp()
    if interp is None:
      return None
    return interp.sigtable.lookup(self)

  @property
  def signature(self):
    '''
    The type scheme of this symbol in Curry syntax, e.g.,
    ``'Num a => a -> a -> a'``, or None when the symbol has none.
    '''
    locking.check_entry()
    return self._get_signature()

  def _get_signature(self):
    scheme = self._get_scheme()
    return None if scheme is None else str(scheme)

  # TODO: add getsource to get the Curry source.  It will require an
  # enhancement to CMC and maybe FlatCurry to generate source range
  # annotations.

  def getimpl(self):
    '''
    The implementation code of the step function as text.  See
    :func:`curry.inspect.getimpl`.
    '''
    from .. import inspect
    return inspect.getimpl(self)

  def __str__(self):
    return self.name

  def __repr__(self):
    if self.info.tag >= T_CTOR:
      return '<curry constructor %r>' % self.name
    if self.info.tag == T_FUNC:
      return '<curry function %r>' % self.name
    if self.info.tag == T_CHOICE:
      return '<curry choice>'
    if self.info.tag == T_FWD:
      return '<curry forward node>'
    if self.info.tag == T_FAIL:
      return '<curry failure>'
    if self.info.tag == T_FREE:
      return '<curry free variable>'
    if self.info.tag == T_CONSTR:
      return '<curry constraint>'
    return '<invalid curry node>'


_symbol_descriptor_class = None


def _make_symbol_descriptor(name, info, public=None, module=None):
  global _symbol_descriptor_class
  if _symbol_descriptor_class is None:
    from ..backends.cxx import curryrtbindings
    _symbol_descriptor_class = curryrtbindings._curryrtbindings._SymbolDescriptor
  if public is None:
    return _symbol_descriptor_class(name, info, _read_symbol_descriptor)
  return _symbol_descriptor_class(
      name, info, _read_symbol_descriptor, weakref.ref(public),
      getattr(module, '.session'))


def _install_symbol_descriptors(module):
  state = types.ModuleType.__getattribute__(module, '__dict__')
  module_type = type(module)
  symbols = [(name, info) for name, info in state.items()
      if isinstance(info, CurryNodeInfo)]
  if any(hasattr(module_type, name) for name, _ in symbols):
    setattr(module_type, '__getattribute__', CurryModule.__getattribute__)
    return
  for name, info in symbols:
    setattr(module_type, name, _make_symbol_descriptor(name, info))


def _read_symbol_descriptor(module, info, descriptor=None):
  state = types.ModuleType.__getattribute__(module, '__dict__')
  cached = state['.public_symbols'].get(info)
  if cached is not None:
    public, symbol, cls = cached
    if symbol._module is not module or (cls is not None and cls.symbol is not symbol):
      cached = None
    else:
      # A reset also invalidates modules removed from the registry.
      # Missing private state must use check_module's AttributeError,
      # not the dictionary's KeyError. Keep stale before reentrancy.
      try:
        live = state['.session'] is state['.interp']._session
      except KeyError:
        live = False
      if not live or state.get('.retired', False):
        from .terms import check_module
        check_module(module)
      locking.check_entry()
      if public is not cls:
        return _copy_module_value(public)
  if cached is None:
    public = _read_module_symbol(module, info)
  if descriptor is not None and type(public) is _constructor_meta:
    module_type = type(module)
    name = descriptor.name
    if vars(module_type).get(name) is descriptor:
      replacement = _make_symbol_descriptor(name, info, public, module)
      setattr(module_type, name, replacement)
      # Reset changes the session before invalidating. If it already
      # passed this descriptor, the publisher must undo the warm-up.
      if state['.session'] is not state['.interp']._session or state.get('.retired', False):
        _invalidate_module_symbols(module)
  return public


def _invalidate_module_symbols(module):
  state = types.ModuleType.__getattribute__(module, '__dict__')
  descriptor_type = _symbol_descriptor_class
  if descriptor_type is not None:
    module_type = type(module)
    for name, descriptor in tuple(vars(module_type).items()):
      if type(descriptor) is descriptor_type and descriptor.warm:
        if vars(module_type).get(name) is descriptor:
          setattr(module_type, name, _make_symbol_descriptor(name, descriptor.info))
  public = state.get('.public_symbols')
  if public is not None:
    public.clear()


def _read_module_symbol(module, info):
  from .terms import check_module
  check_module(module)
  # Private names stay on the fallback path; reuse their cached wrappers too.
  cached = getattr(module, '.public_symbols').get(info)
  if cached is not None:
    public, symbol, cls = cached
    if symbol._module is module and (cls is None or cls.symbol is symbol):
      locking.check_entry()
      return public if public is cls else _copy_module_value(public)
  from .classes import module_symbol
  return module_symbol(info, module)


def _copy_module_value(value):
  '''Keep fresh wrappers and nullary computations on a cached symbol read.'''
  result = object.__new__(type(value))
  state = value.__dict__.copy()
  if state['_fresh_computation']:
    state['_node'] = state['_node'].copy()
    if '_typed_node' in state:
      state['_typed_node'] = state['_typed_node'].copy()
  object.__setattr__(result, '__dict__', state)
  return result


def _raw_symbol(module, name):
  '''Read internal symbol metadata explicitly, without public materialization.'''
  try:
    return types.ModuleType.__getattribute__(module, '__dict__')[name]
  except KeyError:
    return getattr(module, '.symbols')[name]


def create_module_or_package(interp, icur):
  if isinstance(icur, icurry.IPackage):
    return CurryPackage(interp, icur)
  else:
    return CurryModule(interp, icur)

