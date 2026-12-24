'''Held-variable lookup is linear and preserves Python identities.'''
import cytest # from ./lib; must be first
import cProfile
import curry
import pstats
from curry.expressions import free
from curry.interpreter.eval import _Variables


class TestIssue476(cytest.TestCase):
  def check_work(self, api):
    counts = []
    for n in (64, 256):
      variables = [curry.free() for _ in range(n)]
      goal = curry.term(variables)
      profile = cProfile.Profile()
      results = profile.runcall(lambda: list(api(goal)))
      code = free._shared.__code__
      key = (code.co_filename, code.co_firstlineno, code.co_name)
      count = pstats.Stats(profile).stats[key][1]
      counts.append(count)
      with self.subTest(api=api.__name__, n=n):
        # Previously each converted variable scanned the held markers,
        # taking n*(n+1)/2 reads for eval and twice that for solve.
        self.assertLessEqual(count, 8 * n)
        self.assertEqual(len(results), 1)
        value = results[0].value if api is curry.solve else results[0]
        self.assertEqual(len(value), n)
        for actual, expected in zip(value, variables):
          self.assertIs(actual, expected)
        if api is curry.solve:
          bindings = results[0].bindings
          self.assertEqual(len(bindings), n)
          for actual, expected in zip(bindings.values(), variables):
            self.assertIs(actual, expected)
            self.assertIs(bindings[expected], expected)
    self.assertLessEqual(counts[1], 5 * counts[0])

  def test_eval_work(self):
    self.check_work(curry.eval)

  def test_solve_work(self):
    self.check_work(curry.solve)

  def test_later_answer_realizes_another_variable(self):
    for api in (curry.eval, curry.solve):
      x, y = curry.free('x'), curry.free('y')
      goal = curry.choice([x, x], [y, y])
      for _ in range(2):
        results = list(api(goal))
        self.assertEqual(len(results), 2)
        for answer, expected in zip(results, (x, y)):
          value = answer.value if api is curry.solve else answer
          self.assertIs(value[0], expected)
          self.assertIs(value[1], expected)
          if api is curry.solve:
            self.assertEqual(list(answer.bindings), ['x', 'y'])
            self.assertIs(answer.bindings[x], x)
            self.assertIs(answer.bindings[y], y)

  def test_foreign_identity_survives_between_answers(self):
    P = curry.import_('Prelude')
    for api in (curry.eval, curry.solve):
      goal = curry.term((P.unknown, curry.choice(False, True)))
      answers = list(api(goal))
      values = [a.value for a in answers] if api is curry.solve else answers
      self.assertEqual([v[1] for v in values], [False, True])
      self.assertIsInstance(values[0][0], curry.Var)
      self.assertIs(values[0][0], values[1][0])
      if api is curry.solve:
        self.assertTrue(all(len(a.bindings) == 0 for a in answers))

  def test_first_source_identity_wins(self):
    interp = cytest.raw.interp()
    x, y = curry.free(), curry.free()
    self.assertIs(curry.eval(x).one(), x)
    node = x._marker._shared(interp)
    y._marker._share(interp, node)
    resolve = _Variables(interp, [y, x])
    from curry.typecheck.builder import _follow
    self.assertIs(resolve(_follow(node)), y)

  def test_stream_realizes_variables_at_later_events(self):
    P = curry.import_('Prelude')
    S = curry.import_('Sprite.Stream')
    x, y, z = [curry.free(type='Bool') for _ in range(3)]
    action = P['>>'](getattr(S, 'yield')(x),
        P['>>'](getattr(S, 'yield')(y), P.returnIO(z)))
    stream = curry.stream(action)
    values = list(stream)
    self.assertEqual(len(values), 2)
    self.assertIs(values[0], x)
    self.assertIs(values[1], y)
    self.assertIs(stream.result, z)
