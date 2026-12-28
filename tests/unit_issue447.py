'''Returned functions distinguish captured Python variables (#447).'''
import cytest # from ./lib; must be first
from unittest.mock import patch
import curry
from curry import inspect
from curry.expressions import free


class TestIssue447(cytest.TestCase):
  def check_captures(self, search=None):
    P = curry.import_('Prelude')
    x, y = (curry.free(name, type='Bool') for name in ('x', 'y'))

    def capture(value, result='Bool'):
      goal = curry.term(P.const(value), type='Bool -> ' + result)
      return curry.eval(goal, search=search).one()

    def check(first, same, distinct):
      self.assertEqual(first, same)
      self.assertEqual(hash(first), hash(same))
      self.assertNotEqual(first, distinct)
      self.assertEqual(len({first, same, distinct}), 2)

    a = capture(x)
    check(a, capture(x), capture(y))
    check(*(capture(P.Just(v), 'Maybe Bool') for v in (x, x, y)))
    self.assertEqual(curry.eval(P.id(a), search=search).one(), a)

    ground, same = capture(True), capture(True)
    self.assertEqual(ground, same)
    self.assertEqual(hash(ground), hash(same))

    # Ordinary Curry unknown is a computation, not a Python marker.
    ordinary, other = capture(P.unknown), capture(P.unknown)
    self.assertEqual(str(ordinary), 'const unknown')
    self.assertEqual(ordinary, other)
    self.assertEqual(hash(ordinary), hash(other))
    self.assertNotEqual(a, ordinary)

    # Demanding x forwards its allocator. The key must survive that step.
    saved = {a}
    self.assertIs(curry.eval(x, search=search).one(), x)
    self.assertIn(capture(x), saved)

  @cytest.with_flags()
  def test_default(self):
    self.check_captures()

  @cytest.with_flags(inline_budget=0, interpret='all', jit='off')
  def test_interpreted(self):
    for search in ('fair', 'dfs'):
      with self.subTest(search=search):
        self.check_captures(search)

  @cytest.with_flags(interpret='off', jit='off')
  def test_compiled(self):
    for search in ('fair', 'dfs'):
      with self.subTest(search=search):
        self.check_captures(search)

  @cytest.with_flags(interpret='all', jit='eager')
  def test_eager(self):
    for search in ('fair', 'dfs'):
      with self.subTest(search=search):
        self.check_captures(search)

  def test_capture_work(self):
    P = curry.import_('Prelude')
    counts = []
    for n in (16, 64):
      variables = [curry.free(type='Bool') for _ in range(n)]
      fields = [P.Just(v) for v in variables] * 2
      goal = curry.term(P.const(fields), type='Bool -> [Maybe Bool]')
      with patch.object(free, '_shared', autospec=True, side_effect=free._shared) as reads:
        first = curry.eval(goal).one()
      self.assertIs(first.args[0][0], first.args[0][n])
      self.assertIs(first.args[0][0].args[0], variables[0])
      same = curry.eval(goal).one()
      with patch.object(inspect, 'isa_ctor', wraps=inspect.isa_ctor) as visits:
        self.assertEqual(first, same)
        self.assertEqual(hash(first), hash(same))
      # One marker index per result; four key walks over 2n cells,
      # n shared Just nodes, the partial application and the empty list.
      self.assertLessEqual(reads.call_count, 4 * n)
      self.assertEqual(visits.call_count, 4 * (3 * n + 2))
      counts.append(reads.call_count)
    self.assertLessEqual(counts[1], 4 * counts[0])
