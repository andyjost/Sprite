After an edit
=============

Use a new session to read an edited program, and pass changing data to its rules. A session
runs from process start or ``curry.reset()`` until the next reset; a module name has one
content in that session, and another import returns it. A session receives code from a file on
the search path at import or from text passed to ``curry.compile``, and values from
``curry.term`` or a symbol call. An edit reaches the session through a reset; held modules,
terms, variables, and open evaluations then raise ``StaleError`` when used.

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

``:reload`` starts a session, repeats the original ``:load``, then the ``:add`` imports,
reading edited imports too. It keeps the prompt, flags, path, and program arguments. If an
edit does not compile, the prompt is at ``Prelude>`` and the old program does not answer. The
program stays remembered, so repairing the file and calling ``:reload`` retries it.

At a Python prompt
==================

Start with the same file containing ``answer = 41``:

    >>> import curry
    >>> curry.path.insert(0, '.')
    >>> from curry.lib import Answer
    >>> old = Answer.answer
    >>> curry.eval(old).one()
    41

Edit it to ``answer = 42``. An import of the loaded name emits the warning below (file
locations are omitted with ``...``)::

   >>> Answer = curry.import_('Answer')
   ...: CurryWarning: module 'Answer' was not read again: its source .../Answer.curry changed after the import; the module stays as it was loaded in this process, and curry.reset() followed by the import again reads the edited file (in the REPL, :reload); a new process reads the edited file as well

The loaded program still answers. Reset, import, and build the term again:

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

Evaluating a Python-built goal checks for edits at most once a second. Both checks share one
warning per observed edit. Reset keeps the path and flags, and ends the previous session.
Keep the import lines together to repeat the loop with one call:

.. code-block:: python

   def load_program():
       curry.reset()
       from curry.lib import Answer
       return Answer
   Answer = load_program()

Curry text in a Python program
==============================

Without ``name=`` or a module header, each compile gets a fresh ``Interactive_N`` name;
earlier modules still answer without a reset:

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

Data that changes while a program runs can be a value passed to the rules, or a fresh module
whose relation is passed as a function. Here person ``i`` has parent ``(i-1)//3``. The query
finds grandchildren of ``p1``; the change gives ``p13`` the parent ``p7``.

For a table, save the rules below as ``RulesArg.curry`` and run this Python:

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

.. code-block:: haskell

   module RulesArg where
   member (x:xs) = x ? member xs
   parentIn :: [(String, String)] -> String -> String
   parentIn db c | c =:= c' = p where (c', p) = member db
   grandchildIn :: [(String, String)] -> String -> String
   grandchildIn db g | parentIn db (parentIn db c) =:= g = c where c free

A change converts the table; each query searches the list. On one machine, five fresh processes
with default flags gave median change/query times of 0.017/0.100 seconds at 100 facts and
0.154/1.683 seconds at 1000. Change time ends at readiness; query time consumes all answers.

For a fresh module, save ``RulesFn.curry`` below and run this Python:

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
   print(len([first] + list(reader)))  # 9: the open reader finishes on old facts
   print(len(list(curry.eval(RulesFn.grandchildBy(old.parent, 'p1')))))  # 9

.. code-block:: haskell

   module RulesFn where
   grandchildBy :: (String -> String) -> String -> String
   grandchildBy parent g | parent (parent c) =:= g = c where c free

A change compiles the facts; the query runs their code. Measured the same way, median
change/query times were 0.442/0.0026 seconds at 100 facts and 3.607/0.013 seconds at 1000
facts. Using these medians, a fresh module costs less overall from about five queries per
change at 100 facts, or three at 1000; these are estimates for these rules. The table costs
less to change, while each fresh module stays in memory until reset. Facts edited as part of
the program's source use the edit loop above. For larger programs that pass data as values,
see :ref:`the dependency solver <example-15>` and :ref:`scheduling <example-16>`.
