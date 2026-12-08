"""Selection of the compiled backend for interpreted functions."""
from ... import config
from ...exceptions import FlagError
import importlib, logging, sys

logger = logging.getLogger(__name__)
_warned = False
_logged = set()
_missing_llvm = False

def select(interp):
  """Validate forced backends and select auto once for this interpreter."""
  global _warned, _missing_llvm
  requested = interp.flags['jit_backend']
  # Python caches successful imports but not misses. Keep a miss for this
  # process; an explicit successful `import llvmlite` enables discovery on
  # the next reset. Installing it or changing sys.path alone does not retry.
  loaded = sys.modules.get('llvmlite')
  initializing = getattr(getattr(loaded, '__spec__', None), '_initializing', False)
  if _missing_llvm and (loaded is None or initializing):
    llvm = None
  else:
    try:
      llvm = importlib.import_module('llvmlite')
    except ImportError:
      llvm = None
      _missing_llvm = True
    else:
      _missing_llvm = False
  cxx = config.cxx_tool()
  backend = requested
  if requested == 'auto':
    backend = 'llvm' if llvm is not None else 'cxx' if cxx else None
  if backend == 'llvm' and llvm is None:
    raise FlagError('jit_backend:llvm needs llvmlite; pip install --pre "curry[jit]"')
  if backend == 'cxx' and cxx is None:
    raise FlagError('jit_backend:cxx needs a C++ compiler; on Windows use Visual Studio 2017 or '
        'newer, or its Build Tools, with the workload "Desktop development with C++" '
        'and the component "C++ Clang tools for Windows", or clang-cl on PATH. Sprite '
        'finds it itself.')
  if requested == 'llvm':
    from . import llvmjit
    try:
      llvmjit._get()
    except llvmjit.Unavailable as exc:
      raise FlagError(
          'jit_backend:llvm is unavailable: %s; pip install --pre "curry[jit]" '
          'and use an installation built with the clang JIT helpers' % exc
        ) from None
  interp._jit_backend = backend
  if backend is None:
    reason = ('llvmlite and a C++ compiler are unavailable; '
              'pip install --pre "curry[jit]" or install a C++ compiler')
    if not _warned:
      _warned = True
      # A notice, not a warning: a user who leaves the extra out did so on purpose.
      logger.info('jit: no backend, interpreter only (%s)', reason)
    return None
  detail = 'llvmlite %s' % llvm.__version__ if backend == 'llvm' else str(cxx)
  if (backend, detail) not in _logged:
    _logged.add((backend, detail))
    logger.info('jit: backend %s (%s)', backend, detail)
  return backend

def backend(interp):
  # The internal Interpreter flag dictionary also supports direct changes.
  key = interp.flags['jit_backend']
  if getattr(interp, '_jit_selection', None) != key:
    select(interp)
    interp._jit_selection = key
  return interp._jit_backend
