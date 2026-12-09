from ..utility.locking import Lock as _SpriteLock
from .. import config, exceptions
from . import plans, _filenames, _findcurry, _productlock, _frontend, _productcache
from ..utility import formatDocstring
from ..utility.filesys import absolute_path
from ..utility.procfork import work as fork_work
import contextlib, importlib.util, logging, os, shutil, sys, time, threading

__all__ = ['compile_seconds', 'makecurry']
logger = logging.getLogger(__name__)

class CompileClock(object):
  '''
  Accumulates the wall time this process spends in the steps of the
  toolchain: the Curry front end, the module image conversion, the code
  generator, and the C++ compiler.  A nested call (a step that imports a
  package) counts once, within the outermost call.  ``Interpreter.stats``
  reports the total as ``compile``.
  '''
  def __init__(self):
    self.seconds = 0.0
    self._local = threading.local()
    self._lock = _SpriteLock()

  def __enter__(self):
    if getattr(self._local, 'depth', 0) == 0:
      self._local.start = time.perf_counter()
    self._local.depth = getattr(self._local, 'depth', 0) + 1
    return self

  def __exit__(self, *exc_info):
    try:
      depth = self._local.depth - 1
      self._local.depth = depth
      if depth == 0:
        elapsed = time.perf_counter() - self._local.start
        with self._lock:
          self.seconds += elapsed
    finally:
      # Capture can itself be interrupted before the decrement. Repeat only
      # restoration, never accumulation: an interrupted sample may be lost,
      # but cannot be counted twice or hide later compilations as nested.
      if 'depth' not in locals():
        depth = self._local.depth - 1
      self._local.depth = depth

compile_clock = CompileClock()

def compile_seconds():
  '''
  The seconds this process has spent in the steps of the toolchain.  Zero
  when every file was current.
  '''
  return compile_clock.seconds

@fork_work
@_findcurry.with_loader_inputs
@formatDocstring(config.python_package_name())
def makecurry(plan, name, currypath=None, **kwds):
  '''
  Run the build toolchain for a Curry target.

  Following this, the specified file is up-to-date and can be loaded.  This
  function uses the timestamps of prerequisite files to avoid repeating steps.

  Args:
    plan:
        The build plan.
    name:
        The module or source file name.
    currypath:
        A sequence of paths to search (i.e., CURRYPATH split on ':').  By
        default, ``{0}.path`` is used.
    is_sourcefile:
        If true, the name arguments is interpreted as a source file.
        Otherwise, it is interpreted as a module name.
    **kwds:
        See documentation for :ref:`sprite-make`.

  Returns:
    The name of the final file in the build pipeline.
  '''
  if currypath is None:
    from .. import path as currypath
  # A program given as a source file has its directory searched first, as
  # PAKCS searches (_findcurry.program_path): the steps import the imports
  # of the module through this path.
  currypath = _findcurry.program_path(name, currypath, **kwds)
  do_tidy = kwds.pop('tidy', False)
  output = kwds.pop('output', None)
  from . import _destination
  with _frontend.effective_imports(), \
      _destination.publication(kwds.get('image_importing', False)), \
      _findcurry.resolving(plan.interp), \
      ToolchainContext(tidy=do_tidy, output=output) as pipeline:
    for attempt in range(3):
      plan.prepare(name, currypath)
      pipeline.currentfile = _findcurry.currentfile(
          plan, name, currypath, **kwds
        )
      if os.path.isdir(pipeline.currentfile):
        return pipeline.currentfile
      try:
        if not os.path.isdir(pipeline.currentfile):
          effective = currypath
          if plan.interp is not None:
            effective = _findcurry.import_path(plan.interp,
                _findcurry.imports_path(currypath, **kwds))
            if effective is None:
              effective = list(plan.interp.path)
          Maker(plan, pipeline, name, effective, kwds).make()
        return pipeline.currentfile
      except exceptions.CompileError as exc:
        # Another producer can replace an imported image after generation.
        # Re-select the prerequisite so the emitter records its new digest.
        if not getattr(exc, 'retry_pipeline', False) or attempt == 2:
          raise

class Maker(object):
  '''
  Executes a compilation plan.
  '''
  def __init__(self, plan, pipeline, name, currypath, kwds):
    self.plan = plan
    self.pipeline = pipeline
    self.name = name
    self.currypath = currypath
    self.kwds = kwds

  @property
  def current_position(self):
    return self.plan.position(self.pipeline.currentfile)

  @property
  def done(self):
    position = self.current_position
    if position == len(self.plan):
      return True
    # A step may end the plan at its input: the C++ backend interprets a
    # module from its image instead of compiling it (see ICurry2Cpp.ends_plan).
    step = self.plan.stages[position].step
    ends_plan = getattr(step, 'ends_plan', None)
    return ends_plan is not None and ends_plan(self.pipeline.currentfile)

  def make(self):
    '''
    Runs the steps of the plan from the current file to the end.  Before
    each step the plan may place the cached products of the module instead
    (``Plan.restore``; the product cache), also before a step that would
    end the plan at its input.  The clock counts the steps; a restore that
    placed files counts itself.  A plan that is done with nothing to
    restore costs no time on the clock.

    Imports and native preparation run without a product lock. Steps that
    import own their file-publication lock; the other steps only produce
    files and run under the module lock here.
    '''
    while True:
      self.plan.prepare(self.pipeline.currentfile, self.currypath)
      if self._restored_and_done():
        # A graph job can already have a current object (for example, an
        # image has another inline budget). Keep that disk input across
        # compiler resets just as a newly published object is kept.
        build = getattr(self.plan.stages[-2].step, 'build', None) if len(self.plan) else None
        if build is not None:
          build.remember(self.pipeline.currentfile)
        return
      stage = self.plan.stages[self.current_position]
      if getattr(stage.step, 'manages_product_lock', False):
        with compile_clock:
          self.pipeline.currentfile = stage.step(
              self.pipeline.currentfile, self.currypath, **self.kwds)
      else:
        # Advance this plan's pipeline. Re-running global timestamp
        # selection between stages could accept an old object after only
        # its frontend input was refreshed (issue #138).
        current = self.pipeline.currentfile
        with _productlock.locked(current):
          with compile_clock:
            self.pipeline.currentfile = stage.step(
                current, self.currypath, **self.kwds)
      build = getattr(stage.step, 'build', None)
      if build is not None:
        build.remember(self.pipeline.currentfile)
      if not self.done:
        self.pipeline.intermediates.append(self.pipeline.currentfile)

  def _restored_and_done(self):
    '''
    Places the cached products of the module, if the cache holds them, and
    tells whether the plan is done.
    '''
    from . import _curry2icurry
    source = self.pipeline.currentfile
    if source.endswith('.curry') \
        and self.plan.stages[0].step is _curry2icurry.curry2icurry \
        and _curry2icurry.source_changed(source, _filenames.icurryfilename(source)):
      # Refresh ICurry and its interfaces before adopting a cached object.
      return False
    restored = self.plan.restore(
        self.pipeline.currentfile, self.currypath, **self.kwds
      )
    if restored is not None:
      self.pipeline.currentfile = restored
    return self.done

class ToolchainContext(object):
  '''
  Context manager to handle a toolchain invocation.

  Handles the removal of intermediate files.  Moves the output file
  to its proper location, if the external tool could not manage that.
  '''
  def __init__(self, currentfile=None, tidy=False, output=None):
    self.currentfile = currentfile
    self.intermediates = []
    self.output = output
    self.tidy = tidy

  def __enter__(self):
    return self

  def __exit__(self, excty, excva, exctb):
    if excty is None:
      if self.output is not None:
        resolved = absolute_path(self.output)
        if resolved != os.path.abspath(self.output):
          # Keep ordinary output spelling and anchor it only at exit.
          self.output = resolved
      # Move the file if "output" was specified.
      if self.copy_required:
        _findcurry.verify_loaded_product(self.currentfile)
        try:
          _filenames.curryfilename(self.output)
          canonical = self.output.endswith(config.module_object_suffix())
        except ValueError:
          canonical = False
        with _productlock.locked(self.output) if canonical else contextlib.nullcontext():
          if canonical:
            from ..backends.cxx.toolchain import Cpp2So
            Cpp2So.remove_stamp(self.output)
          _productcache._place(self.currentfile, os.path.abspath(self.output),
              link=False, publish=True)
        if self.currentfile not in self.intermediates:
          self.intermediates.append(self.currentfile)
    try:
      self._tidy()
    finally:
      self._tidy()

  def _tidy(self):
    if self.tidy:
      for intermediate in dict.fromkeys(self.intermediates):
        if intermediate.endswith(('.icy', '.img')):
          continue
        logger.debug('Removing intermediate %r', intermediate)
        try:
          os.unlink(intermediate)
        except FileNotFoundError:
          pass
        if intermediate.endswith('.py'):
          # The toolchain writes the bytecode cache beside a Python file.
          cache = importlib.util.cache_from_source(intermediate)
          try:
            os.unlink(cache)
          except FileNotFoundError:
            pass

  @property
  def copy_required(self):
    if self.output is None or self.currentfile is None:
      return False
    else:
      return not (os.path.exists(self.output) and
                  os.path.samefile(self.output, self.currentfile))
