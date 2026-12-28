What Sprite guarantees about the results of a search
====================================================

Sprite evaluates a Curry expression by searching for its values. The
expression you hand to ``curry.eval`` is the *goal*, and a *value* of
the goal is a finished result that the rules of the program allow. A
*search strategy* is the order in which Sprite works through the search,
and the flag ``search`` selects it. For a goal that performs no I/O you
can rely on three properties.

* *Only values.* Every result that Sprite gives is a value of the goal.
  This holds under any search strategy and asks nothing of you.
* *All values.* No value of the goal is lost. Under a fair strategy,
  such as the default ``fair``, every value arrives after finitely many
  steps, even beside a branch that never ends. It asks you to keep a
  fair strategy when a branch may not end, to keep asking for values,
  and to give the search enough time and memory.
* *No wasted steps.* Sprite evaluates a part of an expression only
  when the computation in hand needs it, so an argument that the
  program never looks at is left alone. This property concerns which
  steps Sprite takes. It sets no bound on time or memory.

A branch that never ends
------------------------

A *choice* ``a ? b`` has the values of ``a`` and the values of ``b``.
In this goal the left side of the choice never ends.

.. code-block:: haskell

   loop :: Int -> Int
   loop n = loop (n + 1)

   loop 0 ? 42        -- under fair, the first value is 42

The only value of the goal is ``42``, and under ``fair`` Sprite gives it
to you although the left side runs forever. An *alternative* is one path
through the choices of a goal. Sprite keeps the open alternatives in a
queue, and a fair strategy gives every alternative that can run another
turn. The loop takes its turns, and so does the alternative that ends in
``42``.

The search itself has not ended, because the loop still runs, so a
request for a second value waits forever. After ``42`` you have every
value of the goal, but the search cannot tell you so, because only its
end shows that no more values will come.

With ``results = curry.eval(goal)`` you can ask for values in these
ways.

* ``next(results)`` asks for one value. For the goal above it gives
  ``42``.
* ``list(results)`` asks for all values and needs the end of the search.
* ``results.one()`` expects exactly one value, so it needs the end of
  the search or a second value.

For the goal above, ``list`` and ``one()`` wait forever.

When a request gives no value
-----------------------------

An alternative *fails* when Sprite finds that it has no value, for
example at ``failed`` or at a pattern that matches nothing. A failure is
not an error, and the other alternatives go on.

.. code-block:: haskell

   partial, nothing, mixed :: Int
   partial = 1 ? failed ? 2          -- 1 and 2, then the end
   nothing = failed                  -- the end, with no value
   mixed   = 1 ? error "boom" ? 2    -- an error cuts the search short

A request gives no value for one of the following reasons, and only the
first shows that the goal has no more values.

* The search ended. Every alternative gave its value or failed, and the
  iterator is exhausted. If no value came at all, as for ``nothing``,
  ``one()`` raises ``NoValueError``.
* A runtime error interrupted the search, as in ``mixed``, and Python
  raises ``EvaluationError``. Which values come before the error
  depends on the strategy, and they need not be all the values of the
  goal.
* An operation waits for a *free variable*, a variable that has no
  value yet, and nothing binds it. Other alternatives can still give
  their values first. When only waiting alternatives are left, Python
  raises ``SuspensionError``. The section on free variables below
  names the operations that wait.
* The request does not return. An alternative runs forever, and no
  next value exists or the strategy does not reach it.

You cannot tell the last case from a slow search, so a timeout does not
show that a goal has no value.

Order and copies
----------------

The three properties are about which values you get. The order in which
the values arrive, and the number of times a value arrives, are outside
them.

The order depends on the search strategy. Under ``fair`` it also depends
on where the turns end, and by default a timer ends them, so the order
can change from run to run.

.. code-block:: haskell

   order :: Int
   order = (0 ? 1) ? 2

When the turns are counted in steps, as in Sprite's tests, this goal
gives ``2, 0, 1`` under ``fair`` and ``0, 1, 2`` under ``dfs``.

A value can also arrive more than once, because different paths can
reach it. The goal ``coin + coin`` in the section on shared choices
gives ``1`` twice.

A search that ends has given every value of the goal and nothing else.
Two runs that both end therefore give the same set of values, under any
strategy. So when you compare runs, compare their distinct values, and
do not rely on which value comes first. The same holds inside a
program: one that takes the first member of a set has made its result
depend on the order. An operation whose results
would depend on the strategy is refused with an error that names it
(:doc:`Compatibility`).

Choosing a search strategy
--------------------------

A fair strategy pays for "all values" with memory, because every open
alternative stays in the queue with its data. A strategy that is not
fair can keep fewer alternatives. One example is ``dfs``, depth-first
search. It runs the left alternative first, to its end or until it
waits for a free variable. An alternative that keeps running does not
give way, so under ``dfs`` the goal ``loop 0 ? 42`` can stay in the loop
and never give ``42``.

Under ``dfs`` every result is still a value of the goal, and a search
that ends has still given all of them. Use ``dfs`` when you know that a
search ends and its open alternatives take too much memory. It can keep
fewer of them, though it can still run out. Keep a fair strategy when
an alternative may never end. Pass ``search='dfs'`` to ``curry.eval`` or
``curry.solve`` for one evaluation (:doc:`SearchOrder`).

Shared choices
--------------

A variable bound to a choice is one choice, and every use of the
variable agrees within a value. Two separate calls are two choices and
can differ. Curry calls this rule *call-time choice*.

.. code-block:: haskell

   coin :: Int
   coin = 0 ? 1

   separate = coin + coin               -- 0, 1 and 2; 1 comes twice
   shared   = let c = coin in c + c     -- 0 and 2

So when two parts of a result must agree, bind the call to a variable
with ``let`` or ``where`` and use the variable in both.

Free variables in an answer
---------------------------

A variable declared ``free`` has no value until the computation binds
it. ``curry.solve`` reports each result with the bindings of the goal's
variables, and such a pair is an *answer*.

.. code-block:: haskell

   not b where b free           -- True with b=False, False with b=True
   [x] where x free             -- [x], with x still free
   x =:= y where x, y free      -- True, with x and y linked

When a function must match a free variable against its rules, Sprite
binds the variable to each constructor that lets a rule apply and goes
on with each. This step is called *narrowing*, and it gives ``not b``
its two answers. A variable that no rule looks at stays free and can be
part of a result, as in ``[x]``. The constraint ``=:=`` links ``x`` and
``y``, which stay free and must agree if something binds them later.
One answer can therefore stand for many values, and the number of
answers need not be the number of solutions.

Narrowing needs constructors to try. Currently, arithmetic and the
primitive comparisons on a free number or character do not narrow, and
the operation ``ensureNotFree`` never does. They wait for another part
of the program to bind the variable, and if nothing does, Python raises
``SuspensionError``.

.. code-block:: haskell

   x + 1 =:= 3 where x free     -- currently SuspensionError

The wait does not mean that the equation has no solution. The
constraint ``x =:= 3`` binds ``x`` directly.

Set functions
-------------

A :doc:`set function <SetFunctionGuarantee>` collects the values of a call into a set. ``set1 f x``
is the set of the values of ``f x``. Choices made inside ``f`` go into
the set. A choice in the argument ``x`` stays outside, so the set is
the one for the value that the argument takes. The operations come
from ``Control.SetFunctions``, and ``sortValues`` lists the members of
a set in sorted order.

.. code-block:: haskell

   data Color = Red | Green | Blue deriving (Eq, Ord, Show)

   mix :: Color -> Color
   mix Red   = Green ? Blue
   mix Green = Red
   mix Blue  = failed

   sortValues (set1 mix (Red ? Green ? Blue))
   -- [Green,Blue], [Red] and []

When the function and its arguments have values and the search inside
the call ends, the call gives exactly the set of the function's values.
The set is the same under any search strategy and any order of pattern
matching.

"No wasted steps" is not extended to set functions. Follow :doc:`three rules <SetFunctionGuarantee>`
in its place.

1. Pass arguments that cannot fail. A choice in an argument is fine.
2. Put a computation that may fail inside the function. Its failure
   then means "no values", as ``mix Blue`` gives the empty set.
3. Make sure that the search inside ends. A loop is not a failure, so
   it cannot show that a set is empty.

Choices and I/O
---------------

The three properties are about a search without I/O. When a choice
reaches an I/O step, Sprite raises ``NondetError`` at that step, even
if only one alternative would succeed in a search without I/O. Effects
that ran before the error can remain.

.. code-block:: haskell

   writeNondet f = writeFile f ("ab" ++ ("c" ? "d"))

In Sprite's test of this action the file holds ``ab`` after the error.
So finish the search and pick one value before you call ``writeFile``.

Where the properties come from
------------------------------

Sprite's method of search is the Fair Scheme [1]_. For the core of the
language, which is functions defined by pattern matching, with choice,
Theorem 3.4.10 of [1]_ proves that at every stage of a search no value
has been lost and none has been invented. "Only values" and the first
sentence of "all values" rest on it. Theorem 3.4.12 proves that every
step acts at a part of a call that the call needs, which is "no wasted
steps". The queue of Figure 3.1 gives every alternative that can run
another turn, and in this way brings each value out. Free variables,
constraints and set functions follow the constructions of chapter 4 of
[1]_. Sprite's tests check the implementation on the programs that they
run. A machine-checked development of the proofs in Lean is in progress
and is not yet published. :doc:`Status` lists where the current release
deviates.

References
----------

.. [1] A. Jost, "Implementing a Functional Logic Programming Language
   via the Fair Scheme", PhD dissertation, Portland State University,
   2023. https://doi.org/10.15760/etd.3564
