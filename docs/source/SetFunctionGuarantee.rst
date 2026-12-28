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

**The guarantee.** In each world you get exactly the set of the
function's values in that world. If the body gives no values, you get
the empty set, not a failure. Neither the search strategy nor the order
of pattern matching changes the set.

For this to hold, make sure that in every world, for every set
function call in the program, nested ones included:

* The function and **all** its arguments have values, even arguments
  the body ignores. This includes arguments already supplied to a
  partially applied function and variables a function captures from
  its surroundings.
* The search inside the call ends. A wait for a binding that never
  comes does not count as an end. ``ensureNotFree``, arithmetic and
  comparisons of numbers or characters can all wait for a binding.

The guarantee is for programs that use sets as sets, without relying
on order or counting copies. When you compare two orders of pattern
matching, the conditions must hold in both.

If you pass free variables into the call, the guarantee does not cover
two cases:

* A test against a literal needs an answer for all the other values.
  For example, with a free ``Int`` named ``x``, the answer ``True``
  to ``isEmpty (set1 (\z -> z =:= 1) x)`` would have to cover every
  integer except ``1``.
* The body unifies two free variables from outside the call without
  requiring them to be equal outside it. This applies even to Booleans.

In either case, give the variables values before the call.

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
5. A call with an argument that has no value is outside the guarantee.
   Which failure the body reaches can depend on the order of pattern
   matching.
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

After a lazy binding (``=:<=``), two uses of a shared call that reads
the bound variable can make different choices. The guarantee does not
cover such uses (:doc:`Status`).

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

An early answer leaves the rest of the search inside the call
unfinished, and what the rest would have done is then not fixed. If an
alternative that was cut off asks for a free variable from outside the
call, an answer can show that variable bound or free, and an answer can
arrive a different number of times. The answers stand for the same
values in every case. So after ``isEmpty``, ``notEmpty`` or the first
member of a set, do not rely on whether an outside variable is bound,
and compare distinct answers.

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

**Unification with given values.** ``set2`` collects the values of a
function of two arguments. For two given Booleans ``x`` and ``y``,
``isEmpty (set2 (=:=) x y)`` gives ``False`` if they are equal (the
set contains ``True``) and ``True`` if they differ. This example
requires the Booleans to have been chosen before the call.

**Forcing the argument.** ``const True`` ignores its argument:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: force =
   :end-at: deep =

``force`` has no answer because ``bad`` fails before the call.
``shallow`` gives ``False``: the list constructor is enough for ``$!``.
``deep`` has no answer because ``$!!`` also evaluates the element.

The fine print: an argument that fails outside
----------------------------------------------

Waiting for a binding is not a failure. For example,
``isEmpty (set1 ensureNotFree x) where x free`` suspends on every
schedule because nothing binds ``x``. The search inside does not end.

The cases below all break rule 1. A failing argument matters only
if the body asks for it. If an alternative gives a value, that value
belongs to the set even if another alternative needs a failing
argument. The set is complete only once every alternative has ended.

**When the search ends without a value**, you get the empty set if
all the failures came from inside the body. If the search encountered
even one failure from outside, the call fails. When there are both
inside and outside failures, the outside failure wins.

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Guarantee.curry
   :language: haskell
   :start-at: mixed x =
   :end-at: mixed x =

In ``mixed failed``, ``not a`` needs the failing argument. The other
alternative fails inside. The goal has no answer, not even ``True``.
In ``mixed True``, ``not a`` gives a value, so ``isEmpty`` gives ``False``.

Fields and ordinary need
........................

Let ``z`` be the argument supplied as ``failed``. Compare these bodies
using the following definition:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/FailureProbes.curry
   :language: haskell
   :start-at: both True
   :end-at: both False

* A pair needs values for both fields. Once one field fails, Sprite
  need not inspect the other. With a failure outside in ``z`` and a
  failure inside in ``bad``, do not count on ``(z, bad)`` and
  ``(bad, z)`` giving the same result.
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
The two failures are both outside the inner call, but only one comes
from outside the outer call:

.. literalinclude:: ../../tests/data/curry/setfn_guarantee/Orders.curry
   :language: haskell
   :start-at: h :: Bool
   :end-at: level =

The first alternative of ``h`` needs ``a``, which fails outside both
calls. The second needs the ``failed`` supplied by ``g2``, outside
the inner call but inside the outer one. Neither gives a value. The
second failure cannot erase the first: ``level`` has no answer.
