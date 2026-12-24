'''Issue #467: constructor metadata composes without revisiting old nodes.'''
import cytest # from ./lib; must be first
import curry
import copy
import pickle
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from curry.objects import terms


class TestConstructorSummaries(cytest.TestCase):
  def test_visits_are_bounded_by_dependencies(self):
    module = curry.compile('data W = L | N W W')
    visits = []
    original = terms.walk_forms
    for size in (40, 160):
      value = module.L
      for _ in range(size):
        value = module.N(module.L, value)
      counts = [0, 0]
      def counted(*args, **kwds):
        for form in original(*args, **kwds):
          counts[0] += 1
          counts[1] += isinstance(form, terms.Term)
          yield form
      with patch.object(terms, 'walk_forms', counted):
        result = module.N(module.L, value)
      visits.append(tuple(counts))
      self.assertIs(result._args[1], value)
    self.assertGreater(visits[0][0], 0)
    self.assertEqual(visits[0], visits[1])
    print('constructor visits (all forms, Terms): %s, %s' % tuple(visits))

  def test_frontier_representation(self):
    module = curry.compile('data W = L | N W W')
    value = module.N(module.L, module.N(module.L, module.L))
    self.assertEqual(len(value._construction_forms), 4)
    self.assert_summary(value)

  def test_distinct_literal_frontiers_stay_bounded(self):
    module = curry.compile('data W a = L | N a (W a)')
    for convert in (int, float, str, curry.Char, bool):
      for wrap in (lambda x: x, curry.term):
        with self.subTest(convert=convert, wrap=wrap):
          constructor = curry.term(module.N)
          value = module.L
          sizes = []
          for k in range(40):
            literal = convert(chr(65 + k) if convert is curry.Char else k)
            value = constructor(wrap(literal), value)
            sizes.append(len(value._construction_forms))
          # A term literal still owns a session; equal provenance is shared.
          self.assertEqual(len(set(sizes[1:])), 1)
          self.assertLessEqual(max(sizes), 5)
          self.assert_summary(value)

  def assert_summary(self, value):
    summary = terms._construction_summary(value)
    self.assertEqual(terms.operator_modules(summary), terms.operator_modules(value))
    self.assertEqual(terms.iterator_sessions(summary), terms.iterator_sessions(value))
    self.assertEqual(terms.has_refs(summary), terms.has_refs(value))
    expected = {}
    held = {}
    for form in terms.walk_forms(value):
      if isinstance(form, terms.Var):
        held[id(form)] = form
        if form.name is not None:
          expected[form.name] = form
    self.assertEqual(list(terms.named_vars(summary)), list(expected))
    for name, var in expected.items():
      self.assertIs(terms.named_vars(summary)[name], var)
    actual = {id(v): v for v in terms.walk_forms(summary) if isinstance(v, terms.Var)}
    self.assertEqual(list(actual), list(held))

  def test_operator_modules_and_shared_children(self):
    left = curry.compile('data A = A', name='Left467')
    right = curry.compile('data B = B', name='Right467')
    box = curry.compile('data Box a b = Box a b', name='Box467')
    child = box.Box(left.A, right.B)
    value = box.Box(child, child)
    self.assert_summary(value)
    self.assertEqual([m.__name__ for m in value._operator_modules],
                     ['Box467', 'Left467', 'Right467'])
    self.assertIs(value._args[0], child)
    self.assertIs(value._args[1], child)

  def test_data_constructor_keeps_child_identity(self):
    module = curry.compile('data W = L | N W W')
    leaf = module.L
    child = module.N(leaf, leaf)
    value = module.N(child, child)
    self.assertIs(type(value), module.N)
    self.assertIs(value.args[0], child)
    self.assertIs(value.args[1], child)
    self.assert_summary(value)

  def test_named_and_anonymous_variables(self):
    p = curry.import_('Prelude')
    x, y, unnamed = curry.free('x'), curry.free('y'), curry.free()
    child = p.const(x, p.const(y, unnamed))
    value = p.const(child, child)
    self.assert_summary(value)
    self.assertEqual(list(value.free_vars), ['x', 'y'])
    self.assertIs(value.free_vars['x'], x)
    self.assertEqual(value._held_vars, (x, y, unnamed))
    other = p.id(curry.free('x'))
    with self.assertRaisesRegex(curry.CurryTypeError, "two different variables named 'x'"):
      p.const(value, other)

  def test_iterator_records_remain_live(self):
    p = curry.import_('Prelude')
    child = p.id(iter([1, 2]))
    value = p.id(child)
    self.assert_summary(value)
    self.assertEqual(len(value._iterator_sessions), 1)
    self.assertIs(value._iterator_sessions[0], child._iterator_sessions[0])
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    record = value._iterator_sessions[0]
    record.validate(other.import_('Prelude'))
    other.reset()
    self.assert_stale_construction(value)

  def test_nested_iterator_session_can_end(self):
    from curry.typecheck.builder import _IteratorSession
    p = curry.import_('Prelude')
    value = p.id(p.id(iter([1])))
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    value._iterator_sessions[0].retain([_IteratorSession(other)])
    other.reset()
    self.assert_stale_construction(value)

  def test_references_keep_their_scope(self):
    p = curry.import_('Prelude')
    child = p.id(curry.ref('x'))
    value = p.id(child)
    self.assert_summary(value)
    self.assertTrue(value._has_refs)
    with self.assertRaisesRegex(curry.CurryTypeError, 'references x need bindings'):
      curry.eval(value)
    self.assertEqual(curry.eval(curry.let(value, x=1)).one(), 1)

  def assert_stale_construction(self, value):
    with self.assertRaises(curry.StaleError) as expected:
      terms.check_live(value)
    with self.assertRaises(curry.StaleError) as actual:
      curry.import_('Prelude').id(value)
    self.assertEqual(str(actual.exception), str(expected.exception))

  def test_reset_checks_the_original_term_session(self):
    p = curry.import_('Prelude')
    value = p.id(p.id(1))
    curry.reset()
    self.assert_stale_construction(value)

  def test_replaced_symbol_owner_is_checked_again(self):
    p = curry.import_('Prelude')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    foreign = other.import_('Prelude')
    module = curry.compile('f :: Int -> Int\nf x = x')
    child = module.f(1)
    value = p.id(child)
    child.symbol.module = foreign
    other.reset()
    self.assert_stale_construction(value)

  def test_retired_module_is_checked_again(self):
    p = curry.import_('Prelude')
    module = curry.compile('f :: Int -> Int\nf x = x')
    value = p.id(module.f(1))
    setattr(module, '.retired', True)
    self.assert_stale_construction(value)

  def test_variable_can_acquire_another_owner(self):
    p = curry.import_('Prelude')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    x = curry.free('x')
    value = p.id(p.id(x))
    other.import_('Prelude').id(x)
    other.reset()
    self.assert_stale_construction(value)

  def test_mutable_borrowed_forms_keep_the_full_check(self):
    from curry.expressions import typed
    for kind in ('list', 'typed', 'let'):
      with self.subTest(kind=kind):
        curry.reset()
        p = curry.import_('Prelude')
        other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
        foreign = other.import_('Prelude').id(1)
        form = {'list': [1], 'typed': typed(1, 'Int'),
                'let': terms.LetForm(1, {})}[kind]
        child = curry.Term(curry._interpreter_, form)
        value = p.id(child)
        if kind == 'list':
          form.append(foreign)
        elif kind == 'typed':
          form.value = foreign
        else:
          form.bindings['x'] = foreign
        other.reset()
        self.assert_stale_construction(value)


class TestConstructorCompatibility(cytest.TestCase):
  def assert_stale_construction(self, value):
    with self.assertRaises(curry.StaleError) as expected:
      terms.check_live(value)
    with self.assertRaises(curry.StaleError) as actual:
      curry.import_('Prelude').id(value)
    self.assertEqual(str(actual.exception), str(expected.exception))
    return str(actual.exception)

  def test_copied_form_remains_borrowed(self):
    p = curry.import_('Prelude')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    foreign = other.import_('Prelude').id(2)
    form = copy.copy(p.id(1)._form)
    child = curry.Term(curry._interpreter_, form)
    parent = p.id(child)
    form[1] = foreign
    other.reset()
    self.assertEqual(self.assert_stale_construction(child),
        'the term of module Prelude was built before curry.reset(); '
        'build it again from Prelude')
    self.assert_stale_construction(parent)

  def test_term_copy_protocols(self):
    value = curry.import_('Prelude').id(1)
    shallow = copy.copy(value)
    self.assertIsNot(shallow, value)
    self.assertIs(shallow._form, value._form)
    self.assertIs(shallow._args, value._args)
    self.assertEqual(curry.eval(shallow).one(), 1)
    for operation in (copy.deepcopy, pickle.dumps):
      with self.subTest(operation=operation):
        with self.assertRaises(TypeError) as caught:
          operation(value)
        self.assertEqual(str(caught.exception), "cannot pickle 'CurryModule' object")
    curry.reset()
    self.assert_stale_construction(shallow)

  @unittest.skipIf(cytest.interpret_mode() == 'off',
      'interpret:off cannot map a second compiled object under one module name; '
      'curry.reset() does not unload compiled objects')
  def test_children_across_module_reload(self):
    old = curry.compile('f :: Int -> Int\nf x = x', name='Generation467')
    child = old.f(1)
    # Public reload is reset followed by import/compile of the new program.
    curry.reset()
    new = curry.compile('f :: Int -> Int\nf x = x + 1', name='Generation467')
    fresh = new.f(2)
    self.assertIsNot(old, new)
    self.assertEqual(curry.eval(fresh).one(), 3)
    p = curry.import_('Prelude')
    for args in ((child, fresh), (fresh, child)):
      with self.subTest(old_first=args[0] is child):
        with self.assertRaises(curry.StaleError) as caught:
          p.const(*args)
        self.assertEqual(str(caught.exception),
            'the term of module Generation467 was built before curry.reset(); '
            'build it again from Generation467')

  def test_children_across_unchanged_module_reload(self):
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'UnchangedGeneration467.curry'
      source.write_text('module UnchangedGeneration467 where\n'
          'f :: Int -> Int\nf x = x\n', encoding='ascii')
      old = curry.import_(source)
      child = old.f(1)
      curry.reset()
      new = curry.import_(source)
      fresh = new.f(2)
      self.assertIsNot(old, new)
      self.assertEqual(curry.eval(fresh).one(), 2)
      p = curry.import_('Prelude')
      for args in ((child, fresh), (fresh, child)):
        with self.subTest(old_first=args[0] is child):
          with self.assertRaises(curry.StaleError) as caught:
            p.const(*args)
          self.assertEqual(str(caught.exception),
              'the term of module UnchangedGeneration467 was built before curry.reset(); '
              'build it again from UnchangedGeneration467')

  def test_stale_cause_precedence(self):
    p = curry.import_('Prelude')
    peers = [curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
             for _ in range(2)]
    modules = [peer.compile('f :: Int -> Int\nf x = x', modulename=name)
               for peer, name in zip(peers, ('First467', 'Second467'))]
    left, right = [module.f(1) for module in modules]
    forward, reverse = p.const(left, right), p.const(right, left)
    # Both causes apply to First467. Session staleness wins over retirement.
    setattr(modules[0], '.retired', True)
    for peer in peers:
      peer.reset()
    for value, name in ((forward, 'First467'), (reverse, 'Second467')):
      with self.subTest(first=name):
        self.assertEqual(self.assert_stale_construction(value),
            'module %s was held before curry.reset(); build it again from %s'
            % (name, name))

  def test_custom_subclass_argument(self):
    class Custom(curry.Term):
      __slots__ = ('_operator_modules',)
    p = curry.import_('Prelude')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    child = Custom(curry._interpreter_, p.id(1)._form)
    value = p.id(child)
    self.assertIs(value._args[0], child)
    self.assertEqual(curry.eval(value).one(), 1)
    object.__setattr__(child, '_operator_modules', (other.import_('Prelude'),))
    other.reset()
    self.assert_stale_construction(value)

  def test_parsed_argument(self):
    p = curry.import_('Prelude')
    child = curry.parse('id (1 :: Int)')
    value = p.id(child)
    self.assertIs(value._args[0], child)
    self.assertEqual(curry.eval(value).one(), 1)
    curry.reset()
    self.assert_stale_construction(value)

  def test_evaluated_values_argument(self):
    p = curry.import_('Prelude')
    sf = curry.import_('Control.SetFunctions')
    child = curry.eval(sf.set0(curry.choice(1, 2))).one()
    self.assertIsInstance(child, curry.Values)
    value = p.id(child)
    self.assertEqual(sorted(curry.eval(value).one()), [1, 2])
    curry.reset()
    self.assert_stale_construction(value)

  def test_evaluated_function_argument(self):
    p = curry.import_('Prelude')
    module = curry.compile('inc :: Int -> Int\ninc x = x + 1')
    child = curry.eval(module.inc).one()
    value = p.map(child, [1, 2])
    self.assertEqual(list(curry.eval(value).one()), [2, 3])
    curry.reset()
    self.assert_stale_construction(value)

  def test_solve_binding_order_with_list_and_anonymous(self):
    module = curry.compile('f :: [Int] -> Int -> Bool\n'
        'f xs z = (xs =:= [1,2,1]) & (z =:= 3)')
    for anonymous in (False, True):
      with self.subTest(anonymous=anonymous):
        y, x, z = curry.free('y'), curry.free('x'), curry.free('z')
        value = module.f([y, curry.anonymous if anonymous else x, y], z)
        answer = curry.solve(value).one()
        self.assertEqual(answer.value, True)
        self.assertEqual(list(answer.bindings), ['y', 'z'] if anonymous else ['y', 'x', 'z'])
        self.assertEqual(dict(answer.bindings), {'y': 1, 'z': 3} if anonymous
                         else {'y': 1, 'x': 2, 'z': 3})
