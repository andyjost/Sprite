'''Issue #338: arguments keep their values and become stale after reset.'''
import cytest # from ./lib; must be first
import curry


OLD = 'revision :: Int\nrevision = 1\n'


class TestArgumentOwners(cytest.TestCase):
  def fixture(self, tuple_=False):
    curry.reset(interpret='all', jit='off')
    owner = curry.compile(OLD, name='Dep338')
    parsed = curry.parse('revision', imports=[owner])
    parent = curry.term((parsed, parsed) if tuple_ else [parsed])
    child = parent.args[0]
    return owner, parsed, parent, child

  def test_tuple_and_tail_keep_parent_record(self):
    for tuple_ in (False, True):
      owner, parsed, parent, child = self.fixture(tuple_)
      children = parent.args
      self.assertEqual(curry.eval(parent).one(), (1, 1) if tuple_ else [1])
      curry.reset()
      for child in children:
        with self.assertRaisesRegex(curry.StaleError, 'reset'):
          curry.eval(child)

  def test_evaluated_values_and_bindings_keep_their_own_symbols(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile('data Token = Token Int\n'
        'force :: Token -> Token\nforce (Token n) = Token n\n', name='Values338')
    producer = curry.compile('make :: Token\nmake = Token 1\n',
        name='Producer338', imports=[base])
    value = curry.eval(producer.make).one()
    variable = curry.free('x', type='Values338.Token')
    with curry.solve(base.force(variable)) as answers:
      answer = next(answers)
    binding = answer.bindings[variable]
    self.assertEqual(curry.eval(value).one().args, (1,))
    for held in (value, answer.value, binding):
      self.assertEqual(held.symbol.module.__name__, 'Values338')
