from .locking import log as _deferred_log
from .. import config
import contextlib, logging, os, shutil, sys, tempfile
from tempfile import TemporaryDirectory

logger = logging.getLogger(__name__)

__all__ = [
    'findfiles', 'getDebugSourceDir', 'getdir', 'makeNewfile', 'newer'
  , 'remove_file_on_error'
  ]

def absolute_path(path):
  """Like abspath; on POSIX step out of links to existing directories.

  Resolve only prefixes whose last component is a link followed by '..'.
  Ordinary paths, including links without that step, keep abspath's spelling.
  Non-text paths after os.fspath use native abspath without a component walk.
  Windows always uses native abspath. Missing components and links that do
  not lead to a directory retain abspath's lexical parent steps.
  """
  if os.name == 'nt':
    return os.path.abspath(path)
  path = os.fspath(path)
  if not isinstance(path, str):
    return os.path.abspath(path)
  if os.altsep:
    path = path.replace(os.altsep, os.sep)
  if os.pardir not in path.split(os.sep):
    return os.path.abspath(path)
  drive, tail = os.path.splitdrive(path)
  if tail.startswith(os.sep):
    # POSIX preserves exactly two initial slashes. Keep that spelling
    # without resolving an ordinary prefix.
    double = not drive and tail.startswith(os.sep * 2) \
        and not tail.startswith(os.sep * 3)
    current = os.path.abspath(drive + os.sep * (2 if double else 1))
  else:
    # Anchor relative paths without resolving an ordinary prefix.
    current = os.path.abspath(drive + os.curdir)
  for part in tail.split(os.sep):
    if part in ('', os.curdir):
      continue
    if part == os.pardir:
      if os.path.islink(current) and os.path.isdir(current):
        current = os.path.realpath(current)
      current = os.path.dirname(current)
    else:
      current = os.path.join(current, part)
  return current


def getdir(name, mkdirs=False, access=os.O_RDWR):
  '''
  Creates or gets a directory and ensures it has the specified access rights.
  '''
  path = os.path.abspath(name)
  if not os.path.exists(path):
    if mkdirs:
      os.makedirs(path)
    else:
      os.mkdir(path)
  elif not os.path.isdir(path):
    raise RuntimeError("%s exists but is not a directory" % path)
  if not os.access(path, access):
    aname = [k for k,v in os.__dict__.items() if k.startswith('O_') and v == access]
    aname = aname[0] if len(aname) else '(invalid)'
    raise RuntimeError("%s does not have %s access" % (path, aname))
  return path

def newer(a, b):
  '''
  Indicates whether file a is newer than file b: its modification time is
  later.  Also returns true if b does not exist.

  The change time of the inode does not count.  A chmod, a rename, a hard
  link, or the prefix patch of a package manager moves it without a change
  to the content, and in an order of its own.  The modification time keeps
  the order in which the files were written, and a copy can preserve it.
  '''
  try:
    t_b = os.stat(b).st_mtime_ns
  except OSError:
    return True
  else:
    try:
      t_a = os.stat(a).st_mtime_ns
    except OSError:
      return False
    else:
      return t_a > t_b

def newest(files):
  '''
  Find the newest file from a collection of filenames, by modification time
  (see ``newer``).  Of two files with the same time, the later one in the
  collection is taken.
  '''
  assert files
  newest = files[0]
  for x in files[1:]:
    if not newer(newest, x):
      newest = x
  return newest

def findfiles(searchpaths, names):
  '''
  Searches the specified paths for a file with the given name.

  Args:
    searchpaths:
        A sequence of paths to search.
    names:
        A sequence of file names to search for.

  Returns:
    A sequence containing the files found.
  '''
  if isinstance(searchpaths, str):
    searchpaths = [searchpaths]
  if isinstance(names, str):
    names = [names]
  for path in searchpaths:
    for name in names:
      filename = os.path.join(path, name)
      if os.path.exists(filename):
        yield filename

def makeNewfile(*args):
  filename = os.path.join(*args)
  if os.path.exists(filename):
    i = 0
    while os.path.exists(filename + '.' + str(i)):
      i += 1
    return filename + '.' + str(i)
  return filename

debug_source_dir_init = True

def getDebugSourceDir():
  '''
  Returns a directory in which the source code of dynamically-compiled
  functions can be placed.  This is used to make the source code available to
  PDB when debugging.
  '''
  srcdir = os.path.abspath('.src')
  global debug_source_dir_init
  if debug_source_dir_init:
    try:
      shutil.rmtree(srcdir)
    except OSError: # pragma: no cover
      pass
    os.mkdir(srcdir)
    debug_source_dir_init = False
  return srcdir

@contextlib.contextmanager
def remove_file_on_error(filename):
  try:
    yield
  except:
    if os.path.exists(filename):
      try:
        os.unlink(filename)
      except BaseException as err:
        _deferred_log(logger, logging.WARNING,
            'an error occurred while writing the output file %r; while removing '
            'that file, the following additional error was ignored: %s'
                % (filename, str(err))
          )
    raise
