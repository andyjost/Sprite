===============
Developer Notes
===============

This page holds the facts a developer of Sprite needs and a user does not.

.. toctree::
   :maxdepth: 1

   DeveloperNotes/SetFunctionGuarantee

Value conversion
================

Results first use the bindings' native converter for normal-form Ints
(including big integers), Floats, Chars, Bools, lists, tuples and unit.
An explicit stack traverses these values while holding the GIL and runtime
heap gate. Static element types preserve the ``[Char]`` to ``str`` rule,
including empty Strings; without a known element type, only a nonempty list
of Chars becomes a String. Unsupported subterms, including user constructors,
functions, free variables and partial lists, use the Python ``ToPython``
converter. ``ToPython(native=False)`` forces that reference path for parity
tests. Expression-symbol tables are shared within a session and invalidated
when a module is loaded or parsed, and at reset.

Logging
========

The logging variables are in :doc:`CommandLineInterface/EnvironmentVariables`.
The package logger is ``curry``; modules use ``logging.getLogger(__name__)``.
Configuration happens once at import. Keep messages at module and toolchain
decision sites, with the module name first and guard expensive diagnostic
work with ``logger.isEnabledFor``. Evaluation steps and graph nodes do not
emit records.

.. _free-threaded-audit:

Free-threaded Python
====================

The bindings opt in with ``pybind11::mod_gil_not_used()`` (pybind11 3.1.0). The supported C++ API permits threads to import modules,
build terms, evaluate and consume separate ``Results`` objects concurrently. The runtime
serializes its process-wide heap: two evaluations still step one at a time
per heap, while Python work outside native metadata/heap operations can run
in parallel on a free-threaded interpreter. Curry evaluations are serialized.

Process fork is supported only while no evaluation, compilation, JIT work
or native handle operation is in flight in any thread; hot requests for the active
backend count continuously from enqueue through completion or discard, including
after dequeue, while unarmed C++ functions create no LLVM request.
Python and native preparation hooks record activity before the fork;
a busy child raises ``curry.exceptions.ForkError`` on subsequent Sprite
calls, including the return from a callback into an interrupted evaluation;
if only the large-stack worker survives, it attempts to report ``ForkError`` to
standard error with a one-second child-local exit alarm and exits with status 1
without entering inherited worker state or changing shared descriptor flags.
An idle child abandons inherited workers, jobs, compiler PIDs, locks and
ticker state and starts its own state as needed.
Child exit and collection never wait on inherited work, signal the parent's
compiler group or remove the parent's temporary module directories.
Completed executable mappings remain retained without entering or destroying
their inherited compiler owners.
Inherited nonstandard file handles must be reopened in the child.
Buffered command close, flush, seek and write run unmasked immediately after
a native ownership check, so a signal handler that forks during a blocking
operation and returns in the child can let that operation retry there.

The bindings release the GIL while the runtime steps or waits, take it
for Python callbacks and conversion and poll signals while they wait.  A
deep goal starts on the caller's thread; when an unwind and a retry make
no progress, it continues on a retained worker with a large stack
reservation (the flag ``worker_stack``, 1 GiB by default; ``None``
disables the escalation), and a refused reservation halves down to 64
MiB.  ``stack_limit`` bounds the caller's stack.

The platform probes the caller's stack floor once per thread and caches even
an unavailable result. POSIX cache entries also carry the process ID, so a
forked child probes again. On Linux each entry also checks the soft stack
limit with getrlimit and re-probes when it changes, because the main thread's
floor follows that limit. Each runtime entry reads this cache before applying
the existing stack-limit clamp and safety margin; worker reservations keep
their separate accounting.

``PYTHON_GIL`` belongs to the user. Package children inherit its presence or
absence and its value. The 3.14t CI lane runs the unit suites with
``PYTHON_GIL=0`` and the concurrency suite again with the variable absent;
the suite checks the actual GIL state after importing the extension.

The table inventories shared state audited on 2026-10-18 in the Python
API. It excludes the JIT modules added on 2026-10-30. The heap gate is the
lock that serializes access to the process-wide heap. A native metadata
transaction groups C++ operations and registry publication under that gate.
The trap is the first call of a function whose code is not yet materialized.
Deep evaluations can continue on a worker with a larger stack. Python
builders, converters, parsers and compiler instances keep their working
state private to each operation. Published type descriptions, compiler
specification tables and constants are immutable by convention. Direct
mutation of private/raw backend structures is not an additional concurrent
API. Tests run on the ordinary interpreter too; its GIL cannot establish
absence of races with the GIL disabled.

Audit of shared state
---------------------

.. list-table::
   :header-rows: 1
   :widths: 20 30 50

   * - State
     - Location (under ``src/python``)
     - Protection

   * - Singleton and hard reload
     - ``__init__.py; interpreter.__init__``
     - Public functions resolve the interpreter once per call; flags/modules are live read-only views. Hard reload retires/publishes under a native metadata transaction and passes flags explicitly, without changing the environment. Initial imports use Python import serialization.

   * - Session, reset and flags
     - ``interpreter/{__init__,session,flags}.py``
     - Reset native/publication phases use the existing heap gate, with tiered waits outside. Settings are validated privately and published as a new dict. Session tokens enforce the stale rule. FLAG_INFO/defaulting tables are immutable after initialization.

   * - Paths and streams
     - ``interpreter/session.py; config.py; toolchain/_system.py``
     - Imports take path snapshots. Literate-source scope and child CURRYPATH are ContextVars; subprocesses get copied environments. The public path list retains its API. Stream references publish by assignment; Python stream objects provide their own I/O synchronization.

   * - Module registry and packages
     - ``interpreter/import_/``
     - Dependencies prepare outside the native metadata phase. A context-local provisional registry supports recursive symbol resolution. Under the heap gate, construction rechecks the session and existing module and publishes a complete canonical module; only the registry/parent update uses the short interpreter lock. Code generation keeps only its bootstrap module private and preserves real dependency imports.

   * - Python import hook
     - ``lib/__init__.py; interpreter/session.py``
     - A short hook-registry lock tracks names/deduplicates hooks. Python owns sys.modules publication. Reset snapshots tracked names and acquires each Python module-name lock before eviction, without holding the heap or a Sprite mutex while waiting.

   * - Anonymous names and expression keepalive
     - ``interpreter/compile.py``
     - A small counter lock allocates process-unique names. Registry removal and keepalive append use the interpreter metadata lock; no native call or evaluation is inside that lock. Reset retires the session under the heap gate.

   * - Backend instances and retired libraries
     - ``backends/__init__.py; backends/cxx/interface.py``
     - Construct backends outside the singleton lock and publish with setdefault. Retirement runs in native session transactions; the retained-library list is append-only under that gate. Backend objects are stateless after construction.

   * - Native object loader
     - ``backends/cxx/loader.py``
     - Dependency imports and background waits precede the native metadata transaction. File identity/stamp is rechecked after imports and at native entry; changed products retry. Registry checks/open/adoption/publication share heap ownership. No Python loader lock spans a native wait.

   * - Tiered state
     - ``backends/cxx/tiered.py``
     - Native metadata transactions serialize these updates with their native operations. Job waits remain outside transactions and poll between bounded waits. Temporary names share the gate. No Python mutex transfers to the large-stack worker.

   * - First-use materialization and bytecode
     - ``backends/cxx/materialize.py``
     - Materialization and pending-registry operations use heap metadata transactions. The trap already owns the heap through compilation/adoption; lazy first-use semantics remain. BYTECODE values are complete before publication and read by a single dictionary lookup; published bytecode is immutable.

   * - Product locks
     - ``toolchain/_productlock.py``
     - Per-path RLock ownership plus flock; recursion is thread-local. Registry entries are reference-counted while in use. Fork callbacks close inherited descriptors and reset locks; unwinding an inherited context does not release a parent lock. Failure to open or acquire the process lock refuses publication.

   * - Generated source and objects
     - ``toolchain/_makecurry.py; backends/{generic,cxx}/toolchain.py; materialize.py``
     - Import/render/link-command preparation happens before the file lock. Sources, objects and stamps publish through unique temporary names and rename. A contender accepts a current product another producer published. Plans advance their own pipeline instead of reselecting stale later products between stages. A reader rechecks identity/stamp after importing dependencies.

   * - Product cache and pruning
     - ``toolchain/_productcache.py``
     - Entries are immutable, first-producer-wins directories published by rename. A thread/process lock beside the cache root covers store/restore/prune; restore pins the entry for placement. A separate counter lock protects updates/resets. Forced rebuilds still replace local products, retaining a published cache entry of the same content key.

   * - Creation permissions
     - ``cache.py; toolchain/_productcache.py``
     - Exclusive temporary-file creation with mode 0666 and directory creation with mode 0777 obey the real umask without changing it. Native products and PCH files use unique temporary names.

   * - SQLite and source memo
     - ``cache.py``
     - Thread-local connections and a reset generation; in-progress transaction slots retain their connection. Slots are local to their creating toolchain transaction/thread. A memo RLock protects pure memo construction and counters. SourceInfo objects are read-only snapshots.

   * - Configuration lazy values
     - ``config.py``
     - A configuration RLock covers initialization and path reset; currypath returns a copied list. Published scalars are immutable. No native heap entry occurs under the config lock.

   * - Signature tables and interfaces
     - ``typecheck/sigtable.py; exprtype.py``
     - Interface-cache/decode locks and a per-table RLock protect publication. Resolve module names and native symbol tags before taking the table lock. Weak callbacks remove matching entries under the same lock. Returned instance maps are snapshots; schemes/decoded declarations/synonyms are read-only after publication.

   * - Type records and symbol maps
     - ``typecheck/builder.py; terms.py``
     - Resolve native node identity outside the record lock; protect record updates/weak callbacks. Interpreter publication creates one record. Symbol maps build from one registry snapshot and publish a complete tuple/map. Type-variable ids use a counter lock; inference/unification cells are private to each problem.

   * - Module wrappers and constructor classes
     - ``objects/terms.py; classes.py``
     - ModuleInfo cache locks cover cache inspection and session-checked publication. Native term construction and nullary computation copies run after releasing the lock. Classes/fields finish before module publication and are immutable for that session. Raw-symbol selection remains a ContextVar.

   * - Shared free variables and iterator payloads
     - ``expressions.py; typecheck/builder.py; objects/terms.py``
     - Shared node/owner publish as one tuple; node check/create and external-freevar counters use native metadata transactions. A marker lock commits compatible inferred types with pure unification. Cursor weak-registry updates/callbacks have their own lock. IteratorSource buffers/cursor consumption run in serialized C++ Python-generator callbacks under the heap gate; conversion state belongs to one evaluation.

   * - Results and Stream
     - ``objects/results.py; interpreter/eval.py``
     - A short per-iterator lock claims a busy flag, released before stepping/callbacks; overlapping use keeps Python generators' existing ValueError behavior. Cleanup runs under that claim. Deferred results/streams check their creation session before starting and on both sides of each native step. Separate results can be consumed concurrently.

   * - Evaluation statistics
     - ``backends/generic/eval/evaluator.py; interpreter/stats.py``
     - A totals lock covers Python counters/weak registry and its version. Native counter reads happen outside the lock; version changes retry the snapshot. The native value/event pull saves counts in its existing heap section, including completion and errors; generator closure publishes that Python snapshot without entering the heap. Direct single_step accounting remains supported. Returned stats are private snapshots, not a global pause of all activity.

   * - Compilation time, warnings and parser caches
     - ``toolchain/_makecurry.py; _curry2icurry.py; flat2icurry/interfaces.py; backends/cxx/toolchain.py``
     - Thread-local compile nesting/start with locked accumulation. Short locks cover rewrite statistics/warnings and compiler warning sets. FlatCurry caches publish complete read-only trees with setdefault; finder instances are private. PCH files publish atomically with unique names; digest lru_caches use standard-library synchronization.

   * - Temporary directories and dispatch/type factories
     - ``toolchain/_str2module.py; utility/{visitation,proptree}.py``
     - Directory snapshots and updates share a short lock. Dynamic class factories have registry locks. Dispatch ordering computes from a handler snapshot outside its lock and publishes an immutable tuple only if the registered types still match; handlers run after releasing locks.

   * - Binding trap hook
     - ``backends/cxx/curryrtbindings/module.cpp``
     - set_trap_hook already uses heap_access; invocation already runs under the locked rewrite step. Retain a local callable reference across reentrant replacement. Its process-lifetime storage intentionally avoids Python teardown destruction; this is not a subinterpreter opt-in.

   * - Binding literals, constants and graph lifetime
     - ``backends/cxx/curryrtbindings/{icurry,graph,dynload,tiered}.cpp; heap.hpp``
     - Literal maps are accessed under icurry_attach heap_access; small literal/opcode/constants initialize before module publication and then stay immutable. Existing heap_access, HeapScope, rooting and HeapDeleter cover graph/native lifetime and return conversion. Callbacks attach thread state; waits/steps detach it. The runtime lock is unchanged.

File publication and lock order
-------------------------------

First use remains lazy: a trapped function compiles when it is first called,
and unused functions do not move compilation failures earlier. Image and object
publication prepare runtime facts before product locking. Importing
dependencies, materializing native
symbols, snapshotting imported constructor tags and registered primitive names
for image, stamp and cache checks, rendering source and preparing the linker
command/environment precede the file-production lock. Locked image checks, ABI
checks and cache stores use those snapshots rather than reading runtime
metadata again. The native object-publication binding performs file operations
without taking the heap gate. The lock covers only producing/rechecking/publishing
files. A producer writes a unique temporary name and publishes by rename;
another producer that finds a current published product takes it. Failed
compilation retains the previous published object and stamp. Publication
invalidates the old stamp, renames the completed object, then publishes its
new stamp; a missing stamp makes the object stale.
Restoring a cached object follows the same order. Exporting a product with
``sprite-make -o`` copies to a unique sibling and publishes by rename, including the Windows object
publication operation for native objects. An exported canonical object loses
its old stamp before replacement and must be certified by a subsequent build.
The ICurry sidecar, generated C++ and ABI stamp record imported interface
digests (and imported ICurry for C++ inlining), so changed imports make
the corresponding products stale too.
Sprite does not coordinate two builds of one module that run at the same
time, including builds of different source revisions; run one build of a
module at a time.

A reader checks a product before importing its dependencies and rechecks
its file identity/stamp afterward, retrying if a producer replaced it.
Restore similarly releases file locks before consulting interpreter/native
state. Cache entries are immutable and first-producer-wins; a separate
thread/process lock pins store/restore/prune operations. Lock order there
is module product lock, then cache-root lock. Cache-root file operations do not directly import
interpreter modules or enter the native heap. An external deletion of an
entire cache is handled as a miss/I/O failure, as before.
Each compiled-cache entry includes a versioned manifest with the size and
SHA-256 of every member. Restore verifies the requested members before
placing anything; corrupt entries miss and a later store replaces them.
Restoration preserves timestamps: validated pipeline order selects products.

The ICurry completion receipt (``M.icy.source``) is a versioned JSON record
of the Curry source digest and the digests of ICurry, both interfaces and
the import receipt. A producer removes the previous completion receipt
before replacing any member and publishes the new receipt last. A reader
rejects a missing receipt or any mismatched member, including after a source
revert. Within one load, readers reuse completion checks while the device,
inode, size and modification time of every input stay unchanged; that memo
is discarded when the load ends. Pinned installed-library products retain their
existing receipts; verified pins copied into private compile jobs receive a local
completion manifest.
When an unloaded import's front-end interfaces disagree with Sprite's copies
beside ``.icy``, direct conversion does not reconcile them and can produce
ICurry that Sprite's reader rejects as stale. One way to create the
disagreement is to run the front end on changed source and then restore the
source with its old timestamp; that timestamp limit is shared with the front
end and PAKCS (#419).

The ICurry cache keys a compile by the source and dependency inputs before
and after it, refusing storage when an existing input differs; only previously
missing interfaces may enter the resulting key. An edit reverted while the
compile runs is outside the rules.
An edit during a load or a compile that keeps the file's size and modification
time is outside the rules.
Import scanning shares the comment-aware header tokenizer, including comments
between import tokens.

Spaced positioned paths use the longest existing candidate found within 64
probes per line; relative candidates resolve from the reader's working
directory. Missing files, another working directory or budget exhaustion
can leave only the whitespace-free suffix protected during replay. An
unresolved spaced header alone does not make a report cacheable; another
recognized header can admit the whole report, subject to the missing-import
veto. Quoted positioned headers are not recognized: the front end prints
positioned headers without enclosing quotes.

The directory mutex guards the process's directory of private copies,
including verification and copying of a module's dependency closure and
the loaded generation's object record, which ``acquire_object`` publishes
whole under it. The heap or a product lock may precede the directory mutex;
the directory mutex may precede the configuration lock. No heap wait or
product-lock acquisition occurs under the directory mutex. It is a tracked
lock: a public entry on the thread holding it raises ``curry.ReentrancyError``
without waiting. The mutex is recursive: ``_copy_inputs`` calls ``_tmpdir``
while holding it. A fork child gets a new mutex and allocates its own
directory on first use.

A reader copies an interpreter's module registry in one call before iterating
over it. An import on another thread can add a module during the read;
iterating the live registry can raise on a free-threaded build.

The trap hook already holds the heap and may take a product lock. These
publication paths avoid the reverse order. Python interpreter/cache/counter mutexes are short
metadata locks: no such mutex is held while waiting for the native heap or
evaluating. Native metadata transactions acquire the existing heap gate first
and group the associated native operations and registry publication. Dependency
preparation and job waits are kept outside those transactions. Evaluation
itself is never enclosed in a Python mutex or a metadata transaction. The
large-stack worker therefore requires no Python lock ownership transfer.

JIT compilation, cached-function resolution, cache indexing and publication
enqueue log records in one ordered queue per thread under their existing
locks. The product-lock helper's own
diagnostics and the C++ object compiler, stamp and product-cache diagnostics
join that queue immediately, as do front-end conversion and ICurry-cache
diagnostics. The outer holder emits after releasing its
product and JIT locks, including on exceptional exits. The Python binding that
applies posted LLVM steps takes the heap gate before changing a step pointer.

Native binding methods acquire and record Sprite mutex ownership, or release
and clear it, without running Python between those steps; native context entry
rolls back acquisition if dispatching a pending signal raises, and the
caller records the large-stack worker handoff until ownership returns.
One shared native entry check rejects a busy fork child with ``curry.ForkError``
first, then raises ``curry.ReentrancyError`` for a host call into
Sprite under that boundary through package functions, interpreter methods or
public objects, and also prevents a native heap wait under it.
Signal polling enters the same boundary, so signal handlers cannot wait for
the evaluation they interrupted.
Heap ownership alone permits reentry, preserving Python primitive callbacks
that evaluate terms.
Internal calls use explicit unchecked lookups and implementations, following
the existing lock order without an ambient exemption for public entries.
An outermost release enters Python only with queued records and emits that
snapshot in FIFO order even on exceptional exit, then raises the first handler
exception (including ``SystemExit``) with a body exception as its context;
records generated during emission are suppressed and their count is written
directly to standard error, bypassing logging handlers so the drain terminates.

Open items: property bindings do not apply the custom ``heap_access`` precall
guard because pybind11 constructs getters before processing their attributes
(#195); the constructor-tag test substitutes an explicitly guarded descriptor
hook. The ``icurry_is_jit`` race with native step/aux writers also remains open
(#196); guarding posted swaps alone does not synchronize those readers and
writers.

``tests/unit_heap_edges.py`` forces symbol-cache/heap and product-lock/heap
inversions, abandoned-result/stream collection under the JIT lock, and a
logging handler that reenters evaluation.

Regression coverage is in ``tests/unit_free_threading.py``: complete module
publication, concurrent imports/builds/consumption, cross-thread reset and
staleness, Python import-hook eviction, two-process/two-thread cache writes,
thread-owned product locks, a forced producer under a reader and a trapped
first use while another producer prepares native imports. Existing
``unit_evaluation_lock.py`` and ``unit_issue153.py`` cover reentrant callbacks
and the worker handoff.

Windows object publication
--------------------------

A load maps the canonical object directly, in a read-only installation as
well. Under the product lock, Windows first tries to replace the canonical
DLL directly. On access-denied or sharing-violation errors it renames the
existing DLL to ``<Module>.dll.old-<pid>-<counter>`` before replacing the
canonical name. The next publication collects generations owned by exited
processes and keeps those of live processes. An owner that cannot be opened
(for example, access denied) conservatively counts as alive. A load creates
no file. The regression switch ``SPRITE_TEST_WINDOWS_PUBLICATION=1`` forces
the retirement protocol, including on POSIX; it does not change loading.
Readers retry a failed open when the product snapshot changed, with at most
three attempts. Tiered publication tries the product lock without blocking;
a busy lock leaves the private object in use and the publication to the
holder of the lock.
A later load of identical bytes reuses the first mapping on either platform.
A changed object for that module name is refused before another mapping.
A background compile uses its completed private object for the first mapping,
even after publishing a copy for later processes. For a name already mapped,
it reuses the first object only when its bytes or build recipe match.
This pins the checked object through adoption when another producer replaces
the canonical pathname. It never publishes
over a mapped canonical object. Attached images also retain their files;
a replacement image uses a fresh private source generation.
The tests cover mapped readers, collection of live and dead generations and
read-only products. Neither a generation nor an old private ``.tiered`` copy
may appear in a staged library or a wheel.

The failure test of rule N
==========================

The failure half of the whole-cell read of N is implemented: ``RuntimeState::procN`` tests the tags of all direct successors
of a constructor cell before the scan descends, including
when a step returns a constructor at the cursor.  The existing
``inspect::fwd_chain_target`` dereferences transparent forwarding chains:
each successor denotes the shared cell at the end of its chain, as in the
whole-cell entry test.  A failure tag returns
``T_FAIL``, recording the failure for an enclosing capsule; ``procD_loop``
drops the configuration without overwriting a shared cell.  Each constructor
visit costs one pass over its direct successors and their forward chains,
with no recursion, allocation, descent into constructors or evaluation of
guards or functions.  Choices are still pull-tabbed only at the scan cursor
(N.2) and the one-step rule is unchanged.  Compiled functions and the ICurry
interpreter (``icurry_step``) share this normalization loop.  ``CursorFail``
tests this failure half and exhausts with no value on both routes.  The
constraint half of the whole-cell read is not implemented.  Its regression program ``CursorBeta`` asserts exactly
``Pair True True`` and termination on both routes, as expected failures:
it yields that answer without exhausting because its second field is a live
``_StrictConstraint`` (``T_CONSTR``) behind a forward chain, which only the
cursor lifts.  Processing it before descent would require position
bookkeeping, a constructor spine copy and a constraint lift in ``procN``;
that rule is not implemented here.

The checker mode
================

The interpreter flag ``checker`` (off by default) checks runtime
invariants of the Fair Scheme. It preserves the program's steps, values
and counters, but costs time and memory: flagged cells stay alive for the
life of an evaluation. Every hook tests whether the checker is enabled.

A violation raises ``curry.backends.cxx.curryrtbindings.InvariantViolation``,
an ``AssertionError`` whose message names the invariant, event,
configuration, identifiers and goal position. Under ``sprite-exec``,
``SPRITE_DEBUG=1`` exposes the full report::

    SPRITE_DEBUG=1 SPRITE_INTERPRETER_FLAGS=checker:true sprite-exec Peano.curry

The checker tests these properties:

* At a fork, each decided identifier agrees with the root of its group.
* A fork preserves its parent's decisions and records its own choice.
* At a yield, the value has no reachable choice, function, failure,
  constraint or bound variable outside excluded generator and function
  argument subgraphs.
* Variable groups have one root binding and no cyclic generator instance.
* Merging two bound groups guards the discarded binding with strict equality.
* Dispatch and failure drops leave shared cells unchanged.
* Equality narrows a free variable against a constructor; two free
  variables produce a constraint.
* Escapes split queues consistently and involve argument-derived choices.
* A pull-tab copies its spine and preserves the choice identifier.
* Each variable has one generator, with its identifier at the root.
* Instantiation and private spine copies preserve the values seen by
  every compatible configuration.
* Cells created at a flagged redex inherit its argument-derived flags.
* A demand for head normal form follows a case in the function's
  definitional tree and a failure comes from a permitted leaf.

Comparisons and flag propagation have bounded walks. An event over its
budget is counted and the affected checks are suppressed. Constraint
lifts, schedule replay and private copies of set-function capsules are
not checked. Built-in functions have no definitional tree and are not
checked for the last property.

For definitional-tree checks, use ``checker:true,interpret:all``. A tree
reconstructed from bytecode stays available when the C++ backend of the
JIT later swaps that function to compiled code. Functions first called
after that swap have no bytecode and cannot acquire a tree. LLVM swaps
retain bytecode and its tree. Objects loaded ahead of time have no tree;
the other invariants still apply.

On an empty capsule queue, deferred failure is reported exactly when the
capsule produced no value and recorded an outside failure, regardless of
inside failures. Otherwise the set stands, possibly empty. The checker
records inside failures for diagnostics.

``src/curryrt/checker.hpp`` and ``checker.cpp`` document the hooks.
``tests/unit_cxx_checker.py`` runs known-good programs under the checker,
compiled and interpreted and provokes one violation per check through
``curryrtbindings.checker_debug_*``.
``curryrtbindings.checker_counts`` reports the event counts.

The ICurry optimizer
====================

Optimization runs after translation, before C++ or bytecode generation;
the translator's ICurry oracle text is unchanged. Small expressions and
known-constructor selectors are inlined under the rules in
``icurry/analysis/inlining.py``.

A class default at a closed instance dictionary can expand beyond the
ordinary expression budget, up to the case limit. A closed instance thunk
has no captured value arguments and stays visible across repeated uses.
Both method and superclass selectors then resolve to the implementation.
Conditional helpers that still carry a known dictionary get a local
specialization with that dictionary substituted. Unknown dictionary
parameters retain runtime dispatch. The same rule resolves Int, Char and
Float defaults, without changing the Prelude. Data arguments still follow
the inliner's sharing rule, and conditional method bodies retain their
lazy branches. Compiled import summaries retain the original bodies.

The literal-switch pass recovers an ``ICaseLit`` from equality tests on one
variable followed by lifted Boolean cases. C++ and LLVM dispatch on the
unboxed value; the interpreter uses one ``CASE_LIT`` instruction. The
original equality chain is retained in a final ``ILitBranch`` with no
literal. A head-normal-form probe evaluates function calls but leaves choices,
free variables, guards and constraints in place. Nonliteral heads enter the
original chain, preserving its choice graph and answer order. Guards already
crossed by argument indexing also select this fallback. Private copies
of the lifted helpers keep that chain available without switch recovery.
Ordinary ICurry literal cases retain their narrowing behavior. Big Int
literals keep arbitrary-precision comparison, and a big value falls through
a switch whose literals all fit in a machine word.

Switch recovery requires a successor path from the redex. Locally built
nodes and free variables use one dispatch helper that supplies such a path,
capturing references so that it preserves sharing.

Image version 10 encodes fallback, rigidity and the literal probe in bits
7, 8 and 9 of the ``CASE_LIT`` kind word. Bit 7 adds a literal-miss target;
bit 9 adds a separate final target for nonliteral heads. Generated C++ format 26 invalidates older optimization
products. These versions also invalidate cached LLVM code through its
existing image and runtime keys.

The depth bounds of the toolchain
=================================

The Curry-to-ICurry translation and the expression walks of the import
use explicit stacks. A literal list of 10800 elements imports and runs
under ``interpret:new`` (``tests/unit_curry2icurry.py``,
``TestDeepExpressions``). Two bounds remain:

* The small JSON codec used for summaries recurses in C. Above about
  12000 nesting levels it can overflow the C stack (``RecursionError``).
  The ``utility.maxrecursion`` context manager raises the Python recursion
  limit to 16384; it does not raise this C-stack bound.
* Case lifting is quadratic in a chain of nested if-then-else expressions.
  The monadic analysis also follows the resulting chain recursively.

Compile error notes
===================

``CompileError`` retains the original diagnostic in ``report``, exposes its
source position as ``line`` and ``column``, and attaches diagnostic blocks as
exception notes. Ordinary path shortening in notes stops at whitespace after
a known directory prefix.

Notes additionally shorten selected existing spaced paths under known
directory prefixes. Ordinary prefix substitution remains, including
prefixes containing spaces; missing paths with spaces beyond that prefix
retain the earlier limitation.

Unbounded integers
==================

Curry ``Int`` is unbounded. The existing two-word inline Int node holds
signed 64-bit values. Arithmetic keeps the checked inline fast path and
promotes overflow to a BigInt node. Every result that fits the inline range
is demoted, including the negative endpoint. Comparisons and constraints
therefore have a canonical representation for each value.

A BigInt node owns immutable libtommath storage outside the GC heap. Heap
nodes register a finalizer with either collector; copies of immutable
integer values share their node. Module constants live in the literal
arena for the process lifetime. The runtime privately links the public
domain libtommath 1.3.0 sources from ``extern/libtommath``; generated code
and installed headers do not depend on its headers. Its origin is
https://github.com/libtom/libtommath and its license is in
``extern/libtommath/LICENSE``.

Integer literals beyond the inline range are stored as decimal strings in
image constants and constructed when the module loads. The compiler and the
ICurry interpreter use the same canonical runtime factory. Python values
use decimal conversion at the boundary to preserve every digit.

Constraint classes
==================

The union-find parent table is sparse: an absent identifier denotes a
singleton, and unions create entries for their roots. Weighted union and
path halving retain the previous representative rules, including the
historical doubling of a root's weight on a repeated equality. That weight
affects later root choices and must not be replaced by class cardinality.
A fork shares its constraint store until the first write,
which copies only the participating identifiers and preserves spare capacity
in the endpoint log. Storage no longer follows the process-wide identifier
counter. The log contains the endpoints of real unions in insertion order;
every member of a non-singleton class occurs in it, so the collector and
invariant checker still visit all retained free variables.

Loaded modules and their files
==============================

An interpreter serves a loaded module from memory until reset.
It retains the interface bytes, loaded ICurry and runtime image, source
provenance and product digests read at load, and references to its imports.
Loading creates no product snapshots. Optimizer summaries and import
fingerprints use the loaded declarations and recorded digests, including
the object digest for a source-free object.

Editing or rebuilding a loaded module's files does not change the loaded
module. After reset, a source import reads the changed files. If the process
has mapped a different compiled object for that name, ``interpret:new`` uses
the current image and ``interpret:off`` raises ``LoadError``. A new process
can load the rebuilt object.
Importers and runtime paths do not write the installation, except for the
documented LLVM cache slot beside its attached image. Inlining uses the
loaded bodies. Tools that need product files verify their digests against
the load record. Inspection and saved-program reconstruction
refuse changed products
with an error naming the module and asking for reset and import again. Background compilation
skips a module with changed inputs, logs one INFO message and leaves it
interpreted. Compile jobs and importer private rebuilds create files in the
background compiler's temporary root.

A writable development installation also accepts explicit ``sprite-make``
refreshes when all prerequisite products are in place, and its precompiled
header goes in the include directory. These are deliberate writers.
Importers rebuild stale installed products privately, even in a writable
installation. Read-only user product directories also rebuild privately.

Named imports keep Curry path order throughout translation and execution.
Only an explicit source-file operation puts the program's source root first;
parallel make children inherit that effective path and the resolved input.
The external translator receives a view containing only its selected target,
and the front end runs in an empty directory to preserve module path order.
Relative paths in front-end options are unsupported; use absolute paths or
name preprocessors on PATH. The front end reports relative paths it cannot
find.
Batch tools share loaded imports until a target needs products replaced by
a preceding target, then reset before reading them.
A local CPM project's sources are present even without installed packages.

Saved objects keep dependency fingerprints in a JSON ``.imports`` record
beside the object; saving preserves the linked and signed bytes. Saved
executables carry both the object and its record in their payload. Loading
checks them before opening the object, rebuilds from the first source on
the effective path when available, and refuses incompatible source-free
artifacts. A saved executable checks externally resolved dependencies in
the same way.
ICurry import receipts are validated even without source, and when supplied
explicitly. Stale source-free translations are refused.

Image publication replaces a complete file by rename, including a path that
was previously attached. An attached process keeps its mapped generation;
a later tool read still checks the recorded digest. Private rebuild inputs
are authorized by the copier only when the origin is the installed source
itself or an already authorized copy. Byte-identical user sources do not
acquire library identity. Authorization records retain the installed origin
and check both the copied and installed bytes in the import or build job's
scope. A child receives that authorization in its job description. Loaded private
generations retain their input provenance for subsequent saves and compile
jobs. Adjacent files and a directory's spelling do not authorize an outside reserved module.
The internal ``_SPRITE_LOADER_INPUTS`` environment variable carries this
provenance; deliberately setting it by hand is outside the module rules, which
refuse accidental path overrides.

The project owns two bundled source directories: ``curry/lib`` for base and
``curry/containers/src`` for the upstream containers 3.0.0 modules. The latter
depends only on base. Both use the installation publication rules below;
containers follows base and user or CPM sources in path order and adds no
reserved runtime module.

The installation builder invokes ``sprite-make --stage-library`` for its
library passes. This explicit operation sets a scoped publication context,
including imports performed by the compiler. Parallel compile jobs capture
it and pass the option to their children; leaving the operation clears it.
The optional stage JIT fill enters the same context explicitly. Environment
variables grant no stage authorization: the former ``SPRITE_STAGE_LIBRARY``
setting is ignored. Runtime imports, the REPL and saved programs keep private
library destinations, as do compiler imports without the stage option.

Each interpreter owns the registry of tables made at run time, including
interpreted images and LLVM code. Static builtin tables and loaded compiled
objects use the process registry. Interpreted modules belong to their
interpreter, including reserved importers and Prelude under ``interpret=all``.
Lookup checks the interpreter's selected modules before the process registry.
Reset retires that interpreter's runtime tables and preserves loaded objects.
Reattaching identical bytecode to a reused table preserves its existing
constants, including addresses held by cached native code. Image literals
are shared for the process lifetime, with partial applications keyed by the
function table and missing argument count.
The native mapping record keeps the first compiled object for each module name
for the life of the process, with its handle, file evidence and bound tables.
An entry is ``opening`` while reserved or being bound, ``bound`` after binding,
or ``uncertain`` after its first load fails with an attached handle; an exception
before attachment removes the reservation, and a later request cannot replace the
first failure or a bound entry.
The loader, native opens, first use and the C++ tier consult the record before
opening, binding or adopting an object, and refuse incompatible table owners.
Ordinary loads reuse the first object when its bytes match, while the C++ tier
also accepts equal nonempty recipes captured from verified build inputs and
receipts; neither case opens the candidate again.
A source import under ``interpret=new`` uses its current image after a refusal,
with one warning for that module per session, while ``interpret=off`` and an
explicit object load raise ``LoadError``.
The tier logs dependency refusals and completed-job refusals at INFO; a module's
own import or pre-submit refusal also warns with ``CurryWarning``, as does its
completed-job mapping refusal, and warnings can be errors.
The mode ``interpret=all`` opens no ahead-of-time object but still permits enabled
JIT compilation.
A cached ``curry.load`` can return its live module without opening or checking
bytes, and another path for a live name can retain the already-loaded error.
Reset and the last caller's departure release no recorded mapping or owner;
a new process can use a changed compiled object.
A native library outside the toolchain can cause the operating system to map
a Curry dependency unknown to the record, so a later request for that name is
answered as the first request.
An initializer that calls back into the loader for its own module remains a
limit of the load protocol.
A pathname replaced between the evidence read and the operating system open
is not atomically certified by the evidence (#361).
The first native bare-name search has no selected file to inspect before the
operating system opens it, so an inconsistent stated name can be refused only
after that open.
Rebuilt objects must be published by replacement, not written in place over
a mapped inode.

Reset invalidates the interpreter's queued and posted LLVM hot work before
retiring its modules. An idle child after a fork refreshes its inherited
interpreted functions and their bytecode call counters before evaluation;
already compiled LLVM steps keep their code.

CPM support rule
================

The rule dates from 2026-11-08 (#262).
Sprite supports a CPM feature when its set of results does not depend on
its schedule or search order. If PAKCS gives a feature its meaning through
left-first search, Sprite raises a named error. The CPM index records the
package as a known exception. The release notes list it.
PAKCS is evidence, not the definition. The dissertation's semantics is the
reference. The release goal is that every CPM package works or fails with a
named and documented error.

:doc:`Compatibility` explains what runs unchanged, what produces different
output, and what Sprite refuses for a program from PAKCS or KiCS2.
It includes the pinned package results and examples checked against PAKCS.

Every known exception in the CPM index names one class:

1. Results depend on the schedule or search order. This class contains
   ``allvalues``, ``searchtree``, ``searchtree-unsafe`` and
   ``global-variables``. Their results depend on how the search runs.
2. Sprite is stricter than PAKCS under a rule that does not depend on the
   schedule. In ``flatcurry-xml``, a choice that reaches an I/O step is an
   error (#216).
3. The package installs a module that the runtime implements. This class
   contains ``base`` and ``setfunctions``.
4. The package binds a PAKCS constraint solver. This class contains
   ``clp-pakcs`` and ``clpbool``.
5. The package needs an absent external tool, or it is broken upstream
   under PAKCS too.

The module image
================

Format 16 (2026-11-06)
----------------------

A module image, ``M.img``, lives beside ``M.icy``. The translator writes it
atomically after merging runtime built-ins and running the optimizer
passes. ICurry text and its compatibility translation remain unchanged;
No module JSON product is written or read. Tools recover bodies from ICurry
text; inline-body and unfolding summaries still use the small JSON codec.

The format is independent of pointer size and native byte order. Integers
are little-endian; strings are UTF-8 with a 32-bit byte count. The prefix
contains an eight-byte magic, a 32-bit format version and the length of a
header. The header records the ICurry-text SHA-256, route version, inline
budget, and each direct import's image SHA-256. The header also records
sorted registered primitive names and the effectively authorized library
wrapper names. Changing a source between an installed-source hard link and
an ordinary copy invalidates its image even when its bytes are identical.
Generated C++ input receipts and ABI stamps record the same wrapper names;
the compiled-product cache key includes them too. No field records a machine path.
Sections contain imports and aliases, ordered data types and constructors,
function declarations, bytecode and constants and translation metadata.
Strings are length-delimited and record arrays begin with a 32-bit count.
Unknown versions, truncation and invalid section lengths are rejected.

Function bytecode uses the interpreter's existing 32-bit code units and
frame sizes. Constants have explicit tags: symbol, constructor data type,
integer (decimal text, including large integers), character (code point),
float (IEEE binary64), string, argument-free partial application or literal
case value set. ``CASE_LIT`` records its variable, value-set constant,
kind flags and a table of literal/target entries. Kind bit 8 selects rigid
normalization. Bit 9 selects a literal probe, with two final destinations:
bit 7's literal-miss destination, then the original equality graph for a
nonliteral or guarded head. Each table entry uses two 32-bit words for the
literal and one for its bytecode target. Symbol and type references carry
qualified names, never addresses. The native reader creates all local tables before resolving
constants against those tables and imported runtime modules. Built-ins use
the runtime's existing tables. Attachment uses ``icurry_attach``; the JIT
continues to obtain code and bound constants through ``icurry_bytecode``.

The native reader also has a read-only summary mode. It reuses the loaded
symbol tables and skips code and constants, without attaching or allocating
literal nodes. Translation uses that mode for the complete import closure,
even when the imports run from ahead-of-time objects and temporarily supplies those
summary records to the existing passes. Each pass runs once before emission.

The last section is an array of function metadata records, in declaration
order. It retains the optimizer's inline-body, alias, unfolding and
monadic metadata. Importer translation reads this section, without decoding
JSON or reconstructing executable ICurry bodies. Python receives symbol
records with names, arities, visibility, flags and constructor order. The
``.fint`` remains the typed boundary's input; ``.icurry`` remains the source
of record fields and synonyms.

Currency is determined by content: source, route, budget and imported image
digests must agree. Sorted registered primitive names must also agree. A malformed or old image is diagnosed and regenerated
through translation. A current compiled object takes precedence over a
current image under ``interpret:new`` and ``interpret:off``, unless the
process has mapped a different object for that name. Then ``interpret:new``
uses the image and ``interpret:off`` raises ``LoadError``. Sibling product
modification times do not decide that precedence. ``interpret:all`` uses
images. Modules compiled from text use the same writer and native reader.

Type flags include ``F_DICTIONARY`` for names beginning with ``_Dict#``.
The runtime tests this bit when head-normalizing a class selector. Generated
C++ tables carry the same bit (generated-code format 27); data type flags
use 16 bits, as info table flags do.
Binding compiled code to a type kept across a reset preserves all these bits.

The eight-byte magic is ``SPRTIMG`` followed by a zero byte. The header is
ASCII JSON, with its length in the prefix; its ``body`` field is the SHA-256
of everything after the header. The native reader compares the header with
the header the plan validated before creating tables, rejecting a replacement
between validation and attachment. The body order is: module name, imports, aliases,
module metadata, types and constructors, function declarations, one bytecode
record per function, then function translation summaries. Metadata entries
are key strings followed by a 32-bit kind (0 string, 1 signed 32-bit integer,
2 boolean) and a value. Constant tags are 32-bit character codes: ``R``
(symbol), ``T`` (the type of a named constructor), ``I``, ``C``, ``F``,
``S``, ``P`` and ``V``. Built-in function bytecode records are empty. Small
literals use the runtime tables; larger literals are interned across the
functions of the image. Parent and child module names are bound separately.

The symbol layer currently uses the same lightweight ``IModule.fromBOM``
declarations as compiled objects; it does not reconstruct executable ICurry
bodies. Every library module has an executable image. An external without
a primitive compiles to a step that raises ``not implemented``; an external
type has no constructors.

Generated C++ carries an ``INPUT`` record (source SHA-256, route, inline
budget and sorted registered primitive names). The ABI stamp retains it in
its import-provenance JSON. Both records are checked before pipeline-order
selection, so translating a new image cannot make an old object current.
A newer sibling image timestamp does not invalidate an otherwise current
object. Explicitly saved objects outside the product tree continue to load
explicitly.

Image loading registers a shutdown barrier for the LLVM hot tier: it turns
off new hot work and waits for any native compilation to leave the LLVM
context before Python destroys that context. This matters when image
loading makes short processes exit while a compile is still in flight.

The image digest keys the compiled product cache and imported-body
provenance. No module JSON or parsed-module cache remains. Read-only
product directories and text modules use process-private images. A foreign
inline budget also uses a private image. Inspection and saved C++ read the
ICurry text and optimize it against image summaries.
Image translation retains the SHA-256 of the exact bytes parsed, compares
it again under the publication lock and retries changed input. The image
header uses that captured digest rather than labeling an older tree with
the current file's digest.

Precompiled-header member identity includes the header closure's content
digest as well as compiler options. GCC's forced include selects the exact
member, so another generation with compatible options cannot substitute
for it. Header timestamps remain a conservative rebuild and cleanup hint.
If precompilation is disabled or fails, a forced textual standard header
precedes runtime includes so GCC cannot fall back to an implicit stale PCH.

Attachment and publication
--------------------------

The importer owns an image attachment from binding through publication.
``loadcurry`` returns an image preparation: its path, header, dependency
witness, source and session, without native material. The importer uses the
header's name and imports to prepare parent packages and dependencies before
taking ``native_metadata``, the reentrant gate also used by reset.

Inside one hold, the importer checks the session and returns an already
published module of the same name without attaching again. Otherwise it checks
the witnessed ICurry objects and their native owners, binds the image, builds
the ICurry and Python modules, loads symbols, classes and aliases, registers
JIT work, calls ``module_loaded``, and publishes. A changed witness or image
restarts preparation within the existing attempt limit; exhaustion raises
``CompileError``. A retry releases only its own hold: an inner import of the
compiled loader's fallback retains the outer hold. Ordinary
image preparation and dependency imports precede the finish. As before,
``module_loaded`` can acquire product locks, write files and wait for a C++
compilation inside the finish. The lock orders remain heap before directory,
and product before directory.

A compiled load records the module objects, loaded generations and
sessions of its dynamic imports and the dependencies named by its saved
receipt or ABI stamp, following their loaded import closure. It captures
these witnesses before checking the receipts. Inside ``_open_module``, under
``native_metadata``, it compares them with the interpreter's modules before
creating an owner, adopting steps or opening the shared object. A mismatch
restarts preparation, including receipt verification, within the loader's
three attempts; exhaustion raises ``LoadError`` naming the changed import.
After that validation, still under the gate, the loader checks that every
dynamic import runs from a compiled object. Changed saved receipts use the
source-import fallback when the target is absent or a package and source is
available; otherwise they raise ``LoadError``. An attempt prepared before
reset raises ``StaleError`` instead of opening into the new session, including
when preparation fails before the gate. This reset classification applies to
public loads, import plans, saved programs and direct loader calls. A restarted
preparation can capture the new session. The same hold covers the
bill-of-materials import and publication, including nested imports;
reset uses that gate too. The hold excludes replacement by another thread. It
does not prevent same-thread reentry through logging or warning callbacks
(#355). A completed tiered adoption returns its already published module
without opening the object again; a concurrent reset can leave that returned
wrapper stale, as on other already-loaded fast paths.

The importer registers eager LLVM work once from the bound tables, just
before ``module_loaded`` flushes it. A reset cannot enter between that
registration and publication. A
second importer returns the published module without queuing its work again.
A third thread evaluating during the import can still take that work from
the shared queue before publication.

Before the transaction commits, a failure rolls back every publication store
and retires the attachment; after it commits, an interrupt leaves the complete
module and its native owner current. The rollback record exists before the
binding and receives its owner before the native reader runs. It covers the
registry, parent attribute, namespace ICurry and conversion cache, including
interrupts between stores or individual binding commits. The single commit
point precedes the release of ``_state_lock``: a signal dispatched by that
release finds a complete publication and does not retire it. Provisional undo
records stay in the enclosing transaction until that commit, even after normal
unpublication: if a single interrupt stops that unpublication, the enclosing
rollback finishes it before retiring the owner. If rollback itself raises,
that exception replaces the original, which remains its context. Restoration
then stops before retirement; if retirement or later bookkeeping cleanup
raises, native retirement or the remaining bookkeeping can be incomplete.

Retirement removes the native registration and keeps the tables for their
existing lifetime rules; a later import takes them back without steps.
``image.discard`` removes pending LLVM work, address associations, the cache
index and its object-generation and slot records for contexts found by
function-table address. A functionless attachment can leave an empty-slot
marker: it holds no function, code or open index, and a later attachment
replaces it. Linked code retains its executable lifetime. Cleanup also removes
the failed attachment's Python C++ tier records; cancellation of native armed
or posted C++ work still needs an operation scoped to one module (#339).
Removal by name need not rediscover actionable LLVM attachment records that
``discard`` has already removed.

A completed preparation from an earlier session raises ``StaleError``, asking
the caller to import again. An image preparation that restarts after reset
captures the new session and can succeed. A retained loaded descriptor is
checked again under the gate against the Python module, its descriptor
and its native owner; removal without a new session also raises ``StaleError``.
At image binding, a private registry retained across reset cannot certify
current native ownership.

The generic emitter captures its request session under the gate before
importing dependencies. It snapshots the registry and prepares a receipt
covering only the translation's dependencies: the closure of its imports,
following the loaded descriptors. It certifies their symbols before the hold,
so a concurrent reset can finish during that preparation. Under the gate it
captures and validates its private view, then checks the receipt. One hold
covers raw materialization, image encoding and target source rendering.
A reset before this hold raises
``StaleError``; a retained private view must agree with the current session
and native owners. A reset or competing native import arriving during
rendering waits until the temporary owner has been retired and its parent
bindings restored. An already published module is rendered without retiring
its owner. After restoring the parent bindings and retiring the temporary
owner, the emitter releases the gate and publishes the captured image bytes
and target source text. These publications, including waits for their product
locks, use only paths, bytes and text outside the gate (#341). Rendering
still extends the heap hold; evaluations, imports and resets wait behind
the process-wide gate during that hold, including those of another
interpreter in the process. C++ compilation after emission remains outside
the hold. There is no
temporary native owner left for a later image import to reuse (#331). If the
remaining build plan fails after a reset, ``loadcurry`` reports ``StaleError``
and keeps the original exception as its context. This includes missing-key or
prerequisite errors from dependency reads. A plan that successfully prepares
again in the new session can still finish; the request's first session alone
does not reject that new preparation.

The compiled loader holds this gate from native opening or tiered adoption
through its nested import and publication. Its image fallback uses the same
preparation hand-off. Provisional children can still be read through a shared
parent before publication (#335).

A successfully published module is not replaced in place before a reset;
an import of its name returns it. A held module, term or
checked metadata record becomes stale when its session token no longer
matches the interpreter's token; the held-object reset errors and their texts
are unchanged. The decision of 2026-12-05 removed in-place module replacement
and the term version checks, dictionary-version certificates and importer
rebuild and recovery machinery. An immutable module token still checks
selected instances, their resolved dictionary owners and symbol-map cache
keys: a failed import can publish, roll back and retry within one session.
Cached symbol terms also check their module's session. Module ownership
used to find an infix operator remains, as do the session checks on iterator
conversion and metadata reads. A kept symbol record follows the rule of
module and data-type records: its metadata and ``curry.show`` raise
``StaleError`` after reset, while equality, hashing and ``repr`` remain
usable. Public term rendering checks values inside answer bindings, and
cached type reads check the modules a term retains, including those from
another interpreter. Every consuming read of stale ``Results`` raises
``StaleError`` with the first error's wording. Bindings and constructor
classes keep a diagnostic ``repr`` after reset.

JIT backend discovery
=====================

After failed llvmlite discovery, Sprite remembers the miss for the process.
A package that becomes importable later is discovered after the program
successfully imports ``llvmlite`` and resets the interpreter. Installing the
package or changing ``sys.path`` alone does not retry discovery.

Persistent LLVM objects
=======================

The LLVM backend writes one ``M.jit`` beside ``M.img``. Its envelope starts
with the eight ASCII bytes ``SPRTJIT5``, a little-endian uint32 index
length and the 32-byte SHA-256 of the index, followed by a compact ASCII
JSON index and a list of independently
zlib-compressed objects from ``TargetMachine.emit_object``. Older format
envelopes are cache misses. The index holds the cache key and each object's
compressed size, SHA-256 digest of the compressed bytes and one record of
function name, exported step symbol and constant-slot indices. The header
checksum protects that mapping; resolution checks the image's function name,
step-symbol ordinal and constant-slot bounds before linking. The header
also records the envelope's size and modification time: an even whole second
expressed in nanoseconds, which survives installation copies and FAT32's
two-second resolution. A copy that does not preserve this time misses at
attachment; a later publication merges same-key objects only after verifying
their digests. An attached index pins an open file descriptor, so
replacement by another process does not invalidate unresolved objects. The
descriptor closes explicitly after the last object is read or dropped, or
when its image generation is detached. Verified native bytes remain in memory
for later publication, including after the descriptor closes or another image
replaces the local slot. The envelope carries no addresses or paths.

Each bytecode constant used by a function is an external LLVM symbol, named
by a short module-local function ordinal and the slot index. The index maps
qualified function names to these exported step symbols. On first use the
loader reads the slots of the current image's bytecode and supplies their
addresses with ``JITLibraryBuilder.import_symbol``. Runtime symbols resolve
from the process. ORC links the object with ``add_object_img``; Unix uses
JITLink to preserve unwind registration across independent objects. Resource
trackers keep the code alive. Each object contains exactly one function, so
resolving one step cannot materialize unrelated functions.
Across a reset, linked code is reused only when its constant bindings match
the current function's bytecode; otherwise the cached object is linked
against the current constants without optimizing the function again.
The Windows helper build currently selects ``windows-msvc-elf``; its target
machine therefore emits ELF objects too. Persistence stores the emitted bytes
unchanged and uses the same linker and bytecode constant imports as a cold JIT
batch.

Attachment reads only the index and checks its key, file size and mtime. It
retains decoded entries directly, creating object views only on use. It
installs ``icurry_cached_step`` for cached functions. On first use this
runtime step calls a Python hook with the info-table address; the hook
serializes with the hot tier, reads and verifies that object's digest,
decompresses its bytes, registers it with ORC and resolves its exported
step. Like ``trap_step``, the resolving step installs the address on the
evaluation thread and runs it on the same redex. A failure logs once and
restores ``icurry_step``. The hot tier uses the same resolver for cached
functions and posts swaps at scheduler safepoints; it emits no replacement
object on a cache hit. ``jit:eager`` resolves the full cached module at
load; ``jit:off`` reads nothing. Index registration does not count as a
swapped function.

The content key includes the image header's body digest and module name, the
runtime ABI digest used by generated objects, the helper bitcode digest, the
emitter digest, the image format version, llvmlite and LLVM versions, CPU
name and target triple. A changed key or corrupt envelope is a miss. No
installation path enters the key. Each later hot batch appends one object
per function, and links only those objects. The stage fill uses the same
per-function emission. Uncached functions share optimizer batches of at most
32 steps. The hot and eager callers release the JIT lock between batches and
take it again for one publication per module, allowing waiting cached calls
to resolve. Each optimized clone retains one step and its reachable helper
code for object emission. The hot worker prioritizes larger bytecode bodies
and posts each emitted step immediately while the remaining objects are
generated. ``curry.wait()`` waits for the current session's already hot
functions through publication or abandonment; ``curry.wait(module)`` limits
this to that module (without a cache context, it can also wait for the other
uncached functions of the same batch), and either form ignores queued work
in a stopped tier or work without a live worker, leaving those tickets intact.
The wait never consumes work or takes the heap. Functions that become hot
after the call are not added to it, though one without a cache context can
share a batch with the functions it waits for. Posted swaps are left to the
scheduler or the next evaluation.
Shutdown cancels unlinked hot work between LLVM phases and optimizer
batches, and waits for the whole group to publish its completed objects. Cached functions are never
re-optimized. Reattachment reuses linked addresses by key; resource trackers
keep each generation alive.

Publication holds the existing product lock and replaces a temporary file
atomically, so concurrent readers see a whole generation. A writer preserves
an existing current superset. On Windows, ``CreateFileW`` opens readers with
read, write and delete sharing, and ``msvcrt.open_osfhandle`` transfers the
handle to the pinned stream. A per-index lock serializes seek/read and close
where ``pread`` is unavailable. Readers keep the old generation across a
successful ``os.replace`` under the product lock. Unlike mapped AOT DLLs,
these handles allow deletion, so no retirement name is needed. A refused local replacement leaves the old envelope valid, removes the
temporary and tries private publication. Loading takes the same-key union
of local and private indexes without reading native bytes. A later successful
local publication verifies and merges the private objects under both locks,
then removes that private generation. Temporary-file collection checks
process liveness with ``OpenProcess`` and a zero-time wait on Windows; an
uncertain owner is kept.
Same-key batches are merged. If the product directory cannot be written,
the attached image has changed or local replacement is refused,
``SPRITE_JIT_CACHE/<Full.Name>/<key>.jit`` is tried when configured. With
``SPRITE_JIT_CACHE`` unset, the old local envelope remains intact and new
objects remain only in the running process after a failed local publication.
Without either writable location nothing new is persisted. This is a local
executable-code cache with the same trust requirements as generated shared
objects, with one generation per module.
A local stage fills the library cache; ``SPRITE_STAGE_JIT_CACHE=0`` skips
the fill with one notice. CI enables it in one default C++ shard only.
Wheel builds and Windows skip it.

The local slot is beside the image actually attached. A private image
uses its private directory, including for a foreign inline budget. A writer
checks that the slot's image is still the attached image before replacing
an entry with a different key. A writable private image directory takes
precedence over the per-user fallback.

The backend interface
=====================

An :class:`IBackend <curry.backends.IBackend>` mediates interactions between
an interpreter and a backend.  A backend has one instance, which every
interpreter that targets it shares; the object is stateless and the state
of an interpreter lives in an interpreter state the backend attaches to
it.  The backend is ``curry.backends.cxx``, the implementation of ``backend:cxx``; it implements
the interface in its module ``interface``.

A backend implements the target-specific aspects of compilation and evaluation.
The interface includes the following:

  * **Compilation**

      - ``compile``:
        Translates ICurry to generated C++.

      - ``materialize``:
        Materializes the functions of a module as runnable code.

      - ``write_module``, ``load_module``, ``object_file_extension``:
        The C++ source the backend writes for a module, which
        :func:`curry.save` compiles into the shared object that
        :func:`curry.load` reads.

      - ``extend_plan_skeleton``:
        The steps the backend adds to the compilation pipeline of
        :ref:`sprite-make <sprite-make>`.

      - ``module_loaded``:
        The hook of a load. With LLVM it compiles queued eager functions
        or starts the hot tier. With the C++ compiler backend it arms the
        whole-module compile; eager compilation waits here for the object.

  * **Evaluation**

      - ``make_node``:
        Creates one node of a Curry expression graph.

      - ``create_evaluation_rts``:
        Creates the runtime state of one evaluation.

      - ``before_evaluation``, ``after_evaluation``:
        The hooks around an evaluation.  The runtime applies the
        objects that finished compiling in the background.

      - ``lookup_builtin_module``, ``fundamental_symbols``:
        The implementations of the external declarations of the built-in
        Curry modules and the symbols every backend provides.

  * **Statistics and inspection**

      - ``num_collections``, ``gc_seconds``, ``gc_counters``,
        ``tiered_counts``, ``scheduler_counters_enabled``:
        What :func:`curry.stats` reports.  A backend without a collector
        of its own answers zeros.

      - ``getimpl``:
        The generated code of a symbol, for :func:`curry.inspect.getimpl`.

  * **Runtime State**

    Data associated with the evaluation of a Curry expression.  Each call to
    :func:`curry.interpreter.Interpreter.eval` gives rise to a new, unique
    runtime state.  This way, any number of evaluations can occur
    concurrently without interfering with one another.

    This captures the relevant state of the interpreter that
    requested evaluation (such as its interpreter flags) and houses the
    necessary data structures, such as the work queue of the Fair Scheme.

  * **Interpreter State**

    The backend attaches a state object to each interpreter to track
    backend-specific information, such as the identifiers of choices and
    free variables, so that no two expressions created by the same
    interpreter share one.  :func:`curry.reset` installs a new state.

The scheduler design is the Fair Scheme.  A queue holds the
configurations, each an alternative of the computation with its
fingerprint of the choices it made.  A step rewrites one redex; a choice
at the root forks the configuration; a free variable at a constructor case narrows to the matching
constructors; at a literal case it suspends.  The runtime runs the scheduler in its library
``libcurryrt`` (``src/curryrt``), with compiled step functions or the bytecode
of its ICurry interpreter.

Compiler flags of the runtime
=============================

The runtime library, the bindings, the generated code and the C++ tests
compile with ``-fno-strict-aliasing``: the node graph is read through the
pointer union ``NodeU``, which the aliasing rules of C++ do not describe.
``CXXFLAGS`` in the environment adds to the flags of the generated code
and cannot remove it.

.. _developer-run-statistics:

Run statistics
==============

The fields of the collector are on every line of ``sprite-exec --stats``
and in :func:`curry.stats`; a runtime built with ``COUNTERS=1`` appends
the scheduler counters.

``gc_roots_seconds``, ``gc_trace_seconds``, ``gc_sweep_seconds``, ``gc_registries_seconds``
    Seconds the collections of the node collector spent in each phase: the
    roots (the configurations of the queues and the nodes Python holds),
    the trace from the roots, the block sweep and the registries (the
    free-variable tables, the generator nodes, the queues and the sets).
    The sum is below ``gc_seconds`` by the small fixed costs of a
    collection and, in the stress mode, by the verifier.

``gc_marked``, ``gc_marked_old``, ``gc_marked_young``
    The nodes the collections marked: all of them, those that the collection
    before had marked as well (old) and those allocated since (young).  The
    old nodes are the live nodes a generational collector would not trace
    in a minor collection.

``gc_configurations_pushed``
    The configurations whose roots the collections pushed.

``gc_queues_destroyed``, ``gc_configurations_destroyed``
    The queues of set functions that no root reached, destroyed by the
    collections and the configurations destroyed with them.  A
    configuration that a fork or a drop freed is not counted.

``gc_old_redexes``, ``gc_old_slot_writes``, ``gc_old_nodes_written``, ``gc_old_blocks``
    The writes into old nodes between the collections, summed over the
    intervals: the writes of a step into a redex that was old, the other
    pointer writes into an old node (a forward chain shortened in a slot,
    the generator of a free variable, the binding of a variable, the
    string advance of ``writeFile``), the distinct old nodes written (a
    loop that rewrites one old redex at every step counts one node and
    many writes) and the blocks with such a write.  They are the input of
    a write barrier that does not exist yet.  Only a runtime built with
    them (``make GC_WRITE_COUNTERS=1``; they cost a tenth of the
    instructions of a deterministic program) counts them; the default
    build reports 0.  The setting changes the
    runtime headers that generated code includes, so a module is compiled
    with the setting of the installed runtime and compiled again when it
    changes (the ABI stamp). Use ``make GC_WRITE_COUNTERS=1 stage`` to
    enable it and ``make GC_WRITE_COUNTERS=0 stage`` to disable it.
    ``SPRITE_GC_REPORT=1`` prints the counters of every collection (see
    :doc:`CommandLineInterface/EnvironmentVariables`).

Seconds are printed with six decimals.  The same numbers are available in
Python from :func:`curry.stats`, which returns a dict with these keys in this
order; ``str`` of it gives the line above.

Scheduler counters
------------------

A C++ runtime built with ``make COUNTERS=1`` counts what the scheduler does
with its queue of configurations.  The flag changes the runtime library and
its Python bindings only; a plain build has none of the code and the
generated modules of a plain build serve an instrumented one.  Use ``make COUNTERS=1 stage`` to enable it and
``make COUNTERS=0 stage`` to disable it.  The
instrumented runtime costs about one to three percent more instructions and
a word more per node.

With the counters, ``--stats`` appends these fields after
``gc_old_blocks``, and
:func:`curry.stats` adds the same keys:

``serial_steps``
    Steps taken while the outermost queue held one configuration.  The
    serial fraction, ``serial_steps`` over ``steps``, bounds the gain of a
    thread pool over the queue.

``nested_steps``
    Steps taken inside a set function, whose alternatives run in a queue of
    their own.

``shared_steps``
    Steps whose redex another configuration created.  Every node carries the
    serial number of the configuration whose step allocated it; a redex made
    by an ancestor before a fork, or by a sibling, is work that more than one
    configuration reaches.  The shared-work ratio, ``shared_steps`` over
    ``steps``, bounds the work a design with one copy of the graph per
    alternative would duplicate.  A node built outside the scheduler, such as
    the goal, has no creator and never counts.

``queue_max``
    The largest number of configurations in the outermost queue.

``configurations``, ``failures``, ``failed_steps``
    The configurations of the outermost queue: those that ended with a
    value, a failure or a fork and those still in the queue when the
    statistics were read.  ``failures`` and ``failed_steps`` are the ones
    that failed and the steps they took.

``lifetime_median``, ``lifetime_mean``, ``lifetime_max``
    The steps a configuration of the outermost queue took from its creation
    to its end by a value, a failure or a fork.  The steps of the set
    functions it evaluated count for it.  The median is exact below 1024
    steps; above, it is the lower bound of the power-of-two bucket that
    holds it.

``nested_configurations``, ``nested_lifetime_median``, ``nested_lifetime_mean``, ``nested_lifetime_max``
    The same for the configurations of the queues of set functions.

The counters are per evaluation and summed over the evaluations of the
interpreter, like ``steps``; the maxima take the largest value.  The
benchmark harness keeps the fields of every run and tabulates them with
``run_benchmarks counters FILE`` (see ``tests/README``).

Primitives
==========

The runtime resolves a primitive by its qualified Curry name. Register it
before the module's images or compiled objects load.
The image writer and C++ emitter ask ``Module::get_builtin_symbol`` for the same table;
compiled code and images do not encode the implementation language.
Sorted registry names are part of generated input records, product facts
and image headers. A registry change makes these products stale.
Loaders reject missing primitives by name.
The emitter records local shape descriptors, which the loader binds by name;
it does not require a primitive to export a mangled C++ data symbol.
Unregistered externals continue to raise ``not implemented`` when called.
``Data.Global.globalT`` declares a top-level entity: its key is its qualified
name and its initial value has a type without type variables. Its initializer
runs in a capsule and must be closed: reaching a caller's choice, binding or
free variable raises ``EvaluationError`` naming the key. A second definition
of a key must give the same initial value or raise the same error (#266,
owner decision of 2026-11-08). One ground value is stored, no value fails,
and multiple values raise an error naming the key.
A free variable of a term built from Python uses a private runtime descriptor.
A Curry call of ``Prelude.unknown`` is an ordinary call, evaluated where it
stands, including inside the initializer. The inliner keeps a call whose
inlining would bring a free-variable declaration into the caller, so the
result of a program with ``Data.Global`` does not depend on the inline budget.
A function value storing a Python-built variable no longer compares equal
to one storing a call of ``unknown``. The compiler generation is 35;
products of generation 34 are made again at the first import (#275).
``GlobalVariable`` remains unimplemented and ``global-variables`` is a known
exception: written for PAKCS 2.x, with no implementation in PAKCS
3.10.0 and no reference semantics.
``curry.inspect.getimpl`` identifies registered C++ and Python primitives.

A C++ primitive registers an ``InfoTable`` with
``Module::register_primitive("Module.function", &table)`` during static
initialization. The table and its strings must live for the process. Its step
receives ``RuntimeState *`` and ``Configuration *``. Monadic tables carry
``F_MONADIC``; perform the effect in the step and forward the redex to
``io(value)``. Pure steps forward to the value. IO errors carry an IOError
node and ``ErrorKind::io`` through ``Configuration::set_error``. See
``currylib/library.cpp`` for complete examples. Mutable references use
``Variable::set_successor`` for writes.

The search adapters ``Control.Search.Unsafe.rewriteAll`` and ``rewriteSome``
are Curry definitions over ``allValues`` and ``oneValue``. They reuse
``Control.SetFunctions.exprS``, ``evalS`` and the native value stream; no new
primitive is needed. The capsule-lifting pass recognizes their calls just
as it recognizes ``allValues`` and ``oneValue``, preserving captured
variables at the caller. ``rewriteSome`` demands only the first stream cell.
These are weak capsules: an outside choice ``x = 0 ? 1`` gives
``(x, rewriteAll (x+10))`` as ``(0,[10])`` and ``(1,[11])``.
For an outside free Boolean ``x``, ``rewriteAll (not x)`` gives ``[False]``
with ``x=True`` and ``[True]`` with ``x=False``. ``rewriteSome (not x)`` gives
``Just False`` with ``x=True`` and ``Just True`` with ``x=False``.
The demand escapes to the outside configurations. PAKCS instead rejects
rewrites that bind or identify outside variables: these calls give ``[]``
and ``Nothing`` respectively. These adapters do not provide strong
encapsulation or copy the outside search.

After changing library Curry sources, run ``make stage`` with
``SPRITE_REBUILD_ICY=1`` to translate with the pinned front end, then refresh
the source module's committed ``.icy``, ``.fint``, ``.icurry``,
``.icy.imports`` and ``.icy.source`` from the stage. Images and compiled
objects remain derived products.

Python implementations register through the backend bindings::

  from curry.backends.cxx import curryrtbindings as curryrt
  curryrt.register_primitive('Example.next', 1, lambda x: x + 1, monadic=False)

Registration takes the qualified name, Curry arity, callable and monadic flag.
Names must be qualified and arities must be between zero and 255.
Register new names before the module import. A matching Python registration
replaces the callable in the same table, including while loaded or after reset
with module handles alive. A different arity or flag is an error.
The registration call holds the runtime heap gate until it returns.
Invocation normalizes every argument before it acquires the GIL.
Conversion reads the declared type from the evaluating interpreter's signature
table and module interface, including for private interpreters.
An empty String becomes Python ``''``; an empty list becomes ``[]``.
Results must match the declared type. ``None`` returns unit.
Supported values are integers, floats, characters, Booleans, strings, lists
and pairs, opaque ``System.IO.Handle`` and ``Network.Socket.Socket`` resources,
and ``Maybe`` results. Callables and tables stay alive for the process.
A callable must not block on a lock held by a thread that waits for the heap.
An Int argument or result beyond Python's integer string limit raises an
evaluation error that names the primitive.
Ordinary Python exceptions become Curry IO errors for monadic primitives and
evaluation errors for pure primitives; KeyboardInterrupt and SystemExit pass
through. A monadic effect runs only when its action is evaluated.

Use standard C++ where a portable standard exists: filesystem, clocks,
``std::system`` and heap-side cells. Use Python only where no such standard
exists, including process arguments, hostname, sockets and command
pipes. A future C++ implementation can register the same name without changing
Curry code or the image format. ``System.Environment`` is the first Python
registration user; the installation prefix is supplied from Python at runtime.
``Distribution.installDir`` appends ``curry`` to that prefix and reports the
relocated Curry home, with private launchers in ``bin`` and sources in ``lib``.
The stock analyses under ``lib/.curry/sprite-<version>`` have their own
``.source`` receipts, written during staging. The private front-end adapter
checks these receipts; recompiling runtime ICurry updates only its separate
``.icy.source`` receipt. An edited installed source therefore reaches the
configured front end until its stock analyses are staged again.

An IORef is one cell shared by the alternatives of a pull-tab.
Reads snapshot its current pointer. ``getElapsedTime`` counts from the library
load. ``setEnv`` changes the native environment, but does not update Python's
``os.environ``. An environment write error names the variable.
``curry.program_arguments`` and ``curry.program_name`` supply the runtime
arguments and program name. Under sprite-exec the name is the module name;
a saved executable uses its current basename.
Their Python defaults are ``sys.argv[1:]`` and ``sys.argv[0]``.
Tool options may precede NAME or appear immediately after it.
The first runtime argument, an unknown option, or ``--`` ends tool options.
After NAME, only exact option names and long options with ``=VALUE`` are tool
options; short attached values, abbreviations and combined flags are program
arguments. Only the ``--`` that ends tool options is discarded; a later
``--`` reaches the program. The REPL supplies no program arguments and uses
the loaded module name. Before the first prompt it loads either the
command-line module or ``Prelude``, so the initial name without a
command-line module is ``Prelude``.


Saved executable dependencies
=============================

``curry.save(module, path, main=...)`` embeds an ordered sequence of
base64-encoded shared objects in its Python launcher, rather than only the
main module's object. The collector traverses transitive imports before
checking whether an installed object is usable in the saving interpreter:
its stamp must be current and its live dependencies must all have objects.
The sequence includes replacement and stale library modules, with dependencies
before their users and the main module last. Each object carries its typed interfaces. At execution the
launcher extracts and loads the objects in that order in a temporary
directory. Only imports with usable installed objects resolve from the
installation. No source or
product search path from the saving session is needed. The Windows native
launcher carries the same Python payload. Existing saved executables retain
their original payload; save them again to include their dependencies.
Saving without ``main`` still writes one module object for ``curry.load``.

Handles and package primitives
------------------------------

``System.IO.Handle`` is an opaque runtime constructor with an unboxed pointer
payload. Graph copies share its node. The collector owns the file stream and
closes it when its last reachable handle dies; explicit close releases the
stream immediately, preserving identity. A shutdown registry shared by both
collectors closes all remaining files at normal process exit and before
``exitWith`` raises; closing and finalization use the same idempotent close.
A private mutex serializes registry lifetime and native file state, including
all file operations and shutdown. Its holders never acquire the heap or call
Python. Standard-stream callbacks run after releasing it, preserving the
heap/GIL lock order. Repeated close succeeds, as in PAKCS;
other operations on closed files raise a Curry IO error. Native files use
binary streams and UTF-8 code points; seek offsets count bytes. The pinned
``IOMode`` provides read, write and append, with no read-write mode.

``Network.Socket`` uses Python's IPv4 TCP sockets. Its opaque listener shares
the native handle lifecycle; accepted and connected streams are ordinary
duplex ``System.IO.Handle`` values with UTF-8 input and buffered output.
Listeners set ``SO_EXCLUSIVEADDRUSE`` on Windows, ``SO_REUSEADDR`` on Linux,
and no reuse option on other POSIX systems to refuse occupied ports; a restart
on macOS can meet a refused bind while old connections linger.
The package remains optional: its native type registration does not reserve
the module's source location, and only its external ``Socket`` declaration
selects the native type. A source-defined type retains its own constructors.
Socket waits, including mixed-stream waits, release the GIL without holding the
hosted-stream registry mutex and poll cancellation every ten milliseconds.
Name resolution runs in a daemon thread that may finish after cancellation.
The runtime's existing heap serialization still applies; communicating Curry
peers run in separate processes. Explicit stream close and normal shutdown
flush socket output, including at the end of a saved program. Collection only
queues retired resources; socket operations drain that queue outside the handle
mutex and collector, closing listeners and flushing streams before closing them.
Retirement sends only what the socket accepts without waiting; normal shutdown
shares a two-second flush budget across all sockets, then closes them and
discards unsent output, while explicit ``hFlush`` and ``hClose`` keep waiting
until completion or cancellation.
Cancellation can interrupt a flush; a failed connection is closed even when its
remaining output cannot be delivered. Other hosted streams keep their existing
cleanup schedule.

Standard handles have stable identity and resolve Python's current ``sys.stdin``,
``sys.stdout`` or ``sys.stderr`` at every operation. The binding acquires the
GIL for host operations. Prelude ``getChar`` and ``putChar`` use that same hook,
so Python prints and Curry output share buffering, encoding and order even
when a stream is replaced by ``StringIO``. Flushing and closing affect the
current Python object. Input EOF probes retain one character and its text
position cookie; relative seeks restore that logical position first.
Readiness probes the same Python reader without blocking before checking the
descriptor, so decoded text in Python's buffer remains visible. At the raw
byte boundary a would-block result raises ``BlockingIOError`` instead of
becoming an empty byte string: the text wrapper's incremental decoder retains
partial sequences and finalizes only at actual EOF. Replacing the
stream discards its lookahead. Windows regular files are always ready; failed
pipe probes other than a closed pipe report an error. Python ``SystemExit``
and ``KeyboardInterrupt`` pass through the binding boundary. Terminal checks and readiness have no
portable C++ interface and use the Python host, including Windows console and
pipe readiness. Regular file handles are immediately ready, including at EOF.

Command streams retain their child process until the final handle closes.
Each launch and handle close polls pending children without blocking; there
is no reaper thread. A child that exits while the interpreter is idle is
reaped at the next launch, handle close or shutdown. After a fork, the child
clears inherited process ownership and replaces the registry lock. Shutdown
terminates each command's POSIX process group or Windows Job Object, waits
up to one second, then kills the group and waits up to one more second per
child. Commands start in separate POSIX sessions; Windows commands start
suspended until assigned to the shared Job Object implementation. Shutdown
closes raw pipe ends before buffered wrappers, discarding unflushed command
input so a full pipe cannot block cleanup even if termination fails.
Waits run outside the registry lock and cleanup failures are isolated per
child. Reaping also closes the Windows process handle. POSIX waits use
``waitid`` with ``WNOWAIT`` where available, preserving the leader's id until
all group signals have been sent; without it, no final group kill follows a
reaping wait.

Sprite ends the POSIX process group or Windows Job Object that it started
for a command. A descendant that leaves that group or session itself (for
example with ``setsid``, ``setpgid`` or daemonization) is outside this boundary,
and Sprite does not chase it. A host program that reaps child processes
itself (a ``SIGCHLD`` handler that calls ``waitpid(-1, ...)``) takes over
Sprite's command children, and an asynchronous interruption inside the
standard library's process launch is not cleaned up; both are outside the
boundary too.

``ReadShowTerm`` from CPM ``read-legacy`` uses pure C++ primitives to print
and read ground data in PAKCS prefix notation. Constructor names are
unqualified; applications are parenthesized, and lists and tuples use compact
comma separators. The reader tries the supplied module prefixes in order,
using only loaded constructor tables, and returns one value with the unparsed
tail or an empty list on malformed input. Unknown constructors and unloaded
modules raise evaluation errors. The private printer requires normal form;
free variables, partial applications, opaque payloads and cycles raise errors.
The reader and printer use explicit stacks for nested data. Strings are
printed from guard-transparent character values with PAKCS escapes.
These packages remain optional; the primitives do not load their modules.

CPM modules resolve by qualified name just like library modules. A registered
primitive replaces only an external declaration with matching arity; ordinary
Curry definitions keep their bodies on every execution route. The named
``LIBRARY_PRIMITIVE_WRAPPERS`` exceptions cover only ``System.IO.Unsafe.isVar``,
``identicalVar``, ``isGround`` and ``showAnyTerm`` from the installed library's
own source, with their source definitions and arities checked. These bind
directly so strict application cannot normalize shared terms before the
configuration-sensitive observation. A shadowing user module keeps its bodies.
Native record version 4 rejects older objects even on explicit load; generated
code uses format 32 and images use version 16. ICurry uses
``Prelude.(?)`` as a compiler intrinsic to lower nondeterministic rules. All twelve
``System.Directory`` externals use ``std::filesystem``; modification times are
``Data.Time.CTime`` values in POSIX seconds. Directory listings include ``.``
and ``..`` and preserve filesystem iteration order. ``System.Process`` uses
``std::system`` (decoded shell exit status) and ``std::this_thread::sleep_for``.
PID uses Python's ``os.getpid``. ``exitWith`` raises Python ``SystemExit``;
API callers may catch it, while command-line launchers terminate with that
status. This avoids terminating an embedding Python process with ``std::exit``.
The test fixtures include the packages' source and licenses and their
``filepath`` and ``time`` dependencies; these packages are not bundled into
the installed standard library.


Deferred native finalization
============================

The process-wide heap gate also protects native root and state lifetimes.
Python finalization can run on the LLVM hot-compile thread while it holds its
JIT lock. A finalizer must never wait for the heap: reset and cached function
resolution may already own the heap while waiting for that lock. The native
value/event pull saves evaluation counters before returning, under the heap
section that already produces the value. No additional heap acquisition is
needed per value. Closure, including cyclic collection, adds only this Python
snapshot to the totals; it never reads native counters from its finalization
path. Normal exhaustion and evaluation errors refresh the snapshot before
closing, including the work since the last yielded value. Suspended stream
closure also drops its runtime holder through deferred native disposal; it does
not call the heap-taking explicit state close or poll the backend. Ordinary
completion and evaluation errors still close the state and poll; later ordinary
use resumes backend polling. ``RootHolder``, ``HeapDeleter`` and the shared
module deleter transfer a preallocated ``PendingHeapAction`` to
``heap_dispose``. If the thread owns the heap, or can acquire it immediately,
removal runs immediately. Otherwise the action goes on a list guarded by a
separate small mutex. That mutex is released before any heap acquisition or
wait, and before running an action.

Every successful heap acquisition, including recursive acquisitions and wait
completion, drains the list before the caller's work. A drain detaches the
list under its mutex and executes it under the heap alone. It repeats until
the list is empty; recursive acquisition during a drain does not start
another drain. Reset explicitly drains inside its heap transaction, after
waiting for JIT compilation. Fork handlers protect the pending list as well
as the gate so the child inherits no locked pending-list mutex.

A queued root removal retains its registration, conservatively keeping the
node and its reachable graph alive until the drain. A queued state or module
deletion owns the entire native state; its collector registration, queues,
configurations and module tables remain valid until deletion under the heap.
The registered interpreter and runtime state destructors acquire the heap
recursively only after their binding holder has acquired it without waiting
or deferred the whole deletion. No pending entry borrows storage from a
destroyed wrapper. State actions own native allocations independent of the
node heap; their deletion unregisters and releases those allocations without
reading nodes.

Each action records the monotonic ``heap_generation()`` at construction.
Root removals store an opaque integer address and convert it back to a node
pointer only when their generation still matches. An old-generation removal
is discarded without applying it to an address in a new heap. A heap
replacement must call ``heap_retire_generation`` while owning the gate,
before freeing the old heap: it drains existing actions and advances the
generation, so later arrivals from old holders are stale. Interpreter reset
currently replaces interpreter state, not the process-wide node heap; it
drains but does not advance the heap generation. Terms that survive a reset
must keep their roots in that retained heap.

At Python shutdown the hot tier first quiesces compilation, then the native
shutdown hook drains pending actions and closes handles. The current node
heap is retained until process exit; its gate, pending list, root map and
state/queue registries and kept module tables remain available for late
Python finalizers. If a future runtime frees the heap explicitly, it must
retire its generation under the gate before freeing it. Pending actions
never dereference an old heap address after retirement. No image or
persistent-cache format is changed by this lifetime protocol.

Carried front-end patches
-------------------------

``frontend/build.sh`` builds the pinned upstream 3.1.0 source with the two
patches under ``frontend/patches/3.1.0``. The post3 recipe corrects decimal
rounding with Haskell's ``read`` (the lexer hunks of upstream
curry-frontend#155, fixing #475 and curry-frontend#154) and repeated list-predicate
collection (#477); it retains infinity on overflow. The fork stays minimal,
and the list patch is to be offered upstream. Patch hashes accompany
the wheel in ``build-info.json``. See ``frontend/README.md`` for the local
regression command and CI controls. The published revision is still post2
until the owner dispatches the release workflow.

Source completion receipts now include ``cache.compiler_identity()``. It
hashes the configured executable and, when installed, the front-end wheel's
revision and native payload, once per process (or cache reset). Both the
Python translator and external icurry cache routes include this identity.
The first import after an upgrade rejects old user receipts, removes stale
FlatCurry before recompilation, and writes a new receipt. Pinned library
receipts keep their source-only check: CI checks the regenerated pins, with
only the documented Prelude.pi correction against the unpatched front end.
The route version need not change because the compiler identity handles both
routes and source receipts; the translator sources already enter cache keys.
