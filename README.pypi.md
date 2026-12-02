<p align="center"><img alt="A burst of gold dust" src="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/burst-light.gif" width="146" height="146"><img alt="Sprite" src="https://raw.githubusercontent.com/andyjost/Sprite/master/assets/logo/wordmark.svg" width="308" height="163"></p>

Sprite, the `curry` package on PyPI, runs [Curry](https://www.curry-lang.org/), a
functional logic language, inside a Python program. Sprite integrates the two
seamlessly: write the part of your project that is naturally a search or a set of
rules as a small Curry module, then import it like any other module.

Install it with pip:

```sh
pip install --pre curry
```

## Example

The module below declares a data type, `Formula`, and two functions. `render`
turns a formula into a string. `parse` is a functional pattern, a pattern that
contains a call to a function. Here the call is `render`, so Sprite solves for the
formula whose rendering is the given string.

```haskell
-- Logic.curry
data Formula = T | F | Not Formula | And Formula Formula | Or Formula Formula

render :: Formula -> String
render T = "T"
render F = "F"
render (Not p) = "!" ++ render p
render (And p q) = "(" ++ render p ++ " & " ++ render q ++ ")"
render (Or p q) = "(" ++ render p ++ " | " ++ render q ++ ")"

parse :: String -> Formula
parse (render p) = p
```

Save it next to your Python code, then run:

```python
import curry
curry.path.insert(0, '.')          # Curry's sys.path
from curry.lib import Logic as L   # compiles and imports ./Logic.curry

formula = L.And(L.Or(L.T, L.F), L.Not(L.F))
goal = L.render(formula)
print(curry.eval(goal).one())      # the one value: ((T | F) & !F)
```

`curry.eval` evaluates an expression and returns its values. `one()` returns the
value when there is exactly one, and raises an error when there is none or several.

The next block continues the first:

```python
tree = curry.eval(L.parse('((T | F) & !F)')).one()
print(tree)                            # And (Or T F) (Not F)
assert tree == formula
```

The five rules of `render` serve as the grammar, so the parser cannot disagree
with the printer.

## More

The [examples](https://andyjost.github.io/Sprite/Examples.html) include a
[C++ overload resolver](https://github.com/andyjost/Sprite/tree/master/examples/21-cxx-types-overloads)
whose rules follow the C++ standard, and a
[build system](https://github.com/andyjost/Sprite/tree/master/examples/24-build-system)
in which Curry works out which steps a build needs while Python runs the commands.

## Installation

The `--pre` flag is needed while Sprite is in alpha. Sprite runs on Python 3.11.4
through 3.15, and wheels cover Linux, macOS, and Windows. The package installs
three commands: `sprite` opens the Curry REPL, `sprite-exec` runs a Curry program,
and `sprite-make` compiles one.

Sprite compiles functions to native code when a C++ compiler or the `jit` extra is
available, and interprets them otherwise. The `jit` extra needs a platform that
llvmlite supports:

```sh
pip install --pre "curry[jit]"
```

If no wheel fits your platform, pip builds the source distribution. That needs a
C++ compiler and the Python development headers. pip installs CMake and Ninja in
its isolated build environment. The Curry front end is needed at run time for new
Curry text; PAKCS, Prolog and Haskell are not.

## Documentation

The [documentation](https://andyjost.github.io/Sprite/) has a
[Quickstart](https://andyjost.github.io/Sprite/Quickstart.html), a
[Curry primer](https://andyjost.github.io/Sprite/CurryPrimer/index.html) for Python
programmers, the [Python API](https://andyjost.github.io/Sprite/PythonAPI/index.html),
the [REPL](https://andyjost.github.io/Sprite/REPL.html), and a
[Status](https://andyjost.github.io/Sprite/Status.html) page that says what works
today. The Fair Scheme that Sprite implements is proved
[sound, complete, and optimal](https://doi.org/10.15760/etd.3564) in a dissertation.

## Contributing

Bug reports with a reproducer are welcome on the
[issue tracker](https://github.com/andyjost/Sprite/issues). We don't take unsolicited
pull requests, so open an issue first.
[CONTRIBUTING.md](https://github.com/andyjost/Sprite/blob/master/CONTRIBUTING.md) has
the setup and the conventions.

## License

[BSD 3-Clause](https://github.com/andyjost/Sprite/blob/master/LICENSE). The Curry
library under `curry/lib` is the base library of PAKCS and carries its own license
and a notice of its origin.

## About the name

Version 0.9.0a1 was published as `currylang`; from 0.9.0a2 the distribution is
`curry`.
