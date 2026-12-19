from ..generic.eval import evaluator
import os
from ... import backends
from . import (
    compiler, curryrtbindings, fundamental_symbols, implementation, llvmjit, loader
  , materialize, tiered, toolchain, jit
  )
from ...objects.handle import getHandle

# Retired tables can hold names and types borrowed from compiled code.
_retired_libraries = []

class IBackend(backends.IBackend):
  @property
  def backend_name(self):
    return 'cxx'

  @property
  def extend_plan_skeleton(self):
    return toolchain.extend_plan_skeleton

  @property
  def compile(self):
    return compiler.compile

  def get_interpreter_state(self, interp):
    return interp._its

  def init_interpreter_state(self, interp):
    if getattr(interp, '_its', None) is not None:
      tiered.cancel(interp)
    # Apply completed swaps before kept tables are reused by the new session,
    # outside the JIT lock: the apply may wait for the heap.
    curryrtbindings.icurry_apply_posted()
    curryrtbindings._curryrtbindings._heap_drain()
    jit.select(interp)
    interp._jit_selection = interp.flags['jit_backend']
    previous = getattr(interp, '_its', None)
    interp._its = curryrtbindings.InterpreterState()
    interp._native_process = os.getpid()
    if previous is not None:
      interp._its.inherit_registry(previous)
    curryrtbindings.icurry_set_hot_threshold(interp._its,
        materialize.jit_threshold() if interp.flags['jit'] == 'hot' else 0,
        llvm=interp._jit_backend == 'llvm')

  def module_loaded(self, interp, moduleobj, currypath):
    materialize.module_loaded(interp, moduleobj, currypath)
    tiered.module_loaded(interp, moduleobj, currypath)
    # The functions the materializer queued for the JIT (the flag jit) are
    # compiled in one LLVM module now that the module is loaded.
    llvmjit.flush()

  def module_unlinked(self, interp, moduleobj):
    # The tables of the module go to the kept store now, not when the last
    # Python reference to the module goes: a module of the same name made
    # after a reset takes them back without their steps, whether or not the
    # old module object is alive (issue #114).
    M = getHandle(moduleobj).backend_handle
    if M is not None:
      if M.shlib is not None and not any(
          library is M.shlib for library in _retired_libraries):
        _retired_libraries.append(M.shlib)
      M.retire(interp._its)

  def before_evaluation(self, interp):
    if interp._native_process != os.getpid():
      # Queued parent hot requests were discarded at fork. Reset their call
      # counts under the heap gate so this child can make its own requests.
      curryrtbindings._curryrtbindings._metadata_call(
          lambda: curryrtbindings.icurry_refresh(interp._its, ''))
      interp._native_process = os.getpid()
    if tiered.enabled(interp):
      tiered.poll(interp)
    elif interp.flags['jit'] == 'hot' and llvmjit._restart_hot:
      from .jit import backend
      if backend(interp) == 'llvm':
        from .materialize import jit_threshold
        llvmjit.start_hot_tier(interp._its, jit_threshold())
    llvmjit.flush()   # a function attached outside a module load

  def after_evaluation(self, interp):
    if tiered.enabled(interp):
      tiered.poll(interp)

  def tiered_counts(self):
    swapped, failed = tiered.counts()
    state = llvmjit._jit
    return swapped + (state.functions + state.linked if state else 0), failed

  def num_collections(self):
    return curryrtbindings.gc_collections()

  def gc_seconds(self):
    return curryrtbindings.gc_seconds()

  def gc_counters(self):
    return curryrtbindings.gc_counters()

  def scheduler_counters_enabled(self):
    return curryrtbindings.scheduler_counters_enabled()

  def getimpl(self, symbol):
    return implementation.getimpl(symbol)

  def find_or_create_internal_module(self, moduleobj):
    h = getHandle(moduleobj)
    shlib = h.icurry.metadata.get('cxx.shlib')
    M = curryrtbindings.Module.find_or_create(
        getattr(moduleobj, '.interp')._its, h.fullname,
        compiled=shlib is not None, runtime_tables=shlib is None)
    M.link(shlib)
    return M

  @property
  def fundamental_symbols(self):
    return fundamental_symbols

  @property
  def load_module(self):
    return loader.load_module

  def lookup_builtin_module(self, modulename):
    if modulename == 'Prelude':
      from ..generic.currylib import prelude
      return prelude.PreludeSpecification()
    elif modulename == 'Control.SetFunctions':
      from ..generic.currylib import setfunctions
      return setfunctions.SetFunctionsSpecification()
    elif modulename == 'Control.Search.SetFunctions':
      from ..generic.currylib import setfunctions
      return setfunctions.SearchSetFunctionsSpecification()
    elif modulename == 'Sprite.Stream':
      from ..generic.currylib import stream
      return stream.StreamSpecification()

  @property
  def create_evaluation_rts(self):
    return curryrtbindings.RuntimeState

  @property
  def make_node(self):
    return curryrtbindings.make_node

  @property
  def materialize(self):
    return materialize.materialize

  @property
  def object_file_extension(self):
    from ... import config
    return config.module_object_suffix()

  @property
  def write_module(self):
    return compiler.write_module


