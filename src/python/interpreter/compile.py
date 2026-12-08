'''
Implements Interpreter.compile.
'''
from ..utility.locking import Lock as _SpriteLock

from .. import config, exceptions, objects, toolchain
from ..utility.procfork import work as fork_work
from ..objects import handle
from ..typecheck import goals, sigtable
from ..utility.visitation import dispatch
import itertools, os, re, types, threading

__all__ = ['compile', 'expression_scheme']

COMPILED_NAME = 'compiled_expression'

# Numbers anonymous module and expression compilations. The counter belongs
# to the process, not to the interpreter, so a name never repeats after reset().  The C++
# backend resolves a module's symbols against the same-named module loaded
# first, so a reused name could resolve to stale code.  See
# config.expression_modname.
_module_counter = itertools.count()
_counter_lock = _SpriteLock()

def _next_module():
  with _counter_lock:
    return next(_module_counter)

@fork_work
def compile(interp, string, imports=None, modulename=None):
  """Compile Curry source as a module, optionally naming it and its imports."""
  stmts, currypath = getImportSpecForExpr(interp, [] if imports is None else imports)
  header = re.search(r'^\s*module\s+([\w.]+)\b', string, re.M)
  generated = modulename is None and header is None
  if modulename is None:
    modulename = header.group(1) if header else config.interactive_modname() + str(_next_module())
  if generated:
    while modulename in interp.modules:
      modulename = config.interactive_modname() + str(_next_module())
  if modulename in interp.modules:
    raise exceptions.ModuleExistsError(
        "module %r is loaded; call curry.reset() and compile again, or omit name= and the module header for a fresh module"
        % modulename)
  source, edits = _module_source(string, modulename, stmts)
  try:
    moduleobj, icur = toolchain.str2module(
        interp, source, currypath
      , modulename=modulename
      , keep_temp_files=interp.flags['keep_temp_files']
      , postmortem=interp.flags['postmortem']
      )
  except exceptions.CompileError as error:
    mapped = _module_error(error, string, source, edits, modulename)
    if mapped is error:
      raise
    raise mapped from None
  return moduleobj

def _module_source(string, modulename, stmts):
  # Record each edit in the coordinates of the source just before that edit.
  edits = []
  header = re.search(r'^\s*module\s+([\w.]+)\b', string, re.M)
  if header:
    edits.append((header.start(1), len(header[1]), len(modulename)))
    string = string[:header.start(1)] + modulename + string[header.end(1):]
    start = header.start(1) + len(modulename)
    where = re.search(r'\bwhere\b', string[start:])
    if where is None:
      return string, edits
    end = where.end() + start
    inserted = '\n' + '\n'.join(stmts)
    edits.append((end, 0, len(inserted)))
    return string[:end] + inserted + string[end:], edits
  if '.' in modulename:
    stmts = ['module %s where' % modulename] + list(stmts)
  inserted = '\n'.join(stmts) + '\n'
  return inserted + string, [(0, 0, len(inserted))]


def _module_error(error, original, source, edits, modulename):
  """Map this module's diagnostic positions, leaving its wording intact."""
  lines = source.splitlines(keepends=True)
  def position(line, column):
    # Front-end columns count tab stops, not characters.
    line = min(int(line), len(lines) + 1)
    offset = sum(map(len, lines[:line - 1]))
    visual = 1
    for char in lines[line - 1] if line <= len(lines) else '':
      if visual >= int(column) or char in '\r\n':
        break
      offset += 1
      visual += 8 - (visual - 1) % 8 if char == '\t' else 1
    for start, removed, inserted in reversed(edits):
      if offset >= start:
        offset = (offset - inserted + removed if offset >= start + inserted
            else start + min(offset - start, removed))
    prefix = original[:offset]
    return prefix.count('\n') + 1, len(prefix.rsplit('\n', 1)[-1].expandtabs(8)) + 1

  header = re.compile(r'^([^\r\n]*?\.curry):(\d+):(\d+)(?:-(\d+):(\d+))?(.*\b(?:Error|Warning):.*)$')
  gutter = re.compile(r'^(\s*)(\d+)( \|.*)$')
  filename = modulename.replace('.', '/') + '.curry'
  mapped = []
  own = False
  for part in error.report.splitlines(keepends=True):
    match = header.match(part.rstrip('\r\n'))
    if match:
      path = match[1].replace('\\', '/')
      own = path == filename or path.endswith('/' + filename)
      if own:
        location = '%d:%d' % position(match[2], match[3])
        if match[4]:
          location += '-%d:%d' % position(match[4], match[5])
        part = part[:match.start(2)] + location + part[match.end(5) if match[4] else match.end(3):]
    elif own and (match := gutter.match(part.rstrip('\r\n'))):
      number, _ = position(match[2], 1)
      part = part[:match.start(2)] + str(number) + part[match.end(2):]
    mapped.append(part)
  report = ''.join(mapped)
  if report == error.report:
    return error
  result = exceptions.CompileError(report)
  # Retain the raw report and subprocess details for diagnostic tools.
  result.__dict__.update((name, value) for name, value in vars(error).items()
      if name not in ('line', 'column', '__notes__'))
  return result


@fork_work
def compile_expression(
    interp, string, stmts, currypath, exprtype=None, lift_freevars=True
  ):
  '''
  Compiles a Curry expression into a module of its own, as the binding
  ``compiled_expression = <string>``.  With ``lift_freevars``, the variables
  of a trailing ``where x, y free`` become parameters of the binding, as
  the REPL of PAKCS does; with ``exprtype`` the text is compiled as written
  under the signature. Returns the symbol of the binding, the names of the
  lifted variables, and the module.
  '''
  freevars = []
  if lift_freevars and not exprtype:
    string, freevars = goals.split_where_free(string)
  stmts = list(stmts)
  if exprtype:
    stmts += ['%s :: %s' % (COMPILED_NAME, exprtype)]
  stmts += ['%s%s = %s' % (COMPILED_NAME, ''.join(' ' + v for v in freevars), string)]
  curry_code = '\n'.join(stmts)
  name = config.expression_modname(_next_module())
  with interp._state_lock:
    interp._expression_pending[name] = tuple(currypath)
  try:
    moduleobj, icur = toolchain.str2module(
        interp, curry_code, currypath
      , modulename=name
      , keep_temp_files=interp.flags['keep_temp_files']
      , postmortem=interp.flags['postmortem']
      )
    # Keep the expression's native code alive after it leaves the registry.
    # Transfer and reset share the state lock. No native gate
    # is acquired under that lock: import receipt capture can await transfer.
    _retain_expression(interp, moduleobj, currypath)
    return getattr(moduleobj, '.symbols')[COMPILED_NAME], freevars, moduleobj
  finally:
    with interp._state_lock:
      interp._expression_pending.pop(name, None)


def _retain_expression(interp, module, currypath):
  from ..objects.terms import check_module
  with interp._state_lock:
    # A private registry snapshot may outlive the pending-name entry.
    setattr(module, '.expression', True)
    check_module(module)
    interp.modules.pop(module.__name__, None)
    setattr(module, '.compile_path', tuple(currypath))
    interp._expression_modules.append(module)
    interp._conversion_symbols = None


def expression_scheme(interp, string, imports=None):
  '''
  The type scheme of a Curry expression, as the front end infers it for the
  binding ``compiled_expression = <string>``, before any defaulting; what
  ``:type`` prints in the REPL.  A trailing ``where x free`` stays a local
  declaration, as in the ``:type`` of PAKCS.
  '''
  stmts, currypath = getImportSpecForExpr(
      interp, [] if imports is None else imports
    )
  func, _, _ = compile_expression(
      interp, string, stmts, currypath, lift_freevars=False
    )
  return interp.sigtable.lookup(func, required=True)

def getImportSpecForExpr(interp, modules):
  '''
  Generates the import statements and the CURRYPATH to use when compiling a
  standalone Curry expression.

  Args:
    interp:
        The interpreter.
    modules:
        The list of modules to import.  Each one may be a string or a Curry
        module object.  Instead of a list, a module object may be passed.

  Returns:
    A pair consisting of a list of Curry import statements and the updated
    search path.
  '''
  stmts = []
  currypath = list(interp.path)
  if isinstance(modules, objects.CurryModule):
    modules = [modules]
  for module in modules:
    _updateImports(interp, module, stmts, currypath)
  return stmts, currypath

@dispatch.on('module')
def _updateImports(interp, module, stmts, currypath):
  assert False

@_updateImports.when(str)
def _updateImports(interp, modulename, stmts, currypath):
  try:
    module = interp.modules[modulename]
  except KeyError:
    module = interp._import_(modulename)
  return _updateImports(interp, module, stmts, currypath)

@_updateImports.when(types.ModuleType)
def _updateImports(interp, module, stmts, currypath):
  if isinstance(module, objects.CurryModule):
    from ..objects.terms import check_module
    check_module(module)
  if module.__name__ != '_System':
    stmts.append('import ' + module.__name__)
    # If this is a dynamic module, add its directory to the search path.
    h = handle.Handle(module)
    tmpd = h.icurry.metadata.get('all.tmpd', None)
    if not h.is_package and h.icurry.filename:
      # A module loaded from a file outside the search path, e.g., by the
      # :load command of the REPL: the front end must find its source.
      root = sigtable.module_root(
          os.path.dirname(os.path.abspath(h.icurry.filename)), h.fullname
        )
      if root not in currypath:
        currypath.insert(0, root)

    if tmpd is not None:
      # The front end sees the code the loaded scope belongs to.
      currypath.insert(0, tmpd)
