'''Issue #338: arguments retain the generations of their parent term.'''
import cytest # from ./lib; must be first
import curry


OLD = 'revision :: Int\nrevision = 1\n'
NEW = OLD.replace('1', '2')


class TestArgumentOwners(cytest.TestCase):
  def fixture(self, tuple_=False):
    curry.reset(interpret='all', jit='off')
    owner = curry.compile(OLD, name='Dep338')
    parsed = curry.parse('revision', imports=[owner])
    parent = curry.term((parsed, parsed) if tuple_ else [parsed])
    child = parent.args[0]
    return owner, parsed, parent, child

  def test_00_successful_reload(self):
    owner, parsed, parent, child = self.fixture()
    self.assertEqual(curry.eval(child).one(), 1)
    curry.reload(owner, text=NEW)
    for held in (parsed, parent, child):
      with self.subTest(held=type(held).__name__):
        with self.assertRaisesRegex(curry.StaleError, 'reload'):
          curry.eval(held).one()

  def test_tuple_and_tail_keep_parent_record(self):
    for tuple_ in (False, True):
      owner, parsed, parent, child = self.fixture(tuple_)
      children = parent.args
      self.assertTrue(parent._dependencies)
      for child in children:
        self.assertEqual(child._dependencies, parent._dependencies)
      curry.reload(owner, text=NEW)
      for child in children:
        with self.assertRaisesRegex(curry.StaleError, 'reload'):
          curry.eval(child).one()

  def test_failed_reload_resets_children(self):
    from curry.interpreter import session
    from unittest import mock
    owner, parsed, parent, child = self.fixture()
    with mock.patch.object(session, '_publish_replacement', side_effect=RuntimeError('injected')):
      with self.assertRaisesRegex(curry.LoadError, 'interpreter was reset'):
        curry.reload(owner, text=NEW)
    for held in (parsed, parent, child):
      with self.assertRaisesRegex(curry.StaleError, 'reset'):
        curry.eval(held).one()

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
    curry.reload(producer, text='make :: Token\nmake = Token 2\n')
    self.assertEqual(curry.eval(value).one().args, (1,))
    for held in (value, answer.value, binding):
      self.assertEqual(held.symbol.module.__name__, 'Values338')
    curry.reload(base, text='data Token = Token Int\n'
        'force :: Token -> Token\nforce (Token n) = Token n\nextra = 2\n')
    for held in (value, answer.value, binding):
      with self.assertRaisesRegex(curry.StaleError, 'reload'):
        curry.eval(held).one()

  def test_late_failed_reload_resets_children(self):
    from unit_issue337 import late_failure
    owner, parsed, parent, child = self.fixture()
    with late_failure(self, owner):
      with self.assertRaisesRegex(curry.LoadError, 'interpreter was reset'):
        curry.reload(owner, text=NEW)
    for held in (parsed, parent, child):
      with self.assertRaisesRegex(curry.StaleError, 'reset'):
        curry.eval(held).one()
