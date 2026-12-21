'''
Code for converting the intermediate representation to executable code.

A module loaded from its compiled object carries its info tables and data
types in its metadata (cxx.material; see loader.py), and the materializer
returns them.  A module imported from its ICurry gets info tables and data
types made at run time (Module::create_infotable, Module::create_type).  Under
the interpreter flag ``interpret`` the functions of such a module are
interpreted: the materializer compiles the body of each function into the
bytecode of the runtime (bytecode.py) and attaches it to the info table
(curryrt/icurry.hpp).

With the flag 'off' the plan of the toolchain compiles every module it
loads, but a module imported from an ICurry object (curry.import_(imodule))
never goes through the plan, and its functions got no step: the first
evaluation of one crashed the process (issue #102).  Now such a function
gets the trap step of the runtime (curryrt/module.hpp), and the module compiles
on its first use: the trap calls ``first_use``, which generates the C++ of
the ICurry object in hand and compiles it with the step of the toolchain
that sprite-make --so runs (Cpp2So), loads the object, whose load binds its
slots to the tables of the module (the binding in curryrt/dynload.hpp), and
swaps the steps (curryrt.tiered_adopt); then the step
runs compiled.  So a user who asked for compiled code gets it, and the
plan's own import of an ICurry object, which only generates code
(ICurry2TargetSource), compiles nothing.

Where the products go (``compile_pending``).  The products beside a source
and the entries of the product cache belong to the translation of the
texts on disk: a later import of the module by name loads them.  So the
C++ goes beside the source, and the object into the product cache, only
when the object in hand is that translation (``is_translation``: the ICurry text
beside the source, read again and taken through the merge and the passes
of an import, has the structure of the object).  There a current object
whose generated file has the same text is adopted without a compile, and
the product cache is asked before the compiler, as the plan does.  A
transformed object (an experiment of the optimizer, a test), a module
without a source file, and every module of a process whose inline budget
is not the environment's (tiered._foreign_flags; issue #116) compile into a
directory of the process (tiered._tmpdir), which the product cache leaves
out.  A function that still has no code when it is called raises
EvaluationError that names the function and its module and the reason: the
compile failed, or COMPILE_ON_FIRST_USE is False (the hook of the tests).

The body of a function may name a function of its module that the loader has
not reached yet.  The resolver makes the info table of such a function on
demand; the loader finds it and attaches the body when it reaches it.
'''

from ...common import F_STATIC_OBJECT, T_FUNC
from ...exceptions import CompileError
from . import bytecode, curryrtbindings as curryrt
from ..generic import compiler as generic
from ... import cache, config, icurry, objects
from ...objects import handle
from ...toolchain import _filenames, _productlock
from ...utility import visitation
from ...utility.locking import native_metadata
import logging, os, time, weakref

logger = logging.getLogger(__name__)

# Whether the unavailability of the JIT was logged in this process.
_JIT_WARNED = False

def jit_threshold():
  '''The call count of the hot tier (SPRITE_JIT_THRESHOLD, 100 by default).'''
  try:
    return max(1, int(os.environ.get('SPRITE_JIT_THRESHOLD', '100')))
  except ValueError:
    return 100

# The bytecode of every interpreted function, by full name, for
# inspect.getimpl (implementation.py).  An interpreted table lives for the
# life of the process (Module::clear keeps it), so its code is kept as long.
BYTECODE = {}

# Whether a module imported from an ICurry object compiles on its first use
# under interpret:off (first_use).  A test sets it to False to reach the
# error of the trap step.
COMPILE_ON_FIRST_USE = True

def _static(obj):
  '''Whether a table or type belongs to a compiled object.'''
  return bool(obj.flags & F_STATIC_OBJECT)

def type_primitive(native, datatype):
  typeobj = native.get_builtin_type(datatype.name)
  # Optional package names may be shadowed by ordinary source declarations.
  # An empty constructor list denotes an external type after validation.
  # A loaded summary can also carry a previously bound native table.
  if (datatype.fullname == 'Network.Socket.Socket' and datatype.constructors
      and datatype.metadata.get('cxx.material') != typeobj):
    return None
  return typeobj


def materialize(interp, iobj, moduleobj):
  materializer = Materializer(interp, moduleobj)
  return materializer.materialize(iobj)

# These library wrappers must observe a configuration before $!/$!! can
# normalize shared graph nodes. No other ordinary definition is replaceable.
LIBRARY_PRIMITIVE_WRAPPERS = {
    'System.IO.Unsafe.isVar': (2, 'isVar v = prim_isVar $! v'),
    'System.IO.Unsafe.identicalVar': (3, 'identicalVar x y = (prim_identicalVar $! y) $! x'),
    'System.IO.Unsafe.isGround': (2, 'isGround v = prim_isGround $!! v'),
    'System.IO.Unsafe.showAnyTerm': (1, 'showAnyTerm x = prim_showAnyTerm $!! x'),
}

def primitive_wrapper_names(filename, interp=None, generation=None):
  """Effective wrapper authorization, shared by selection and freshness."""
  if not filename:
    return []
  from ...toolchain import _findcurry
  filename = _filenames.sourcefilename(filename)
  if generation is None:
    generation = _findcurry.generation_for_source(filename, interp)
  name = generation.name if generation is not None else _filenames.module_name(filename)
  candidates = {fullname: expected[1]
      for fullname, expected in LIBRARY_PRIMITIVE_WRAPPERS.items()
      if fullname.rpartition('.')[0] == name}
  if not candidates:
    return []
  source = os.path.join(config.system_curry_path(), *name.split('.')) + '.curry'
  try:
    if not (os.path.samefile(filename, source) or
        _findcurry.is_loader_snapshot(name, filename,
            records=generation.inputs if generation is not None else None)):
      return []
    with open(source, encoding='utf-8') as stream:
      lines = stream.read().splitlines()
    return sorted(fullname for fullname, definition in candidates.items()
        if definition in lines)
  except OSError:
    return []

def _library_primitive_wrapper(function, module):
  expected = LIBRARY_PRIMITIVE_WRAPPERS.get(function.fullname)
  return expected is not None and module is not None and function.arity == expected[0] \
      and function.fullname in primitive_wrapper_names(module.filename,
          generation=getattr(module, '_loaded_generation', None))

def externalize_primitive_wrappers(module):
  from ...utility.proptree import proptree
  # Analysis must see the implementation that materialization will select.
  # Inlining the library's strictness wrapper would force variables before
  # the configuration-sensitive primitive gets to observe them.
  for function in module.functions.values():
    if _library_primitive_wrapper(function, module):
      function.body = icurry.IExternal(function.fullname)
      function._inline_shape = None
      function._metadata = proptree({
          key: value for key, value in function.metadata._asdict.items()
          if key not in ('all.inline_body', 'all.alias_target', 'all.unfolding')})

def function_primitive(native, function, module=None):
  # ICurry lowers nondeterministic rules to Prelude.(?), including its own
  # source rules. This compiler intrinsic must not recursively call itself.
  intrinsic = function.fullname == 'Prelude.?'
  if not (function.is_external or function.is_builtin or intrinsic or
          _library_primitive_wrapper(function, module)):
    return None
  info = native.get_builtin_symbol(function.name)
  if info is not None and info.arity != function.arity:
    # A merged builtin with a different shape is still an unresolved external.
    # In particular, old unsupported Prelude descriptors can have stale arities.
    if function.is_builtin:
      function.body = icurry.IExternal(function.fullname)
    return None
  return info


class Materializer(object):
  def __init__(self, interp, moduleobj):
    self.interp = interp
    self.moduleobj = moduleobj
    h = handle.getHandle(moduleobj)
    self.M = h.backend_handle
    self.imodule = h.icurry
    self.interpret = interp.flags['interpret'] != 'off'
    # The JIT (the flag jit: 'eager' compiles the functions of the module
    # when it is loaded, 'hot' compiles the functions that run; issue #65,
    # curry.backends.cxx.llvmjit).  When it cannot run, the functions stay
    # interpreted and the reason is logged once per process. The cxx
    # backend registers whole-module jobs at module_loaded instead.
    from .jit import backend
    jit = interp.flags.get('jit', 'off')
    self.jit = (
        jit if jit != 'off' and interp.flags['interpret'] in ('new', 'all')
        and backend(interp) == 'llvm' else ''
      )
    if self.interpret:
      # The bytecode of other modules, and a compiled object bound to them
      # (curryrt/dynload.hpp), name the tables of this module by address.
      self.M.keep_tables()

  @native_metadata
  def materialize(self, iobj):
    info = iobj.metadata.get('cxx.material')
    if info is not None:
      assert isinstance(info, (curryrt.DataType, curryrt.InfoTable))
      return info
    else:
      return self.materializeEx(iobj)

  @visitation.dispatch.on('iobj')
  def materializeEx(self, iobj):
    assert False

  @materializeEx.when(icurry.IType)
  def materializeEx(self, itype):
    typeobj = type_primitive(self.M, itype)
    if typeobj is None:
      # The static type of the compiled object of the module (Module::link),
      # for a type the merge of the built-ins adds without its material and
      # the runtime does not register (the tuples and (->) of the Prelude).
      # A table made here instead would replace the entry of the module, and
      # a reset under tiered execution, where the tables of every module are
      # kept, would keep it and the object with it: Prelude.so stayed mapped
      # across a reset into interpret:all.
      typeobj = self.M.get_type(itype.name)
      if typeobj is not None and not _static(typeobj):
        typeobj = None
    if typeobj is None:
      infos = [
          self.M.create_infotable(
              ictor.name, ictor.arity, tag
            , ictor.metadata.get('all.flags', 0)
            )
            for tag,ictor in enumerate(itype.constructors)
        ]
      typeobj = self.M.create_type(
          itype.name, infos, itype.metadata.get('all.flags', 0)
        )
    return typeobj

  @materializeEx.when(icurry.IFunction)
  def materializeEx(self, ifun):
    info = function_primitive(self.M, ifun, self.imodule)
    if info is not None and info.tag == T_FUNC:
      return self.M.bind_builtin_symbol(ifun.name, ifun.arity)
    info = self.M.get_infotable(ifun.name)
    if info is None:
      info = self.create_function(ifun)
    # A table with a step keeps it: the function of a module of this name
    # that another interpreter of the process loaded, interpreted or swapped
    # to compiled code (see tiered.py), runs as it did.  A module that left
    # its interpreter handed its tables over without their steps
    # (Module::retire; issue #114), so a module made again attaches its own
    # code.
    if not info.has_step:
      if self.interpret:
        self.attach(ifun, info)
      else:
        self.trap(info)
    return info

  def create_function(self, ifun):
    '''A function table made at run time, without a step.'''
    return self.M.create_infotable(
        ifun.name, ifun.arity, T_FUNC, ifun.metadata.get('all.flags', 0)
      )

  def attach(self, ifun, info):
    '''Compiles the body of ``ifun`` and attaches it to ``info``.'''
    code = bytecode.compile_function(ifun, self)
    logger.debug(
        'Interpreting %s: %d units, %d constants', ifun.fullname
      , len(code.code), len(code.consts)
      )
    curryrt.icurry_attach(
        self.M, info, code.code, code.consts, code.nregs, code.nvars, code.nstack
      )
    BYTECODE[ifun.fullname] = code
    if self.jit:
      # Eager: queued, and the backend compiles the queue in one LLVM
      # module when the module is loaded (module_loaded) or before an
      # evaluation.  Hot: the thread of the hot tier compiles the function
      # when its calls reach the threshold.
      from . import llvmjit
      try:
        if self.jit == 'hot':
          llvmjit.start_hot_tier(self.interp._its, jit_threshold())
        else:
          llvmjit.enqueue(info, ifun.fullname)
      except llvmjit.Unavailable as exc:
        global _JIT_WARNED
        if not _JIT_WARNED:
          _JIT_WARNED = True
          logger.warning('The JIT is unavailable; the functions stay interpreted: %s', exc)
        self.jit = ''

  def trap(self, info):
    '''
    Gives ``info`` the trap step and records the module as pending its
    compile on first use (see the module docstring).
    '''
    curryrt.install_trap(info)
    name = (self.interp._its.registry_id, self.imodule.fullname)
    entry = _PENDING.get(name)
    if entry is None or entry.module() is not self.moduleobj:
      _PENDING[name] = Pending(self.interp, self.moduleobj)

  # The resolver of the emitter (see bytecode.compile_function).
  def symbol(self, fullname):
    '''
    The info table of a function or constructor.  A function of this module
    not yet materialized gets its table now; the loader attaches its body
    when it reaches it.
    '''
    prefix = self.imodule.fullname + '.'
    if fullname.startswith(prefix):
      name = fullname[len(prefix):]
      info = self.M.get_infotable(name)
      if info is not None:
        return info
      ifun = self.imodule.functions.get(name)
      if ifun is not None:
        return self.create_function(ifun)
    try:
      return self.interp._symbol(fullname).info
    except Exception as exc:
      raise CompileError(
          'cannot resolve symbol %r in module %r: %s'
          % (fullname, self.imodule.fullname, exc)
        )

  def tag(self, fullname):
    return self.symbol(fullname).tag

  def datatype(self, fullname):
    typedef = self.symbol(fullname).typedef
    if typedef is None:
      raise CompileError(
          'symbol %r has no data type in module %r'
          % (fullname, self.imodule.fullname)
        )
    return typedef


# The compile on first use
# ========================

class Pending(object):
  '''
  A module imported from an ICurry object under interpret:off: its function
  tables carry the trap step until its first use compiles it.  The module
  and its interpreter are held weakly; a module that was unloaded compiles
  nothing.  ``currypath`` is the search path of the imports of the module
  (module_loaded),
  which the compile of the module needs for its imports.
  '''
  def __init__(self, interp, moduleobj):
    self.interp = weakref.ref(interp)
    self.module = weakref.ref(moduleobj)
    self.currypath = None
    self.compiled = False

  @property
  def name(self):
    moduleobj = self.module()
    return None if moduleobj is None else moduleobj.__name__

# The pending modules by registry identity and full name.  A module of a name made again replaces
# the entry; an entry whose module is gone is dropped when it is met.
_PENDING = {}

@native_metadata
def module_loaded(interp, moduleobj, currypath):
  '''
  Called when the import of a module ends (IBackend.module_loaded).  Records
  the search path of the import for the compile on first use of a pending
  module.
  '''
  h = handle.getHandle(moduleobj)
  if interp.flags['interpret'] != 'off' and not h.is_package \
      and h.icurry.metadata.get('cxx.shlib') is None \
      and logger.isEnabledFor(logging.INFO):
    from . import toolchain
    reason = 'no object'
    if interp.flags['interpret'] == 'all':
      reason = 'policy interpret:all'
    elif config.cxx_tool() is None:
      reason = 'compiler is missing'
    elif h.icurry.filename:
      sofile = _filenames.replacesuffix(
          _filenames.icurryfilename(h.icurry.filename), config.module_object_suffix())
      if os.path.isfile(sofile):
        reason = 'stale object (%s)' % toolchain.Cpp2So(interp=interp).stale_reason(
            sofile, currypath)
    logger.info('module %s: interpreted (%s)', h.icurry.fullname, reason)
  entry = _PENDING.get((getattr(moduleobj, '.interp')._its.registry_id, moduleobj.__name__))
  if entry is not None and entry.module() is moduleobj:
    entry.currypath = list(currypath)

@native_metadata
def is_pending(moduleobj):
  '''Tells whether ``moduleobj`` waits for its compile on first use.'''
  entry = _PENDING.get((getattr(moduleobj, '.interp')._its.registry_id, moduleobj.__name__))
  return entry is not None and entry.module() is moduleobj \
      and not entry.compiled

@native_metadata
def _owner(info):
  '''The pending entry of the module that owns the table ``info``, or None.'''
  for name, entry in list(_PENDING.items()):
    moduleobj = entry.module()
    if moduleobj is None:
      del _PENDING[name]
      continue
    M = handle.getHandle(moduleobj).backend_handle
    owned = M.get_infotable(info.name)
    if owned is not None and owned.address == info.address:
      return entry
  return None

def first_use(info):
  '''
  The hook of the trap step (curryrt.set_trap_hook): compiles the module of the
  table ``info`` and swaps its steps, so that the trap runs the compiled
  step.  Returns None when the table has its code now, else the reason it
  has not, which the error of the trap names.  Runs inside a rewrite step,
  on the thread that evaluates.
  '''
  entry = _owner(info)
  if entry is None:
    return 'its module is no longer loaded'
  if entry.compiled:
    # The object was adopted and left this table trapped: the object has
    # no step of this name.  A second compile would not give it one.
    return 'the compiled object has no step for it'
  if not COMPILE_ON_FIRST_USE:
    return 'the compile on first use is turned off ' \
           '(curry.backends.cxx.materialize.COMPILE_ON_FIRST_USE)'
  try:
    compile_pending(entry)
  except (KeyboardInterrupt, SystemExit):
    raise
  except BaseException as exc:
    if curryrt._curryrtbindings._is_mapping_refusal(exc):
      raise
    logger.warning(
        'cannot compile module %r on its first use: %s', entry.name, exc
      )
    return 'the compile failed: %s' % exc
  if curryrt.is_trapped(info):
    return 'the compiled object has no step for it'
  return None

def compile_pending(entry):
  '''
  Compiles a pending module and swaps its steps: the compile on first use.
  The pending imports of the module compile first, because an object names
  the objects of its imports.  The tables of the module are kept for the
  process and its binding goes on record (tiered.py); the load binds the
  slots of the object to the tables the nodes and the Python objects hold.
  The C++ of the ICurry object in hand goes beside the source when the
  object is the translation on disk (is_translation) under the optimizer
  flags of the environment (tiered._foreign_flags), else into a directory
  of the process (see the module docstring); a current object beside the
  source is adopted as it is (current_object), else Cpp2So compiles the
  file, as sprite-make --so does; the runtime loads the object and swaps the
  steps (curryrt.tiered_adopt).  Raises CompileError when a step fails; the
  module then stays trapped.
  '''
  from . import image, tiered, toolchain
  interp = entry.interp()
  moduleobj = entry.module()
  if interp is None or moduleobj is None:
    raise CompileError('the module is no longer loaded')
  h = handle.getHandle(moduleobj)
  imodule = h.icurry
  M = h.backend_handle
  name = imodule.fullname
  for depname in imodule.imports:
    dep = _PENDING.get((interp._its.registry_id, depname))
    if dep is not None and not dep.compiled \
        and dep.module() is interp.modules.get(depname):
      compile_pending(dep)
  cxx = config.cxx_tool()
  if cxx is None:
    raise CompileError(
        'no C++ compiler is installed at %r; on Windows use Visual Studio 2017 or '
        'newer, or its Build Tools, with the workload "Desktop development with C++" '
        'and the component "C++ Clang tools for Windows", or clang-cl on PATH. Sprite '
        'finds it itself.'
      % config.installed_path('tools', 'cxx')
      )
  currypath = entry.currypath
  if currypath is None:
    currypath = list(interp.path)
  t0 = time.monotonic()
  # Compiled code binds to the tables: they live for the process, as the
  # tables of an interpreted module do (Module::clear), and a module of this
  # name made again takes them back.
  M.keep_tables()
  tiered._register_binding(moduleobj)
  # ICurry-object imports may have compiled without ever needing an image.
  # Establish their summaries before save records the import provenance;
  # is_translation below can otherwise create an image after that snapshot.
  image._import_images(interp, imodule.imports, currypath)
  text = interp._save(moduleobj, None, module_main=False)
  generation = getattr(imodule, '_loaded_generation', None)
  cpp2so = toolchain.Cpp2So(interp, first_use=generation)
  # The products go beside the source when the optimizer flags are the
  # environment's and the object in hand is the translation on disk: a
  # budget of the process alone shapes code the ABI stamp does not tell
  # apart (tiered._foreign_flags; issue #116).  The cheap test comes first:
  # is_translation reads the ICurry text again and runs the passes.
  cppfile = None
  if not tiered._foreign_flags(interp) and is_translation(interp, imodule):
    cppfile = product_file(imodule)
  sofile = None
  if cppfile is not None:
    sofile = current_object(cpp2so, cppfile, text, currypath)
    if sofile is not None:
      logger.info('Adopting the object of %s on its first use: %s', name, sofile)
  else:
    cppfile = process_file(interp, imodule)
  if sofile is None:
    # Save text atomically under the file lock, then release it before
    # Cpp2So prepares its dependencies through the interpreter. It owns the
    # production lock for compilation/publication and accepts another winner.
    with _productlock.locked(cppfile):
      cpp2so.verify_first_use()
      cache.write_file(cppfile, text)
      if generation is not None:
        generation.digests[os.path.realpath(cppfile)] = image.digest(cppfile)
    sofile = cpp2so(cppfile, currypath, is_sourcefile=True)
  steps = []
  for ifun in imodule.functions.values():
    info = M.get_infotable(ifun.name)
    if info is not None and curryrt.is_trapped(info):
      steps.append((
          ifun.name, generic.mangle(ifun.splitname(), generic.STEP_FUNCTION)
        , info
        ))
  result = curryrt.tiered_adopt(interp._its, name, sofile, steps)
  if not result['ok']:
    curryrt._curryrtbindings._mapping_rethrow_refusal(result['error'])
    output = result['output'].strip()
    raise CompileError(
        'cannot load the object of module %r: %s%s'
      % (name, result['error'], '\n' + output if output else '')
      )
  entry.compiled = True
  shlib = M.shlib
  if shlib is not None and imodule.metadata.get('cxx.shlib') is None:
    imodule.update_metadata({'cxx.shlib': shlib})
    generation = getattr(imodule, '_loaded_generation', None)
    if generation is not None:
      generation.acquire_object(sofile)
  logger.info(
      'Compiled %s on its first use in %.2f s; %d function%s swapped'
    , name, time.monotonic() - t0, result['swapped']
    , '' if result['swapped'] == 1 else 's'
    )

def is_translation(interp, imodule):
  """Compare a Python-built module with the current translation on disk."""
  from ...toolchain import _loadcurry, _mergecurry
  from . import image
  filename = imodule.filename
  if not filename or not filename.endswith('.curry'):
    return False
  try:
    fresh = _loadcurry.loadicurry(filename)
  except (OSError, ValueError) as exc:
    logger.debug('cannot read %r (%s)', filename, exc)
    return False
  _mergecurry.mergebuiltins(fresh, interp.backend)
  image.optimize(interp, fresh)
  return fresh == imodule

def current_object(cpp2so, cppfile, text, currypath):
  '''
  The current object of the module beside ``cppfile``, the generated file
  beside the source, for the generated code ``text``: the object there,
  when its generated file has the text and the object is not stale
  (Cpp2So.is_stale: its stamp and the objects of its imports); else the
  object the product cache places for the texts on disk (Cpp2So.restore),
  when the generated file it places has the text.  None when there is
  neither: the module compiles.  ``currypath`` is the search path of the
  imports of the module (module_loaded).
  '''
  sofile = _filenames.replacesuffix(cppfile, config.module_object_suffix())
  if _text_of(cppfile) == text and os.path.isfile(sofile) \
      and not cpp2so.is_stale(sofile, currypath):
    return sofile
  restored = cpp2so.restore(cppfile, currypath, is_sourcefile=True)
  if restored is not None and _text_of(cppfile) == text:
    return restored
  return None

def _text_of(filename):
  '''The text of a file, or None when it cannot be read.'''
  try:
    with open(filename, 'r', encoding='utf-8') as stream:
      return stream.read()
  except (OSError, UnicodeDecodeError):
    return None

def product_file(imodule):
  '''
  The generated file of the module in the product directory beside its
  source, as the plan writes it, when the module has a source file and the
  directory can be written; else None.
  '''
  filename = imodule.filename
  if filename and filename.endswith('.curry'):
    cppfile = _filenames.replacesuffix(filename, '.cpp')
    directory = os.path.dirname(cppfile)
    try:
      os.makedirs(directory, exist_ok=True)
    except OSError:
      pass
    else:
      if os.access(directory, os.W_OK):
        return cppfile
  return None

def process_file(interp, imodule):
  '''
  The generated file of the module in the directory of the process
  (tiered._tmpdir), in the layout of a product directory, which the
  toolchain reads the module name from.  The product cache leaves the
  directory out (_productcache.excluded).
  '''
  from . import tiered
  directory = os.path.join(
      tiered._tmpdir(), 'firstuse', str(interp._its.registry_id), imodule.fullname, '.curry'
    , config.intermediate_subdir()
    )
  os.makedirs(directory, exist_ok=True)
  return os.path.join(directory, imodule.name + '.cpp')

curryrt.set_trap_hook(first_use)
