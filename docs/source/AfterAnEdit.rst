=============
After an edit
=============

This page shows how to read an edited Curry file in a running REPL or Python
session, and how to use data that changes while a program runs. To read an
edited file, use ``:reload`` in the REPL. In Python, call ``curry.reset()``,
repeat the imports, and build the terms again.

Both start a new session. A session begins at process start or at
``curry.reset()`` and lasts until the next reset. Within a session, Sprite
loads a module only once under its name. Importing that name again returns
the loaded module. To read its edited source, start a new session and
import it again. Modules, terms, variables, and open evaluations held from
the session before raise ``StaleError`` when they are used.

A process keeps one compiled object for each module name until it ends.
``curry.reset()`` does not unload it. Under ``interpret:off`` or with
``curry.load``, loading a different compiled object under that name raises
``LoadError``.

.. code-block:: text

   curry.exceptions.LoadError: Cannot load compiled object for module 'Answer': this process already mapped a different object for that name. Start a new process; curry.reset() does not unload compiled objects.

Start a new process to use the changed compiled object. Under the default
flags, an edited module starts interpreted, and a new session reads it.

Sprite reads code from a file on the search path at import, or from text
passed to ``curry.compile``. Python supplies values through ``curry.term``
or as the arguments of a call to a Curry function.

In the REPL
===========

Save this as ``Answer.curry``:

.. code-block:: haskell

   module Answer where
   answer :: Int
   answer = 41

Run ``python -m curry.tools.repl`` in that directory::

   Prelude> :load Answer.curry
   Answer> answer
   41

Edit the file to say ``answer = 42``, then continue::

   Answer> :reload
   Answer> answer
   42

``:reload`` starts a new session and loads the program again as it was
originally given to ``:load``. Sprite reads the edited imports too, and the
REPL repeats the ``:add`` imports. The REPL keeps the prompt, flags, path, and
program arguments.

If an edit does not compile, the prompt returns to ``Prelude>`` and the old
program no longer answers. The REPL remembers the program, so after the
file is repaired, ``:reload`` tries again.

At a Python prompt
==================

Start Python in the same directory, with ``answer = 41`` in the file again:

    >>> import curry
    >>> curry.path.insert(0, '.')
    >>> from curry.lib import Answer
    >>> old = Answer.answer
    >>> curry.eval(old).one()
    41

Edit it to ``answer = 42``. As with a Python module, importing the name
again returns the module that is already loaded; the edited file is read
after ``curry.reset()``. The term built before the edit still gives the old
answer. Reset, import, and build the term again:

    >>> curry.eval(old).one()
    41
    >>> curry.reset()
    >>> from curry.lib import Answer
    >>> curry.eval(Answer.answer).one()
    42
    >>> curry.eval(old).one()
    Traceback (most recent call last):
        ...
    curry.exceptions.StaleError: the term of module Answer was built before curry.reset(); build it again from Answer

``curry.reset()`` keeps the path and flags when it ends the previous
session. Put the import lines in a function so they can be repeated with
one call:

.. code-block:: python

   def load_program():
       curry.reset()
       from curry.lib import Answer
       return Answer

After an edit, this call starts a new session and imports the edited
program:

.. code-block:: python

   Answer = load_program()

Curry text in a Python program
==============================

Each call to ``curry.compile`` without ``name=`` or a module header creates
a module with a fresh ``Interactive_N`` name. Modules from earlier calls
still answer, so no reset is needed:

    >>> A = curry.compile('answer :: Int\nanswer = 41')
    >>> B = curry.compile('answer :: Int\nanswer = 42')
    >>> (curry.eval(A.answer).one(), curry.eval(B.answer).one())
    (41, 42)
    >>> C = curry.compile('answer :: Int\nanswer = 41', name='Named')
    >>> curry.compile('answer :: Int\nanswer = 42', name='Named')
    Traceback (most recent call last):
        ...
    curry.exceptions.ModuleExistsError: module 'Named' is loaded; call curry.reset() and compile again, or omit name= and the module header for a fresh module

A module header also fixes the name and gives the same refusal on reuse.

Facts that change
=================

Data that changes while a program runs is not an edit of the program.
Pass the facts to the rules as a table, or compile them into a fresh module
and pass its ``parent`` function to the rules. Here person ``i`` has parent
``(i-1)//3``. The
query finds the grandchildren of ``p1``, and the change gives ``p13`` the
parent ``p7``.

Here is a Curry module whose rules take a table as an argument:

.. code-block:: haskell

   -- RulesArg.curry
   module RulesArg where

   member :: [a] -> a
   member (x:xs) = x ? member xs

   childIn :: [(String, String)] -> String -> String
   childIn db p | p == p' = c where (c, p') = member db

   grandchildIn :: [(String, String)] -> String -> String
   grandchildIn db g = childIn db (childIn db g)

``member`` has every element of a list as a value. ``childIn`` takes a
pair of the table and keeps its child when its parent is the person asked
for, and a grandchild is a child of a child. Save the module as
``RulesArg.curry`` in the directory where you run Python, then import it
and convert the list of pairs to a Curry value:

.. code-block:: python

   import curry
   curry.path.insert(0, '.')
   from curry.lib import RulesArg
   pairs = [('p%d' % i, 'p%d' % ((i-1)//3)) for i in range(1, 101)]
   db = curry.term(pairs)
   print(sorted(curry.eval(RulesArg.grandchildIn(db, 'p1'))))
   # ['p13', 'p14', 'p15', 'p16', 'p17', 'p18', 'p19', 'p20', 'p21']
   pairs[12] = ('p13', 'p7')
   db = curry.term(pairs)
   print(sorted(curry.eval(RulesArg.grandchildIn(db, 'p1'))))
   # ['p14', 'p15', 'p16', 'p17', 'p18', 'p19', 'p20', 'p21']

``curry.term`` converts the table when the facts change, and each query
searches the list.

The rule in ``RulesFn.curry`` takes a function that returns the parent of
a person:

.. code-block:: haskell

   -- RulesFn.curry
   module RulesFn where

   grandchildBy :: (String -> String) -> String -> String
   grandchildBy parent g | parent (parent c) =:= g = c where c free

Save this module as ``RulesFn.curry`` in the same directory, then compile
the facts as a fresh module and pass its ``parent`` function to the rule:

.. code-block:: python

   import curry
   curry.path.insert(0, '.')
   from curry.lib import RulesFn
   pairs = [('p%d' % i, 'p%d' % ((i-1)//3)) for i in range(1, 101)]
   def facts(pairs):
       text = 'parent :: String -> String\n'
       text += '\n'.join('parent "%s" = "%s"' % pair for pair in pairs)
       return curry.compile(text)
   old = facts(pairs)
   reader = curry.eval(RulesFn.grandchildBy(old.parent, 'p1'))
   first = next(reader)
   pairs[12] = ('p13', 'p7')
   new = facts(pairs)
   print(sorted(curry.eval(RulesFn.grandchildBy(new.parent, 'p1'))))
   # ['p14', 'p15', 'p16', 'p17', 'p18', 'p19', 'p20', 'p21']
   # The open reader finishes on the old facts.
   print(len([first] + list(reader)))  # 9
   print(len(list(curry.eval(RulesFn.grandchildBy(old.parent, 'p1')))))  # 9

Sprite compiles the facts when they change, so each query runs their code.
The figures below are medians of five runs in fresh processes on one
machine with the default flags, in seconds from a change until the facts
are ready and from the start of a query until all answers are consumed.

.. list-table::
   :header-rows: 1

   * - Route
     - a change, 100 facts
     - a query, 100 facts
     - a change, 1000 facts
     - a query, 1000 facts
   * - Table
     - 0.016
     - 0.014
     - 0.15
     - 0.12
   * - Fresh module
     - 0.44
     - 0.0026
     - 3.6
     - 0.013

The table costs less to change, but the fresh module costs less to query.
With these rules and measured times, the fresh module costs less in total
from about 38 queries per change at 100 facts, or 33 at 1000 facts. These
counts are estimates from the medians. Each fresh module stays loaded
until a reset, even after you drop your Python references to it.

Facts that change with the program's source use the edit loop above. For
larger programs that pass data as values, see :ref:`the dependency solver
<example-15>` and :ref:`scheduling <example-16>`.
