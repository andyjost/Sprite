from ..refusals import missing_external_message
from ...exceptions import CompileError, CurryTypeError
from ..generic import compiler, renderer
from ... import common, icurry
from . import curryrtbindings as curryrt
from . import passthrough
from ...utility import formatDocstring, strings, visitation
from ...utility.showflags import showflags
import collections.abc
import math, os

__all__ = ['compile', 'write_module', 'FORMAT_VERSION']

# The format of the generated C++.  vEmitHeader writes it into every file as
# "// FORMAT: N".  The toolchain refuses a cached file with another stamp, or
# none (Cpp2So.is_stale): such a file was written for another runtime, and the
# runtime would read its static data with the wrong layout.  A file without a
# stamp is format 1.  Raise the number when the generated code, or a layout it
# depends on, changes.  Format 3: the optimizer replaces calls of alias
# functions (interpreter.optimize.inline_aliases), so a cached file of format
# 2 is correct but slower.  Format 4: the bill of materials is plain data
# (curryrt/bom.hpp; vEmitMetadata and vEmitModuleDefinition).  A file of format 3
# defines a ModuleBOM object, which the loader no longer reads.  Format 5: a
# step writes its result into the redex when it fits (Node::rewrite,
# vEmit_compileS_IReturn); a file of format 4 forwards every result, which is
# correct but slower.  Format 6: a literal outside the tables of the runtime
# is a node of the module, made once at load (literal_node,
# internLiteralNode); a file of format 5 allocates such a literal on every
# execution, which is correct but slower.  Format 7: an argument that a step
# only passes on is a plain Node * (passthrough.py, vEmit_compileS_IVarDecl);
# a file of format 6 builds a Variable for it, which is correct but slower.
# Format 8: a partial application without arguments is a node of the module,
# made once at load (partial_node, internPartialNode); a file of format 7
# allocates one on every execution, which is correct but slower.  Format 11:
# the optimizer collapses an apply chain on a known head into the call it
# builds (interpreter.optimize.saturate_applies), a chain through Prelude.$
# included, and records the unfolding of a nullary function in its metadata;
# a file of format 8 is correct but slower, and it tells the modules that
# import it no unfoldings.  Formats 9 and 10 were earlier forms of the same
# pass in the working tree, never committed.  Format 12: the optimizer
# inlines calls of small non-recursive functions and calls of a single-case
# function on a known constructor (interpreter.optimize.inline_calls), and
# records the body of such a function in its metadata; a file of format 11
# is correct but slower, and it tells the modules that import it no bodies.
# Format 13: an object names no path.  The header carries the full name of
# the module ("// MODULE: N"), from which the compile step forms the SONAME
# of the object (toolchain.soname); the object names the objects of its
# imports by their SONAMEs, and the loader imports those modules before it
# opens the object (loader.load_module).  The record names a source outside
# the installation relative to the directory of the object, "../../N.curry"
# (_source_file_name), as it names a source under the installation relative
# to it since format 12.  A file of format 12 names the objects of its
# imports and its source by absolute path, so it serves one tree.
# Format 14 (2026-10-19): generated code includes curryrt/curryrt.hpp and
# uses namespace curryrt, and its objects link against libcurryrt.so.
# Format 15 (2026-10-24): the code reads every info table and data type
# through a slot of the module, a static pointer the loader fills at the
# load (the binding in curryrt/dynload.hpp; issue #163), and the nodes of
# the literals are made by the initializer _sprite_init_, which the loader
# calls once it bound the slots; the bill of materials has layout version 2
# (curryrt/bom.hpp), with the slots.  A file of format 14 names the tables
# by dynamic symbol and defines no slot: the loader refuses its record, and
# the runtime has no other way (the shim of before is gone) to bind such an
# object to the tables of an interpreted module.
# Format 16: Int cases guard the inline representation and big constants
# are constructed from decimal digits at module load.
# Format 17: calls inside a non-strict pattern retain their boundaries for
# non-linear matching; an older object may have inlined those calls away.
# Format 18: export the module record, initializer and tables for PE DLLs.
# Format 19: registry receipts and named not-implemented descriptors.
# Format 20: info table flags use 16 bits for independent builtin and opaque bits.
# Format 24: closed dictionary specialization and recovered literal switches.
# Format 26: literal probes retain the original equality graph for nonliterals.
# Formats 21-23 were intermediate versions of these passes, never published.
# Format 27: data type flags use 16 bits and mark class dictionaries (the
# dictionary flag of the runtime, numbered above every intermediate format).
# Format 28: only external declarations select registered primitives, with
# the library's named wrapper exceptions; the native record version is 3
# (the primitives branch used 21 to 25 for these steps, never published).
# Format 29: verified private library copies keep native wrapper semantics.
# Master also used 29 for local ELF binding, preventing another generation's
# table constructors from overwriting an earlier object's exported data.
# Format 30: installed-origin provenance and explicit stage authorization.
# Format 31: effective wrapper authorization in translation input receipts.
# Format 32: monadic flags exclude effects hidden by unsafePerformIO (#241).
# Format 33: named diagnostics for externals refused by design.
# Format 34: refusal diagnostics link to the compatibility page.
# Format 35: keep free declarations in their original functions (#275).
# Format 36: optional native Socket types require an external declaration.
# NUL-containing literals lower to ordinary character lists. Invalidate
# generated objects and images whose packed literals would truncate them.
# Format 37: non-finite float literals use numeric_limits in C++ expressions.
# Format 38: deep node expressions use flat temporaries, including on clang.
FORMAT_VERSION = 38

# The runtime headers every generated file includes, as vEmitHeader writes
# them: one directive per name.  The toolchain digests the include closure
# of these headers into the ABI stamp of an object (toolchain.runtime_headers
# and runtime_digest): a header the closure does not reach belongs to the
# runtime library alone, and an edit to it compiles no module again.
RUNTIME_INCLUDES = ('curryrt/curryrt.hpp',)

def compile(interp, imodule):
  compileM = CxxCompiler(interp, imodule)
  return compileM.compile()

def _slot(h_table):
  '''
  The slot of an info table or a data type: the symbol of the static pointer
  through which the code reads the table, which the loader fills at the
  load (the binding in curryrt/dynload.hpp; vEmitInfotabLink and
  vEmitDataTypeLink define it).  The slot of CyI... is CyX..., the slot of
  CyD... is CyY....
  '''
  kind = {'I': compiler.INFO_SLOT, 'D': compiler.TYPE_SLOT}[h_table[2]]
  return 'Cy' + compiler.KIND_CODE[kind] + h_table[3:]

# The pinned nullary constructors, by info table, and the function of the
# runtime that returns the static node of each.  Node::create returns that
# node for one of these, and a step forwards the redex to it.  A heap copy of
# a pinned node would never be marked by the collector, so the generator
# never writes one into a redex (see Node::rewrite in curryrt/graph/node.hxx).
PINNED = {
    'CyI7Prelude4_K_k' : 'nil()'
  , 'CyI7Prelude4_Y_y' : 'unit()'
  , 'CyI7Prelude4True' : 'true_()'
  , 'CyI7Prelude5False': 'false_()'
  , 'CyI7Prelude4Fail' : 'fail()'
  }
PINNED_INFOS = frozenset(PINNED)

class _CompileBlock:
  """A case emitter's request for a completed child block."""
  __slots__ = ('block',)

  def __init__(self, block):
    self.block = block


class _InlineLines:
  """A sequence spliced without braces, retained without copying its lines."""
  __slots__ = ('lines',)

  def __init__(self, lines):
    self.lines = lines


class _BlockLines(list):
  """A normal brace block when iterated, with inline tails spliced lazily."""
  def __iter__(self):
    pending = [list.__iter__(self)]
    while pending:
      try:
        line = next(pending[-1])
      except StopIteration:
        pending.pop()
      else:
        if isinstance(line, _InlineLines):
          pending.append(list.__iter__(line.lines))
        else:
          yield line


class _CxxSourceRenderer(renderer.CxxSourceRenderer):
  def format(self, arg, level=-1):
    # Iterator frames keep traversal state proportional to nesting, even
    # for wide blocks. Indentation still costs its actual emitted bytes.
    pending = [(iter((arg,)), level, False)]
    while pending:
      items, level, close = pending[-1]
      try:
        item = next(items)
      except StopIteration:
        pending.pop()
        if close:
          yield ' ' * (self.INDENT * (level - 1)) + self.BLOCK_CLOSE
      else:
        if isinstance(item, str):
          yield ' ' * (self.INDENT * level) + item
        elif isinstance(item, tuple):
          width = self.HCOL - self.INDENT * level
          fmt = '%%-%ss %s %%s' % (width, self.COMMENT_STR)
          yield ' ' * (self.INDENT * level) + (fmt % item)
        else:
          assert isinstance(item, collections.abc.Iterable)
          if level >= 0:
            yield ' ' * (self.INDENT * level) + self.BLOCK_OPEN
          pending.append((iter(item), level + 1, level >= 0))


_CXX_RENDERER = _CxxSourceRenderer()

class _Expression:
  '''C++ fragments whose children are joined only at the expression boundary.'''
  __slots__ = ('parts', 'depth')

  def __init__(self, parts):
    self.parts = parts
    self.depth = 1 + max((p.depth for p in parts if isinstance(p, _Expression)),
                         default=0)

  def __iter__(self):
    # The root may be an argument list for rewrite/forward_to, not a node.
    # Only its children are always primary expressions. Keep ordinary calls
    # inline, and put each deep argument in its own expression scope.
    if self.depth > 16:
      for part in self.parts:
        if isinstance(part, _Expression):
          yield from part._flat_node()
        else:
          yield part
      return
    # Visit occurrences in output order, without copying descendant text or
    # using Python recursion. Sharing still spells each occurrence in C++.
    pending = [self]
    while pending:
      part = pending.pop()
      if isinstance(part, _Expression):
        pending.extend(reversed(part.parts))
      else:
        yield part

  def _flat_node(self):
    # Postorder over call occurrences. Each frame holds only the immediate
    # arguments (child results are temporary names). Sharing in ICurry is
    # explicit via variables; equal call occurrences must allocate separately.
    yield '([&]() {\n'
    stack = [(iter(self.parts), [])]
    index = 0
    while stack:
      parts, args = stack[-1]
      for part in parts:
        if isinstance(part, _Expression):
          stack.append((iter(part.parts), []))
          break
        args.append(part)
      else:
        stack.pop()
        if stack:
          name = 'node%d' % index
          index += 1
          stack[-1][1].append(name)
          yield 'Node * %s = ' % name
        else:
          yield 'return '
        yield from args
        yield ';\n'
    yield '}())'

  def __str__(self):
    return ''.join(self)


def _call_expression(h_info, args, create=None):
  parts = [create + '('] if create else []
  parts.append(_slot(h_info))
  for arg in args:
    parts.extend((', ', arg))
  if create:
    parts.append(')')
  return _Expression(parts)

# The size of the block of a node, in bytes, as the generated info tables
# spell it: sizeof(Head) + sizeof(Arg[max(1, arity)]), one word each.  The
# generator compares the block of a result with the block of the redex, so
# that a result that fits is written into the redex (vEmit_compileS_IReturn).
# InfoTable asserts that every block is at least this large.
WORD = 8

def alloc_size(arity):
  return WORD * (1 + max(1, arity))

class CxxCompiler(compiler.CompilerBase):
  CODE_TYPE = 'C++'
  EXCLUDED_METADATA = set(['cxx.material', 'cxx.shlib'])

  def __init__(self, interp, iroot):
    super(CxxCompiler, self).__init__(interp, iroot)
    self.cxxmodule = curryrt.Module.find_or_create(interp._its, iroot.modulename) \
        if isinstance(iroot, icurry.IModule) \
        else None
    # The size of the block of the redex of the step under compilation, and
    # the variables of the step that are plain pointers.  See
    # vEmitStepfuncHeader.
    self.redex_alloc_size = None
    self.plain_vars = frozenset()
    self.free_vars = frozenset()
    # The slots of the info tables and data types the module names, by the
    # symbol of the table: the module and the name of the symbol, for the
    # record (vEmitInfotabLink, vEmitDataTypeLink, vEmitModuleDefinition).
    self.slots = {}
    self.type_slots = {}
    # The body of the initializer of the module, _sprite_init_, which the
    # loader calls once it bound the slots: the nodes of the literals and of
    # the partial applications without arguments (internLiteralNode,
    # internPartialNode).
    self.init_body = []
    self.target_object['.init'].extend(
        ['SPRITE_MODULE_EXPORT void _sprite_init_()', self.init_body]
      )

  def vIsBuiltin(self, iobj):
    if self.cxxmodule is not None:
      if isinstance(iobj, icurry.IFunction):
        if iobj.modulename != self.iroot.modulename:
          return False
        # References can carry a loaded module's summary body. Classify all
        # references to our functions from the declarations we are compiling.
        declaration = self.iroot.functions.get(iobj.name, iobj)
        from .materialize import function_primitive
        return function_primitive(self.cxxmodule, declaration, self.iroot) is not None
      if isinstance(iobj, icurry.IConstructor):
        if iobj.modulename == 'Network.Socket':
          from .materialize import type_primitive
          datatype = self.iroot.types.get('Socket')
          if datatype is None or type_primitive(self.cxxmodule, datatype) is None:
            return False
        return self.cxxmodule.get_builtin_symbol(iobj.name) is not None
      elif isinstance(iobj, icurry.IDataType):
        from .materialize import type_primitive
        return type_primitive(self.cxxmodule, iobj) is not None
      else:
        assert False
    return False

  def vIsSynthesized(self, ifun):
    return False

  def vBackendFunctionKey(self, ifun):
    assert False

  def vEmitHeader(self):
    # The compile step reads the three lines: the imports it links against,
    # the format it accepts, and the module name of the SONAME (Cpp2So).
    yield '// IMPORTS: ' + ' '.join(str(mod) for mod in self.iroot.imports)
    yield '// FORMAT: %d' % FORMAT_VERSION
    yield '// MODULE: ' + self.iroot.fullname
    from .toolchain import input_record
    import json
    yield '// INPUT: ' + json.dumps(input_record(
        self.interp, self.iroot.filename), sort_keys=True)
    from ...toolchain import _interfaces, _findcurry
    with _findcurry.resolving(self.interp):
      interfaces = _interfaces.object_snapshot(self.iroot.imports,
          _interfaces.search_path(self.iroot.filename or '.', self.interp.path))
    yield '// INTERFACES: ' + _interfaces.encode(interfaces)
    for name in RUNTIME_INCLUDES:
      yield '#include "%s"' % name
    yield ''
    yield '#if defined(_WIN32)'
    yield '#define SPRITE_MODULE_EXPORT __declspec(dllexport)'
    yield '#elif defined(__ELF__)'
    yield '#define SPRITE_MODULE_EXPORT __attribute__((visibility("protected")))'
    yield '#else'
    yield '#define SPRITE_MODULE_EXPORT'
    yield '#endif'
    yield 'using namespace curryrt;'
    yield ''
    yield 'extern "C" {'

  def vEmitFooter(self):
    yield '} // extern "C"'

  def vEmitImported(self, modulename):
    return []

  def vEmitStepfuncLink(self, ifun, h_stepfunc):
    yield 'SPRITE_MODULE_EXPORT tag_type %s(RuntimeState *, Configuration *);' % h_stepfunc

  def table_attribute(self, iobj):
    # Windows requires dllexport on the first declaration. Runtime tables
    # retain their import attribute; other modules are bound through slots.
    if self.vIsBuiltin(iobj):
      return 'CURRYRT_DATA '
    # An unresolved IExternal in this module has a generated error step.
    # Only symbols owned by another module lack our export attribute.
    return '' if self.isExternal(iobj) else 'SPRITE_MODULE_EXPORT '

  def vEmitInfotabLink(self, isym, h_info):
    # The declaration of the table, which the constructor tables and the
    # record of the module name before its definition, and the slot through
    # which the code reads it (the binding in curryrt/dynload.hpp).  A
    # table of another module, or of the runtime, is declared and never
    # defined: no code names it, and the record lists its slot for the
    # loader (vEmitModuleDefinition).
    self.slots[h_info] = isym.modulename, isym.name
    imported = self.table_attribute(isym)
    yield 'extern %sInfoTable const %s;' % (imported, h_info)
    yield 'static InfoTable const * %s = nullptr;' % _slot(h_info)

  def vEmitDataTypeLink(self, itype, h_datatype):
    self.type_slots[h_datatype] = itype.modulename, itype.name
    imported = self.table_attribute(itype)
    yield 'extern %sDataType const %s;' % (imported, h_datatype)
    yield 'static DataType const * %s = nullptr;' % _slot(h_datatype)

  def vEmitStepfuncHeader(self, ifun, h_stepfunc):
    # The redex of this step is a node of the function's own info table,
    # whose block vEmitFunctionInfotab sizes by the arity.
    self.redex_alloc_size = alloc_size(ifun.arity)
    self.plain_vars = passthrough.plain_variables(ifun)
    self.free_vars = passthrough.free_variables(ifun)
    yield '/****** %s ******/' % ifun.fullname
    yield 'tag_type %s(RuntimeState * rts, Configuration * C)' % h_stepfunc

  def vEmitStepfuncEntry(self):
    yield 'Cursor _0 = C->cursor();'

  def vEmitSynthesizedStepfunc(self, ibuiltin, h_stepfunc):
    assert False

  def vEmitFunctionInfotab(self, ifun, h_info, h_stepfunc):
    flags = ifun.metadata.get('all.flags', 0) | common.F_STATIC_OBJECT
    yield 'SPRITE_MODULE_EXPORT InfoTable const %s{'                 % h_info
    yield '    /*tag*/        T_FUNC'
    yield '  , /*arity*/      %s'               % ifun.arity
    yield '  , /*alloc_size*/ sizeof(Head) + sizeof(Arg[%s])' % max(1, ifun.arity)
    yield '  , /*flags*/      %s'                   % showflags(flags)
    yield '  , /*name*/       %s'               % _dquote(ifun.name)
    yield '  , /*format*/     "%s"'             % ('p' * ifun.arity)
    yield '  , /*step*/       %s'               % h_stepfunc
    yield '  , /*type*/       nullptr'
    yield '  };'
    yield ''

  def vEmitConstructorInfotab(self, ictor, h_info, h_datatype):
    flags = ictor.metadata.get('all.flags', 0) | common.F_STATIC_OBJECT
    yield 'SPRITE_MODULE_EXPORT InfoTable const %s{'                     % h_info
    yield '    /*tag*/        T_CTOR + %r'          % ictor.index
    yield '  , /*arity*/      %s'                   % ictor.arity
    yield '  , /*alloc_size*/ sizeof(Head) + sizeof(Arg[%s])' % max(1, ictor.arity)
    yield '  , /*flags*/      %s'                   % showflags(flags)
    yield '  , /*name*/       %s'                   % _dquote(ictor.name)
    yield '  , /*format*/     "%s"'                 % ('p' * ictor.arity)
    yield '  , /*step*/       nullptr'
    yield '  , /*type*/       &%s'                  % h_datatype
    yield '  };'
    yield ''

  def vEmitDataType(self, itype, h_datatype, ctor_handles):
    h_ctortable = self.next_private_symbolname(compiler.CONSTRUCTOR_TABLE)
    self.symtab.insert(
        h_ctortable, compiler.CONSTRUCTOR_TABLE
      , 'constructor table for %r' % itype.fullname
      )
    yield 'static InfoTable const * %s[] = { %s };' % (
        h_ctortable, ', '.join('&%s' % h for h in ctor_handles) or 'nullptr'
      )
    self.symtab.make_defined(h_ctortable)
    flags = 'F_STATIC_OBJECT | F_DICTIONARY' if itype.name.startswith('_Dict#') else 'F_STATIC_OBJECT'
    yield 'SPRITE_MODULE_EXPORT DataType const %s { %s, %r, %r, %s, %s };' % (
        h_datatype, h_ctortable, len(itype.constructors), 't'
      , flags, _dquote(itype.name)
      )
    yield ''

  def vEmitStringLiteral(self, string, h_string):
    yield 'static char const * %s = %s;' % (h_string, _dquote(string))

  def vEmitValueSetLiteral(self, values, h_valueset, h_valueset_data):
    if values and isinstance(values[0], int) and any(
        not INT_MIN <= v <= INT_MAX for v in values):
      yield 'static Arg %s[%d];' % (h_valueset_data, len(values))
      for i, value in enumerate(values):
        literal = self.compileE(icurry.IInt(value), primary=True)
        self.init_body.append('%s[%d] = Arg(%s);' % (h_valueset_data, i, literal))
      yield "static ValueSet const %s{%s, %d, 'p'};" % (
          h_valueset, h_valueset_data, len(values))
      return
    if len(values) == 0 or isinstance(values[0], int):
      dt_code = 'i'
    elif isinstance(values[0], float):
      dt_code = 'f'
    elif isinstance(values[0], str):
      dt_code = 'c'
    # The runtime reads the values through an Arg pointer, so each element
    # has the size of an Arg.  A char value is a char32_t literal.
    yield 'static Arg const %s[] = {%s};' % (
        h_valueset_data, ', '.join(_cxxshow(v, use_char=True) for v in values)
      )
    yield 'static ValueSet const %s{(Arg *) %s, %r, %r};' % (
        h_valueset, h_valueset_data, len(values), dt_code
      )

  def vEmitMetadata(self, md, h_md):
    # A metadata object as plain data (curryrt/bom.hpp): an array of entries, in
    # key order, and the record that names it.  The entries of an empty
    # object are a null pointer.
    if not md:
      yield 'static bom::Metadata const %s = {nullptr, 0};' % h_md
      return
    h_entries = self.next_private_symbolname(compiler.MODULE_DATA, 'md')
    self.symtab.insert(h_entries, compiler.MODULE_DATA, '<metadata entries>')
    yield 'static bom::Entry const %s[] = {%s};' % (
        h_entries, ', '.join(_bom_entry(key, md[key]) for key in sorted(md))
      )
    self.symtab.make_defined(h_entries)
    yield 'static bom::Metadata const %s = {%s, %d};' % (
        h_md, h_entries, len(md)
      )

  def vEmitModuleDefinition(self, imodule, h_module):
    # The module record _bom_ and its tables, as plain data (curryrt/bom.hpp).
    # The loader finds the record by its name, checks its version, and
    # decodes it.  A table comes before the table that points to it.
    cxx = renderer.PY_RENDERER
    lines = []

    def table(ctype, suffix, descr, rows):
      '''
      Appends a static array of ``ctype`` that holds ``rows``.  Returns the
      name of the array and its length; an empty table is null.
      '''
      rows = list(rows)
      if not rows:
        return 'nullptr', 0
      h_table = self.next_private_symbolname(compiler.MODULE_DATA, suffix)
      self.symtab.insert(h_table, compiler.MODULE_DATA, descr)
      lines.append('static %s %s[] = {' % (ctype, h_table))
      for prefix, row in cxx.prettylist(rows, level=0):
        lines.append(prefix + row)
      lines.append('  };')
      self.symtab.make_defined(h_table)
      return h_table, len(rows)

    def with_length(name_and_length):
      return '%s, %d' % name_and_length

    imports = table(
        'char const * const', 'imports', 'imports of %r' % imodule.fullname
      , (_dquote(name) for name in imodule.imports)
      )
    h_md = self.internMetadata(imodule.metadata)
    aliases = table(
        'bom::Alias const', 'aliases', 'aliases of %r' % imodule.fullname
      , (
            '{%s, %s}' % (_dquote(k), _dquote(v))
                for k, v in imodule.aliases.items()
          )
      )
    # The symbols of the module, each with its table and its slot; the
    # loader binds the slot to the table of the symbol in the process (the
    # binding in curryrt/dynload.hpp).
    own = set()
    type_rows = []
    for itype in imodule.types.values():
      h_type = self.vGetSymbolName(itype, compiler.DATA_TYPE)
      own.add(h_type)
      type_md = self.internMetadata(itype.metadata)
      ctor_mds = [
          self.internMetadata(ictor.metadata) for ictor in itype.constructors
        ]
      ctors, _ = table(
          'bom::Metadata const * const', 'ctors'
        , 'constructor metadata of %r' % itype.fullname
        , ('&%s' % md for md in ctor_mds)
        )
      h_ctors = [
          self.vGetSymbolName(ictor, compiler.INFO_TABLE)
              for ictor in itype.constructors
        ]
      own.update(h_ctors)
      ctor_slots, _ = table(
          'InfoTable const * * const', 'ctorslots'
        , 'constructor slots of %r' % itype.fullname
        , ('&%s' % _slot(h) for h in h_ctors)
        )
      record_type = h_type
      if self.vIsBuiltin(itype):
        # Runtime tables need no exported C++ data symbol. The loader binds
        # these shape descriptors by qualified name, for either language.
        record_type = '_descriptor_' + h_type
        lines.append('namespace {')
        lines.append('extern DataType const %s;' % record_type)
        record_ctors = []
        for ctor in itype.constructors:
          info = self.cxxmodule.get_builtin_symbol(ctor.name)
          descriptor = '_descriptor_' + self.vGetSymbolName(ctor, compiler.INFO_TABLE)
          lines.append('static InfoTable const %s{%d, %d, %d, %d, %s, %s, nullptr, &%s};' % (
              descriptor, info.tag, info.arity, alloc_size(info.arity), info.flags | curryrt.F_BUILTIN,
              _dquote(ctor.name), _dquote('p' * info.arity), record_type))
          record_ctors.append('&' + descriptor)
        ctor_array = record_type + '_ctors'
        lines.append('static InfoTable const * const %s[] = {%s};' % (
            ctor_array, ', '.join(record_ctors) or 'nullptr'))
        lines.append('DataType const %s{%s, %d, \'t\', F_STATIC_OBJECT | F_BUILTIN, %s};' % (
            record_type, ctor_array, len(record_ctors), _dquote(itype.name)))
        lines.append('}')
      type_rows.append(
          '{&%s, %s, &%s, &%s, %s}'
              % (type_md, ctors, record_type, _slot(h_type), ctor_slots)
        )
    types = table(
        'bom::Type const', 'types', 'types of %r' % imodule.fullname, type_rows
      )
    function_rows = []
    for ifun in imodule.functions.values():
      vis = 'PRIVATE' if ifun.is_private else 'PUBLIC '
      h_info = self.vGetSymbolName(ifun, compiler.INFO_TABLE)
      own.add(h_info)
      fun_md = self.internMetadata(ifun.metadata)
      record_info = h_info
      if self.vIsBuiltin(ifun):
        record_info = '_descriptor_' + h_info
        info = self.cxxmodule.get_builtin_symbol(ifun.name)
        lines.append('static InfoTable const %s{T_FUNC, %d, %d, %d, %s, %s, +[](RuntimeState *, Configuration * C) -> tag_type { C->set_error(%s); return E_ERROR; }, nullptr};' % (
            record_info, info.arity, alloc_size(info.arity), info.flags | curryrt.F_BUILTIN,
            _dquote(ifun.name), _dquote('p' * info.arity),
            _dquote(missing_external_message(ifun.fullname))))
      function_rows.append(
          '{%s, &%s, &%s, &%s}' % (vis, fun_md, record_info, _slot(h_info))
        )
    functions = table(
        'bom::Function const', 'functions'
      , 'functions of %r' % imodule.fullname, function_rows
      )
    # The slots of the symbols of other modules and of the runtime, which
    # the loader fills from the modules that define them.
    info_slots = table(
        'bom::InfoSlot const', 'infoslots'
      , 'slots of the symbols %r names' % imodule.fullname
      , (
            '{%s, %s, &%s}' % (_dquote(module), _dquote(name), _slot(h))
                for h, (module, name) in sorted(self.slots.items())
                if h not in own
          )
      )
    type_slots = table(
        'bom::TypeSlot const', 'typeslots'
      , 'slots of the types %r names' % imodule.fullname
      , (
            '{%s, %s, &%s}' % (_dquote(module), _dquote(name), _slot(h))
                for h, (module, name) in sorted(self.type_slots.items())
                if h not in own
          )
      )
    # A source under the installation is named relative to SPRITE_HOME, and
    # another source relative to the directory of the object; the loader
    # resolves the name (see _source_file_name and loader.source_file).
    filename = 'nullptr' if imodule.filename is None \
          else _dquote(_source_file_name(imodule.filename))
    # A const object at namespace scope has internal linkage unless it is
    # declared extern; the loader looks the record up by name.
    lines.append('extern SPRITE_MODULE_EXPORT bom::Module const _bom_;')
    lines.append('SPRITE_MODULE_EXPORT bom::Module const _bom_ = {')
    lines.append('    /*version  */ bom::VERSION')
    lines.append('  , /*fullname */ %s' % _dquote(imodule.fullname))
    lines.append('  , /*filename */ %s' % filename)
    lines.append('  , /*imports  */ %s' % with_length(imports))
    lines.append('  , /*metadata */ &%s' % h_md)
    lines.append('  , /*aliases  */ %s' % with_length(aliases))
    lines.append('  , /*types    */ %s' % with_length(types))
    lines.append('  , /*functions*/ %s' % with_length(functions))
    lines.append('  , /*info_slots*/ %s' % with_length(info_slots))
    lines.append('  , /*type_slots*/ %s' % with_length(type_slots))
    lines.append('  };')
    return lines

  def vEmitModuleImport(self, imodule, h_module):
    return []

  def compileS(self, stmt):
    # Drive child requests explicitly. A parent resumes only after the child
    # finishes, preserving symbol/literal registration and exception order.
    pending = []
    lines, output, value = self._statementLines(stmt), None, None
    while True:
      try:
        line = lines.send(value)
      except StopIteration:
        if not pending:
          return
        value = output
        lines, output = pending.pop()
      else:
        value = None
        if isinstance(line, _CompileBlock):
          pending.append((lines, output))
          lines, output = self._statementLines(line.block), _BlockLines()
        elif output is not None:
          output.append(line)
        elif isinstance(line, _InlineLines):
          yield from line.lines
        else:
          yield line

  def _statementLines(self, stmt):
    # Blocks and statement sequences do not add an indentation level.
    pending = [iter((stmt,))]
    while pending:
      try:
        item = next(pending[-1])
      except StopIteration:
        pending.pop()
        continue
      if isinstance(item, icurry.IBlock):
        pending.append(iter((item.vardecls, item.assigns, item.stmt)))
      elif isinstance(item, collections.abc.Sequence) and not isinstance(item, str):
        pending.append(iter(item))
      else:
        # Delegation here has constant Python depth: nested cases yield a
        # request to compileS instead of calling compileS recursively.
        yield from super().compileS(item)

  def vEmit_compileS_IVarDecl(self, vardecl, varname):
    # A variable that the step only passes on is a plain pointer; the rule
    # is in passthrough.py.  It starts null: a recursive let builds a forward
    # reference from a variable not yet assigned, and an unassigned Variable
    # yields null as well (Variable::rvalue).  A variable that a case
    # scrutinizes, or that is the base of a path or of a node assignment, is
    # a Variable.
    if vardecl.vid in self.plain_vars:
      yield 'Node * %s = nullptr;' % varname
    else:
      yield 'Variable %s;' % varname

  def vEmit_compileS_IFreeDecl(self, vardecl, varname):
    yield 'auto %s = rts->freshvar();' % varname

  def vEmit_compileS_IVarAssign(self, assign, lhs, rhs):
    if assign.vid in self.plain_vars:
      # A plain pointer takes the rendered right side: the plain read of a
      # successor (vEmit_compileE_IVarAccess), a new node, a literal, or
      # another plain variable.
      yield '%s = %s;' % (lhs, rhs)
    elif isinstance(assign.expr, icurry.IVarAccess):
      # A Variable takes the indexer, which records the path and the guards.
      yield '%s = %s;' % (lhs, self.variableAccess(assign.expr))
    elif isinstance(assign.expr, icurry.IVar) \
        and assign.expr.vid not in self.free_vars:
      # An alias copies the Variable.  Both sides of an alias have one kind
      # (passthrough.py), so the right side is a Variable as well.  A free
      # variable on the right side is a plain pointer to a node the step
      # built, and takes the path below.
      yield '%s = %s;' % (lhs, rhs)
    else:
      # A node the step builds or names: a call, a partial application, a
      # choice, a literal, or a string.  The Variable targets a cell of the
      # frame that holds the node, with no path and no guard.  The decision
      # rests on the kind of the expression, not on the rendered text: a
      # pinned constructor (false_()), a literal of the tables (int_(2)), a
      # literal node or a partial node of the module (CyL..., CyP...) are
      # nodes as much as Node::create(...) is, and a Variable has no
      # assignment from a Node * (issue #59).
      tmpname = 'tmp%s' % lhs
      yield 'Node * %s = %s;' % (tmpname, rhs)
      yield '%s.target = %s;' % (lhs, tmpname)

  def variableAccess(self, ivaraccess):
    '''
    The indexer of Variable for a path: one subscript per entry.
    Variable::operator[] takes one index; a comma list such as _1[0,1] would
    be the C++ comma operator.
    '''
    var = self.vEmit_compileE_IVar(ivaraccess.var)
    return var + ''.join('[%s]' % i for i in ivaraccess.path)

  def vEmit_compileS_INodeAssign(self, assign, lhs, rhs):
    # Patch a forward reference of a recursive let.  Index to the parent of
    # the slot, then write the slot through Variable::set_successor.  The
    # rendered ``lhs`` is not used: ``_1[1] = _2`` would assign to a temporary
    # Variable and never write the successor.
    path = list(assign.path)
    assert path
    var = self.vEmit_compileE_IVar(assign.lhs.var)
    parent = var + ''.join('[%s]' % i for i in path[:-1])
    yield '%s.set_successor(%s, %s);' % (parent, path[-1], rhs)

  def vEmit_compileS_IExempt(self, exempt):
    yield 'return _0->make_failure();'

  def vEmit_compileS_IReturn(self, iret, expr):
    # The result is written into the redex when it fits the block of the
    # redex (Node::rewrite), as the former runtime rewrites every result in
    # place.  Otherwise the redex is forwarded to a new node.  A reference
    # result is forwarded as well, unless it is a primitive value
    # (Node::forward_or_copy).
    if isinstance(iret.expr, (icurry.IVar, icurry.IVarAccess)):
      yield 'return _0->forward_or_copy(%s);' % expr
    elif self.resultFits(iret.expr):
      if isinstance(iret.expr, icurry.ILit):
        # A literal is a reference in ICurry, so the generic compiler rendered
        # it as a new node (int_(0)).  The info table and the value go into
        # the redex instead.
        expr = self.compileE(iret.expr, primary=False)
      yield 'return _0->rewrite(%s);' % expr
    else:
      yield '_0->forward_to(%s);' % expr
      yield 'return T_FWD;'

  def resultFits(self, expr):
    '''
    Whether the node that ``expr`` denotes fits the block of the redex.  A
    pinned constructor never does (see PINNED_INFOS).  A partial application
    and a value of another kind are forwarded.
    '''
    assert self.redex_alloc_size is not None
    if isinstance(expr, icurry.IPartialCall):
      return False
    elif isinstance(expr, icurry.ICall):
      # A call is saturated: one successor per argument.
      if self.importSymbol(expr.symbolname) in PINNED_INFOS:
        return False
      size = alloc_size(len(expr.exprs))
    elif isinstance(expr, icurry.IOr):
      # The node is Prelude.? applied to both sides.
      size = alloc_size(2)
    else:
      # A boxed literal or a string: a head and one word.
      lit = expr.lit if isinstance(expr, icurry.ILit) else expr
      if not isinstance(
          lit, (icurry.IInt, icurry.IChar, icurry.IFloat, icurry.IString)
        ):
        return False
      if isinstance(lit, icurry.IInt) and not INT_MIN <= lit.value <= INT_MAX:
        return False
      if isinstance(lit, icurry.IString) and '\0' in strings.ensure_str(lit.value):
        return False
      size = alloc_size(1)
    return size <= self.redex_alloc_size

  def vEmit_compileS_ICaseCons(self, icase, h_datatype, varident):
    yield 'auto tag = rts->hnf(C, &%s, %s);' % (varident, _slot(h_datatype))
    yield 'switch(tag)'
    switchbody = []
    for branch in icase.branches:
      value = self.interp._symbol(branch.symbolname).info.tag
      switchbody.append(('case %s:' % value, branch.symbolname))
      switchbody.append((yield _CompileBlock(branch.block)))
    switchbody.append('default: return tag;')
    yield switchbody

  def vEmit_compileS_ICaseLit(self, icase, h_sel, h_values):
    guide = 'nullptr' if icase.rigid else '&%s' % h_values
    probe = icase.rigid == 2
    yield 'auto tag = rts->hnf(C, &%s, %s, false, %s);' % (h_sel, guide, 'true' if probe else 'false')
    if probe:
      yield 'if(tag <= E_RESTART) return tag;'
      yield 'if(tag < T_CTOR)'
      yield (yield _CompileBlock(icase.branches[-1].block))
    else:
      yield 'if(tag < T_CTOR) return tag;'
    branches = [b for b in icase.branches if b.lit is not None]
    defaults = [b for b in icase.branches if b.lit is None]
    fallback = ((yield _CompileBlock(defaults[0].block)) if defaults
                else ['return _0->make_failure();'])
    assert branches
    br = branches[0]
    if isinstance(br.lit, icurry.IInt) and any(
        not INT_MIN <= b.lit.value <= INT_MAX for b in branches):
      for branch in branches:
        literal = self.compileE(branch.lit, primary=True)
        yield 'if(integer_compare(%s.target, %s) == 0)' % (h_sel, literal)
        yield (yield _CompileBlock(branch.block))
      yield _InlineLines(fallback)
    elif isinstance(br.lit, icurry.IFloat):
      yield 'auto switch_value = NodeU{%s.target}.float_->value;' % h_sel
      for branch in branches:
        yield 'if(switch_value == %s)' % _cxxshow(branch.lit.value)
        yield (yield _CompileBlock(branch.block))
      yield _InlineLines(fallback)
    else:
      if isinstance(br.lit, icurry.IChar):
        yield 'switch(NodeU{%s.target}.char_->value)' % h_sel
      elif isinstance(br.lit, icurry.IInt):
        yield 'if(is_bigint(%s.target))' % h_sel
        yield fallback
        yield 'switch(NodeU{%s.target}.int_->value)' % h_sel
      else:
        raise CompileError('bad switch type: %r' % type(br.lit))
      switchbody = []
      for branch in branches:
        switchbody.append('case %s:' % _cxxshow(branch.lit.value, use_char=True))
        switchbody.append((yield _CompileBlock(branch.block)))
      switchbody.append('default:')
      switchbody.append(fallback)
      yield switchbody

  def vEmit_compileE_IVar(self, ivar):
    return '_%s' % ivar.vid

  def vEmit_compileE_IVarAccess(self, ivaraccess, var):
    # An access in an expression passes its value on (an argument, or the
    # result of the step), so a path of one entry is read as a plain node: a
    # successor of the redex through Node::successor_node, which keeps a set
    # guard in the slot, and a successor of a Variable through
    # Variable::successor_node, which wraps the value in the guards the
    # Variable crossed.  A longer path takes the indexer.  An assignment to a
    # Variable takes the indexer as well (vEmit_compileS_IVarAssign).
    if len(ivaraccess.path) == 1:
      arrow = '->' if ivaraccess.vid == 0 else '.'
      return '%s%ssuccessor_node(%s)' % (var, arrow, ivaraccess.path[0])
    return self.variableAccess(ivaraccess)

  LIT_CONSTRUCTOR = {
      'CyI7Prelude3Int'  : 'int_'
    , 'CyI7Prelude5Float': 'float_'
    , 'CyI7Prelude4Char' : 'char_'
    }

  def vEmit_compileE_ILiteral(self, iliteral, h_ctor, primary):
    # A primary literal is a node.  The runtime keeps one node for each
    # small integer and each ASCII character (int_ and char_ in
    # curryrt/builtins.hpp return them), and the module keeps one node for each
    # of its other literals (internLiteralNode).  So a step allocates nothing
    # for a literal.  A non-primary literal is the info table, read through
    # its slot, and the value, for a rewrite of the redex.
    if isinstance(iliteral, icurry.IInt) and not INT_MIN <= iliteral.value <= INT_MAX:
      return self.internBigInt(iliteral.value)
    shown = _cxxshow(iliteral.value, use_char=True)
    if not primary:
      return '%s, Arg(%s)' % (_slot(h_ctor), shown)
    elif self.isSmallValue(iliteral):
      return '%s(%s)' % (self.LIT_CONSTRUCTOR[h_ctor], shown)
    else:
      return self.internLiteralNode(h_ctor, shown)

  def internBigInt(self, value):
    key = compiler.LITERAL_NODE, 'bigint', value
    existing = self.intern_store.get(key)
    if existing is not None:
      return existing
    name = self.next_private_symbolname(compiler.LITERAL_NODE)
    self.symtab.insert(name, compiler.LITERAL_NODE, '<big Int literal>')
    self.target_object['.strings'].append('static Node * %s = nullptr;' % name)
    self.init_body.append('%s = integer("%s", true);' % (name, strings.int_text(value)))
    self.symtab.make_defined(name)
    self.intern_store[key] = name
    return name

  def isSmallValue(self, iliteral):
    '''
    Whether the runtime keeps a shared node for the literal: an Int from
    SMALL_INT_MIN to SMALL_INT_MAX or a Char up to SMALL_CHAR_MAX.
    '''
    if isinstance(iliteral, icurry.IInt):
      return curryrt.SMALL_INT_MIN <= iliteral.value <= curryrt.SMALL_INT_MAX
    elif isinstance(iliteral, icurry.IChar):
      return ord(iliteral.value) <= curryrt.SMALL_CHAR_MAX
    else:
      return False

  def internLiteralNode(self, h_ctor, shown):
    '''
    The symbol of the node of a literal of this module.  The node is made
    when the module loads, by the initializer _sprite_init_ once the loader
    bound the slots (the binding in curryrt/dynload.hpp), and lives as long
    as the process (literal_node in curryrt/builtins.hpp).  One node serves
    every occurrence of the literal in the module.  The key is the spelling:
    -0.0 and 0.0 are two literals.
    '''
    key = compiler.LITERAL_NODE, h_ctor, shown
    existing = self.intern_store.get(key)
    if existing is not None:
      return existing
    h_lit = self.next_private_symbolname(compiler.LITERAL_NODE)
    self.symtab.insert(
        h_lit, compiler.LITERAL_NODE, '<literal node: %s>' % shown
      )
    self.target_object['.strings'].append('static Node * %s = nullptr;' % h_lit)
    self.init_body.append(
        '%s = literal_node(%s, Arg(%s));' % (h_lit, _slot(h_ctor), shown)
      )
    self.symtab.make_defined(h_lit)
    self.intern_store[key] = h_lit
    return h_lit

  def vEmit_compileE_IString(self, istring, h_string, primary):
    value = strings.ensure_str(istring.value)
    if '\0' in value:
      return 'build_curry_string(%s, %d)' % (h_string, len(value.encode('utf-8')))
    text = '&_biString_Info, Arg(%s)' % h_string
    return 'Node::create(%s)' % text if primary else text

  def vEmit_compileE_IUnboxedLiteral(self, iunboxed, primary):
    return repr(iunboxed)

  def compileE(self, expr, primary=False):
    return str(super().compileE(expr, primary))

  def compileArgs(self, exprs):
    return [str(arg) for arg in super().compileArgs(exprs)]

  def vEmit_compileE_ICall(self, icall, h_info, args, primary):
    # The table is read through its slot (see vEmitInfotabLink).
    if primary and not args and h_info in PINNED:
      return PINNED[h_info]
    return _call_expression(h_info, args, 'Node::create' if primary else None)

  def vEmit_compileE_IPartialCall(self, ipcall, h_info, args, primary):
    # 'primary' intentionally ignored: a partial application is always a
    # node.  One without arguments is a node of the module, made once at
    # load (see internPartialNode); one with arguments is allocated with
    # the arguments inline (Node::create_partial).
    if not ipcall.exprs:
      return self.internPartialNode(h_info, ipcall.missing)
    return _call_expression(h_info, args, 'Node::create_partial')

  def internPartialNode(self, h_info, missing):
    '''
    The symbol of the node of a partial application without arguments: the
    symbol ``h_info`` as a value, as in ``map f xs``.  The node is made when
    the module loads, by the initializer _sprite_init_ once the loader
    bound the slots, and lives as long as the process (partial_node in
    curryrt/builtins.hpp); one node serves every occurrence in the module.  The
    missing count is spelled: it is the arity of the head, which the
    emitter knows.
    '''
    key = compiler.PARTIAL_NODE, h_info
    existing = self.intern_store.get(key)
    if existing is not None:
      return existing
    h_partial = self.next_private_symbolname(compiler.PARTIAL_NODE)
    self.symtab.insert(
        h_partial, compiler.PARTIAL_NODE, '<partial node: %s>' % h_info
      )
    self.target_object['.strings'].append(
        'static Node * %s = nullptr;' % h_partial
      )
    self.init_body.append(
        '%s = partial_node(%s, %d);' % (h_partial, _slot(h_info), missing)
      )
    self.symtab.make_defined(h_partial)
    self.intern_store[key] = h_partial
    return h_partial

  def vEmit_compileE_IOr(self, ior, lhs, rhs, primary):
    h_choice = self.importSymbol('Prelude.?')
    return _call_expression(h_choice, (lhs, rhs), 'Node::create' if primary else None)

# The bytes that a C++ string literal spells with a symbolic escape.
_CXX_ESCAPES = {
    ord('"') : '\\"'
  , ord('\\'): '\\\\'
  , ord('\n'): '\\n'
  , ord('\r'): '\\r'
  , ord('\t'): '\\t'
  }

def _source_file_name(filename):
  '''
  The name of the source file of a module for the record of the module.  A
  file under the installation is named relative to it (SPRITE_HOME;
  toolchain._filenames.installed_relpath), as "curry/lib/Prelude.curry".  Any
  other file is named relative to the directory where the toolchain places
  the object of that source, the product directory beside the source
  (".curry/<subdir>/"), so the name is "../../M.curry" and begins with a
  parent reference.  The loader tells the two forms apart by that prefix
  (loader.source_file).  So the record names no tree, and an object loaded
  from a copy of its tree names the source of the copy.
  '''
  from ...toolchain import _filenames
  relpath = _filenames.installed_relpath(filename)
  if relpath is not None:
    return relpath
  objdir = os.path.dirname(_filenames.icurryfilename(filename))
  relpath = os.path.relpath(filename, objdir)
  if not relpath.startswith((os.pardir + os.sep, os.curdir + os.sep)):
    relpath = os.path.join(os.curdir, relpath)
  return relpath

def _dquote(string):
  '''
  A C++ string literal that holds the UTF-8 encoding of ``string``.  Printable
  ASCII is written as is.  Every other byte is written as a three-digit octal
  escape, which no following character can extend.  The question mark is
  escaped as well, so that no trigraph can form.
  '''
  parts = ['"']
  for byte in strings.ensure_binary(string):
    escape = _CXX_ESCAPES.get(byte)
    if escape is not None:
      parts.append(escape)
    elif 0x20 <= byte < 0x7f and byte != ord('?'):
      parts.append(chr(byte))
    else:
      parts.append('\\%03o' % byte)
  parts.append('"')
  return ''.join(parts)

def _char_literal(char):
  '''
  A char32_t literal that holds the code point of ``char``.  Printable ASCII
  is written as is; every other code point is written as a hex escape.
  '''
  assert len(char) == 1
  if char in '\\\'':
    return "U'\\%s'" % char
  codepoint = ord(char)
  if 0x20 <= codepoint < 0x7f:
    return "U'%s'" % char
  return "U'\\x%x'" % codepoint

def _bom_entry(key, value):
  '''
  One bom::Entry (curryrt/bom.hpp): the key, the kind, the number, and the text
  of a metadata entry.  MDValue holds a string, an int, or a bool; another
  value is an error here, not in the C++ compiler.
  '''
  if isinstance(value, bool):
    return '{%s, bom::BOOLEAN, %d, nullptr}' % (_dquote(key), int(value))
  elif isinstance(value, int):
    if not -2 ** 31 <= value < 2 ** 31:
      raise CompileError(
          'metadata %r holds %r, which does not fit a C++ int' % (key, value)
        )
    return '{%s, bom::INTEGER, %d, nullptr}' % (_dquote(key), value)
  elif isinstance(value, str):
    return '{%s, bom::STRING, 0, %s}' % (_dquote(key), _dquote(value))
  else:
    raise CompileError(
        'metadata %r holds a value of type %r; the C++ backend stores str, '
        'int, and bool' % (key, type(value).__name__)
      )

@visitation.dispatch.on('arg')
def _cxxshow(arg, use_char=False):
  assert False

# The inline representation's range. Larger literals use integer(digits).
# The minimum has no signed literal of its own in C++.
INT_MIN = -(1 << 63)
INT_MAX = (1 << 63) - 1

def _check_int_literal(value):
  # Kept for callers of the internal emitter helper; every Python int fits Int.
  return value

@_cxxshow.when(bool)
def _cxxshow(bit, use_char=False):
  return 'true' if bit else 'false'

@_cxxshow.when(int)
def _cxxshow(i, use_char=False):
  if i == INT_MIN and type(i) is int:
    return '(-9223372036854775807LL - 1)'
  return repr(i)

@_cxxshow.when(float)
def _cxxshow(value, use_char=False):
  if math.isfinite(value):
    return repr(value)
  if math.isnan(value):
    return 'std::numeric_limits<double>::quiet_NaN()'
  sign = '-' if value < 0 else ''
  return sign + 'std::numeric_limits<double>::infinity()'

@_cxxshow.when(str)
def _cxxshow(string, use_char=False):
  if use_char:
    return _char_literal(string)
  else:
    return _dquote(string)

def write_module(
    target_object, stream, goal=None, section_headers=True, module_main=True
  , goalscheme=None
  ):
  # goalscheme, the type of the goal, serves the footer of the Python
  # backend; the entry point written here runs no goal.
  render = _CXX_RENDERER.renderLines
  for section_name in compiler.TargetObject.SECTIONS:
    if section_headers:
      stream.write('/* SECTION: %s */\n' % section_name)
    section_data = target_object[section_name]
    section_text = render(section_data)
    stream.write(section_text)
    if section_text:
      stream.write('\n\n')
  if module_main:
    for line in _generate_main(target_object, goal):
      stream.write(line)
      stream.write('\n')
    stream.write('\n\n')

def _generate_main(target_object, goal):
  # The entry point of a program is a stub (the Quickstart says so); the
  # object is loaded by the runtime, never run by the dynamic loader, so
  # the text names no program interpreter (an .interp section named the
  # loader of the build machine until pothole batch 4 of 2026-10-10, and
  # nothing read it).
  yield '#include <iostream>'
  yield ''
  yield 'extern "C" void entry()'
  yield '{'
  yield '  std::cout << "Entry for %r" << std::endl;' % target_object.unitname
  yield '  std::exit(0);'
  yield '}'
