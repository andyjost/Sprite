'''Issue #366: type and display reads reject terms from an earlier session.'''
import cytest # from ./lib; must be first
import curry
import json
from pathlib import Path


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

    counts = dict(generated=0, construction_rejections=0, evaluated=0,
                  rejected=0, diagnostic_str=0)

    golden = json.loads((Path(__file__).parent / 'data' / 'issue366-live.json').read_text())

    def outcome(read, value):
      try:
        result = read(value)
        if isinstance(result, curry.Results):
          try:
            # All goals below are finite identities, constructors or literals.
            # The runner bounds the file; consume one result, never a whole search.
            item = next(iter(result), None)
            text = repr(item)
            counts['evaluated'] += 1
          finally:
            result.close()
      except curry.StaleError as error:
        return ['stale', str(error)]
      except (CurryTypeError, curry.EvaluationError) as error:
        if read is curry.eval:
          counts['rejected'] += 1
        return ['rejected', type(error).__name__, str(error)]
      else:
        return ['success', text if isinstance(result, curry.Results) else str(result)]

    for owner in ('main', 'second'):
      for reset in ('none', 'main', 'second', 'both', 'reverse'):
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
              refused = container == 'foreign-call' and kind in (
                  'symbol', 'partial', 'string', 'shown', 'unshown')
              try:
                value = build(part)
              except CurryTypeError as error:
                counts['construction_rejections'] += 1
                self.assertTrue(refused, 'unexpected construction rejection: %s' % error)
                continue
              self.assertFalse(refused, 'expected construction rejection')
              cases.append((kind, container, value))
        if reset == 'reverse':
          other.reset()
          main.reset()
        if reset in ('main', 'both'):
          main.reset()
        if reset in ('second', 'both'):
          other.reset()
        for kind, container, value in cases:
          key = '/'.join((owner, kind, container))
          expected = outcome(curry.eval, value)
          if expected[0] != 'stale':
            self.assertEqual(expected, golden[key]['eval'], key + '/eval')
          for name, read in (('show', curry.show), ('str', str), ('typeof', curry.typeof),
                             ('defaulted', lambda v: curry.typeof(v, defaulted=True))):
            with self.subTest(owner=owner, reset=reset, kind=kind,
                              container=container, read=name):
              if name == 'str' and type(value) in (list, tuple):
                # Python containers use diagnostic repr for their elements.
                counts['diagnostic_str'] += 1
                self.assertIsInstance(str(value), str)
              else:
                actual = outcome(read, value)
                self.assertEqual(actual, expected if expected[0] == 'stale'
                                 else golden[key][name], key + '/' + name)

    print('Liveness table:', counts)

  def test_table_detects_changed_live_read(self):
    import unittest
    from unittest.mock import patch
    original = curry.show
    for failure in ('text', 'rejection'):
      def changed(value):
        result = original(value)  # Preserve every stale rejection.
        import sys
        if sys._getframe(1).f_code.co_name not in ('outcome', 'stale_message'):
          return result
        if failure == 'rejection':
          raise curry.CurryTypeError('injected live rejection')
        return result + ' changed'
      result = unittest.TestResult()
      with patch.object(curry, 'show', changed):
        type(self)('test_read_liveness_table').run(result)
      with self.subTest(failure=failure):
        self.assertTrue(result.failures, 'the table accepted a changed live read')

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
