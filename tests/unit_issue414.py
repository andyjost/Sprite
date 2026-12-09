'''Issue 414: repeated stale translations explain the rejected input.'''
import cytest # from ./lib; must be first
import curry
from curry import cache
from curry.backends.cxx import image
from curry.toolchain import _curry2icurry, _filenames, _interfaces
from pathlib import Path
from unittest import mock
import tempfile
import unittest


class TestIssue414(cytest.TestCase):
  def test_unreadable_detail_keeps_stale_verdict(self):
    # The old predicate stops at the import-name mismatch. Enriching that
    # answer must not try to read an unrelated, inaccessible interface.
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'Issue414Denied.curry'
      source.write_text('module Issue414Denied where\nx = 1\n', encoding='ascii')
      icy = _filenames.icurryfilename(str(source))
      cache.write_file(icy, '(IProg "Issue414Denied" [] [] [] [])')
      for suffix in cache.INTERFACE_SUFFIXES:
        cache.write_file(cache.interface_filename(icy, suffix), '')
      cache.write_file(icy + '.imports', _interfaces.encode({'Extra': 'old'}))
      _curry2icurry.write_source_receipt(icy, _curry2icurry.source_digest(source))
      original_open = open
      def denied(path, *args, **kwds):
        if str(path).endswith('Extra.fint'):
          raise PermissionError('mock read denial')
        return original_open(path, *args, **kwds)
      with mock.patch.object(_interfaces, 'interface_file', return_value='Extra.fint'), \
          mock.patch('builtins.open', side_effect=denied):
        self.assertFalse(_curry2icurry.source_changed(str(source), icy))
        self.assertFalse(_interfaces.is_current(icy, [directory]))
        # Those are the reads that established True on 83a50ffc.
        self.assertTrue(_curry2icurry.icurry_is_stale(icy, [directory]))

  def test_stale_reasons(self):
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'Issue414.curry'
      source.write_text('module Issue414 where\nx = 1\n', encoding='ascii')
      icy = _filenames.icurryfilename(str(source))
      Path(icy).parent.mkdir(parents=True)
      cache.write_file(icy, '(IProg "Issue414" ["Prelude"] [] [] [])')
      for suffix in cache.INTERFACE_SUFFIXES:
        cache.write_file(cache.interface_filename(icy, suffix), '')
      _interfaces.write(icy)
      _curry2icurry.write_source_receipt(icy, _curry2icurry.source_digest(source))
      reason = _curry2icurry.icurry_stale_reason
      self.assertIsNone(reason(icy))
      source.write_text('module Issue414 where\nx = 2\n', encoding='ascii')
      self.assertIn(str(source), reason(icy))
      self.assertIn('receipt', reason(icy))
      _curry2icurry.write_source_receipt(icy, _curry2icurry.source_digest(source))
      interface = cache.interface_filename(icy, '.fint')
      Path(interface).unlink()
      self.assertIn('missing interface', reason(icy))
      self.assertIn(interface, reason(icy))
      cache.write_file(interface, '')
      _curry2icurry.write_source_receipt(icy, _curry2icurry.source_digest(source))
      with mock.patch.object(_curry2icurry, 'translated_before_rewrite', return_value=True):
        self.assertIn('translated before rewrite', reason(icy))
        self.assertIn(icy, reason(icy))
      cache.write_file(icy + '.imports', _interfaces.encode({'Prelude': 'different'}))
      _curry2icurry.write_source_receipt(icy, _curry2icurry.source_digest(source))
      self.assertIn('import interfaces', reason(icy))
      self.assertIn('Prelude', reason(icy))
      self.assertIn(icy + '.imports', reason(icy))

  def test_retry_diagnostic(self):
    # Exercise the real stale branch without starting a compiler. The injected
    # conversion leaves the rejected input in place, as the CI retries did.
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'Issue414Retry.curry'
      source.write_text('module Issue414Retry where\nx = 1\n', encoding='ascii')
      icy = _filenames.icurryfilename(str(source))
      Path(icy).parent.mkdir(parents=True)
      cache.write_file(icy, '(IProg "Issue414Retry" [] [] [] [])')
      interp = cytest.raw.interp()
      with mock.patch.object(_curry2icurry, 'curry2icurry', return_value=icy) as convert:
        with self.assertLogs(image.logger, level='INFO') as logged:
          with self.assertRaises(curry.CompileError) as caught:
            image.ensure(interp, icy)
      self.assertEqual(convert.call_count, 3)
      self.assertIn('missing interface', str(caught.exception))
      self.assertIn(cache.interface_filename(icy, '.fint'), str(caught.exception))
      retries = [line for line in logged.output if 'retrying' in line]
      self.assertEqual(len(retries), 2)
      self.assertTrue(all('missing interface' in line for line in retries))


if __name__ == '__main__':
  unittest.main()
