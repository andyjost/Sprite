.. title:: Sprite

======
Sprite
======

Many problems are easier to state as rules than to program as steps: a
grammar, a set of constraints, a build system. Sprite lets a Python developer
state those rules in `Curry`_, a functional logic language, and call them from
Python. You say what a result must satisfy, and the runtime finds every result
that does.

Sprite integrates Curry seamlessly with Python. Write the part of your project
that is naturally a search or a set of rules as a small Curry module, then import
it. Curry follows Haskell's syntax and adds nondeterminism and logic variables.
An expression can then have several values, and a rule can state a condition that
those values must meet. Sprite compiles functions to native code when a C++
compiler or the ``jit`` extra is available, and it interprets them otherwise. Its
only dependency is the Curry front end.

Install it with ``pip install --pre curry``, try the example below, and tell us
what breaks on the `issue tracker`_.

Getting started
===============

Here is a Curry module for Boolean formulas:

.. code-block:: haskell

   -- Logic.curry
   data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula

   render :: Formula -> String
   render T = "T"
   render F = "F"
   render (Not p) = "!" ++ render p
   render (And p q) = "(" ++ render p ++ " & " ++ render q ++ ")"
   render (Or p q) = "(" ++ render p ++ " | " ++ render q ++ ")"

The module declares a data type, ``Formula``, with five constructors, and a
function, ``render``, over that type. This Curry snippet is also valid Haskell.
Save it next to your Python code, then import it, construct a formula, and
render it as a string:

.. code-block:: python

   import curry
   curry.path.insert(0, '.')          # Curry's sys.path
   from curry.lib import Logic as L   # compiles and imports ./Logic.curry

   formula = L.And(L.Or(L.T, L.F), L.Not(L.F))
   goal = L.render(formula)
   print(curry.eval(goal).one())      # the one value: ((T | F) & !F)

``curry.lib`` is a virtual package. It holds no modules of its own; an import
from it finds the Curry module of that name on ``curry.path`` and loads it into
Python. The constructors of ``Formula`` and the ``render`` function appear as
Python objects. ``L.render(formula)`` builds an expression without running it;
``curry.eval`` evaluates it, and Sprite converts the result to a Python string.

Where to go next
================

- :doc:`Installation/Installation` installs Sprite with pip, or from
  source.
- The :doc:`Quickstart` takes the next steps.  The
  :doc:`Examples` are the tutorial: twenty-seven programs, from a first
  Curry program to applications.
- The :doc:`CurryPrimer/index` teaches the language to a Python
  programmer.
- :doc:`Status` says what Sprite is today.

For Curry researchers: Sprite uses the Curry front end of PAKCS and ships
the ``base`` library of PAKCS 3.10.0, so most programs written for PAKCS
run unchanged; :doc:`CommandLineInterface/sprite-exec` runs a program, the
:doc:`REPL <REPL>` opens a prompt and :doc:`Status` lists what differs.  The `Curry homepage`_
has the tutorial and the report of the language, and the `live demo`_
runs Curry in a browser.

.. toctree::
   :maxdepth: 1
   :caption: Getting started

   Installation/Installation
   Quickstart
   CurryInTenMinutes
   Examples
   CurryPrimer/index

.. toctree::
   :maxdepth: 1
   :caption: User guide

   PythonAPI/index
   AfterAnEdit
   CompilationOptions
   SearchOrder
   SearchGuarantees
   SetFunctionGuarantee
   REPL
   CommandLineInterface/index

.. toctree::
   :maxdepth: 1
   :caption: Reference

   Reference/index
   Performance
   Status
   Compatibility
   Installation/SoftwareCompatibility
   genindex

.. toctree::
   :maxdepth: 1
   :caption: Project

   ReleaseNotes
   Support
   Contributing
   DeveloperSetup
   DeveloperNotes
   CompilationPipeline
   DevelopmentVariables
   Introduction/ProjectLayout
   License
   Acknowledgements

.. _Curry: https://www.curry-lang.org/
.. _Curry homepage: https://www.curry-lang.org/
.. _live demo: https://smap.curry-lang.org/smap.cgi?new/curry
.. _issue tracker: https://github.com/andyjost/Sprite/issues
