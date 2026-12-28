======
Status
======

See :doc:`Compatibility` for what runs unchanged, what produces different
output, and what Sprite refuses when you port a program from PAKCS or KiCS2.

The front end
=============

Sprite translates Curry to FlatCurry with the Curry front end of PAKCS
3.10.0, the pinned release (front end 3.1.0).  The binding optimization of PAKCS is applied
to the FlatCurry file as PAKCS applies it.  Sprite's own port of
``icurry`` 3.3.0 writes the ICurry. The Curry library under ``curry/lib`` is
base 3.4.0 from PAKCS 3.10.0, with Sprite's own ``Control.SetFunctions``,
``Control.Search.SetFunctions``, ``Sprite.Stream``, ``Data.Hash`` and
``Data.FloatBits``.
``Control.Search.SetFunctions``, ``Control.Search.Unsafe`` and
``Control.Search.AllValues`` run on Sprite's set functions. Choices in
the body are captured, choices in arguments stay outside and duplicates
are kept. The search strategies they name are accepted and ignored:
every search uses Sprite's scheduler and value order. ``rewriteAll`` and
``rewriteSome`` of ``Control.Search.Unsafe`` use weak encapsulation too.
``Control.Search.SearchTree`` compiles and builds its tree from ``allValues``;
its externals have Curry alternatives under PAKCS.
Sprite provides weak encapsulation (:ref:`CurryPrimer/Semantics:Set functions`).

``Control.SetFunctions.distinctValuesBy`` lists each value once in the
given order. As with ``sortValuesBy``, the ordering must be a total order
(reflexive, antisymmetric, transitive and total) so the result is
independent of the evaluation order. The result is defined only for such
an order.

Every module of the Curry library compiles, ships compiled and imports.
Missing externals refused by the support rule raise the named errors
listed in :doc:`Compatibility`. Other externals without a primitive in
the runtime raise ``not implemented`` at their call.
``Curry.Compiler.Distribution``, ``System.CPUTime``, ``System.Environment``,
``Data.IORef``, ``System.IO`` and ``System.IO.Unsafe`` have their primitives.
``Debug.Trace.traceIO`` uses the current Python standard error stream, and
pure ``trace`` runs through ``System.IO.Unsafe.unsafePerformIO``. The CPM
packages ``directory``, ``process`` and ``socket`` have registered primitives too.
The CPM load record lists 13 missing primitives: eleven in ``Network.Ports``
and two in ``Data.Assoc``.
``spawnConstraint`` uses the suspension rule of ``&``: it demands the
constraint first, runs the value expression when the constraint suspends,
and releases a value only after the constraint is True.
The unsafe variable observations use the evaluating configuration's bindings.
``compareAnyTerm`` orders variables before functions before data; variables
use internal group identifiers, partial functions use their qualified head
names and supplied arguments, and data use constructor declaration order
and lexicographic fields (numeric values compare numerically).
The library README describes the read/show syntax and ordering details.
Registered primitives use the same qualified names in native code and module images,
whether implemented in C++ or Python.

Data.Hash
---------

``xxh3_128Words :: [Int] -> Int`` accepts elements in ``[-2^63, 2^64-1]``
and writes each one's low 64 bits as eight bytes, least significant first.
It concatenates these bytes in list order with no prefix or padding.
Unseeded ``XXH3_128bits`` hashes the concatenation, including the empty byte
string for an empty list.
The result is the nonnegative integer ``high64 * 2^64 + low64``; its 16-byte
big endian representation matches Python xxhash's ``digest()``.

Two accepted integers congruent modulo ``2^64``, such as ``-1`` and
``2^64-1``, give the same bytes. A caller mixing signed labels and unsigned
words must keep them apart by position or tag. An out-of-range element raises
``EvaluationError`` naming the primitive and its zero-based index.
The primitive demands the list spine and every element through ordinary
evaluation: choices give correlated alternatives, failure gives no result,
and a free element or tail suspends. An infinite list does not yield a hash.

``wordHashScheme :: String`` is ``"sprite-words-xxh3-128-draft1"``.
The scheme is experimental: results are reproducible under one
``wordHashScheme``, and its name changes when results change. There is no
promise across releases yet.

Data.FloatBits
--------------

``floatToBits :: Float -> Int`` copies the IEEE binary64 bits to a word in
``[0, 2^64-1]``; negative zero gives ``2^63``. Its inverse,
``bitsToFloat :: Int -> Float``, accepts exactly that range and otherwise
raises ``EvaluationError`` naming the primitive. The bit-copy pair preserves
infinities and NaN sign and payload, including signaling encodings.
Arithmetic or foreign float conversions between the calls need not preserve
NaN payloads.

How code runs
=============

The C++ runtime, ``libcurryrt``, runs a function interpreted, compiled just
in time or compiled ahead of time. The JIT has two backends: LLVM through
llvmlite and C++ through a compiler in a child process. The flags
``interpret``, ``jit`` and ``jit_backend`` choose; :doc:`CompilationOptions`
describes them and the supported platforms.

On Windows x64 the generated modules compile to DLLs with clang-cl of
Visual Studio, ahead of time and in the C++ tier of the JIT; the library ships compiled and ``interpret``
defaults to ``new`` there as everywhere. A load maps the canonical DLL, and
a publication retires a mapped DLL under a generation name before it
replaces the canonical name. A saved program is a small native launcher
that runs the program with Python. It uses the saving interpreter,
falls back to ``python`` on PATH if needed and has no runtime DLL
dependency. The Windows workflow gates the native
run with clang-cl; Microsoft cl is not supported.
Sprite finds Visual Studio itself; no developer prompt is needed.

LLVM JIT batches persist beside module images as relocatable ``.jit``
objects on supported Unix platforms and Windows. Cached functions link on
first use in hot mode; eager mode links them when the module loads.
``SPRITE_JIT_CACHE`` supplies a fallback for read-only products.
Local stages fill the library cache when llvmlite is present, except on
Windows. Wheels omit native JIT objects.

The typed boundary
==================

Sprite reads the type scheme of every symbol from the FlatCurry interface
beside its module.  ``curry.term`` and symbol calls type expressions at construction,
convert Python values by the expected type, supply the class
dictionaries and report a typing failure at construction with
:ref:`the error catalog <typed-errors>`.  A goal without a type signature keeps
its class constraints and :func:`curry.eval`, the REPL, ``sprite-exec
-g`` and ``curry.save`` default them with the table of the PAKCS REPL
(:ref:`goal-defaulting`).  A text goal may end in ``where x free``, and
``curry.solve`` reports the bindings with each value.

The benchmark harness and committed records are described on
:doc:`Performance`.

Known limits
============

* Arithmetic on a free variable of a built-in type suspends the
  evaluation; ``==`` on such a variable in a required position binds it
  through the binding optimization and ``=:=`` always does, as in PAKCS.
* A strict equation ``x =:= x`` of an unbound variable succeeds at once,
  leaving ``x`` free. This is correct at every type with a finite value.
  At a type without a finite value, the theory gives no answer; Sprite
  keeps the shortcut and answers ``True`` in this example:

  .. code-block:: haskell

      data Loop = Loop Loop

      g :: Bool
      g = let x free in (x =:= (x :: Loop)) &> True   -- Sprite: True

* There is no debugger for a nondeterministic computation.
  :doc:`DevelopmentVariables` lists the trace build and runtime counters.
* A value built by a functional pattern stays narrowed. Every later
  comparison resolves it again. Read it through a set function
  (``set1``, ``sortValues``) to resolve it once, as
  :ref:`24: A makefile in Curry <example-24>` does. Issue #86 records the
  measurements.
* A functional-pattern binding (``=:<=``) can lose call-time choice for a
  shared application that reads the bound variable (`#251
  <https://github.com/andyjost/Sprite/issues/251>`_). For example::

      pick n = if n == 1 then 0 ? 1 else failed
      let r = pick x in (x =:<= 1) &> (r,r)

  Sprite gives four pairs. Call-time choice and PAKCS 3.10.0 give only
  ``(0,0)`` and ``(1,1)``. The same mechanism makes currypp's contract check
  of a seven-element sort recompute exponentially (#247).
  0.9.0a3 shipped with this known defect (decision #269, 2026-11-08).
  It remains a known limit of 0.9.0a4.
* The Contracts and DefaultRules seven-element bubble-sort checks in
  ``currypp`` 3.2.0 exceed their recorded time limits (#247, #242). The
  sharing defect in #251 makes the Contracts check recompute exponentially.
  IntegratedCode passes 31 checks, DeterministicOperations passes nine, and
  DefaultRules passes its two BreakWhere checks before timing out; optional
  SQL integration was skipped. The pinned index contains 60 packages with test
  suites: 46 pass, 13 have documented exceptions, and currypp remains open.
* Replacing a compiled object already loaded for a module name needs a
  new process (:doc:`AfterAnEdit`). Under the C++ backend of the JIT,
  a program shorter than its compile ends interpreted with no object
  written (#179).

What is experimental
====================

* The Memory Pool System collector (``make GC=mps``), optional, off by default; the
  default collector is the mark-and-sweep collector of the block heap.
* The write counters of the collector (``make GC_WRITE_COUNTERS=1``) and
  the scheduler counters (``make COUNTERS=1``): instrumentation for the
  measurements of the generational design and of the parallel-evaluation
  gate, off in the default build.
* The conda recipe under ``conda/``: a scaffold, not published.
* The ICurry cache (``SPRITE_CACHE_FILE``): off by default outside the
  test drivers; CMake ``ENABLE_ICURRY_CACHE=ON`` turns it on (see
  :ref:`CommandLineInterface/EnvironmentVariables:Development Variables`).

Where the plan lives
====================

:doc:`Contributing` links to the tracker and the current milestone.
