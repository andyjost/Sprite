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
            # Consume every answer of these finite goals, including mutations.
            text = [repr(item) for item in result]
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

    for owner in getattr(self, '_owners', ('main', 'second')):
      for reset in getattr(self, '_resets', ('none', 'main', 'second', 'both', 'reverse')):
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
                key = '/'.join((owner, kind, container))
                self.assertEqual(str(error), golden[key]['construction'],
                                 key + '/construction')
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
          # Every part retains its owner. Peer-built forms retain the peer too;
          # read/numeric hold peer literals, and building foreign-call gives the
          # shared variable a peer Prelude dependency. Reset order does not
          # restore either owner. The frozen stale column pins the diagnostic.
          peer_owner = 'second' if owner == 'main' else 'main'
          dependencies = {owner}
          if kind in ('read', 'numeric', 'variable') or container in (
              'term-list', 'term-tuple', 'foreign-call', 'foreign-id'):
            dependencies.add(peer_owner)
          reset_owners = ({'main', 'second'} if reset in ('both', 'reverse')
                          else set() if reset == 'none' else {reset})
          stale = bool(dependencies & reset_owners)
          message = golden[key]['stale'][reset]
          self.assertEqual(stale, message is not None, key + '/liveness')
          for name, read in (('eval', curry.eval), ('show', curry.show), ('str', str),
                             ('typeof', curry.typeof),
                             ('defaulted', lambda v: curry.typeof(v, defaulted=True))):
            with self.subTest(owner=owner, reset=reset, kind=kind,
                              container=container, read=name):
              if name == 'str' and type(value) in (list, tuple):
                # Python containers use diagnostic repr for their elements.
                counts['diagnostic_str'] += 1
                self.assertIsInstance(str(value), type(''))
              else:
                expected = ['stale', message] if stale else golden[key][name]
                self.assertEqual(outcome(read, value), expected,
                                 key + '/' + name + ' reset=' + reset)

    print('Liveness table:', counts)

  def test_table_detects_mutations(self):
    import sys
    import unittest
    from contextlib import ExitStack
    from unittest.mock import patch
    readers = ('eval', 'show', 'str', 'typeof', 'defaulted')
    for fault in ('false-stale', 'false-live', 'text', 'type-error',
                  'evaluation-error', 'later-answer', 'construction-message'):
      targets = [(name,) for name in readers] + [readers]
      if fault in ('later-answer', 'construction-message'):
        targets = [('eval',)]
      for target in targets:
        reset = 'main' if fault == 'false-live' else 'none'
        case = type(self)('test_read_liveness_table')
        case._owners, case._resets = ('main',), (reset,)
        originals = dict(eval=curry.eval, show=curry.show, typeof=curry.typeof,
                         str=str)
        hits = set()

        def changed(name, original):
          def read(value, *args, **kw):
            frame = sys._getframe(1)
            # Only table reads, never construction or formatting of errors.
            direct = frame.f_code.co_name == '<lambda>' or frame.f_locals.get('read') is read
            if frame.f_code.co_name == '<lambda>':
              frame = frame.f_back
            if (frame.f_code.co_name != 'outcome' or not direct
                or value is not frame.f_locals.get('value')):
              return original(value, *args, **kw)
            context = frame.f_back.f_locals
            label = 'defaulted' if kw.get('defaulted') else name
            if (context.get('kind'), context.get('container')) != ('call', 'root') or label not in target:
              return original(value, *args, **kw)
            hits.add(label)
            if fault == 'false-stale':
              raise curry.StaleError('injected false staleness')
            if fault == 'type-error':
              raise curry.CurryTypeError('injected type error')
            if fault == 'evaluation-error':
              raise curry.EvaluationError('injected evaluation error')
            if fault == 'false-live':
              return originals['eval'](1) if name == 'eval' else {'show': 'f 1', 'str': 'f 1', 'typeof': 'Int'}[name]
            if fault == 'later-answer':
              return originals['eval'](curry.parse('1 ? 2'))
            if fault == 'text':
              return originals['eval'](99) if name == 'eval' else 'injected text'
            return original(value, *args, **kw)
          return read

        from curry.objects.terms import Term
        original_call = Term.__call__
        def construct(symbol, *args, **kw):
          try:
            return original_call(symbol, *args, **kw)
          except curry.CurryTypeError:
            raise curry.CurryTypeError('injected construction message') from None

        result = unittest.TestResult()
        with ExitStack() as stack:
          if fault == 'construction-message':
            stack.enter_context(patch.object(Term, '__call__', construct))
          else:
            for name, original in originals.items():
              if name == 'str':
                stack.enter_context(patch.dict(globals(), str=changed(name, original)))
              else:
                stack.enter_context(patch.object(curry, name, changed(name, original)))
          case.run(result)
        with self.subTest(fault=fault, readers=target):
          self.assertFalse(result.errors, result.errors)
          if fault != 'construction-message':
            self.assertEqual(hits, set(target))
          expected_labels = (['construction'] if fault == 'construction-message'
                             else ['main/call/root/' + name for name in target])
          for label in expected_labels:
            messages = '\n'.join(message for _, message in result.failures
                                 if label in message)
            self.assertIn(label, messages, 'table accepted ' + fault)
            if fault in ('false-stale', 'type-error', 'evaluation-error', 'text', 'construction-message'):
              marker = {'false-stale': 'injected false staleness',
                        'type-error': 'injected type error',
                        'evaluation-error': 'injected evaluation error',
                        'text': '99' if label.endswith('/eval') else 'injected text',
                        'construction-message': 'injected construction message'}[fault]
              self.assertIn(marker, messages)
            elif fault == 'false-live':
              self.assertIn('stale', messages)
              self.assertIn('the term of module Table366 was built before', messages)
            else:
              self.assertIn("['1', '2']", messages)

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
