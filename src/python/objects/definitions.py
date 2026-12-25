"""Experimental identities of loaded, pre-optimization definitions."""
from collections import defaultdict
from functools import cache
import hashlib
import json
from pathlib import Path
import re
import struct
from types import MappingProxyType
from typing import NamedTuple

from .. import icurry
from ..exceptions import DefinitionUnavailableError
from ..toolchain.flat2icurry import flatcurry as fc
from ..toolchain.flat2icurry.errors import Flat2ICurryError
from ..utility.locking import RLock


class CompilationInfo(NamedTuple):
  """Experimental build and tool context, not an image producer receipt."""
  scheme: str
  build_digest: str
  route: str
  route_version: int
  frontend_version: str
  frontend_digest: str
  options: tuple[str, ...]


_SCHEME = 'sprite-definitions-sha256-draft1'
# A traversal publishes across several module caches. Never nest their locks
# in graph order. Only these metadata readers take this lock.
_lock = RLock()


def _digest(domain, *parts):
  text = json.dumps([_SCHEME, domain, *parts], ensure_ascii=True, separators=(',', ':'))
  return hashlib.sha256(text.encode('ascii')).hexdigest()


# Installed execution sources outside the C++ product cache's generator set.
# Locate them without importing the JIT or platform-specific helpers.
_BUILD_SOURCES = tuple(
    prefix + name + '.py'
    for prefix, names in (
        ('', '__init__ __main__ cache common config exceptions expressions inspect show'),
        ('backends/', '__init__ refusals'),
        ('backends/cxx/', '__init__ bytecode elf fundamental_symbols image implementation '
                          'interface jit llvmjit loader macho msvc pe tiered toolchain'),
        ('backends/cxx/curryrtbindings/', 'fingerprint'),
        ('backends/generic/', '__init__ toolchain'),
        ('backends/generic/currylib/', '__init__ prelude setfunctions stream'),
        ('backends/generic/eval/', '__init__ control evaluator'),
        ('backends/generic/graph/', '__init__ equality indexing walkexpr'),
        ('interpreter/', '__init__ compile conversions eval flags loadsave session stats'),
        ('interpreter/import_/', '__init__ load'),
        ('lib/', '__init__'),
        ('objects/', '__init__ classes definitions handle results terms termshow'),
        ('toolchain/', '__init__ _analysisproducts _curry2icurry _destination _filenames '
                       '_findcurry _frontend _interfaces _interfaceview _makecurry _mergecurry '
                       '_preprocessor _productcache _productlock _str2module _system plans'),
        ('toolchain/flat2icurry/', '__init__ __main__ bindingopt casecompletion caselifting compiler '
                                   'elimnewtype errors flatcurry icurrytypes interfaces rewrite '
                                   'setlift terms'),
        ('tools/', '__init__ cleancurry entrypoints evaluation make utility'),
        ('tools/repl/', '__init__ __main__ commands options repl resolve'),
        ('typecheck/', '__init__ builder defaulting engine errors exprtype goals instances '
                       'serialize sigtable stream terms unify'),
        ('utility/', '__init__ binding breakpoint curryname encoding filesys fmap formatting '
                     'locking procfork proptree shared showflags strings trampoline unionfind '
                     'visitation windowsjob'),
        ('utility/readcurry/', '__init__ compare_ lex parse_ show_ types'),
    )
    for name in names.split())


@cache
def _build_digest():
  from .. import config
  from ..backends.cxx import curryrtbindings, toolchain
  from ..backends.cxx.curryrtbindings import _curryrtbindings
  hashes = []
  try:
    package = Path(__file__).parent.parent
    paths = [config.curryrt_lib(), _curryrtbindings.__file__, curryrtbindings.__file__]
    paths.extend(package / source for source in _BUILD_SOURCES)
    bitcode = config.jit_bitcode()
    if bitcode is not None:  # Builds without clang can omit the JIT helpers.
      paths.append(bitcode)
    for path in paths:
      with open(path, 'rb') as stream:
        hashes.append(hashlib.file_digest(stream, 'sha256').hexdigest())
    return _digest('build', hashes, toolchain.generator_digest())
  except OSError as exc:
    raise DefinitionUnavailableError('cannot identify the installed Sprite build') from exc


def compilation(info):
  from .. import cache as inputs, config
  with _lock:
    if not hasattr(info, '_compilation'):
      route = config.curry2icurry_tool()
      info._compilation = CompilationInfo(
          _SCHEME, _build_digest(), route, inputs.route_version(),
          config.frontend_version(), inputs.frontend_digest(route), ())
    return info._compilation


def _ordered(strings):
  """Lexical order in linear text work, even for large components/fanouts."""
  result = []
  stack = [(list(strings), 0)]
  while stack:
    group, depth = stack.pop()
    if len(group) <= 64:
      result.extend(sorted(group))
      continue
    buckets = defaultdict(list)
    for text in group:
      if depth == len(text):
        result.append(text)
      else:
        buckets[text[depth]].append(text)
    # Only the alphabet is sorted, not the (unbounded) number of keys.
    stack.extend((buckets[c], depth + 1) for c in sorted(buckets, reverse=True))
  return tuple(result)


def _record(root, rename=None, types=None):
  """Flat preorder with field names and sequence lengths framing children.

  The readers supply syntax trees, not runtime graphs. Keep this flat even
  for the JSON encoder: literal lists can be deeply nested ICurry calls.
  """
  variables = {0: 0} if isinstance(root, icurry.IFunction) else {}
  tokens = []
  pending = [(None, root)]
  while pending:
    field, value = pending.pop()
    if field == 'vid' or field == 'index':
      value = variables.setdefault(value, len(variables))
    elif field == 'typevars':
      # Old interfaces have bare indices, newer ones (index, kind).
      value = [(variables.setdefault(v[0], len(variables)), v[1])
               if isinstance(v, tuple) else variables.setdefault(v, len(variables))
               for v in value]
    if isinstance(value, icurry.IObject):
      fields = {k: v for k, v in value.dict().items()
                if not k.startswith('_') and k not in ('metadata', 'filename', 'modulename')}
      if isinstance(value, icurry.IFunction):
        fields['fullname'] = rename(value.fullname)
      elif isinstance(value, (icurry.ICall, icurry.IConsBranch)):
        fields['symbolname'] = rename(value.symbolname, reference=True)
      tokens.append([type(value).__name__, *fields])
      pending.extend(reversed(fields.items()))
    elif isinstance(value, fc.Term):
      if types is not None and isinstance(value, fc.TCons) and value.name != fc.prelude('Apply'):
        types.add('.'.join(value.name))
      tokens.append([value._name_, *value._fields_])
      pending.extend(zip(reversed(value._fields_), reversed(value._args_)))
    elif isinstance(value, (tuple, list)):
      tokens.append(['sequence', len(value)])
      pending.extend((None, child) for child in reversed(value))
    elif isinstance(value, float):
      tokens.append(['binary64', struct.pack('>d', value).hex()])
    elif isinstance(value, int) and value.bit_length() > 64:
      tokens.append(['integer', hex(value)])
    else:
      tokens.append(value)
  return tokens


_PORT = re.compile(r'(?:SET0|CASE|COMPLEXCASE|LET|FREE)[0-9]+')
_LIFT = re.compile(r'_#(?:lambda[0-9]*|selFP[0-9]+#.+)')


def _parent(function, interface):
  """One generation step. A suffix by itself is never an ownership claim."""
  if not function.is_private:
    return None
  name = function.fullname
  prefix, _, suffix = name.rpartition('_')
  if _PORT.fullmatch(suffix) and name not in interface:
    # The port skips collisions with original functions. Its additions do
    # not occur in the front end's interface, even among private functions.
    return prefix
  prefix, _, suffix = name.rpartition('.')
  if _LIFT.fullmatch(suffix):
    return prefix
  if suffix.isdecimal():  # enclosing.local.N
    return prefix.rpartition('.')[0]


def _owners(functions, interface):
  parents = {}
  for name, function in functions.items():
    parent = _parent(function, interface)
    if parent in functions:
      parents[name] = parent
  # Each step shortens the name. Compress even deeply nested helper chains.
  owners = {}
  for name in parents:
    path = []
    while name in parents and name not in owners:
      path.append(name)
      name = parents[name]
    owner = owners.get(name, name)
    for child in path:
      owners[child] = owner
  return owners


def _instance_head(name):
  # The first type atom follows the class in both Dictionary.typeId and
  # the legacy head-only spelling. Tuple, list and arrow atoms omit Prelude.
  if name.startswith('_impl#'):
    name = name.split('#', 2)[-1]
  elif name.startswith('_inst#'):
    name = name[6:]
  else:
    return None
  atom = name.partition('#')[2].partition('#')[0]
  return 'Prelude.' + atom if atom.startswith(('(', '[')) else atom


class _Node:
  """One function or declaration. Edges are resolved only for a roll-up."""
  closure_digest = None

  def __init__(self, index, digest, symbols, types=()):
    self.index = index
    self.definition_digest = digest
    self.symbols = symbols
    self.types = types
    self.references = _ordered(symbols | types if types else symbols)

  def edges(self):
    for name in self.symbols:
      yield self.index.resolve(name).symbol(name)
    for name in self.types:
      yield self.index.resolve(name).datatype(name)


class _Index:
  """The companion files and lazy records of one module object."""
  definitions = None

  def __init__(self, module):
    from .. import inspect
    self.module = module
    generation = getattr(getattr(module, '.icurry'), '_loaded_generation', None)
    try:
      icy = inspect.geticurry(module)
      if (generation is None or not getattr(icy, '_source_digest', None)
          or icy._source_digest != generation.product_digest('.icy')
          or any(map(inspect._is_placeholder, icy.functions.values()))):
        raise DefinitionUnavailableError('no verified ICurry for ' + module.__name__)
      interface = fc.read(generation.texts['.fint'].decode('utf-8'))
      if not isinstance(interface, fc.Prog) or interface.name != icy.fullname:
        raise DefinitionUnavailableError('no matching interface for ' + module.__name__)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, Flat2ICurryError) as exc:
      raise DefinitionUnavailableError('missing or changed text for ' + module.__name__) from exc
    self.imports = dict(generation.imports)
    self.functions = {f.fullname: f for f in icy.functions.values()}
    self.datatypes = {t.fullname: t for t in icy.types.values()}
    self.constructors = {c.fullname: t.fullname for t in icy.types.values()
                         for c in t.constructors}
    self.signatures = {'.'.join(f.name): f.typeexpr for f in interface.functions}
    self.declarations = {'.'.join(t.name): t for t in interface.types}
    self.owners = _owners(self.functions, self.signatures)
    self.instances = defaultdict(set)
    for name, f in self.functions.items():
      if name not in self.owners:
        head = _instance_head(f.name)
        if head in self.declarations:
          self.instances[head].add(name)
    self.nodes = {}
    self.data = {}

  def resolve(self, name):
    if name in self.functions or name in self.constructors or name in self.declarations:
      return self
    # Split at the module boundary, not at dots inside lifted or dictionary
    # names. Only the exact generation captured at import can supply text.
    match = re.match(r"(?:[A-Z][\w']*\.)+", name)
    prefix = match[0][:-1] if match else None
    generation = self.imports.get(prefix)
    module = getattr(self.module, '.interp').modules.get(prefix)
    if generation is None or getattr(getattr(module, '.icurry', None),
                                     '_loaded_generation', None) is not generation:
      raise DefinitionUnavailableError('cannot resolve ' + name)
    return _index(module)

  def symbol(self, name):
    if name in self.constructors:
      return self.datatype(self.constructors[name])
    if name not in self.functions:
      raise DefinitionUnavailableError('no ICurry function ' + name)
    if name not in self.nodes:
      owner = self.owners.get(name, name)
      if owner not in self.nodes:
        self._group(owner)
      if name not in self.nodes:
        # No path from the apparent owner: retain the original name.
        self._group(name)
    return self.nodes[name]

  def _group(self, owner):
    # Allocate a number before visiting a body, including for recursive
    # helpers. Scan the owner first, then helpers in discovery order.
    queue = [owner]
    numbers = {}
    records = {}

    def rename(name, reference=False):
      if reference:
        refs.add(name)
      if self.owners.get(name) == owner:
        if name not in numbers:
          numbers[name] = len(numbers)
          queue.append(name)
        return (owner, numbers[name])
      return name

    for name in queue:
      function = self.functions[name]
      refs = set()
      text = _record(function, rename)
      build = _build_digest() if function.is_external or function.is_builtin else None
      digest = _digest('function', text, build)
      types = set()
      if name in self.signatures:
        _record(self.signatures[name], types=types)
      records[name] = _Node(self, digest, refs, types)
    if numbers:
      records[owner].definition_digest = _digest(
          'owner', [node.definition_digest for node in records.values()])
    self.nodes.update(records)

  def datatype(self, name):
    if name not in self.data:
      if name not in self.declarations or name not in self.datatypes:
        raise DefinitionUnavailableError('no declaration for ' + name)
      types = set()
      declaration = [_record(self.datatypes[name]), _record(self.declarations[name], types=types)]
      symbols = self.instances[name]
      instances = []
      for symbol in _ordered(symbols):
        scheme = None
        if self.functions[symbol].name.startswith('_inst#'):
          if symbol not in self.signatures:
            raise DefinitionUnavailableError('no instance scheme for ' + symbol)
          scheme = _record(self.signatures[symbol])
        instances.append([symbol, scheme, self.symbol(symbol).definition_digest])
      self.data[name] = _Node(self, _digest('type', declaration, instances), symbols, types)
    return self.data[name]


def _index(module):
  info = getattr(module, '.info')
  if not hasattr(info, '_definition_index'):
    info._definition_index = _Index(module)
  return info._definition_index


def definitions(info):
  from .terms import Symbol
  with _lock:
    index = _index(info._module)
    if index.definitions is None:
      symbols = getattr(info._module, '.symbols')
      try:
        index.definitions = MappingProxyType({
            name: Symbol(symbols[f.name], info._module)
            for name, f in index.functions.items()})
      except KeyError as exc:
        raise DefinitionUnavailableError('missing symbol ' + str(exc)) from exc
    return index.definitions


def _roll_up(root):
  """Iterative Tarjan. Each completed SCC has only already hashed exits."""
  active = []
  frames = []
  order = {}
  low = {}
  outgoing = defaultdict(set)

  def enter(node):
    order[node] = low[node] = len(order)
    active.append(node)
    frames.append((node, node.edges()))

  enter(root)
  while frames:
    node, edges = frames[-1]
    child = next(edges, None)
    if child is not None:
      if child.closure_digest is not None:
        outgoing[node].add(child.closure_digest)
      elif child in order:
        low[node] = min(low[node], order[child])
      else:
        enter(child)
      continue
    frames.pop()
    if low[node] == order[node]:
      component = []
      exits = set()
      while True:
        member = active.pop()
        component.append(member)
        exits.update(outgoing[member])
        if member is node:
          break
      digest = _digest('component', _ordered(m.definition_digest for m in component),
                       _ordered(exits))
      for member in component:
        member.closure_digest = digest
      if frames:
        outgoing[frames[-1][0]].add(digest)
    else:
      parent = frames[-1][0]
      low[parent] = min(low[parent], low[node])


def _takes_dictionaries(signature):
  # Only a leading (() -> _Dict#C ...) parameter counts. An instance
  # without a context returns a dictionary but does not take one.
  if isinstance(signature, fc.ForallType):
    signature = signature.typeexpr
  if not isinstance(signature, fc.FuncType):
    return False
  arg = signature.domain
  return (isinstance(arg, fc.FuncType)
          and isinstance(arg.domain, fc.TCons) and arg.domain.name == fc.prelude('()')
          and isinstance(arg.range, fc.TCons) and arg.range.name[1].startswith('_Dict#'))


def metadata(module, item, field, datatype):
  with _lock:
    index = _index(module)
    if field == 'takes_dictionaries':
      return _takes_dictionaries(index.signatures.get(item.fullname))
    node = index.datatype(item.fullname) if datatype else index.symbol(item.fullname)
    if field == 'closure_digest' and node.closure_digest is None:
      _roll_up(node)
    return getattr(node, field)
