'''Issue #337: implicit dictionaries carry their module generations.'''
import cytest # from ./lib; must be first
import curry


CLASS = 'data Token = Token\nclass Score a where\n  score :: a -> Int\n'
INSTANCE = 'instance Score Token where\n  score _ = 7\n'


class TestImplicitOwners(cytest.TestCase):


  def numeric_fixture(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile('data Number = Number Int\n', name='Number337')
    text = 'instance Num Number where\n  fromInt n = Number (n + 1)\n'
    owner = curry.compile(text, name='Numeric337', imports=[base])
    return base, owner, text


  def test_cursor_session_reset_is_rejected(self):
    base, owner, text = self.numeric_fixture()
    held = curry.term(iter([3]), type='[Number337.Number]')
    from curry.typecheck.builder import IteratorCursor
    cursor = IteratorCursor.of_node(held._node)
    curry.reset(interpret='all', jit='off')
    with self.assertRaisesRegex(curry.StaleError, 'reset'):
      next(cursor)


  def sibling_fixture(self):
    base, owner, text = self.numeric_fixture()
    prelude = curry.import_('Prelude')
    pair = curry.compile('pair :: [Bool] -> a -> ([Bool], a)\n'
        'pair xs y = (xs, y)\n', name='BoolPair337')
    held = pair.pair(iter([True]), prelude.read('1'))
    return held, owner, text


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

  def test_dropped_enclosing_term_leaves_source_record_unchanged(self):
    held, owner, text = self.sibling_fixture()
    records = held._dictionary_records
    before = tuple(dict(record._entries) for record in records)
    combined = curry.term((held, 3),
        type='(([Bool], Int), Number337.Number)')
    del combined
    self.assertEqual(held._dictionary_records, records)
    self.assertEqual(tuple(dict(record._entries) for record in records), before)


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
          value = held._from_node(next(cursor))
          self.assertEqual(curry.eval(value).one().args, (3,))
        self.assertEqual([v.args for v in curry.eval(held).one()],
            [(4,)] if consumed else [(3,), (4,)])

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
        for current in (cursor, fork):
          node = next(current)
          value = held._from_node(node)
          self.assertEqual(curry.eval(value).one().args, (4,) if consumed else (3,))


  def fixture(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile(CLASS, name='Class337')
    owner = curry.compile(INSTANCE, name='Instance337', imports=[base])
    return base, owner

  def test_nested_dictionaries(self):
    base, owner = self.fixture()
    outer = curry.compile('instance Score a => Score [a] where\n'
        '  score xs = score (head xs)\n', name='List337', imports=[base])
    held = base.score([base.Token])
    self.assertEqual(curry.eval(held).one(), 7)
    self.assertTrue({'Class337', 'Instance337', 'List337'}.issubset(
        {m.__name__ for m, _ in held._dependencies}))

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

  def test_literal_conversion_records_instance(self):
    base, owner, text = self.numeric_fixture()
    held = curry.term(3, type='Number337.Number')
    self.assertEqual(curry.eval(held).one().args, (4,))
    self.assertIn('Numeric337', [m.__name__ for m, _ in held._dependencies])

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

  def test_free_dictionary_and_reuse(self):
    base, owner = self.fixture()
    free = curry.free('token', type='Class337.Token')
    first = curry.term([free])
    second = curry.term((free, free))
    for held in (free, first, second):
      self.assertIn('Class337', [m.__name__ for m, _ in held._dependencies])

  def test_evaluated_partial_function_keeps_dictionary_owner(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile(CLASS + 'call :: Score a => a -> Int\n'
        'call x = score x\n', name='Class337')
    owner = curry.compile(INSTANCE, name='Instance337', imports=[base])
    held = curry.term(base.call, type='Class337.Token -> Int')
    function = curry.eval(held).one()
    self.assertEqual(curry.eval(function(base.Token)).one(), 7)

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
        resolved = curry.term(held, type='([Number337.Number], Int)')
        self.assertEqual(curry.eval(resolved).one()[0][0].args, (4,))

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
          first = held._from_node(next(inner))
          self.assertEqual(curry.eval(first).one().args, (4,))
          later = held._from_node(next(inner))
          self.assertEqual(curry.eval(later).one().args, (5,))
        else:
          value = curry.eval(held).one()
          self.assertEqual([v.args for v in value[0]], [(4,), (5,)])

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

  def test_two_source_dictionary_owners_stay_independent(self):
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
