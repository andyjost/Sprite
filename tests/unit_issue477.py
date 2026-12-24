"""Reading a literal list must not copy the input suffix per token (#477)."""
import cytest # from ./lib; must be first
from curry.toolchain import flat2icurry as f2i
from curry.toolchain.flat2icurry import flatcurry as fc
from curry.utility.readcurry import lex
import curry
import unittest


class CountedText(str):
  """Count characters read or copied by the lexer, including string slices."""
  work = 0

  def __getitem__(self, key):
    result = super().__getitem__(key)
    self.work += len(result)
    return result


class TestIssue477(cytest.TestCase):
  def test_nested_list_read_work(self):
    counts = []
    for size in (128, 256):
      body = fc.Comb(fc.ConsCall, fc.prelude('[]'), [])
      for _ in range(size):
        body = fc.Comb(fc.ConsCall, fc.prelude(':'), [fc.Lit(fc.Intc(1)), body])
      program = fc.Prog('List477', ['Prelude'], [], [fc.Func(
          ('List477', 'value'), 0, fc.Public, fc.TCons(fc.prelude('[]'),
          [fc.TCons(fc.prelude('Int'), [])]), fc.Rule([], body))], [])
      text = CountedText(f2i.show_flatcurry(program))
      result = f2i.read_flatcurry(text)
      with self.subTest(size=size):
        self.assertEqual(result, program)
        self.assertGreater(text.work, size)
        self.assertLessEqual(text.work, 2 * len(text))
      counts.append(text.work)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_escape_and_number_offsets(self):
    # Escapes must return a relative width; tokens use an absolute end offset.
    unit = r'''["\NUL\128512\07",-12,1.25e-3,Foo,bar,_x1,=:= ]'''
    counts = []
    for size in (128, 256):
      text = CountedText(unit * size)
      tokens = list(lex.tokenize(text))
      with self.subTest(size=size):
        expected = ['[', '\0' + chr(128512) + '\7', ',', '-12', ',',
                    '1.25e-3', ',', 'Foo', ',', 'bar', ',', '_x1', ',', '=:=', ']']
        self.assertEqual(list(map(str, tokens)), expected * size)
        self.assertIsInstance(tokens[1], lex.StringToken)
        self.assertIsInstance(tokens[3], lex.NumberToken)
        self.assertLessEqual(text.work, 2 * len(text))
      counts.append(text.work)
    self.assertEqual(counts[1], 2 * counts[0])

  def test_parse_list(self):
    values = list(range(128))
    term = curry.parse('[' + ','.join(map(str, values)) + ']')
    self.assertEqual(list(curry.eval(term)), [values])


if __name__ == '__main__':
  unittest.main()
