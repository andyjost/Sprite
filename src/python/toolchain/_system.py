from ..exceptions import CompileError
from .. import config
from ..tools.utility import make_exception
from ..utility import binding, curryname, filesys, formatting, strings
import contextlib, contextvars, errno, functools, logging, os, subprocess as sp, sys, time

__all__ = [
    'bindCurryPath', 'makeOutputDir', 'pexec', 'pexec_message'
  , 'targetNotUpdatedHint', 'updateCheck'
  ]
from ..utility.locking import log as _deferred_log
logger = logging.getLogger(__name__)
SUBDIR = config.intermediate_subdir()
_child_currypath = contextvars.ContextVar('sprite_child_currypath', default=None)

@contextlib.contextmanager
def bindCurryPath(currypath):
  '''
  Returns a context manager that temporarily binds ``currypath`` to the
  environment variable CURRYPATH.
  '''
  value = os.pathsep.join(curryname.makeCurryPath(currypath))
  token = _child_currypath.set(value)
  # As in effective_imports, retry restoration if its first attempt is interrupted.
  try:
    try:
      yield
    finally:
      _child_currypath.reset(token)
  finally:
    try:
      _child_currypath.reset(token)
    except RuntimeError: # This token was already reset.
      pass

def makeOutputDir(file_out):
  dirname, _ = os.path.split(file_out)
  try:
    os.makedirs(dirname)
  except OSError as e:
    if e.errno != errno.EEXIST:
      raise

def pexec(cmd, cwd=None, with_stderr=False, env=None):
  '''
  Invokes the given command and returns its stdout as a string.  ``cwd`` is
  the working directory of the command. ``env`` supplies a child environment;
  otherwise the process environment is copied. With ``with_stderr`` the result is
  the pair of the stdout and the stderr texts: the warnings of a tool that
  succeeded.  A command that fails raises CompileError; the exception
  carries the command, the exit status, and both output streams as
  ``command``, ``returncode``, ``stdout``, and ``stderr``.  Its message and
  report include both streams, since link.exe writes diagnostics to stdout.
  '''
  env = os.environ.copy() if env is None else env.copy()
  path = _child_currypath.get()
  if path is not None:
    env['CURRYPATH'] = path
  child = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.PIPE, cwd=cwd, env=env)

  try:
    stdout,stderr = child.communicate()
    stdout = strings.ensure_text(stdout)
    stderr = strings.ensure_text(stderr)
  except:
    child.kill()
    raise

  try:
    retcode = child.wait()
  except:
    child.kill()
    sys.stderr.write(stderr)
    raise

  if retcode:
    report = stdout + ('\n' if stdout and stderr and not stdout.endswith('\n') else '') + stderr
    err = CompileError(report.strip() or 'the compiler rejected the input', report=report)
    err.command = list(cmd)
    err.returncode = retcode
    err.stdout = stdout
    err.stderr = stderr
    raise err
  return (stdout, stderr) if with_stderr else stdout

def pexec_message(cmd, stderr):
  '''The message of the CompileError raised for a failed command.'''
  return 'while running %s:\n%s' % (' '.join(cmd), formatting.indent(stderr, 8))

def targetNotUpdatedHint(prereq, target, start_time, **kwds):
  # Perhaps there is some file under a subdirectory of .curry with the correct
  # name and which is new enough.
  dirname, targetname = os.path.split(target)
  while not dirname.endswith('.curry'):
    dirname, _ = os.path.split(dirname)
  for root, dirs, files in os.walk(dirname):
    candidate = os.path.join(root, targetname)
    if os.path.exists(candidate):
      if start_time <= os.stat(candidate).st_mtime:
        assert not filesys.newer(prereq, candidate)
        return 'It appears %s was updated instead.  Sprite was configured ' \
               'with %s.' % (candidate, SUBDIR)

def updateCheck(f):
  @functools.wraps(f)
  def replacement(self, file_in, currypath, *args, **kwds):
    start_time = time.time()
    file_out = f(self, file_in, currypath, *args, **kwds)
    if filesys.newer(file_in, file_out):
      raise make_exception(
          CompileError
        , '%s was not updated as expected.' % file_out
        , hint=lambda:targetNotUpdatedHint(file_in, file_out, start_time)
        )
    elif os.stat(file_out).st_mtime >= start_time:
      _deferred_log(logger, logging.DEBUG, 'Updated %r', file_out)
    return file_out
  return replacement

