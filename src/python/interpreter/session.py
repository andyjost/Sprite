'''The public module and session operations.'''

from .. import backends, config, exceptions
from ..objects import CurryPackage
from ..objects.handle import getHandle
from ..objects.terms import check_live, check_module, ModuleInfo, Term
from . import flags as flagmod
import base64, contextvars, os, re, shutil, sys, tempfile, weakref
from dataclasses import dataclass
from collections.abc import Mapping
from types import MappingProxyType


class Flags(Mapping):
  """A live read-only view of settings published by reset."""
  def __init__(self, interp):
    self.interp = interp
  def __getitem__(self, key): return self.interp.flags[key]
  def __iter__(self): return iter(self.interp.flags.copy())
  def __len__(self): return len(self.interp.flags)


class Modules(Mapping):
  '''A live view of the modules, without their packages.'''
  def __init__(self, interp):
    self.interp = interp

  def __iter__(self):
    return (name for name, module in self.interp.modules.copy().items()
        if not isinstance(module, CurryPackage))

  def __len__(self):
    return sum(1 for _ in self)

  def __getitem__(self, name):
    module = self.interp.modules[name]
    if isinstance(module, CurryPackage):
      raise KeyError(name)
    return module


def import_(interp, name, *, path=None):
  isfile = isinstance(name, os.PathLike)
  name = os.fspath(name)
  isfile = isfile or name.endswith(('.curry', '.lcurry')) or os.sep in name \
      or bool(os.altsep and os.altsep in name)
  if isfile and not name.endswith('.curry'):
    try:
      text = _source_text(name)
    except OSError as error:
      raise exceptions.ModuleLookupError('%s; searched curry.path' % error) from None
    from ..toolchain import _filenames, _findcurry
    tokens = iter(_filenames._header_tokens(text))
    modulename = os.path.splitext(os.path.basename(name))[0]
    for token in tokens:
      if token == 'module':
        modulename = next(tokens, modulename)
        break
    _findcurry.reject_library_shadow(modulename, name, interp)
    if modulename in interp.modules:
      from .import_ import warn_edited, warn_other_file
      module = interp.modules[modulename]
      warn_edited(module)
      source = getattr(module, '.source_file', None)
      if source is None or os.path.realpath(source) != os.path.realpath(name):
        warn_other_file(module, name)
      return module
    search = [os.path.dirname(os.path.abspath(name))] + list(
        interp.path if path is None else path)
    with interp._using_path(search):
      module = compile(interp, text, name=modulename)
    setattr(module, '.source_file', os.path.abspath(name))
    from .import_ import record_source
    record_source(module)
    return module
  try:
    return interp._import_(name, currypath=path, is_sourcefile=isfile)
  except exceptions.ModuleLookupError as error:
    raise exceptions.ModuleLookupError('%s; searched curry.path' % error) from None


def _source_text(name):
  with open(name, encoding='utf-8') as stream:
    if not name.endswith('.lcurry'):
      return stream.read()
    lines, code = [], False
    for line in stream:
      if line.strip() == r'\begin{code}':
        code = True
        lines.append('')
      elif line.strip() == r'\end{code}':
        code = False
        lines.append('')
      else:
        lines.append(line if code else line[1:] if line.startswith('>') else '')
    return '\n'.join(lines)


def compile(interp, source, *, name=None, imports=()):
  imports = tuple(imports)
  module = interp._compile(source, imports=imports, modulename=name)
  setattr(module, '.compile_imports', imports)
  setattr(module, '.compile_source', source)
  return module


def wait(interp, module=None):
  if module is not None:
    check_module(module)
  from ..backends.cxx import tiered
  if tiered.enabled(interp):
    if module is None:
      tiered.wait(interp=interp)
    else:
      tiered.wait_for(module.__name__, interp=interp)


def reset(interp, **flags):
  _reset_session(interp, flags)
  _reset_imports()


def _reset_session(interp, flags, *, _completed=None):
  """The session part of reset, also used inside a failed reload's gate."""
  settings = flagmod.get_default_flags() if flags else dict(interp.flags)
  if flags:
    settings['backend'] = interp.flags['backend']
    settings.update(flagmod.getflags(flags))
  flagmod.check_flags(settings)
  interp._reset(flags=settings)
  interp._import_('Prelude')
  if _completed is not None:
    _completed[0] = interp._session


def _reset_imports():
  """Finish reset outside native_metadata, where Python imports may wait."""
  # Python owns publication of a hook result until exec_module completes.
  # Wait for each tracked name without holding the heap or a Sprite lock.
  from importlib._bootstrap import _get_module_lock
  from ..utility.locking import lib_import_lock, lib_import_names
  prefix = config.python_package_name() + '.lib'
  with lib_import_lock:
    names = set(lib_import_names)
  names.update(name for name in sys.modules.copy()
      if name == prefix or name.startswith(prefix + '.'))
  for name in sorted(names, reverse=True):
    mutex = _get_module_lock(name)
    mutex.acquire()
    try:
      module = sys.modules.pop(name, None)
      if name == prefix and module is not None:
        for key, value in vars(module).copy().items():
          from ..objects import CurryModule
          if isinstance(value, CurryModule):
            delattr(module, key)
    finally:
      mutex.release()
  package = sys.modules.get(config.python_package_name())
  if package is not None:
    package.__dict__.pop('lib', None)


def reload(interp, module, *, text=None):
  check_module(module)
  _check_reload_owner(interp, module)
  source = getattr(module, '.source_file', None) or ModuleInfo(module).file
  if text is None and source is None:
    raise exceptions.LoadError('cannot reload text module %r without text; use curry.reload(module, text=...)' % module.__name__)
  if source is not None \
      and interp.flags['interpret'] == 'off':
    raise exceptions.LoadError(
        "cannot reload %r on backend 'cxx'; use curry.reset(interpret='new') "
        'or a new process' % source)
  from ..utility.locking import native_metadata
  entry_session = interp._session
  reset_done = [entry_session]
  try:
    for attempt in range(4):
      snapshot, modules = native_metadata(_reload_modules)(interp, module)
      prepared = _preflight_reload(interp, modules, source, text)
      wait(interp)
      result = native_metadata(_replace_module)(
          interp, module, source, text, getattr(module, '.compile_imports', ()),
          _reset_done=reset_done, _prepared=(snapshot, prepared))
      if result is not None:
        return result
    raise exceptions.LoadError(
        "cannot reload %r: loaded modules changed during four checks; "
        'retry the reload when imports and reloads have finished' % module.__name__)
  except BaseException as error:
    if reset_done[0] is not entry_session:
      # The session is already reset in the replacement's hold. As in reset,
      # Python import locks must be acquired only after releasing that hold.
      _reset_imports()
      message = ("cannot reload %r: its previous code was already retired when "
          'the reload failed; the interpreter was reset; every module must be '
          'imported or compiled again') % module.__name__
      if isinstance(error, Exception):
        raise exceptions.LoadError(message) from error
      error.add_note(message)
    raise


def _module_imports(module):
  raw = getHandle(module).icurry
  generation = getattr(raw, '_loaded_generation', None)
  return tuple(name for name, _ in generation.imports) if generation else raw.imports


def _reload_snapshot(interp):
  # Preflight's interface view scans every loaded generation, including
  # unrelated modules. Keep all of them in the certificate, without walking
  # the reverse closure again at the final check.
  with interp._state_lock:
    return {name: (item, getattr(item, '.version'))
        for name, item in interp.modules.copy().items()
        if not isinstance(item, CurryPackage)
        and name not in interp._expression_pending
        and not getattr(item, '.expression', False)}


def _reload_modules(interp, module):
  """Snapshot this registry and order its reverse dependency closure."""
  check_module(module)
  _check_reload_owner(interp, module)
  snapshot = _reload_snapshot(interp)
  registry = {name: item for name, (item, _) in snapshot.items()}
  imports = {name: _module_imports(item) for name, item in registry.items()}
  users = {}
  for name, dependencies in imports.items():
    for dependency in dependencies:
      users.setdefault(dependency, []).append(name)
  affected = {module.__name__}
  pending = [module.__name__]
  while pending:
    for name in users.get(pending.pop(), ()):
      if name not in affected:
        affected.add(name)
        pending.append(name)
  ordered, seen = [], set()
  def visit(name):
    if name in seen:
      return
    seen.add(name)
    for dependency in imports[name]:
      if dependency in affected:
        visit(dependency)
    ordered.append(registry[name])
  for name in sorted(affected):
    visit(name)
  # Select the target by identity, independent of traversal position.
  return snapshot, [module] + [item for item in ordered if item is not module]


@dataclass
class _ReloadSource:
  module: object
  origin: object
  body: str
  imports: tuple
  path: list
  statements: list
  stamp: object


def _reload_order(target, entries, dependencies):
  by_name = {entry.module.__name__: entry for entry in entries}
  ordered, active, seen = [], [], set()
  def visit(name):
    if name in active:
      raise exceptions.LoadError(
          "cannot reload %r with %r: cyclic dependency; "
          'reset the interpreter and import again' % (active[-1], name))
    if name in seen:
      return
    active.append(name)
    for dependency in dependencies[name]:
      if active[0] == target and dependency in by_name and dependency != target:
        raise exceptions.LoadError(
            "cannot reload %r before %r: the new dependency order requires "
            'its importer first; reset the interpreter and import again'
            % (target, dependency))
      visit(dependency)
    active.pop()
    seen.add(name)
    if name in by_name:
      ordered.append(by_name[name])
  visit(target)
  for entry in entries:
    visit(entry.module.__name__)
  return ordered


def _preflight_reload(interp, modules, source, text):
  """Translate all replacement sources without attaching or retiring code."""
  from .compile import _module_source, getImportSpecForExpr
  from .. import cache, toolchain
  from ..toolchain import plans, _findcurry, _frontend
  from ..utility import filesys
  reserved = _findcurry.reserved_module_names()
  for current in modules:
    if current.__name__ in reserved:
      raise exceptions.LoadError(
          "cannot rebuild runtime module %r during reload; "
          'reset the interpreter and import again' % current.__name__)
  prepared = []
  for current in modules:
    imports = getattr(current, '.compile_imports', ())
    origin = source if current is modules[0] else ModuleInfo(current).file
    body = text if current is modules[0] else getattr(current, '.compile_source', None)
    stamp = None
    stmts, currypath = getImportSpecForExpr(interp, imports)
    # File importers always read their original file again, even if a prior
    # reload compiled their replacement through the text route.
    if current is not modules[0] and origin is not None:
      body = None
    if body is None:
      if origin is None:
        raise exceptions.LoadError(
            "cannot rebuild importer %r: its source text is unavailable; "
            'compile it again after the reload' % current.__name__)
      try:
        stamp = os.stat(origin).st_mtime_ns
        body = _source_text(origin)
        if os.stat(origin).st_mtime_ns != stamp:
          raise exceptions.LoadError(
              "cannot reload %r: its source changed while being read; "
              'retry the reload' % current.__name__)
      except OSError as error:
        raise exceptions.LoadError('cannot reload %r on backend %r: %s' %
            (current.__name__, interp.flags['backend'], error)) from None
      from ..typecheck.sigtable import module_root
      currypath.insert(0, module_root(os.path.dirname(os.path.abspath(origin)),
          current.__name__))
    prepared.append(_ReloadSource(current, origin, body, imports, currypath, stmts, stamp))
  with tempfile.TemporaryDirectory(prefix='sprite-reload-') as work:
    for entry in prepared:
      filename = os.path.join(work, entry.module.__name__.replace('.', os.sep) + '.curry')
      os.makedirs(os.path.dirname(filename), exist_ok=True)
      with open(filename, 'w', encoding='utf-8') as stream:
        stream.write(_module_source(entry.body, entry.module.__name__, entry.statements))
    with interp._private_modules():
      for current in modules:
        interp.modules.pop(current.__name__, None)
      with interp._state_lock:
        for name, item in interp.modules.copy().items():
          if name in interp._expression_pending or getattr(item, '.expression', False):
            interp.modules.pop(name)
      plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
      dependencies = {}
      paths, searches, parents = {}, {}, {}
      # Read the complete source graph before translation, so even a cycle
      # is a named preflight refusal. Loaded unaffected modules contribute
      # their captured imports; only new modules read their current sources.
      def discover(name, path, parent):
        if name in dependencies:
          return
        loaded = interp.modules.get(name)
        if loaded is not None and not isinstance(loaded, CurryPackage):
          dependencies[name] = tuple(_module_imports(loaded))
        else:
          search = _frontend.searchdirs(
              os.path.join(work, name.replace('.', os.sep) + '.curry'), [work] + path)
          filename = next(filesys.findfiles(search, name.replace('.', os.sep) + '.curry'), None)
          if filename is None:
            raise exceptions.LoadError(
                "cannot certify reload order between %r and %r: no source "
                'is available; reset the interpreter and import again' % (parent, name))
          with open(filename, 'rb') as stream:
            dependencies[name] = cache.SourceInfo(filename, stream.read()).imports
          paths[name] = filename
          searches[name] = path
          parents[name] = parent
        for dependency in dependencies[name]:
          discover(dependency, path, name)
      for entry in prepared:
        discover(entry.module.__name__, entry.path, modules[0].__name__)
      ordered = _reload_order(modules[0].__name__, prepared, dependencies)
      checked_names = set()
      def check(name, path, importer):
        try:
          product = toolchain.makecurry(plan, paths[name], [work] + path, is_sourcefile=True)
          checked = toolchain.loadicurry(product).imports
          dependencies[name] = checked
          checked_names.add(name)
          for dependency in checked:
            discover(dependency, path, name)
        except exceptions.CompileError as error:
          if importer == modules[0].__name__:
            raise
          raise exceptions.CompileError('cannot rebuild importer %r: %s' %
              (importer, error)) from error
      for entry in ordered:
        check(entry.module.__name__, entry.path, entry.module.__name__)
      # Complete the certificate from translations of unloaded prerequisites
      # too: their implicit or generated imports need not be source tokens.
      while pending := paths.keys() - checked_names:
        for name in sorted(pending):
          check(name, searches[name], parents[name])
      return _reload_order(modules[0].__name__, prepared, dependencies)


def _publish_replacements(interp, module, source, text, imports, old, prepared):
  """Use one copied context for retirement through the last publication."""
  registry = interp.modules
  affected = {entry.module.__name__ for entry in prepared}
  # Readers of public metadata do not acquire native_metadata. Retire every
  # public object before publishing any replacement, and keep private fresh
  # objects available to the loader until all public metadata is complete.
  for entry in prepared:
    setattr(entry.module, '.retired', True)
  from ..backends.cxx import llvmjit, tiered
  cxx_tiered = tiered.enabled(interp)
  if cxx_tiered:
    tiered.cancel(interp)
  llvmjit.invalidate(interp._its)
  llvmjit.refresh(interp._its, module.__name__)
  with interp._private_modules():
    initial = interp.modules.copy()
    for entry in prepared:
      current = entry.module
      target = current is module
      scoped = tuple(interp.modules.get(item.__name__, item)
          if hasattr(item, '__name__') else item for item in entry.imports)
      with interp._using_path(entry.path):
        _publish_replacement(interp, current, entry.origin,
            text if target else entry.body, scoped,
            old if target else current.__dict__.copy(), _batch=True)
      if entry.origin is not None and not target:
        setattr(current, '.source_file', entry.origin)
        getHandle(current).source_mtime = entry.stamp
      interp.modules[current.__name__] = getattr(current, '.replacement')
    registry.update((name, value) for name, value in interp.modules.items()
        if name not in affected and initial.get(name) is not value)
  with interp._state_lock:
    retained = []
    pending = [item for name, item in registry.copy().items()
        if name in interp._expression_pending]
    for expression in list(interp._expression_modules) + pending:
      if affected.intersection(_module_imports(expression)):
        setattr(expression, '.retired', True)
        setattr(expression, '.version', object())
        interp.backend.module_unlinked(interp, expression)
        registry.pop(expression.__name__, None)
      elif expression not in pending:
        retained.append(expression)
    interp._expression_modules = retained
    interp._conversion_symbols = None
    # Transfer removes an expression from the registry before retaining it.
    # Capture each survivor and its effective path in this same critical
    # section, then call the native tier only after releasing the state lock.
    rearm = {}
    if cxx_tiered:
      for current in list(registry.values()) + retained:
        if not isinstance(current, CurryPackage):
          rearm[id(current)] = (current, tuple(getattr(current, '.compile_path',
              interp._expression_pending.get(current.__name__, interp.path))))
  for entry in prepared:
    current = entry.module
    registry[current.__name__] = current
    parent, _, local = current.__name__.rpartition('.')
    if parent:
      setattr(registry[parent], local, current)
  for entry in prepared:
    entry.module.__dict__.pop('.retired', None)
  for current, path in rearm.values():
    tiered.module_loaded(interp, current, path)


def _check_reload_owner(interp, module):
  if getattr(getHandle(module).obj, '.interp') is not interp:
    raise exceptions.StaleError('module %s belongs to another interpreter' % module.__name__)


def _replace_module(interp, module, source, text, imports, *, _reset_done=None,
                    _prepared=None):
  check_module(module)
  _check_reload_owner(interp, module)
  snapshot, prepared = _prepared
  if _reload_snapshot(interp) != snapshot:
    return None # A publication during preflight needs a new check.
  name = module.__name__
  old = module.__dict__.copy()
  # Drop replacement-scoped bindings even if a helper's exit is interrupted.
  # The caller's context remains selected for recovery and final clearing.
  replacement_context = contextvars.copy_context()
  try:
    replacement_context.run(
        _publish_replacements, interp, module, source, text, imports, old, prepared)
  except BaseException:
    # Retirement cannot be undone: a replacement may have reused its tables.
    # Reset before releasing this hold, including failures within unlink.
    _reset_session(interp, {}, _completed=_reset_done)
    raise
  # Readers can find the old interface after unlink's clear and before
  # replacement. Retire those entries and any instance scans using them.
  interp.sigtable.clear()
  return module


def _publish_replacement(interp, module, source, text, imports, old, *, _batch=False):
  """Retire and publish in a context that cannot leak temporary bindings."""
  name = module.__name__
  getHandle(module).unlink(interp, keep_package=True)
  interp.sigtable.clear()
  # Only the final module is published, after its wrappers/classes refer
  # to the original Python module object (reload preserves its identity).
  registry = interp.modules
  with interp._private_modules():
    fresh = import_(interp, source) if text is None else compile(interp, text, name=name, imports=imports)
    dependencies = {key: value for key, value in interp.modules.items()
        if key != name and registry.get(key) is not value}
  registry.update(dependencies)
  metadata = getattr(fresh, '.info')
  metadata._module = module
  for symbol in metadata._symbols.values():
    symbol.module = module
  for datatype in metadata._types.values():
    datatype.module = module
  for symbol in getattr(fresh, '.symbols').values():
    symbol._module = weakref.ref(module)
  replacement = fresh.__dict__.copy()
  replacement['.replacement'] = fresh # keep materializers' owner alive
  # Never clear the module's mandatory metadata slots: concurrent checks
  # see an old/new complete view or a retired module, never absent fields.
  # Readers certify field pairs by .retired, so its marker must span every store.
  module.__dict__.update(replacement)
  for key in old.keys() - replacement.keys():
    if key != '.retired':
      module.__dict__.pop(key, None)
  if not _batch:
    module.__dict__.pop('.retired', None)
  interp.modules[name] = module
  parent, _, local = name.rpartition('.')
  if parent:
    setattr(interp.modules[parent], local, module)


def save(interp, module, path, *, main=None, program_arguments=False):
  check_module(module)
  path = os.fspath(path)
  backend = interp.flags['backend']
  wait(interp)
  goal = main
  if isinstance(main, Term):
    check_live(main)
    goal = main.symbol.name
  scheme = None
  if main is not None:
    from .loadsave import goal_scheme_text
    scheme = goal_scheme_text(interp, getHandle(module).getsymbol(goal))
  try:
    with tempfile.TemporaryDirectory(prefix='sprite-save-') as work:
      directory = os.path.join(work, '.curry', config.intermediate_subdir())
      os.makedirs(directory)
      from ..backends.cxx import toolchain
      objects = {}
      class SavedCpp2So(toolchain.Cpp2So):
        def _sofilename(self, name, currypath=None):
          if name in objects:
            return objects[name]
          return super()._sofilename(name, currypath)

      def compile_module(current):
        cpp = os.path.join(directory, current.__name__ + '.cpp')
        interp._save(current, cpp, module_main=False, interfaces=True)
        product = SavedCpp2So(interp)(cpp, interp.path)
        from .loadsave import record_saved_imports
        record_saved_imports(interp, current, product)
        objects[current.__name__] = product
        return product

      if main is None:
        product = compile_module(module)
        shutil.copyfile(product, path)
        shutil.copyfile(product + '.imports', path + '.imports')
      else:
        # Keep imports before their users: the dynamic linker needs their
        # SONAMEs mapped before it opens an object that refers to them.
        products = []
        visited = set()
        def collect(current):
          name = current.__name__
          if name in visited:
            return
          visited.add(name)
          from ..toolchain._findcurry import _installed_library_file
          source = getHandle(current).icurry.filename
          for dependency in getHandle(current).icurry.imports:
            collect(interp._import_(dependency))
          if name != module.__name__ and source and _installed_library_file(source):
            step = SavedCpp2So(interp)
            product = step._object_on_disk(name, interp.path)
            if product is not None and not step.import_lacks_an_object(product, interp.path):
              return
          product = compile_module(current)
          with open(product, 'rb') as stream:
            data = base64.b64encode(stream.read()).decode('ascii')
          with open(product + '.imports', 'rb') as stream:
            receipt = base64.b64encode(stream.read()).decode('ascii')
          products.append((os.path.basename(product), data, receipt))
        # A library module can itself be the requested main module.
        visited.discard(module.__name__)
        collect(module)
        program = '''#!%s
import base64, os, tempfile
import curry
from curry.interpreter.session import _load_saved
curry.reset(backend=%r)
with tempfile.TemporaryDirectory(prefix='sprite-program-') as work:
  for filename, data, receipt in %r:
    path = os.path.join(work, filename)
    with open(path, 'wb') as stream:
      stream.write(base64.b64decode(data))
    with open(path + '.imports', 'wb') as stream:
      stream.write(base64.b64decode(receipt))
    module = _load_saved(curry._interpreter_, path)
  from curry.__main__ import moduleMain
  moduleMain(__file__, module.__name__, goal=%r, goalscheme=%r, program_arguments=%r)
''' % (sys.executable, backend, products, goal, scheme, program_arguments)
        if sys.platform == 'win32':
          _save_windows_program(interp, path, program, work)
        else:
          with open(path, 'w', encoding='utf-8') as stream:
            stream.write(program)
          os.chmod(path, os.stat(path).st_mode | 0o111)
  except (OSError, exceptions.CurryError) as error:
    raise exceptions.LoadError('cannot save %r on backend %r: %s' % (path, backend, error)) from None


def _save_windows_program(interp, path, program, work):
  # Keep the Python goal/defaulting protocol shared with POSIX. The native
  # launcher owns the temporary directory so mapped DLLs are removed only
  # after the Python child has exited.
  import json
  from ..backends.cxx import toolchain, msvc
  from ..toolchain import _system
  program = program[program.index('import base64'):]
  program = program.replace("with tempfile.TemporaryDirectory(prefix='sprite-program-') as work:",
                            "if True:\n  work = os.path.dirname(__file__)")
  source = os.path.join(work, 'launcher.cpp')
  text = r'''#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <process.h>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>
#include <cerrno>
#include <cstdio>
#include <cstring>
std::wstring quote(wchar_t const * value)
{
  std::wstring result = L"\"";
  size_t slashes = 0;
  for(wchar_t c: std::wstring(value))
  {
    if(c == L'\\') { ++slashes; continue; }
    result.append(c == L'"' ? 2 * slashes + 1 : slashes, L'\\');
    result += c;
    slashes = 0;
  }
  result.append(2 * slashes, L'\\');
  return result + L'"';
}
int wmain(int argc, wchar_t ** argv)
{
  auto pid = GetCurrentProcessId();
  wchar_t temp[MAX_PATH + 1];
  if(!GetTempPathW(MAX_PATH, temp)) return 1;
  auto directory = std::filesystem::path(temp) /
      (L"sprite-program-" + std::to_wstring(pid) + L"-" + std::to_wstring(GetTickCount64()));
  std::error_code error;
  if(!std::filesystem::create_directory(directory, error))
  {
    std::fprintf(stderr, "cannot create temporary directory: %s\n", error.message().c_str());
    return 127;
  }
  auto script = directory / std::filesystem::path(argv[0]).filename();
  { std::ofstream out(script, std::ios::binary); out << SCRIPT; }
  std::vector<std::wstring> quoted{quote(script.c_str())};
  for(int i = 1; i < argc; ++i) quoted.push_back(quote(argv[i]));
  std::filesystem::path python = PYTHON;
  if(!std::filesystem::is_regular_file(python, error)) python = L"python";
  auto executable = quote(python.c_str());
  std::vector<wchar_t const *> args{executable.c_str()};
  for(auto const & argument: quoted) args.push_back(argument.c_str());
  args.push_back(nullptr);
  auto status = python == L"python"
      ? _wspawnvp(_P_WAIT, python.c_str(), args.data())
      : _wspawnv(_P_WAIT, python.c_str(), args.data());
  if(status < 0)
    std::fprintf(stderr, "cannot run %s: %s\n", python.u8string().c_str(), std::strerror(errno));
  std::error_code ignored;
  std::filesystem::remove_all(directory, ignored);
  return status < 0 ? 127 : static_cast<int>(status);
}
'''
  with open(source, 'w', encoding='ascii') as stream:
    replacements = {
        'PYTHON': 'L' + json.dumps(sys.executable, ensure_ascii=True),
        'SCRIPT': json.dumps(program, ensure_ascii=True)
      }
    stream.write(re.sub(r'\b(PYTHON|SCRIPT)\b',
                        lambda match: replacements[match.group()], text))
  step = toolchain.Cpp2So(interp)
  command = list(step._compileCommand(source, path))
  command.remove('/LD')
  command = [arg for arg in command if not arg.startswith('/IMPLIB:')
             and arg != config.installed_path('lib', 'libcurryrt.lib')]
  try:
    _system.pexec(command, env=msvc.environment())
  finally:
    for suffix in ('.obj', '.pdb', '.lib', '.exp'):
      try:
        os.unlink(path + suffix)
      except FileNotFoundError:
        pass


def load(interp, path):
  return _load_object(interp, path)


def _load_saved(interp, path):
  """Load one object from the saving session's collected payload."""
  return _load_object(interp, path, _saved_payload=True)


def _load_object(interp, path, _saved_payload=False):
  path = os.path.abspath(os.fspath(path))
  backend = interp.flags['backend']
  try:
    from ..toolchain import _findcurry
    for module in interp.modules.copy().values():
      loaded = getattr(module, '.load_path', None) or getHandle(module).sofilename
      if loaded is not None and os.path.realpath(loaded) == os.path.realpath(path):
        if not _saved_payload:
          _findcurry.reject_library_shadow(module.__name__, path, interp)
        return module
    from ..backends.cxx.loader import _dynamic_names
    name, _ = _dynamic_names(path)
    if name is None:
      raise ValueError('no Curry module record')
    if not _saved_payload:
      _findcurry.reject_library_shadow(name, path, interp)
    if name in interp.modules and not isinstance(interp.modules[name], CurryPackage):
      module = interp.modules[name]
      loaded = getattr(module, '.load_path', None) or getHandle(module).sofilename
      if loaded is not None and os.path.realpath(loaded) == os.path.realpath(path):
        return module
      raise ValueError('module %r is already loaded from another file' % name)
    # Public saves accept any suffix; the record above established the format.
    # Map the requested file directly, without a temporary DLL to delete while
    # Windows still has it mapped. Internal plan loads keep their suffix check.
    module = interp.backend.load_module(interp, path, fresh=True,
        _saved_payload=_saved_payload)
    setattr(module, '.load_path', path)
    metadata = getHandle(module).icurry.metadata
    if metadata.get('all.fint'):
      directory = tempfile.TemporaryDirectory(prefix='sprite-interfaces-')
      for suffix, key in (('.fint', 'all.fint'), ('.icurry', 'all.interface')):
        with open(os.path.join(directory.name, name + suffix), 'w', encoding='utf-8') as stream:
          stream.write(metadata.get(key, ''))
      setattr(module, '.interfaces', directory)
      setattr(module, '.interface_file', os.path.join(directory.name, name + '.fint'))
    return module
  except Exception as error:
    if isinstance(error, exceptions.StaleError):
      raise
    raise exceptions.LoadError('cannot load %r on backend %r: %s' % (path, backend, error)) from None
