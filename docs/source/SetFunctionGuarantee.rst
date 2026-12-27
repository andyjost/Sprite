The set function guarantee
==========================

``set1 f x`` collects the values of ``f x``. Choices made in the body
of ``f`` belong to the search **inside** the call. Choices that select
the function ``f`` or its argument ``x`` stay **outside**. A *schedule*
is the order in which Sprite runs the branches of a search, and for how
long (:doc:`SearchOrder`).

A *world* decides each outside choice and gives each outside free
variable a value with no variables left in it. If a choice or a variable
is used twice, a world gives both uses the same decision.

**The strong guarantee.** Suppose that in every world, every set
function call in the program, nested ones included, meets three
conditions:

* The function and every part of an argument that it looks at have a value.
* The search inside ends.
* No function waits for a free variable from outside that nothing binds.
  ``ensureNotFree``, arithmetic and comparisons of numbers or characters
  can all wait for such a binding.

Then in each world the result of a call is exactly the set of the
function's values in that world. No call fails. If there are no values,
the call gives the empty set. Neither the order of pattern matching nor
the schedule changes that result.

The guarantee is for programs that use sets as sets, without relying
on order or counting copies. When you compare two orders of pattern
matching, the conditions must hold in both. Arguments include those
already supplied to a partially applied function and variables a
function captures from its surroundings.

Five rules for writing calls
----------------------------

The examples use ``Control.SetFunctions`` and ``fromJust`` from
``Data.Maybe``. ``isEmpty`` asks whether a set has no values.
``failed`` has no value. A goal that fails has no answer.
Here ``bad = head []`` and ``loop = loop`` both have type ``Bool``.
The first fails; the second never ends.

1. Give every set function call, nested ones too, arguments that cannot
   fail, including the arguments a function value holds and the variables
   it captures. A choice is fine: in ``set1 not x`` with ``x = True ? False``,
   each choice gives ``not`` a Boolean. The function itself must have a
   value too.
   ``isEmpty (set1 (failed :: Bool -> Bool) True)`` has no answer.
   In ``set1 (fromJust (lookup k t)) x``, the table must hold a function
   for ``k``: a missing key is an error, and a failing entry gives no answer.
2. If failure should mean "no values", put the computation in the body.
   ``isEmpty (set1 (\_ -> bad) True)`` gives ``True``.
3. If failure should prevent the call, evaluate the argument first.
   Use ``set1 f $! x`` for the outermost constructor or ``set1 f $!! x``
   for the whole value. ``isEmpty (set1 (const True) $! bad)`` fails;
   ``isEmpty (set1 (const True) bad)`` gives ``False``.
4. Make sure the search inside ends.
   ``isEmpty (set1 (\_ -> loop) True)`` never answers: a loop is not a
   failure.
5. When the argument and the body can both fail, do not rely on the
   result. It is defined, but can depend on the order of pattern matching.
   With ``g True True = True``, the result of
   ``isEmpty (set1 (\z -> g z bad) failed)`` depends on which argument
   ``g`` tests first.

What is not promised
--------------------

An answer *covers* a world if the world agrees with its variable
bindings and outside choices. A variable left free can stand for any
value of its type. Under the guarantee, the answers covering a world
must give exactly that world's result on every schedule. Sprite does
not promise how many answers there are, how they split the worlds, or
how far an outside variable is narrowed (bound to a more specific value).

Nor does Sprite promise the order of values or the number of copies.
Reading the first element of ``valuesOf`` or counting its elements can
give different results on different schedules. This also matters if
you use that observation inside another set function.

Termination and the first value
--------------------------------

An *alternative* is one way of deciding the choices inside the call.
**Undefined (may not terminate)** means that an alternative never
ends and the search cannot settle the result. Sprite may run forever
or suspend. A loop is not a finite failure and does not establish
that a set is empty.

A first value settles ``isEmpty`` and ``notEmpty`` immediately. They
answer ``False`` and ``True`` respectively without waiting for the rest.
For example, both tests below finish as soon as they find ``True``.
``set0`` searches the expression it is given.

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Guarantee.curry
   :language: haskell
   :start-at: emptyNow =
   :end-at: nonemptyNow =

The search inside a set function follows the same strategy as the
search outside. Under a fair strategy, such as the default ``fair``,
``isEmpty (set1 (\_ -> loop ? True) True)`` gives ``False``. Under
a strategy that is not fair, such as ``dfs``, the search can stay on
the left alternative forever without reaching ``True``.

Examples
--------

**One set per world.** The pair keeps each choice of ``x`` beside the
set computed from it:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: coinSets =
   :end-at: coinSets =

The set contains only ``False`` in the ``True`` world and only ``True``
in the ``False`` world. There is no world with both in one set.

**One answer can cover two worlds.** Let ``x`` be a free Boolean:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Guarantee.curry
   :language: haskell
   :start-at: cover x =
   :end-at: cover x =

Only the first alternative needs ``x``. Both worlds have a nonempty
set. One answer ``(False, x)`` with ``x`` free is correct. So are two
answers ``(False, False)`` and ``(False, True)``.

The same world rule applies to unification inside the call. ``set2``
collects the values of a function of two arguments. The constraint
``x =:= y`` succeeds when ``x`` and ``y`` can be made equal.
So ``isEmpty (set2 (=:=) x y)`` gives ``False`` in worlds where the two
Booleans are equal (the set contains ``True``) and ``True`` elsewhere.
For a known exception with two free Booleans, see `Current Sprite`_.

**Forcing the argument.** ``const True`` ignores its argument:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: force =
   :end-at: deep =

``force`` has no answer because ``bad`` fails before the call.
``shallow`` gives ``False``: the list constructor is enough for ``$!``.
``deep`` has no answer because ``$!!`` also evaluates the element.

.. _Current Sprite:

.. note::

   Current Sprite can report a nonempty set in a world where the call
   fails to match or unify a free variable from outside: with two free
   Booleans in ``set2 (=:=) x y``, or one free ``Int`` in
   ``isEmpty (set1 (\z -> z =:= 1) x)``, whose answer leaves ``x`` free.
   That answer claims ``False`` even for ``x = 2``, where the set is
   empty. Unifying two free integers can give the same wrong result or
   add an extra value to a nonempty set.

   * Combining an emptiness test on a free ``Int`` with a constraint
     on the same variable can lose answers.
   * After a binding by ``=:<=``, two uses of a shared call can make
     different choices (issue #251, see :doc:`Status`).
   * When ``&`` rejects ``False`` inside the call, Sprite can miss the
     empty set. ``isEmpty (set1 (\z -> z & True) False)`` gives no
     answer instead of ``True``.

The fine print: an argument that fails outside
----------------------------------------------

Waiting for a binding is not a failure. For example,
``isEmpty (set1 ensureNotFree x) where x free`` suspends on every
schedule because nothing binds ``x``. The third condition excludes
this case from the guarantee.

A program that follows rule 1 never meets the cases below.

For each world, consider the alternatives separately. Start at the
body. At a function, follow the tests the compiler made from its
patterns. If a test fails, that path ends. At a constructor, such as
a pair, follow **every** field to get a value. A part of an expression
is *needed* if one of these paths reaches it. An unused argument need
not succeed.

An alternative **fails on its own** if any such path ends in a failure
made inside. It **stops outside** if it has no value, all its paths
end, and none fails inside: it needed an argument that failed outside.

* If any alternative gives a value, collect the values from **all**
  alternatives, even if some stopped outside. The set is complete only
  once every alternative has ended.
* With no values, the call gives the **empty set** when every
  alternative fails on its own. This is an answer.
* If every alternative fails on its own or stops outside, and at least
  one stops outside, the call gives **a failure** (``failed``). The
  call ends and that world has no answer. An inside failure in a
  different alternative cannot cancel an outside failure.
* Otherwise some alternative never ends, and the result is undefined
  (see `Termination and the first value`_).

For a fixed order of pattern tests, these results do not depend on
which alternative the schedule runs first.

**Two alternatives, no values.** In
``isEmpty (set1 (\a -> not a ? failed) failed)`` the first alternative
stops outside. The second fails inside. The call fails; it does not
return ``True``. In ``isEmpty (set1 (\a -> not a ? id a) failed)``
both alternatives stop outside. This goal also has no answer.

Fields and ordinary need
........................

Let ``z`` be the argument supplied as ``failed``. Compare these bodies
using the following definition:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/FailureProbes.curry
   :language: haskell
   :start-at: both True
   :end-at: both False

* ``(z, bad)`` and ``(bad, z)`` both give the empty set. Both fields
  are needed. The failure of ``bad`` is enough to rule out the pair
  from inside. A constructor gives neither field priority.
* ``both z bad`` makes the call fail. To choose a rule, ``both`` needs
  ``z``. It cannot get past that failure to ask for ``bad``.
* ``both bad z`` gives the empty set. The first test reaches ``bad``
  inside. It never asks for ``z``.

This is ordinary need, not a choice of which argument to scan first.
Both rules of ``both`` inspect the first argument.

When the order decides
......................

The results in this section for ``g``, for ``+`` and for ``level``
are provisional.

Sometimes a function needs two arguments and the patterns do not say
which to test first. In this example the compiled pattern tests start
on the left:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: g True True
   :end-at: g True True

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: matchL x =
   :end-at: matchR x =

``matchL failed`` has no answer: ``g`` asks for ``z`` first.
``matchR failed`` gives ``True``: ``g`` asks for ``bad`` first.
The same distinction applies to strict operations, which must evaluate
their operands. For integers the Prelude evaluates the left operand of
``+`` first. With ``badInt = head []`` of type ``Int`` and ``z`` again
supplied as ``failed``, ``z + badInt`` makes the call fail, while
``badInt + z`` gives the empty set.

Even a function passed as an argument can carry a failing argument:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: heldL =
   :end-at: heldR =

``const bad`` is a function value, but ``f True`` asks for the ``bad``
it holds. That failure comes from outside. So ``heldL`` has no answer
and ``heldR`` gives ``True``.

Why the rule covers nested calls
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Both outer calls here get ``True``. But the inner calls in ``matchL``
and ``matchR`` get ``reject True``, which fails. ``sortValues`` shows
the values as a sorted list.

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: reject True =
   :end-at: outerR =

In ``outerL`` the inner call needs the failing argument. Its failure
comes from **inside the outer body**, so the outer set is empty:
``[]``. In ``outerR`` the inner call reaches its own ``bad`` instead.
Its set is empty, so ``isEmpty`` gives ``True``. That is a value of
the outer body: ``[True]``.

Here the outer body just sorts the values of the inner call.
When an inner call fails, the outer call fails too if at least one
failing argument that the inner call needed also came from outside the
outer call. A failure made inside the outer call cannot hide it:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: h :: Bool
   :end-at: level =

The first alternative of ``h`` needs ``a``, which fails outside both
calls. The second needs the ``failed`` supplied by ``g2``, outside
the inner call but inside the outer one. Neither gives a value. The
second failure cannot erase the first: ``level`` has no answer.

.. note::

   Current Sprite can miss the empty set for ``(z, bad)`` and returns
   ``[]`` for ``level``.
