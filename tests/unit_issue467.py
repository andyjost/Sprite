'''Issue #467: constructor metadata composes without revisiting old nodes.'''
import cytest # from ./lib; must be first
import curry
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
      self.assertEqual(len(result._construction_forms), 4)
    self.assertGreater(visits[0][0], 0)
    self.assertEqual(visits[0], visits[1])
    print('constructor visits (all forms, Terms): %s, %s' % tuple(visits))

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
