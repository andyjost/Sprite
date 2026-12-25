'''
Finds alias functions.

An alias is a function whose body is one call of another function on exactly
its own parameters, in order:

    f x y = g x y

The Prelude's instance methods for Int arithmetic and comparison are aliases
(i1 <= i2 = ltEqInt i1 i2; the +, -, and * wrappers).  A call of an alias
costs a rewrite step and a node that a direct call of the target does not.
The optimizer replaces such calls; see
curry.interpreter.optimize.inline_aliases.
'''
from .. import types

__all__ = [
    'ALIAS_KEY', 'alias_target', 'alias_target_of_body', 'lookup_function'
  , 'lookup_module', 'resolve_alias'
  ]

# The metadata key that names the direct target of an alias function.  A
# module loaded from its compiled form has no function bodies, so this key is
# how its aliases are known to the modules that import it.
ALIAS_KEY = 'all.alias_target'

def alias_target_of_body(ifun):
  '''
  The full name of the function that ``ifun`` is an alias of, read from its
  body, or None.  A function without a Curry body (built-in, external, or
  loaded from its compiled form) is never an alias by this test.
  '''
  block = getattr(ifun.body, 'block', None)
  if not isinstance(block, types.IBlock):
    return None
  if not isinstance(block.stmt, types.IReturn):
    return None
  call = block.stmt.expr
  if type(call) is not types.IFCall:
    return None
  if len(call.exprs) != ifun.arity:
    return None
  # The parameter bound to each variable: $k <- $0[i] binds parameter i.
  params = {}
  for decl in block.vardecls:
    if isinstance(decl, types.IFreeDecl):
      return None
  for assign in block.assigns:
    if not isinstance(assign, types.IVarAssign):
      return None
    rhs = assign.expr
    if not isinstance(rhs, types.IVarAccess):
      return None
    if rhs.vid != 0 or len(rhs.path) != 1 or assign.vid in params:
      return None
    params[assign.vid] = rhs.path[0]
  for i, expr in enumerate(call.exprs):
    if type(expr) is not types.IVar or params.get(expr.vid) != i:
      return None
  return call.symbolname

def alias_target(ifun):
  '''
  The full name of the function that ``ifun`` is an alias of, or None.  The
  answer comes from the metadata when it is there (a module loaded from its
  compiled form), else from the body.
  '''
  target = ifun.metadata.get(ALIAS_KEY)
  if target is None:
    target = alias_target_of_body(ifun)
  return target

def lookup_function(symbolname, modules):
  '''
  Finds the IFunction named by the full name ``symbolname`` among the loaded
  modules.  ``modules`` maps module names to Curry modules and packages, as
  Interpreter.modules does.  Returns None when the module is not loaded or
  has no such function.
  '''
  obj, name = _symbol_module(symbolname, modules)
  return obj.functions.get(name) if obj is not None else None

def lookup_module(modulename, modules):
  """Find a loaded module by its full registry name, then by namespace."""
  obj = modules.get(modulename)
  obj = getattr(obj, '.icurry', obj)
  if isinstance(obj, types.IModule):
    return obj
  obj = modules
  for part in modulename.split('.'):
    try:
      obj = obj[part]
    except (KeyError, TypeError):
      return None
    obj = getattr(obj, '.icurry', obj)
  return obj if isinstance(obj, types.IModule) else None

def _symbol_module(symbolname, modules):
  # Prefer the longest registered module prefix. Local symbol names can
  # contain dots, so keep the remaining suffix intact.
  parts = symbolname.split('.')
  for i in range(len(parts) - 1, 0, -1):
    obj = modules.get('.'.join(parts[:i]))
    obj = getattr(obj, '.icurry', obj)
    if isinstance(obj, types.IModule):
      return obj, '.'.join(parts[i:])
  obj = modules
  i = 0
  while not isinstance(obj, types.IModule):
    if i == len(parts):
      return None, None
    try:
      obj = obj[parts[i]]
    except (KeyError, TypeError):
      return None, None
    obj = getattr(obj, '.icurry', obj)
    i += 1
  return obj, '.'.join(parts[i:])

def resolve_alias(symbolname, modules, nargs):
  '''
  Follows aliases from the function named ``symbolname``, called with
  ``nargs`` arguments, to the function that does the work.  Returns the full
  name of that function: ``symbolname`` itself when it is not an alias, when
  its module is not loaded, or when the call is not saturated.  A chain stops
  before a target that is not loaded or that has another arity.  A chain that
  closes on itself (aliases of each other) leaves the call alone.
  '''
  return _AliasResolver(modules)(symbolname, nargs)


class _AliasResolver:
  '''Resolution memo for one pass over a module registry.

  Alias replacement may shorten a chain during the pass, but cannot change
  its endpoint. Other rewrites or additions must invalidate the changed name.
  None records a chain reaching a cycle: every caller keeps its own name.
  '''

  def __init__(self, modules):
    self.modules = modules
    self.functions = {}
    self.resolved = {}
    self.dependencies = {}
    self.dependents = {}

  def invalidate(self, name):
    '''Forget only resolutions that inspected the changed function.

    Reverse edges include stopped lookups (missing or wrong-arity targets).
    Popping each reverse entry is the visitation memo, including on cycles.
    Each affected resolution has at most two dependencies: itself and its
    direct target. Unqueried names therefore take constant expected work.
    '''
    self.functions.pop(name, None)
    pending = [name]
    while pending:
      name = pending.pop()
      for key in self.dependents.pop(name, ()):
        self.resolved.pop(key, None)
        target = self.dependencies.pop(key)
        for dependency in (key[0], target):
          users = self.dependents.get(dependency)
          if users is not None:
            users.discard(key)
            if not users:
              del self.dependents[dependency]
        pending.append(key[0])

  def lookup(self, name):
    if name not in self.functions:
      self.functions[name] = lookup_function(name, self.modules)
    return self.functions[name]

  def __call__(self, symbolname, nargs):
    ifun = self.lookup(symbolname)
    if ifun is None or ifun.arity != nargs:
      return symbolname
    name = symbolname
    path, seen = [], set()
    while (name, nargs) not in self.resolved:
      if name in seen:
        target = None
        break
      seen.add(name)
      path.append(name)
      target = alias_target(ifun)
      key = (name, nargs)
      self.dependencies[key] = target
      self.dependents.setdefault(name, set()).add(key)
      if target is not None:
        self.dependents.setdefault(target, set()).add(key)
      if target is None:
        target = name
        break
      ifun = self.lookup(target)
      if ifun is None or ifun.arity != nargs:
        target = name
        break
      name = target
    else:
      target = self.resolved[name, nargs]
    for name in path:
      self.resolved[name, nargs] = target
    return symbolname if target is None else target
