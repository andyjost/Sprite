'''Constructor pickle reductions resolve Curry names in the current session.'''
import cytest # from ./lib; must be first
import copy
import os
import pickle
import statistics
import time
import tempfile
import unittest
from unittest.mock import patch
import curry
from curry.objects.terms import _restore_constructor


class TestPickle(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')
    self.p = curry.import_('Prelude')

  def test_values_and_sharing(self):
    shared = [91827, 91828]
    char = curry.Char('x')
    value = curry.eval(self.p.Just((shared, shared, char, char, 'text', 1.5))).one()
    for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
      result = pickle.loads(pickle.dumps(value, protocol=protocol))
      self.assertIsInstance(result, self.p.Just)
      a, b, c, d, text, number = result.args[0]
      self.assertIs(a, b)
      self.assertEqual(c, d)
      self.assertIsNot(c, d)
      self.assertIsInstance(c, curry.Char)
      self.assertEqual((text, number), ('text', 1.5))
    child = self.p.Just(91827)
    pair = curry.eval(self.p.Just((child, child))).one()
    first, second = pickle.loads(pickle.dumps(pair)).args[0]
    self.assertIs(first, second)

  def test_aliases_across_constructor_reductions(self):
    shared = [91827]
    value = curry.eval(self.p.Just((self.p.Just(shared), shared))).one()
    # Explicitly share a converted list across distinct constructor records.
    inner = value.args[0][0]
    graph = (inner, inner.args[0])
    first, second = pickle.loads(pickle.dumps(graph))
    self.assertIs(first.args[0], second)

  def test_copy(self):
    from curry.objects.terms import ConstructorClass
    value = self.p.Just([91827])
    shallow = copy.copy(value)
    self.assertIsNot(shallow, value)
    self.assertIs(shallow.args[0], value.args[0])
    deep = copy.deepcopy(value)
    self.assertIsNot(deep.args[0], value.args[0])
    self.assertEqual(deep.args, value.args)
    for size in (20, 40):
      value = self.p.Just(list(range(size)))
      with patch.object(ConstructorClass, '__reduce_ex__', autospec=True,
                        side_effect=ConstructorClass.__reduce_ex__) as reductions:
        shallow = copy.copy(value)
      self.assertEqual(reductions.call_count, 0)
      self.assertIs(shallow._node, value._node)
      self.assertIs(shallow.args[0], value.args[0])
      print('shallow copy size=%d reductions=%d' % (size, reductions.call_count))

  def test_flat_100000_nodes(self):
    value = self.p.Just(list(range(100000)))
    dumps, loads = [], []
    for _ in range(7):
      start = time.perf_counter()
      payload = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
      dumps.append(time.perf_counter() - start)
      start = time.perf_counter()
      result = pickle.loads(payload)
      loads.append(time.perf_counter() - start)
    self.assertEqual(result.args[0], list(range(100000)))
    print('Just n=100000 runs=7 pickle_bytes=%d dump_ms=%.3f load_ms=%.3f'
          % (len(payload), 1000 * statistics.median(dumps),
             1000 * statistics.median(loads)))

  def test_pickle_work_counts(self):
    from curry.objects.terms import ConstructorClass
    original = ConstructorClass.__reduce_ex__
    for size in (40, 80):
      children = [self.p.Just(i) for i in range(size)]
      value = self.p.Just(children + children)
      visits = []
      def reduce(value, protocol):
        visits.append(1)
        return original(value, protocol)
      with patch.object(ConstructorClass, '__reduce_ex__', reduce):
        payload = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
      self.assertEqual(len(visits), size + 1)
      result = pickle.loads(payload)
      self.assertTrue(all(result.args[0][i] is result.args[0][i + size]
                          for i in range(size)))
      print('pickle constructors=%d reductions=%d bytes=%d'
            % (size + 1, len(visits), len(payload)))

  def test_deep_pickle_limit_is_reported(self):
    M = curry.compile('data Chain = End | Link Chain', name='PickleChain')
    value = M.End
    for _ in range(100000):
      value = M.Link(value)
    # The C pickler's depth guard varies between Python releases. The task
    # permits its own limit, but not a Sprite traversal limit on flat values.
    try:
      payload = pickle.dumps(value)
    except RecursionError:
      print('pickle constructor depth=100000: Python RecursionError')
    else:
      result = pickle.loads(payload)
      for _ in range(100000):
        result, = result.args
      self.assertIsInstance(result, type(M.End))
      print('pickle constructor depth=100000: round trip passed')

  def test_nonvalues_name_the_kind(self):
    cases = ((self.p.id(1), 'application'), (self.p.id, 'function'),
             (self.p.const(1), 'partial application'),
             (curry.free('x'), 'free variable'), (curry.ref('x'), 'reference'),
             (curry.choice(1, 2), 'choice'))
    for value, kind in cases:
      with self.subTest(kind=kind):
        with self.assertRaisesRegex(pickle.PicklingError, kind):
          pickle.dumps(value)
    with self.assertRaisesRegex(pickle.PicklingError, 'function'):
      pickle.dumps(curry.eval(self.p.Just(self.p.id)).one())

  def test_nonvalue_reduction_checks_only_root(self):
    from curry.typecheck import builder
    for size in (20, 40):
      value = self.p.id(list(range(size)))
      with patch.object(builder, '_follow', wraps=builder._follow) as follows:
        with self.assertRaisesRegex(pickle.PicklingError, 'application'):
          pickle.dumps(value)
      self.assertEqual(follows.call_count, 1)
      print('pickle refused input_size=%d root_checks=%d' % (size, follows.call_count))

  def test_missing_constructor_and_arity(self):
    with self.assertRaisesRegex(pickle.UnpicklingError, 'does not exist'):
      _restore_constructor('Prelude', 'NoSuchConstructor', ())
    with self.assertRaisesRegex(pickle.UnpicklingError, 'arity 1'):
      _restore_constructor('Prelude', 'Just', ())

  def test_reset_uses_current_session(self):
    value = self.p.Just([91827])
    payload = pickle.dumps(value)
    old_class = type(value)
    curry.reset(interpret='all', jit='off')
    result = pickle.loads(payload)
    self.assertIs(type(result), curry.import_('Prelude').Just)
    self.assertIsNot(type(result), old_class)
    self.assertEqual(curry.eval(result).one().args, ([91827],))

  def test_text_module_must_be_available_on_load(self):
    M = curry.compile('data Value = Value Int', name='PickleTextOnly')
    payload = pickle.dumps(M.Value(91827))
    self.assertEqual(pickle.loads(payload).args, (91827,))
    curry.reset(interpret='all', jit='off')
    with self.assertRaisesRegex(pickle.UnpicklingError, 'PickleTextOnly.*text-only'):
      pickle.loads(payload)

  def test_load_imports_file_through_current_path(self):
    with tempfile.TemporaryDirectory() as directory:
      with open(os.path.join(directory, 'PickleFile.curry'), 'w') as stream:
        stream.write('module PickleFile where\ndata Value = Value Int\n')
      curry.path.insert(0, directory)
      module = curry.import_('PickleFile')
      payload = pickle.dumps(module.Value(91827))
      curry.reset(interpret='all', jit='off')
      if directory not in curry.path:
        curry.path.insert(0, directory)
      result = pickle.loads(payload)
      self.assertEqual(result.args, (91827,))
      self.assertIs(type(result), curry.import_('PickleFile').Value)


  def test_review_curry_graph_and_load_work(self):
    from curry.objects.terms import _ScalarValues
    original = _ScalarValues.of
    for size in (20, 40):
      shared = list(range(size))
      value = curry.eval(self.p.map(self.p.Just, [shared] * size)).one()
      payload = pickle.dumps(value)
      visits = [0]
      def counted(value):
        if isinstance(value, list):
          visits[0] += len(value)
        return original(value)
      from curry.objects.terms import _RestoreFields
      from curry.interpreter import conversions
      with patch.object(conversions, '_argument_types', wraps=conversions._argument_types) as schemas, \
          patch.object(_ScalarValues, 'of', staticmethod(counted)), \
          patch.object(_RestoreFields, '_node', autospec=True,
                       side_effect=_RestoreFields._node) as nodes:
        restored = pickle.loads(payload)
      self.assertEqual(nodes.call_count, size + 1)
      self.assertLessEqual(schemas.call_count, 1)
      result = curry.eval(restored).one()
      print('pickle size=%d scalar_slots=%d field_nodes=%d'
            % (size, visits[0], nodes.call_count))
      self.assertIs(restored[0].args[0], restored[-1].args[0])
      self.assertIs(result[0].args[0], result[-1].args[0])
      self.assertLessEqual(visits[0], 4 * size)

  def test_restore_graph_lifetime_and_mutation(self):
    import gc
    import weakref
    value = curry.eval(self.p.map(self.p.Just, [[1, 2]] * 2)).one()
    payload = pickle.dumps(value)
    first = pickle.loads(payload)
    second = pickle.loads(payload)
    self.assertIsNot(first[0].args[0], second[0].args[0])
    record = weakref.ref(first[0]._pickle_fields[0])
    del first
    gc.collect()
    self.assertIsNone(record())
    second[0].args[0].append(3)
    third = pickle.loads(pickle.dumps(second))
    self.assertEqual(curry.eval(third).one()[0].args[0], [1, 2, 3])
    self.assertIs(third[0].args[0], third[1].args[0])
    second[0].args[0].append('wrong type')
    with self.assertRaisesRegex(pickle.UnpicklingError, 'saved type'):
      pickle.loads(pickle.dumps(second))

  def test_mutated_field_cycle_is_rejected(self):
    value = self.p.Just([1])
    value.args[0].append(value.args[0])
    with self.assertRaisesRegex(pickle.UnpicklingError, 'cyclic Python container'):
      pickle.loads(pickle.dumps(value))

  def test_pickle_type_graph_work(self):
    from curry.objects import terms
    from curry.toolchain.flat2icurry import flatcurry as fc
    for size in (20, 40):
      ty = fc.TCons(('Prelude', 'Int'), [])
      for _ in range(size):
        ty = fc.TCons(('Prelude', '(,)'), [ty, ty])
      with patch.object(terms, 'id', wraps=id, create=True) as visits:
        state = terms._pickle_type(ty)
      self.assertEqual(len(state[1]), size + 1)
      self.assertLessEqual(visits.call_count, 8 * size + 10)
      restored = terms._unpickle_type(state)
      for _ in range(size):
        self.assertIs(restored.args[0], restored.args[1])
        restored = restored.args[0]
      print('pickle type depth=%d records=%d visits=%d'
            % (size, len(state[1]), visits.call_count))

  def test_pickle_load_does_not_evaluate(self):
    value = self.p.Just([1, 2])
    payload = pickle.dumps(value)
    with patch.object(curry._interpreter_, '_eval', side_effect=AssertionError('eval')):
      result = pickle.loads(payload)
    self.assertEqual(result.args, ([1, 2],))

  def test_fixed_nested_field_load_work(self):
    from curry.objects.terms import _RestoreFields
    from curry.interpreter import conversions
    for size in (20, 40):
      value, typename = True, 'Bool'
      for _ in range(size):
        value, typename = [value], '[' + typename + ']'
      module = curry.compile('data Box = Box ' + typename +
                             '\nwrap x = Box x', name='PickleNested%d' % size)
      values = curry.eval(self.p.map(module.wrap, [value] * size)).one()
      payload = pickle.dumps(values)
      with patch.object(conversions, '_argument_types', wraps=conversions._argument_types) as schemas, \
          patch.object(_RestoreFields, '_node', autospec=True,
                       side_effect=_RestoreFields._node) as nodes:
        restored = pickle.loads(payload)
      self.assertIs(restored[0].args[0], restored[-1].args[0])
      self.assertLessEqual(schemas.call_count, 1)
      self.assertEqual(nodes.call_count, size + 1)
      print('fixed pickle depth=%d schemas=%d fields=%d'
            % (size, schemas.call_count, nodes.call_count))

  def test_alternating_fixed_field_type_work(self):
    from curry.objects.terms import _pickle_type
    from curry.interpreter import conversions
    from curry.toolchain.flat2icurry import flatcurry as fc
    import gc
    import weakref
    counts = []
    for size in (20, 40):
      name = 'PickleAlternating%d' % size
      typename = '[' * size + 'Bool' + ']' * size
      curry.compile('data Box = A ' + typename + ' | B ' + typename, name=name)
      state = _pickle_type(fc.TCons((name, 'Box'), []))
      shared = []
      class Reduction:
        def __init__(self, constructor):
          self.constructor = constructor
        def __reduce__(self):
          return _restore_constructor, (name, self.constructor, (shared,), state)
      payload = pickle.dumps([Reduction('A' if i % 2 else 'B')
                              for i in range(size)])
      with patch.object(conversions, 'id', wraps=id, create=True) as visits:
        restored = pickle.loads(payload)
      counts.append(visits.call_count)
      print('alternating pickle size=%d type_visits=%d bytes=%d'
            % (size, visits.call_count, len(payload)))
      self.assertIs(restored[0].args[0], restored[-1].args[0])
      self.assertIs(restored[0]._pickle_fields[0].node,
                    restored[-1]._pickle_fields[0].node)
      record = weakref.ref(restored[0]._pickle_fields[0])
      del restored
      gc.collect()
      self.assertIsNone(record())
    self.assertLessEqual(counts[1], 3 * counts[0])
    self.assertLessEqual(counts[1], 30 * 40)

  def test_shared_fields_share_type_schema_work(self):
    from curry.interpreter import conversions
    import gc
    counts, storage = [], []
    for size in (20, 40):
      schema = '[' * (size + 1) + 'Bool' + ']' * (size + 1)
      a = curry.eval(self.p.Just(curry.term([], type=schema))).one()
      b = curry.eval(self.p.Right(curry.term([], type=schema))).one()
      a.args[0].extend([] for _ in range(size))
      b.args[0].extend(a.args[0])
      payload = pickle.dumps((a, b))
      # Wrap the operation itself: comprehensions have separate frames on
      # Python 3.11, so filtering a profile by the caller misses their work.
      with patch.object(conversions, 'id', wraps=id, create=True) as visits:
        restored = pickle.loads(payload)
      counts.append(visits.call_count)
      print('shared fields size=%d type_visits=%d bytes=%d'
            % (size, visits.call_count, len(payload)))
      left, right = restored
      self.assertIsNot(left.args[0], right.args[0])
      for i in range(size):
        self.assertIs(left.args[0][i], right.args[0][i])
        self.assertIs(left._pickle_fields[0].children[i].node,
                      right._pickle_fields[0].children[i].node)
      self.assertEqual(len({id(item) for item in left.args[0]}), size)
      memos = {id(record.type_keys): record.type_keys
               for parent in restored
               for record in (parent._pickle_fields[0],
                              *parent._pickle_fields[0].children)
               if record.type_keys is not None}
      retained = sum(len(memo.seen) for memo in memos.values())
      structures = next(iter(memos.values())).structures
      storage.append((size, len(memos), retained, len(structures)))
      print('shared fields size=%d retained_type_nodes=%d structures=%d'
            % (size, retained, len(structures)))
      del restored, left, right, memos
      gc.collect()
      storage[-1] += (len(structures),)
    self.assertGreater(counts[0], 0)
    self.assertLessEqual(counts[1], 3 * counts[0])
    self.assertLessEqual(counts[1], 40 * 40)
    for size, memos, retained, structures, released in storage:
      self.assertEqual(memos, 2)
      self.assertLessEqual(retained, 20 * size)
      self.assertLessEqual(structures, 10 * size)
      self.assertEqual(released, 0)

  def test_shared_fields_incompatible_schemas(self):
    a = curry.eval(self.p.Just(curry.term([], type='[[Bool]]'))).one()
    b = curry.eval(self.p.Right(curry.term([], type='[[Int]]'))).one()
    shared = []
    a.args[0].append(shared)
    b.args[0].append(shared)
    with self.assertRaisesRegex(pickle.UnpicklingError,
                                'shared Curry pickle field has incompatible types'):
      pickle.loads(pickle.dumps((a, b)))

  def test_shared_schema_keys_release_at_depth_100000(self):
    from curry.interpreter.conversions import _TypeKeys
    from curry.objects.terms import _PickleTypeStructures
    from curry.toolchain.flat2icurry import flatcurry as fc
    import gc
    structures = _PickleTypeStructures()
    keys = [_TypeKeys(), _TypeKeys()]
    roots = []
    for memo in keys:
      memo.structures = structures
      ty = fc.TCons(('Prelude', 'Bool'), [])
      for _ in range(100000):
        ty = fc.TCons(('Prelude', '[]'), [ty])
      roots.append(memo(ty))
    self.assertIs(roots[0], roots[1])
    del roots, keys, memo
    gc.collect()
    self.assertEqual(len(structures), 0)

  def test_saved_type_and_version(self):
    from curry.objects.terms import _unpickle_type
    with self.assertRaisesRegex(pickle.UnpicklingError, 'version'):
      _unpickle_type((99, (), 0))
    with self.assertRaisesRegex(pickle.UnpicklingError, 'no saved type'):
      _restore_constructor('Prelude', 'Just', (1,))
    value = curry.eval(curry.term(self.p.Just([]), type='Maybe [Int]')).one()
    restored = pickle.loads(pickle.dumps(value))
    self.assertEqual(curry.typeof(restored), curry.typeof(value))
    self.assertEqual(curry.eval(restored).one().args, ([],))


if __name__ == '__main__':
  unittest.main()
