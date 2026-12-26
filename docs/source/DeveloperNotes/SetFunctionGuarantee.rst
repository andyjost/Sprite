The set function guarantee
==========================

What is a world?
----------------

A set function collects the values of a computation inside a boundary
called a capsule. A world decides every choice outside that boundary
and gives every outside free variable a ground value. Shared uses get
the same decision. This fixes the arguments, including those captured
by the function. Choices made inside still belong to the search.

The result in one world
-----------------------

* If the function has values, the result is the set of those values.
* If it has none and an alternative failed because it needed an outside
  argument that failed, the call fails. There is no answer.
* Otherwise the result is the empty set. This is an answer.

Within **one alternative**, only a failure that evaluation reaches
counts. If any field of a value fails inside, the alternative fails
inside, even when another field fails outside. Let ``bad = head []``
and let ``z`` fail outside. Then ``\z -> (z, bad)`` gives the empty set.

In a function call, the argument the function demands first decides.
With ``both True y = y`` and ``both False _ = failed``, ``\z -> both z bad``
makes the call fail, and ``\z -> both bad z`` gives the empty set.
Across **different alternatives**, an inside failure never cancels an
outside failure. An argument that is never used need not succeed.
None of this depends on the schedule.

The guarantee
-------------

A schedule says how the search runs alternatives: fair or depth-first,
and how often it rotates.

An answer covers a world when the world agrees with the answer's bindings
and with the outside choices it was computed under. A Boolean left free
can stand for either value. In every world and on every schedule, the
answers that cover the world give exactly the result above. When the
result is a failure, no answer covers the world.

This includes unification inside. In each world ``set2 (=:=) x y`` gives
``{True}`` when the outside ``x`` and ``y`` are equal and the empty set
otherwise. How the answers represent the unequal worlds is not promised.

What is not promised
--------------------

Neither the order of values nor the number of copies is specified.
Answers may split the worlds differently. There is no promise about
how far an outside variable is narrowed. Nor is the number of answers
promised. A program that reads the order or the number of values, such as
``head (valuesOf s)`` or ``length (valuesOf s)``, can answer differently
on different schedules.

Termination
-----------

The guarantee assumes terminating computations in the capsule.
But a first value settles ``isEmpty`` and ``notEmpty``. As soon as
the search finds one, they answer ``False`` and ``True`` respectively,
without waiting for the rest of the search to finish.

Three examples
--------------

* ``set1 not (True ? False)`` gives just ``False`` in the left world
  and just ``True`` in the right world, not both in one set.
* With ``x`` a free Boolean, consider
  ``(isEmpty (set1 (\a -> not a ? True) x), x)``. Only the first
  alternative needs ``x``. Both worlds give a nonempty set. One answer
  ``(False, x)`` with ``x`` free is correct. So are two answers
  ``(False, False)`` and ``(False, True)``.
* ``isEmpty (set1 (\a -> not a ? failed) failed)`` has one world.
  The first alternative needs the failing argument. The second fails
  inside. The call fails; it does not return ``True``.

Open cases
----------

* Nesting: in ``isEmpty (set1 (\a -> isEmpty (set1 not a)) failed)``,
  is the failure outside the outer capsule (no answer) or inside (``True``)?
* With ``loop = loop``, is ``isEmpty (set1 not loop)`` outside the
  guarantee, or must it give ``True``?
* May depth-first search loop forever on the left in
  ``isEmpty (set1 (\_ -> loop ? True) True)``, or must it give ``False``?
* May ``isEmpty (set1 ensureNotFree x) where x free`` wait forever,
  or must it give ``False`` for both Boolean worlds?
