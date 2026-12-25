from .. import config, exceptions, icurry, inspect, toolchain, utility
from ..typecheck import defaulting, goals
from ..toolchain import _findcurry
from ..utility.binding import binding
from ..utility.strings import ensure_str
from ..utility.procfork import work as fork_work
from ..objects import handle
import contextlib, io, logging, os

logger = logging.getLogger(__name__)

__all__ = ['load', 'save']

def load(interp, filename, **kwds):
  '''
  Loads a Curry module saved with :func:`save`.

  Aside from how the file is located, this follows the import protocol, so the
  module is added to the interpreter's ``modules`` dict.

  Args:
    filename:
      The path to a file to load.  The file type and suffix must match the
      interpreter.
    from_plan:
      True when the import plan loads the current object of a module it
      imports, False for a file the user named (the C++ backend decides
      some refusals by it; see its loader).

  Returns:
    A :class:`CurryModule <{0}.objects.CurryModule>`.
  '''
  logger.info('Loading %r', filename)
  be = interp.backend
  if not filename.endswith(be.object_file_extension):
    raise exceptions.PrerequisiteError(
        'Cannot load %r into the %r backend.  Expecting extension %r.'
            % (filename, be.backend_name, be.object_file_extension)
      )
  cymodule = be.load_module(interp, filename, **kwds)
  if logger.isEnabledFor(logging.INFO):
    h = handle.getHandle(cymodule)
    logger.info(
        'Loaded Curry module %r from %r (%r type%s, %r symbol%s)'
      , h.fullname, filename
      , len(h.types), '' if len(h.types) == 1 else 's'
      , len(h.symbols), '' if len(h.symbols) == 1 else 's'
      )
  return cymodule

@_findcurry.with_loader_inputs
def save(interp, cymodule, filename=None, goal=None, **kwds):
  '''
  Saves a Curry module.

  Args:
    cymodule:
      The argument to dump.  Must be a valid argument to inspect.geticurry.

    filename:
      A file name, stream, or None.  If None, a string is returned.  Otherwise,
      the file is created, if specified, and the output is written to the file
      or stream.

    goal:
      The goal the saved program evaluates when it runs, unless ``-g`` on
      its command line names another.  A program needs one: without
      ``goal`` the call raises ``ValueError`` (issue #35).  To save a module
      without a main program, for :func:`load`, pass ``module_main=False``.
      A goal with class constraints and no signature is defaulted with the
      table of the PAKCS REPL at run time; the file records its type, so it
      runs from any directory.  A goal the table cannot default raises
      here, at save time.  On the C++ backend the saved file is C++ source,
      and its record names the source of the module relative to the
      directory of the object (the product directory beside the source,
      ``.curry/<subdir>/``).  Compile the file in that directory, as
      ``sprite-make --so`` does; an object compiled elsewhere loads, but
      its module has no source file (``backends.cxx.loader.source_file``).

    kwds:
      Additional keyword arguments passed to ``IBackend.write_module``.
      Possibly specific to the backend.
  Returns:
    If ``filename`` is None, the module contents are returned as a string.
    Otherwise, None.
  '''
  icy = inspect.geticurry(cymodule)
  if not isinstance(icy, icurry.IModule):
    raise exceptions.ModuleLookupError(
        'Cannot get ICurry for %r object' % type(cymodule).__name__
      )
  if goal is not None:
    goal = ensure_str(goal)
    symbol = interp._symbol('%s.%s' % (icy.fullname, goal)) # Raises SymbolLookupError on failure
    goalscheme = goal_scheme_text(interp, symbol)
    if goalscheme is not None:
      kwds['goalscheme'] = goalscheme
  elif kwds.get('module_main', True):
    raise ValueError(
        'curry.save needs a goal: pass goal=NAME to name the goal the saved '
        'program evaluates, or module_main=False to save a module without a '
        'main program'
      )
  h = handle.getHandle(interp._import_(icy))
  icy = compilable_icurry(interp, cymodule, h.icurry)
  if logger.isEnabledFor(logging.INFO):
    logger.info(
        'Saving Curry module %r to %r (%r type%s, %r symbol%s)'
      , icy.fullname, filename or '<string>'
      , len(h.types), '' if len(h.types) == 1 else 's'
      , len(h.symbols), '' if len(h.symbols) == 1 else 's'
      )
  if kwds.pop('interfaces', False):
    from ..typecheck import exprtype
    iface = interp.sigtable.interface(cymodule)
    if iface is not None:
      icy.update_metadata({'all.fint': iface.data.decode('utf-8')})
      generation = getattr(getattr(cymodule, '.icurry'), '_loaded_generation', None)
      if generation is not None:
        text = generation.texts.get('.icurry')
        if text is not None:
          icy.update_metadata({'all.interface': text.decode('utf-8')})
      else:
        try:
          with open(exprtype.icurry_filename(iface.path), encoding='utf-8') as stream:
            icy.update_metadata({'all.interface': stream.read()})
        except OSError:
          pass
  be = interp.backend
  target_object = be.compile(interp, icy)
  if isinstance(filename, str):
    with open(filename, 'w', encoding='utf-8') as stream:
      be.write_module(target_object, stream, goal=goal, **kwds)
  elif not filename:
    stream = io.StringIO()
    be.write_module(target_object, stream, goal=goal, **kwds)
    return stream.getvalue()
  else:
    stream = filename
    be.write_module(target_object, stream, goal=goal, **kwds)


def goal_scheme_text(interp, symbol):
  '''
  The FlatCurry type of a goal as text for the footer of a saved module, or
  None for a goal without dictionary parameters.  Applies the table of the
  PAKCS REPL once, so that a goal the table cannot default fails here.

  Raises:
    CurryTypeError:
        The goal has parameters but no type, or the table cannot default
        its constraints.
  '''
  if symbol.info.arity == 0:
    return None
  scheme = interp.sigtable.lookup(symbol, required=True)
  if not scheme.ndicts:
    return None
  defaulting.default_scheme(
      scheme, type_arity=goals.type_arity(interp)
    , hint='add a type signature to the goal'
    )
  return goals.flat_type_text(scheme)

def compilable_icurry(interp, cymodule, icy):
  '''
  The ICurry to compile for a saved module.  A module loaded from generated
  code holds its bill of materials: every function body is ``IExempt`` and
  the code lives in the metadata, so compiling it again would write a
  failing stub for every function.  The ICurry with the bodies is read from
  the ICurry file of the module in that case, and taken through the steps of
  an import (the merge of the built-ins, the validation, the passes of the
  optimizer), so the text saved from a module that runs from its object is
  the text saved from the same module interpreted (issue #113).
  '''
  functions = list(icy.functions.values())
  exempt = [
      f for f in functions
        if isinstance(getattr(f.body, 'block', None), icurry.IExempt)
    ]
  if not exempt:
    return icy
  icyfile = inspect.geticurryfile(cymodule)
  if icyfile is None:
    raise exceptions.CompileError(
        'cannot save %s: %d of its %d functions have no ICurry body and no '
        'ICurry text file is found beside %r'
            % (icy.fullname, len(exempt), len(functions), icy.filename)
      )
  logger.info('Reading the ICurry of %s from %s', icy.fullname, icyfile)
  complete = toolchain.loadicurry(icyfile)
  complete.filename = icy.filename
  toolchain.mergebuiltins(complete, interp.backend)
  toolchain.validatemodule(complete)
  # The passes read the module under its name among the loaded modules
  # (the call graph of inline_calls, the aliases, the monadic analysis).
  # At the import they found the ICurry with the bodies there; here they
  # would find the bill of materials, where no function has a body or lies
  # on a cycle, and record a recursive function as an inline body.  The
  # complete ICurry stands in for the module while the passes run.
  with _standing_in(interp, cymodule, complete):
    interp._optimize(complete)
  return complete


@contextlib.contextmanager
def _standing_in(interp, cymodule, imodule):
  '''
  Binds ``imodule`` under the full name of ``cymodule`` in a private view
  of the loaded modules for the duration of the block. Other contexts
  keep seeing the loaded module, including if optimization raises.
  '''
  h = handle.getHandle(cymodule)
  with interp._private_modules(imodule):
    # Analysis looks up full module names before traversing namespaces.
    # The shallow registry copy still shares its package objects, so do
    # not bind into a namespace's ICurry (issue #308).
    with binding(interp.modules, h.fullname, imodule):
      yield


SAVED_IMPORTS_SUFFIX = '.imports'


def _saved_record(filename):
  import json
  def fingerprint(value):
    return isinstance(value, str) and len(value) == 64 \
        and all(char in '0123456789abcdef' for char in value)
  try:
    with open(filename + SAVED_IMPORTS_SUFFIX, encoding='ascii') as stream:
      record = json.load(stream)
    if not isinstance(record, dict) or record.get('version') != 1 \
        or not isinstance(record.get('imports'), dict) \
        or not fingerprint(record.get('identity')) \
        or any(not isinstance(name, str) or not name or not fingerprint(value)
               for name, value in record['imports'].items()):
      raise ValueError('invalid saved dependency record')
    return record
  except FileNotFoundError:
    return None
  except ValueError as error:
    raise exceptions.LoadError('invalid saved dependency record') from error


def _saved_snapshot(interp, names):
  from ..toolchain import _findcurry, _interfaces
  with _findcurry.resolving(interp):
    result = _interfaces.object_snapshot(names, interp.path)
    for name in names:
      generation = _findcurry.loaded_generation(name)
      if generation is not None and generation.object:
        path = _findcurry.verify_product(generation, generation.object)
        _findcurry.verify_product(generation, path + SAVED_IMPORTS_SUFFIX)
        record = _saved_record(path)
        if record is not None:
          result[name] = record['identity']
    return result


@fork_work
def record_saved_imports(interp, module, filename):
  """Keep dependency provenance beside the unmodified linked object."""
  import json
  from ..backends.cxx import compiler
  from ..backends.cxx.toolchain import Cpp2So
  names = Cpp2So._read_stamp_records(filename)[2]
  if names is None:
    names = handle.getHandle(module).icurry.imports
  record = dict(version=1, compiler=compiler.FORMAT_VERSION,
      imports=_saved_snapshot(interp, names),
      identity=_saved_snapshot(interp, [module.__name__])[module.__name__])
  from .. import cache
  cache.write_file(filename + SAVED_IMPORTS_SUFFIX, json.dumps(record, sort_keys=True) + '\n')


def _import_witness(interp, names):
  """Retain the loaded dependencies whose receipts a compiled load checks."""
  witness = {}
  pending = list(names)
  while pending:
    name = pending.pop()
    if name in witness:
      continue
    module = interp.modules.get(name)
    generation = _findcurry.loaded_generation(name, interp)
    witness[name] = (module, generation, getattr(module, '.session', None))
    if module is not None:
      imports = (name for name, _ in generation.imports) if generation else \
          handle.getHandle(module).icurry.imports
      pending.extend(imports)
  return witness


def verify_saved_imports(interp, filename):
  """Refuse incompatible saved code and return its pre-check witness."""
  from ..backends.cxx import compiler
  try:
    record = _saved_record(filename)
    if record is None:
      # Ordinary build products carry an ABI/input/import stamp instead.
      # Saved objects have no such stamp and must ship their side record.
      from ..backends.cxx.toolchain import Cpp2So
      names = Cpp2So._read_stamp_records(filename)[2] or ()
      witness = _import_witness(interp, names)
      if Cpp2So(interp).stamp_is_current(filename, check_source=False):
        return witness
      raise exceptions.LoadError('missing saved dependency record')
    witness = _import_witness(interp, record['imports'])
    if record['imports'] != _saved_snapshot(interp, record['imports']):
      raise exceptions.LoadError('saved object dependencies changed; save it again')
    if record.get('compiler') != compiler.FORMAT_VERSION:
      reason = ('compiler generation missing' if 'compiler' not in record else
          'compiler generation %s does not match %s'
              % (record['compiler'], compiler.FORMAT_VERSION))
      raise exceptions.LoadError(
          'saved object dependencies changed; save it again (%s)' % reason)
    return witness
  except exceptions.LoadError as error:
    error.saved_dependencies_changed = True
    raise
