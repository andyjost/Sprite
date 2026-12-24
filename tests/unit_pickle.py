'''Constructor pickle reductions resolve Curry names in the current session.'''
import cytest # from ./lib; must be first
import copy
import os
import pickle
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
      self.assertIs(c, d)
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
    value = self.p.Just([91827])
    shallow = copy.copy(value)
    self.assertIsNot(shallow, value)
    self.assertIs(shallow.args[0], value.args[0])
    deep = copy.deepcopy(value)
    self.assertIsNot(deep.args[0], value.args[0])
    self.assertEqual(deep.args, value.args)

  def test_flat_100000_nodes(self):
    value = self.p.Just(list(range(100000)))
    result = pickle.loads(pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL))
    self.assertEqual(result.args[0], list(range(100000)))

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


if __name__ == '__main__':
  unittest.main()
