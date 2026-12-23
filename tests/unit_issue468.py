'''Issue #468: shared ordinary values keep bounded native conversion work.'''
import cytest # from ./lib; must be first
import unittest
from unittest.mock import patch
import curry
from curry.interpreter.conversions import ToPython
from curry.toolchain.flat2icurry import flatcurry as fc
from curry.typecheck.exprtype import parse_type


class TestIssue468(cytest.TestCase):
  def rows(self, size):
    text = cytest.raw.expr('a shared string longer than one character')
    ints = cytest.raw.expr([91827, 91828, 91829])
    return cytest.raw.expr([(i, text, ints) for i in range(size)])

  def test_shared_rows_stay_native(self):
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp, '[(Int, String, [Int])]')
    for size in (40, 400):
      node = self.rows(size)
      converter = ToPython(interp=interp)
      with patch.object(converter, '_python', wraps=converter._python) as fallback:
        result = converter(node, typeexpr=ty)
      self.assertEqual(len(result), size)
      self.assertEqual(fallback.call_count, 0)
      text, ints = result[0][1:]
      for i, row in enumerate(result):
        self.assertEqual(row, (i, text, ints))
        self.assertIs(row[1], text)
      # #464 shares immutable values, but list mutations must remain local.
      self.assertEqual(len({id(row[2]) for row in result}), size)
      ints.append(0)
      self.assertEqual(result[-1][2], [91827, 91828, 91829])
      again = converter(node, typeexpr=ty)
      self.assertIsNot(again[0][1], text)
      self.assertEqual(again[0][2], [91827, 91828, 91829])

  def test_python_fallback_does_not_print_types_for_memo_keys(self):
    interp = cytest.raw.interp()
    ty, _ = parse_type(interp, '[(Int, String, [Int])]')
    node = self.rows(400)
    converter = ToPython(interp=interp, native=False)
    with patch.object(fc, 'show', wraps=fc.show) as printer:
      result = converter(node, typeexpr=ty)
    self.assertEqual(len(result), 400)
    self.assertEqual(printer.call_count, 0)
    self.assertIs(result[0][1], result[-1][1])
    self.assertIsNot(result[0][2], result[-1][2])

  def test_shared_scalar_tuple_stays_native(self):
    pair = cytest.raw.expr((91827, 91828))
    node = cytest.raw.expr([pair] * 400)
    converter = ToPython(interp=cytest.raw.interp())
    with patch.object(converter, '_python', wraps=converter._python) as fallback:
      result = converter(node)
    self.assertEqual(fallback.call_count, 0)
    self.assertEqual(result, [(91827, 91828)] * 400)
    self.assertTrue(all(item is result[0] for item in result))

  def test_native_memo_distinguishes_types_and_mutable_children(self):
    interp = cytest.raw.interp()
    empty = cytest.raw.expr([])
    pair = cytest.raw.expr((empty, empty))
    node = cytest.raw.expr((pair, pair, pair))
    ty, _ = parse_type(interp,
        '((String, String), ([Int], [Int]), (String, String))')
    for native in (False, True):
      a, b, c = ToPython(interp=interp, native=native)(node, typeexpr=ty)
      self.assertEqual((a, b, c), (('', ''), ([], []), ('', '')))
      self.assertIs(a, c)
      self.assertIsNot(b[0], b[1])

  def test_shared_char_list_still_copies_chars(self):
    node = cytest.raw.expr([curry.Char('x'), curry.Char('y')])
    node = cytest.raw.expr([node, node])
    for native in (False, True):
      left, right = ToPython(interp=cytest.raw.interp(), native=native)(
          node, convert_strings=False)
      self.assertIsNot(left, right)
      self.assertIsNot(left[0], right[0])
      left[0].note = 'changed'
      self.assertFalse(hasattr(right[0], 'note'))


if __name__ == '__main__':
  unittest.main()
