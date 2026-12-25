=============
Using the API
=============

Sprite lets Python build typed Curry computations and consume their
answers.
Start Python in the checkout's ``examples/`` directory, as the
:doc:`../Quickstart` describes;
``curry.path`` searches the lesson directories added below and the
installed library.  :doc:`../Examples` lists every runnable lesson.

.. _building-expressions:

Import and evaluate one call
============================

:ref:`01: Hello, both ways <example-01>` is the first complete script.
Import a module, call a symbol to build a term, then evaluate it:

    >>> import curry
    >>> curry.path.insert(0, '01-run-with-python')
    >>> from curry.lib import Hello as H, Prelude as P
    >>> goal = H.greet('Python')
    >>> curry.eval(goal).one()
    'Hello, Python!'

The call builds a typed computation; evaluation returns converted Python
values.  A held term stays unchanged by evaluation.  A list describes a
list value, including a list of symbols.  Operators and Python keywords
use item lookup, such as ``P['+']`` and ``P['not']``.

:ref:`02: Compile and parse <example-02>` builds a module with
``curry.compile(source, name='M')`` and a text goal with
``curry.parse(text, imports=[M])``.  Use ``curry.term('hello')`` for a
String value; a bare string passed to ``eval`` is refused because it could
be mistaken for source text.  Symbol calls need no text compilation.

.. _results-lifecycle:

Consume results
===============

``eval`` and ``solve`` return lazy ``Results`` iterators.  ``next`` asks
for the next answer; ``one()`` checks that exactly one answer exists by
running to the end or finding a second.  ``list`` collects every answer of
a finite search.  Equal answers may be reported more than once; how often
is not specified and may change between versions.
:ref:`Lesson 01 <example-01>` shows all three.

    >>> with curry.eval(H.number) as results:
    ...   for value in results:
    ...     first = value
    ...     break
    ...   remaining = list(results)
    >>> first, remaining
    (1, [2, 3])
    >>> list(results)
    []
    >>> list(curry.eval(H.number))
    [1, 2, 3]
    >>> list(curry.eval(H.nothing))
    []

A break preserves the search's position.  ``close()`` or leaving ``with``
ends it; several searches may be open at once.  ``next(results, None)``
gives the first value or None, since None is never a Curry value.
Failure yields no value; ``one()`` raises ``NoValueError`` for none or
``ManyValuesError`` for more than one.  Work and runtime errors occur as
the iterator advances.  Answer order belongs to the scheduler; sort when
order is immaterial.  The step-mode transcripts here use the test runner's
repeatable schedule.

.. _typed-expressions:
.. _values-and-types:

Values and types
================

Curry Int is unbounded and converts to and from Python int without loss;
Char keeps its full code point range. Sprite reads each symbol's type
from the interface the front end writes beside the module.

Calling a symbol checks its arguments against its Curry type.
``curry.typeof`` returns type text; ``defaulted=True`` asks for the type
chosen for evaluation (:ref:`goal-defaulting`).  The three recoverable
mistakes in :ref:`01 <example-01>` introduce these rules.

    >>> curry.typeof([1, 2.5])
    '[Float]'
    >>> curry.eval([1, 2.5]).one()
    [1.0, 2.5]
    >>> curry.typeof(P['+'](1, 2))
    'Num a => a'
    >>> curry.typeof(P['+'](1, 2), defaulted=True)
    'Int'
    >>> curry.eval(curry.term(1, type='Float')).one()
    1.0
    >>> curry.eval(P.ord(curry.Char('A'))).one()
    65

Python bool, int and float become Bool, a numeric literal and Float.
A str is always String; ``curry.Char`` spells a Char.  Lists are
homogeneous; tuples have zero or two through fifteen components; ranges
become lists.  Iterators enter lazily and ``type=`` can state their element
type without consuming them.  Bytes, dictionaries, sets and None are
refused.  Use constructors such as ``P.Nothing`` and ``P.Just(x)`` for an
optional value.  Built-in values become Python scalars, lists and tuples;
a returned Char is a ``Char`` equal to the same one-character string.
``curry.show`` prints Curry syntax, including nested values.

Within one construction, a repeated Python container or API term is one Curry
node whose type is inferred from all its uses: for ``xs = [1]``,
``curry.term(([xs, [1]], [xs, [1.0]]))`` makes both uses of ``xs`` equal to
``[1.0]``. Uses that demand incompatible types, such as ``[Int]`` and
``[Float]``, raise ``CurryTypeError``; pass two distinct container objects
when you want two types.
If a Python container contains itself, even through other containers, Sprite
raises ``CurryTypeError`` and shows the path to the cycle.

Python may merge equal constant tuples into one object, so two tuple literals
can share a Curry node and must then agree on its type. Numbers, strings,
bytes, booleans and ``None`` never acquire a shared type from their Python
identity; the conversion rules above still apply, including the rejection of
bytes, ``None``, dictionaries and sets. Shared Curry nodes convert back to
shared Python objects with the same type interpretation. Sharing is preserved inside
one result, and identity across results is not promised. An Answer's value and
bindings belong to one result. A shared list is one Python
list, so mutation through one reference is visible through the others. Two complete lists
that share a tail are two Python lists with the same elements; partial lists
keep their shared cons constructors. Input
lists are snapshots at construction; later Python mutations do not change the
term. A bare iterator is a stream rather than a value: each occurrence reads
what remains, while a held lazy iterator is still consumed on demand by its
goal. Constructor values support ``pickle``, ``copy.copy`` and
``copy.deepcopy``; loading resolves their Curry modules on the current
``curry.path``, including after ``curry.reset``, and rebuilds one Curry graph with the
serialized container aliases. Pickle records the defaulted value type; loading rejects
fields mutated to an incompatible type. Loading constructs value nodes without
running the evaluator. A module compiled only from
text must be made available again before loading its values. Unevaluated terms,
functions, choices and free variables cannot be pickled. Python's pickle depth
limit still applies to deeply nested values.

.. _values-and-match:

User data on either side
------------------------

:ref:`05: Trees <example-05>` develops construction and pattern matching
on both sides of the boundary, then bounded generation.  Constructors with
arguments are classes; nullary constructors are values.  Applying a
constructor to values builds its instance, while an application to a term
stays a computation.  An evaluated user value is a ``Data`` with ``symbol``
and ``args`` and it can go back into Curry.

    >>> curry.path.insert(0, '05-trees')
    >>> from curry.lib import Tree as T
    >>> tree = T.Node(T.Leaf, 7, T.Leaf)
    >>> curry.eval(T.size(tree)).one()
    1
    >>> tree = curry.eval(T.fromList([7])).one()
    >>> isinstance(tree, T.Node)
    True
    >>> match tree:
    ...   case T.Node(left, x, right): print(x)
    ...   case T.Leaf: print('empty')
    7
    >>> curry.show(tree)
    'Node Leaf 7 Leaf'
    >>> isinstance(tree, curry.info(T).types['Tree'].cls)
    True

Record patterns use field names; positional constructors expose ``_0``,
``_1`` and so on.  Equality and hashing are structural; ordering uses
Curry's compare when the type has an Ord instance.  Classes and values
held across reset become stale.  The public type's class lives
in metadata, leaving a same-named constructor on the module.

.. _logic-choices:

Logic: choices and variables
============================

:ref:`07: Choices, sharing, functions <example-07>` is the Python
companion to :ref:`00 <example-00>`.  One held term used twice shares a
computation; two separate reads of a function create independent ones.
Arithmetic builds terms and ``__choice__`` is the explicit choice hook.

    >>> curry.path.insert(0, '07-choices')
    >>> from curry.lib import Choice as C
    >>> t = C.coin
    >>> str(t + t)
    'let x1 = coin in x1 + x1'
    >>> sorted(curry.eval(t + t))
    [0, 2]
    >>> sorted(set(curry.eval(C.coin + C.coin)))
    [0, 1, 2]
    >>> sorted(curry.eval((curry.term(1) + C.coin).__choice__(9)))
    [1, 2, 9]

The independent sum has four answers, with 1 twice; the transcript compares
distinct values.  ``curry.choice(1, 2)`` constructs a choice directly.
``let`` and ``ref`` also express sharing and tie cycles:

    >>> ones = curry.let(curry.ref('a'), a=P[':'](1, curry.ref('a')))
    >>> curry.eval(P.take(5, ones)).one()
    [1, 1, 1, 1, 1]

Curry observes a finite prefix lazily.  Converting a whole infinite list
would not finish: Python receives eager values.  This differs from a
stream of separate answers.  Functions can be passed as arguments and
returned as callable ``Function`` values:

    >>> curry.eval(P.map(C.inc, [1, 2, 3])).one()
    [2, 3, 4]
    >>> function = curry.eval(C.adder(10)).one()
    >>> isinstance(function, curry.Function)
    True
    >>> curry.eval(function(5)).one()
    15

.. _logic-answers:

Variables and answers
---------------------

:ref:`06: Variables <example-06>` shows narrowing and reading bindings.
``free(name)`` creates a variable; reuse the Python object to share it.
``solve`` returns an ``Answer``: the value and the binding of every
variable that the program holds and uses in the goal, named or not, under
its name or a display name such as ``_a``. The ``Bindings`` mapping is
indexed by that string or by the variable itself, in the order of first
occurrence. ``anonymous`` creates a fresh variable at each occurrence and
is never reported. A binding belongs to one evaluation; the variable's
static type persists.

    >>> x = curry.free('x', type='Int')
    >>> answer = curry.solve(P['=:='](x, 3)).one()
    >>> answer.value, answer.bindings['x'], answer.bindings[x]
    (True, 3, 3)
    >>> curry.show(answer)
    '{x=3} True'
    >>> curry.solve(P['=:='](x, 4)).one().bindings[x]
    4
    >>> split = curry.parse('xs ++ [3] =:= [1,2,3] where xs free')
    >>> curry.show(curry.solve(split).one())
    '{xs=[1,2]} True'

Rigid arithmetic on an unknown variable can suspend.  Lesson 06 catches
``SuspensionError`` and then binds the variable with concurrent conjunction
``&`` so arithmetic can resume.  See :doc:`../CurryPrimer/Semantics` for
residuation and :ref:`13 <example-13>` and :ref:`17 <example-17>` for
applications of unification.

.. _set-functions:

Encapsulated search
===================

:ref:`08: Permutation sort <example-08>` collects permutations with a set
function and reads the returned ``Values`` multiset.  Multiplicity is
preserved; ``len``, iteration and membership work on the finite collection.

    >>> SF = curry.import_('Control.SetFunctions')
    >>> values = curry.eval(SF.set0(curry.choice(1, 2))).one()
    >>> isinstance(values, curry.Values), sorted(values)
    (True, [1, 2])
    >>> len(values), 2 in values
    (2, True)

A choice inside the capsule contributes to its collection.  An argument
choice outside gives a collection per alternative.  A Python-held term
shared inside and outside ``set0`` follows weak encapsulation: whichever
evaluation owns it first decides the collection.  ``SF.set1(P.id, term)``
puts the choice outside deliberately; a free argument narrows outside too,
giving a set per binding.  See :doc:`../CurryPrimer/Semantics` for the full
rules, :ref:`10: N queens <example-10>` for an application, and
:ref:`25: Perfect hash <example-25>` for program search.

.. _typed-errors:

Errors
======

:ref:`01 <example-01>` catches errors at construction and at a pull;
:ref:`06 <example-06>` adds suspension.  All public errors descend from
``CurryError(Exception)``.  ``CurryTypeError`` also derives from TypeError;
its children distinguish conversion, mismatch, arity, missing instance,
defaulting, type syntax and interface errors.  For example:

    >>> try:
    ...   P.ord('A')
    ... except curry.ConversionError:
    ...   print("use curry.Char('A')")
    use curry.Char('A')
    >>> results = curry.eval(H.bad)
    >>> try:
    ...   next(results)
    ... except curry.DivisionByZeroError as error:
    ...   print(error)
    division by zero: div 1 0

``EvaluationError`` covers errors reached while running, including
``SuspensionError``, ``DivisionByZeroError``, I/O errors and nondeterminism
inside I/O.  ``NoValueError`` and ``ManyValuesError`` describe ``one()``
cardinality. ``IntOverflowError`` marks a bounded conversion that leaves its range in
a runtime step: ``chr`` outside the code point range and ``round``,
``truncate``, ``floor`` or ``ceiling`` of a non-finite Float. It is raised
from ``next``.  ``CompileError`` carries
the front end's report and source location.  Lookup, session, load and
prerequisite errors name the operation to correct.  The complete public
error tree is in :doc:`../Reference/curry`; callers can catch either a
specific leaf or ``CurryError``.  A failed search raises no error; its ``Results`` is empty.

A shared free variable keeps the type inferred by its first use.  Reusing
it at an incompatible type raises ``CurryTypeError`` during construction.
An iterator represents one homogeneous Curry list: its context fixes the
element type or its first item fixes it when the context leaves it open.
A later incompatible item raises ``ConversionError`` when it is drawn;
``typeof`` does not draw items.

.. _goal-defaulting:

Defaulting an ambiguous goal
----------------------------

Class constraints default as in the PAKCS REPL: Num and Integral to Int,
Fractional and Floating to Float, Monad to IO and a lone Data to Bool.
Other ambiguous constraints raise ``DefaultingError`` and require a type.
A held partial application has already been typed; a later application
unifies with that type.

    >>> try:
    ...   curry.eval(P.read('5'))
    ... except curry.DefaultingError:
    ...   print('state the result type')
    state the result type
    >>> curry.eval(curry.term(P.read('5'), type='Int')).one()
    5

.. _session-control:

Metadata and session control
============================

:ref:`03: Metadata <example-03>` reads ``info(M).name``, ``file``,
``symbols`` and ``types``.  Types live in metadata; qualified lookup can
import the owning module as needed.

    >>> curry.path.insert(0, '.')
    >>> Peano = curry.import_('Peano')
    >>> curry.info(Peano).name
    'Peano'
    >>> [c.name for c in curry.type('Peano.Nat').constructors]
    ['O', 'S']
    >>> curry.symbol('Data.List.nub').fullname
    'Data.List.nub'
    >>> P['=:='].symbol.fullname
    'Prelude.=:='

``import_`` returns a loaded module as it was loaded.
``curry.reset()`` followed by the import reads an edited source.
A PathLike or a string with a
source suffix or path separator names a file; other strings name modules on
``curry.path``.
``curry.modules`` and ``curry.flags`` are read-only mappings.  Edit or
replace ``curry.path`` to change the search path.

:ref:`04: Session <example-04>` demonstrates the complete workflow.
``compile`` registers source under ``name=``, its module header or a fresh
``Interactive_N``.  Reset the session and compile again after an edit;
held terms become stale:

    >>> M = curry.compile('answer :: Int\nanswer = 41', name='Session')
    >>> old = M.answer
    >>> curry.reset()
    >>> M = curry.compile('answer :: Int\nanswer = 42', name='Session')
    >>> curry.eval(M.answer).one()
    42
    >>> try:
    ...   curry.eval(old).one()
    ... except curry.StaleError:
    ...   print('build the term again from M')
    build the term again from M

Loaded modules are served from memory until reset.
After editing a file, call ``curry.reset()`` and run the import lines again.
See :doc:`../AfterAnEdit` for the loop and for data that changes during a run.
To compile another text module without resetting, leave out ``name=``
and its module header to get a fresh name.
``wait(M)`` waits for the whole-module compile of ``M`` that the C++
backend of the JIT runs in a child process; ``wait()`` joins all of them.
Under LLVM there is nothing to wait for and both return at once.  ``reset(**flags)`` starts a new session,
retains the search path, leaves Prelude registered and stales earlier
terms, variables and modules.

Reset keeps compiled objects loaded; see :doc:`../AfterAnEdit` for
loading changed code in a new session or process.

``save(M, path)`` writes a shared object.
``load(path)`` registers it; loading the same file again returns the same
module.  A file that is not a saved object or an already registered name
from another file, raises ``LoadError``.  ``save(M, path, main=M.answer)``
writes an executable program that loads its embedded object and prints
that goal's answers.  Lesson 04 runs both forms in a temporary directory.

On Windows, ``curry.save(..., main=...)`` builds a small native launcher
that runs the program with Python. It embeds the module and uses the saving
interpreter and falls back to ``python`` on PATH when that file is gone.
It needs a matching Sprite installation. The launcher has no runtime DLL
dependency; the Python child loads the runtime from the installation.

.. _definition-digests:

Which definitions produced a value? (experimental)
--------------------------------------------------

Start with the qualified name of the entry point and its ``closure_digest``.
If ``entry`` calls ``step`` and ``step`` calls ``price``, changing the rule
for ``price`` changes the digest of ``entry`` even when its own text stays
the same. You can read the digest before running the program:

    >>> M = curry.compile('price = True\nstep = price\nentry = step', name='Prices')
    >>> info = curry.info(M)
    >>> entry = info.definitions['Prices.entry']
    >>> entry == M.entry.symbol
    True
    >>> info.compilation.scheme
    'sprite-definitions-sha256-draft1'
    >>> entry_key = (entry.fullname, entry.closure_digest)
    >>> len(entry_key[1])
    64
    >>> 'Prices.step' in entry.references
    True

The digest is a lowercase SHA-256 hex string. Sprite groups mutually
recursive definitions and hashes the sorted own digests of the group and
the sorted roll-ups of the other groups it refers to. **Members of one
group share a roll-up**, so keep the entry name. The walk follows imports
in the loaded program. It does not use paths, load order, search strategy,
answer order, backend inlining or machine code generated for the module.
The first read can parse the companion files of the modules it reaches.
Sprite keeps the records and roll-ups until reset. Old metadata then raises
``StaleError``. If Sprite cannot verify the required text, for example
for a saved object without its ICurry, it raises ``DefinitionUnavailableError``.

Building a cache key
^^^^^^^^^^^^^^^^^^^^

For persistent results include the entry name and roll-up,
``info.compilation.scheme``, ``info.compilation.build_digest``, the typed
argument and result schema, the arguments and any additional producer
identity you need.

**A roll-up follows definitions, not arguments supplied by the caller.**
For example, ``total :: Area a => [a] -> Int`` takes a hidden argument:
the dictionary containing the methods of the chosen ``Area`` instance.
Changing how ``Area Shape`` computes the area of a circle can change the
answer without changing ``M.total.symbol.closure_digest``. Even the argument type's
roll-up can miss the change: an orphan ``Area Bool`` instance lives in a
module that defines neither ``Area`` nor ``Bool``.

Check ``M.total.symbol.takes_dictionaries``. This read-only boolean is
true when the interface type has class constraints, including those of
a class method. It is false for constructors and for functions such as
``Prelude.id``. An instance function counts only if it takes dictionaries
itself, not just because it returns one. Generated helpers without a
function signature return false. After the module's definition index is
loaded, the check takes constant time and reads no function body.

When the flag is true, key a monomorphic wrapper or add the roll-ups of
the instances you pass. **The API does not report which instances a typed
call supplied.**

* Define a monomorphic wrapper in Curry, for example
  ``shapeTotal :: [Shape] -> Int`` with ``shapeTotal xs = total xs``.
  Use the wrapper's name and roll-up as the entry key. The compiler puts
  the dictionary reference in the wrapper, so its roll-up covers the instance.
* If you know which dictionaries the call supplies, keep the key for
  ``total`` and add each dictionary's qualified name and roll-up in argument
  order. Look up ``info.definitions[qualified_name].closure_digest`` in the
  module defining that instance. Include any dictionaries used to build
  those arguments too. The mapping lists definitions, not the choices
  made for a particular call.

Likewise, ``uses f x = f x`` names ``Prelude.apply`` but cannot name the
callback you supply. Include its identity too, and account for replacement
primitives and external state yourself. Cache multiple answers only when
complete, in an order-independent set or map. Neither the first answer
nor a prefix of a search is identified by the definitions.

What the digests cover
^^^^^^^^^^^^^^^^^^^^^^

For a client that selects dependencies itself, ``definition_digest`` covers
the function's own ICurry after translation and before backend optimization.
It retains the qualified name, arity, visibility, needed arguments, literals,
assignments, calls and branches. Local variables are numbered by first use
in the record. Comments and local spellings do not enter it. A lifted local
function, lambda, set capsule or case helper belongs to its enclosing
definition when the generated name, visibility and reference agree.
Sprite numbers those helpers in order of first reference and includes their
bodies in the owner's digest. For example, inserting a lambda elsewhere
can rename ``f._#lambda1`` to ``f._#lambda2`` without changing ``f``.
An original function named ``f_CASE0`` has an interface entry and stays
separate. Undecidable names keep their spelling and can cause extra misses.
These are identities of compiled definitions, not a test of equivalence.

``references`` gives sorted, distinct, qualified names, with the actual
helper spellings for lookup. It includes calls, partial applications,
constructors in patterns and named types in the interface signature.
``info.definitions`` is a read-only mapping of all ICurry functions,
including private helpers. Unlike ``info.symbols`` it also lists instance
dictionaries and method implementations. Backend-generated names such as
``_litfallbackN`` can appear in ``info.symbols`` without an ICurry definition.
Reading ``closure_digest``, ``definition_digest`` or ``references`` on such
a symbol raises ``DefinitionUnavailableError``.

A constructor leads to its data type. For example,
``info.types['Token']`` in a module defining ``Token`` has the same three
properties. Its own digest covers the ordered constructors and field types,
type parameters and kinds, visibility, data versus newtype, and local
instance schemes and implementations. Its references include field types
and those instance functions. This covers explicit and derived instances
without distinguishing how they were written. These edges from types to
local instances can pull a large part of the Prelude into one recursive
group. A method change can invalidate clients of the type even if they
never call that method.

``info.compilation`` is an immutable ``CompilationInfo``. Its ``scheme``
names this experimental format; there is no promise across releases.
An external contributes its name and ``build_digest``. A roll-up that
reaches one therefore changes with the runtime build and can differ across
platforms and wheels. Sprite fingerprints these installed inputs once per
process, on first use (Python paths below are relative to ``curry``):

* The runtime library, the native ``_curryrtbindings`` extension and
  ``lib/curryrt-helpers.bc`` when installed.
* All ``.py`` sources shipped in the Sprite Python package. These include
  the built-in library specifications and evaluator in
  ``backends/generic/currylib`` and ``backends/generic/eval``, the C++
  backend interface, loader, image and bytecode writers and JIT, the
  FlatCurry reader (``toolchain/flat2icurry/flatcurry.py``), the signature
  table and defaulting rules (``typecheck/sigtable.py`` and
  ``typecheck/defaulting.py``), and even the command-line tools.
  The following subset enters through the C++ generator's source
  fingerprint: ``compiler.py``,
  ``materialize.py`` and ``passthrough.py`` in ``backends/cxx``,
  ``compiler.py`` and ``renderer.py`` in ``backends/generic``,
  ``interpreter/optimize.py``, ``toolchain/_icurry2image.py``,
  ``toolchain/_loadcurry.py`` and the Python files directly in ``icurry``,
  ``icurry/analysis`` and ``icurry/types``.

This fixed inventory excludes application and third-party Python files,
type stubs, linked dependencies, Python and LLVM versions, generated
module images and objects, runtime registrations and external state.
It assumes an unchanged installation for the life of the process.

``route``, ``route_version`` and ``frontend_version`` describe the current
configuration. ``frontend_digest`` identifies the configured translation
route when available, otherwise it is the empty string. These fields are
not a receipt for the tools that produced the loaded module. The original
options are unknown (``options`` is ``()``).


.. _io-streams:

I/O and streams
===============

An ``IO t`` goal runs its effects when evaluation advances and returns its
action result.  :ref:`09: Streams <example-09>` adds the output channel:
``Sprite.Stream.yield`` hands whole deterministic values to Python, one at
a time.  Start with a finite action before an infinite producer:

    >>> curry.path.insert(0, '09-streams')
    >>> from curry.lib import Streams as S
    >>> s = curry.stream(S.threeOut)
    >>> s.result is None
    True
    >>> list(s)
    [1, 2, 3]
    >>> curry.show(s.result)
    '()'
    >>> totals = curry.stream(S.totalsOut)
    >>> list(totals), totals.result
    ([1, 3, 6], 6)
    >>> from itertools import islice
    >>> primes = curry.stream(S.primesOut)
    >>> try:
    ...   print(list(islice(primes, 10)))
    ... finally:
    ...   primes.close()
    [2, 3, 5, 7, 11, 13, 17, 19, 23, 29]

``curry.stream`` takes an ``IO t`` goal.  Nothing runs at the
call; each pull runs to the next yield and converts that whole value.
After exhaustion, ``Stream.result`` holds the action's return value.
Exhaust a stream or close it to release its paused run.  A choice in the
action or its yielded value raises ``NondetError`` at that pull and ends
the stream.  Yields inside capsules or nested evaluations are refused;
set functions inside streamed actions are allowed.

``sprite-exec Streams.curry -g threeOut`` writes one yielded value per
line, with no result line for IO ().  :doc:`../REPL` covers interactive I/O,
commands and exit statuses; the tools use ``curry.show`` to print values
and named answers.

.. _important-notes:

Type signatures and front-end reuse are described under
:ref:`goal-defaulting` and :doc:`/CompilationOptions`.

.. _curry-packages:

Curry packages
==============

The Curry Package Manager resolves and downloads Curry packages.
Use your own ``cypm``. Set ``CURRY_BIN=/path/to/install/bin/sprite`` in
``.cpmrc``, or pass ``cypm -d CURRYBIN=/path/to/install/bin/sprite`` on each
command, to select Sprite as the Curry system. The version probe reports
``sprite``; packages with compiler constraints must explicitly allow it. In a project with a ``package.json``
that lists its dependencies, run::

    cypm install
    cypm exec sprite

To run a source file instead, use::

    cypm exec sprite-exec Main.curry

``cypm test`` runs the package's declared test suites. It needs CurryCheck;
without it CPM only compiles the modules. CurryCheck invokes the Curry system
that compiled CurryCheck, so installing a PAKCS CurryCheck does not test Sprite.
Sprite supplies private ``curry/bin/curry``, ``curry/bin/cleancurry`` and
``curry/bin/cypm`` launchers in the
installation (also in the wheel's resources); these add no commands to PATH.
The CPM launcher selects Sprite and forwards to CPM beside the configured
PAKCS tool, falling back to CPM on PATH.
Build CurryCheck with ``cypm -d CURRYBIN=sprite install currycheck``.

The package index currently omits Sprite from compiler compatibility lists,
including base, so CPM refuses packages under Sprite until the index lists it.
For testing only, use a scratch CPM home and copy the downloaded index::

    export HOME="$(mktemp -d)"
    cypm update
    cypm -d CURRYBIN=pakcs install currypp
    export PATH="$HOME/.cpm/bin:$PATH"
    export SPRITE_DISABLE_SYSLIB_CHECKS=1
    python scripts/cpm-test-overlay.py "$HOME/.cpm/index" "$HOME/sprite-index"
    cypm -d REPOSITORYPATH="$HOME/sprite-index" -d CURRYBIN=sprite checkout currycheck -o "$HOME/currycheck-download"
    python scripts/cpm-test-overlay.py "$HOME/.cpm/index" "$HOME/sprite-index" --packages "$HOME/.cpm/packages"
    cypm -d REPOSITORYPATH="$HOME/sprite-index" -d CURRYBIN=sprite install currycheck

From the package directory, invoke its declared suites with::

    cypm -d REPOSITORYPATH="$HOME/sprite-index" -d CURRYBIN=sprite test

The current CurryCheck source contains a quoted preprocessor pragma that
Sprite's preprocessor-presence check recognizes as active. Keep ``currypp``
available during installation; this check needs a separate toolchain fix.
The preprocessor may be built with PAKCS; CurryCheck must be built with Sprite.

EasyCheck supplies its own ``Test.Prop`` interface, which follows the same
path rules as other ordinary library modules. CurryCheck runs on Sprite.
The local prerequisite for property execution is the ``sqlite3`` program
that CurryCheck needs.

The weekly ``CPM index`` workflow (also available through
``workflow_dispatch``) runs the package versions pinned in
``tests/data/cpm/index-expected.json`` with the test-only index overlay.
Dependency resolution uses the recorded snapshot too. An incomplete
expectation file blocks execution until the survey is completed. The job prepares a
private CurryCheck 4.0.0 with ``scripts/cpm-currycheck-prepare.py`` to select
explicit test-data generators for Sprite and read Prelude types from the
pinned interface; package properties are unchanged.
Its private CPM configuration selects the overlay for nested CPM commands too.
It uploads the package results and logs, fails on regressions of packages
expected to pass, and reports exceptions that now pass. Sprite defects with
tracked issues use the ``open`` class: the recorded failure is accepted,
a different failure fails the job, and a passing suite is reported.
Known exceptions
are classified as failures also reproduced with PAKCS 3.10.0, dependencies
on PAKCS-only features (including strong encapsulation), missing system
tools, or the reserved-module rule for source copies in the base and
setfunctions packages. Download failures remain
separate network results. Newer compatible versions are listed for review.

The script adds ``"sprite": ">= 0.9.0"`` to every compatibility list that
names PAKCS. CPM also reads metadata from downloaded packages; ``--packages``
applies the same change to those scratch copies after checkout. It preserves
the original index. Neither this script nor its
overlay is installed for users. Sprite still identifies itself as ``sprite``.

``cypm exec`` sets ``CURRYPATH`` to the dependency source directories.
Sprite also recognizes the local layout directly. When the working
directory has both ``package.json`` and ``.cpm/packages/``, importing
``curry`` adds the project's ``sourceDirs`` first, then those of each
installed package under ``.cpm/packages/<name>-<version>/``. A missing
``sourceDirs`` means ``["src"]``. Packages follow directory-name order;
each package keeps its declared source-directory order. These paths follow
``CURRYPATH`` and precede the installed library.
The discovery runs once
at import and logs the packages at INFO. ``SPRITE_CPM_PATH=0`` disables it.
Thus ``python -m curry`` works from the project root after installation,
without ``cypm exec``.

The first file on the Curry path defines a module, including a library module.
A loaded module keeps its name until reset; another import returns
it, warning if an explicitly named file differs.
Names implemented by the runtime are reserved: an outside file with such a
name is refused with a message naming both files.
A replacement must export what the library's importers use.
Products compiled against another version of an import are rebuilt, privately
when their directory is not writable.

From Python, inspect or change ``curry.path``. To discover another project,
use ``curry.cpm_path(root)``; it returns a list of source directories without
changing the current path. For example::

    import curry
    curry.path[:0] = curry.cpm_path("another-project")

This reads local metadata only. Run ``cypm install`` to resolve dependencies;
Sprite does not download packages. Pure Curry modules run through the runtime.
A module that needs a primitive Sprite lacks currently fails at import with
"not implemented".
