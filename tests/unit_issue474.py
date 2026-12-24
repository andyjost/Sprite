'''Issue #474: unshared records do not repeat field-type conversion work.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.interpreter import conversions
from curry.typecheck.exprtype import parse_type


class TestIssue474(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')
    self.module = curry.compile(
        'data R = R Int String [Int]\ndata Box a = Box a', name='Records474')

  def test_unshared_record_work_is_bounded(self):
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp, '[Records474.R]')
    for native in (False, True):
      for size in (40, 400):
        with self.subTest(native=native, size=size):
          rows = [cytest.raw.expr(self.module.R, i, str(i), [i, i + 1])
                  for i in range(10000, 10000 + size)]
          node = cytest.raw.expr(rows)
          counts = [0, 0]
          steps = conversions.ToPython._steps
          type_key = conversions._TypeKeys.__call__
          def counted_steps(*args):
            counts[0] += 1
            return steps(*args)
          def counted_key(*args):
            counts[1] += 1
            return type_key(*args)
          with patch.object(conversions.ToPython, '_steps', counted_steps), \
              patch.object(conversions._TypeKeys, '__call__', counted_key), \
              patch.object(conversions, '_argument_types',
                           wraps=conversions._argument_types) as fields:
            result = conversions.ToPython(interp=interp, native=native)(node, typeexpr=ty)
          self.assertEqual(len(result), size)
          for i, row in enumerate(result, 10000):
            self.assertIs(type(row), self.module.R)
            self.assertEqual(row.args, (i, str(i), [i, i + 1]))
          # One constructor, three fields and seven scalar occurrences per
          # row. Scalar types need no keys; field types are instantiated once
          # for this constructor and enclosing type, not once per row.
          self.assertLessEqual(counts[0], 11 * size + 1)
          self.assertLessEqual(counts[1], 4 * size + 1)
          self.assertEqual(fields.call_count, 1)
          print('records=%d native=%s visits=%d type_keys=%d field_types=%d'
                % (size, native, *counts, fields.call_count))

  def test_field_type_cache_keeps_instantiations_and_result_scope(self):
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp,
        '(Records474.Box String, Records474.Box [Int], Records474.Box String)')
    box = cytest.raw.expr(self.module.Box, [])
    node = cytest.raw.expr((box, box, box))
    for native in (False, True):
      converter = conversions.ToPython(interp=interp, native=native)
      with patch.object(conversions, '_argument_types',
                        wraps=conversions._argument_types) as fields:
        first = converter(node, typeexpr=ty)
        second = converter(node, typeexpr=ty)
      self.assertEqual(fields.call_count, 4)
      for a, b, c in (first, second):
        self.assertEqual((a.args, b.args, c.args), (('',), ([],), ('',)))
        self.assertIs(a, c)
      self.assertIsNot(first[0], second[0])
      self.assertIsNot(first[1].args[0], second[1].args[0])


if __name__ == '__main__':
  unittest.main()
