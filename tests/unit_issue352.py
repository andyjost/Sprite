'''Diagnostics for modules compiled from text use the caller's positions.'''
import cytest # from ./lib; must be first
import curry
from contextvars import copy_context
import os
import re
import tempfile
import threading
import unittest
from unittest import mock
from curry.toolchain import _frontend, _system


class TestIssue352(cytest.TestCase):
  def test_warning_mapping_copied_context_expires(self):
    raw = 'T.curry:4:1 Warning: overlap'
    for failed in (False, True):
      with self.subTest(failed=failed):
        contexts = []
        def callback(*args, **kwargs):
          contexts.append(copy_context())
        with mock.patch.object(_frontend.warnings, 'warn', side_effect=callback) as warn:
          with mock.patch.object(_frontend, '_deferred_log'):
            try:
              with _frontend.diagnostic_mapping('T.curry',
                  lambda report, filename: report.replace(':4:1', ':3:1')):
                _frontend.report_warnings(raw, '.')
                self.assertIn(':3:1', warn.call_args.args[0])
                if failed:
                  raise curry.CompileError('compile failed')
            except curry.CompileError:
              pass
            contexts[0].run(_frontend.report_warnings, raw, '.')
        self.assertEqual(warn.call_args.args[0], raw)

  def test_warning_mapping_inherited_thread(self):
    raw = 'T.curry:4:1 Warning: overlap'
    with mock.patch.object(_frontend.warnings, 'warn') as warn:
      with mock.patch.object(_frontend, '_deferred_log'):
        with _frontend.diagnostic_mapping('T.curry',
            lambda report, filename: report.replace(':4:1', ':3:1')):
          # Explicit inheritance also exercises this on Python versions whose
          # threads do not inherit contexts by default.
          context = copy_context()
          worker = threading.Thread(target=context.run,
              args=(_frontend.report_warnings, raw, '.'))
          worker.start()
          worker.join(10)
          self.assertFalse(worker.is_alive())
        self.assertEqual(warn.call_args.args[0], raw)

  def test_excerpt_caret_alignment(self):
    for prefix, body, column in (('module T where\n', '\tx = True', 9),
        ('module T where\n' + '-- padding\n' * 7, 'x = True', 1)):
      with self.subTest(body=body, line=prefix.count('\n') + 1):
        line = prefix.count('\n') + 2
        width = len(str(line))
        def report(path):
          return (path + ':%d:%d Error: bad token\n' % (line, column) +
              ' %d | %s\n' % (line, body.expandtabs(8)) +
              ' ' * (width + 2) + '| ' + ' ' * (column - 1) + '^\n')
        error = self.synthetic_error(prefix + body + '\n', report)
        notes = '\n'.join(error.__notes__).splitlines()
        excerpt = next(part for part in notes if 'x = True' in part).expandtabs(8)
        caret = next(part for part in notes if '^' in part).expandtabs(8)
        self.assertEqual(excerpt.index('x'), caret.index('^'))

  def compile_error(self, text, **kwargs):
    reports = []
    real_compile = _system.pexec
    def capture(*args, **kwds):
      try:
        return real_compile(*args, **kwds)
      except curry.CompileError as error:
        reports.append(error)
        raise
    with mock.patch.dict(os.environ, {'SPRITE_CACHE_FILE': ''}):
      with mock.patch.object(_system, 'pexec', capture):
        with self.assertRaises(curry.CompileError) as caught:
          curry.compile(text, **kwargs)
    error = caught.exception
    # Only positions change in the summary and notes. Keep the raw report
    # available, as for diagnostics from curry.parse.
    def without_positions(message):
      message = re.sub(r':\d+:\d+(?:-\d+:\d+)?', ':POSITION', message)
      return re.sub(r'(?m)^\s*(?:\d+ )?\|.*', '', message)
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

  def synthetic_error(self, text, report, **kwargs):
    def reject(cmd, **kwds):
      raise curry.CompileError(report(cmd[-1] if cmd[-1].endswith('.curry') else cmd[-1] + '.curry'))
    with mock.patch.dict(os.environ, {'SPRITE_CACHE_FILE': ''}):
      with mock.patch.object(_system, 'pexec', side_effect=reject):
        with self.assertRaises(curry.CompileError) as caught:
          curry.compile(text, **kwargs)
    return caught.exception

  def test_import_with_matching_filename(self):
    with tempfile.TemporaryDirectory() as directory:
      os.makedirs(os.path.join(directory, 'Other'))
      with open(os.path.join(directory, 'Other', 'T.curry'), 'w') as stream:
        stream.write('module Other.T where\n\nx :: Int\nx = True\n')
      interp = curry._interpreter_
      previous = list(interp.path)
      try:
        interp.path = [directory] + previous
        with mock.patch.dict(os.environ, {'SPRITE_CACHE_FILE': ''}):
          with self.assertRaises(curry.CompileError) as caught:
            curry.compile('module T where\nimport Other.T\nx = True\n')
      finally:
        interp.path = previous
      self.assertEqual((caught.exception.line, caught.exception.column), (4, 1))

  def test_matching_filename_both_separators(self):
    for separator in ('/', '\\'):
      with self.subTest(separator=separator):
        def report(path):
          foreign = os.path.join(os.path.dirname(path), 'Other', 'T.curry')
          return (foreign.replace(os.sep, separator) + ':4:1-4:8 Error: dependency\n'
              ' 4 | x = True\n' + path.replace(os.sep, separator) +
              ':4:1-4:8 Error: text\n 4 | x = True\n')
        error = self.synthetic_error('module T where\nx :: Int\nx = True\n', report)
        self.assertEqual((error.line, error.column), (4, 1))
        self.assertIn(' 4 | x = True', error.__notes__[0])
        self.assertIn('T.curry:3:1-3:8 Error: text', error.__notes__[1])

  def test_generated_positions(self):
    for location in ('1:1', '2:8', '5:1', '3:99'):
      with self.subTest(location=location):
        error = self.synthetic_error('x = True\n',
            lambda path: path + ':' + location + ' Error: bad position\n',
            name='Issue352.Generated', imports=['Data.List'])
        self.assertIn(':' + location + ' Error:', str(error))
        self.assertIn('(in text added by curry.compile)', str(error))

  def test_embedded_position(self):
    error = self.synthetic_error('module T where\nx = True\nx = False\n',
        lambda path: path + ':4:1 Error: duplicate\n    previous definition at ' +
            path + ':3:1\n')
    self.assertIn('T.curry:2:1', '\n'.join(error.__notes__))

  def test_renamed_header_excerpt(self):
    with self.assertRaises(curry.CompileError) as caught:
      curry.compile('module T (missing) where\nx = True\n', name='LongerName')
    notes = '\n'.join(caught.exception.__notes__)
    self.assertIn(' 1 | module T (missing) where', notes)
    self.assertRegex(notes, r'\| {11}\^{7}')

  def test_successful_warning_positions(self):
    with mock.patch.dict(os.environ, {'SPRITE_FRONTEND_WARNINGS': '1', 'SPRITE_CACHE_FILE': ''}):
      with self.assertWarns(curry.CurryWarning) as warning:
        with self.assertLogs('curry.toolchain._frontend', level='WARNING') as log:
          curry.compile('module Overlap352 where\nf :: Int -> Int\nf 0 = 0\nf x = x\n',
              imports=['Data.List', 'Data.Maybe'])
    for message in (str(warning.warning), '\n'.join(log.output)):
      self.assertIn('Overlap352.curry:3:1-4:7 Warning:', message)
      self.assertIn(' 3 | f 0 = 0', message)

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
    def report(path):
      return ('Other.curry:6:2-6:8 Error: bad dependency\n 6 | bad\n'
          + path + ':4:1-4:8 Error: bad text\n 4 | x = True\n')
    error = self.synthetic_error('module T where\nx :: Int\nx = True\n', report)
    self.assertEqual((error.line, error.column), (6, 2))
    self.assertIn(' 6 | bad', error.__notes__[0])
    self.assertIn('T.curry:3:1-3:8 Error: bad text', error.__notes__[1])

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
