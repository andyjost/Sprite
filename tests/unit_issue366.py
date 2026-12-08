'''Issue #366: type and display reads reject terms from an earlier session.'''
import cytest # from ./lib; must be first
import curry


class TestStaleTermReads(cytest.TestCase):
  def test_nested_literal_session(self):
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    value = other.import_('Prelude').read(curry.term('1'))
    curry.reset()
    for read in (curry.eval, curry.show, curry.typeof,
                 lambda v: curry.typeof(v, defaulted=True), str):
      with self.subTest(read=read):
        with self.assertRaises(curry.StaleError):
          read(value)

  def test_str_and_diagnostic_repr(self):
    curry.reset(interpret='all', jit='off')
    variable = curry.free('x')
    bindings = curry.Bindings([('x', variable)])
    values = (variable, bindings, curry.Answer(variable, curry.Bindings()),
              curry.Answer(0, bindings))
    for value in values:
      self.assertIn('x', str(value))
    curry.reset()
    for value in values:
      with self.subTest(kind=type(value).__name__):
        with self.assertRaises(curry.StaleError):
          str(value)
        self.assertIsInstance(repr(value), str)

  def test_foreign_held_variable(self):
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    module = other.compile('f :: Int -> Int\nf x = x\n', modulename='ForeignVar')
    value = module.f(curry.free('x'))
    curry.reset()
    for read in (curry.eval, curry.show, curry.typeof):
      with self.subTest(read=read.__name__):
        with self.assertRaises(curry.StaleError):
          read(value)

  def test_read_liveness_table(self):
    from curry.objects.terms import Var, term
    from curry.exceptions import CurryTypeError

    counts = dict(generated=0, construction_skips=0, evaluated=0,
                  rejected=0, diagnostic_str=0)

    def stale_message(read, value):
      try:
        result = read(value)
        if isinstance(result, curry.Results):
          try:
            # All goals below are finite identities, constructors or literals.
            # The runner bounds the file; consume one result, never a whole search.
            next(iter(result), None)
            counts['evaluated'] += 1
          finally:
            result.close()
      except curry.StaleError as error:
        return str(error)
      except (CurryTypeError, curry.EvaluationError):
        # Finite type rejection is distinct from successful evaluation.
        if read is curry.eval:
          counts['rejected'] += 1
        return None
      else:
        if isinstance(result, curry.Results):
          result.close()
        return None

    for owner in ('main', 'second'):
      for reset in ('none', 'main', 'second', 'both'):
        curry.reset(interpret='all', jit='off')
        main = curry._interpreter_
        other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
        interp = main if owner == 'main' else other
        peer = other if owner == 'main' else main
        source = ('data Color = Red | Blue\n'
                  'f :: Int -> Int\nf x = x\ng :: Int -> Int -> Int\ng x y = x\n')
        module = interp.compile(source, modulename='Table366')
        peer_module = peer.compile(source, modulename='Peer366')
        shown = interp.eval(module.Red).one()
        unshown = interp.eval(module.Blue).one()
        curry.show(shown)
        parts = [('symbol', module.f), ('call', module.f(1)),
                 ('partial', module.g(1)), ('variable', Var(interp, 'x')),
                 ('literal', term(interp, 1)), ('string', term(interp, '1')),
                 ('read', interp.import_('Prelude').read(term(peer, '1'))),
                 ('numeric', interp.import_('Prelude')['+'](term(peer, 1), 2)), ('shown', shown), ('unshown', unshown)]
        cases = []
        for kind, part in parts:
          for container, build in (
              ('root', lambda p: p), ('list', lambda p: [p]),
              ('tuple', lambda p: (p, 0)),
              ('bindings', lambda p: curry.Answer(0, curry.Bindings([('x', p)]))),
              ('term-list', lambda p: term(peer, [p])),
              ('term-tuple', lambda p: term(peer, (p, 0))),
              ('foreign-call', lambda p: peer_module.f(p)),
              ('foreign-id', lambda p: peer.import_('Prelude').id(p))):
            with self.subTest(owner=owner, reset=reset, kind=kind, container=container):
              counts['generated'] += 1
              try:
                value = build(part)
              except CurryTypeError as error:
                counts['construction_skips'] += 1
                self.skipTest('construction refused: %s' % error)
              cases.append((kind, container, value))
        if reset in ('main', 'both'):
          main.reset()
        if reset in ('second', 'both'):
          other.reset()
        for kind, container, value in cases:
          expected = stale_message(curry.eval, value)
          for name, read in (('show', curry.show), ('str', str), ('typeof', curry.typeof),
                             ('defaulted', lambda v: curry.typeof(v, defaulted=True))):
            with self.subTest(owner=owner, reset=reset, kind=kind,
                              container=container, read=name):
              if name == 'str' and type(value) in (list, tuple):
                # Python containers use diagnostic repr for their elements.
                counts['diagnostic_str'] += 1
                self.assertIsInstance(str(value), str)
              else:
                self.assertEqual(stale_message(read, value), expected)

    print('Liveness table:', counts)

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
