import os
import curry

curry.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from curry.lib import Accumulation as A

formula = A.And(A.Or(A.T, A.F), A.Not(A.F))
text = curry.eval(A.renderAcc(formula)).one()
assert text == curry.eval(A.render(formula)).one() == '((T | F) & !F)'
print(text)

def chain(leaves):
    tree = A.T
    for i in range(1, leaves):
        tree = (A.And if i % 2 else A.Or)(tree, A.F if i % 2 else A.T)
    return tree

def balanced(leaves):
    if leaves == 1:
        return A.F
    return (A.And if leaves % 4 else A.Or)(
        balanced(leaves // 2), balanced(leaves // 2))

def measure(renderer, formula):
    goal = renderer(formula)
    before = curry.stats()['steps']
    text = curry.eval(goal).one()
    return text, curry.stats()['steps'] - before

print('shape     nodes  render steps  renderAcc steps')
for name, build in [('chain', chain), ('balanced', balanced)]:
    for leaves in (128, 256):
        formula = A.Not(build(leaves))
        text, steps = measure(A.render, formula)
        accumulated, acc_steps = measure(A.renderAcc, formula)
        assert text == accumulated
        print(f'{name:8}  {2 * leaves:5}  {steps:12}  {acc_steps:15}')
print('Both renderers agree on all five inputs.')
