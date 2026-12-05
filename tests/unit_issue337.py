'''Issue #337: implicit dictionaries carry their module generations.'''
import cytest # from ./lib; must be first
import curry, unittest
import threading
from unittest import mock


CLASS = 'data Token = Token\nclass Score a where\n  score :: a -> Int\n'
INSTANCE = 'instance Score Token where\n  score _ = 7\n'


class TestImplicitOwners(cytest.TestCase):
  def fixture(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile(CLASS, name='Class337')
    owner = curry.compile(INSTANCE, name='Instance337', imports=[base])
    return base, owner

  def test_00_successful_reload(self):
    base, owner = self.fixture()
    version = getattr(base, '.version')
    held = base.score(base.Token)
    self.assertEqual(curry.eval(held).one(), 7)
    curry.reload(owner, text=INSTANCE.replace('7', '8'))
    self.assertIs(getattr(base, '.version'), version)
    with self.assertRaisesRegex(curry.StaleError, 'Instance337.*reload'):
      curry.eval(held).one()
    self.assertEqual(curry.eval(base.score(base.Token)).one(), 8)

  def test_nested_dictionaries(self):
    base, owner = self.fixture()
    outer = curry.compile('instance Score a => Score [a] where\n'
        '  score xs = score (head xs)\n', name='List337', imports=[base])
    held = base.score([base.Token])
    self.assertEqual(curry.eval(held).one(), 7)
    self.assertTrue({'Class337', 'Instance337', 'List337'}.issubset(
        {m.__name__ for m, _ in held._dependencies}))
    curry.reload(owner, text=INSTANCE.replace('7', '8'))
    with self.assertRaisesRegex(curry.StaleError, 'Instance337.*reload'):
      curry.eval(held).one()
    self.assertEqual(curry.eval(base.score([base.Token])).one(), 8)
    fresh = base.score([base.Token])
    curry.reload(outer, text='instance Score a => Score [a] where\n'
        '  score xs = 9\n')
    with self.assertRaisesRegex(curry.StaleError, 'List337.*reload'):
      curry.eval(fresh).one()

  def test_table_read_across_reload_keeps_stamp_and_recovers(self):
    from unit_free_threading import CHILD
    code = r'''
curry.reset(interpret='all', jit='off')
base = curry.compile(class_source, name='Class337')
owner = curry.compile(instance_source, name='Instance337', imports=[base])
table = cytest.raw.interp().sigtable
version = getattr(owner, '.version')
table.clear()
captured, cleared, read_done, reload_done = (
    threading.Event() for _ in range(4))
local = threading.local()
real_find, real_clear = table._find, table.clear
read_version = []

def find(module):
  if module is owner and getattr(local, 'reader', False):
    if schedule == 'new_interface':
      captured.set()
      assert reload_done.wait(60), 'reload did not finish'
    result = real_find(module)
    captured.set()
    if schedule == 'old_interface':
      assert reload_done.wait(60), 'reload did not finish'
    return result
  return real_find(module)

def clear():
  real_clear()
  if not cleared.is_set():
    cleared.set()
    if schedule == 'between_clears':
      assert read_done.wait(60), 'reader did not publish'
      with table._lock:
        assert table._modules[id(owner)][1].version is read_version[0]

def read():
  if schedule == 'between_clears':
    assert cleared.wait(60), 'reload did not clear'
  local.reader = True
  try:
    read_version.append(getattr(owner, '.version'))
    return table._entry(owner)
  finally:
    local.reader = False
    read_done.set()

def reload():
  if schedule != 'between_clears':
    assert captured.wait(60), 'reader did not start'
  try:
    curry.reload(owner, text=instance_source.replace('7', '8'))
  finally:
    reload_done.set()

with mock.patch.object(table, '_find', find), \
     mock.patch.object(table, 'clear', clear):
  prior, _ = together(read, reload)
assert prior.interface is not None
assert prior.version is read_version[0]
assert prior.version is not getattr(owner, '.version')
assert getattr(owner, '.version') is not version
with table._lock:
  assert id(owner) not in table._modules, 'old stamp survived reload'
assert curry.eval(base.score(base.Token)).one() == 8
current = table._entry(owner)
assert current is not prior
assert current.version is getattr(owner, '.version')
instance = table.instance('Class337.Score', 'Class337.Token')
assert instance.version is current.version
print('ok')
'''
    for schedule in ('old_interface', 'between_clears', 'new_interface'):
      with self.subTest(schedule=schedule):
        proc = cytest.run_in_subprocess(CHILD +
            'class_source = %r\ninstance_source = %r\nschedule = %r\n'
            % (CLASS, INSTANCE, schedule) + code, 180, address_space=2 << 30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_selection_from_entry_with_older_stamp_is_rejected(self):
    from curry.typecheck.builder import TypedBuilder
    base, owner = self.fixture()
    table = cytest.raw.interp().sigtable
    prior = table._entry(owner)
    curry.reload(owner, text=INSTANCE.replace('7', '8'))
    # An in-flight reader can keep its old entry after the final clear.
    # Decode that view without publishing it into the current table.
    with table._lock:
      instances = table._instance_map([(owner.__name__, prior)]).copy()
    instance = instances['Class337.Score', 'Class337.Token']
    self.assertIs(instance.version, prior.version)
    self.assertIsNot(instance.version, getattr(owner, '.version'))
    b = TypedBuilder(cytest.raw.interp())
    with self.assertRaisesRegex(curry.StaleError,
        'dictionary selection of module Instance337.*reload'):
      b.dictionary_symbol(instance)
    # _instance_map above deliberately decoded a detached entry. Forget its
    # private test selection before checking a normal, current typed call.
    table.clear()
    self.assertEqual(curry.eval(base.score(base.Token)).one(), 8)

  def test_deferred_defaulting_keeps_concrete_instance(self):
    base, owner = self.fixture()
    prelude = curry.import_('Prelude')
    from curry.objects.terms import Term, _convert, dependencies
    interp = cytest.raw.interp()
    form = ([base.score.symbol._info, _convert(interp, base.Token)],
        [prelude.read.symbol._info, _convert(interp, '1')])
    self.assertNotIn('Instance337', [m.__name__ for m, _ in dependencies(form)])
    held = Term(interp, form)
    self.assertIsNone(held._defaulted)
    self.assertIn('Instance337', [m.__name__ for m, _ in held._dependencies])
    self.assertEqual(curry.eval(curry.term(held, type='(Int, Int)')).one(), (7, 1))
    curry.reload(owner, text=INSTANCE.replace('7', '8'))
    with self.assertRaisesRegex(curry.StaleError, 'Instance337.*reload'):
      curry.term(held, type='(Int, Int)')

  def test_failed_reload_resets_held_call(self):
    from curry.interpreter import session
    from unittest import mock
    base, owner = self.fixture()
    held = base.score(base.Token)
    with mock.patch.object(session, '_publish_replacement', side_effect=RuntimeError('injected')):
      with self.assertRaisesRegex(curry.LoadError, 'interpreter was reset'):
        curry.reload(owner, text=INSTANCE.replace('7', '8'))
    with self.assertRaisesRegex(curry.StaleError, 'reset'):
      curry.eval(held).one()

  def numeric_fixture(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile('data Number = Number Int\n', name='Number337')
    text = 'instance Num Number where\n  fromInt n = Number (n + 1)\n'
    owner = curry.compile(text, name='Numeric337', imports=[base])
    return base, owner, text

  def test_literal_conversion_records_instance(self):
    base, owner, text = self.numeric_fixture()
    held = curry.term(3, type='Number337.Number')
    self.assertEqual(curry.eval(held).one().args, (4,))
    self.assertIn('Numeric337', [m.__name__ for m, _ in held._dependencies])
    curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
    with self.assertRaisesRegex(curry.StaleError, 'Numeric337.*reload'):
      curry.eval(held).one()
    self.assertEqual(curry.eval(curry.term(3, type='Number337.Number')).one().args, (5,))

  def assert_stale_holder(self, held, owner):
    annotation = (getattr(held, '_annotation', None)
        or getattr(held, '_defaulted', None) or '([Number337.Number], Int)')
    checks = (
        ('eval', lambda: curry.eval(held).one()),
        ('solve', lambda: curry.solve(held).one()),
        ('term', lambda: curry.term(held, type=annotation)),
        ('args', lambda: held.args),
    )
    for name, check in checks:
      with self.subTest(operation=name):
        with self.assertRaisesRegex(curry.StaleError, owner + '.*reload'):
          check()

  def test_late_iterator_conversion_rejects_new_dictionary(self):
    from curry.typecheck.builder import IteratorCursor
    for consumed in (False, True):
      with self.subTest(consumed=consumed):
        base, owner, text = self.numeric_fixture()
        held = curry.term(iter([3, 4]), type='[Number337.Number]')
        cursor = IteratorCursor.of_node(held._node)
        if consumed:
          next(cursor)
        curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
        if consumed:
          with self.assertRaisesRegex(curry.StaleError, 'Numeric337.*reload'):
            next(cursor)
          self.assert_stale_holder(held, 'Numeric337')
        else:
          value = curry.eval(held).one()
          self.assertEqual([v.args for v in value], [(5,), (6,)])

  def test_evaluated_iterator_holder_is_stale(self):
    base, owner, text = self.numeric_fixture()
    held = curry.term(iter([3]), type='[Number337.Number]')
    self.assertEqual(curry.eval(held).one()[0].args, (4,))
    curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
    self.assert_stale_holder(held, 'Numeric337')

  def test_deferred_iterator_uses_materialized_record(self):
    for consumed in (False, True):
      with self.subTest(consumed=consumed):
        base, owner, text = self.numeric_fixture()
        pair = curry.compile('pair :: [Number] -> a -> ([Number], a)\n'
            'pair xs y = (xs, y)\n', name='Pair337', imports=[base])
        prelude = curry.import_('Prelude')
        held = pair.pair(iter([3]), prelude.read('1'))
        if consumed:
          resolved = curry.term(held, type='([Number337.Number], Int)')
          self.assertEqual(curry.eval(resolved).one()[0][0].args, (4,))
        curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
        if consumed:
          self.assert_stale_holder(held, 'Numeric337')
          self.assert_stale_holder(resolved, 'Numeric337')
        else:
          resolved = curry.term(held, type='([Number337.Number], Int)')
          self.assertEqual(curry.eval(resolved).one()[0][0].args, (5,))

  def test_joined_deferred_sources_keep_original_holders(self):
    base, owner, text = self.numeric_fixture()
    pair = curry.compile('pair :: [Number] -> a -> ([Number], a)\n'
        'pair xs y = (xs, y)\n', name='Pair337', imports=[base])
    prelude = curry.import_('Prelude')
    first = pair.pair(iter([3]), prelude.read('1'))
    second = pair.pair(iter([4]), prelude.read('2'))
    combined = curry.term((first, second),
        type='(([Number337.Number], Int), ([Number337.Number], Int))')
    # Only the first source materializes a dictionary. Holding both sources
    # must not add it to the independent second holder.
    resolved = curry.term(first, type='([Number337.Number], Int)')
    self.assertEqual(curry.eval(resolved).one()[0][0].args, (4,))
    children = combined.args
    curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
    for held in (first, combined, *children):
      self.assert_stale_holder(held, 'Numeric337')
    fresh = curry.term(second, type='([Number337.Number], Int)')
    self.assertEqual(curry.eval(fresh).one()[0][0].args, (6,))

  def sibling_fixture(self):
    base, owner, text = self.numeric_fixture()
    prelude = curry.import_('Prelude')
    pair = curry.compile('pair :: [Bool] -> a -> ([Bool], a)\n'
        'pair xs y = (xs, y)\n', name='BoolPair337')
    held = pair.pair(iter([True]), prelude.read('1'))
    return held, owner, text

  def test_sibling_dictionary_does_not_stale_input_holder(self):
    held, owner, text = self.sibling_fixture()
    combined = curry.term((held, 3),
        type='(([Bool], Int), Number337.Number)')
    curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
    self.assertEqual(curry.eval(curry.term(held, type='([Bool], Int)')).one(),
        ([True], 1))
    with self.assertRaisesRegex(curry.StaleError, 'Numeric337.*reload'):
      curry.eval(combined).one()
    fresh = curry.term((held, 3),
        type='(([Bool], Int), Number337.Number)')
    value = curry.eval(fresh).one()
    self.assertEqual(value[0], ([True], 1))
    self.assertEqual(value[1].args, (5,))

  def test_item_conversion_keeps_existing_source_record(self):
    held, owner, text = self.sibling_fixture()
    records = held._dictionary_records
    before = tuple(dict(record._entries) for record in records)
    combined = curry.term(iter([(held, 3)]),
        type='[(([Bool], Int), Number337.Number)]')
    value = curry.eval(combined).one()
    self.assertEqual(value[0][0], ([True], 1))
    self.assertEqual(value[0][1].args, (4,))
    self.assertEqual(tuple(dict(record._entries) for record in records), before)
    curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
    self.assert_stale_holder(combined, 'Numeric337')
    self.assertEqual(curry.eval(curry.term(held, type='([Bool], Int)')).one(),
        ([True], 1))

  def test_dropped_enclosing_term_leaves_source_record_unchanged(self):
    held, owner, text = self.sibling_fixture()
    records = held._dictionary_records
    before = tuple(dict(record._entries) for record in records)
    combined = curry.term((held, 3),
        type='(([Bool], Int), Number337.Number)')
    del combined
    self.assertEqual(held._dictionary_records, records)
    self.assertEqual(tuple(dict(record._entries) for record in records), before)

  def test_two_source_dictionary_owners_stay_independent(self):
    for changed in (0, 1):
      with self.subTest(changed=changed):
        base, owner, text = self.numeric_fixture()
        other = curry.compile('data Other = Other Int\n', name='Other337')
        other_text = 'instance Num Other where\n  fromInt n = Other (n + 10)\n'
        other_owner = curry.compile(other_text, name='OtherNumeric337', imports=[other])
        pairs = curry.compile('first :: [Number] -> a -> ([Number], a)\n'
            'first xs y = (xs, y)\n'
            'second :: [Other] -> a -> ([Other], a)\n'
            'second xs y = (xs, y)\n', name='TwoPairs337', imports=[base, other])
        prelude = curry.import_('Prelude')
        first = pairs.first(iter([3]), prelude.read('1'))
        second = pairs.second(iter([4]), prelude.read('2'))
        annotations = ('([Number337.Number], Int)', '([Other337.Other], Int)')
        combined = curry.term((first, second),
            type='(%s, %s)' % annotations)
        value = curry.eval(combined).one()
        self.assertEqual(value[0][0][0].args, (4,))
        self.assertEqual(value[1][0][0].args, (14,))
        owners = (owner, other_owner)
        texts = (text.replace('n + 1', 'n + 2'),
            other_text.replace('n + 10', 'n + 20'))
        names = ('Numeric337', 'OtherNumeric337')
        curry.reload(owners[changed], text=texts[changed])
        self.assert_stale_holder((first, second)[changed], names[changed])
        self.assert_stale_holder(combined, names[changed])
        untouched = (second, first)[changed]
        resolved = curry.term(untouched, type=annotations[1 - changed])
        self.assertEqual(curry.eval(resolved).one()[0][0].args,
            (14,) if changed == 0 else (4,))

  def test_show_preserves_source_form_boundary(self):
    base, owner, text = self.numeric_fixture()
    late = curry.term(iter([3]), type='[Number337.Number]')
    materialized = curry.term(3, type='Number337.Number')
    curry.eval(late).one()
    before = curry.show(late), curry.show(materialized)
    curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
    # These forms are printed from descriptions, without a liveness read.
    self.assertEqual((curry.show(late), curry.show(materialized)), before)
    self.assert_stale_holder(late, 'Numeric337')
    self.assert_stale_holder(materialized, 'Numeric337')

  def test_unrelated_reload_during_literal_conversion(self):
    base, owner, text = self.numeric_fixture()
    unrelated = curry.compile('value :: Int\nvalue = 1\n', name='Unrelated337')
    class ReloadingInt(int):
      def __int__(self):
        curry.reload(unrelated, text='value :: Int\nvalue = 2\n')
        return int.__int__(self)
    held = curry.term((ReloadingInt(0), 3), type='(Int, Number337.Number)')
    self.assertEqual(curry.eval(held).one()[1].args, (4,))

  def test_float_conversion_and_specialization(self):
    base, owner, text = self.numeric_fixture()
    fractional = curry.compile('instance Fractional Number where\n'
        '  fromFloat x = Number 9\n', name='Fraction337', imports=[base, owner])
    from curry.objects.terms import Term
    held = Term(cytest.raw.interp(), 1.5, annotation='Number337.Number')
    specialized = curry.term(curry.term(3), type='Number337.Number')
    self.assertEqual(curry.eval(held).one().args, (9,))
    self.assertIn('Fraction337', [m.__name__ for m, _ in held._dependencies])
    self.assertIn('Numeric337', [m.__name__ for m, _ in specialized._dependencies])
    curry.reload(fractional, text='instance Fractional Number where\n'
        '  fromFloat x = Number 10\n')
    with self.assertRaisesRegex(curry.StaleError, 'Fraction337.*reload'):
      curry.eval(held).one()

  def test_free_dictionary_and_reuse(self):
    base, owner = self.fixture()
    free = curry.free('token', type='Class337.Token')
    first = curry.term([free])
    second = curry.term((free, free))
    for held in (free, first, second):
      self.assertIn('Class337', [m.__name__ for m, _ in held._dependencies])
    curry.reload(base, text=CLASS + 'extra :: Int\nextra = 2\n')
    for held in (free, first, second):
      with self.assertRaisesRegex(curry.StaleError, 'reload'):
        curry.eval(held).one()

  @unittest.expectedFailure # #353: conversion drops hidden dictionaries.
  def test_evaluated_partial_function_keeps_dictionary_owner(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile(CLASS + 'call :: Score a => a -> Int\n'
        'call x = score x\n', name='Class337')
    owner = curry.compile(INSTANCE, name='Instance337', imports=[base])
    held = curry.term(base.call, type='Class337.Token -> Int')
    function = curry.eval(held).one()
    self.assertEqual(curry.eval(function(base.Token)).one(), 7)
    curry.reload(owner, text=INSTANCE.replace('7', '8'))
    with self.assertRaisesRegex(curry.StaleError, 'Instance337.*reload'):
      curry.eval(function(base.Token)).one()

  def test_nested_iterator_keeps_certificate(self):
    from curry.typecheck.builder import IteratorCursor
    for consumed in (False, True):
      with self.subTest(consumed=consumed):
        base, owner, text = self.numeric_fixture()
        held = curry.term(iter([iter([3, 4])]), type='[[Number337.Number]]')
        outer = IteratorCursor.of_node(held._node)
        if consumed:
          inner = IteratorCursor.of_node(next(outer))
          self.assertIs(outer.record, inner.record)
          next(inner)
        curry.reload(owner, text=text.replace('n + 1', 'n + 2'))
        if consumed:
          with self.assertRaisesRegex(curry.StaleError, 'Numeric337.*reload'):
            next(inner)
          self.assert_stale_holder(held, 'Numeric337')
        else:
          value = curry.eval(held).one()
          self.assertEqual([v.args for v in value[0]], [(5,), (6,)])

  def test_warmed_free_checks_cursor_certificate(self):
    from curry.typecheck.builder import IteratorCursor
    for consumed in (False, True):
      with self.subTest(consumed=consumed):
        curry.reset(interpret='all', jit='off')
        owner = curry.compile('data Token = Token\n'
            'force :: Token -> Token\nforce Token = Token\n', name='Tokens337')
        items = []
        held = curry.term(iter(items), type='[Tokens337.Token]')
        cursor = IteratorCursor.of_node(held._node)
        if consumed:
          old = curry.free('old', type='Tokens337.Token')
          curry.term([old])
          items.append(old)
          next(cursor)
        curry.reload(owner, text='data Token = Replacement\n'
            'force :: Token -> Token\nforce Replacement = Replacement\n')
        variable = curry.free('v', type='Tokens337.Token')
        warm = curry.term([variable])
        self.assertTrue(warm._dependencies)
        items.append(variable)
        if consumed:
          with self.assertRaisesRegex(curry.StaleError, 'Tokens337.*reload'):
            next(cursor)
          self.assert_stale_holder(held, 'Tokens337')
        else:
          prelude = curry.import_('Prelude')
          value = curry.eval(owner.force(prelude.head(held))).one()
          self.assertEqual(value.symbol.name, 'Replacement')

  def dictionary_lookup_race(self, deferred):
    base, owner = self.fixture()
    from curry.objects.terms import Term, _convert
    interp = cytest.raw.interp()
    prelude = curry.import_('Prelude')
    form = ([base.score.symbol._info, _convert(interp, base.Token)],
        [prelude.read.symbol._info, _convert(interp, '1')])
    selected, resume = threading.Event(), threading.Event()
    original = interp._symbol
    results = []
    def lookup(name, *args, **kwds):
      symbol = original(name, *args, **kwds)
      if name.startswith('Instance337.') and not selected.is_set():
        selected.set()
        if not resume.wait(60):
          raise AssertionError('dictionary lookup was not resumed')
      return symbol
    def build():
      try:
        results.append(Term(interp, form) if deferred else base.score(base.Token))
      except BaseException as error:
        results.append(error)
    with mock.patch.object(interp, '_symbol', lookup):
      worker = threading.Thread(target=build)
      worker.start()
      try:
        self.assertTrue(selected.wait(60), 'dictionary lookup was not reached')
        curry.reload(owner, text=INSTANCE.replace('7', '8'))
      finally:
        resume.set()
        worker.join(60)
      self.assertFalse(worker.is_alive(), 'dictionary worker did not finish')
    self.assertEqual(len(results), 1)
    self.assertIsInstance(results[0], curry.StaleError)
    self.assertRegex(str(results[0]), 'Instance337.*reload')

  def test_call_lookup_spanning_reload(self):
    self.dictionary_lookup_race(False)

  def test_deferred_lookup_spanning_reload(self):
    self.dictionary_lookup_race(True)

  def selected_instance_race(self, deferred, unrelated=False):
    base, owner = self.fixture()
    other = curry.compile('value :: Int\nvalue = 1\n', name='Unrelated337')
    from curry.objects.terms import Term, _convert
    from curry.typecheck.builder import TypedBuilder
    interp = cytest.raw.interp()
    prelude = curry.import_('Prelude')
    form = ([base.score.symbol._info, _convert(interp, base.Token)],
        [prelude.read.symbol._info, _convert(interp, '1')])
    selected, resume = threading.Event(), threading.Event()
    results = []
    method = 'record_predicates' if deferred else 'dict_node'
    original = getattr(TypedBuilder, method)
    def pause(builder, value):
      if deferred:
        instances = [pred.instance for app in value.apps for pred in app.preds]
      else:
        instances = [value.instance]
      if any(instance is not None and instance.modulename == 'Instance337'
          for instance in instances) and not selected.is_set():
        selected.set()
        if not resume.wait(60):
          raise AssertionError('instance selection was not resumed')
      return original(builder, value)
    def build():
      try:
        results.append(Term(interp, form) if deferred else base.score(base.Token))
      except BaseException as error:
        results.append(error)
    with mock.patch.object(TypedBuilder, method, pause):
      worker = threading.Thread(target=build)
      worker.start()
      try:
        self.assertTrue(selected.wait(60), 'instance selection was not reached')
        if unrelated:
          curry.reload(other, text='value :: Int\nvalue = 2\n')
        else:
          curry.reload(owner, text=INSTANCE.replace('7', '8'))
      finally:
        resume.set()
        worker.join(60)
      self.assertFalse(worker.is_alive(), 'instance worker did not finish')
    self.assertEqual(len(results), 1)
    if unrelated:
      self.assertIsInstance(results[0], Term)
      held = curry.term(results[0], type='(Int, Int)') if deferred else results[0]
      self.assertEqual(curry.eval(held).one(), (7, 1) if deferred else 7)
    else:
      self.assertIsInstance(results[0], curry.StaleError)
      self.assertRegex(str(results[0]), 'Instance337.*reload')

  def test_call_selection_before_lookup_reload(self):
    self.selected_instance_race(False)

  def test_deferred_selection_before_lookup_reload(self):
    self.selected_instance_race(True)

  def test_call_selection_unrelated_reload(self):
    self.selected_instance_race(False, unrelated=True)

  def test_deferred_selection_unrelated_reload(self):
    self.selected_instance_race(True, unrelated=True)

  def test_first_instance_load_is_accepted(self):
    from curry.typecheck.builder import IteratorCursor
    for consumed in (False, True):
      with self.subTest(consumed=consumed):
        curry.reset(interpret='all', jit='off')
        base = curry.compile('data Number = Number Int\n', name='Number337')
        held = curry.term(iter([3, 4]), type='[Number337.Number]')
        text = 'instance Num Number where\n  fromInt n = Number n\n'
        owner = curry.compile(text, name='Numeric337', imports=[base])
        cursor = IteratorCursor.of_node(held._node)
        if consumed:
          next(cursor)
        curry.reload(owner, text=text.replace('Number n', 'Number (n + 1)'))
        if consumed:
          with self.assertRaisesRegex(curry.StaleError, 'Numeric337.*reload'):
            next(cursor)
          self.assert_stale_holder(held, 'Numeric337')
        else:
          self.assertEqual([v.args for v in curry.eval(held).one()], [(4,), (5,)])

  def test_first_selection_is_kept_for_later_items(self):
    from curry.typecheck.builder import IteratorCursor
    for consumed in (False, True):
      with self.subTest(consumed=consumed):
        curry.reset(interpret='all', jit='off')
        base = curry.compile('data Number = Number Int\n', name='Number337')
        held = curry.term(iter([3, 4]), type='[Number337.Number]')
        text = 'instance Num Number where\n  fromInt n = Number n\n'
        owner = curry.compile(text, name='Numeric337', imports=[base])
        cursor = IteratorCursor.of_node(held._node)
        if consumed:
          next(cursor)
        fork = cursor.fork()
        self.assertIs(fork.record, cursor.record)
        curry.reload(owner, text=text.replace('Number n', 'Number (n + 1)'))
        for current in (cursor, fork):
          if consumed:
            with self.assertRaisesRegex(curry.StaleError, 'Numeric337.*reload'):
              next(current)
          else:
            node = next(current)
            # Each cursor replays its position and takes the new instance.
            from curry.objects.terms import Term
            value = held._from_node(node)
            self.assertEqual(curry.eval(value).one().args, (4,))
        if consumed:
          self.assert_stale_holder(held, 'Numeric337')

  def test_cursor_session_reset_is_rejected(self):
    base, owner, text = self.numeric_fixture()
    held = curry.term(iter([3]), type='[Number337.Number]')
    from curry.typecheck.builder import IteratorCursor
    cursor = IteratorCursor.of_node(held._node)
    curry.reset(interpret='all', jit='off')
    with self.assertRaisesRegex(curry.StaleError, 'reset'):
      next(cursor)

  def test_late_failed_reload_resets_held_call(self):
    base, owner = self.fixture()
    held = base.score(base.Token)
    with late_failure(self, owner):
      with self.assertRaisesRegex(curry.LoadError, 'interpreter was reset'):
        curry.reload(owner, text=INSTANCE.replace('7', '8'))
    with self.assertRaisesRegex(curry.StaleError, 'reset'):
      curry.eval(held).one()


from contextlib import contextmanager

@contextmanager
def late_failure(test, previous):
  from curry.interpreter import session
  from curry.backends.cxx import curryrtbindings as rt
  from curry.objects.handle import getHandle
  previous_native = getHandle(previous).backend_handle
  compile_module = session.compile
  observed = []
  class Replacement(dict):
    def __setitem__(self, key, value):
      if key == '.replacement':
        interp = cytest.raw.interp()
        native = rt.Module.getall(interp._its)[previous.__name__]
        test.assertIsNot(native, previous_native)
        test.assertTrue(getattr(previous, '.retired'))
        observed.append(True)
        raise RuntimeError('injected at publication')
      return super().__setitem__(key, value)
  class Fields(dict):
    def copy(self):
      return Replacement(self)
  class FreshView:
    def __init__(self, fresh):
      object.__setattr__(self, '_fresh', fresh)
    def __getattribute__(self, key):
      fresh = object.__getattribute__(self, '_fresh')
      return Fields(vars(fresh)) if key == '__dict__' else getattr(fresh, key)
  def compiling(*args, **kwds):
    return FreshView(compile_module(*args, **kwds))
  with mock.patch.object(session, 'compile', compiling):
    yield
  test.assertEqual(observed, [True])
