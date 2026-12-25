'''Construction walks over text forms with forward-only variable views.'''
import cytest # from ./lib; must be first
import unittest
import curry
from curry.interpreter.conversions import _FreeVars
from curry.objects import terms


class TestFixRev(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')

  def test_opaque_reference(self):
    ref = curry.eval(curry.import_('Data.IORef').newIORef(1)).one()
    self.assertEqual(curry.show(ref), '<IORef>')
    self.assertIn('IORef Int', str(curry.typeof(ref)))
    self.assertEqual(ref, ref)
    self.assertIsInstance(hash(ref), int)

  def test_variable_order_and_work(self):
    class Counted(_FreeVars):
      reads = 0
      def __getitem__(self, name):
        self.reads += 1
        return super().__getitem__(name)

    form = curry.parse('True')
    for size in (16, 32):
      variables = {name: curry.free(name) for name in ('x%d' % i for i in range(size))}
      counted = Counted([variables])
      for mapping in (variables, counted):
        terms._write_term(form, '_free_vars', mapping)
        walked = [v for v in terms.walk_forms(form, construction=True)
                  if isinstance(v, curry.Var)]
        self.assertEqual(walked, list(variables.values()))
      self.assertEqual(counted.reads, size)


if __name__ == '__main__':
  unittest.main()
