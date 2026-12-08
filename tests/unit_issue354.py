'''Issue #354: a symbol record belongs to the session of its module.'''
import cytest # from ./lib; must be first
import curry
from unittest import mock


class TestStaleSymbolRecords(cytest.TestCase):
  def test_stale_bindings_repr(self):
    curry.reset(interpret='all', jit='off')
    module = curry.compile('f :: Int\nf = 1\n', name='Bindings354')
    bindings = curry.Bindings([('x', curry.info(module).symbols['f'])])
    answer = curry.Answer(0, bindings)
    self.assertEqual(repr(bindings), '{x=f}')
    curry.reset(interpret='all', jit='off')
    for value in (bindings, answer):
      with self.subTest(kind=type(value).__name__):
        self.assertIn('stale', repr(value))

  def test_stale_constructor_class_repr(self):
    curry.reset(interpret='all', jit='off')
    module = curry.compile('data Box = Box Int\n', name='Constructor354')
    constructor = module.Box
    self.assertIn('Box', repr(constructor))
    curry.reset(interpret='all', jit='off')
    self.assertIn('stale', repr(constructor))

  def test_all_reads_after_reset(self):
    curry.reset(interpret='all', jit='off')
    module = curry.compile('f :: Int\nf = 1\n'
        'data Record = Record { field :: Int }\n', name='Stale354')
    symbols = curry.info(module).symbols
    kept = symbols['f']
    record = symbols['Record']
    alias = curry.info(module).symbols['f']
    terms = [module.f, module.Record(1), curry.eval(module.Record(1)).one(),
             curry.eval(module.Record).one(), curry.eval(module.f)]
    self.assertEqual((kept.name, kept.signature, kept.arity), ('f', 'Int', 0))
    self.assertEqual(curry.eval(curry.term(kept)).one(), 1)
    self.assertEqual(record.fields, ('field',))
    self.assertEqual(curry.show(kept), 'f')
    self.assertEqual(str(kept), 'f')
    self.assertIn('Stale354.f :: Int', repr(kept))
    old_hash = hash(kept)
    index = {kept: 'held'}
    curry.reset(interpret='all', jit='off')
    for symbol in (kept, record):
      for field in ('name', 'fullname', 'module', 'kind', 'arity', 'signature',
                    'public', 'fixity', 'fields', 'info'):
        with self.subTest(symbol=symbol._info.name, field=field):
          with self.assertRaisesRegex(curry.StaleError,
              'module Stale354 was held before curry.reset.*build it again from Stale354'):
            getattr(symbol, field)
      for read in (curry.show, curry.term, str):
        with self.subTest(read=read):
          with self.assertRaises(curry.StaleError):
            read(symbol)
      self.assertIn('Symbol', repr(symbol))
    self.assertEqual(hash(kept), old_hash)
    self.assertEqual(index[alias], 'held')
    for term in terms:
      self.assertIsInstance(repr(term), str)
    self.assertEqual(kept, alias)
    self.assertNotEqual(kept, record)
    self.assertNotEqual(kept, object())
    fresh = curry.compile('f :: Bool\nf = True\n', name='Stale354')
    self.assertEqual(curry.info(fresh).symbols['f'].signature, 'Bool')
    with self.assertRaises(curry.StaleError):
      kept.signature

  def test_read_spanning_reset(self):
    for fail in (False, True):
      curry.reset(interpret='all', jit='off')
      module = curry.compile('f :: Int\nf = 1\n', name='Spanning354')
      kept = curry.info(module).symbols['f']
      def read():
        curry.reset(interpret='all', jit='off')
        if fail:
          raise ValueError('read failed after reset')
        return 'Int'
      with mock.patch.object(kept._info, '_get_signature', side_effect=read):
        with self.assertRaisesRegex(curry.StaleError, 'reset'):
          kept.signature
