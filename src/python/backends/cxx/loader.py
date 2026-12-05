from ...icurry import types as icurry_types
from ...objects.handle import getHandle
from ...objects import CurryPackage
from ...toolchain import _filenames, _findcurry
from ... import config, exceptions
from . import curryrtbindings as curryrt
from . import elf, macho, pe
from ...utility.locking import native_metadata
from ...utility.procfork import work as fork_work
import hashlib, logging, os, sys

logger = logging.getLogger(__name__)
_objects = {}
_ordinary_objects = {} # real path -> digest of the first ordinary open

__all__ = ['load_module', 'needed_modules', 'read_dynamic', 'source_file']

# The keys of the optimizer passes in the metadata of a module (see
# interpreter.optimize.default_optimizers).
OPTIMIZER_PREFIX = 'cxx.opt.'

# The seconds a load waits for a background compile before it says so at
# the WARNING level (the first notice is at the INFO level).
WAIT_NOTICE_SECONDS = 5


class _ImportsChanged(exceptions.LoadError):
  """The dependency preparation must be repeated before native opening."""


def read_dynamic(sofile):
  '''
  The dynamic section of the object ``sofile`` (elf.DynamicSection), read by
  the reader of its format: ELF, or Mach-O on macOS, where the install name
  stands as the SONAME and the loaded libraries as the needed names.  The
  format is told by the first bytes of the file.

  Raises:
    ValueError: the file is of neither format, or malformed.
  '''
  _findcurry.verify_loaded_product(sofile)
  with open(sofile, 'rb') as stream:
    magic = stream.read(4)
  if magic == b'\x7fELF':
    return elf.read_dynamic(sofile)
  if magic in macho.MAGICS or magic in macho.MAGIC_32 or magic in macho.MAGIC_FAT:
    return macho.read_dynamic(sofile)
  raise ValueError('%r is neither an ELF nor a Mach-O file' % sofile)

def _dynamic_names(sofile):
  '''
  The names of modules in the dynamic section of ``sofile``, read without a
  load of the object: the full name of its own module, from its SONAME
  (toolchain.soname; the install name of a Mach-O object), or None for an
  object without one; and the modules whose objects it needs, in the order
  of its NEEDED entries (the loaded libraries of a Mach-O object), the
  entries of the form of a SONAME of a compiled module.  The other entries,
  the runtime library and the system libraries, are left out.
  '''
  _findcurry.verify_loaded_product(sofile)
  with open(sofile, 'rb') as stream:
    magic = stream.read(2)
  if magic == b'MZ':
    return pe.record_names(sofile)
  from . import toolchain
  dynamic = read_dynamic(sofile)
  name = None if dynamic.soname is None \
      else toolchain.module_of_soname(dynamic.soname)
  needed = []
  for entry in dynamic.needed:
    modulename = toolchain.module_of_soname(entry)
    if modulename is not None:
      needed.append(modulename)
  return name, needed

def needed_modules(sofile):
  '''
  The modules whose objects ``sofile`` needs, in the order of its NEEDED
  entries (see _dynamic_names).
  '''
  return _dynamic_names(sofile)[1]

def source_file(record, sofile):
  '''
  The source file that the record of the module of ``sofile`` names (see
  compiler._source_file_name), as a path: a record that begins with a
  parent or current directory reference is relative to the directory of
  the object; another relative record is relative to the installation; an
  absolute record is a path as it is.  None for an empty record.

  An object-relative record counts on the layout of the toolchain: the
  object lies in the product directory beside its source
  (.curry/<subdir>/M.so beside M.curry; _filenames.curryfilename).  For an
  object elsewhere (a file of curry.save compiled in another directory)
  the record names no file of the module, so the result is None, and the
  module has no source file rather than a wrong one.
  '''
  if not record:
    return None
  if os.path.isabs(record):
    return record
  if record.startswith((os.pardir + os.sep, os.curdir + os.sep)):
    sofile = os.path.abspath(sofile)
    try:
      _filenames.curryfilename(sofile)
    except ValueError:
      logger.debug(
          'The record %r of %r is not resolved: the object does not lie in '
          'the product directory of its source'
        , record, sofile
        )
      return None
    return os.path.normpath(os.path.join(os.path.dirname(sofile), record))
  return config.installed_path(record)

def _refuse_other_file(name, registered, sofile):
  '''
  Raises LoadError when ``registered``, the file of the library loaded
  under the module name, is not ``sofile``: the runtime keeps one library per
  module name for as long as one is loaded.
  '''
  if os.path.realpath(registered) != os.path.realpath(sofile):
    raise exceptions.LoadError(
        'cannot load module %r from %r: it is already loaded from %r'
      % (name, sofile, registered)
      )

def _wait_pending(interp, name, sofile):
  '''
  The checks that precede the open of the object of module ``name``.

  An open binds the slots of the object to tables (the binding in
  curryrt/dynload.hpp): the tables of the module of its name in the registry
  of the runtime, which are the live tables of an interpreted module, or
  tables kept from an earlier incarnation, taken back with the steps of the
  object.  A refusal after the open dropped the object, and a table it gave
  a step pointed into unmapped memory: the next use, or the exit of the
  process, crashed (issue #109).  So the decision is taken here, from the
  registry of the runtime (SharedCurryModule.find_sofilename) and the state
  of tiered execution, before any dlopen.  A pending background compile of
  the module is waited for first, whatever the registry says (after a reset
  the registry may name the kept library of an earlier incarnation while
  the module runs interpreted again), and the object the compile wrote is
  the one loaded.  An object of a module whose tables the interpreter made
  (tiered.has_binding) is adopted through the tiered swap, which keeps the
  object with those tables.  All refusals precede the open, including the
  checks of prepare_adoption.
  '''
  from . import tiered
  if tiered.pending(name, interp):
    logger.info(
        'Waiting for the background compile of module %s before the load '
        'of %r', name, sofile
      )
    if not tiered.wait_for(name, timeout=WAIT_NOTICE_SECONDS, interp=interp):
      logger.warning(
          'still waiting for the background compile of module %s before the '
          'load of %r (the compile has run for more than %d s; Ctrl-C '
          'interrupts the wait)', name, sofile, WAIT_NOTICE_SECONDS
        )
      tiered.wait_for(name, interp=interp)
def _check_before_open(interp, name, sofile, from_plan=False):
  _wait_pending(interp, name, sofile)
  registered = curryrt.SharedCurryModule.find_sofilename(name)
  if registered is not None:
    _refuse_other_file(name, registered, sofile)

def _program_path(interp, sofile):
  '''
  The search path of the imports of the object ``sofile``: the directory
  of its source first, when the object lies in the product directory of a
  source (``_filenames.curryfilename``), then the path of the interpreter;
  None, the path of the interpreter alone, for an object elsewhere.
  '''
  from ...toolchain import _findcurry
  try:
    curryfile = _filenames.curryfilename(sofile)
  except ValueError:
    return None
  return _findcurry.program_path(curryfile, interp.path, is_sourcefile=True)

@fork_work
def load_module(interp, sofile, from_plan=False, fresh=False, _saved_payload=False):
  _findcurry.verify_loaded_product(sofile, interp)
  _findcurry.verify_loaded_product(sofile + ".abi", interp)
  from .toolchain import Cpp2So
  for attempt in range(3):
    before = Cpp2So.product_snapshot(sofile)
    try:
      module = _load_module_once(interp, sofile, from_plan, fresh, _saved_payload)
    except _ImportsChanged as error:
      if attempt == 2:
        raise exceptions.LoadError(
            'cannot load %r: dependencies changed repeatedly: %s' % (sofile, error)) from error
      continue
    except (OSError, exceptions.LoadError):
      if attempt == 2 or before == Cpp2So.product_snapshot(sofile):
        raise
      continue # a producer changed the object during a failed open
    if module is not None:
      return module
  raise exceptions.LoadError('cannot load %r: object changed repeatedly' % sofile)


def _load_module_once(interp, sofile, from_plan, fresh, _saved_payload):
  session = interp._session
  try:
    return _prepare_module(interp, sofile, from_plan, fresh, _saved_payload, session)
  except Exception as error:
    # Preparation can fail before reaching the gate (for example while a
    # reset removes an import). All callers get the import-reset error.
    if session is not interp._session:
      raise exceptions.StaleError(
          'the interpreter was reset during an import; import again') from error
    raise


def _prepare_module(interp, sofile, from_plan, fresh, _saved_payload, session):
  assert (fresh and not from_plan) or sofile.endswith(config.module_object_suffix())
  sofile = os.path.abspath(sofile)
  from .toolchain import Cpp2So
  before = Cpp2So.product_snapshot(sofile)
  from . import tiered
  if interp.flags['interpret'] == 'all':
    raise exceptions.LoadError(
        'cannot load %r under interpret:all: opening a compiled object '
        'replaces the live interpreted steps' % sofile
      )
  name, needed = _dynamic_names(sofile)
  if name is not None:
    _wait_pending(interp, name, sofile)
    record = tiered._state.records.get(tiered._key(interp, name))
    module = interp.modules.get(name)
    if record is not None and record.module() is module and module is not None \
        and record.publish and os.path.realpath(record.publish) == os.path.realpath(sofile) \
        and getHandle(module).sofilename is not None:
      # A completed job may retain a mapped canonical file and adopt its
      # private generation. A load of its publication destination takes
      # that same completed adoption, whether this call waited or not.
      return module
  # The object names the objects of its imports by their SONAMEs, and the
  # dynamic linker satisfies such a name with an object of that name this
  # process has mapped: no search path leads to the file.  So the imports
  # are imported first, each from its object.  The plan imports them
  # before it accepts the object (Cpp2So.import_lacks_an_object); this
  # covers a load outside the plan (curry.load) and an object without its
  # generated file.  An import that runs without an object cannot satisfy
  # the name, so it is an error here, not a message of the dynamic linker.
  # The imports are searched beside the source of the object first, as the
  # imports of a program given as a file are (_findcurry.program_path).
  currypath = _program_path(interp, sofile)
  for modulename in needed:
    module = interp._import_(modulename, currypath=currypath)
  from ...interpreter.loadsave import _import_witness, verify_saved_imports
  witness = _import_witness(interp, needed)
  try:
    for modulename, captured in verify_saved_imports(interp, sofile).items():
      witness.setdefault(modulename, captured)
  except exceptions.LoadError as error:
    if getattr(error, 'saved_dependencies_changed', False) and name is not None \
        and (name not in interp.modules or isinstance(interp.modules[name], CurryPackage)):
      from ...toolchain import plans
      plan = plans.makeplan(interp, plans.MAKE_ALL)
      search = interp.path if currypath is None else currypath
      candidate = next(_findcurry._modulefiles(plan, name, search), None)
      if candidate is not None and not os.path.isdir(candidate) \
          and os.path.isfile(_filenames.sourcefilename(candidate)):
        return interp._import_(name, currypath=search)
    raise
  if before != Cpp2So.product_snapshot(sofile):
    return None # a producer published while dependencies were imported
  return _open_module(interp, sofile, name, from_plan, fresh, before,
      _saved_payload, session, witness, needed)

@native_metadata
def _open_module(interp, sofile, name, from_plan, fresh, before, _saved_payload,
                 session, witness, needed=()):
  from . import tiered
  from .toolchain import Cpp2So
  if session is not interp._session:
    raise exceptions.StaleError('the interpreter was reset during an import; import again')
  for dependency, (module, version, generation, captured_session) in witness.items():
    if (module is None or interp.modules.get(dependency) is not module
        or getattr(module, '.version', None) is not version
        or _findcurry.loaded_generation(dependency, interp) is not generation
        or getattr(module, '.session', None) is not captured_session
        or captured_session is not session or getattr(module, '.retired', False)):
      raise _ImportsChanged('module %r changed before compiled attachment' % dependency)
  # Only current, validated dependencies can decide whether the object
  # can link. An intervening reload must retry receipts, not fail here.
  for modulename in needed:
    module = interp.modules[modulename]
    if getHandle(module).sofilename is None:
      raise exceptions.LoadError(
          'cannot load %r: its import %s runs without a compiled object'
        % (sofile, modulename)
        )
  if before != Cpp2So.product_snapshot(sofile):
    return None
  if name is not None and not _saved_payload:
    _findcurry.reject_library_shadow(name, sofile, interp)
  previous = None if name is None else curryrt.SharedCurryModule.find_sofilename(name)
  module = interp.modules.get(name)
  if isinstance(module, CurryPackage):
    module = None # a namespace has no interpreted module to replace
  _findcurry.verify_loaded_product(sofile)
  with open(sofile, 'rb') as stream:
    digest = hashlib.sha256(stream.read()).hexdigest()
  loaded = _objects.get(name)
  unchanged = loaded is not None and os.path.realpath(loaded[0]) == os.path.realpath(sofile) \
      and loaded[1] == digest
  if unchanged and _ordinary_objects.get(os.path.realpath(sofile), digest) != digest:
    unchanged = False
  replace = previous is not None and module is None \
      and (from_plan or fresh) and not unchanged
  if name is not None and not replace:
    registered = curryrt.SharedCurryModule.find_sofilename(name)
    if registered is not None:
      _refuse_other_file(name, registered, sofile)
  registered = curryrt.SharedCurryModule.find_sofilename(name) if name else None
  adopt = replace or (tiered.has_binding(name, interp) and registered is None) or (
      module is not None and getHandle(module).sofilename is None
    )
  steps = tiered.prepare_adoption(interp, name) if adopt else []
  # A mapped library can outlive its runtime module.  Give the binder an
  # owner on an ordinary reload too, so it takes back the kept tables and
  # restores their compiled steps before the cached bill of materials is
  # imported.  Keep the owner alive through that import (#177).
  owner = curryrt.Module.find_or_create(interp._its, name, compiled=not adopt, runtime_tables=adopt) \
      if name is not None else None
  if adopt:
    result = curryrt.tiered_adopt(interp._its, name, sofile, steps)
    if not result['ok']:
      if (result['error'].startswith('the object is mapped under this name')
          and interp.flags['interpret'] != 'off'):
        from . import image
        tiered.warn_mapped_name(name, result['error'])
        imodule = image.load(interp, _filenames.icurryfilename(sofile),
                             _program_path(interp, sofile))
        return interp._import_(imodule)
      raise exceptions.LoadError('cannot load %r: %s' % (sofile, result['error']))
    shlib = owner.shlib
    tiered._refresh(name, interp)
  else:
    shlib = curryrt.SharedCurryModule(sofile, interp._its)
    _ordinary_objects.setdefault(os.path.realpath(sofile), digest)
  # The runtime keeps one registry entry per module name for as long as a
  # library of that name is loaded, and a second library joins the entry of
  # the first.  _check_before_open refused such a file before the open; this
  # is the backstop for an object without the SONAME of its module, whose
  # name is known only now.
  _refuse_other_file(shlib.info.fullname, shlib.info.sofilename, sofile)
  _objects[name] = sofile, digest
  bom = shlib.bom
  # The metadata of the record carries the keys of the optimizer passes that
  # ran on the module, so no pass runs again on a module without bodies
  # (interpreter.optimize), as on the former runtime.  The merge key of the
  # built-ins stays behind: the merge adds the exported built-ins, which the
  # record does not list (toolchain.mergebuiltins).
  metadata = {
      key: value for key, value in bom.metadata.items()
                 if key.startswith(OPTIMIZER_PREFIX) or key in ('all.fint', 'all.interface')
    }
  metadata['cxx.shlib'] = shlib
  imodule = icurry_types.IModule.fromBOM(
      fullname  = bom.fullname
    , imports   = bom.imports
    , types     = bom.types
    , functions = bom.functions
    , mdkey     = 'cxx.material'
    , filename  = source_file(bom.filename, sofile)
    , aliases   = bom.aliases
    , metadata  = metadata
    )
  result = interp._import_(imodule, _saved_payload=_saved_payload)
  logger.info('module %s: compiled object loaded (%s)', imodule.fullname, sofile)
  return result
