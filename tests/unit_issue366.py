'''Issue #366: type and display reads reject terms from an earlier session.'''
import cytest # from ./lib; must be first
import curry


class TestStaleTermReads(cytest.TestCase):
  def test_stale_answer_bindings(self):
    curry.reset(interpret='all', jit='off')
    variable = curry.free('x')
    answers = [curry.Answer(0, curry.Bindings([('x', value)]))
        for value in (variable, [0, (variable, 1)])]
    for answer in answers:
      self.assertIn('x=', curry.show(answer))
    curry.reset(interpret='all', jit='off')
    for answer in answers:
      with self.subTest(nested=isinstance(answer.bindings['x'], list)):
        with self.assertRaises(curry.StaleError):
          curry.show(answer)

  def test_cached_type_with_foreign_module(self):
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    module = other.compile('f :: Int\nf = 1\n', modulename='Foreign366')
    value = curry.term([module.f])
    for defaulted in (False, True):
      self.assertEqual(curry.typeof(value, defaulted=defaulted), '[Int]')
    other.reset()
    with self.assertRaises(curry.StaleError):
      curry.eval(value)
    for defaulted in (False, True):
      with self.subTest(defaulted=defaulted):
        with self.assertRaises(curry.StaleError):
          curry.typeof(value, defaulted=defaulted)

  def test_reproducer(self):
    curry.reset(interpret='all', jit='off')
    module = curry.compile('data Color = Red | Blue\n'
        'pick :: Color -> Int\npick Red = 1\npick Blue = 2\n', name='Stale366')
    term, call, variable = module.pick, module.pick(module.Blue), curry.free('x')
    shown = curry.eval(module.Red).one()
    unshown = curry.eval(module.Blue).one()
    self.assertEqual(curry.show(shown), 'Red')
    self.assertEqual(curry.typeof(term), 'Color -> Int')
    self.assertEqual(curry.typeof(call), 'Int')
    self.assertEqual(curry.show(term), 'pick')
    curry.reset(interpret='all', jit='off')
    for name, value in (('symbol', term), ('call', call), ('variable', variable),
                        ('shown', shown), ('unshown', unshown)):
      for read in (curry.show, curry.typeof,
                   lambda value: curry.typeof(value, defaulted=True), curry.eval):
        with self.subTest(value=name, read=read):
          with self.assertRaisesRegex(curry.StaleError, 'reset.*build it again'):
            read(value)

  def test_nested_stale_values(self):
    curry.reset(interpret='all', jit='off')
    value = curry.term(1)
    curry.reset(interpret='all', jit='off')
    for nested in ([value], (value,), curry.Answer(value, curry.Bindings())):
      for read in (curry.show, curry.typeof):
        with self.subTest(container=type(nested).__name__, read=read):
          with self.assertRaises(curry.StaleError):
            read(nested)
