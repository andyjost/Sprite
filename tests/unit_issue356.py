'''Issue #356: unqualified type resolution reuses work across conversions.'''
import cytest # from ./lib; must be first
import curry, unittest
from unittest import mock
from curry.typecheck import exprtype
from curry.objects.handle import getHandle
from curry.utility.locking import native_metadata


class TestIssue356(cytest.TestCase):
  def interrupted_removal(self, retire):
    curry.reset(interpret='all', jit='off')
    interp = cytest.raw.interp()
    curry.compile('data Token = Token\n', name='First356')
    second = curry.compile('data Token = Other\n', name='Second356')
    with self.assertRaisesRegex(curry.CurryTypeError, 'qualify it'):
      exprtype.parse_type(interp, 'Token')

    class InterruptedRegistry(dict):
      def __delitem__(self, key):
        super().__delitem__(key)
        raise RuntimeError('interrupted removal')

      def pop(self, key, default=None):
        super().pop(key, default)
        raise RuntimeError('interrupted removal')

    interp._modules = InterruptedRegistry(interp._modules)
    try:
      with self.assertRaisesRegex(RuntimeError, 'interrupted removal'):
        retire(interp, second)
      self.assertNotIn('Second356', interp.modules)
      self.assertEqual(exprtype.parse_type(interp, 'Token')[0].name,
          ('First356', 'Token'))
    finally:
      interp._modules = dict(interp._modules)

  def test_interrupted_unlink_invalidates_resolution(self):
    self.interrupted_removal(
        lambda interp, module: native_metadata(getHandle(module).unlink)(interp))

  def test_interrupted_expression_retirement_invalidates_resolution(self):
    from curry.interpreter.compile import _retain_expression
    self.interrupted_removal(
        lambda interp, module: _retain_expression(interp, module, interp.path))

  def test_conversion_work_does_not_visit_unrelated_modules(self):
    curry.reset(interpret='all', jit='off')
    counts = []
    for target in (0, 30):
      for n in range(target):
        curry.compile('value :: Int\nvalue = %d\n' % n, name='Filler356_%d' % n)
      curry.term(iter([1, 2, 3]), type='[Int]')
      with mock.patch.object(exprtype._Env, 'entry', autospec=True,
          side_effect=exprtype._Env.entry) as entry:
        curry.term(iter([1, 2, 3]), type='[Int]')
        counts.append(entry.call_count)
    self.assertEqual(counts[0], counts[1], counts)

  def test_later_import_makes_cached_name_ambiguous(self):
    curry.reset(interpret='all', jit='off')
    curry.compile('data Token = Token\n', name='First356')
    interp = cytest.raw.interp()
    self.assertEqual(exprtype.parse_type(interp, 'Token')[0].name, ('First356', 'Token'))
    curry.compile('data Token = Other\n', name='Second356')
    with self.assertRaisesRegex(curry.CurryTypeError,
        'the name is declared in First356 and Second356; qualify it'):
      exprtype.parse_type(interp, 'Token')
    self.assertEqual(exprtype.parse_type(interp, 'First356.Token')[0].name,
        ('First356', 'Token'))

  def test_unlink_reload_reset_and_synonyms(self):
    curry.reset(interpret='all', jit='off')
    interp = cytest.raw.interp()
    first = curry.compile('type Alias = Int\n', name='Alias356')
    self.assertEqual(exprtype.parse_type(interp, 'Alias')[0].name, ('Prelude', 'Int'))
    native_metadata(getHandle(first).unlink)(interp)
    with self.assertRaisesRegex(curry.CurryTypeError, 'Alias'):
      exprtype.parse_type(interp, 'Alias')
    curry.compile('type Alias = Bool\n', name='Alias356')
    self.assertEqual(exprtype.parse_type(interp, 'Alias')[0].name, ('Prelude', 'Bool'))
    curry.reset(interpret='all', jit='off')
    with self.assertRaisesRegex(curry.CurryTypeError, 'Alias'):
      exprtype.parse_type(interp, 'Alias')
    curry.compile('type Alias = Char\n', name='Alias356')
    self.assertEqual(exprtype.parse_type(interp, 'Alias')[0].name, ('Prelude', 'Char'))

  def test_private_view_does_not_reuse_or_publish_shared_resolution(self):
    curry.reset(interpret='all', jit='off')
    interp = cytest.raw.interp()
    curry.compile('data Token = Token\n', name='First356')
    second = curry.compile('data Token = Other\n', name='Second356')
    native_metadata(getHandle(second).unlink)(interp)
    exprtype.parse_type(interp, 'Token')
    with interp._private_modules():
      interp.modules['Second356'] = second
      with self.assertRaisesRegex(curry.CurryTypeError, 'qualify it'):
        exprtype.parse_type(interp, 'Token')
      self.assertEqual(exprtype.parse_type(interp, 'Token', module='Second356')[0].name,
          ('Second356', 'Token'))
    self.assertEqual(exprtype.parse_type(interp, 'Token')[0].name, ('First356', 'Token'))


if __name__ == '__main__':
  unittest.main()
