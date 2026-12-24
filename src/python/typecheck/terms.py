'''
The type terms of the engine.

A term is a FlatCurry type whose leaves may be unification variables.  The
structural nodes are the constructors of the FlatCurry reader, ``TCons`` and
``FuncType``.  A leaf is a :class:`Var`, a union-find cell that is bound once
and never rebound, or a :class:`Rigid`, a type variable of an ``exprtype``
string, which unifies with itself alone.

The pseudo constructor ``Prelude.Apply`` applies a type variable to a type.
:func:`whnf` folds an ``Apply`` whose head became a constructor, up to the
declared arity of the constructor, so that ``Apply IO Int`` reads ``IO Int``,
and writes a saturated ``(->)`` as a ``FuncType``.  :func:`zonk` resolves a
term into a FlatCurry type with ``TVar`` leaves, for the printer and for the
defaulting table.
'''
from ..utility.locking import Lock as _SpriteLock

from ..toolchain.flat2icurry import flatcurry as fc
from .sigtable import show_type
from ..utility.trampoline import trampoline
import itertools, threading

__all__ = [
    'APPLY', 'ARROW', 'Naming', 'Rigid', 'Var', 'arrow', 'free_vars'
  , 'instantiate', 'is_ground', 'occurs', 'prune', 'tcons', 'tree_size'
  , 'type_arity', 'whnf', 'zonk'
  ]

APPLY = fc.prelude('Apply')
ARROW = fc.prelude('(->)')
LIST = fc.prelude('[]')

class Var:
  '''
  A unification variable.

  Attributes:
    binding:
        The term this variable is bound to, or None.  Only the representative
        of a class is ever bound.
    kind:
        The kind the scheme declared, for messages; None for a fresh variable.
    holders:
        The specs that own this variable: literal and free-variable specs.
        The lists of two classes are merged when the classes are united.
    preds:
        The class predicates on this variable, merged in the same way.
  '''
  __slots__ = ('_parent', 'binding', 'uid', 'kind', 'holders', 'preds')
  _counter = itertools.count(1)
  _counter_lock = _SpriteLock()

  def __init__(self, kind=None):
    self._parent = None
    self.binding = None
    with Var._counter_lock:
      self.uid = next(Var._counter)
    self.kind = kind
    self.holders = []
    self.preds = []

  def find(self):
    '''The representative of this variable, with path compression.'''
    root = self
    while root._parent is not None:
      root = root._parent
    node = self
    while node is not root:
      parent = node._parent
      node._parent = root
      node = parent
    return root

  def union(self, other):
    '''Unites two unbound representatives; ``other`` becomes the root.'''
    assert self._parent is None and self.binding is None
    assert other._parent is None and other.binding is None
    if self is other:
      return
    self._parent = other
    other.holders.extend(self.holders)
    other.preds.extend(self.preds)
    self.holders = []
    self.preds = []
    if other.kind is None:
      other.kind = self.kind

  def __repr__(self):
    return '<Var %d>' % self.uid

class Rigid:
  '''
  A type variable of an ``exprtype`` string.  It is a constant to the
  unifier: it unifies with itself and with an unbound :class:`Var`, and with
  nothing else.
  '''
  __slots__ = ('name', 'source')

  def __init__(self, name, source=None):
    self.name = name
    self.source = source

  def __repr__(self):
    return '<Rigid %s>' % self.name

def tcons(name, *args):
  '''A constructor type of the Prelude, e.g., ``tcons('Maybe', a)``.'''
  return fc.TCons(fc.prelude(name), list(args))

def arrow(domain, range):
  return fc.FuncType(domain, range)

def type_arity(interp):
  '''
  A function from the qualified name of a type constructor to its declared
  arity, or None for a type without an interface entry.
  '''
  table = interp.sigtable
  cache = {}
  def arity(typename):
    if typename not in cache:
      decl = table.type_decl(typename)
      cache[typename] = None if decl is None else len(decl.typevars)
    return cache[typename]
  return arity

def prune(term):
  '''Follows the bindings of a variable to the term it stands for.'''
  while isinstance(term, Var):
    root = term.find()
    if root.binding is None:
      return root
    term = root.binding
  return term

def whnf(term, arity=None, memo=None):
  '''Prune and fold an application spine without recursion or prefix copies.'''
  term = prune(term)
  if not isinstance(term, fc.TCons):
    return term
  if term.name == ARROW and len(term.args) == 2:
    return fc.FuncType(*term.args)
  if term.name != APPLY or len(term.args) != 2:
    return term
  memo = {} if memo is None else memo
  root = term
  cached = memo.get(('head', id(root)))
  if cached is not None:
    return cached[1]
  spine = []
  uses = memo.get('uses', {})
  while isinstance(term, fc.TCons) and term.name == APPLY and len(term.args) == 2:
    cached = memo.get(('head', id(term)))
    if cached is not None:
      term = cached[1]
      break
    spine.append((term, term.args[1]))
    term = prune(term.args[0])
  if isinstance(term, fc.TCons) and term.name == ARROW and len(term.args) == 2:
    term = fc.FuncType(*term.args)
  args = None
  if isinstance(term, fc.TCons) and term.name != APPLY:
    limit = None if arity is None else arity('%s.%s' % term.name)
  for original, arg in reversed(spine):
    if args is None and isinstance(term, fc.TCons) and term.name != APPLY \
        and (limit is None or len(term.args) < limit):
      args = list(term.args)
    if args is not None and (limit is None or len(args) < limit):
      args.append(arg)
      if term.name == ARROW and len(args) == 2:
        term = fc.FuncType(*args)
        args = None
      if uses.get(id(original), 0) > 1:
        term = fc.TCons(term.name, args) if args is not None else term
        args = None
        memo['head', id(original)] = original, term
    else:
      if args is not None:
        term = fc.TCons(term.name, args)
        args = None
      term = original if term is original.args[0] else fc.TCons(APPLY, [term, arg])
      memo['head', id(original)] = original, term
      memo['head', id(term)] = term, term
  result = fc.TCons(term.name, args) if args is not None else term
  memo['head', id(root)] = root, result
  return result

def _parts(t):
  '''The subterms of a structural node, or None for a leaf.'''
  if isinstance(t, fc.FuncType):
    return (t.domain, t.range)
  if isinstance(t, fc.TCons):
    return t.args
  if isinstance(t, fc.ForallType):
    return (t.typeexpr,)
  return None

def occurs(var, term, ground=None):
  '''
  Whether the unbound variable occurs in the type graph. Retain only proven
  ground subgraphs between checks: bindings cannot introduce a variable into
  them. Unresolved subgraphs are visited once per call and never cached.
  The caller owns the identity memo and its retained type objects.
  '''
  var = var.find()
  ground = {} if ground is None else ground
  seen = set()
  stack = [(term, False)]
  while stack:
    t, ready = stack.pop()
    t = prune(t)
    if id(t) in ground:
      continue
    if isinstance(t, Var):
      if t is var:
        return True
      continue
    parts = _parts(t)
    if parts is None:
      ground[id(t)] = t
    elif ready:
      if all(id(prune(child)) in ground for child in parts):
        ground[id(t)] = t
    elif id(t) not in seen:
      seen.add(id(t))
      stack.append((t, True))
      stack.extend((child, False) for child in parts)
  return False

def free_vars(term):
  '''
  The unbound variables of a term, in the order of their first occurrence.
  A structural node is visited once (see :func:`occurs`).
  '''
  found = []
  seen = set()
  nodes = set()
  stack = [term]
  while stack:
    t = prune(stack.pop())
    if isinstance(t, Var):
      if t.uid not in seen:
        seen.add(t.uid)
        found.append(t)
      continue
    parts = _parts(t)
    if parts is not None and id(t) not in nodes:
      nodes.add(id(t))
      stack.extend(reversed(parts))
  return found

def tree_size(term, cap=None):
  '''
  The number of nodes of the type :func:`zonk` would write for ``term``: the
  size of its tree, counted over its graph, so a shared subterm is measured
  once and counted at every occurrence.  With ``cap``, a count above it is
  reported as ``cap + 1``; the walk itself costs the size of the graph.
  '''
  sizes = {}
  stack = [(term, False)]
  while stack:
    t, ready = stack.pop()
    t = prune(t)
    key = id(t)
    parts = _parts(t)
    if ready:
      size = 1 + sum(sizes[id(prune(p))] for p in parts)
      if cap is not None and size > cap:
        size = cap + 1
      sizes[key] = size
      continue
    if key in sizes:
      continue
    if parts is None:
      sizes[key] = 1
      continue
    stack.append((t, True))
    for p in parts:
      if id(prune(p)) not in sizes:
        stack.append((p, False))
  return sizes[id(prune(term))]

def is_ground(term):
  '''Whether a term holds no unbound variable and no rigid variable.'''
  stack, seen = [term], set()
  while stack:
    t = prune(stack.pop())
    if id(t) in seen:
      continue
    seen.add(id(t))
    if isinstance(t, (Var, Rigid)):
      return False
    elif isinstance(t, fc.FuncType):
      stack.append(t.domain)
      stack.append(t.range)
    elif isinstance(t, fc.TCons):
      stack.extend(t.args)
    elif isinstance(t, fc.ForallType):
      stack.append(t.typeexpr)
  return True

def instantiate(typeexpr, mapping, kinds=None):
  '''
  The term of a FlatCurry type.  ``mapping`` takes the index of a type
  variable to its :class:`Var`; a variable absent from it gets a fresh one,
  with the kind ``kinds`` gives for the index.  A nested ``ForallType``
  quantifies fresh variables for its own indices.
  '''
  return trampoline(_instantiate(typeexpr, mapping, kinds, {}))

def _instantiate(typeexpr, mapping, kinds, memo):
  key = id(typeexpr), id(mapping)
  if key not in memo:
    result = yield _instantiate_steps(typeexpr, mapping, kinds, memo)
    memo[key] = typeexpr, mapping, result
  return memo[key][2]

def _instantiate_steps(typeexpr, mapping, kinds, memo):
  if isinstance(typeexpr, fc.TVar):
    var = mapping.get(typeexpr.index)
    if var is None:
      kind = None if kinds is None else kinds.get(typeexpr.index)
      var = mapping[typeexpr.index] = Var(kind)
    return var
  if isinstance(typeexpr, fc.FuncType):
    return fc.FuncType(
        (yield _instantiate(typeexpr.domain, mapping, kinds, memo))
      , (yield _instantiate(typeexpr.range, mapping, kinds, memo))
      )
  if isinstance(typeexpr, fc.TCons):
    args = []
    for arg in typeexpr.args:
      args.append((yield _instantiate(arg, mapping, kinds, memo)))
    return fc.TCons(typeexpr.name, args)
  if isinstance(typeexpr, fc.ForallType):
    inner = dict(mapping)
    for index, kind in typeexpr.typevars:
      inner[index] = Var(kind)
    return (yield _instantiate(typeexpr.typeexpr, inner, kinds, memo))
  if isinstance(typeexpr, (Var, Rigid)):
    return typeexpr
  raise TypeError('not a type expression: %r' % (typeexpr,))

class Naming:
  '''
  Names the unbound variables of the terms it zonks, in the order of their
  first occurrence.  ``names`` maps the index of a rigid variable to its
  name, for the printer.
  '''
  def __init__(self):
    self.indices = {}
    self.leaves = {}
    self.names = {}

  def index(self, leaf):
    '''The index of an unbound or rigid variable; a new one on first use.'''
    index = self.indices.get(leaf)
    if index is None:
      index = self.indices[leaf] = len(self.leaves)
      self.leaves[index] = leaf
      if isinstance(leaf, Rigid):
        self.names[index] = leaf.name
    return index

  def leaf(self, index):
    '''The variable of an index.'''
    return self.leaves[index]

  def show(self, typeexpr, module=None):
    '''Prints a zonked type with the rigid names.'''
    return show_type(typeexpr, names=self.names, module=module)

def zonk(term, naming=None, arity=None):
  '''
  Resolves a term into a FlatCurry type.  An unbound variable becomes a
  ``TVar`` whose index ``naming`` assigns; a rigid variable too, with its
  name recorded.  ``Apply`` of a constructor is folded on the way.
  '''
  if naming is None:
    naming = Naming()
  from .defaulting import _type_uses
  return trampoline(_zonk(term, naming, arity, {'uses': _type_uses(term, prune)}))

def _zonk(term, naming, arity, memo):
  term = prune(term)
  key = id(term)
  if key not in memo:
    t = whnf(term, arity, memo)
    cached = memo.get(id(t))
    result = cached[1] if cached is not None else (yield _zonk_steps(t, naming, arity, memo))
    memo[key] = term, result
    if t is not term:
      memo[id(t)] = t, result
  return memo[key][1]

def _zonk_steps(t, naming, arity, memo):
  if isinstance(t, (Var, Rigid)):
    return fc.TVar(naming.index(t))
  if isinstance(t, fc.FuncType):
    domain = yield _zonk(t.domain, naming, arity, memo)
    range_ = yield _zonk(t.range, naming, arity, memo)
    return fc.FuncType(domain, range_)
  if isinstance(t, fc.TCons):
    args = []
    for arg in t.args:
      args.append((yield _zonk(arg, naming, arity, memo)))
    return fc.TCons(t.name, args)
  if isinstance(t, fc.ForallType):
    return fc.ForallType(t.typevars, (yield _zonk(t.typeexpr, naming, arity, memo)))
  if isinstance(t, fc.TVar):
    return t
  raise TypeError('not a type term: %r' % (t,))
