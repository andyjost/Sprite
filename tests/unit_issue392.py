'''Issue #392: constructor classes remain usable as keys after reset.'''
import cytest # from ./lib; must be first
import curry
from unittest.mock import patch


class TestKeptConstructorClass(cytest.TestCase):
  def test_class_creation_allocates_no_nodes(self):
    from curry.backends.cxx import curryrtbindings as curryrt
    from curry.objects import classes
    build = classes.build_classes
    counts = []

    def counted(interp, module):
      before = curryrt.gc_node_count()
      build(interp, module)
      counts.append((module.__name__, before, curryrt.gc_node_count()))

    with patch.object(classes, 'build_classes', counted):
      module = curry.compile('data Shapes = Z | C Int | D Int Int\n',
                             name='AllocationGap')
    self.assertTrue(counts)
    for name, before, after in counts:
      self.assertEqual(before, after, name)
    # Zero, one and two arguments use the same key as their raw terms.
    constructors = list(getattr(module, '.info')._classes.values())
    terms = [curry.term(cls) for cls in constructors]
    hashes = [hash(cls) for cls in constructors]
    for cls, term in zip(constructors, terms):
      self.assertEqual(cls, term)
      self.assertEqual(term, cls)
      self.assertEqual(hash(cls), hash(term))
    curry.reset()
    for cls, term, old_hash in zip(constructors, terms, hashes):
      self.assertEqual(cls, term)
      self.assertEqual(term, cls)
      self.assertEqual(hash(cls), old_hash)
      self.assertEqual(hash(cls), hash(term))

  def test_class_attribute_reads_use_type(self):
    constructor = curry.compile('data Box = Box Int\n', name='LookupGap').Box
    # Ordinary attribute reads must stay on Python's native type lookup;
    # an interception of every read measurably slows Python construction.
    self.assertIs(type(constructor).__getattribute__, type.__getattribute__)

  def test_hash_and_containers(self):
    constructor = curry.compile('data Box = Box Int\n', name='HashGap').Box
    old_hash = hash(constructor)
    members = {constructor}
    index = {constructor: 'held'}
    curry.reset()
    self.assertEqual(hash(constructor), old_hash)
    self.assertIn(constructor, members)
    self.assertEqual(index.pop(constructor), 'held')
    members.remove(constructor)
    self.assertFalse(members)
    self.assertFalse(index)

  def test_comparison(self):
    self.addCleanup(curry.reset, **dict(curry.flags))
    # The one-object rule forbids recompiling this name across the reset.
    curry.reset(interpret='all', jit='off')
    source = 'data Box = Box Int\n'
    constructor = curry.compile(source, name='EqualityGap').Box
    term = curry.term(constructor)
    self.assertEqual(constructor, term)
    self.assertEqual(hash(constructor), hash(term))
    curry.reset()
    self.assertEqual(constructor, constructor)
    self.assertEqual(constructor, term)
    self.assertEqual(term, constructor)
    self.assertNotEqual(constructor, object())
    fresh = curry.compile(source, name='EqualityGap').Box
    self.assertNotEqual(constructor, fresh)
    self.assertNotEqual(fresh, constructor)
    self.assertNotEqual(constructor, curry.term(fresh))
    self.assertEqual(hash(constructor), hash(term))
    with self.assertRaises(curry.StaleError):
      curry.term(constructor)

  def test_first_hash_after_reset(self):
    constructor = curry.compile('data Box = Box Int\n', name='UnhashedGap').Box
    term = curry.term(constructor)
    curry.reset()
    self.assertEqual(hash(constructor), hash(term))

  def test_record_fields_cannot_replace_class_metadata(self):
    for field in ('_comparison_key', 'symbol', 'datatype', '__module__', '__match_args__'):
      with self.subTest(field=field):
        curry.reset()
        # The front end rejects leading underscores; exercise the interface
        # reader's accepted labels directly for the old private key name.
        label = 'payload' if field.startswith('_') else field
        with patch('curry.objects.classes._record_fields', return_value={'Box': (field,)}):
          module = curry.compile('data Box = Box { %s :: Int }\n' % label,
                                 name='RecordKeyGap_' + field)
        constructor = module.Box
        self.assertIs(constructor.symbol, curry.info(module).symbols['Box'])
        self.assertIs(constructor.datatype, curry.info(module).types['Box'])
        self.assertEqual(constructor.__module__, module.__name__)
        self.assertEqual(constructor.__match_args__, (field,))
        term = curry.term(constructor)
        self.assertEqual(constructor, term)
        self.assertEqual(term, constructor)
        self.assertEqual(hash(constructor), hash(term))
        self.assertEqual(len({constructor, term}), 1)
        self.assertEqual(len({term, constructor}), 1)
        value = constructor(7)
        self.assertEqual(getattr(value, field), 7)
        old_hash = hash(constructor)
        curry.reset()
        self.assertEqual(constructor, term)
        self.assertEqual(term, constructor)
        self.assertEqual(hash(constructor), old_hash)
        self.assertEqual(hash(constructor), hash(term))
        self.assertEqual(len({constructor, term}), 1)
        self.assertEqual(len({term, constructor}), 1)
