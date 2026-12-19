'''
Implements Interpreter.compile.
'''
from ..utility.locking import Lock as _SpriteLock

from .. import cache, config, exceptions, objects, toolchain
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
  moduleobj, icur = toolchain.str2module(
      interp, source, currypath
    , modulename=modulename
    , keep_temp_files=interp.flags['keep_temp_files']
    , postmortem=interp.flags['postmortem']
    , diagnostic_mapper=lambda report, filename: _module_diagnostic(
        report, string, source, edits, filename)
    )
  return moduleobj

def _module_source(string, modulename, stmts):
  # Record each edit in the coordinates of the source just before that edit.
  edits = []
  header = re.search(r'^\s*module\s+([\w.]+)\b', string, re.M)
  if header:
    if header[1] != modulename:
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


def _module_diagnostic(report, original, source, edits, filename):
  """Map only exact generated-file references and their source excerpts."""
  lines = source.splitlines(keepends=True)
  originals = original.splitlines()
  def position(line, column):
    # Front-end columns count tab stops, not characters. Never clamp a
    # position: inserted text and out-of-bounds coordinates have no inverse.
    line, column = int(line), int(column)
    if not 1 <= line <= len(lines) or column < 1:
      return None
    offset = sum(map(len, lines[:line - 1]))
    visual = 1
    for char in lines[line - 1]:
      if visual >= column or char in '\r\n':
        break
      offset += 1
      visual += 8 - (visual - 1) % 8 if char == '\t' else 1
    if visual != column:
      return None
    for start, removed, inserted in reversed(edits):
      if start <= offset < start + inserted:
        return None
      elif offset >= start + inserted:
        offset += removed - inserted
    if not 0 <= offset <= len(original):
      return None
    prefix = original[:offset]
    number = prefix.count('\n') + 1
    if number > len(originals):
      return None
    return number, len(prefix.rsplit('\n', 1)[-1].expandtabs(8)) + 1

  # Accept either separator spelling of this exact path, never a suffix.
  path = r'[\\/]'.join(re.escape(part) for part in filename.replace('\\', '/').split('/'))
  reference = re.compile(r'(?<![\w./\\])' + path + '(' + cache._SOURCE_POSITION + ')')
  header = re.compile(r'^([^\r\n]*?\.curry)(' + cache._SOURCE_POSITION + r').*\b(?:Error|Warning):')
  def coordinates(location):
    # Recognition belongs to the shared pattern; retain its punctuation and
    # omitted columns when replacing the coordinates below.
    if location.startswith(':'):
      return [point.split(':') for point in location[1:].rstrip(':').split('-')]
    return [location[len(', line '):].split('.')]

  caret = re.compile(r'^(\s*\| )( *)(\^+)(.*)$')
  mapped = []
  own = False
  excerpt = None
  caret_gutter = None
  anchor = None
  for part in report.splitlines(keepends=True):
    ending = part[len(part.rstrip('\r\n')):]
    text = part.rstrip('\r\n')
    # Preview text is literal source, even when it resembles a diagnostic.
    # Use the replay recognizer before headers or reference substitution.
    if match := cache._SOURCE_PREVIEW.match(text):
      if own:
        prefix = match[0]
        number = re.search(r'\d+', prefix)
        excerpt = int(number[0])
        caret_gutter = None
        column = anchor[1] if anchor and anchor[0] == excerpt else 1
        target = position(excerpt, column)
        if target:
          gutter = str(target[0]).rjust(len(number[0]))
          caret_gutter = ' ' * (number.start() + len(gutter)) + prefix[number.end():]
          prefix = prefix[:number.start()] + gutter + prefix[number.end():]
          text = prefix + originals[target[0] - 1].expandtabs(8)
      mapped.append(text + ending)
      continue
    match = header.match(text)
    if match:
      own = match[1].replace('\\', '/') == filename.replace('\\', '/')
      point = coordinates(match[2])[0]
      anchor = (int(point[0]), int(point[1]) if len(point) == 2 else 1) if own else None
      excerpt = None
      caret_gutter = None
    elif own and excerpt is not None and (match := caret.match(text)):
      first = position(excerpt, len(match[2]) + 1)
      last = position(excerpt, len(match[2]) + len(match[3]))
      if caret_gutter is not None and first and last and first[0] == last[0]:
        text = caret_gutter + ' ' * (first[1] - 1) + '^' * (last[1] - first[1] + 1) + match[4]

    added = False
    def replace(match):
      nonlocal added
      numbers = []
      for point in coordinates(match[1]):
        target = position(point[0], point[1] if len(point) == 2 else 1)
        if target is None:
          added = True
          return match[0]
        numbers.extend(target[:len(point)])
      numbers = iter(numbers)
      location = re.sub(r'\d+', lambda _: str(next(numbers)), match[1])
      return match[0][:match.start(1) - match.start()] + location
    text = reference.sub(replace, text)
    if added:
      text += ' (in text added by curry.compile)'
    mapped.append(text + ending)
  return ''.join(mapped)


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
    try:
      interp.modules.pop(module.__name__, None)
    finally:
      interp.sigtable.invalidate_types()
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
