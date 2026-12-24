# Accumulation

Doubling the size of a left-nested chain of `And` and `Or` formulas almost
quadruples the rewrite steps of the
[introductory renderer](../../README.md#getting-started). You can build
the same text in one pass by giving each recursive call the text that
comes after it. Python still builds the formula and receives a string.

From this directory, import the module and call the new renderer with
the same formula as the introduction.

```python
import curry
curry.path.insert(0, '.')
from curry.lib import Accumulation as A

formula = A.And(A.Or(A.T, A.F), A.Not(A.F))
print(curry.eval(A.renderAcc(formula)).one())
```

```text
((T | F) & !F)
```

The symbol call builds a Curry expression; `curry.eval(...).one()`
evaluates it and returns the string to Python. [Accumulation.curry](Accumulation.curry)
keeps the introduction's `Formula` and `render` alongside `renderAcc` so
you can compare them.

A Curry string is a list of characters. To produce `xs ++ ys`, append
walks the list `xs` and copies its cells, ending with `ys` as the tail.
Its cost is proportional to the length of `xs`. In `render (And p q)`,
both child strings have text appended after them. When a deep formula
is built with each new `And` around the previous formula, the growing
child string is copied again at every parent. The total work grows with
the square of the depth. A balanced tree copies text at fewer ancestors,
but still copies it at each level.

The repair passes the remaining text as an accumulating parameter.
Here are the entry point, leaf rule and `And` rule from the module.

```curry
renderAcc p = renderOnto p []
renderOnto T rest = 'T':rest
renderOnto (And p q) rest = '(':renderOnto p (' ':'&':' ':renderOnto q (')':rest))
```

The operator `:` puts one character in front of a list. The `And` rule
puts the closing parenthesis before `rest`, renders `q` before that,
and gives `p` the operator and everything after it as its remaining text.
Each call adds its own characters without walking a child's result.
The module handles `F`, `Not` and `Or` the same way. With just a formula
as its argument, `renderOnto p` is a function from the rest of the text
to the completed text; this is the `ShowS` idiom.

Does the parser of the introduction still work? Yes, with the same rule
and the new renderer in the pattern.

```curry
parse (render p) = p
parseAcc (renderAcc p) = p
```

From Python, you get the original formula back.

```python
tree = curry.eval(A.parseAcc('((T | F) & !F)')).one()
print(tree)
assert tree == formula
```

```text
And (Or T F) (Not F)
```

A functional pattern matches whatever its function can produce, and both
renderers produce the same text. For the text above, the accumulating
form parses in fewer rewrite steps, though both parsers remain toys for
long inputs.

[go.py](go.py) builds a left-nested chain and a balanced tree in Python,
each with an outer `Not`. Sizes count every constructor occurrence,
including leaves. It checks that both renderers agree and subtracts
`curry.stats()['steps']` before evaluation from the count after the
complete string returns. These are rewrite steps from `./run`.

| Shape | Formula nodes | `render` steps | `renderAcc` steps |
| --- | ---: | ---: | ---: |
| Chain | 256 | 50,044 | 257 |
| Chain | 512 | 198,396 | 513 |
| Balanced | 256 | 5,890 | 257 |
| Balanced | 512 | 13,314 | 513 |

The accumulator's work grows in step with the size for either shape.
The counts cover Curry evaluation; they do not measure the cost of
building Python terms or converting the result to a Python string.
The run script leaves JIT compilation off by default.

The same repair applies to a list of answers or a log built by appending
completed pieces. Pass along the tail that follows each piece, then
supply the empty list at the entry point. For small inputs, the direct
version is often enough. The introductory `render` is right as it is;
accumulation is useful when repeated copying becomes a cost you need to
remove.

With a staged checkout, run `./run` here. After `pip install --pre curry`,
run `python go.py` from this directory. The file [expected.out](expected.out)
records `./run`, including its `% python go.py` heading.
Continue with [trees](../05-trees/README.md) or
[functional-pattern parsing](../14-parser-functional-patterns/README.md).
The [Quickstart](../../docs/source/Quickstart.rst) takes you through your
first calls; [tell us what you try](https://github.com/andyjost/Sprite/issues).
