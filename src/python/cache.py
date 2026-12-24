'''
Implements a cache for Curry-to-ICurry conversions.

This cache supplements the filesystem caching in .curry files so that
interactive statements can also be cached.  This exists because the conversions
can be extremely slow depending on the Curry system used and its configuration.

The Curry-to-ICurry cache is keyed by content, not by file name: an entry is
found again from any directory and, for an anonymous module, under any module
name.  An entry holds the ICurry text of the module and the texts of the two
interface files the front end wrote for it, which travel with the ICurry (see
``INTERFACE_SUFFIXES``).  An error the front end reports about the program is
cached as well.  See ``Curry2ICurryCache`` and ``icurry_cache_key``.

Environment Variables:
----------------------

    SPRITE_CACHE_FILE
      Specifies the cache file.  A file name turns the Curry-to-ICurry cache
      on.  The empty string disables caching.  When the variable is not set,
      the settings of the installation apply (see the CMake cache options).

    SPRITE_CACHE_UPDATE
      Specifies a glob or regex pattern.  Matching files are considered
      out-of-date by the cache, so are updated.  The pattern is considered a
      regex if it begins and ends with slashes.  For the Curry-to-ICurry cache
      the pattern is compared with the name of the Curry source file.

'''
from .utility.locking import RLock as _SpriteRLock

from . import config
from .utility import filesys, strings
import glob, hashlib, json, logging, os, re, tempfile, time, uuid
import threading
from .utility.locking import synchronized

from .utility.locking import log as _deferred_log
logger = logging.getLogger(__name__)

__all__ = [
    'enabled', 'filename', 'icurry_cache_enabled', 'icurry_cache_key'
  , 'import_closure', 'interface_filename', 'is_program_error'
  , 'rename_in_message', 'rename_module', 'reset', 'route_version'
  , 'write_file', 'Curry2ICurryCache', 'INTERFACE_SUFFIXES'
  ]

try:
  import sqlite3
except ImportError:
  sqlite3 = None
  _deferred_log(logger, logging.WARNING, "Cannot import sqlite3.  Caching is disabled")

# The state of this module for one process: the cache file name, the update
# matcher, the database connection, and the digest of each route from Curry
# to ICurry.
# ``reset`` clears it, so a test can change the environment.
_memo = {}
_memo_lock = _SpriteRLock()
_connections = threading.local()
_generation = 0

def reset():
  '''
  Forgets the cache file, the update pattern, the database connection, and
  the digests of the routes.  The next use reads the environment again.
  '''
  global _generation
  with _memo_lock:
    _generation += 1
    _memo.clear()


def enabled():
  '''Whether a cache file is in use.'''
  return sqlite3 is not None and filename() is not None

@synchronized(_memo_lock)
def filename():
  '''Returns the name of the cache file or None.'''
  if 'filename' not in _memo:
    name = os.environ.get('SPRITE_CACHE_FILE', None)
    if name == '':
      _deferred_log(logger, logging.INFO,
          'Caching is disabled because SPRITE_CACHE_FILE is set to the '
          'empty string'
        )
      name = None
    elif name is None:
      default = config.default_sprite_cache_file()
      if default:
        name = default.format(**os.environ)
      else:
        _deferred_log(logger, logging.INFO,
            'Caching is disabled because no default cache file was specified'
          )
    if name is not None:
      name = os.path.abspath(name)
      _deferred_log(logger, logging.INFO, 'Using cache file %s', name)
    _memo['filename'] = name
  return _memo['filename']

def icurry_cache_enabled():
  '''
  Whether the Curry-to-ICurry cache is on.  A file named by SPRITE_CACHE_FILE
  turns it on.  The empty string turns it off.  Otherwise the installation
  decides (CMake ENABLE_ICURRY_CACHE).
  '''
  if sqlite3 is None:
    return False
  name = os.environ.get('SPRITE_CACHE_FILE', None)
  if name is None:
    return bool(config.enable_icurry_cache()) and filename() is not None
  return bool(name)

@synchronized(_memo_lock)
def must_force_update(filename):
  '''Tells whether SPRITE_CACHE_UPDATE selects ``filename`` for an update.'''
  if 'matcher' not in _memo:
    pattern = os.environ.get('SPRITE_CACHE_UPDATE', None)
    if pattern is None or pattern == '':
      matcher = lambda s: False
    elif pattern.startswith('/') and pattern.endswith('/'):
      _deferred_log(logger, logging.INFO, 'Using regex %r to force-update cache files' % pattern)
      regex = re.compile(pattern[1:-1])
      matcher = lambda s: bool(re.search(regex, s))
    else:
      _deferred_log(logger, logging.INFO, 'Using glob %r to force-update cache files' % pattern)
      matcher = lambda s: bool(glob.fnmatch.fnmatch(s, pattern))
    _memo['matcher'] = matcher
  return _memo['matcher'](filename)

def _getdb():
  '''
  Returns an sqlite3.Connection to the cache file, or None.  The directory of
  the file is created.  A file that cannot be opened disables the cache for
  this process, with a warning.
  '''
  with _memo_lock:
    generation = _generation
    name = filename() if enabled() else None
  if getattr(_connections, 'generation', None) != generation:
    db = None
    if name is not None:
      try:
        os.makedirs(os.path.dirname(name), exist_ok=True)
        db = sqlite3.connect(name, timeout=30)
      except (OSError, sqlite3.Error) as err:
        _deferred_log(logger, logging.WARNING, 'cannot open the cache file %s: %s', name, err)
    # Slots in progress retain their connection; reset never closes one
    # that another thread/transaction could still be using.
    _connections.db = db
    _connections.generation = generation
  return _connections.db

# ---------------------------------------------------------------------------
# The cache key of the Curry-to-ICurry conversion.

# The format of the key and of the stored row.  Raise it when either changes;
# the entries of the old format are then left alone in their own table.
# Format 3 added the texts of the two interface files to the row.
# Format 4 adds imported interface digests to the key and provenance to rows.
# Format 5 uses comment-aware imports and rejects changed compile inputs.
# Format 6 records the exact input path with cached diagnostics.
KEY_FORMAT = 6

class SourceInfo(object):
  '''The digest and the import names of one Curry source file.'''
  def __init__(self, path, data):
    self.path = path
    self.digest = hashlib.sha256(data).hexdigest()
    text = data.decode('utf-8', errors='replace')
    from .toolchain._filenames import _header_tokens
    # Textual occurrences bound the number of import tokens. Comments and
    # literals can only overestimate it, so stopping at zero is safe.
    remaining = text.count('import')
    tokens = iter(_header_tokens(text)) if remaining else iter(())
    imports = []
    for token in tokens:
      if token == 'import':
        name = next(tokens, None)
        if name == 'qualified':
          name = next(tokens, None)
        if name is not None:
          imports.append(name)
        remaining -= 1
        if not remaining:
          break
    self.imports = list(dict.fromkeys(imports))

@synchronized(_memo_lock)
def _sourceinfo(path):
  '''
  Reads ``path`` and returns its ``SourceInfo``. An unloaded file is read every time:
  a digest costs well under a millisecond, and file time stamps are too coarse
  to tell a rewrite of the same size apart.
  '''
  from .toolchain._findcurry import generation_for_source
  generation = generation_for_source(path)
  if generation is not None:
    if generation.source_info is None:
      raise FileNotFoundError(path)
    return generation.source_info
  with open(path, 'rb') as stream:
    data = stream.read()
  return SourceInfo(path, data)

# The sources of the built-in translation from FlatCurry to ICurry
# (curry.toolchain.flat2icurry).  They are part of the digest of the
# front-end route: a change to the translation changes the ICurry as a new
# front end would.  The icurry route runs the rewrite step (the binding
# optimization and the set0 lift) over the FlatCurry file before the icurry
# program reads it, so the sources of that step (REWRITE_SOURCES) are part
# of its digest too.
PORT_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), 'toolchain', 'flat2icurry'
  )
REWRITE_SOURCES = [
    '__init__.py', 'bindingopt.py', 'flatcurry.py', 'setlift.py', 'terms.py'
  ]

def _digest_file(hasher, path):
  with open(path, 'rb') as stream:
    hasher.update(stream.read())
  hasher.update(b'\0')

@synchronized(_memo_lock)
def compiler_identity():
  """Effective front end, memoized until reset (including wheel launchers)."""
  if 'compiler_identity' not in _memo:
    from importlib import metadata
    hasher = hashlib.sha256()
    program = config.curry_frontend()
    if program:
      try:
        _digest_file(hasher, os.path.realpath(program))
      except OSError:
        hasher.update(b'unavailable')
    # The installed wheel's launcher can remain byte-identical across upgrades.
    # Include its native payload as well, on both translation routes.
    try:
      dist = metadata.distribution('curry-frontend')
      hasher.update(dist.version.encode('ascii') + b'\0')
      for name in ('curry-frontend', 'curry-frontend.exe'):
        payload = dist.locate_file('curry_frontend/bin/' + name)
        if os.path.isfile(payload):
          _digest_file(hasher, payload)
    except metadata.PackageNotFoundError:
      pass
    _memo['compiler_identity'] = hasher.hexdigest()
  return _memo['compiler_identity']

@synchronized(_memo_lock)
def frontend_digest(tool=None):
  '''
  Both routes include compiler_identity, including an installed native wheel
  payload behind a stable launcher. A digest of the route from Curry to ICurry named by ``tool`` (see
  ``config.curry2icurry_tool``; the configured route by default).  For
  ``icurry`` it covers the name of the route, the content of the ``icurry``
  program, the front-end flags, and the sources of the binding
  optimization, which rewrites the FlatCurry file before the program reads
  it.  For ``frontend`` it covers the name, the content of the Curry front
  end, the flags, and the sources of the built-in translation.  The flags
  are in both digests: both routes translate the FlatCurry file that
  Sprite's own run of the front end wrote with them (the ``icurry`` program
  finds that file current and leaves it).  So a new front end, new flags,
  or a change to the translation makes a new key, and an entry written by
  one route is never served to the other.  The empty string when the
  program of the route is missing.
  '''
  if tool is None:
    tool = config.curry2icurry_tool()
  memokey = 'frontend:' + tool
  if memokey not in _memo:
    hasher = hashlib.sha256()
    hasher.update(tool.encode('utf-8') + b'\0')
    hasher.update(compiler_identity().encode('ascii'))
    try:
      if tool == 'icurry':
        program = config.icurry_tool()
      else:
        program = config.curry_frontend()
      if program is None:
        raise OSError('the %s route is not configured' % tool)
      _digest_file(hasher, os.path.realpath(program))
      hasher.update(config.frontend_flags().encode('utf-8') + b'\0')
      if tool == 'frontend':
        sources = [n for n in sorted(os.listdir(PORT_DIR)) if n.endswith('.py')]
      else:
        sources = REWRITE_SOURCES
      for name in sources:
        hasher.update(name.encode('utf-8') + b'\0')
        _digest_file(hasher, os.path.join(PORT_DIR, name))
      digest = hasher.hexdigest()
    except OSError as err:
      _deferred_log(logger, logging.DEBUG, 'cannot read the Curry front end: %s', err)
      digest = ''
    _memo[memokey] = digest
  return _memo[memokey]

def route_version():
  '''
  The version of the steps between the front end and the translation
  (``ROUTE_VERSION`` of ``curry.toolchain._frontend``), part of the key of
  the ICurry cache.  The digest of the route sees the programs, the flags
  and the sources of the translation and of the binding optimization, not
  the step that applies the pass to the FlatCurry file: a step that joins
  the route or changes what it writes changes the key through this number
  (issue #101).  The product cache does without it: its key digests the
  ICurry text itself.
  '''
  from .toolchain import _frontend
  return _frontend.ROUTE_VERSION

def import_closure(curryfile, currypath=()):
  '''
  Finds the modules that ``curryfile`` imports, transitively, as Curry source
  files in the Curry path.  The Prelude is implicit.  A module without a source
  file in the path or installed library is left out. The hierarchy root of
  ``curryfile`` is searched first, just as in the front-end invocation.

  Returns:
    A dict from module name to ``SourceInfo``.
  '''
  curryfile = os.path.abspath(curryfile)
  from .toolchain import _frontend
  searchpaths = _frontend.searchdirs(curryfile, currypath)
  closure = {}
  pending = ['Prelude'] + _sourceinfo(curryfile).imports
  seen = set()
  while pending:
    name = pending.pop()
    if name in seen:
      continue
    seen.add(name)
    from .toolchain._findcurry import loaded_generation
    generation = loaded_generation(name)
    if generation is not None:
      info = generation.source_info
      if info is None:
        from .backends.cxx.image import generation_digest
        info = SourceInfo(generation.object or generation.image, b'')
        info.digest = generation_digest(generation)
      closure[name] = info
      pending.extend(dep for dep, _ in generation.imports)
      continue
    relpath = name.replace('.', os.sep) + '.curry'
    from .toolchain._findcurry import module_path
    for found in filesys.findfiles(module_path(name, searchpaths), relpath):
      found = os.path.abspath(found)
      if found != curryfile:
        info = _sourceinfo(found)
        closure[name] = info
        pending.extend(info.imports)
      break
  return closure

def _input_snapshot(curryfile, currypath):
  from .toolchain import _interfaces
  own = _sourceinfo(curryfile)
  closure = import_closure(curryfile, currypath)
  sources = {name: (info.path, info.digest) for name, info in closure.items()}
  sources[''] = (own.path, own.digest)
  names = {'Prelude'} | set(own.imports) | set(closure)
  paths = _interfaces.search_path(curryfile, currypath)
  interfaces = {name: _interfaces.digest(name, paths) for name in sorted(names)}
  return sources, interfaces

def icurry_cache_key(curryfile, currypath=(), options=(), tool=None, snapshot=None):
  '''
  The key under which the ICurry of ``curryfile`` is cached.

  The key is a digest of the source text of the module, the source texts of
  the modules it imports (see ``import_closure``), the front-end options, the
  route from Curry to ICurry with its program and flags (see
  ``frontend_digest``) and the version of its steps (see
  ``route_version``), the configured front-end version and its intermediate
  subdirectory. The directory of the file is not part of the key.
  The module name is part of the key for a named module, because the front
  end writes it into the ICurry.  For an anonymous module (see
  ``config.is_anonymous_modname``) the name is left out, and the cached text
  is renamed on a hit.

  Args:
    curryfile:
        The Curry source file.
    currypath:
        The Curry search path used for the conversion.
    options:
        The front-end options that change its output.
    tool:
        The route from Curry to ICurry, ``frontend`` or ``icurry``.  The
        configured route by default.

  Returns:
    A hex digest.
  '''
  hasher = hashlib.sha256()
  def put(part):
    hasher.update(strings.ensure_binary(part))
    hasher.update(b'\0')
  if tool is None:
    tool = config.curry2icurry_tool()
  put('sprite curry2icurry %d' % KEY_FORMAT)
  put(config.intermediate_subdir())
  put(config.frontend_version())
  put(tool)
  put(frontend_digest(tool))
  put('route %d' % route_version())
  put(' '.join(options))
  modulename = os.path.basename(curryfile)[:-len('.curry')]
  put('' if config.is_anonymous_modname(modulename) else modulename)
  sources, interfaces = snapshot or _input_snapshot(curryfile, currypath)
  put(sources[''][1])
  for name, (_, digest) in sorted(sources.items()):
    if not name:
      continue
    put(name)
    put(digest)
  # Interfaces can be regenerated or shipped separately from the sources
  # (notably pinned ICurry), so source texts alone cannot name them.
  for name, digest in sorted(interfaces.items()):
    put(name)
    put(digest or 'missing interface')
  return hasher.hexdigest()

# ---------------------------------------------------------------------------
# The interface files that travel with the ICurry.

# The suffixes of the two interface files the Curry front end writes beside
# the FlatCurry of a module: the FlatCurry interface, which holds the type of
# every function and constructor, and the Curry interface, which holds the
# type synonyms.  The step that writes the .icy file of a module writes a copy
# of each beside it, and the cache stores both texts with the ICurry.  The
# readers of the types use those copies only: after a cache hit, the front
# end's own copy can belong to another version of the source.  An empty copy
# records that the front end wrote no such file; the module then has no
# types.
INTERFACE_SUFFIXES = ('.fint', '.icurry')

def interface_filename(icyfile, suffix):
  '''The interface file with ``suffix`` beside the ICurry file ``icyfile``.'''
  assert icyfile.endswith('.icy') and suffix in INTERFACE_SUFFIXES
  return icyfile[:-len('.icy')] + suffix

def write_file(filename, content):
  '''
  Writes ``content``, a text or bytes, to ``filename`` through a temporary
  file in the same directory, so a reader never sees a partial file.  The
  directory is created.  The file gets the mode a plain open would give it,
  not the private mode of the temporary file.
  '''
  dirname = os.path.dirname(filename)
  os.makedirs(dirname, exist_ok=True)
  tmpname = os.path.join(dirname, '.icurry-%s.tmp' % uuid.uuid4().hex)
  fd = os.open(tmpname, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
  try:
    if isinstance(content, bytes):
      stream = os.fdopen(fd, 'wb')
    else:
      stream = os.fdopen(fd, 'w', encoding='utf-8')
    with stream:
      stream.write(content)
    os.replace(tmpname, filename)
  except BaseException:
    if os.path.exists(tmpname):
      os.unlink(tmpname)
    raise

def _read_interface(filename):
  '''The text of an interface file, or None when it is missing or empty.'''
  from .toolchain._findcurry import verify_loaded_product
  verify_loaded_product(filename)
  try:
    with open(filename, encoding='utf-8') as stream:
      text = stream.read()
  except FileNotFoundError:
    return None
  return text or None

# ---------------------------------------------------------------------------
# The module name in an ICurry text.

# The module name of an ICurry text, from its header: (IProg "name" ...
_IPROG_NAME = re.compile(r'\A\s*\(IProg\s+"([^"]*)"')

# An error the Curry front end reports at a position of the source, such as
# "sprite__interactive_0.curry:2:3 Error:" or, for a span,
# "M.curry:2:8-2:10 Error:".  Only such an error is cached: a failure of the
# environment (a missing tool, an unwritable directory) has no position and
# runs again next time.
_PROGRAM_ERROR = re.compile(
    r'^\s*\S+\.curry:\d+:\d+(?:-\d+:\d+)? Error:', re.MULTILINE
  )
_POSITION_ERROR = re.compile(r':\d+:\d+(?:-\d+:\d+)? Error:')

# A missing import has a position, but it is not cached either: whether a
# module exists is a property of the Curry path, and the key sees the path
# only through the source files found in it.  A module that appears later as
# a compiled interface alone would replay the error.
_MISSING_MODULE = re.compile(r'Interface for module \S+ not found')

def is_program_error(stderr):
  '''
  Tells whether the standard error of the front end reports an error of the
  program: an error at a source position, other than a missing import.
  '''
  if stderr is None or _MISSING_MODULE.search(stderr) is not None:
    return False
  if _PROGRAM_ERROR.search(stderr) is not None:
    return True
  for begin, end in positioned_paths(stderr):
    # Extend only a header's path selected by the replay's filesystem rule.
    # A missing relative spaced path safely leaves the failure uncached.
    # Keep the old pattern above verbatim, including its unusual path spellings.
    line = stderr.rfind('\n', 0, begin) + 1
    if (not stderr[line:begin].strip()
        and _POSITION_ERROR.match(stderr, end)
        and ' ' in stderr[begin:end].strip()):
      return True
  return False

# Curry.Base.Message.ppAs uses Span.ppCompactSpan/ppCompactPositions;
# Position.ppCompactLine omits a zero column. Body references use
# Position.ppPosition/ppLine: ", line L.C", also omitting a zero column.
_POSITION_END = r'''(?=$|[\s'"<>;,()])'''
_SOURCE_POSITION = (r'(?::\d+(?::\d+)?(?:-\d+(?::\d+)?)?:?|, line \d+(?:\.\d+)?)'
    + _POSITION_END)
# A position must end at a delimiter, never inside a filename or number.
# Colon positions may have a final colon, itself followed by a delimiter.
# Span.ppSpanPreview prints the literal source after a padded line number.
_SOURCE_PREVIEW = re.compile(r'^[ \t]*\d+ \| ')

def positioned_paths(text):
  '''
  Yields (start, end) offsets of .curry paths followed by a source position.

  At replay, choose the longest candidate naming an existing file. Candidates
  start at the beginning of a delimiter-bounded segment or after whitespace;
  they end before a position marker (optionally separated by a closing quote).
  Quotes, CR/LF and <>:;,() delimit segments, except a drive's colon. Both
  slash forms are treated as separators for the filesystem lookup only.
  The pinned front end prints unquoted absolute imported paths, spaces intact.
  Relative candidates resolve against the current working directory. If no
  candidate is a file, use the final whitespace-free run, as before #390.
  Thus a missing file or a changed working directory can leave the beginning
  of a spaced path unprotected. Quoted paths use the same rule; literal quotes
  or the other delimiters in filenames are not supported. If several suffixes
  exist, the longest wins, even if it includes words intended as prose.
  '''
  remaining = 64
  previous = 0
  for begin, end, starts in _positioned_segments(text):
    if '\n' in text[previous:begin] or '\r' in text[previous:begin]:
      remaining = 64
    previous = end
    start = starts[-1]
    for candidate_start in starts:
      if not remaining:
        break
      remaining -= 1
      candidate = text[candidate_start:end].replace('\\', os.sep).replace('/', os.sep)
      if os.path.isfile(candidate):
        start = candidate_start
        break
    yield start, end

# 64 probes per line allows ordinary prose and several paths, while bounding
# slicing, separator conversion and filesystem calls even for hostile input.
# Exhaustion uses the same final whitespace-free candidate as a missing file.

def _positioned_segments(text):
  """Shared lexical rule: segment start or after whitespace, ending at .curry
  before a source position (or a closing quote and :line:column). Quotes, CR/LF and
  <>:;,() delimit segments, except a drive colon. No filesystem is consulted.
  """
  # One scan finds position ends, whitespace and delimiters. In particular,
  # a position-free line is never retried from each successive character.
  tokens = re.compile(r"""\.curry(?=['"]:\d+:\d+(?:-\d+(?::\d+)?)?:?"""
      + _POSITION_END + '|' + _SOURCE_POSITION
      + r""")|[\s'"<>:;,()]""")
  begin = 0
  starts = [0]
  for token in tokens.finditer(text):
    value = token[0]
    if value == '.curry':
      yield begin, token.end(), starts
      begin = token.end()
      starts = [begin]
    elif value in '\r\n\'"<>:;,()':
      begin = token.end()
      if (value == ':' and token.start() > 0
          and text[token.start() - 1] in
              'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'):
        begin = token.start() - 1
      starts = [begin]
    else:
      starts.append(token.end())


def rename_in_message(text, old, new):
  '''Renames module words outside the paths selected by positioned_paths.'''
  # The slot has already rebound the exact input path. Keep the old protection
  # for unpositioned qualified paths, and rename a bare input filename too.
  component = r'''[^\s'"<>:;,()]*'''
  pattern = re.compile(
      r'(?P<path>' + component + r'[/\\]' + component + r'\.curry\b)'
      r'|(?<!\w)%s(?!\w)' % re.escape(old))
  def rename(part):
    return pattern.sub(lambda match: match[0] if match['path'] else new, part)
  parts = []
  end = 0
  for start, stop in positioned_paths(text):
    path = text[start:stop]
    if '/' in path or '\\' in path or any(char.isspace() for char in path):
      parts.extend((rename(text[end:start]), path))
      end = stop
  parts.append(rename(text[end:]))
  return ''.join(parts)

def icurry_modulename(text):
  '''The module name an ICurry text declares, or None.'''
  match = _IPROG_NAME.match(text)
  return match.group(1) if match else None

def rename_module(text, old, new):
  '''
  Renames the module of an ICurry text, a FlatCurry interface (``.fint``), or
  a Curry interface (``.icurry``) from ``old`` to ``new``.

  In an ICurry text and in a FlatCurry interface the front end writes the
  module name into the header (``IProg``, ``Prog``), into qualified names
  ``("module","name",n)``, into the module part of a generated name such as
  ``_inst#Prelude.Show#module.T``, and into the name of an external function
  ``"module.f"``.  In every case the name follows a double quote or a hash
  sign, and a double quote or a dot follows it.  A string literal of the
  program cannot match: ICurry spells it as a list of characters, and an
  interface holds no literal.  A Curry interface names its own module once,
  in the header ``interface module where``; the names it declares are
  unqualified, and the names of other modules are qualified by those modules.

  The caller must make sure that no other module named in the text has
  ``old`` plus a dot as a prefix.  Anonymous modules satisfy this.
  '''
  pattern = re.compile(
      r'(?<=["#])%(old)s(?=["\.])|(?<=\Ainterface )%(old)s(?= where)'
          % {'old': re.escape(old)}
    )
  return pattern.sub(lambda match: new, text)

# ---------------------------------------------------------------------------

class Curry2ICurryCache(object):
  '''
  Coordinates caching for the Curry -> ICurry conversion.

  The table ``curry2icurry_<format>`` of the cache file stores one row per key
  (see ``icurry_cache_key``): the module name the front end wrote, the text of
  the ICurry file, and the texts of the two interface files beside it (the
  columns ``fint`` and ``icurry``; see ``INTERFACE_SUFFIXES``), or, for a
  program the front end rejected, the module name and the error text.  An
  interface the front end did not write is NULL.  Counts of the hits and the
  misses of this process are kept in ``stats``; a replayed error counts as a
  hit.
  '''
  TABLE = 'curry2icurry_%d' % KEY_FORMAT
  stats = {'hit': 0, 'miss': 0}

  class Slot(object):
    '''
    Clients create an instance with a pair of file names indicating the input
    and output files.  The output file should be created or updated from the
    input.  If the conversion is cached, it will be written to the second file,
    the interface files will be written beside it (see
    ``interface_filename``; an empty file for a NULL column), and this object
    will evaluate to True if the reader accepts the restored products. A
    refused row counts as a miss and the next update replaces it. If a
    program error is cached, the object evaluates
    to False and ``error`` holds the error text.  Otherwise, the contents of
    the second file and of the interface files beside it should be generated
    by other means, and, afterwards, ``update`` should be called to tell the
    cache to read those files and update its entry, or ``update_error`` with
    the exception of the front end.
    '''
    def __init__(self, file_in, file_out, currypath=(), options=(), tool=None):
      '''
      Looks the conversion up.  If the entry exists in the cache, then the
      cached result is written to file_out and this object evaluates to True,
      otherwise False.

      Args:
        file_in:
            The Curry source file.
        file_out:
            The ICurry file to write.
        currypath:
            The Curry search path of the conversion.
        options:
            The front-end options that change its output.
        tool:
            The route from Curry to ICurry; see ``frontend_digest``.
      '''
      self.file_in = file_in
      self.file_out = file_out
      self.found = False
      self.error = None
      self.key = None
      self.key_args = (file_in, currypath, options, tool)
      self.db = _getdb()
      if self.db is None:
        return
      self.modulename = os.path.splitext(os.path.basename(file_out))[0]
      self.anonymous = config.is_anonymous_modname(self.modulename)
      try:
        self.snapshot = _input_snapshot(file_in, currypath)
        self.source_digest = self.snapshot[0][''][1]
        self.key = icurry_cache_key(file_in, currypath, options, tool, self.snapshot)
        self.db.execute(
            'CREATE TABLE IF NOT EXISTS [%s]('
            'key TEXT PRIMARY KEY, name TEXT NOT NULL, text TEXT NOT NULL'
            ', fint TEXT, icurry TEXT, imports TEXT, error TEXT, created REAL)'
                % Curry2ICurryCache.TABLE
          )
        self.db.commit()
        if must_force_update(file_in):
          _deferred_log(logger, logging.INFO, 'file %s is being forced to update', file_in)
          return
        row = self.db.execute(
            'SELECT name, text, fint, icurry, imports, error FROM [%s] WHERE key=?'
                % Curry2ICurryCache.TABLE
          , (self.key,)
          ).fetchone()
      except (OSError, sqlite3.Error) as err:
        _deferred_log(logger, logging.WARNING, 'cannot read the cache: %s', err)
        return
      if row is None:
        with _memo_lock:
          Curry2ICurryCache.stats['miss'] += 1
        if logger.isEnabledFor(logging.INFO):
          from .toolchain._filenames import logging_module_name
          _deferred_log(logger, logging.INFO, 'module %s: ICurry cache miss', logging_module_name(file_in))
        return
      name, text, fint, icurry, imports, error = row
      interfaces = dict(zip(INTERFACE_SUFFIXES, (fint, icurry)))
      if error is not None:
        try:
          diagnostic = json.loads(error)
          source, error = diagnostic['source'], diagnostic['stderr']
        except (ValueError, TypeError, KeyError):
          # Older errors have no source identity. Recompile rather than
          # guessing which diagnostic path belongs to the cached input.
          with _memo_lock:
            Curry2ICurryCache.stats['miss'] += 1
          return
        path = r'[\\/]'.join(re.escape(part) for part in source.replace('\\', '/').split('/'))
        reference = re.compile(r'(?<![\w./\\])' + path + r'(?=' + _SOURCE_POSITION + ')')
        lines = []
        for line in error.splitlines(keepends=True):
          if not _SOURCE_PREVIEW.match(line):
            line = reference.sub(lambda match: filesys.absolute_path(file_in), line)
            if self.anonymous and name != self.modulename:
              line = rename_in_message(line, name, self.modulename)
          lines.append(line)
        self.error = ''.join(lines)
        with _memo_lock:
          Curry2ICurryCache.stats['hit'] += 1
        _deferred_log(logger, logging.INFO,
            'module %s: ICurry cache hit (a program error)',
            self.modulename if self.anonymous else name
          )
        return
      if self.anonymous:
        if not config.is_anonymous_modname(name):
          _deferred_log(logger, logging.WARNING,
              'ignoring a cache entry of module %r found under the key of %r'
            , name, self.modulename
            )
          return
        if name != self.modulename:
          text = rename_module(text, name, self.modulename)
          interfaces = {
              suffix: None if value is None
                      else rename_module(value, name, self.modulename)
                  for suffix, value in interfaces.items()
            }
      elif name.rpartition('.')[2] != self.modulename:
        _deferred_log(logger, logging.WARNING,
            'ignoring a cache entry of module %r found under the key of %r'
          , name, self.modulename
          )
        return
      self._write(text, interfaces, imports)
      from .toolchain import _curry2icurry
      # The reader compares an unrewritten FlatCurry with the restored ICurry.
      # Check first: rewriting could hide an obsolete cached translation.
      # Use the caller's resolution context, including loaded imports.
      try:
        reason = _curry2icurry.icurry_stale_reason(file_out, currypath)
      except (OSError, UnicodeError) as err:
        reason = 'unreadable restored product: %s (%s)' % (file_out, err)
      if reason is not None:
        with _memo_lock:
          Curry2ICurryCache.stats['miss'] += 1
        _deferred_log(logger, logging.WARNING,
            'module %s: ICurry cache row refused: %s; translating again',
            self.modulename if self.anonymous else name, reason)
        # Do not delete: another writer may already have replaced this row.
        return
      _curry2icurry.rewrite_on_hit(file_in)
      self.found = True
      with _memo_lock:
        Curry2ICurryCache.stats['hit'] += 1
      _deferred_log(logger, logging.INFO, 'module %s: ICurry cache hit', name if not self.anonymous else self.modulename)

    def __bool__(self):
      return self.found

    def _write(self, text, interfaces, imports=None):
      '''
      Writes the interface files beside the output file, an empty file for a
      NULL column, and then the ICurry text to the output file.  Every write
      goes through a temporary file.
      '''
      from .toolchain import _curry2icurry
      _curry2icurry.invalidate_receipt(self.file_out)
      for suffix in INTERFACE_SUFFIXES:
        write_file(
            interface_filename(self.file_out, suffix), interfaces[suffix] or ''
          )
      write_file(self.file_out, text)
      write_file(self.file_out + '.imports', imports or '{}')
      _curry2icurry.write_source_receipt(self.file_out, self.source_digest)

    def update(self):
      '''
      Reads the output file and the interface files beside it, and stores them
      under the key.  An interface file that is missing or empty is stored as
      NULL.
      '''
      assert not self.found
      if self.db is None or self.key is None:
        return
      from .toolchain._findcurry import verify_loaded_product
      verify_loaded_product(self.file_out)
      with open(self.file_out, encoding='utf-8') as stream:
        text = stream.read()
      name = icurry_modulename(text)
      if name is None:
        _deferred_log(logger, logging.WARNING, 'not caching %s: no module name found', self.file_out)
        return
      interfaces = {
          suffix: _read_interface(interface_filename(self.file_out, suffix))
              for suffix in INTERFACE_SUFFIXES
        }
      # The first front-end run may have created interfaces of imports.
      # Publish under their resulting content, never the pre-run absence.
      if not self._refresh_key():
        return
      self._store(name, text, None, interfaces)

    def _refresh_key(self):
      try:
        current = _input_snapshot(self.file_in, self.key_args[1])
      except OSError:
        self.inputs_changed = True
        return False
      sources, interfaces = self.snapshot
      if current[0] != sources or any(value is not None and
          current[1].get(name) != value for name, value in interfaces.items()):
        from .toolchain import _productlock
        _productlock.log(logger, logging.INFO,
            'not caching %s: inputs changed during compilation', self.file_in)
        self.inputs_changed = True
        return False
      self.key = icurry_cache_key(*self.key_args, snapshot=current)
      self.snapshot = current
      return True

    def update_error(self, err):
      '''
      Stores the failure of the front end, when ``err`` (the CompileError of
      ``_system.pexec``) reports an error of the program.  Another failure is
      not stored.
      '''
      assert not self.found
      if self.db is None or self.key is None:
        return
      stderr = getattr(err, 'stderr', None)
      if not is_program_error(stderr):
        _deferred_log(logger, logging.DEBUG, 'not caching the failure of %s', self.file_in)
        return
      if not self._refresh_key():
        return
      diagnostic = json.dumps({'source': filesys.absolute_path(self.file_in), 'stderr': stderr})
      self._store(self.modulename, '', diagnostic)

    def _store(self, name, text, error, interfaces=None):
      interfaces = interfaces or {}
      imports = _read_interface(self.file_out + '.imports') if error is None else None
      if error is None and not self._record_matches_key(imports):
        _deferred_log(logger, logging.INFO,
            'not caching module %s: imported interface view differs from the '
            'cache key (%s.imports)', name, self.file_out)
        return
      try:
        try:
          try:
            self.db.execute(
                'INSERT OR REPLACE INTO [%s]'
                '(key, name, text, fint, icurry, imports, error, created) '
                'VALUES(?, ?, ?, ?, ?, ?, ?, ?)' % Curry2ICurryCache.TABLE
              , ( self.key, name, text
                , interfaces.get('.fint'), interfaces.get('.icurry')
                , imports, error, time.time()
                )
              )
            self.db.commit()
          finally:
            self.db.rollback()
        finally:
          # No-op after commit/rollback; a single interrupted rollback still
          # closes this thread's transaction before the exception escapes.
          self.db.rollback()
      except sqlite3.Error as err:
        _deferred_log(logger, logging.WARNING, 'cannot update the cache: %s', err)

    def _record_matches_key(self, imports):
      from .toolchain import _interfaces
      recorded = _interfaces.decode(imports) if imports is not None else None
      # Preserve the permissive Slot contract for missing records; readers
      # reject those old/incomplete rows. Never mislabel a known producer view.
      if recorded is None:
        return True
      paths = _interfaces.search_path(self.file_in, self.key_args[1])
      # Rewrites can introduce imports outside the source closure (set0 lift).
      # Check those against the same reader view, without rejecting their names.
      return all((self.snapshot[1][name] if name in self.snapshot[1] else
          _interfaces.digest(name, paths)) == digest
          for name, digest in recorded.items())
