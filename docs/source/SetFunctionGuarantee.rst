The set function guarantee
==========================

``set1 f x`` collects the values of ``f x``. Choices made in the body
of ``f`` belong to the search **inside** the call. Choices in ``x`` stay
**outside**. A *world* decides each outside choice and gives each
outside free variable a value with no variables left in it. Shared uses
get the same decision.

**The strong guarantee.** Suppose that at **every set function call**
the program reaches, including calls made inside a set function's body,
every argument the function looks at has a value in every world:
it neither fails nor loops. Suppose also that every search inside terminates.
Then each call gives exactly the set of the function's values in that
world. No call fails. If there are no values, the call gives the empty
set. Neither the order of pattern matching nor the schedule changes
that result.

A *schedule* decides which branch of the search runs next and for how
long (:doc:`SearchOrder`). The guarantee is for programs that use sets
as sets, without relying on order or counting copies. The conditions
must hold in each order you compare. Arguments include those already
supplied to a partially applied function and variables a function
captures from its surroundings.

Five rules for writing calls
----------------------------

The examples use ``Control.SetFunctions``. ``isEmpty`` asks whether a
set has no values. ``failed`` has no value. Here ``bad`` is a Boolean
computation that fails: ``bad = head []``.

1. Give every set function call, nested ones too, arguments that cannot
   fail. A choice is fine: in ``set1 not x`` with ``x = True ? False``,
   each choice gives ``not`` a Boolean.
2. If failure should mean "no values", put the computation in the body.
   ``isEmpty (set1 (\_ -> bad) True)`` gives ``True``.
3. If failure should prevent the call, evaluate the argument first.
   Use ``set1 f $! x`` for the outermost constructor or ``set1 f $!! x``
   for the whole value.
4. Make sure the search inside ends. For instance, both branches
   of ``set1 (\a -> not a ? True) x`` finish for either Boolean ``x``.
5. When the argument and the body can both fail, do not rely on the
   result. It is defined, but can depend on the order of pattern matching.
   With ``g True True = True``, the result of
   ``isEmpty (set1 (\z -> g z bad) failed)`` depends on which argument
   ``g`` tests first.

The fine print: an argument that fails outside
----------------------------------------------

An *alternative* is one way of deciding the choices inside the call.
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
  alternatives, even if some stopped outside.
* With no values, the call gives the **empty set** when every
  alternative fails on its own. This is an answer.
* If every alternative fails on its own or stops outside, and at least
  one stops outside, the call gives **a failure** (``failed``). The
  call ends and that world has no answer. An inside failure in a
  different alternative cannot cancel an outside failure.

For a fixed order of pattern tests, these results do not depend on
which alternative the schedule runs first.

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
................................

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

A failure keeps its origin even when failures from two levels compete.
Here ``set2`` collects the values of a function of two arguments:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: h :: Bool
   :end-at: level =

The first alternative of ``h`` needs ``a``, which fails outside both
calls. The second needs the ``failed`` supplied by ``g2``, outside
the inner call but inside the outer one. Neither gives a value. The
second failure cannot erase the first: ``level`` has no answer.

The left-first results for ``g`` and integer addition and the result
for competing failure levels are provisional.

What is not promised
--------------------

An answer *covers* a world if the world agrees with its variable
bindings and outside choices. A variable left free can stand for any
value of its type. On every schedule, the answers covering a world
must give exactly that world's result. Sprite does not promise how many
answers there are, how they split the worlds, or how far an outside
variable is narrowed (bound to a more specific value).

Nor does Sprite promise the order of values or the number of copies.
Reading the first element of ``valuesOf`` or counting its elements can
give different results on different schedules. This also matters if
you use that observation inside another set function.

Termination and the first value
--------------------------------

**Undefined (may not terminate)** means that an alternative never
ends and the search cannot settle the result. Sprite may run forever
or suspend. A loop is not a finite failure and does not establish
that a set is empty.

A first value settles ``isEmpty`` and ``notEmpty`` immediately. They
answer ``False`` and ``True`` respectively without waiting for the rest.
For example, with ``loop = loop`` of type ``Bool``, both tests below
finish as soon as they find ``True``. ``set0`` searches the expression
it is given.

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Guarantee.curry
   :language: haskell
   :start-at: emptyNow =
   :end-at: nonemptyNow =

Examples
--------

**One set per world.** Here ``x`` goes with the set it produced:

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

The same world rule applies to unification inside the call. The
constraint ``x =:= y`` succeeds when ``x`` and ``y`` can be made equal.
So ``isEmpty (set2 (=:=) x y)`` gives ``False`` in worlds where the two
Booleans are equal (the set contains ``True``) and ``True`` elsewhere.

**Forcing the argument.** ``const True`` ignores its argument:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: force =
   :end-at: deep =

``force`` has no answer because ``bad`` fails before the call.
``shallow`` gives ``False``: the list constructor is enough for ``$!``.
``deep`` has no answer because ``$!!`` also evaluates the element.

**Two alternatives, no values.** In
``isEmpty (set1 (\a -> not a ? failed) failed)`` the first alternative
stops outside. The second fails inside. The call fails; it does not
return ``True``.

.. note::

   These rules describe the intended results. Current Sprite can miss
   the empty set for ``(z, bad)``, return ``[]`` for ``level``, or
   report a nonempty set for unequal worlds when both Booleans in the
   unification example are free.

Open cases
----------

* May depth-first search loop forever on the left in
  ``isEmpty (set1 (\_ -> loop ? True) True)``, or must it give ``False``?
* ``ensureNotFree`` waits for a variable to be bound. May
  ``isEmpty (set1 ensureNotFree x) where x free`` wait forever,
  or must it give ``False`` for both Boolean worlds?
