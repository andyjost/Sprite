=============
Release Notes
=============

0.9.0a5 (unreleased)
====================

The ``Data.Global`` temporary global guarantee covers only conventional
closed, ground top-level definitions. Claims of independence from the
inline budget exclude caller-supplied lazy initializers (#451).

``Control.SetFunctions`` adds ``distinctValues`` to list each value once
in ascending order when ``<=`` is a total order on the type.
How often a set function produces a value is not specified (#522).
``distinctValues`` exists only in Sprite.

The experimental :ref:`definition metadata <definition-digests>` scheme
``sprite-definitions-sha256-draft1`` adds ``closure_digest`` to function
symbols and data types. It covers the referenced definitions, including
those in imported modules, without evaluating a goal. ``definition_digest``
and ``references`` expose the finer view. ``curry.info(M)`` adds
``definitions`` and ``compilation``. Missing definition text raises
``DefinitionUnavailableError``. The scheme makes no cross-release promise.

Sprite 0.9.0a5 requires ``curry-frontend>=3.1.0.post3``, so an upgrade
from a4 replaces the compiler that misreads seven float literals (#475).
The published wheel is a minimal patch-carrying fork of upstream 3.1.0.
Decimal float literals use Haskell's ``read``
through the lexer hunks of
`upstream #155 <https://github.com/cau-placc/curry-frontend/pull/155>`_ (#475,
`upstream #154 <https://github.com/cau-placc/curry-frontend/issues/154>`_),
and list literals collect type predicates once (#477). ``pi`` is
``3.141592653589793`` where PAKCS 3.10.0 gives ``3.1415926535897927``.
Overflow remains
infinity. Sprite reads non-finite FlatCurry and ICurry literals and invalidates
user products after a compiler upgrade. The list patch is to be offered upstream.

Sprite's own ``Data.Hash`` provides native ``xxh3_128Words :: [Int] -> Int``
with scheme ``sprite-words-xxh3-128-draft1``. Each checked 64-bit word is
encoded least significant byte first; the unseeded XXH3 result is a
nonnegative 128-bit integer. Signed and unsigned representatives such as
``-1`` and ``2^64-1`` have the same bytes, so callers must distinguish their
roles by position or tag. The scheme is experimental, with no promise across
releases yet. ``Data.FloatBits`` adds binary64 bit-copy conversions
``floatToBits`` and ``bitsToFloat``, preserving signed zero and NaN payloads.
The runtime privately includes the vendored xxHash v0.8.3 header.
Wheels now include containers 3.0.0 (``Data.Map`` and ``Data.Set``); a project's own copy takes precedence.

The six primitives of ``Network.Socket`` now support IPv4 listeners, timed
accepts and connections through Python sockets and duplex ``System.IO`` handles.

- Change ordinary Python conversion to preserve shared containers and API
  terms in both directions. Each shared input container now has one type,
  inferred from all its uses; incompatible annotated uses raise
  ``CurryTypeError``. In the last release, each occurrence was converted
  independently and could take a different type. Python may merge equal
  constant tuples, so two tuple literals can share this type requirement.
  Scalar Python identities do not tie their uses together. A returned shared
  list is now one mutable Python list instead of independent copies.
  Constructor values support pickle and copying, resolving Curry module and
  constructor names in the current session when loaded and preserving
  serialized container aliases in the rebuilt Curry graph.
- Report the path to a cycle in a Python container with ``CurryTypeError`` (#511).

0.9.0a4 (2026-12-20)
====================

This release adds depth-first search and removes ``curry.reload``; after
editing a program, reset the interpreter and import it again. It also adds
calendar-time operations and fixes term handling, compilation, concurrent
imports and LLVM cache reuse after a reset.

- The nine compiler, runtime and installation constants of
  ``Language.Curry.Distribution`` now have implementations (#443).
- ``Data.Time.toCalendarTime`` and ``toClockTime`` now work, saved objects and
  LLVM caches check the compiler generation before reuse, and Windows can load
  an object saved under a filename without an extension (#439, #440, #442).

- The interpreter flag ``search`` selects the order of a search: ``fair``, the
  default and the order of the Fair Scheme, or ``dfs``, depth-first with the left
  alternative first. A search that ends without an error finds the same values
  under both; their sequence can differ. The search order affects the list
  returned by ``values2list`` and which values arrive before an error. Under ``dfs`` the left alternative
  runs to its end, or until it waits on a free variable, before the next one
  starts, so the queue holds the alternatives beside the current path and the
  waiting ones. An alternative that never ends hides the values after it. Set
  the flag with ``curry.reset(search='dfs')``, with
  ``SPRITE_INTERPRETER_FLAGS=search:dfs`` or with ``:set search dfs`` in the REPL,
  or select the order of one evaluation with ``curry.eval(goal, search='dfs')``
  and ``curry.solve(goal, search='dfs')``.

- ``curry.reload`` is removed. After an edit, call ``curry.reset()`` and run
  the import lines again. Call ``curry.reset()`` only when no other thread
  is importing Curry modules. Compiling under a loaded name now asks for
  ``curry.reset()`` and another compile, or omitting ``name=`` and the module
  header for a fresh module. Errors from checking products or sources against
  the loaded module's records now ask to reset the interpreter and import again
  (decided 2026-12-05; #330, #334, #349, #350, #351, #353, #358, #363).
  Loading a different compiled object under a previously mapped name
  requires a new process.
- A process keeps one compiled object for each module name for its whole life.
  A loaded module stays as it is. If the process has already mapped its
  compiled object, importing different compiled bytes under that name in
  a new session uses the current image with one notice under
  ``interpret:new``. Under ``interpret:off``, or at an explicit object
  load, it raises ``LoadError``. A new process can load the changed
  object (#343).
  With a program loaded, the REPL's ``:load`` and ``:reload`` start a new session
  in every mode, reading edited modules and their imports again. Under
  ``interpret:off``, a changed object raises ``LoadError``. After a compile or
  load error the prompt is at Prelude, the old program does not answer, and
  the next ``:reload`` tries again (decided 2026-12-06).
- An import of a loaded module no longer warns when its source changed, as
  an import in Python does not. ``importlib.reload`` on
  a Curry module raises ``ImportError`` that names ``curry.reset()`` and the
  import again, and a missing-symbol error asks for ``curry.reset()`` and
  another import when the source changed (decided 2026-12-05 and 2026-12-06).
- ``curry.save`` publishes the object and its record of imports as whole files.
  A save over a file that the process has loaded no longer changes the loaded
  object (#357). Saving requires write permission in the destination directory,
  even when the existing file is writable. A destination that is a symbolic
  link is replaced by the saved file; the file it named is left as it is. On
  Windows a save can be refused while another process has the destination or
  its record open.
- ``curry.wait()`` now waits for LLVM hot compilation and cache publication
  of functions already hot at the call. ``curry.wait(module)`` selects that
  module's hot functions; queued work in a stopped tier or work without a live
  worker is left intact, and posted swaps take effect at a scheduler
  safepoint or the next evaluation (#372).
- On POSIX, a ``..`` component after a symbolic link to an existing directory
  now steps to the parent of the link's target. This applies to file arguments
  and to directories given in ``CURRYPATH``, in ``curry.path`` or in the
  ``path`` argument of an import. Imports, the REPL, command-line inputs and
  outputs, and saved-module loads use that selection and keep source products
  beside the source. Windows keeps its native path normalization (#367, #376).
- Changing a REPL flag with ``:set`` reloads the current literate program
  instead of losing it.

- Assigning or deleting any attribute of a Curry term in Python now raises
  ``AttributeError`` stating that the term is immutable (#450).
  Ground normalization (``$##`` and ``groundNormalForm``, including the
  ``$##>`` and ``$##<`` set-function forms) now accepts a function value
  without inspecting its stored arguments, even inside data, so a stored
  free variable no longer suspends the check as it does in PAKCS (#273).
  Demanded non-strict self-bindings hidden by further bindings and decided
  choices now fail instead of repeating (#448).
- Record fields named like term metadata now work, repeated resets retain each
  compiled library only once, rejected mixed-interpreter type queries leave
  the signature table unchanged, term construction avoids repeated owner
  checks, and cached diagnostics recognize existing filenames containing
  spaces (#390, #397-#400, #403-#405).
- Reading results, terms and symbol records from an earlier session now raises
  ``StaleError`` consistently, including stale terms nested inside other
  values (#354, #365, #366).
- A stream kept across a reset raises ``StaleError`` on repeated reads instead
  of appearing exhausted after the first error (#393).
- A constructor class kept across a reset can still be hashed and compared, so
  it remains usable in a set or as a dictionary key (#392).
- ``compareAnyTerm`` no longer crashes when comparing a partially applied set
  function across an unassigned set guard (#299).

- Reads of a kept ``curry.info`` record's ``name``, ``file``, ``symbols``
  and ``types`` raise ``StaleError`` after a reset, as a new ``curry.info``
  call does (#326).
- A kept data-type record refuses its reads after a reset and keeps its
  equality and its hash (#348).
- The term and iterator records that told versions of a module apart within
  a session are removed with ``curry.reload``; immutable module tokens still
  check selected instances, their resolved dictionary owners and symbol-map
  cache keys across an import rollback and retry. Held-object errors and their
  texts after a reset are unchanged. Dictionary-selection and symbol-publication
  errors now name ``curry.reset()`` (decided 2026-12-05).
- An explicitly compiled ``Interactive_`` module now stays registered so its
  instances remain usable by typed calls, and compiling under that name again
  raises ``ModuleExistsError``; reset and compile again, or omit ``name=``
  and the module header for a fresh module (#316).

- An explicit C++ build with ``sprite-make`` (``--cxx`` or ``--so``) reads
  the modules it imports from their images and does not load their compiled
  objects. On Windows, a batch no longer fails because it loaded a compiled
  dependency that it later needs to replace (#332, #333).
  A build that stops at C++ (``--cxx`` without ``--so``) no longer compiles
  the objects of the modules it imports.
- ``sprite-make --rewrite-flat --so`` compiles an import shared by two targets
  once (#387).
- ``sprite-make --jobs`` compiles a shared import once when building two
  standalone ``.icy`` files (#385).
- ``sprite-make`` and test preparation accept the products they rebuild after
  a runtime header changes (#388).
- Under ``interpret:off``, first use accepts the compiled products it has just
  rebuilt or restored from the product cache instead of rejecting them against
  the old records (#396, #406).

- On Windows, Sprite now uses the clang-cl of the Visual Studio installation before a clang-cl on PATH. The standard library of Visual Studio 2026 accepts clang 22 or newer and rejected an older clang-cl found first on PATH (#292).
- On a case-insensitive volume, a path that spells the installation in another
  case is now recognized as the installed library, so an import no longer writes
  its products into the installation (#230).
- A compile error now shows the front end's whole diagnostic below its first line (#285).
- Diagnostics for modules compiled from text report positions in the supplied
  text, including warnings and cached errors (#352).
- Rejected ICurry cache entries are replaced, repeated stale translations name
  the rejected input, and an interrupt during the repaired cleanup paths
  restores temporary state for subsequent operations (#412-#416).
- An interrupt while acquiring a product lock releases the resources already
  acquired, so later builds can proceed (#423).
- A single interrupt while leaving a product lock or temporary import context
  releases the lock and restores the previous context (#345, #346).
- A single interrupt during cleanup of temporary printing and compilation
  contexts restores the previous state (#401).

- Modules with overlapping rules now import even when they use no name from
  the Prelude. This also fixes modules that define their own choice operator
  and modules with an unimplemented external function (#298).
- Module images now track indirectly imported constructors, preventing wrong
  results when an image written against a changed dependency is reused in a
  later process; existing module images and ordinary compiled module objects are
  rebuilt once, when needed, after upgrading. In a source checkout, run
  ``make stage`` after updating, before preparing or testing modules (#329).
- The product cache no longer hands a build an object compiled in another directory, which made a later build fail to find the module (#286).

- Checks of a loaded module's import records use its recorded dependencies
  rather than a later selection of those dependencies (#309).

- After a reset, the LLVM JIT checks the constants of cached native code
  against the current bytecode before reusing a link. An edited dependency
  that changes those constants now causes the cached object to be linked
  again, so an imported constructor keeps its current tag (#368).
- Repeated ``curry.reset()`` calls under ``interpret:all`` reuse identical
  bytecode and image literals instead of retaining a new copy of the Prelude
  at every reset. Held objects still raise ``StaleError`` (#364).

- Imports and typed conversions avoid repeated scans of loaded modules, and
  resets stop retrying the import of an unavailable llvmlite package (#340,
  #347, #356).
- A failed module import now removes its LLVM and C++ JIT work, allowing a
  later import to succeed (#327).

- A compiled module waiting for the loader gate checks its imports again.
  Changed saved dependencies use the source-import fallback when the target
  is not already loaded and source is available; otherwise the load raises
  ``LoadError``. A reset interrupts the waiting load with ``StaleError``
  and asks the caller to import again (#336).
- Forked children release inherited product-lock descriptors, and cached
  compile errors and errors in text goals report the correct input and source
  positions (#425, #429, #431).
- Evaluation in another thread can proceed while ``curry.compile`` waits for a
  product lock or writes its products (#341).
- Concurrent readers no longer reject a loaded module image because its path
  became visible before its digest (#305).
- A parent package exposes a child module only after construction succeeds,
  and objects from a failed publication are rejected on later use (#335).

- A ``curry.load`` no longer fails with ``LoadError`` while another thread saves
  a module that was loaded from compiled code (#308).
- Concurrent type resolution no longer raises a missing-module error when
  expression compilation removes its temporary module, and an instance scan
  interrupted by reset no longer repopulates the cleared cache with instances
  from the previous session (#306, #307).
- Concurrent parsing and source imports no longer raise ``ReentrancyError``
  when a translation builds its private interface view or copies a dependency
  from a read-only product directory while another thread owns the runtime
  heap. The fault could occur with or without the GIL when the ICurry cache
  missed (#300). Private copying and cleanup reject public reentry while their
  directory lock is held. Copying also waits for a complete loaded-object
  record and verifies the copied products against it.
- Concurrent parsing, importing, and type resolution now copy the loaded-module
  registry before reading its entries. On free-threaded Python this prevents
  ``RuntimeError: dictionary changed size during iteration`` when another
  thread imports a module (#302).
- An import of a nested module that another thread's reset interrupts
  between the creation of its parent packages now raises ``StaleError``,
  which asks the caller to import again, instead of a bare ``KeyError``
  (#324).
- Importing a module that replaces a namespace no longer sees temporary package
  children from another thread's image optimizer (#320).
- Image preparation during an import or compile now retries or names a
  missing dependency or parent package when another thread resets the
  interpreter, instead of raising a bare ``KeyError`` (#322).
- Competing imports now bind and publish a module's image in one transaction
  (#328).
- An import whose completed image preparation predates a reset now raises
  ``StaleError``, asking the caller to import again, instead of publishing
  native symbols from the old session in a module of the new session (#325).
- The bootstrap used by ``curry.compile`` with ``interpret:off`` now protects
  its dependency view and temporary native module through rendering. A reset
  waits for that module's retirement before entering the native
  gate; a stale view raises ``StaleError`` before binding (#331). An import or
  compilation whose plan fails after the interpreter was reset raises
  ``StaleError``, and the caller repeats the import or compilation.

- Garbage collection can now run after evaluation steps that restart, rotate
  the search, reach a step limit or yield a stream value (#272).

- A free variable of a term built from Python is marked by a private runtime
  descriptor. A call of ``Prelude.unknown`` written in Curry is an ordinary
  call, evaluated where it stands, including inside a global initializer.
  The inliner keeps a call whose inlining would bring a free-variable
  declaration into the caller, so the result of a program with ``Data.Global``
  does not depend on the inline budget. A function value storing a Python-built
  variable no longer compares equal to one storing a call of ``unknown``.
  The compiler generation is 35; products of generation 34 are made again at
  the first import (#275).
- Under the fair order with time rotation, a deep evaluation could spend each
  turn on the descent to the place where it had stopped and do almost no new
  work. A turn now gets a minimum of steps that grows with the depth of its
  stack, and a deadline of 100 quanta, before it yields to a waiting
  alternative (#290).
- A Python primitive that calls ``curry.eval`` could keep its alternative
  running long past its turn in a fair search with time rotation, because the
  nested evaluation took the signal that ends a turn. The outer search now
  sees that signal when the nested evaluation ends (#294).

- The documentation sidebar now lists Performance and Project Layout as pages,
  with their sections beneath them (#370).

Known limits
------------

- A functional-pattern binding can lose sharing, so repeated uses of one
  nondeterministic application can make different choices (#251). In the
  example on :doc:`Status`, Sprite returns ``(0,0)``, ``(0,1)``, ``(1,0)`` and
  ``(1,1)`` instead of only ``(0,0)`` and ``(1,1)``; this defect was already
  present in 0.9.0a3.
- The Contracts and DefaultRules seven-element bubble-sort checks in
  ``currypp`` 3.2.0 exceed their recorded time limits (#247, #242). The
  sharing defect in #251 makes the Contracts check recompute exponentially.
  IntegratedCode passes 31 checks, DeterministicOperations passes nine, and
  DefaultRules passes its two BreakWhere checks before timing out; optional
  SQL integration was skipped. The pinned index contains 60 packages with test
  suites: 46 pass, 13 have documented exceptions, and currypp remains open.
- Native property reads are not yet synchronized with concurrent runtime
  operations (#195). Reading whether a function is JIT-compiled can still race
  with native updates (#196).
- Run only one build of a module at a time. Direct conversion can produce
  rejected stale ICurry when the front end's interfaces disagree with Sprite's
  copies (#419). Cached diagnostics may mishandle filenames containing spaces
  when the file cannot be found from the reader's working directory or the
  path-probe limit is reached.
- Windows ARM64 remains unsupported (#259). The recorded passes for
  ``contract-prover`` and ``property-prover`` use z3 4.8.12; with z3 4.16.0,
  their proofs exceed the upstream four-second limit under both Sprite and
  PAKCS 3.10.0. The 13 documented CPM exceptions remain listed in
  :doc:`Compatibility`.

0.9.0a3 (2026-11-10)
====================

Windows x64 is new. Its wheels carry the compiled Curry library and the
interpreter. The LLVM JIT runs with the extra ``curry[jit]``. The C++
compiler backend on Windows uses clang-cl of Visual Studio. Microsoft cl
is not supported.
Linux x86-64 and aarch64 and macOS 15 or newer on arm64 and x86-64
remain as in 0.9.0a2. Windows ARM64 comes later (`#259
<https://github.com/andyjost/Sprite/issues/259>`_).

The CPM package index of 2026-11-04 has 148 packages. Of these, 60 have a
test suite for the current ``base`` library: 46 pass, 13 are known
exceptions and 1 is open. The CPM tools are tested on Linux only.
The known exceptions fall into five classes:

1. Results depend on the schedule or search order: ``allvalues``,
   ``searchtree``, ``searchtree-unsafe``, ``global-variables``.
2. Sprite is stricter than PAKCS under a schedule-independent rule:
   ``flatcurry-xml`` rejects a choice that reaches an I/O step (#216).
3. The package installs a module the runtime implements: ``base``, ``setfunctions``.
4. The package binds a PAKCS constraint solver: ``clp-pakcs``, ``clpbool``.
5. An external tool is absent, or the package is broken upstream under PAKCS too:
   ``db-pakcs``, ``dsdcurry``, ``ui``, ``wui``.

``contract-prover`` and ``property-prover`` pass with z3 4.8.12, the version
that the CI job installs; with z3 4.16.0 their proofs exceed the upstream
four-second solver limit, under PAKCS 3.10.0 too.

The open package is ``currypp``: Contracts times out (#247, caused by #251),
and DefaultRules times out (#242).

- Require closed initializers and one definition per key for ``Data.Global.globalT``; caller dependencies and conflicting initial values raise a named ``EvaluationError`` (#266, owner decision of 2026-11-08).
- Record the CPM support rule of 2026-11-08 (#262). Sprite supports
  features whose result sets do not depend on the schedule or search order.
  Features whose meaning relies on PAKCS's left-first search raise named
  errors. The CPM index records these packages as known exceptions, and
  the release notes list them: ``allvalues``, ``searchtree``,
  ``searchtree-unsafe`` and ``global-variables``. PAKCS is evidence;
  the dissertation's semantics is the reference. The release goal is that
  every CPM package works or fails with a named and documented error.
- Add the page :doc:`Compatibility with PAKCS and KiCS2 <Compatibility>`
  (#264). It explains what runs unchanged, what runs with a different
  result and what Sprite refuses, with the CPM package table.
  Errors for externals that Sprite refuses by design end with the page's
  URL, https://andyjost.github.io/Sprite/Compatibility.html.
- Ship 0.9.0a3 with `#251
  <https://github.com/andyjost/Sprite/issues/251>`_ as a known defect
  (decision #269, 2026-11-08). The general fix comes after the release.
  A functional-pattern binding (``=:<=``) can lose call-time choice for a
  shared application that reads the bound variable. The program can return
  more answers than call-time choice allows. For example::

      pick n = if n == 1 then 0 ? 1 else failed
      let r = pick x in (x =:<= 1) &> (r,r)

  Sprite gives four pairs. Call-time choice and PAKCS 3.10.0 give only
  ``(0,0)`` and ``(1,1)``. The same mechanism makes currypp's contract check
  of a seven-element sort recompute exponentially (#247).

- Implement ``Data.Global`` temporary globals with interpreter-owned storage,
  copied reads and initialization in the caller's encapsulated search (one
  ground value is stored, no value fails, multiple values raise an error naming
  the key), and record ``global-variables`` as a known exception because it was
  written for PAKCS 2.x and PAKCS 3.10.0 has no implementation or reference
  semantics (#215).
- Keep pure functions that call ``trace`` out of monadic choice rejection
  by stopping effect propagation at ``unsafePerformIO`` (#241).

- Support process fork at an idle Sprite boundary with fresh child workers
  and locks, preserve parent-owned compiler processes and temporary directories,
  and raise the public ``ForkError`` in children forked while Sprite is busy;
  a callback fork on the large-stack worker attempts a bounded error report
  and exits the child.
- Answer compiler version probes using only the installed Curry library,
  ignoring the caller's Curry path and CPM project sources.
- Implement the CPM ``Debug.Profile`` process information and collection
  primitives; collector on/off operations are supported as no-ops (#240).

- Make ``Distribution.installDir`` a Curry home at ``<root>/curry`` (#214):
  move library sources and products to ``curry/lib`` and the private tool
  launchers to ``curry/bin``; ship FlatCurry and AbstractCurry library analyses
  for stock CPM readers. Native libraries remain in ``<root>/lib``.

- Cap image translation, attachment and ICurry conversion retries so an input
  that keeps changing reports a compilation error instead of retrying forever (#226).
- Raise ``curry.ReentrancyError`` for host reentry under Sprite locks or the
  evaluation-worker handoff, preserving primitive callback evaluation; defer
  front-end and ICurry-cache diagnostics until locks release, retain ownership
  through thread creation, and refuse worker stack sizes the Windows thread
  API cannot represent before trying smaller reservations.
- Add a weekly CPM index workflow with pinned package expectations,
  regression checks, and downloadable package results and logs. Fix
  CurryCheck driver loading, transitive local imports and saved application
  options, accept an empty runtime argument list, read piped commands after
  startup settings, support ``:add`` imports, and implement
  the CPM clock and UTC conversion used for random seeds, binary files,
  and command pipes, including a bidirectional command handle.
- Preserve module path order, saved dependency provenance and ICurry import
  validation; rebuild stale installed and read-only user products privately,
  retain local CPM sources without packages, and validate private rebuild
  provenance under the loaded-module boundary. Saved objects retain their
  signed bytes with dependency side records; direct rewrites, external
  translation keep their resolution scope. Relative paths in front-end options
  are no longer supported because the front end runs in an empty directory
  to preserve module path order; use absolute paths or preprocessors on PATH.
  The front end reports relative paths it cannot find.
- Stop selecting Microsoft ``cl`` from PATH on Windows; it is not
  supported. Use clang-cl (the Visual Studio component "C++ Clang tools
  for Windows").
- Give each interpreter its own runtime module registry; share static runtime
  builtin tables and loaded compiled objects across resets (#184).
  Interpreted reserved importers keep their interpreter's dependencies; compiled
  slots, C++ hot jobs and first-use compilation preserve the selected registry.
  Two constructor classes compare by identity. The work of the LLVM hot tier
  belongs to the interpreter that made it: a reset drops that
  interpreter's queued and posted work, and a step is installed only
  for the attachment it was compiled for.
- Validate reusable products by content and publish complete generations:
  protect cache and JIT mappings, ICurry receipts, image inputs, exported
  files, precompiled headers and tiered adoption; require publication locks.
- Move symbol construction and image runtime snapshots before cache/product
  locking; defer JIT compilation, resolution, cache indexing and publication
  logs, the product-lock helper's own diagnostics, and C++ object compiler,
  stamp and product-cache logs until their enclosing locks release. Collect
  abandoned results and streams without heap waits, save counts in the native
  value pull, and apply posted LLVM steps under the heap gate.

  Still open: property bindings do not apply their heap guards (#195); the
  ``icurry_is_jit`` race with native step/aux writers (#196).

- Serve loaded modules from memory until reset, without product
  snapshots; product-file readers verify the digests recorded at load.
- Library modules follow Curry path order; only runtime builtin module names
  are reserved, allowing CurryCheck's EasyCheck dependency to load.
- Private ``curry``, ``cleancurry`` and ``sprite-frontend`` launchers provide
  the installation paths used by CurryCheck. A test-only CPM index overlay
  permits compatibility testing.
- The ``sprite`` command starts the REPL and accepts CPM command lines,
  version probes, program arguments and ``:save``. The REPL module is
  now ``curry.tools.repl``.
- Implement ``Control.Search.Unsafe.rewriteAll`` and ``rewriteSome`` through
  Sprite's weak native capsules. Outside-variable demands propagate to the
  enclosing search, unlike PAKCS's rejection of outside bindings.
  ``rewriteSome`` consumes only the first answer.

- Implement the two ``ReadShowTerm`` primitives of CPM ``read-legacy`` for
  PAKCS prefix serialization and reading FlatCurry data files.
- Fix a deadlock between LLVM hot compilation and reset or cached function
  resolution by deferring native root and state destruction when the heap
  is busy (#182).
- Implement ``System.IO`` handles and current Python standard streams,
  enabling ``Debug.Trace.traceIO``, plus primitives for the CPM packages ``directory``
  and ``process``. ``exitWith`` raises catchable ``SystemExit`` in the API.
- Cache the C-stack floor once per thread, probing again after a fork.
  In local measurements the direct evaluation entry falls from 172 to 1.2
  microseconds with compiled code and from 914 to 1.4 microseconds with LLVM.
- Mark dictionary types once and test a flag during head normalization.
  With the stack-floor cache also enabled, compiled Fib uses about 4% less
  CPU time (0.0800 to 0.0771 seconds).
- Store union-find parents sparsely, omit repeated pairs from its collector
  log and preserve spare log capacity at a fork. Mergesort uses 0.31 CPU
  seconds per evaluation instead of 0.80 (2.6 times faster); large copies
  over 12 evaluations fall from 70.1 GB to 0.46 GB. Steps, forks and value
  order are unchanged.
- Resolve class defaults at known instance dictionaries during compilation.
  Fib30 with ``<`` drops from 65,285,178 to 18,529,949 steps and from
  1.0524 to 0.3238 CPU seconds (3.3 times faster, medians of five runs).
- Recover Int and Char literal cases as one dispatch on the unboxed value,
  preserving the original equality graph for nonliteral scrutinees.
  Literal-case Fib30 drops from 16,473,032 to 6,731,342 steps and from
  0.2512 to 0.1226 CPU seconds (2.0 times faster, medians of five runs).
- Reuse typed Python terms, copy their graphs for evaluation, and format
  goal text on demand. Warm CPU measurements reduce a small interpreted
  call from 402 to about 270 microseconds and lesson 21's overload call
  from 18.3 to about 4.3 milliseconds. Nested ``Just`` construction is
  linear (#181): a depth-128 chain falls from 2.93 seconds to about
  9 milliseconds.
- Convert ground results in the C++ bindings, preserving Python value types
  and representations. Measured CPU conversion time falls from 7.39 ms to
  11.4 us for 1000 Ints and from 2.18 ms to 2.11 us for a 300-character
  String; lesson 24's complete query falls from 978 us to 635 us.
  Cached expression-symbol tables also remove converter-construction growth
  after repeated parses.
- Add the qualified-name primitive registry and the primitives of
  ``Curry.Compiler.Distribution``, ``System.CPUTime``, ``System.Environment``
  and ``Data.IORef``, including registered Python implementations for process
  arguments, the program name and hostname.
- Implement the nine ``System.IO.Unsafe`` primitives, including
  configuration-sensitive variable observations, arbitrary term read/show,
  and ``spawnConstraint`` with the suspension rule of ``&``.
- Every module of the Curry library ships compiled. An external function
  without a primitive in the runtime raises ``not implemented`` at its call;
  before, eight modules failed at import.
- The front end uses ``C.UTF-8`` when the selected locale is not UTF-8,
  so non-ASCII Curry source also compiles under C and POSIX locales.
- Local CPM projects add their source directories and installed packages
  to ``curry.path`` after ``CURRYPATH`` and before the installed library;
  ``SPRITE_CPM_PATH=0`` disables discovery.
- Windows: Sprite discovers Visual Studio with ``vswhere`` and captures
  the developer environment of ``vcvars64.bat`` for clang-cl. AOT builds,
  the C++ JIT and saved-program launchers no longer need a developer prompt.

- ``curry.solve`` reports every held variable used in the goal, including
  unnamed variables under display names such as ``_a``.

- The JIT compiles interpreted functions through LLVM (``llvmlite``, the
  new extra ``"curry[jit]"``) or the C++ compiler. ``jit`` selects
  ``off``, ``eager`` or ``hot`` (default); ``jit_backend`` selects
  ``auto``, ``llvm`` or ``cxx``. Hot swaps run at a scheduler safepoint.
  Without a backend the process says so once in its log, at INFO. Every
  wheel carries the bitcode of the JIT helpers, which the distributions
  gate requires.
  ``interpret:tiered`` is retired; ``interpret:new`` is the default
  on every platform and current ahead-of-time objects still load. A
  background compile of the C++ backend whose thread cannot start (a
  limit on the tasks of the user) is reported as a failed compile; the
  module stays interpreted and the evaluation goes on.
- The cached code of a function links at its first call, from one native
  object per function in the envelope; a start reads the index alone. CI
  fills the library's cache in one job (``SPRITE_STAGE_JIT_CACHE=0`` skips
  the fill of a stage).
- The LLVM cache uses smaller module-local symbols and per-function zlib
  payloads (``SPRTJIT5``). Cached calls can resolve between hot optimizer
  batches; pinned cache files close after resolution or image detach.
- LLVM JIT batches persist as relocatable ``.jit`` objects beside module
  images, resolve on first use on a warm start and use
  ``SPRITE_JIT_CACHE`` for read-only products. Local stages fill the library
  cache; wheels omit machine-specific objects.
- Windows: the LLVM JIT persists per-function native objects and links them
  on first use in later runs. Readers pin the old cache generation while
  another process publishes its replacement.

- Module images replace module JSON products. Translation and C++ emission
  read ICurry text; read-only directories and text modules use private images.
  ``sprite-make --image`` is the default target; the JSON options are removed.
- Image preparation constructs imported optimizer declarations on demand.
  In a local three-run comparison, warm compile CPU medians fell from
  0.302 to 0.282 s for Fib, 0.357 to 0.340 s for QueensSet, and 0.307 to
  0.264 s for an expression (about 5 to 14 percent); image bodies and
  optimization remain enabled.

- Windows: the runtime and the bindings build with clang-cl, and so do the
  generated modules, as DLLs, ahead of time and in the hot and eager C++
  tiers; ``interpret`` defaults to ``new`` on every platform. A load maps
  the canonical DLL, so a read-only installation imports compiled modules;
  a publication retires a mapped DLL under a generation name, and the
  stage and the wheel gates reject such files. A saved program
  (``curry.save(main=...)``) is a small native launcher that runs the
  program with Python. It uses the saving interpreter,
  falls back to ``python`` on PATH if needed and has no runtime DLL
  dependency. Wheels support Windows x64 and CPython 3.11 to
  3.15, including free-threaded 3.14t, and ship the compiled library and
  the C and C++ runtime libraries of Visual Studio. The front end's
  Windows wheel, ``curry-frontend`` 3.1.0.post2, is on PyPI since
  2026-10-31.
- A user module named like any module of the installed library is refused
  at import with a message that names both files (#168). A
  lifted non-linear functional pattern no longer answers where PAKCS and
  KiCS2 give no value (#169).
- Set functions keep the call-time sharing of a caller whose choice escapes
  a capsule: the shortcut that took the side of such a choice through a
  private copy of the spine is gone and the entry of a capsule no longer
  copies the state behind a set guard; the two-block search of the
  tutorial's betterblocks solver finishes with its six solutions (#172).
- Non-linear functional patterns: the non-strict unification linearizes
  the repeated variables of a pattern and checks them by strict equality
  after the match, as PAKCS does, so ``isJust justZero`` of the PAKCS test
  suite answers where it did not finish before (#165).
- A module is translated once into a binary image that the C++ runtime
  reads directly, with the optimizer passes run at translation time: the
  interpreted start of the Prelude falls from 0.73 s to 0.04 s. The images
  of the library are products of the stage and ship in the wheels; an
  installation whose directory is read-only uses a private image;
  compiled products carry receipts of the translation that made them
  (#175).
- The second backend of the JIT is named for what it is: the value ``cxx``
  of ``jit_backend`` (``gxx`` before) compiles the generated C++ of a module
  with the C++ compiler of the installation, g++ or clang++ and the docs
  say "the C++ compiler" where any compiler serves.
- Background compiles no longer fail in a process that interpreted the
  Prelude: library modules run from the installation's objects.
  ``sprite-exec --stats`` waits for background C++ compiles, so a compile
  warning precedes its line.
- A value binding of a big integer keeps its payload across a collection
  (#176); a compiled module reloaded after a reset runs its compiled steps
  (#177); a failed system-library check at import raises ``ImportError``
  with the reason instead of exiting silently (#174).
- ``SPRITE_LOG_FILE`` and ``SPRITE_LOG_LEVEL`` configure a handler on the
  logger ``curry``, which keeps its ``NullHandler`` without them; at INFO
  the package logs its own decisions: how each module runs and why, the
  background compiles, the caches, the front end's runs.
- The README and the documentation state the ways Curry code runs:
  compiled ahead of time, embedded, interpreted or compiled just in time.

0.9.0a2 (2026-10-27)
====================

- The distribution is named ``curry`` on PyPI: ``pip install --pre curry``
  (the flag while Sprite is in alpha).
  The name ``currylang`` of the first alpha is retired; the import name
  was ``curry`` from the start.
- Wheels for macOS 15 or newer on arm64 and x86-64, beside the Linux
  wheels; the Curry front end 3.1.0 ships for both as ``curry-frontend``
  3.1.0.post1.
- The current tools are the default: the Curry front end 3.1.0 (the
  package ``curry-frontend`` 3.1.0) with the ``base`` library 3.4.0 of
  PAKCS 3.10.0.  The pair of front end 2.0.0
  and PAKCS 3.4.1 remains accepted.
- The source distribution builds without a Curry front end: the pinned
  products of the library ship with it.
- Unbounded integers: an ``Int`` that overflows the machine word
  promotes to a big integer.
- The Curry preprocessor ``currypp`` is an optional tool found on PATH.
- The background compile of the C++ compiler backend writes its products beside a source only when the
  compile is done, so a removed directory never holds half-written files
  (#173).  The runtime compiles without strict aliasing (#170).
- Set functions: #133, #134, #139 and #171 fixed.
- A benchmark harness with a community suite of Curry programs.
- The logo: a burst of dust beside the name.

0.9.0a1 (2026-10-24)
====================

The first public alpha, as ``currylang``: Linux wheels for x86-64 and
aarch64 (glibc 2.28 or newer) and CPython 3.11 to 3.15, the free-threaded
3.14 included; the C++ runtime alone, the Python backend having been
removed; the Curry front end 2.0.0 as the separate package
``curry-frontend``.
