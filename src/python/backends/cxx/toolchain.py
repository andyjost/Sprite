'''
The build steps of the C++ backend: ICurry text to C++, and C++ to a shared
object.

The C++ compiler is the slow step.  Every generated module includes
curryrt/curryrt.hpp, and parsing that header costs about two thirds of the time g++
needs for a small module.  So the toolchain precompiles the header once, and
g++ loads the result.  See PrecompiledHeader.

Generated code comes in two flavors, as the runtime does (make DEBUG=1).  The
release flavor drops the assertions, the stack protector, and the procedure
linkage table.  The debug flavor keeps the assertions and compiles for a
debugger.  A module follows the flavor of the installed runtime
(config.cxx_flavor) unless the interpreter flag ``debug`` is set.  See
FLAVOR_FLAGS and Cpp2So.flavor.

A compiled module stays valid as long as the runtime headers it was compiled
against, the flags of its flavor and the installation it links against do not
change.  The headers are those the generated code includes: the include
closure of curryrt/curryrt.hpp (runtime_headers).  A header of the runtime outside
that closure, one the runtime library alone uses, is not part of the stamp,
so an edit to it rebuilds the library and no module.  Cpp2So records the
digest of the closure and of the flags, and the installation as text, beside
each shared object (the ABI stamp, <module>.so.abi) and compiles the module
again when the installation gives another digest or another path.
See runtime_digest, object_digest, and Cpp2So.is_stale.  A generated .cpp
file carries a format stamp; ICurry2Cpp, which writes the file, refuses one of
another format.  See ICurry2Cpp.is_stale.
Generated C++ and ABI stamps also name imported interfaces and ICurry
bodies; changed imports invalidate the generated file and the object.

An object names no path, so it serves any tree (format 13 of the generated
code).  Each object carries a SONAME, the full name of its module and the
format version, "sprite-<module>.so.<format>" (soname); the linker records the
SONAMEs of the objects of the imports as the NEEDED entries of an object,
and the loader imports those modules before it opens the object, so the
dynamic linker finds each name mapped (loader.load_module).  The record of
a module names its source relative to the installation or to the object
(compiler._source_file_name).  See Cpp2So for the link line.

A compile stores its products in the product cache, and a plan places the
cached products of a module instead of generating and compiling it when the
cache holds them.  See Cpp2So.restore, Cpp2So.store and
curry.toolchain._productcache.
'''
from ...utility.locking import Lock as _SpriteLock
from ..generic.toolchain import ICurry2TargetSource
from . import compiler, msvc
from ... import cache, config, exceptions
from ...objects.handle import getHandle
from ...utility import curryname, filesys
from ...toolchain import (
    plans, _filenames, _findcurry, _loadcurry, _makecurry, _productcache
  , _system, _productlock, _interfaces
  )
import functools, hashlib, itertools, json, logging, os, re, shutil, sys, tempfile, threading, time

logger = logging.getLogger(__name__)
_warning_lock = _SpriteLock()

# A quoted include directive, the form the runtime headers use for one
# another.  The pattern matches a directive inside an #if block as well: a
# header included under a condition is part of the closure, whatever the
# macros of a compilation say.
INCLUDE_PAT = re.compile(rb'^[ \t]*#[ \t]*include[ \t]*"([^"]+)"', re.MULTILINE)

def _read_header(filename, include_dir):
  '''The bytes of a runtime header.  PrerequisiteError when it cannot be read.'''
  try:
    with open(filename, 'rb') as stream:
      return stream.read()
  except OSError as exc:
    raise exceptions.PrerequisiteError(
        'cannot read the runtime header %r of the installation at %r (%s).'
        '  Is the installation complete?' % (filename, include_dir, exc)
      )

def _include_closure(include_dir):
  '''
  The include closure of the headers the generated code includes
  (compiler.RUNTIME_INCLUDES) under ``include_dir``: a dict from the path of
  each header to its bytes, in the order of the paths relative to the
  include directory.  A quoted include is resolved as the compiler resolves
  it: against the directory of the including header first, then against the
  include directory.  An include whose target exists nowhere is skipped (the
  compiler would find it on its own search path, or the include is
  conditional); a target that exists and cannot be read raises
  PrerequisiteError.  A root that does not exist gives nothing.
  '''
  texts = {}
  pending = [
      os.path.join(include_dir, *name.split('/'))
      for name in compiler.RUNTIME_INCLUDES
    ]
  while pending:
    filename = os.path.normpath(pending.pop())
    if filename in texts or not os.path.lexists(filename):
      continue
    text = _read_header(filename, include_dir)
    texts[filename] = text
    for name in INCLUDE_PAT.findall(text):
      parts = name.decode('utf-8', 'replace').split('/')
      for base in os.path.dirname(filename), include_dir:
        target = os.path.join(base, *parts)
        if os.path.lexists(target):
          pending.append(target)
          break
  def relative(item):
    return os.path.relpath(item[0], include_dir)
  return dict(sorted(texts.items(), key=relative))

def runtime_headers(include_dir=None):
  '''
  The runtime headers the generated code includes, in a fixed order.  Every
  generated file includes curryrt/curryrt.hpp (compiler.RUNTIME_INCLUDES), and the
  list is the include closure of that header under ``include_dir``, by
  default the installed include directory: the header, every header it
  includes with a quoted directive, and so on, a conditional include
  (#ifdef) counted.  A header of the runtime that no include of the closure
  reaches, one the runtime library alone uses, is not in the list, so an
  edit to it leaves the digest of the ABI stamp as it is (runtime_digest)
  and compiles no module again.  The list is sorted by the path of each
  header relative to the include directory, so the digest does not depend
  on the order of the directives.  Empty when the root does not exist (an
  installation without headers).

  Raises:
    PrerequisiteError: a header of the closure exists and cannot be read
    (see runtime_digest).
  '''
  if include_dir is None:
    include_dir = config.installed_path('include')
  return list(_include_closure(include_dir))

@functools.lru_cache(maxsize=None)
def runtime_digest(include_dir=None):
  '''
  A digest of the runtime headers the generated code includes
  (runtime_headers) under ``include_dir``, by default the installed ones:
  the ABI that generated code is compiled against.  The digest covers the
  names and the contents of the headers of the closure, not their time
  stamps and not the other headers of the runtime.  So a new copy of the
  same headers, as make stage installs, gives the same digest, a change to
  any header of the closure gives another, and a change to a header outside
  it (the equality of graphs, the walks, the bytecode of the interpreter)
  gives the same.  The result is cached for the life of the process.

  Returns None when the tree holds no header. Such an installation cannot
  compile; import provenance and stamp format are still checked.

  Raises:
    PrerequisiteError: a header cannot be read.  make stage links the
    installed headers to the source tree, so this happens when the source
    tree is gone.  The message names the installation.
  '''
  base = include_dir
  if base is None:
    base = config.installed_path('include')
  texts = _include_closure(base)
  if not texts:
    return None
  digest = hashlib.sha256()
  for filename, text in texts.items():
    digest.update(os.path.relpath(filename, base).encode('utf-8'))
    digest.update(b'\0')
    digest.update(text)
    digest.update(b'\0')
  return digest.hexdigest()[:16]

# The compiler flags of the two flavors of generated code.  They follow the
# flags of the runtime build (see the build flavor in configure).  The release
# flavor drops the assertions (-DNDEBUG) and the stack protector, calls the
# runtime without the procedure linkage table, and lets the compiler bind the
# functions of a translation unit locally.  The debug flavor keeps the
# assertions and compiles for a debugger.
FLAVOR_FLAGS = {
    'release': [
        '-O3', '-DNDEBUG', '-fno-stack-protector', '-fno-plt'
      , '-fno-semantic-interposition'
      ]
  , 'debug': ['-O0', '-g']
  }

# Whether the platform links Mach-O with ld64 (macOS) rather than ELF with
# GNU ld.  The flags below follow the linker; the generated code is the same.
IS_DARWIN = sys.platform == 'darwin'
IS_WINDOWS = sys.platform == 'win32'
MSVC_FLAGS = ['/std:c++17', '/EHsc', '/bigobj',
              '/D_CRT_SECURE_NO_WARNINGS', '/clang:-fno-strict-aliasing']

# The flags of the release flavor that are notions of ELF: the procedure
# linkage table and semantic interposition.  Mach-O has neither, and clang
# on macOS warns on them, so the flavor leaves them out there.
ELF_ONLY_FLAGS = frozenset(['-fno-plt', '-fno-semantic-interposition'])

# The link flags of a module.  A module binds its own functions locally.  So a
# call to a function of the runtime headers that the compiler did not inline
# does not go through the procedure linkage table to the copy in the module
# loaded first.  The linker records every library of the link line as a
# NEEDED entry (--no-as-needed), so the NEEDED entries of an object name the
# objects of all its imports, in the order of the IMPORTS line of the
# generated file, whether or not the object takes a symbol from each.  The
# default differs between toolchains (g++ of Debian and Ubuntu passes
# --as-needed, which drops a library the object takes no symbol from), and
# the loader reads the imports of an object from these entries
# (loader.needed_modules), so the form is pinned here.  The flags enter the
# digest of the stamp (object_digest).
#
# On macOS the object names no library to load.  Its references to the
# runtime and to the tables of its imports are resolved when it is loaded,
# among the images the process has mapped (-undefined dynamic_lookup): the
# runtime library, which the extension loaded, and the objects of the
# imports, which the loader opens first.  The imports are recorded as weak
# dependents by their names (-weak_library; see _compileCommand), so the
# loader reads them from the load commands as it reads the NEEDED entries
# of an ELF object, and dyld passes over a name it cannot find.  The name
# of an object is given with -install_name, in place of -soname.
GNU_LINK_FLAGS = ['-Wl,-Bsymbolic-functions', '-Wl,--no-as-needed']
DARWIN_LINK_FLAGS = ['-Wl,-undefined,dynamic_lookup']
LINK_FLAGS = [] if IS_WINDOWS else DARWIN_LINK_FLAGS if IS_DARWIN else GNU_LINK_FLAGS

def flavor_flags(flavor):
  '''
  The compiler flags of a flavor of generated code: 'release' or 'debug'.
  On macOS the release flavor leaves out the flags that are ELF notions
  (ELF_ONLY_FLAGS).
  '''
  if IS_WINDOWS:
    return ['/MD', '/O2', '/DNDEBUG'] if flavor == 'release' else ['/MDd', '/D_DEBUG', '/Od', '/Zi']
  flags = list(FLAVOR_FLAGS[flavor])
  if IS_DARWIN:
    flags = [flag for flag in flags if flag not in ELF_ONLY_FLAGS]
  return flags

# The compiler flags of the collectors of the runtime (make GC=...).  The
# inline writers of the runtime headers (Node::rewrite and the others in
# node.hxx) differ under the Memory Pool System, so a module is compiled
# with the macro of the installed collector.  See src/curryrt/graph/gc/mps.cpp.
GC_FLAGS = {
    'wdgc': []
  , 'mps': ['-DSPRITE_GC_MPS']
  }

# The flag of the counters of writes into old nodes of the block heap (make
# GC_WRITE_COUNTERS=1; see src/curryrt/graph/gc/wdgc.cpp).  Their sites in the
# runtime headers (the indexer of indexing.hxx, Node::successor_node) are
# empty inline functions without it, so a module is compiled with the
# setting of the installed runtime.
GC_WRITE_COUNTERS_FLAGS = ['-DSPRITE_GC_WRITE_COUNTERS']

def gc_flags(gc=None, write_counters=None):
  '''
  The compiler flags of a collector of the runtime, by default the collector
  of the installed runtime (config.cxx_gc), with the flag of the write
  counters when ``write_counters`` is true, by default when the installed
  runtime has them (config.cxx_gc_write_counters).  The counters belong to
  the block heap: 'mps' never gets the flag.
  '''
  if gc is None:
    gc = config.cxx_gc()
  if write_counters is None:
    write_counters = config.cxx_gc_write_counters()
  flags = list(GC_FLAGS[gc])
  if gc == 'wdgc' and write_counters:
    flags += GC_WRITE_COUNTERS_FLAGS
  return [flag.replace('-D', '/D', 1) for flag in flags] if IS_WINDOWS else flags

def object_digest(flavor=None, include_dir=None, gc=None, write_counters=None):
  '''
  The digest of the ABI stamp of an object compiled now: a digest of the
  runtime headers the generated code includes (runtime_digest), of the
  flags of ``flavor``, by default
  the flavor of the installed runtime (config.cxx_flavor), of the flags of
  the collector ``gc`` and of its write counters, by default the installed
  ones (config.cxx_gc, config.cxx_gc_write_counters), of the link flags, of
  the compiler the runtime was built with (config.cxx_compiler: its version
  and target, as the build recorded them in sysconfig/cxx_compiler) and of
  the format of the generated code (compiler.FORMAT_VERSION).  So a change
  to a header of the closure, to the flags of a flavor, to the collector,
  to the write counters, to the compiler of the build or to the format
  compiles every object again, once; a change to a header outside the
  closure compiles none.  The digest covers what decides whether an object
  fits a runtime, and nothing of where the runtime is installed: two
  installations of one runtime give one digest, so the product cache can
  serve both, and a package relocated by its manager keeps its objects.
  The installation is the second line of the stamp, as text (see Cpp2So).
  The compiler enters through the record of the build, not through a probe
  of the compiler at hand: an installation without a compiler computes the
  digest of its shipped objects all the same.  The flags of the environment
  (CXXFLAGS) are not part of the digest.

  Returns None when the tree holds no header (see runtime_digest).
  '''
  headers = runtime_digest(include_dir)
  if headers is None:
    return None
  if flavor is None:
    flavor = config.cxx_flavor()
  digest = hashlib.sha256(headers.encode('utf-8'))
  for flag in flavor_flags(flavor) + gc_flags(gc, write_counters) + LINK_FLAGS + (MSVC_FLAGS if IS_WINDOWS else []):
    digest.update(b'\0')
    digest.update(flag.encode('utf-8'))
  digest.update(b'\0compiler ')
  digest.update(config.cxx_compiler().encode('utf-8'))
  digest.update(b'\0format %d\0stamp 2' % compiler.FORMAT_VERSION)
  return digest.hexdigest()[:16]

def installation_path():
  '''
  The real path of the installation: the text of the second line of an ABI
  stamp.  The stamp names the installation the object was compiled under,
  and an object whose stamp names another is stale (Cpp2So.is_stale): a
  copy of an installation made by hand compiles its objects again, and a
  package whose manager rewrote the text keeps them (the decision of issue
  #100).  The object itself names no path since format 13 of the generated
  code: it names the objects of its imports and the runtime library by
  SONAME (see soname), so the line is the one tie between an object and an
  installation.
  '''
  return os.path.realpath(config.prefix())

# The prefix of the SONAME of a compiled module.  A system library is named
# "lib<name>.so.<version>" (libgcc_s.so.1, libc.so.6), which a bare
# "<module>.so.<format>" would match; the prefix holds a character no
# module name holds, so the two kinds of name never meet.
SONAME_PREFIX = 'sprite-'

def soname(fullname, format_version=None):
  '''
  The SONAME of the object of the module ``fullname``: the full name of the
  module and the format of the generated code (compiler.FORMAT_VERSION by
  default), in the form "sprite-<module>.so.<format>", for instance
  "sprite-Data.List.so.13".  The compile step gives every object its
  SONAME, and the linker records the SONAME of each object on the link
  line as a NEEDED entry of the importer.  The dynamic linker satisfies
  such an entry with an object of that name that the process has mapped
  already, whatever its path, so the loader imports the modules an object
  needs before it opens the object (loader.needed_modules).  The format
  version is part of the name, so an object of another format never
  satisfies the entry; the ABI stamp keeps such an object out of a process
  in any case.  A dot of the module name is a dot of the SONAME; the
  prefix and the suffix ".so." bound the name (module_of_soname).
  '''
  if format_version is None:
    format_version = compiler.FORMAT_VERSION
  return '%s%s.so.%d' % (SONAME_PREFIX, fullname, format_version)

def module_of_soname(name):
  '''
  The full name of the module whose object has the SONAME ``name`` (see
  soname), or None when ``name`` is not of that form: the name of a system
  library, or of the runtime library.  The format version is not checked.
  '''
  if not name.startswith(SONAME_PREFIX):
    return None
  fullname, sep, version = name[len(SONAME_PREFIX):].rpartition('.so.')
  if not sep or not fullname or not version.isdigit():
    return None
  if not curryname.isLegalModulename(fullname):
    return None
  return fullname

# The sources of the code generator of this backend, whose change changes the
# generated code: the emitter and its helpers in this directory, the generic
# emitter, the optimizer with its analyses, which rewrite the ICurry before
# the emitter reads it, and the readers of the ICurry on the way from the
# .icy file to the emitter (the ICurry types and their text reader, the
# loader and the image writer of the toolchain).  A directory stands for its
# Python files.  They are part of the key of the product cache (see
# Cpp2So.product_facts): the format stamp of a generated file names its
# layout, which changes less often than the code, and the cache must not
# serve the code of one tree to another tree whose generator differs.
GENERATOR_SOURCES = [
    os.path.join('backends', 'cxx', 'compiler.py')
  , os.path.join('backends', 'cxx', 'materialize.py')
  , os.path.join('backends', 'cxx', 'passthrough.py')
  , os.path.join('backends', 'generic', 'compiler.py')
  , os.path.join('backends', 'generic', 'renderer.py')
  , os.path.join('interpreter', 'optimize.py')
  , os.path.join('icurry')
  , os.path.join('icurry', 'analysis')
  , os.path.join('icurry', 'types')
  , os.path.join('toolchain', '_icurry2image.py')
  , os.path.join('toolchain', '_loadcurry.py')
  ]

def generator_files():
  '''The files of GENERATOR_SOURCES, relative to the package, sorted.'''
  package = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
  for relpath in GENERATOR_SOURCES:
    path = os.path.join(package, relpath)
    if os.path.isdir(path):
      for name in sorted(os.listdir(path)):
        if name.endswith('.py'):
          yield os.path.join(relpath, name), os.path.join(path, name)
    else:
      yield relpath, path

@functools.lru_cache(maxsize=None)
def generator_digest():
  '''A digest of the files of GENERATOR_SOURCES, cached for the life of the process.'''
  digest = hashlib.sha256()
  for relpath, path in generator_files():
    digest.update(relpath.encode('utf-8'))
    digest.update(b'\0')
    try:
      with open(path, 'rb') as stream:
        digest.update(stream.read())
    except FileNotFoundError:
      pass
    digest.update(b'\0')
  return digest.hexdigest()[:16]

def extend_plan_skeleton(interp, skeleton, *, disk=False):
  assert interp is not None
  if interp.flags['interpret'] == 'all' and not disk:
    # Every module is interpreted from its image (see ICurry2Cpp.ends_plan).
    # The plan ends there, so a compiled object is never looked for.
    return
  build = DiskBuild(interp) if disk else None
  flag, suffixes, _ = skeleton[-1]
  skeleton[-1] = flag, suffixes, ICurry2Cpp(interp, build=build)
  skeleton.append((plans.MAKE_TARGET_OBJECT, ['.cpp'], Cpp2So(interp, build=build)))
  skeleton.append((plans.UNCONDITIONAL, [config.module_object_suffix()] , None))

# The format stamp of a generated .cpp file.  The stamp heads the file.
FORMAT_PAT = re.compile(r'// FORMAT: (\d+)')

def format_version(file_in):
  '''The format stamp of a generated file.  A file without one is format 1.'''
  _findcurry.verify_loaded_product(file_in)
  with open(file_in, 'r') as stream:
    for line in itertools.islice(stream, 16):
      m = FORMAT_PAT.match(line)
      if m:
        return int(m.group(1))
  return 1

def source_interfaces(file_in):
  _findcurry.verify_loaded_product(file_in)
  with open(file_in, encoding='utf-8') as stream:
    return _source_interfaces(itertools.islice(stream, 16))

def _source_interfaces(lines):
  for line in lines:
    if line.startswith('// INTERFACES: '):
      return _interfaces.decode(line[len('// INTERFACES: '):])
  return None

def import_search_path(interp, filename, currypath=None):
  path = _findcurry.import_path(interp, currypath)
  return _interfaces.search_path(filename, interp.path if path is None else path)

def registered_names(source):
  if source is None: return []
  from . import curryrtbindings as curryrt
  return curryrt.registered_names(_filenames.logging_module_name(source))

def input_record(interp, source):
  from ...toolchain._frontend import ROUTE_VERSION
  from ...toolchain._curry2icurry import receipt_source
  from .materialize import primitive_wrapper_names
  generation = _findcurry.generation_for_source(source, interp) if source else None
  try:
    if generation is not None:
      recorded = receipt_source(generation.texts.get('.icy.source', b'').decode('ascii')) or None
    else:
      with open(_filenames.icurryfilename(source) + '.source', encoding='ascii') as stream:
        recorded = receipt_source(stream.read())
  except (OSError, ValueError, AttributeError):
    recorded = None
  # Cache admission checks this against the destination. Ordinary products
  # may keep another location, as private snapshots and saved modules do.
  return dict(source=recorded,
      filename=compiler._source_file_name(source) if source is not None else None,
      registry=registered_names(source),
      wrappers=primitive_wrapper_names(source, interp, generation),
      route=ROUTE_VERSION, budget=interp.flags['inline_budget'])

def source_record(filename):
  _findcurry.verify_loaded_product(filename)
  try:
    with open(filename, encoding='utf-8') as stream:
      for line in itertools.islice(stream, 16):
        if line.startswith('// INPUT: '):
          return json.loads(line[len('// INPUT: '):])
  except (OSError, ValueError):
    pass
  return None

def input_current(record, filename, interp=None, registry=None):
  try:
    source = _filenames.curryfilename(filename)
  except ValueError:
    return True # an explicitly saved object outside the product tree
  if not isinstance(record, dict):
    return False
  from ...toolchain._frontend import ROUTE_VERSION
  from . import image
  from .materialize import primitive_wrapper_names
  digest = image.digest(source)
  # Source-free generated inputs may omit empty wrapper authorization.
  return record.get('registry') == (registered_names(source) if registry is None else registry) \
      and record.get('wrappers', [] if digest is None else None) == primitive_wrapper_names(source, interp) \
      and record.get('route') == ROUTE_VERSION \
      and (digest is None or record.get('source') == digest)

def source_is_stale(file_in, currypath=None, interp=None):
  '''
  Whether generated C++ has another format or imported interface/body
  provenance, including a file written before that provenance was recorded.
  '''
  _findcurry.verify_loaded_product(file_in, interp)
  return not input_current(source_record(file_in), file_in, interp) or \
      format_version(file_in) != compiler.FORMAT_VERSION or not \
      _interfaces.objects_current(source_interfaces(file_in),
          _interfaces.search_path(file_in, currypath))

class DiskBuild:
  """Receipts of this build, independent of the compiler's image session."""
  def __init__(self, interp):
    self.interp = interp
    self.objects = {}
    self.verified = {}

  def _source(self, name, currypath):
    if name.endswith(('.curry', '.icy', '.img', '.cpp', config.module_object_suffix())):
      return name
    plan = plans.makeplan(self.interp, plans.MAKE_ALL)
    return next(_findcurry._modulefiles(plan, name, currypath), None)

  def _imports(self, source):
    from . import image
    from ...toolchain import _curry2icurry
    curryfile = _filenames.sourcefilename(source)
    icy = _filenames.icurryfilename(source)
    if curryfile.endswith('.curry') and os.path.isfile(curryfile) \
        and not _curry2icurry.source_matches(curryfile, icy):
      with open(curryfile, 'rb') as stream:
        names = list(cache.SourceInfo(curryfile, stream.read()).imports)
    else:
      try:
        names = list(image.read(_filenames.replacesuffix(source, '.img'))['imports'])
      except (OSError, ValueError):
        try:
          names = list(_interfaces.imports(icy))
        except (OSError, ValueError):
          names = []
    if _filenames.module_name(source) != 'Prelude' and 'Prelude' not in names:
      names.insert(0, 'Prelude')
    return names

  @_findcurry.with_resolution
  def prepare(self, name, currypath):
    """Read dependencies using the image receipts of current disk objects."""
    source = self._source(name, currypath)
    if source is not None and not os.path.isdir(source):
      self.imports(self._imports(source), currypath)

  @_findcurry.with_resolution
  def imports(self, names, currypath):
    from . import image
    from ...utility.binding import binding
    self.verify()
    currypath = _findcurry.import_path(self.interp, currypath)
    if currypath is None:
      currypath = list(self.interp.path)
    seen = set()
    checker = Cpp2So(self.interp)
    def visit(name):
      if name in seen or _findcurry.loaded_generation(name, self.interp) is not None:
        return
      seen.add(name)
      source = self._source(name, currypath)
      if source is None or os.path.isdir(source):
        return # Let the ordinary importer diagnose missing modules/packages.
      for dependency in self._imports(source):
        visit(dependency)
      objectfile = _filenames.replacesuffix(source, config.module_object_suffix())
      if not os.path.isfile(objectfile) or not checker.stamp_is_current(objectfile, currypath):
        return # The dependency graph must schedule missing/stale objects first.
      try:
        budget = image.read(_filenames.replacesuffix(source, '.img'))['budget']
      except (OSError, ValueError, KeyError):
        return
      # Execution accepted a current object regardless of its image budget.
      # Preserve that declaration/receipt view without opening the object.
      # The ordinary image importer still validates source, route and imports.
      with binding(self.interp.flags, 'inline_budget', budget):
        self.interp._import_(name, currypath=currypath)
    for name in names:
      visit(name)
    self.verify()

  def reset(self):
    from . import image
    from ...utility.binding import binding
    budget = self.interp.flags['inline_budget']
    generation = _findcurry.loaded_generation('Prelude', self.interp)
    if generation is not None and generation.source_spelling:
      objectfile = _filenames.replacesuffix(
          generation.source_spelling, config.module_object_suffix())
      if os.path.isfile(objectfile) and Cpp2So(self.interp).stamp_is_current(objectfile):
        budget = image.read(generation.image)['budget']
    # reset reloads a previously loaded Prelude. Its declaration view must
    # remain the one a current object supplied, even for a foreign budget.
    with binding(self.interp.flags, 'inline_budget', budget):
      self.interp.reset()

  def retire_target(self, filename):
    """Verify the image session before replacing a loaded target's products."""
    self.verify()
    generation = _findcurry.generation_for_source(filename, self.interp)
    if generation is not None:
      # Reset reloads a loaded Prelude. Unlink the target first so even
      # that module's old native snapshot is retired before publication.
      getHandle(self.interp.modules[generation.name]).unlink(self.interp)
      self.reset()

  def remember(self, path):
    from . import image
    if path is not None and path.endswith(config.module_object_suffix()):
      self.objects[_filenames.module_name(path)] = (
          path, image.digest(path), image.digest(Cpp2So.stampfile(path)))
    return path

  def object(self, name, compiler, currypath):
    from . import image
    saved = self.objects.get(name)
    if saved is not None:
      path, digest, stamp = saved
      for filename, expected in ((path, digest), (Cpp2So.stampfile(path), stamp)):
        if image.digest(filename) != expected:
          raise exceptions.CompileError(
              'the completed product of module %s changed outside this batch: %r; '
              'run sprite-make again' % (name, filename))
      generation = _findcurry.loaded_generation(name, self.interp)
      # A reset may resolve the same name from another source. Reuse only
      # the translation represented by that newly loaded image.
      icy = _filenames.icurryfilename(path)
      same_input = generation is None or all(
          image.digest(_filenames.replacesuffix(icy, suffix)) ==
          generation.product_digest(suffix)
          for suffix in ('.icy', '.fint', '.icurry'))
      if same_input and compiler.stamp_is_current(path, currypath):
        return path
      del self.objects[name]
    return None

  def verify(self, *, published=(), paths=None):
    from . import image, tiered
    from types import SimpleNamespace
    # Keep the first observation of every path independently of the session.
    # Reloading after reset must never bless an outside replacement.
    generations = []
    for name in self.interp.modules.copy():
      generation = _findcurry.loaded_generation(name, self.interp)
      if generation is not None:
        generations.append(generation)
        receipt = self.verified.setdefault(name,
            SimpleNamespace(name=name, digests={}))
        for path, digest in generation.digests.copy().items():
          receipt.digests.setdefault(path, digest)
    published = {os.path.realpath(path): image.digest(path) for path in published}
    paths = None if paths is None else {os.path.realpath(path) for path in paths}
    for receipt in self.verified.values():
      for path in receipt.digests:
        if path not in published and (paths is None or path in paths):
          _findcurry.verify_product(receipt, path)
    for generation in generations:
      receipt = self.verified[generation.name]
      for path, digest in generation.digests.copy().items():
        if path not in published and (paths is None or path in paths) \
            and digest != receipt.digests[path]:
          _findcurry.verify_product(generation, path)
    # Only actual publications replace evidence. An interpreted generation
    # accepts its own outputs; a mapped generation still names its old object.
    if published:
      with tiered._state.directory_lock:
        receipts = list(self.verified.values()) + [
            generation for generation in generations if generation.object is None]
        for receipt in receipts:
          for path in receipt.digests.keys() & published.keys():
            receipt.digests[path] = published[path]


class ICurry2Cpp(ICurry2TargetSource):
  NAME = 'icurry2cpp'
  SUFFIX = '.cpp'

  def __init__(self, interp, *, build=None):
    super().__init__(interp)
    self.build = build

  def __call__(self, *args, **kwds):
    if self.build is not None:
      self.build.prepare(args[0], args[1])
      self.build.verify()
    product = super().__call__(*args, **kwds)
    if self.build is not None:
      self.build.verify(published=(product,))
      self.build.reset()
    return product

  def ends_plan(self, filename):
    '''
    Tells whether the plan ends at ``filename``, an image file this step would
    compile.  Under the interpreter flag ``interpret`` set to 'new', a
    module that reached the image stage without a compiled object is
    interpreted by the runtime (curryrt/icurry.hpp; see materialize.py), so
    this step and the C++ compiler do not run for it. The jit flags may
    compile its interpreted functions after loading (see tiered.py).  A module with a current object never reaches this
    step: the object is the newest file.
    '''
    return self.build is None and self.interp.flags['interpret'] == 'new' \
        and filename.endswith(('.img',))

  @_findcurry.with_resolution
  def is_stale(self, filename, currypath=None):
    '''
    Tells whether a .cpp file this step wrote is unusable (source_is_stale).
    The plan asks this step when the file ends the plan (sprite-make --cxx);
    with a compile step after it, Cpp2So asks the same question.  The plan
    asks about the image input of this step as well, which is never refused.
    '''
    if not filename.endswith('.cpp'):
      return False
    recorded = source_interfaces(filename)
    if recorded:
      self.interp._import_(list(recorded),
          currypath=_findcurry.import_path(self.interp, currypath))
    return source_is_stale(filename, import_search_path(self.interp, filename, currypath), self.interp)

class PrecompiledHeader(object):
  '''
  The precompiled form of curryrt/curryrt.hpp.

  The files live in <root>/curryrt/curryrt.hpp.gch/. The root is the installed
  include directory unless SPRITE_CXX_PCH_ROOT says otherwise. Each member
  names the compiler, flags and the digest of the header closure. GCC uses
  -include to select this exact member through its .gch sibling, and clang
  uses -include-pch. An older member with matching compiler options cannot
  substitute for the selected content generation.

  A member is stale when its headers changed or are newer. Old members may
  be removed after preparing a current member; their ages are only cleanup
  hints and never establish the selected member's content identity.
  When the directory cannot be written or the build fails, the toolchain logs
  one warning per root and compiles without the header.  The generated code
  is the same either way.
  '''
  HEADER = os.path.join('curryrt', 'curryrt.hpp')

  # The roots for which a build failed in this process.  No second attempt.
  _failed = set()

  def __init__(self, root, cxx, cxxflags):
    self.root = root
    self.cxx = cxx
    self.cxxflags = list(cxxflags)
    try:
      self.content = self.header_digest()
    except OSError:
      self.content = None
    self.directory = os.path.join(root, self.HEADER + '.gch')
    self.filename = os.path.join(self.directory, self.flavor + '.gch')

  @property
  def flavor(self):
    '''The member name for this compiler and these flags, without suffix.'''
    exe = os.path.realpath(self.cxx)
    try:
      stamp = str(os.path.getmtime(exe))
    except OSError:
      stamp = ''
    key = '\0'.join([exe, stamp, self.content or 'unreadable'] + self.cxxflags)
    digest = hashlib.sha1(key.encode('utf-8')).hexdigest()[:12]
    level = ''.join(
        flag[1:] for flag in self.cxxflags
                 if flag.startswith('-O') or flag == '-g'
      )
    return '%s-%s' % (level or 'default', digest)

  @staticmethod
  def header_files():
    '''
    The headers the precompiled header depends on: the include closure of
    curryrt/curryrt.hpp (runtime_headers).  A header outside it never makes a
    member stale.
    '''
    return runtime_headers()

  @classmethod
  def header_digest(cls):
    result = hashlib.sha256()
    include = config.installed_path('include')
    for path in cls.header_files():
      try:
        name = os.path.relpath(path, include)
      except ValueError: # Windows paths on different drives
        name = os.path.normcase(os.path.abspath(path))
      else:
        if name == os.pardir or name.startswith(os.pardir + os.sep):
          name = os.path.normcase(os.path.abspath(path))
      result.update(name.encode('utf-8'))
      result.update(b'\0')
      with open(path, 'rb') as stream:
        result.update(stream.read())
      result.update(b'\0')
    return result.hexdigest()

  def is_current(self):
    '''
    True when the member exists and no header is newer.  False when a
    header of the closure cannot be read (PrerequisiteError, an OSError):
    the build then fails on the same header, and prepare() logs its one
    warning.
    '''
    try:
      stamp = os.path.getmtime(self.filename)
      return self.content == self.header_digest() and all(
          os.path.getmtime(f) <= stamp for f in self.header_files())
    except OSError:
      return False

  def prepare(self):
    '''
    Builds the member if it is missing or stale.  Returns True when g++ can
    use it, and False when the toolchain must compile without it.
    '''
    if self.root in self._failed:
      return False
    if self.is_current():
      self.remove_stale_members()
      return True
    try:
      self.build()
    except (OSError, exceptions.CompileError) as exc:
      with _warning_lock:
        warn = self.root not in self._failed
        self._failed.add(self.root)
      if not warn:
        return False
      _productlock.log(logger, logging.WARNING,
          'cannot build the precompiled header %r (%s); generated code is '
          'compiled without it.  Set SPRITE_CXX_PCH_ROOT to a writable '
          'directory, or to the empty string to silence this warning.'
        , self.filename, exc
        )
      return False
    self.remove_stale_members()
    return True

  def remove_stale_members(self):
    '''
    Removes the other members of the directory that are older than a header.
    g++ tries the members in the order of the directory and uses the first
    one whose options agree with the compilation; it never compares a member
    with the headers.  So when a compilation defines a macro that the
    current member was built without (the macro of the write counters, or
    of the Memory Pool System), g++ rejects that member and may take a stale
    one of an earlier runtime, and the module is compiled against old
    headers.  A flavor whose member is removed builds it again.  A member
    that another process reads stays readable after the unlink.
    '''
    try:
      newest = max(os.path.getmtime(f) for f in self.header_files())
      names = os.listdir(self.directory)
    except (OSError, ValueError):
      return
    for name in names:
      path = os.path.join(self.directory, name)
      if path == self.filename or not name.endswith('.gch'):
        continue
      try:
        if os.path.getmtime(path) < newest:
          _productlock.log(logger, logging.INFO, 'Removing the stale precompiled header %r', path)
          os.unlink(path)
      except OSError:
        pass

  def build(self):
    '''Compiles the header into a temporary file, then moves it into place.'''
    header = config.installed_path('include', self.HEADER)
    os.makedirs(self.directory, exist_ok=True)
    # A partial file must never sit in the .gch directory, where g++ would
    # try it.  Build beside the directory and move the result in.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.directory),
        prefix='.%s-' % os.path.basename(self.filename), suffix='.tmp')
    os.close(fd)
    cmd = [self.cxx, '-x', 'c++-header'] + self.cxxflags + [header, '-o', tmp]
    _productlock.log(logger, logging.INFO, 'Precompiling %r', self.filename)
    if logger.isEnabledFor(logging.DEBUG):
      _productlock.log(logger, logging.DEBUG, 'Command: %s', ' '.join(cmd))
    with filesys.remove_file_on_error(tmp):
      _system.pexec(cmd)
      os.replace(tmp, self.filename)

class Cpp2So(object):
  '''
  Compiles a generated .cpp file into a shared object, in the flavor of the
  installed runtime or, under the interpreter flag ``debug``, in the debug
  flavor (see flavor).  Each object gets an ABI stamp, a text file beside it
  (<module>.so.abi) of three lines::

      <digest>
      <installation>
      {"version": 1, "imports": {"Module": "<digest>", ...}}

  The first line is the digest of the runtime headers the generated code
  includes and of the flags the object was compiled with (object_digest),
  16 hex digits.  The second line
  is the real path of the installation the object was compiled under
  (installation_path).  An object is current when the digest is accepted
  (accepted_digests) and the path is the installation of the process
  (is_stale).  So a copy of an installation made by hand keeps objects
  whose stamps name the original and compiles them again, and a package
  whose manager rewrites the path at install time (conda lists the stamps
  in info/has_prefix as text files) keeps its objects. Wheel stamps instead
  name the installation relative to their own directory, so pip needs no
  rewrite hook. A stamp of one
  line, or two lines without import provenance, is stale. The third line
  records direct imported interfaces and ICurry bodies, also recorded in
  generated C++ (source_interfaces); changed imports regenerate that file
  before recompiling the object.

  The link line names no path that the object keeps.  The object gets the
  SONAME of its module (soname; the module name comes from the header of
  the generated file, "// MODULE: N"), the objects of its imports stand on
  the line by their files and enter the object as their SONAMEs (the
  NEEDED entries; every import, in the order of the IMPORTS line, see
  LINK_FLAGS), and the runtime library enters as -lcurryrt (libcurryrt.so),
  which the extension module of the backend has loaded.  On macOS the
  imports enter as weak dependents by their names and the runtime by no
  entry at all; both are resolved among the mapped images when the object
  is loaded (DARWIN_LINK_FLAGS).  So readelf -d shows no
  absolute path, and an object compiled in one tree loads in a copy of the
  tree at another path, or from the product cache in another tree.  A
  program that opens such an object with dlopen and without the loader
  must open the objects of its imports first, in dependency order, with
  the runtime library loaded or on the search path; or it must name, on
  LD_LIBRARY_PATH, a directory that holds each import under its SONAME.

  A compile stores its products in the product cache (store), and the plan
  places the cached products of a module instead of a compile (restore).
  '''
  STAMP_SUFFIX = '.abi'
  manages_product_lock = True

  def __init__(self, interp, *, build=None):
    self.interp = interp
    self.build = build

  def __repr__(self):
    return 'cpp2so'

  def ends_plan(self, filename):
    '''
    Tells whether the plan ends at ``filename``, a generated .cpp file this
    step would compile.  Under the interpreter flag ``interpret`` set to
    'new', a module with a generated file and no object (a background
    compile that was cancelled) is interpreted from the image beside the
    file, which loadcurry reads. The jit flags select any later compile.  Without the image the plan goes on.
    '''
    return self.build is None and self.interp.flags['interpret'] == 'new' \
        and filename.endswith('.cpp') \
        and os.path.isfile(_filenames.icurryfilename(filename))

  @property
  def flavor(self):
    '''
    The flavor this step compiles in: 'debug' under the interpreter flag
    ``debug`` or in a debug installation (make DEBUG=1), else 'release'.
    '''
    if self.interp.flags['debug']:
      return 'debug'
    return config.cxx_flavor()

  def digest(self):
    '''The stamp this step writes: the object_digest of its flavor.'''
    return object_digest(self.flavor)

  def accepted_digests(self):
    '''
    The stamps of the objects this step keeps.  An object of the installed
    flavor is always kept.  Under the interpreter flag ``debug`` an object of
    the debug flavor is kept as well.  So a debug session keeps the objects
    of the installation and its own, and a session without the flag compiles
    the debug objects again, once.  Empty when the installation holds no
    headers.
    '''
    installed = object_digest()
    if installed is None:
      return set()
    digests = {installed}
    if self.interp.flags['debug']:
      digests.add(object_digest('debug'))
    return digests

  @_findcurry.with_resolution
  def is_stale(self, filename, currypath=None):
    '''
    Tells whether a cached file of this step is unusable.  The plan then
    starts again from the file before it (Plan.prune_stale).  ``currypath``
    is the search path of the imports of the module
    (_findcurry.imports_path).

    A .cpp file is stale when its format stamp is not the emitter's
    (source_is_stale; a file without a stamp is format 1).

    A .so file is stale when its ABI stamp is missing, holds a digest this
    step does not accept (accepted_digests), or names another installation
    (stamp_is_current): the object was compiled against other headers, with
    the flags of another flavor, or under another installation.  The check
    reads the headers, not time stamps, so a new copy of the same runtime
    keeps every object, and a relocated package keeps its objects.  An
    installation without headers (runtime_digest gives None) checks the
    installation and imported interfaces, without a header comparison.
    A .so file is stale
    as well when an import of its module runs without an object
    (import_lacks_an_object).
    '''
    if filename.endswith(config.module_object_suffix()):
      if not self.stamp_is_current(filename, currypath):
        return True
      before = self.product_snapshot(filename)
      lacks_object = self.import_lacks_an_object(filename, currypath)
      return lacks_object or before != self.product_snapshot(filename) \
          or not self.stamp_is_current(filename, currypath)
    return source_is_stale(filename, import_search_path(self.interp, filename, currypath), self.interp)

  @_findcurry.with_resolution
  def stale_reason(self, sofile, currypath=None):
    '''Explain an interpreted import without changing the plan's decisions.'''
    source = _filenames.curryfilename(sofile)
    icyfile = _filenames.icurryfilename(source)
    from ...toolchain import _curry2icurry
    if _curry2icurry.source_changed(source, icyfile) or (
        os.path.isfile(source) and os.path.getmtime(source) > os.path.getmtime(sofile)):
      return 'the source'
    digest, path, recorded, record = self._read_stamp_records(sofile)
    if not input_current(record, sofile, self.interp):
      return 'the translation input'
    accepted = self.accepted_digests()
    if path is None or recorded is None or (accepted and digest not in accepted):
      return 'the ABI stamp'
    search = import_search_path(self.interp, sofile, currypath)
    if not _interfaces.objects_current(recorded, search):
      return "an import's interface"
    return 'the ABI stamp'

  @_findcurry.with_resolution
  def stamp_is_current(self, sofile, currypath=None, check_source=True, registry=None):
    '''
    Tells whether the ABI stamp of ``sofile`` holds a digest this step
    accepts and names this installation. Paths are compared by file identity
    after resolving links, so another spelling of the same directory names
    this installation all the same. Without headers,
    only the runtime digest comparison is skipped; import provenance stays
    mandatory, including the new stamp format.
    An explicit object load can skip source freshness while still checking
    the ABI and dependency provenance of that compiled artifact.
    '''
    _findcurry.verify_loaded_product(sofile, self.interp)
    _findcurry.verify_loaded_product(self.stampfile(sofile), self.interp)
    accepted = self.accepted_digests()
    digest, path, recorded, record = self._read_stamp_records(sofile)
    if check_source and not input_current(record, sofile, self.interp, registry):
      return False
    if (accepted and digest not in accepted) or path is None:
      _productlock.log(logger, logging.DEBUG, 'ABI stamp %s: digest=%r accepted=%r installation=%r',
          sofile, digest, accepted, path)
      return False
    # Wheels cannot rewrite text resources at pip install time. Their
    # shipped stamps name the installation relative to the stamp itself.
    # Absolute stamps of developer installs and the product cache keep
    # their existing meaning; the compatibility digest is unchanged.
    if not os.path.isabs(path):
      path = os.path.join(os.path.dirname(sofile), path)
    expected = installation_path()
    same_installation = os.path.realpath(path) == expected
    if not same_installation:
      try:
        same_installation = (os.path.isdir(path) and os.path.isdir(expected)
                             and os.path.samefile(path, expected))
      except OSError:
        same_installation = False
    if not same_installation:
      _productlock.log(logger, logging.DEBUG, 'ABI stamp %s: installation=%r expected=%r',
          sofile, path, installation_path())
      return False
    search = import_search_path(self.interp, sofile, currypath)
    current = _interfaces.objects_current(recorded, search)
    if not current and logger.isEnabledFor(logging.DEBUG):
      _productlock.log(logger, logging.DEBUG, 'ABI stamp %s: recorded imports=%r current imports=%r',
          sofile, recorded, None if recorded is None else
          _interfaces.object_snapshot(recorded, search))
    return current

  def import_lacks_an_object(self, sofile, currypath=None):
    '''
    Tells whether an import of the module of ``sofile`` runs without a
    compiled object.  The imports are read from the generated file beside
    the object, or from the NEEDED entries of the object when the file is
    gone (sprite-make --tidy removes it; loader.needed_modules), and
    imported first, on the search path ``currypath`` (by default the path
    of the interpreter).  The two lists agree: the linker records every
    import (LINK_FLAGS).

    The object names the objects of its imports as needed libraries, by
    SONAME (see _dependencies), and the dynamic linker satisfies each name
    with the object of that name the process has mapped.  When an import
    was edited, its object is stale: under the interpreter flag
    ``interpret`` the import is interpreted from its ICurry, no object of
    its name is mapped, and the load of the importer would fail.  So an
    object is loaded only when every import was loaded from its object; a
    module whose import is interpreted is interpreted too (or compiled
    again, without the flag).  An object whose imports cannot be read is
    trusted; the loader reads them once more before it opens the object
    (loader.load_module).
    '''
    if self.build is not None:
      return False
    from . import loader
    cppfile = _filenames.replacesuffix(sofile, '.cpp')
    _findcurry.verify_loaded_product(cppfile, self.interp)
    _findcurry.verify_loaded_product(sofile, self.interp)
    try:
      if os.path.isfile(cppfile):
        imports = self._importedModules(cppfile)
      else:
        imports = loader.needed_modules(sofile)
    except (exceptions.PrerequisiteError, OSError, ValueError) as exc:
      _productlock.log(logger, logging.DEBUG, 'The imports of %r cannot be read (%s)', sofile, exc)
      return False
    currypath = _findcurry.import_path(self.interp, currypath)
    for modulename in imports:
      module = self.interp._import_(modulename, currypath=currypath)
      if getHandle(module).sofilename is None:
        _productlock.log(logger, logging.DEBUG,
            'The object %r is not loaded: its import %s has no object'
          , sofile, modulename
          )
        return True
    return False

  @classmethod
  def stampfile(cls, sofile):
    '''The ABI stamp of a shared object.'''
    return sofile + cls.STAMP_SUFFIX

  @classmethod
  def _read_stamp_records(cls, sofile):
    _findcurry.verify_loaded_product(cls.stampfile(sofile))
    try:
      with open(cls.stampfile(sofile), encoding='utf-8') as stream:
        lines = stream.read().splitlines()
      digest, path = (lines + ['', ''])[:2]
      imports = _interfaces.decode(lines[2]) if len(lines) == 3 else None
      details = json.loads(lines[2]) if len(lines) == 3 else {}
      record = details.get('input')
      return digest.strip() or None, path.strip() or None, imports, record
    except (OSError, ValueError, IndexError, AttributeError):
      return None, None, None, None

  @classmethod
  def read_stamp_lines(cls, sofile):
    '''
    The two lines of the ABI stamp of ``sofile``: the digest and the real
    path of the installation.  A missing line is None; so is each of a
    missing stamp.
    '''
    _findcurry.verify_loaded_product(cls.stampfile(sofile))
    try:
      with open(cls.stampfile(sofile), 'r') as stream:
        lines = stream.read().splitlines()
    except OSError:
      return None, None
    lines = [line.strip() for line in lines[:2]]
    lines += [None] * (2 - len(lines))
    return lines[0] or None, lines[1] or None

  @classmethod
  def read_stamp(cls, sofile):
    '''The digest recorded in the ABI stamp of ``sofile``, or None.'''
    return cls.read_stamp_lines(sofile)[0]

  @classmethod
  def read_import_stamp(cls, sofile):
    _findcurry.verify_loaded_product(cls.stampfile(sofile))
    try:
      with open(cls.stampfile(sofile), encoding='utf-8') as stream:
        lines = stream.read().splitlines()
      return _interfaces.decode(lines[2]) if len(lines) == 3 else None
    except (OSError, UnicodeError):
      return None

  def write_stamp(self, sofile, imports=None, input_receipt=None):
    '''
    Records the stamp of this step beside ``sofile``: its digest and the
    real path of this installation (see the class).  Without headers there
    is no digest, and no stamp is written.
    '''
    digest = self.digest()
    if digest is None:
      return
    stamp = self.stampfile(sofile)
    if imports is None:
      cppfile = _filenames.replacesuffix(sofile, '.cpp')
      if os.path.isfile(cppfile):
        imports = source_interfaces(cppfile)
      else:
        imports = self.read_import_stamp(sofile)
    record = json.loads(_interfaces.encode(imports or {}))
    cppfile = _filenames.replacesuffix(sofile, '.cpp')
    record['input'] = source_record(cppfile) if input_receipt is None else input_receipt
    cache.write_file(stamp, '%s\n%s\n%s\n' % (
        digest, installation_path(), json.dumps(record, sort_keys=True)))

  @classmethod
  def remove_stamp(cls, sofile):
    '''Removes the ABI stamp of ``sofile``, if there is one.'''
    try:
      os.unlink(cls.stampfile(sofile))
    except FileNotFoundError:
      pass

  def format_version(self, file_in):
    '''The format stamp of a generated file (format_version).'''
    _findcurry.verify_loaded_product(file_in, self.interp)
    return format_version(file_in)

  MODULE_PAT = re.compile(r'// MODULE: (\S+)')
  def _moduleName(self, file_in):
    '''
    The full name of the module of the generated file ``file_in``, from the
    comment in its header ("// MODULE: N"; compiler.vEmitHeader).  The
    SONAME of the object is formed from it (soname).
    '''
    _findcurry.verify_loaded_product(file_in, self.interp)
    with open(file_in, 'r') as stream:
      for line in itertools.islice(stream, 16):
        m = self.MODULE_PAT.match(line)
        if m:
          return m.group(1)
    raise exceptions.PrerequisiteError(
        'Cannot find the MODULE line in %r' % file_in
      )

  IMPORT_PAT = re.compile(r'// IMPORTS: (.*)')
  def _importedModules(self, file_in):
    '''
    Returns a list containing the full names of all modules imported by the
    specified .cpp file.  This information is stored in a comment near the top
    of the file.
    '''
    _findcurry.verify_loaded_product(file_in, self.interp)
    with open(file_in, 'r') as stream:
      for line in stream:
        m = re.match(self.IMPORT_PAT, line)
        if m:
          return [name for name in m.group(1).split() if name]
      else:
        raise exceptions.PrerequisiteError(
            'Cannot find IMPORTS list in %r' % file_in
          )

  def _sofilename(self, modulename, currypath=None):
    '''
    Gets the name of the .so file implementing the given module, which is
    imported on the search path ``currypath`` and the path of the
    interpreter (_findcurry.import_path).  An import that runs without a
    compiled object (interpreted under the interpreter flag ``interpret``,
    every module under 'all') is linked by its current object on disk, when
    it has one (_object_on_disk): the link line names the file for its
    SONAME, and the loader maps the imports when the object is opened.  So
    curry.save works under every mode of the flag.
    '''
    imports = _findcurry.import_path(self.interp, currypath)
    module = self.interp._import_(modulename, currypath=imports)
    h = getHandle(module)
    sofilename = h.sofilename
    if sofilename is None:
      sofilename = self._object_on_disk(modulename, imports)
    if sofilename is None:
      raise exceptions.PrerequisiteError(
          'No .so filename for module %r' % h.fullname
        )
    _findcurry.verify_loaded_product(sofilename, self.interp)
    if self.build is not None:
      self.build.verify(paths=(sofilename, self.stampfile(sofilename)))
    return sofilename

  def _object_on_disk(self, modulename, currypath):
    '''
    The current object of the module ``modulename`` beside its products on
    the search path ``currypath``, or None: no file of the module is found
    (a module compiled from text), no object lies beside its products, or
    the ABI stamp of the object is not this installation's
    (stamp_is_current).  The plan of the lookup ends at the image under
    'all' (extend_plan_skeleton), so the object is found by its name beside
    the current product, not through the plan.
    '''
    if self.build is not None:
      completed = self.build.object(modulename, self, currypath)
      if completed is not None:
        return completed
    generation = _findcurry.loaded_generation(modulename, self.interp)
    if generation is not None and generation.object:
      return _findcurry.verify_product(generation, generation.object)
    plan = plans.makeplan(self.interp, plans.MAKE_ALL)
    if currypath is None:
      # A module given by name: its imports are searched on the path of
      # the interpreter (_findcurry.import_path).
      currypath = list(self.interp.path)
    try:
      current = _findcurry.currentfile(plan, modulename, currypath)
    except (exceptions.ModuleLookupError, exceptions.PrerequisiteError):
      return None
    if os.path.isdir(current):
      return None
    try:
      curryfile = _filenames.curryfilename(current)
    except ValueError:
      return None
    sofile = _filenames.replacesuffix(
        _filenames.icurryfilename(curryfile), config.module_object_suffix()
      )
    if os.path.isfile(sofile) and self.stamp_is_current(sofile):
      _findcurry.verify_loaded_product(sofile, self.interp)
      if generation is not None and generation.product_digest('object') is None:
        generation.acquire_object(sofile)
      return sofile
    return None

  def _object_provenance(self, name):
    """Destination identity of a link input, independent of its snapshot."""
    if self.build is not None and name in self.build.objects:
      return self.build.objects[name][0]
    h = getHandle(self.interp.modules[name])
    if h.sofilename is not None:
      return h.sofilename
    generation = getattr(h.icurry, '_loaded_generation', None)
    source = generation.source_spelling if generation is not None else h.icurry.filename
    return _filenames.replacesuffix(source, config.module_object_suffix()) if source else None

  def _dependencies(self, file_in, currypath=None):
    '''
    Generates the .so files the specified .cpp file depends on.  They stand
    on the link line by their files, and the linker records each one by
    its SONAME (soname) in the NEEDED entries of the object (LINK_FLAGS),
    so the object names no path of this tree.
    '''
    if IS_WINDOWS:
      return
    for modulename in self._importedModules(file_in):
      yield self._sofilename(modulename, currypath)

  def _cxxflags(self):
    '''
    The flags that shape the compilation of a translation unit.  The
    precompiled header is built with the same list, and its member name is a
    digest of it.  The include directory is spelled by its real path, so the
    digest does not depend on the spelling of SPRITE_HOME: make stage names
    the installation through the link install/, the test drivers through its
    real path, and both must find the member the stage built.
    '''
    if IS_WINDOWS:
      yield '/I%s' % os.path.realpath(config.installed_path('include'))
      yield from MSVC_FLAGS
      yield from flavor_flags(self.flavor)
      yield from gc_flags()
      yield from os.environ.get('CXXFLAGS', '').split()
      return
    yield '-I%s' % os.path.realpath(config.installed_path('include'))
    yield '-fPIC'
    yield '-std=c++17'
    # The node graph is read through the pointer union NodeU, and a rewritten
    # node is overlaid with another struct (Node::forward_to): accesses the
    # aliasing rules of C++ call unrelated.  The runtime library compiles with
    # the same flag (CMakeLists.txt); issue #170.
    yield '-fno-strict-aliasing'
    if IS_DARWIN:
      # clang warns by default on the elided braces of a node's aggregate
      # initialization (builtins.hpp); the compile of a module is silent.
      yield '-Wno-missing-braces'
    for flag in flavor_flags(self.flavor):
      yield flag
    for flag in gc_flags():
      yield flag
    for flag in os.environ.get('CXXFLAGS', '').split():
      yield flag

  def _header(self):
    '''
    The precompiled header of a compile of this flavor, or None when the
    header is disabled (config.cxx_pch_root) or no compiler is installed.
    '''
    if IS_WINDOWS:
      return None
    root = config.cxx_pch_root()
    cxx = config.cxx_tool()
    if root is None or cxx is None:
      return None
    return PrecompiledHeader(root, cxx, self._cxxflags())

  def prepare_header(self):
    '''
    Builds the precompiled header when it is missing or stale.  Returns True
    when the compiler can use it, False when the header is disabled, no
    compiler is installed, or the build failed (then the objects compile
    without it).  sprite-make --jobs calls this once before its children
    start, so that the children do not each build the header.
    '''
    header = self._header()
    return header is not None and header.prepare()

  def _pchflags(self):
    '''
    Prepares the precompiled header and selects its exact content generation.
    GCC searches for the .gch sibling of the forced include spelling; clang
    accepts the member directly with -include-pch.
    '''
    header = self._header()
    if header is None or not header.prepare():
      # GCC stops considering implicit PCH siblings after the first C++
      # tokens. A textual standard header prevents fallback from selecting
      # an old installed curryrt.hpp.gch member automatically.
      yield '-include'
      yield 'cstddef'
      return
    if IS_DARWIN:
      yield '-include-pch'
      yield header.filename
    else:
      # Name the one content generation directly. GCC accepts its .gch
      # sibling even without a textual header at this spelling.
      yield '-include'
      yield header.filename[:-len('.gch')]
      if header.root != config.installed_path('include'):
        yield '-I%s' % header.root

  @staticmethod
  def _missing_pch_fallback(cmd):
    for index, flag in enumerate(cmd[:-1]):
      path = cmd[index + 1]
      if flag == '-include-pch':
        member = path
      elif flag == '-include' and os.path.dirname(path).endswith('.gch'):
        member = path + '.gch'
      else:
        continue
      if not os.path.exists(member):
        return cmd[:index] + ['-include', 'cstddef'] + cmd[index + 2:]
    return None

  def _compileCommand(self, file_in, file_out, currypath=None):
    cxx = config.cxx_tool()
    if cxx is None:
      raise exceptions.CompileError(
          'cannot compile %r: no C++ compiler is installed at %r.  Install '
          'one and configure Sprite with CMake '
          '-DWITH_CXX_POSTINSTALL=PATH, or use the '
          'modules that make stage compiled. On Windows use '
          'Visual Studio 2017 or newer, or its Build Tools, with the workload "Desktop '
          'development with C++" and the component "C++ Clang tools for Windows", or '
          'clang-cl on PATH. Sprite finds it itself.'
        % (file_in, config.installed_path('tools', 'cxx'))
        )
    yield cxx
    if IS_WINDOWS:
      yield '/LD'
      yield from self._cxxflags()
      yield '/Fo' + file_out + '.obj'
      if self.flavor == 'debug':
        yield '/Fd' + file_out + '.pdb'
      yield file_in
      yield '/link'
      yield '/OUT:' + file_out
      yield '/IMPLIB:' + file_out + '.lib'
      yield config.installed_path('lib', 'libcurryrt.lib')
      return
    for flag in self._pchflags():
      yield flag
    yield '-shared'
    for flag in self._cxxflags():
      yield flag
    if IS_DARWIN:
      # ld64 names a library with -install_name, and takes an entry point
      # for an executable alone.
      yield '-Wl,-install_name,%s' % soname(self._moduleName(file_in))
    else:
      yield '-Wl,-eentry'
      yield '-Wl,-soname,%s' % soname(self._moduleName(file_in))
    for flag in LINK_FLAGS:
      yield flag
    yield file_in
    for sofilename in self._dependencies(file_in, currypath):
      if IS_DARWIN:
        yield '-Wl,-weak_library,%s' % sofilename
      else:
        yield sofilename
    if not IS_DARWIN:
      yield '-L%s' % config.installed_path('lib')
      yield '-lcurryrt'
    yield '-o'
    yield file_out

  @_findcurry.with_resolution
  @_system.updateCheck
  def __call__(self, file_in, currypath, **ignored):
    from ...toolchain import _destination
    file_in = _destination.canonical(file_in)
    if self.build is not None:
      self.build.retire_target(file_in)
    evidence = self.build
    if evidence is not None:
      evidence.verify()
    _findcurry.verify_loaded_product(file_in, self.interp)
    names = self._importedModules(file_in)
    if self.build is not None:
      self.build.imports(names, _findcurry.imports_path(currypath, **ignored))
    self.interp._import_(names,
        currypath=_findcurry.import_path(self.interp,
            _findcurry.imports_path(currypath, **ignored)))
    imports = _findcurry.imports_path(currypath, **ignored)
    products = _destination.images(self.interp, names)
    if not IS_WINDOWS or self.build is not None:
      for name in names:
        self._sofilename(name, imports)
        products.append(self._object_provenance(name))
    selected = _destination.select(file_in, products)
    if selected != file_in:
      # Regenerate C++ from the selected translation before compiling it.
      icyfile = _filenames.icurryfilename(selected)
      if os.path.isfile(icyfile):
        file_in = ICurry2Cpp(self.interp, build=self.build)(icyfile, currypath, **ignored)
      else:
        # A source-free generated input carries its own import receipt.
        # Validate it below before compiling into the private destination.
        try:
          _filenames.curryfilename(selected)
        except ValueError:
          selected = os.path.join(os.path.dirname(selected), '.curry',
              config.intermediate_subdir(), os.path.basename(selected))
          os.makedirs(os.path.dirname(selected), exist_ok=True)
        shutil.copyfile(file_in, selected)
        file_in = selected
    # The imports of a program given as a file are searched on its path;
    # those of a module given by name on the path of the interpreter.
    imports = _findcurry.imports_path(currypath, **ignored)
    if self.is_stale(file_in):
      if self.format_version(file_in) == compiler.FORMAT_VERSION:
        error = exceptions.CompileError(
            'the imported interfaces of %r changed after code generation; '
            'run sprite-make again' % file_in)
        error.retry_pipeline = True
        raise error
      # The emitter wrote this file, or the plan accepted it.  If its stamp
      # does not read back, every process would write and compile every
      # module again.  Stop here instead.
      raise exceptions.CompileError(
          'the format stamp of %r reads as %r, but the emitter writes %r'
        % (file_in, self.format_version(file_in), compiler.FORMAT_VERSION)
        )
    file_out = _filenames.replacesuffix(file_in, config.module_object_suffix())
    before = self.product_snapshot(file_out)
    directory = os.path.dirname(os.path.abspath(file_out))
    if not os.access(directory, os.W_OK):
      # The first write would fail with a bare "permission denied".  Name
      # the cause instead.  The common case is a read-only installation
      # whose shipped object is stale here: its stamp names another
      # installation or runtime (see object_digest).
      stamp = self.read_stamp(file_out)
      if not os.path.isfile(file_out):
        state = 'no object exists there'
      elif stamp is None:
        state = 'the object there has no ABI stamp'
      elif self.stamp_is_current(file_out):
        state = 'the object there is current, but a compile was asked for'
      else:
        state = 'the object there is stale (its ABI stamp names another ' \
                'installation or runtime)'
      raise exceptions.CompileError(
          'cannot compile %r: the directory %r cannot be written, and %s.  '
          'Make the directory writable, or run the program with sprite-exec, '
          'whose default interprets a module without a current object.'
        % (file_in, directory, state)
        )
    # Imports/native materialization must finish before taking the product
    # lock. Pin the input bytes too: another producer can replace the name.
    _findcurry.verify_loaded_product(file_in, self.interp)
    with open(file_in, 'rb') as stream:
      source = stream.read()
    provenance = _source_interfaces(source.decode('utf-8').splitlines()[:16])
    fd, tmp = tempfile.mkstemp(dir=directory, prefix='.compile-', suffix=config.module_object_suffix())
    os.close(fd)
    cpp = tmp + '.cpp'
    try:
      cache.write_file(cpp, source)
      cmd = list(self._compileCommand(cpp, tmp, imports))
      try:
        curryfile = _filenames.curryfilename(file_in)
      except ValueError:
        curryfile = None # An explicitly saved object has no source product tree.
      registry = registered_names(curryfile)
      facts = self.product_facts(curryfile, registry) if curryfile else None
      compile_env = msvc.environment()
      with _productlock.locked(file_in) as waited:
        if evidence is not None:
          evidence.verify()
        # A producer that published while we prepared or waited wins, even
        # during a forced rebuild.  The stamp is checked without an import.
        # An object that merely postdates the generated file is not taken:
        # the plan calls this step when the chain of the module was made
        # again from its source, and the time of a product does not prove
        # its text (issue #138; unit_issue138.py under interpret:off).
        another_won = before != self.product_snapshot(file_out)
        if another_won and os.path.isfile(file_out) \
            and self.stamp_is_current(file_out, registry=registry):
          return file_out
        _productlock.log(logger, logging.INFO, 'Compiling %r', file_out)
        if logger.isEnabledFor(logging.DEBUG):
          _productlock.log(logger, logging.DEBUG, 'Command: %s', ' '.join(cmd))
        compile_start = time.monotonic()
        try:
          _system.pexec(cmd, env=compile_env)
        except exceptions.CompileError:
          # Shared-root cleanup can remove the exact PCH after preparation.
          # Retry once with textual headers, disabling implicit PCH selection.
          fallback = self._missing_pch_fallback(cmd)
          if fallback is None:
            raise
          _system.pexec(fallback, env=compile_env)
        _productlock.log(logger, logging.INFO, 'Compiled %r in %.3f s', file_out, time.monotonic() - compile_start)
        published = (file_out, self.stampfile(file_out))
        if evidence is not None:
          evidence.verify()
        else:
          for path in published:
            _findcurry.verify_loaded_product(path, self.interp)
        # Invalidate the old stamp only for publication. Never unlink the
        # live object while a reader may open it; rename the complete one.
        self.remove_stamp(file_out)
        from . import curryrtbindings
        try:
          curryrtbindings.publish_object(tmp, file_out)
        except RuntimeError as error:
          raise exceptions.CompileError(
              'cannot publish %r: %s' % (file_out, error)) from None
        self.write_stamp(file_out, provenance, source_record(cpp))
        (evidence or DiskBuild(self.interp)).verify(published=published,
            paths=None if evidence is not None else published)
        _findcurry.verify_loaded_product(file_in)
        with open(file_in, 'rb') as stream:
          if stream.read() == source:
            self.store(file_in, file_out, currypath, registry=registry, facts=facts)
      return file_out
    finally:
      for path in (tmp, cpp, tmp + '.obj', tmp + '.lib', tmp + '.exp', tmp + '.pdb'):
        try:
          os.unlink(path)
        except FileNotFoundError:
          pass

  @classmethod
  def product_snapshot(cls, sofile):
    """File identity and stamp, for a reader's optimistic import/recheck."""
    try:
      st = os.stat(sofile)
      return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns,
              cls.read_stamp_lines(sofile), cls.read_import_stamp(sofile))
    except OSError:
      return None

  # The product cache
  # =================
  # The products of a compile (the generated file, the object and its stamp)
  # are stored under the digest of the stamp and a key of the facts that
  # decide them (product_facts, product_key), and the plan asks this step to
  # place the cached products of a module before each step
  # (plans.Plan.restore, _makecurry.Maker.make).  See
  # curry.toolchain._productcache.

  PRODUCT_SUFFIXES = ('.cpp', config.module_object_suffix())

  def product_facts(self, curryfile, registry=None):
    '''
    The facts, as strings, that decide the generated code and the object of
    a module beyond its source chain: the key of the product cache digests
    them (see _productcache.product_key).  In order: the format of the
    generated code (compiler.FORMAT_VERSION) and the digest of the sources
    of the code generator (generator_digest); the keys of the optimizer
    passes and the inline budget of the interpreter, which shape the code;
    the sorted registered names of the module; the source record embedded
    in the object; and the intermediate directory
    and route from Curry to ICurry (cache.frontend_digest), which decide the ICurry of a source.  No fact
    names an absolute tree: the products use relative paths since format 13
    (the SONAMEs and the record), so equivalent layouts share entries.
    Installation-relative source records must match: an object compiled in
    a temporary directory under the installation must not carry that
    directory into another destination (#286). Before format 13
    the real paths of the installation and of the directory of the source
    were facts, because the object named both.
    '''
    from ...interpreter import optimize
    from ... import cache
    flags = self.interp.flags
    return [
        'format %d' % compiler.FORMAT_VERSION
      , 'registry ' + json.dumps(registered_names(curryfile) if registry is None else registry)
      , 'source_record ' + hashlib.sha256(
          compiler._source_file_name(curryfile).encode('utf-8')).hexdigest()
      , 'generator ' + generator_digest()
      , 'optimizers ' + ' '.join(key for key, _ in optimize.default_optimizers)
      , 'inline_budget %d' % flags['inline_budget']
      , 'subdir ' + config.intermediate_subdir()
      , 'frontend ' + cache.frontend_digest()
      ]

  @_findcurry.with_resolution
  def product_key(self, filename, currypath, registry=None, facts=None):
    '''
    The key of the product cache for the module of ``filename``, a file of
    its chain (see _productcache.product_key), or None when the module has
    no text to digest.
    '''
    from .materialize import primitive_wrapper_names
    curryfile = _filenames.curryfilename(filename)
    path = _findcurry.import_path(self.interp, currypath)
    currypath = self.interp.path if path is None else path
    names = set(_productcache._imports(curryfile))
    names.update(_productcache.import_closure(curryfile, currypath))
    if os.path.basename(curryfile) != 'Prelude.curry':
      names.add('Prelude')
    return _productcache.product_key(
        curryfile, currypath, (self.product_facts(curryfile, registry) if facts is None else facts) + [
            'wrappers ' + json.dumps(primitive_wrapper_names(curryfile, self.interp)),
            _interfaces.encode(_interfaces.object_snapshot(
                names,
                _interfaces.search_path(curryfile, currypath)))]
      )

  @_findcurry.with_resolution
  def restore(self, file_in, currypath, **kwds):
    '''
    Places the cached products of the module of ``file_in``, a current image
    or generated file of the module, beside it: the generated file, the
    object, and a stamp for this installation.  Returns the object, or None
    when the cache is off or holds no entry, when the module is excluded
    (_productcache.excluded), when a recompile is forced
    (SPRITE_FORCE_RECOMPILE_CXX), when the directory cannot be written, or
    when an import of the module runs without an object
    (import_lacks_an_object): the object stays in place for a later plan,
    which finds it current once the import has its object, but the module
    is not loaded from it now.  Nothing is placed under the interpreter
    flag ``interpret`` set to 'new' either: that mode interprets a module
    without a current object and never compiles it (ICurry2Cpp.ends_plan),
    and a cached object would make the module compiled after all.  The
    placement counts on the compile clock.  ``currypath`` is the search
    path of the module; ``kwds`` are the keywords of the plan, whose
    ``is_sourcefile`` tells whether the imports are searched on it
    (_findcurry.imports_path).
    '''
    _findcurry.verify_loaded_product(file_in, self.interp)
    if not file_in.endswith(('.img', '.cpp')):
      return None
    if not _productcache.enabled() or config.force_recompile_cxx():
      return None
    if self.build is None and self.interp.flags['interpret'] == 'new':
      return None
    if _productcache.excluded(_filenames.curryfilename(file_in)):
      return None
    if self.build is not None:
      self.build.retire_target(file_in)
    evidence = self.build
    if evidence is not None:
      evidence.verify()
    from ...toolchain import _destination
    names = _interfaces.imports(_filenames.icurryfilename(file_in))
    if self.build is not None:
      self.build.imports(names, _findcurry.imports_path(currypath, **kwds))
    self.interp._import_(names,
        currypath=_findcurry.import_path(self.interp,
            _findcurry.imports_path(currypath, **kwds)))
    products = _destination.images(self.interp, names)
    if not IS_WINDOWS or self.build is not None:
      try:
        for name in names:
          self._sofilename(name, _findcurry.imports_path(currypath, **kwds))
          products.append(self._object_provenance(name))
      except exceptions.PrerequisiteError:
        return None
    if _destination.needs_private(file_in, products):
      return None
    digest = self.digest()
    if digest is None:
      return None
    sofile = _filenames.replacesuffix(file_in, config.module_object_suffix())
    directory = os.path.dirname(os.path.abspath(sofile))
    if not os.access(directory, os.W_OK):
      return None
    try:
      key = self.product_key(file_in, currypath)
    except OSError as exc:
      _productlock.log(logger, logging.DEBUG, 'No product cache key for %r (%s)', file_in, exc)
      return None
    if key is None:
      return None
    names = [
        os.path.basename(_filenames.replacesuffix(file_in, suffix))
        for suffix in self.PRODUCT_SUFFIXES
      ]
    found = _productcache.lookup(digest, key,
        names + [os.path.basename(self.stampfile(sofile))])
    if found is None or not self.product_source_current(
        found[names[0]], found[names[1]], file_in):
      if logger.isEnabledFor(logging.INFO):
        _productlock.log(logger, logging.INFO, 'module %s: product cache miss', _filenames.logging_module_name(file_in))
      return None
    with _makecurry.compile_clock, _productlock.locked(file_in):
      cppfile = _filenames.replacesuffix(sofile, '.cpp')
      published = (cppfile, sofile, self.stampfile(sofile))
      if evidence is not None:
        evidence.verify()
      else:
        for path in published:
          _findcurry.verify_loaded_product(path, self.interp)
      generation = _findcurry.generation_for_source(file_in, self.interp)
      publication_interp = None if generation is not None \
          and generation.object is None else self.interp
      try:
        # An interpreted target owns these outputs. The retained evidence
        # checks their old bytes; cache admission checks the new ones.
        with _findcurry.resolving(publication_interp):
          placed = _productcache.restore(digest, key, directory, names)
      except OSError as exc:
        _productlock.log(logger, logging.WARNING,
            'cannot restore %r from the product cache (%s); it is compiled'
          , sofile, exc
          )
        return None
      if placed is None:
        return None
      # The restored C++ is an output too; stamp its new bytes before
      # refreshing precisely the paths this restore wrote.
      with _findcurry.resolving(publication_interp):
        self.write_stamp(sofile)
      (evidence or DiskBuild(self.interp)).verify(published=published,
          paths=None if evidence is not None else published)
    _productlock.log(logger, logging.INFO, 'Restored %r from the product cache', sofile)
    if logger.isEnabledFor(logging.INFO):
      _productlock.log(logger, logging.INFO, 'module %s: product cache hit (%s)',
          _filenames.logging_module_name(file_in), key)
    before = self.product_snapshot(sofile)
    if self.import_lacks_an_object(
        sofile, _findcurry.imports_path(currypath, **kwds)
      ):
      return None
    if before != self.product_snapshot(sofile) or not self.stamp_is_current(sofile):
      return None
    return sofile

  def product_source_current(self, cppfile, sofile, destination):
    '''The C++ and object receipts agree with the source-record cache fact.'''
    try:
      record = source_record(cppfile)
      digest, _, imports, object_record = self._read_stamp_records(sofile)
      source = _filenames.curryfilename(destination)
      return isinstance(record, dict) and \
          record.get('filename') == compiler._source_file_name(source) and \
          record == object_record and digest == self.digest() and \
          imports == source_interfaces(cppfile)
    except OSError:
      return False

  @_findcurry.with_resolution
  def store(self, cppfile, sofile, currypath, registry=None, facts=None):
    '''
    Stores the products of a compile in the product cache: the generated
    file, the object and its stamp.  Nothing when the cache is off.  A
    cache that cannot be written is logged once and left alone.
    '''
    if not _productcache.enabled():
      return
    if _productcache.excluded(_filenames.curryfilename(cppfile)):
      return
    if not self.product_source_current(cppfile, sofile, cppfile):
      return
    if facts is not None:
      expected = self.product_facts(_filenames.curryfilename(cppfile), registry)
      if [fact for fact in facts if fact.startswith('source_record ')] != \
          [fact for fact in expected if fact.startswith('source_record ')]:
        return
    digest = self.digest()
    if digest is None:
      return
    try:
      key = self.product_key(cppfile, currypath, registry=registry, facts=facts)
      if key is None:
        return
      _productcache.store(digest, key, [cppfile, sofile, self.stampfile(sofile)])
    except OSError as exc:
      with _warning_lock:
        warn = 'store' not in self._warned
        self._warned.add('store')
      if warn:
        _productlock.log(logger, logging.WARNING,
            'cannot store %r in the product cache at %r (%s); set '
            'SPRITE_PRODUCT_CACHE to a writable directory, or to the empty '
            'string to turn the cache off'
          , sofile, _productcache.root(), exc
          )
      return
    if logger.isEnabledFor(logging.INFO):
      _productlock.log(logger, logging.INFO, 'module %s: product cache stored', _filenames.logging_module_name(cppfile))

  # The warnings this process logged once about the cache.
  _warned = set()
