"""Non-finite FlatCurry and compiler-upgrade receipts (#475, #477)."""
import cytest
from curry import cache, config, toolchain
from curry.interpreter import Interpreter
from curry.toolchain import _curry2icurry as c2i, flat2icurry as f2i
from curry.toolchain.flat2icurry import flatcurry as fc
from curry.icurry import readcurry as icyreader
from curry.utility import readcurry
from curry.utility.readcurry import lex
from pathlib import Path
from unittest import mock
import io
import json
import math
import tempfile
import unittest


class TestFrontpatch(cytest.TestCase):
  def tearDown(self):
    cache.reset()

  def test_nonfinite_translation(self):
    for spelling, expected in [('Infinity', math.inf), ('(-Infinity)', -math.inf), ('NaN', math.nan)]:
      text = ('Prog "M" [] [] [Func ("M","value") 0 Public '
              '(TCons ("Prelude","Float") []) '
              '(Rule [] (Lit (Floatc %s)))] []') % spelling
      prog = fc.read(text)
      value = prog.functions[0].rule.body.literal.value
      self.assertTrue(math.isnan(value) if math.isnan(expected) else value == expected)
      translated = f2i.translate(prog, [], icurry_compat=False)
      output = f2i.showterm(translated)
      module = icyreader.load(io.StringIO(output))
      interp = Interpreter(flags={'interpret': 'all', 'jit': 'off'})
      try:
        loaded = interp._import_(module)
        result, = interp.eval(loaded.value)
        self.assertTrue(math.isnan(result) if math.isnan(expected) else result == expected)
      finally:
        interp.reset()
      self.assertIn(spelling, output)
      self.assertIn(spelling, fc.show(prog))

  def test_nonfinite_opt_in_and_boundaries(self):
    self.assertNotIsInstance(readcurry.parse('Infinity'), float)
    tokens = list(lex.tokenize('InfinityX NaNValue', nonfinite=True))
    self.assertTrue(all(isinstance(t, lex.ConstructorToken) for t in tokens))

  def test_nonfinite_work_counts(self):
    for size in (256, 512):
      text = '[' + ','.join(['Infinity'] * size) + ']'
      with mock.patch.object(lex, 'NONFINITE', wraps=lex.NONFINITE) as pattern:
        result = readcurry.parse(text, nonfinite=True)
      self.assertEqual(len(result), size)
      self.assertEqual(pattern.match.call_count, size)

  def test_receipt_upgrade_and_pins(self):
    with tempfile.TemporaryDirectory() as tmp:
      source = Path(tmp) / 'M.curry'
      icy = Path(tmp) / 'M.icy'
      source.write_text('module M where\n')
      for suffix in ('', '.imports'):
        Path(str(icy) + suffix).write_text('')
      for suffix in cache.INTERFACE_SUFFIXES:
        Path(cache.interface_filename(str(icy), suffix)).write_text('')
      digest = c2i.source_digest(str(source))
      with mock.patch.object(cache, 'compiler_identity', return_value='post2'):
        c2i.write_source_receipt(str(icy), digest)
        self.assertTrue(c2i._source_matches(str(source), str(icy), False))
      with mock.patch.object(cache, 'compiler_identity', return_value='post3'):
        self.assertFalse(c2i._source_matches(str(source), str(icy), False))
        self.assertTrue(c2i._source_matches(str(source), str(icy), True))
        c2i.write_source_receipt(str(icy), digest)
        self.assertTrue(c2i._source_matches(str(source), str(icy), False))
      receipt = Path(str(icy) + '.source')
      data = json.loads(receipt.read_text())
      del data['compiler']
      receipt.write_text(json.dumps(data))
      self.assertFalse(c2i._source_matches(str(source), str(icy), False))

  def test_upgrade_forces_frontend_even_with_unchanged_source(self):
    if config.curry2icurry_tool() != 'frontend':
      self.skipTest('requires the frontend route')
    from curry.toolchain import _frontend
    with tempfile.TemporaryDirectory() as tmp:
      source = Path(tmp) / 'Upgrade.curry'
      source.write_text('module Upgrade where\nvalue :: Float\nvalue = 1.0\n')
      with mock.patch.object(cache, 'compiler_identity', return_value='post2'):
        toolchain.curry2icurry(str(source), [tmp])
      cache.reset()
      original = _frontend.curry2icurry
      def convert(file_in, *args, **kwds):
        self.assertFalse(Path(_frontend.flatcurryfile(file_in)).exists())
        return original(file_in, *args, **kwds)
      with mock.patch.object(cache, 'compiler_identity', return_value='post3'), \
           mock.patch.object(cache, 'icurry_cache_enabled', return_value=False), \
           mock.patch.object(_frontend, 'curry2icurry', side_effect=convert) as run:
        toolchain.curry2icurry(str(source), [tmp])
      self.assertEqual(run.call_count, 1)

  def test_identity_payload_and_work_counts(self):
    with tempfile.TemporaryDirectory() as tmp:
      launcher = Path(tmp) / 'launcher'
      launcher.write_bytes(b'unchanged launcher')
      payload = Path(tmp) / 'payload'
      payload.write_bytes(b'post2 binary')
      dist = mock.Mock(version='3.1.0.post2')
      dist.locate_file.side_effect = lambda name: payload if not name.endswith('.exe') else Path(tmp) / 'absent'
      with mock.patch('importlib.metadata.distribution', return_value=dist), \
           mock.patch.object(cache.config, 'curry_frontend', return_value=str(launcher)):
        for size in (256, 512):
          cache.reset()
          with mock.patch.object(cache, '_digest_file', wraps=cache._digest_file) as digest:
            old = [cache.compiler_identity() for _ in range(size)]
          self.assertEqual(digest.call_count, 2)
          self.assertEqual(len(set(old)), 1)
        payload.write_bytes(b'post3 binary')
        cache.reset()
        self.assertNotEqual(old[0], cache.compiler_identity())
        for route in ('frontend', 'icurry'):
          with mock.patch.object(cache.config, 'icurry_tool', return_value=str(launcher)):
            cache.reset()
            with mock.patch.object(cache, 'compiler_identity', return_value='post2'):
              before = cache.frontend_digest(route)
            cache.reset()
            with mock.patch.object(cache, 'compiler_identity', return_value='post3'):
              self.assertNotEqual(before, cache.frontend_digest(route))


if __name__ == '__main__':
  unittest.main()
