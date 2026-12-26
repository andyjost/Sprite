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

Within **one alternative**, an inside failure wins over an outside
failure. For example, if two required fields fail, one inside and one
outside, count only the inside failure. Across **different alternatives**,
an inside failure cannot cancel an outside failure (D45). An unused
argument need not succeed.

The guarantee
-------------

An answer covers a world if the world agrees with its outside choices
and bindings. A variable left free can stand for either Boolean, for
example. In every world, on every schedule, the answers covering that
world must give exactly the result above.

What is not promised
--------------------

Neither the order of values nor the number of copies is specified.
Answers may split the worlds differently. There is no promise about
how far an outside variable is narrowed.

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

* Nesting: which boundary owns the failure in
  ``set1 (\a -> isEmpty (set1 not a)) failed``?
* Divergence outside: what if a world needs ``loop`` in
  ``set1 not loop`` where ``loop = loop``?
* Unification inside: how should ``set2 (=:=) x y`` treat two
  outside free Booleans?
* A variable in a result: what does ``set1 id x`` return when
  the outside Boolean ``x`` is still free?
