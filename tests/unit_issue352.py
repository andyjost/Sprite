'''Diagnostics for modules compiled from text use the caller's positions.'''
import cytest # from ./lib; must be first
import curry
import re
import unittest
from unittest import mock


class TestIssue352(cytest.TestCase):
  def compile_error(self, text, **kwargs):
    reports = []
    real_compile = curry.toolchain.str2module
    def capture(*args, **kwds):
      try:
        return real_compile(*args, **kwds)
      except curry.CompileError as error:
        reports.append(error)
        raise
    with mock.patch.object(curry.toolchain, 'str2module', capture):
      with self.assertRaises(curry.CompileError) as caught:
        curry.compile(text, **kwargs)
    error = caught.exception
    # Only positions change in the summary and notes. Keep the raw report
    # available, as for diagnostics from curry.parse.
    def without_positions(message):
      message = re.sub(r':\d+:\d+(?:-\d+:\d+)?', ':POSITION', message)
      return re.sub(r'(?m)^(\s*)\d+( \|)', r'\1LINE\2', message)
    self.assertEqual(without_positions(str(error)), without_positions(str(reports[0])))
    self.assertEqual(without_positions('\n'.join(error.__notes__)),
        without_positions('\n'.join(reports[0].__notes__)))
    self.assertEqual(error.report, reports[0].report)
    for name in ('command', 'returncode', 'stdout', 'stderr'):
      self.assertEqual(getattr(error, name, None), getattr(reports[0], name, None))
    return error

  def test_reproducer(self):
    text = 'module T where\nx :: Int\nx = True\n'
    for imports in ((), ('Data.List',), ('Data.List', 'Data.Maybe')):
      with self.subTest(imports=imports):
        with self.assertRaises(curry.CompileError) as caught:
          curry.compile(text, imports=imports)
        error = caught.exception
        self.assertEqual((error.line, error.column), (3, 1), str(error))
        self.assertRegex(str(error),
            r'^T\.curry:3:1-3:8 Error: Type error in (function definition|equation)$')

  def test_source_forms(self):
    prefixes = (
        'module T (x) where\n',
        'module T\n  (x)\n  where\n',
        '',
        '-- caller comment\n',
        '{-# LANGUAGE FunctionalPatterns #-}\n',
        '-- caller comment\nmodule T where\n',
        '{-# LANGUAGE FunctionalPatterns #-}\nmodule T where\n',
    )
    for prefix in prefixes:
      import_sets = ((),) if prefix == '{-# LANGUAGE FunctionalPatterns #-}\n' else (
          (), ('Data.List',), ('Data.List', 'Data.Maybe'))
      for imports in import_sets:
        with self.subTest(prefix=prefix, imports=imports):
          text = prefix + 'x :: Int\nx = True\n'
          error = self.compile_error(text, imports=imports)
          line = prefix.count('\n') + 2
          self.assertEqual((error.line, error.column), (line, 1))
          self.assertIn(':%d:1-%d:8 Error:' % (line, line), str(error))
          # Both supported front ends may show a source excerpt.
          for note in error.__notes__:
            for number in re.findall(r'(?m)^\s*(\d+) \|', note):
              self.assertEqual(int(number), line)

  def test_same_line_and_renamed_header(self):
    text = 'module T where x :: Int; x = True\n'
    for name in ('T', 'LongerName'):
      with self.subTest(name=name):
        error = self.compile_error(text, name=name)
        self.assertEqual((error.line, error.column), (1, 26))
        self.assertIn(':1:26-1:33 Error:', str(error))

  def test_header_position_after_rename(self):
    error = self.compile_error('module T (missing) where\nx = True\n', name='LongerName')
    self.assertEqual((error.line, error.column), (1, 11))

  def test_multiple_diagnostics(self):
    error = self.compile_error(
        'module T where\nx :: Int\nx = True\ny :: Int\ny = False\n',
        imports=('Data.List', 'Data.Maybe'))
    self.assertEqual((error.line, error.column), (3, 1))
    self.assertIn('T.curry:5:1-5:9 Error:', error.__notes__[1])

  def test_tabs_and_crlf(self):
    error = self.compile_error('module T where\r\n\tx :: Int\r\n\tx = True\r\n')
    self.assertEqual((error.line, error.column), (3, 9))

  def test_headerless_dotted_name(self):
    error = self.compile_error('x :: Int\nx = True\n', name='Issue352.Bad',
        imports=('Data.List', 'Data.Maybe'))
    self.assertEqual((error.line, error.column), (2, 1))

  def test_other_file_diagnostic_unchanged(self):
    report = ('Other.curry:6:2-6:8 Error: bad dependency\n 6 | bad\n'
        'T.curry:4:1-4:8 Error: bad text\n 4 | x = True\n')
    for separator in ('/', '\\'):
      with self.subTest(separator=separator):
        raw = curry.CompileError(report.replace('T.curry', 'parent' + separator + 'T.curry'))
        raw.command, raw.returncode = ['frontend', 'T'], 1
        raw.stdout, raw.stderr = '', raw.report
        with mock.patch.object(curry.toolchain, 'str2module', side_effect=raw):
          with self.assertRaises(curry.CompileError) as caught:
            curry.compile('module T where\nx :: Int\nx = True\n')
        error = caught.exception
        self.assertEqual(str(error), str(raw))
        self.assertEqual((error.line, error.column), (6, 2))
        self.assertEqual(error.__notes__[0], raw.__notes__[0])
        self.assertIn('T.curry:3:1-3:8 Error: bad text', error.__notes__[1])
        for name in ('command', 'returncode', 'stdout', 'stderr'):
          self.assertEqual(getattr(error, name), getattr(raw, name))

  def test_non_diagnostic_error_unchanged(self):
    raw = curry.CompileError('front end unavailable')
    with mock.patch.object(curry.toolchain, 'str2module', side_effect=raw):
      with self.assertRaises(curry.CompileError) as caught:
        curry.compile('x = True\n')
    self.assertIs(caught.exception, raw)

  def test_successful_source_forms(self):
    prefixes = (
        'module Original where\n',
        'module Original (x) where\n',
        'module Original\n  (x)\n  where\n',
        '',
        '-- caller comment\n',
        '-- caller comment\nmodule Original (x) where\n',
        '{-# LANGUAGE FunctionalPatterns #-}\nmodule Original (x) where\n',
    )
    for index, prefix in enumerate(prefixes):
      with self.subTest(prefix=prefix):
        name = 'Issue352.Good%d' % index
        module = curry.compile(prefix +
            'x :: Int\nx = Data.Maybe.fromMaybe 0 (Just (Data.List.last [hidden]))\n'
            'hidden :: Int\nhidden = 7\n',
            name=name, imports=('Data.List', 'Data.Maybe'))
        self.assertEqual(curry.info(module).name, name)
        self.assertEqual(curry.eval(module.x).one(), 7)
        # Curry imports must respect the export list. Python inspection can
        # expose private symbols, so it does not test Curry visibility.
        if '(x)' in prefix:
          with self.assertRaisesRegex(curry.CompileError, 'hidden.*undefined'):
            curry.compile('y = %s.hidden\n' % name, imports=[module])
        else:
          consumer = curry.compile('y = %s.hidden\n' % name, imports=[module])
          self.assertEqual(curry.eval(consumer.y).one(), 7)

  def test_headerless_pragma(self):
    module = curry.compile('{-# LANGUAGE FunctionalPatterns #-}\nx :: Int\nx = 7\n')
    self.assertEqual(curry.eval(module.x).one(), 7)


if __name__ == '__main__':
  unittest.main()
