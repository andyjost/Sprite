<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/burst-still.png">
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/burst-dark.webp" type="image/webp">
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/burst-dark.gif" type="image/gif">
    <source srcset="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/burst-light.webp" type="image/webp">
    <img alt="A burst of gold dust" src="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/burst-light.gif" width="146" height="146"></picture><picture><source
      media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/wordmark-dark.svg"><img
      alt="Sprite" src="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/wordmark.svg" width="308" height="163">
  </picture>
</p>

Sprite, the `curry` package on PyPI, lets a Python developer state rules in
[Curry](https://www.curry-lang.org/), a functional logic language, and call them
from Python. Many problems are easier to state as rules than to program as steps:
a grammar, a set of constraints, a build system. You say what a result must
satisfy, and the runtime finds every result that does. The program has no loops
and no backtracking.

Sprite brings Curry into an ordinary Python project. You write the rule-shaped
part of your project as a small Curry module, then import it like any Python
module. Curry follows Haskell's syntax and adds nondeterminism and logic
variables. An expression can then have several values, and a rule can state a
condition that those values must meet. Sprite compiles functions to native code
when a C++ compiler or the `jit` extra is available, and it interprets them
otherwise. Its only dependency is the Curry front end.

Install it with pip, try the example below, and [tell us what
breaks](https://github.com/andyjost/Sprite/issues):

```sh
pip install --pre curry
```

## Getting started

Here is a Curry module for Boolean formulas:

```haskell
-- Logic.curry
data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula

render :: Formula -> String
render T = "T"
render F = "F"
render (Not p) = "!" ++ render p
render (And p q) = "(" ++ render p ++ " & " ++ render q ++ ")"
render (Or p q) = "(" ++ render p ++ " | " ++ render q ++ ")"
```

The module declares a data type, `Formula`, with five constructors, and a
function, `render`, over that type. This Curry snippet is also valid Haskell.
Save it next to your Python code, then import it, construct a formula, and
render it as a string:

```python
import curry
curry.path.insert(0, '.')          # Curry's sys.path
from curry.lib import Logic as L   # compiles and imports ./Logic.curry

formula = L.And(L.Or(L.T, L.F), L.Not(L.F))
goal = L.render(formula)
print(curry.eval(goal).one())      # the one value: ((T | F) & !F)
```

`curry.lib` is a virtual package. It holds no modules of its own; an import
from it finds the Curry module of that name on `curry.path` and loads it into
Python. The constructors of `Formula` and the `render` function appear as
Python objects. `L.render(formula)` builds an expression without running it;
`curry.eval` evaluates it, and Sprite converts the result to a Python string.
The Python examples below continue this one.

## Nondeterminism

Functional patterns, the next step, depend on nondeterminism: an expression can
have any number of values, zero or more. The smallest source of several values
is the choice operator `?` of the Prelude, defined by two overlapping rules:

```haskell
(?) :: a -> a -> a
x ? _ = x
_ ? y = y
```

Both rules apply, so `1 ? 2` has two values, `1` and `2`. `curry.parse` builds
an expression from Curry text, and `curry.eval` returns its values:

```python
values = curry.eval(curry.parse('1 ? 2'))   # nothing runs yet
print(sorted(values))                       # [1, 2]
```

`curry.eval` returns an iterator over the values. Call `one` when you expect
exactly one value. It raises an error when there is no value or more than one.
Use `next` to take the first of several.

A functional pattern uses this idea inside a rule. It is a pattern that contains
a function call, and it matches every argument that the call can produce. The
rule states a condition, and Sprite finds the arguments that meet it. Here,
`split` puts `++` in a pattern to generate every way to split a list in two:

```haskell
-- Lists.curry
split (xs ++ ys) = (xs, ys)
```

The rule matches each `xs` and `ys` whose concatenation is the argument. Sprite
searches for the pairs that satisfy this condition and returns every one. To
evaluate the function and iterate through the results in Python, write:

```python
from curry.lib import Lists

for xs, ys in sorted(curry.eval(Lists.split([1, 2, 3]))):
    print(xs, ys)
# [] [1, 2, 3]
# [1] [2, 3]
# [1, 2] [3]
# [1, 2, 3] []
```

`sorted` puts the results in a fixed order, so the output is the same on every
run.

## Running a function backwards

Functional patterns lead back to `Logic.curry`. `render` is a function, so a
rule can put a call to `render` in a pattern, as `split` put a call to `++`.
Write it that way and leave the formula unknown. The result is a parser, and it
is one more rule in `Logic.curry`:

```haskell
-- Logic.curry, continued
parse :: String -> Formula
parse (render p) = p
```

With the addition of a functional pattern, the module is no longer valid
Haskell. `p` is a logic variable. To match the pattern, Sprite solves for the
formula whose rendering is the given string, and that formula is the answer:

```python
tree = curry.eval(L.parse('((T | F) & !F)')).one()
print(tree)                            # And (Or T F) (Not F)
assert tree == formula
```

The five rules of `render` serve as the grammar. There's no second copy of the
grammar to keep in step, so the parser cannot disagree with the printer.

## Executable specifications

A parser is a small problem, so consider a larger one: C++ overload resolution.
When a call matches several functions with the same name, the standard says
which one the compiler calls. It does so through many interacting rules about
conversions, ranks, and special cases. Implementing those rules by hand takes
data structures, a search, and a long run of mechanical detail, and any part of
it can be wrong.

Sprite lets you translate the standard directly: each of its rules becomes a
rule of the program, and no separate implementation is needed.
[CxxOverload.curry](https://github.com/andyjost/Sprite/blob/master/examples/cxx/CxxOverload.curry) is about 340 lines long and
translates the standard's conversion sequences, viable candidates, and best
viable function. Here is one of its rules, for a null pointer conversion. The
comment paraphrases the standard. The rule beneath it states the same condition,
with no implementation detail:

```haskell
-- A null pointer conversion ([conv.ptr]/1): std::nullptr_t to any pointer
-- or pointer to member.
standard _ a p
  | is_null_pointer a && (is_pointer p || is_member_pointer p)
  = Conversion
```

You don't need to read the Curry to follow this. The rule contains no algorithm.
It states the conversion, as the standard does.

The result is a working program that is just a list of rules.
[Example 21](https://github.com/andyjost/Sprite/tree/master/examples/21-cxx-types-overloads) runs the same rules backwards, to
ask which argument types make a call ambiguous. One answer is `int`. With only
`f(long)` and `f(double)`, a call with an `int` argument is ambiguous, because
`int` converts to both at the same rank.

Translating a standard into rules has several benefits:

- **Easy to check:** each rule can be read against the text it came from.
- **Free of mechanical detail:** Sprite does the search, so the program has no
  loops and no backtracking.
- **Quick to write:** each rule of the source becomes a rule of the program.
- **Short:** an agent spends fewer tokens writing it.
- **Runnable as written:** it serves as a prototype, or as an oracle for testing
  a later implementation.

Other [examples](https://andyjost.github.io/Sprite/Examples.html) show other
uses. A [build system](https://github.com/andyjost/Sprite/tree/master/examples/24-build-system) states its rules once and
answers questions in every direction. A
[package dependency solver](https://github.com/andyjost/Sprite/tree/master/examples/15-dependency-solver) has no loop over
candidates, no backtracking code, and no search state.

## How it works

Curry is a multi-paradigm language. It has algebraic data types, pattern
matching, strong typing, type inference, lazy evaluation, nondeterminism, logic
variables, and search. Besides Sprite, its implementations include PAKCS, KiCS2,
and Curry2Go.

The functional side rests on graph rewriting, the well-studied evaluation model
behind lazy languages such as Haskell. A program is a set of rewrite rules,
applied lazily and only as far as a result demands. The logic side rests on
nondeterminism, which lets an expression have more than one value. You state the
conditions a desired value must satisfy and leave the search to the runtime.

Sprite's evaluation strategy, the Fair Scheme, is proved sound, complete, and
optimal. This means it computes all and only the values of any source
expression, and every step it takes is one that any strategy must take.

## Installation

```sh
pip install --pre curry
```

The `--pre` flag is needed while Sprite is in alpha. Sprite runs on Python 3.11.4
through 3.15, on Linux, macOS, and Windows. The package installs three commands:
`sprite` opens the Curry REPL, `sprite-exec` runs a Curry program, and
`sprite-make` compiles one. A C++ compiler is optional. Without one, and without
the `jit` extra, Sprite runs the code interpreted. For native code without a C++
compiler, add the `jit` extra. It needs a platform that llvmlite supports:

```sh
pip install --pre "curry[jit]"
```

To install without touching your own Python on Linux or macOS, use the installer
script. It brings its own Python and installs Sprite under your home directory:

```sh
curl -LsSf https://raw.githubusercontent.com/andyjost/Sprite/master/getsprite | sh
```

The script puts the commands in `~/.local/bin`. Add that directory to your
`PATH`, in this shell and in your shell's startup file:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

Its Python is private, so `import curry` in your own Python still needs the pip
command.

The source distribution builds with pip, a C++ compiler and the Python
development headers; pip installs CMake and Ninja in its isolated build
environment. The Curry front end is needed at run time for new Curry text;
PAKCS, Prolog and Haskell are not.

## Documentation

The [documentation](https://andyjost.github.io/Sprite/) has a
[Quickstart](https://andyjost.github.io/Sprite/Quickstart.html), a
[Curry primer](https://andyjost.github.io/Sprite/CurryPrimer/index.html) for
Python programmers, the [Python API](https://andyjost.github.io/Sprite/PythonAPI/index.html),
the [REPL](https://andyjost.github.io/Sprite/REPL.html), and a
[Status](https://andyjost.github.io/Sprite/Status.html) page that says what works
today. Each of the twenty-six [examples](https://andyjost.github.io/Sprite/Examples.html)
has a README, a run script, and recorded output. The Fair Scheme and its proofs
are written up in a [dissertation](https://doi.org/10.15760/etd.3564).

## Contributing

Bug reports with a reproducer are the most useful contribution right now; please
file them on the [issue tracker](https://github.com/andyjost/Sprite/issues).
The runtime follows a proved strategy, so a change to the runtime is a change to
the proof. For that reason we discuss changes before they are written and don't
take unsolicited pull requests. If you want to work on something, open an issue
first and we'll talk. [CONTRIBUTING.md](https://github.com/andyjost/Sprite/blob/master/CONTRIBUTING.md) has the setup and the
conventions.

## License

[BSD 3-Clause](https://github.com/andyjost/Sprite/blob/master/LICENSE). The Curry library under `curry/lib` is the base library
of PAKCS and carries its license and a notice of its origin.

## About the name

The name `curry` was held from 2009 by Malthe Borch for his package of partial
application; he agreed to its transfer, for which we thank him. Version
0.9.0a1 was published as `currylang` on 2026-10-24; from 0.9.0a2 the
distribution is `curry`.
