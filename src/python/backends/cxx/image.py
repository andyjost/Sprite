'''Portable, content-validated module images. See DeveloperNotes.rst.'''
import contextlib
import collections.abc
import hashlib
import json
import logging
import os
import struct

from ..refusals import DIAGNOSTIC_VERSION
from ... import cache, exceptions, icurry
from ...objects.handle import getHandle
from ...utility.binding import binding
from ...utility.locking import native_metadata
from ...utility.strings import int_text
from ...utility.procfork import work as fork_work
from ...toolchain import _filenames, _loadcurry, _productlock, _destination
from . import bytecode, curryrtbindings as curryrt

logger = logging.getLogger(__name__)
MAGIC = b'SPRTIMG\0'
# Version 16 stops monadic-effect propagation at unsafePerformIO (#241).
VERSION = 16
PREFIX = struct.Struct('<8sII')
_MAX_IMAGE_ATTEMPTS = 3

class _InputChanged(Exception):
  def __init__(self, message, icyfile=None):
    super().__init__(message)
    self.icyfile = icyfile


class _AttachmentChanged(exceptions.CompileError):
  pass


class _ImageHeader(dict):
  """The file header plus the dependency identities used to prepare it.

  The witness is deliberately outside the mapping: it is not image data.
  Existing writers can still unpack ensure's (path, header) result.
  """
  def __init__(self, header, inputs, session=None):
    super().__init__(header)
    self.inputs = dict(inputs)
    self.session = session


def _witness(interp, inputs):
  """Complete a reuse witness from the registry, retaining captured roots."""
  inputs = dict(inputs)
  pending = list(inputs)
  seen = set()
  while pending:
    name = pending.pop()
    if name in seen:
      continue
    seen.add(name)
    raw = inputs[name]
    generation = getattr(raw, '_loaded_generation', None)
    names = (name for name, _ in generation.imports) if generation else getattr(raw, 'imports', ())
    for name in names:
      if name not in inputs:
        module = interp.modules.get(name)
        if module is None:
          raise _InputChanged('module %r left the registry during image preparation' % name)
        inputs[name] = getHandle(module).icurry
      if name not in seen:
        pending.append(name)
  return inputs


@native_metadata
def _bind(interp, path, header, attachment=None):
  # Reset holds this same reentrant heap gate. No import, product lock,
  # compilation wait or JIT work is allowed between this check and the bind.
  if header.session is not interp._session:
    raise exceptions.StaleError('the interpreter was reset during an import; import again')
  native = curryrt.Module.getall(interp._its)
  for name, raw in header.inputs.items():
    module = interp.modules.get(name)
    if module is None or getHandle(module).icurry is not raw:
      raise _AttachmentChanged('module %r changed before image attachment' % name)
    if (getattr(module, '.session', None) is not interp._session
        or getHandle(module).backend_handle is not native.get(name)):
      raise exceptions.StaleError(
          'module %r does not belong to the current native session; import again' % name)
  owner = bom = None
  try:
    owner = curryrt.Module.find_or_create(interp._its, header['name'], runtime_tables=True)
    if attachment is not None:
      # Transfer ownership before native reading, not through its return tuple.
      attachment.owner = owner
    bom = curryrt.load_image(owner, path,
        json.dumps(header, sort_keys=True, separators=(',', ':')), state=interp._its)
    if attachment is not None:
      attachment.bom = bom
    return owner, bom
  except BaseException:
    if attachment is None or attachment.owner is None:
      # Also cover an interrupt at the return of find_or_create. This gate
      # excludes a competing attachment of the same name.
      if owner is None:
        owner = curryrt.Module.getall(interp._its).get(header['name'])
      if owner is not None:
        discard(interp, owner, bom)
    raise


def digest(filename):
  if filename is None:
    return None
  try:
    with open(filename, 'rb') as stream:
      return hashlib.sha256(stream.read()).hexdigest()
  except FileNotFoundError:
    return None


def filename(source):
  return _filenames.replacesuffix(_destination.canonical(source), '.img') if source else None


def read(path):
  from ...toolchain._findcurry import verify_loaded_product
  verify_loaded_product(path)
  with open(path, 'rb') as stream:
    data = stream.read()
  if len(data) < PREFIX.size:
    raise ValueError('truncated module image')
  magic, version, size = PREFIX.unpack_from(data)
  if magic != MAGIC:
    raise ValueError('invalid module image magic')
  if version != VERSION:
    raise ValueError('unsupported module image version %d' % version)
  encoded = data[PREFIX.size:PREFIX.size + size]
  header = json.loads(encoded)
  if not isinstance(header, dict) or not all(key in header
      for key in ('body', 'source', 'route', 'budget', 'imports', 'name', 'registry', 'wrappers')) \
      or not isinstance(header['imports'], dict):
    raise ValueError('invalid module image header')
  if encoded != json.dumps(header, sort_keys=True, separators=(',', ':')).encode('ascii'):
    raise ValueError('invalid module image header encoding')
  body = data[PREFIX.size + size:]
  if hashlib.sha256(body).hexdigest() != header['body']:
    raise ValueError('corrupt module image body')
  return header


def _facts(interp, source, imports, registry=None):
  source = _destination.canonical(source)
  from ...toolchain._frontend import ROUTE_VERSION
  from . import toolchain
  from .materialize import primitive_wrapper_names
  from ...toolchain import _findcurry
  generation = _findcurry.generation_for_source(source, interp)
  icy_digest = generation.product_digest('.icy') if generation is not None else digest(
      _filenames.icurryfilename(source))
  return dict(source=icy_digest, route=ROUTE_VERSION,
      compiler=toolchain.compiler.FORMAT_VERSION,
      budget=interp.flags['inline_budget'], imports=imports, refusals=DIAGNOSTIC_VERSION,
      wrappers=primitive_wrapper_names(source, interp, generation),
      registry=toolchain.registered_names(source) if registry is None else registry)


def writable(source):
  if not source:
    return False
  return _destination.writable(filename(source))




def _private_generations(interp):
  # These are writable destinations; loaded generations retain their own inputs.
  if interp.__dict__.get('_product_generations_pid') != os.getpid():
    interp._product_generations = {}
    interp._product_generations_pid = os.getpid()
  return interp._product_generations


def _private_path(interp, source):
  from . import tiered
  source = _filenames.sourcefilename(_destination.canonical(source))
  from ...toolchain import _findcurry
  if _findcurry._installed_library_file(source):
    generations = _private_generations(interp)
    key = (source, digest(_filenames.icurryfilename(source)),
           interp.flags['inline_budget'])
    with _findcurry.loader_inputs() as records:
      generation = generations.get(key)
      if generation is None or not _findcurry.is_loader_snapshot(
          _filenames.module_name(source), generation[0], generation[1]):
        copy = _destination.select(source, force=True)
        generation = generations[key] = (copy, dict(records))
      # Reusing this private image also reuses its copier authorization.
      records.update(generation[1])
      return filename(generation[0])
  key = '%s:%s' % (os.path.realpath(source), interp.flags['inline_budget'])
  return os.path.join(tiered._tmpdir(), hashlib.sha256(key.encode()).hexdigest() + '.img')


def _path(interp, source):
  if not source:
    return None
  from . import tiered
  from ...toolchain import _findcurry
  generation = _findcurry.generation_for_source(source, interp)
  if generation is not None and generation.image is not None:
    return _findcurry.verify_product(generation, generation.image)
  if _findcurry._installed_library_file(source):
    key = (_filenames.sourcefilename(_destination.canonical(source)),
           digest(_filenames.icurryfilename(source)), interp.flags['inline_budget'])
    generation = _private_generations(interp).get(key)
    if generation is not None and not _findcurry.is_loader_snapshot(
        _filenames.module_name(source), generation[0], generation[1]):
      interp._product_generations.pop(key, None)
      generation = None
    if generation is None and not tiered._foreign_flags(interp):
      return filename(_destination.canonical(source))
  if tiered._foreign_flags(interp) or tiered._state.tmpdir is not None:
    private = _private_path(interp, source)
    if tiered._foreign_flags(interp) or os.path.isfile(private):
      return private
  return filename(source)


def generation_digest(generation):
  """Identity of the implementation retained by the loaded module."""
  return (generation.product_digest('image') or generation.product_digest('object')
      or generation.product_digest('.icy'))


def _check(interp, source, path, imports=None, registry=None):
  header = read(path)
  # Check local facts before resolving any dependency of an old source.
  facts = _facts(interp, source, {}, registry)
  if any(header.get(k) != facts[k] for k in ('source', 'route', 'budget', 'registry', 'wrappers', 'refusals')):
    raise ValueError('stale module image')
  if imports is not None and header['imports'] != imports:
    raise ValueError('stale module image imports')
  if header.get('compiler') != facts['compiler']:
    raise ValueError('stale module image')
  return header


def _import_images(interp, names, currypath, inputs=None):
  result = {}
  for name in names:
    module = interp._import_(name, currypath=currypath)
    raw = getHandle(module).icurry
    if inputs is not None:
      if name in inputs and inputs[name] is not raw:
        raise _InputChanged('module %r changed during image translation' % name)
      inputs[name] = raw
    generation = getattr(raw, '_loaded_generation', None)
    if generation is not None:
      result[name] = generation_digest(generation)
      continue
    result[name] = None
  return result


class _SummaryFunctions(collections.abc.Mapping):
  '''Materialize only the declarations the importing optimizer looks up.'''
  def __init__(self, fullname, functions):
    self.fullname = fullname
    self.records = {info.name: (vis, md, info) for vis, md, info in functions}
    self.loaded = {}

  def __len__(self):
    return len(self.records)

  def __iter__(self):
    return iter(self.records)

  def __getitem__(self, name):
    if name not in self.loaded:
      record = self.records[name]
      module = icurry.IModule.fromBOM(self.fullname, (), (), [record],
          'cxx.material')
      self.loaded[name] = module.functions[name]
    return self.loaded[name]


def _from_bom(bom, source):
  module = icurry.IModule.fromBOM(bom.fullname, bom.imports, bom.types,
      (), 'cxx.material', filename=source, aliases=bom.aliases,
      metadata=dict(bom.metadata, **{'cxx.is_merged': True}))
  module.functions = _SummaryFunctions(bom.fullname, bom.functions)
  # BOM declarations have exempt bodies: their call graph has no edges.
  # Recorded inline bodies already passed the recursion check at translation.
  module._inline_recursive = frozenset()
  return module


def _summaries(interp, module, currypath=None, retry=False):
  '''Prepare read-only import summaries before taking a product lock.'''
  from ...utility import curryname
  _import_images(interp, module.imports, currypath)
  summaries = []
  pending = list(module.imports)
  seen = set()
  while pending:
    name = pending.pop()
    if name in seen:
      continue
    seen.add(name)
    dep = interp.modules.get(name)
    if dep is None:
      error = _InputChanged if retry else exceptions.CompileError
      raise error('module %r left the registry during image translation' % name)
    raw = getHandle(dep).icurry
    generation = getattr(raw, '_loaded_generation', None)
    if generation is not None:
      summaries.append((dep, raw))
      pending.extend(name for name, _ in generation.imports)
      continue
    if raw.filename:
      summaries.append((dep, raw))
      pending.extend(raw.imports)
  for prefix in list(curryname.prefixes(module.fullname))[:-1]:
    if prefix not in interp.modules:
      package = icurry.IPackage(prefix)
      package.filename = os.path.dirname(module.filename or '')
      try:
        interp._import_(package)
      except KeyError as exc:
        parent = prefix.rpartition('.')[0]
        if not parent or exc.args != (parent,):
          raise
        # The importer rechecks this prefix under the native gate, but a
        # reset can remove an earlier parent before that gate is acquired.
        error = _InputChanged if retry else exceptions.CompileError
        raise error('package %r left the registry during image translation'
            % exc.args[0]) from None
  return summaries


def optimize(interp, module, currypath=None, summaries=None):
  if summaries is None:
    summaries = _summaries(interp, module, currypath)
  with interp._private_modules(), contextlib.ExitStack() as stack:
    # The passes only need ICurry declarations, including for the local
    # module. Do not create runtime tables while holding a product lock.
    entries = [(module.fullname, module)] + [
        (getHandle(dep).fullname, summary) for dep, summary in summaries]
    for name, summary in entries:
      stack.enter_context(binding(interp.modules, name, summary))
    # The passes resolve full module names in this private registry. Its
    # package objects are shared, so do not bind their ICurry children.
    interp._optimize(module)


class Encoder:
  def __init__(self):
    self.data = bytearray()

  def word(self, value):
    self.data.extend(struct.pack('<I', value & 0xffffffff))

  def text(self, value):
    data = value.encode('utf-8')
    self.word(len(data))
    self.data.extend(data)

  def real(self, value):
    self.data.extend(struct.pack('<d', value))

  def metadata(self, md):
    md = getattr(md, '_asdict', md)
    entries = {k: v for k, v in md.items()
        if k.startswith(('all.', 'cxx.opt.')) and type(v) in (str, int, bool)}
    self.word(len(entries))
    for key, value in sorted(entries.items()):
      self.text(key)
      if isinstance(value, str):
        self.word(0)
        self.text(value)
      elif isinstance(value, bool):
        self.word(2)
        self.word(value)
      else:
        self.word(1)
        self.word(value)

  def reference(self, ref):
    _, module, name = ref
    self.text(module)
    self.text(name)

  def constant(self, value):
    kind = value[0]
    self.word(ord(kind))
    if kind in ('R', 'T'):
      self.reference(value)
    elif kind == 'I':
      self.text(int_text(value[1]))
    elif kind == 'S':
      self.text(value[1])
    elif kind == 'C':
      self.word(value[1])
    elif kind == 'F':
      self.real(value[1])
    elif kind == 'P':
      self.reference(value[1])
      self.word(value[2])
    elif kind == 'V':
      vkind, values = value[1:]
      self.word(ord(vkind))
      self.word(len(values))
      for item in values:
        if vkind in ('i', 'p'):
          self.text(int_text(item))
        elif vkind == 'c':
          self.word(ord(item) if isinstance(item, str) else item)
        else:
          self.real(item)
    else:
      raise ValueError('unknown image constant %r' % (value,))


class Resolver:
  def __init__(self, interp, module):
    self.module = module
    self.references = {}
    self.tags = {}
    self.inputs = {}
    # Capture only the import closure, including indirect references that
    # optimization can expose. Loaded generations own their dependency list.
    # Do not copy the registry: unrelated modules are not resolver inputs.
    modules = interp.modules
    pending = list(module.imports)
    seen = set()
    while pending:
      name = pending.pop()
      if name in seen:
        continue
      seen.add(name)
      dep = modules.get(name)
      if dep is None:
        continue
      h = getHandle(dep)
      raw = h.icurry
      if not isinstance(raw, icurry.IModule):
        continue
      generation = getattr(raw, '_loaded_generation', None)
      if generation is not None:
        pending.extend(name for name, _ in generation.imports)
      else:
        pending.extend(raw.imports)
      symbols = h.symbols
      self.inputs[raw.fullname] = raw
      for name, symbol in symbols.items():
        fullname = raw.fullname + '.' + name
        self.references[fullname] = ('R', symbol.icurry.modulename, symbol.name)
        if isinstance(symbol.icurry, icurry.IConstructor):
          # Keep the reference and tag with the captured symbol.
          self.tags[fullname] = symbol.info.tag
    self.refresh()

  def refresh(self):
    module = self.module
    self.local = set(module.functions)
    self.local_tags = {}
    for datatype in module.types.values():
      for tag, ctor in enumerate(datatype.constructors):
        name = ctor.name
        self.local.add(name)
        # The former lookup chose the first match in declaration order.
        self.local_tags.setdefault(name, tag)

  def symbol(self, name):
    prefix = self.module.fullname + '.'
    if name.startswith(prefix) and name[len(prefix):] in self.local:
      return ('R', self.module.fullname, name[len(prefix):])
    return self.references[name]

  def tag(self, name):
    ref = self.symbol(name)
    if ref[1] == self.module.fullname:
      if ref[2] in self.local_tags:
        return self.local_tags[ref[2]]
    return self.tags[name]

  def datatype(self, name):
    ref = self.symbol(name)
    return ('T', ref[1], ref[2])


def write(interp, module, currypath=None, path=None, imports=None, publications=None):
  # A bootstrap caller collects serialized products while its temporary
  # native tables are protected, then publishes after retiring those tables.
  if not module.filename:
    return None
  inputs = {}
  captured = _import_images(interp, module.imports, currypath, inputs=inputs)
  if imports is None:
    imports = captured
  if path is None:
    path = _path(interp, module.filename)
  path = _publication_path(interp, module.filename, path, imports)
  from .materialize import function_primitive
  native = curryrt.Module.find_or_create(interp._its, module.fullname)
  builtins = {f.name for f in module.functions.values()
      if function_primitive(native, f, module) is not None}
  from .toolchain import registered_names
  registry = registered_names(module.filename)
  resolver = Resolver(interp, module)
  for name, raw in inputs.items():
    if resolver.inputs.get(name) is not raw:
      raise exceptions.CompileError('module %r changed during image translation' % name)
  if publications is not None:
    data = _encode(interp, module, imports, builtins, registry, resolver)
    publications.append((path, data))
    return path
  with _productlock.locked(path):
    try:
      _check(interp, module.filename, path, imports, registry)
      return path
    except (OSError, ValueError, KeyError, exceptions.CurryError):
      pass
    return _write(interp, module, path, imports, builtins, registry, resolver)


def _publish(path, data):
  # This phase owns no interpreter or native descriptors. The bytes contain
  # their source/import receipts, so a later reader still checks freshness.
  with _productlock.locked(path):
    try:
      with open(path, 'rb') as stream:
        if stream.read() == data:
          return path
    except OSError:
      pass
    cache.write_file(path, data)
  return path


def _write(interp, module, path, imports, builtins, registry, resolver):
  cache.write_file(path, _encode(interp, module, imports, builtins, registry, resolver))
  return path


def _encode(interp, module, imports, builtins, registry, resolver):
  out = Encoder()
  out.text(module.fullname)
  out.word(len(module.imports))
  for name in module.imports:
    out.text(name)
  out.word(len(module.aliases))
  for name, target in sorted(module.aliases.items()):
    out.text(name)
    out.text(target)
  out.metadata(module.metadata)
  out.word(len(module.types))
  for datatype in module.types.values():
    out.text(datatype.name)
    flags = datatype.metadata.get('all.flags', 0)
    if datatype.name.startswith('_Dict#'):
      flags |= curryrt.F_DICTIONARY
    out.word(flags)
    out.metadata(datatype.metadata)
    out.word(len(datatype.constructors))
    for ctor in datatype.constructors:
      out.text(ctor.name)
      out.word(ctor.arity)
      out.word(ctor.metadata.get('all.flags', 0))
      out.metadata(ctor.metadata)
  out.word(len(module.functions))
  codes = []
  for function in module.functions.values():
    out.text(function.name)
    out.word(function.arity)
    out.word(function.metadata.get('all.flags', 0) | (curryrt.F_BUILTIN if function.name in builtins else 0))
    out.word(not function.is_private)
    out.metadata({})
    if function.name not in builtins:
      codes.append(bytecode.compile_function(function, resolver))
    else:
      codes.append(bytecode.FunctionCode(function.fullname))
  for code in codes:
    for number in (code.nregs, code.nvars, code.nstack, len(code.code)):
      out.word(number)
    for unit in code.code:
      out.word(unit)
    out.word(len(code.consts))
    for value in code.consts:
      out.constant(value)
  # Translation summaries are separate from the executable code.
  out.word(len(module.functions))
  for function in module.functions.values():
    out.metadata(function.metadata)
  header = _facts(interp, module.filename, imports, registry)
  parsed_digest = getattr(module, '_source_digest', header['source'])
  if parsed_digest != header['source']:
    raise _InputChanged('ICurry changed during image translation')
  header['source'] = parsed_digest
  header['name'] = module.fullname
  header['body'] = hashlib.sha256(out.data).hexdigest()
  header = json.dumps(header, sort_keys=True, separators=(',', ':')).encode('ascii')
  data = PREFIX.pack(MAGIC, VERSION, len(header)) + header + out.data
  return bytes(data)


def _publication_path(interp, source, path, imports, importing=False):
  from ...toolchain import _findcurry
  source = _destination.canonical(source)
  from . import tiered
  if (importing and not _destination.staging() and
      _findcurry._installed_library_file(source)) or \
      _destination.needs_private(_filenames.icurryfilename(source),
      _destination.images(interp, imports)) or not writable(source) \
      or tiered._foreign_flags(interp):
    return _private_path(interp, source)
  return path


@fork_work
def ensure(interp, icyfile, currypath=None, importing=False):
  from ...toolchain import _findcurry
  with _findcurry.loader_inputs(), _findcurry.resolving(interp):
    changed = None
    for attempt in range(_MAX_IMAGE_ATTEMPTS):
      try:
        session = interp._session
        result = _ensure(interp, icyfile, currypath, importing)
        if session is not interp._session:
          raise _InputChanged('the interpreter was reset during image preparation')
        result[1].session = session
        break
      except _InputChanged as exc:
        changed = exc
        if attempt + 1 < _MAX_IMAGE_ATTEMPTS:
          logger.info("inputs changed during image translation; retrying: %s", exc)
        if exc.icyfile is not None:
          icyfile = exc.icyfile
    else:
      raise exceptions.CompileError('cannot translate module %r: its input kept changing: %s'
          % (_filenames.module_name(icyfile), changed))
    generation = _findcurry.generation_for_source(icyfile, interp)
    if generation is not None and generation.image is None:
      generation.acquire_image(result[0])
    return result


def _ensure(interp, icyfile, currypath=None, importing=False):
  icyfile = _destination.canonical(icyfile)
  source = _filenames.sourcefilename(icyfile)
  from ...toolchain import _findcurry, _interfaces, _curry2icurry
  generation = _findcurry.generation_for_source(source, interp)
  if generation is not None:
    path = generation.image
    if path is not None:
      _findcurry.verify_product(generation, path)
      imports = {name: generation_digest(dep) if dep is not None else None
          for name, dep in generation.imports}
      module = interp.modules.get(generation.name)
      raw = getHandle(module).icurry if module is not None else None
      if getattr(raw, '_loaded_generation', None) is not generation:
        raise _InputChanged('module %r changed during image preparation' % generation.name)
      inputs = getattr(raw, '_image_inputs', None)
      if inputs is None:
        inputs = {}
        for name, dependency in generation.imports:
          module = interp.modules.get(name)
          captured = getHandle(module).icurry if module is not None else None
          if captured is None or getattr(captured, '_loaded_generation', None) is not dependency:
            raise _InputChanged('module %r changed during image preparation' % name)
          inputs[name] = captured
        inputs = _witness(interp, inputs)
      return path, _ImageHeader(
          dict(_facts(interp, source, imports), name=generation.name), inputs)
  if generation is None:
    # Explicit ICurry inputs enter at this writer too. Resolve imports before
    # testing the translation receipt, just as the normal build plan does.
    interp._import_(_interfaces.imports(icyfile), currypath=currypath)
    search = _findcurry.import_path(interp, currypath)
    search = interp.path if search is None else search
    stale = _curry2icurry.icurry_stale_reason(icyfile, search)
    if stale is not None:
      if source == icyfile or not os.path.isfile(source):
        raise ValueError('stale ICurry imports without source for rebuilding')
      with _destination.publication(importing):
        selected = _curry2icurry.curry2icurry(source, search)
      raise _InputChanged('ICurry rebuilt before image translation: ' + stale, selected)
  path = _path(interp, source)
  if not importing:
    from . import tiered
    if not tiered._foreign_flags(interp):
      path = filename(source)
  try:
    header = _check(interp, source, path)
    inputs = {}
    imports = _import_images(interp, header['imports'], currypath, inputs=inputs)
    inputs = _witness(interp, inputs)
    search = _findcurry.import_path(interp, currypath)
    if not _interfaces.is_current(icyfile, interp.path if search is None else search):
      raise ValueError('stale ICurry imports')
    path = _publication_path(interp, source, path, imports, importing)
    return path, _ImageHeader(_check(interp, source, path, imports), inputs)
  except (OSError, ValueError, KeyError, exceptions.CurryError) as exc:
    log = logger.warning if os.path.isfile(path) and str(exc) != 'stale module image' else logger.info
    log('module image %s: %s: %s; translating again', path, type(exc).__name__, exc)
  from ... import toolchain
  raw = _loadcurry.loadicurry(icyfile)
  interp._import_(raw.imports, currypath=currypath)
  inputs = {}
  imports = _import_images(interp, raw.imports, currypath, inputs=inputs)
  toolchain.mergebuiltins(raw, interp.backend)
  toolchain.validatemodule(raw)
  summaries = _summaries(interp, raw, currypath, retry=True)
  for _, summary in summaries:
    name = summary.fullname
    if name in inputs and inputs[name] is not summary:
      raise _InputChanged('module %r changed during image translation' % name)
    inputs[name] = summary
  imports.update(_import_images(interp,
      [summary.fullname for _, summary in summaries], currypath, inputs=inputs))
  from .materialize import function_primitive
  native = curryrt.Module.find_or_create(interp._its, raw.fullname)
  builtins = {f.name for f in raw.functions.values()
      if function_primitive(native, f, raw) is not None}
  path = _publication_path(interp, source, path, imports, importing)
  # Imports and native summary reads precede the file lock. Only this
  # module's passes, bytecode emission and publication need serialization.
  from .toolchain import registered_names
  registry = registered_names(source)
  resolver = Resolver(interp, raw)
  for name, dependency in inputs.items():
    if resolver.inputs.get(name) is not dependency:
      raise _InputChanged('module %r changed during image translation' % name)
  with contextlib.ExitStack() as locks:
    try:
      locks.enter_context(_productlock.locked(path))
    except OSError:
      private = _private_path(interp, source)
      if path == private:
        raise
      path = private
      locks.enter_context(_productlock.locked(path))
    if raw._source_digest != digest(icyfile):
      raise _InputChanged('ICurry changed after parsing')
    try:
      header = _check(interp, source, path, registry=registry)
      return path, _ImageHeader(_check(interp, source, path,
          {name: imports[name] for name in header['imports']}, registry), inputs)
    except (OSError, ValueError, KeyError, exceptions.CurryError):
      pass
    optimize(interp, raw, currypath, summaries=summaries)
    resolver.refresh()
    imports = {name: imports[name] for name in raw.imports}
    path = _write(interp, raw, path, imports, builtins, registry, resolver)
    return path, _ImageHeader(_check(interp, source, path, imports, registry), inputs)


@fork_work
def load(interp, icyfile, currypath=None):
  from ...toolchain import _findcurry
  generation = _findcurry.generation_for_source(icyfile, interp)
  if generation is not None:
    module = interp.modules.get(generation.name)
    raw = getHandle(module).icurry if module is not None else None
    if getattr(raw, '_loaded_generation', None) is generation:
      return raw
    # Removal or replacement invalidates the fast path; build/load afresh.
  changed = None
  for _ in range(_MAX_IMAGE_ATTEMPTS):
    path, header = ensure(interp, icyfile, currypath, importing=True)
    _require_witness(header)
    try:
      return attach(interp, _filenames.sourcefilename(icyfile), path, header)
    except _AttachmentChanged as exc:
      changed = exc
    except ValueError as exc:
      if 'image changed before attachment' not in str(exc):
        raise
      changed = exc
  raise exceptions.CompileError('cannot load module %r: its input kept changing: %s'
      % (_filenames.module_name(icyfile), changed))


def current(interp, source, currypath=None):
  session = interp._session
  from ...toolchain import _findcurry
  generation = _findcurry.generation_for_source(source, interp)
  if generation is not None:
    module = interp.modules.get(generation.name)
    raw = getHandle(module).icurry if module is not None else None
    # Retain this ICurry object, not a later lookup of its mutable module.
    return raw if getattr(raw, '_loaded_generation', None) is generation else None
  if not source:
    return None
  path = _path(interp, source)
  try:
    header = _check(interp, source, path)
    inputs = {}
    imports = _import_images(interp, header['imports'], currypath, inputs=inputs)
    inputs = _witness(interp, inputs)
    if any(header[k] != v for k, v in _facts(interp, source, imports).items()):
      return None
  except (OSError, ValueError, KeyError, exceptions.CurryError, _InputChanged):
    return None
  try:
    return attach(interp, _filenames.sourcefilename(source), path,
        _ImageHeader(header, inputs, session))
  except _AttachmentChanged:
    return None
  except ValueError as exc:
    if 'image changed before attachment' not in str(exc):
      raise
    return None


def _require_witness(header):
  if not isinstance(header, _ImageHeader) or not isinstance(
      getattr(header, 'inputs', None), dict):
    raise exceptions.CompileError('module %r has no image dependency witness' % header['name'])


def attach(interp, source, path, header):
  """Finish preparation only; the importer owns attachment and publication."""
  if not isinstance(header, _ImageHeader):
    # Low-level clients can supply a header read from a standalone image.
    # Import paths require a retained witness; a bare header is never proof
    # of a previous capture. Make its use visible and validate it afresh.
    logger.warning('module %r has no image dependency witness; '
        'checking its loaded dependencies again', header['name'])
    session = interp._session
    inputs = {}
    try:
      imports = _import_images(interp, header['imports'], None, inputs=inputs)
      inputs = _witness(interp, inputs)
    except _InputChanged as exc:
      raise _AttachmentChanged(str(exc)) from None
    for name, expected in header['imports'].items():
      if imports[name] != expected:
        raise _AttachmentChanged('module %r changed before image attachment' % name)
    if header != _check(interp, source, path, imports):
      raise ValueError('image changed before attachment')
    header = _ImageHeader(header, inputs, session)
  _require_witness(header)
  if 'body' not in header:
    # ensure's loaded-generation shortcut deliberately avoids reopening its
    # image. An explicit attachment needs the complete native byte receipt.
    complete = read(path)
    if any(complete.get(key) != value for key, value in header.items()):
      raise ValueError('image changed before attachment')
    header = _ImageHeader(complete, header.inputs, header.session)
  return _loadcurry.ImagePreparation(source, path, header)


def materialize(preparation, owner, bom):
  module = _from_bom(bom, preparation.filename)
  module._image_owner = owner
  module._attached_image = preparation.path
  module._image_inputs = preparation.header.inputs
  module._image_header = preparation.header
  module._image_bom = bom
  return module


def register_jit(interp, module):
  """Register bound tables once, immediately before module_loaded flushes."""
  path, header, bom = module._attached_image, module._image_header, module._image_bom
  from .jit import backend
  jit = interp.flags.get('jit', 'off')
  if (jit != 'off' and interp.flags.get('interpret') != 'off'
      and backend(interp) == 'llvm'):
    from . import llvmjit, materialize
    try:
      items = [(info, bom.fullname + '.' + info.name) for _, _, info in bom.functions
          if curryrt.icurry_is_interpreted(info) or curryrt.icurry_is_jit(info)]
      llvmjit.attach_cache(path, header, items)
      if jit == 'hot':
        llvmjit.start_hot_tier(interp._its, materialize.jit_threshold())
      else:
        for _, _, info in bom.functions:
          if curryrt.icurry_bytecode(info) is not None:
            llvmjit.enqueue(info, bom.fullname + '.' + info.name)
    except llvmjit.Unavailable as exc:
      if not materialize._JIT_WARNED:
        materialize._JIT_WARNED = True
        materialize.logger.warning(
            'The JIT is unavailable; the functions stay interpreted: %s', exc)


def discard(interp, owner, bom):
  """Retire a failed unpublished attachment while the importer owns the gate."""
  owner.retire(interp._its)
  from . import llvmjit, tiered
  if bom is None:
    return
  key = (interp._its.registry_id, bom.fullname)
  record = tiered._state.records.get(key)
  module = record.module() if record is not None else None
  if module is not None and getHandle(module).backend_handle is owner:
    tiered._state.records.pop(key, None)
    for entries in (tiered._state.pending, tiered._state.modules,
        getattr(tiered._state, 'inherited', {})):
      entries.pop(key, None)
  # The binding set records retained runtime tables, not a live attachment.
  # Native armed/posted C++ jobs require per-module cancellation (#339).
  addresses = {curryrt.icurry_address(info) for _, _, info in bom.functions}
  with llvmjit._lock:
    jit = llvmjit._jit
    if jit is not None:
      jit.pending = [(ticket, name) for ticket, name in jit.pending
          if curryrt.icurry_address(ticket.info) not in addresses]
      for address in addresses:
        context = jit.modules.pop(address, None)
        jit.names.pop(address, None)
        if context is not None:
          # A retry with the same tables/key must reopen the cache instead
          # of inheriting an index whose descriptor we are about to close.
          jit.object_generations.pop(context.runtime_key, None)
          if jit.module_keys.get(context.slot) in (None, context.runtime_key):
            jit.module_keys.pop(context.slot, None)
          # Linked generations retain executable lifetimes. They are keyed
          # by both table addresses and image key, not an active attachment.
          if context.index is not None:
            context.index.close()
