<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset="assets/logo/burst-still.png">
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/burst-dark.webp" type="image/webp">
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/burst-dark.gif" type="image/gif">
    <source srcset="assets/logo/burst-light.webp" type="image/webp">
    <img alt="A burst of gold dust" src="assets/logo/burst-light.gif" width="146" height="146"></picture><picture><source
      media="(prefers-color-scheme: dark)" srcset="assets/logo/wordmark-dark.svg"><img
      alt="Sprite" src="assets/logo/wordmark.svg" width="308" height="163">
  </picture>
</p>

<p align="center">
  <a href="https://pypi.org/project/curry/"><img src="https://img.shields.io/pypi/v/curry" alt="PyPI"></a>
  <a href="https://pypi.org/project/curry/"><img src="https://img.shields.io/pypi/pyversions/curry" alt="Python versions"></a>
  <img src="https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-blue" alt="Platforms">
  <a href="https://github.com/andyjost/Sprite/actions/workflows/ci.yml"><img src="https://github.com/andyjost/Sprite/actions/workflows/ci.yml/badge.svg?branch=master&event=push" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/andyjost/Sprite" alt="License"></a>
</p>

Many problems are easier to state as rules than to program as steps: a grammar,
a set of constraints, a build system. Sprite lets a Python developer state those
rules in [Curry](https://www.curry-lang.org/), a functional logic language, and
call them from Python. You say what a result must satisfy, and the runtime finds
every result that does.

Sprite integrates Curry seamlessly with Python. Write the part of your project
that is naturally a search or a set of rules as a small Curry module, then import
it. Curry follows Haskell's syntax and adds nondeterminism and logic variables.
An expression can then have several values, and a rule can state a condition that
those values must meet. Sprite compiles functions to native code when a C++
compiler or the `jit` extra is available, and it interprets them otherwise. Its
only dependency is the Curry front end.

Install it with pip, try the example below, and [tell us what
breaks](https://github.com/andyjost/Sprite/issues):

```sh
pip install --pre curry
```

## Getting started

Here is a Curry module for Boolean formulas:

```curry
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

```curry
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
a function call, and it matches every argument that the call can produce. Here,
`split` puts `++` in a pattern to generate every way to split a list in two:

```curry
-- Lists.curry
split (xs ++ ys) = (xs, ys)
```

Sprite searches for the pairs that satisfy this condition and returns every one.
To evaluate the function and iterate through the results in Python, write:

```python
from curry.lib import Lists

results = curry.eval(Lists.split([1, 2, 3]))
for xs, ys in sorted(results):
    print(xs, ys)
# [] [1, 2, 3]
# [1] [2, 3]
# [1, 2] [3]
# [1, 2, 3] []
```

## Running a function backwards

Returning to `Logic.curry`, `render` is a function, so a rule can put a call to it
in a pattern, as `split` puts `++` in one. Leave the formula unknown, and the
result is a parser:

```curry
-- Logic.curry, continued
parse :: String -> Formula
parse (render p) = p
```

`p` is a logic variable, and with the functional pattern around it, the module
is no longer valid Haskell. To match the pattern, Sprite solves for the formula
whose rendering is the given string, and that formula is the answer:

```python
tree = curry.eval(L.parse('((T | F) & !F)')).one()
print(tree)                            # And (Or T F) (Not F)
assert tree == formula
```

The five rules of `render` serve as the grammar. There's no second copy of the
grammar to keep in step, so the parser cannot disagree with the printer.

## Executable specifications

The parser above is a toy, so consider a larger problem: C++ overload resolution.
When a call matches several functions with the same name, the standard says which
one the compiler calls. It does so through many interacting rules about
conversions, ranks, and special cases. Implementing those rules by hand takes
data structures, a search, and a long run of mechanical detail, and any part of
it can be wrong.

Sprite lets you translate the standard directly: each of its rules becomes a rule
of the program, and no separate implementation is needed.
[CxxOverload.curry](examples/cxx/CxxOverload.curry) is about 340 lines long and
translates the standard's conversion sequences, viable candidates, and best viable
function. Here is one of its rules, for a null pointer conversion. The rule gives
the rank of a conversion from an argument type, `a`, to a parameter type, `p`.
The comment paraphrases the standard, and the rule beneath it states the same
condition, with no implementation detail:

```curry
-- A null pointer conversion ([conv.ptr]/1): std::nullptr_t to any pointer
-- or pointer to member.
standard _ a p
  | is_null_pointer a && (is_pointer p || is_member_pointer p)
  = Conversion
```

You don't need to read the Curry to follow this. The point is that the rule
contains no algorithm. It states the conversion, as the standard does.

The result is a working program that is just a list of rules.
[Example 21](examples/21-cxx-types-overloads) uses these rules to pick the
overload a call selects, and to find the argument types that would make a call
ambiguous. Given the overloads `f(long)`, `f(double)`, and `f(int const*)`, one
answer is `int`: `f(1)` is ambiguous, because `int` converts to both `long` and
`double` at the same rank. `float` is not an answer, because it promotes to
`double`.

A similar query asks which argument types pick `f(int const*)`. The answers
include `int*`, as expected, but also `int[3]` and `std::nullptr_t`. The array
decays to a pointer and gains `const`, which still counts as an exact match.
`std::nullptr_t` converts to any pointer, but to neither `long` nor `double`.
These are the corners that a hand-rolled implementation might get wrong.

Translating a standard into rules has several benefits:

- **Easy to check:** each rule can be read against the text it came from.
- **Free of mechanical detail:** Sprite does the search, so the program has no
  loops and no backtracking.
- **Quick to write:** each rule of the source becomes a rule of the program.
- **Short:** an agent may spend fewer tokens writing it.
- **Runnable:** it works as written, or as an oracle for testing a later
  implementation.

Other [examples](https://andyjost.github.io/Sprite/Examples.html) show other
uses. In a [build system](examples/24-build-system), Curry solves for what to
build, and Python checks timestamps and manages subprocesses. A
[package dependency solver](examples/15-dependency-solver) works on the
constraints directly, with no loop over candidates, no backtracking code, and no
search state.

## How it works

Curry is a multi-paradigm language. It has algebraic data types, pattern matching,
strong typing, type inference, lazy evaluation, nondeterminism, logic variables,
and search. Besides Sprite, its implementations include
[PAKCS](https://www.curry-lang.org/pakcs/),
[KiCS2](https://www.curry-lang.org/kics2/),
[Curry2Go](https://www.curry-lang.org/curry2go/), and
[KMCC](https://www.curry-lang.org/kmcc/).

The functional side rests on graph rewriting, the well-studied evaluation model
behind lazy languages such as Haskell. A program is a set of rewrite rules,
applied lazily and only as far as a result demands. The logic side rests on
nondeterminism, which lets an expression have more than one value.

Sprite's evaluation strategy, the [Fair Scheme](https://doi.org/10.15760/etd.3564),
is proved sound, complete, and optimal. It computes all and only the values of any
source expression, and every step it takes is one that any strategy must take.

Other evaluation strategies, such as depth-first search, are also available.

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

## Documentation

The [documentation](https://andyjost.github.io/Sprite/) has a
[Quickstart](https://andyjost.github.io/Sprite/Quickstart.html), a
[Curry primer](https://andyjost.github.io/Sprite/CurryPrimer/index.html) for
Python programmers, the [Python API](https://andyjost.github.io/Sprite/PythonAPI/index.html),
the [REPL](https://andyjost.github.io/Sprite/REPL.html), and a
[Status](https://andyjost.github.io/Sprite/Status.html) page that says what works
today. Each of the twenty-six [examples](https://andyjost.github.io/Sprite/Examples.html)
has a README, a run script, and recorded output.

## Contributing

Bug reports with a reproducer are the most useful contribution right now; please
file them on the [issue tracker](https://github.com/andyjost/Sprite/issues).
The runtime follows a proved strategy, so a change to the runtime is a change to
the proof. For that reason we discuss changes before they are written and don't
take unsolicited pull requests. If you want to work on something, open an issue
first and we'll talk. [CONTRIBUTING.md](CONTRIBUTING.md) has the setup and the
conventions.

## License

[BSD 3-Clause](LICENSE). The Curry library under `curry/lib` is the base library
of PAKCS and carries its license and a notice of its origin.
