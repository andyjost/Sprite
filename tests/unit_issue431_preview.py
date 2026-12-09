'''Issue #431: numbered previews are recognized before diagnostic text.'''
import cytest # from ./lib; must be first
import importlib
import unittest

compiler = importlib.import_module('curry.interpreter.compile')


class TestIssue431Preview(cytest.TestCase):
  def test_own_preview_with_header_like_comment(self):
    original = 'f = missing -- Other.curry, line 2.1 Error:\n'
    report = 'T.curry:2:5 Error: missing\n 2 | ' + original
    expected = 'T.curry:1:5 Error: missing\n 1 | ' + original
    self.assertEqual(compiler._module_diagnostic(report, original,
        '\n' + original, [(0, 0, 1)], 'T.curry'), expected)

  def test_foreign_preview_with_generated_file_reference(self):
    original = 'f = missing\n'
    report = ('Other.curry:2:5 Error: missing\n'
        ' 2 | f = missing -- T.curry, line 2.1\n')
    self.assertEqual(compiler._module_diagnostic(report, original,
        '\n' + original, [(0, 0, 1)], 'T.curry'), report)


if __name__ == '__main__':
  unittest.main()
