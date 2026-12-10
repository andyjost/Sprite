'''Issue #431: every goal-text position uses the caller's line numbers.'''
import cytest # from ./lib; must be first
import contextlib
import importlib
import re
import unittest
from unittest import mock

import curry
from curry.toolchain import _system
from unit_cache import cache_file

compiler = importlib.import_module('curry.interpreter.compile')


class TestIssue431(cytest.TestCase):
  def test_fresh_and_replayed_body_positions(self):
    cases = (
        ('f x = x\nf x y = x\n', [(1, 1), (2, 1)], 'different arities'),
        ('data T = A | A\n', [(1, 10), (1, 14)], 'Multiple definitions'),
        ('-- comment\n\nf x = x\nf x y = x\n', [(3, 1), (4, 1)], 'different arities'),
    )
    for text, expected, phrase in cases:
      with self.subTest(text=text), cache_file():
        raw = []
        pexec = _system.pexec
        def capture(*args, **kwargs):
          try:
            return pexec(*args, **kwargs)
          except curry.CompileError as error:
            raw.append(error)
            raise
        with mock.patch.object(_system, 'pexec', capture):
          for turn in range(3):
            with contextlib.ExitStack() as stack:
              if turn == 2:
                stack.enter_context(cache_file(enabled=False))
              with self.assertRaises(curry.CompileError) as caught:
                curry.compile(text)
            error = caught.exception
            self.assertEqual(len(raw), (1, 1, 2)[turn])
            self.assertIn(phrase, str(error))
            self.assertEqual((error.line, error.column), expected[0])
            notes = '\n'.join(error.__notes__)
            self.assertEqual([(int(line), int(column)) for line, column in
                re.findall(r', line (\d+)\.(\d+)', notes)], expected)
            self.assertIn(' %d | %s' % (expected[0][0],
                text.splitlines()[expected[0][0] - 1]), notes)
            if turn != 1:
              self.assertEqual(error.report, raw[-1].report)
              self.assertEqual(error.stderr, raw[-1].stderr)
            # The raw cached report is rebound to the current filename, but
            # keeps the generated source coordinates on both routes.
            self.assertEqual([(int(line), int(column)) for line, column in
                re.findall(r', line (\d+)\.(\d+)', error.report)],
                [(line + 1, column) for line, column in expected])

  def test_position_spellings_ranges_and_foreign_references(self):
    locations = (
        (':2:1', ':1:1'), (':2', ':1'),
        (':2:1-3:3', ':1:1-2:3'), (':2-3', ':1-2'),
        (':2:1-3', ':1:1-2'), (':2-3:3', ':1-2:3'),
        (', line 2.1', ', line 1.1'), (', line 3', ', line 2'),
    )
    for separator in ('/', '\\'):
      path = separator.join(('generated', 'T.curry'))
      foreign = separator.join(('other', 'generated', 'T.curry'))
      for before, after in locations:
        endings = ('', ' ', ')', "'", ',')
        if before.startswith(':'):
          endings += (':', ': Error:')
        for ending in endings:
          with self.subTest(separator=separator, before=before, ending=ending):
            raw = 'at ' + path + before + ending + '\nforeign ' + foreign + before + ending
            expected = 'at ' + path + after + ending + '\nforeign ' + foreign + before + ending
            self.assertEqual(compiler._module_diagnostic(raw, 'f = True\ng = False\n',
                '\nf = True\ng = False\n', [(0, 0, 1)], path), expected)

  def test_incomplete_positions_and_inserted_text(self):
    path = 'generated/T.curry'
    for suffix in (':2:1/file', ':2:1.0', ':2:1suffix', ', line 2.1/file',
        ', line 2.1.0', ', line 2.1suffix', ':2:1:2'):
      with self.subTest(suffix=suffix):
        raw = path + suffix
        self.assertEqual(compiler._module_diagnostic(raw, 'f = True\n',
            '\nf = True\n', [(0, 0, 1)], path), raw)
    for suffix in (':1:1', ', line 1.1', ', line 9.1'):
      with self.subTest(suffix=suffix):
        raw = path + suffix
        self.assertEqual(compiler._module_diagnostic(raw, 'f = True\n',
            '\nf = True\n', [(0, 0, 1)], path),
            raw + ' (in text added by curry.compile)')

  def test_mixed_warning_and_error_preserves_foreign_preview(self):
    original = 'f x = x\nf x y = x\n'
    foreign = ('Other.curry:3:11 Warning:\n'
        '    Shadowing symbol x, bound at: Other.curry, line 3.3\n'
        ' 3 | f x = let x = True in x\n')
    own = ('T.curry:2:1 Error: different arities\n'
        '    T.curry, line 2.1\n    T.curry, line 3.1\n'
        ' 2 | f x = x\n')
    expected = foreign + ('T.curry:1:1 Error: different arities\n'
        '    T.curry, line 1.1\n    T.curry, line 2.1\n'
        ' 1 | f x = x\n')
    self.assertEqual(compiler._module_diagnostic(foreign + own, original,
        '\n' + original, [(0, 0, 1)], 'T.curry'), expected)

  def test_renamed_header_and_literal_preview(self):
    original = 'module T where f x = x; f x y = x\n'
    source, edits = compiler._module_source(original, 'Longer431', [])
    raw = ('Longer431.curry:2:2 Error: different arities\n'
        '    Longer431.curry, line 2.2\n    Longer431.curry, line 2.11\n'
        ' 2 |  f x = x; f x y = x\n')
    expected = ('Longer431.curry:1:16 Error: different arities\n'
        '    Longer431.curry, line 1.16\n    Longer431.curry, line 1.25\n'
        ' 1 | ' + original)
    self.assertEqual(compiler._module_diagnostic(raw, original, source, edits,
        'Longer431.curry'), expected)
    original = 'f = missing -- T.curry, line 2.1; T.curry:2:1\n'
    raw = 'T.curry:2:5 Error: missing\n 2 | ' + original
    expected = 'T.curry:1:5 Error: missing\n 1 | ' + original
    self.assertEqual(compiler._module_diagnostic(raw, original, '\n' + original,
        [(0, 0, 1)], 'T.curry'), expected)


if __name__ == '__main__':
  unittest.main()
