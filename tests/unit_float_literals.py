"""Rounding and overflow of source float literals (#475)."""
import cytest
import curry
from curry import config, icurry
from curry.backends.cxx import compiler, curryrtbindings as curryrt, image, llvmjit
from pathlib import Path
from unittest import mock
from types import SimpleNamespace
import math
import struct
import tempfile
import unittest

PROGRAM = '''module OverflowLiteral where
value :: Float
value = 1.0e309
negative :: Float
negative = -1.0e309
matches :: Float -> Bool
matches x = case x of
  1.0e309 -> True
  _ -> False
'''


class TestFloatLiterals(cytest.TestCase):
  @cytest.hardreset
  def check_route(self, interpret, jit, backend='auto'):
    curry.reset(interpret=interpret, jit=jit, jit_backend=backend, inline_budget=0)
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'OverflowLiteral.curry'
      source.write_text(PROGRAM)
      module = curry.import_(str(source))
      self.assertEqual(curry.eval(module.value).one(), math.inf)
      self.assertEqual(curry.eval(module.negative).one(), -math.inf)
      self.assertIs(curry.eval(module.matches(module.value)).one(), True)
      self.assertIs(curry.eval(module.matches(0.0)).one(), False)
      if interpret == 'off':
        self.assertFalse(curryrt.icurry_is_interpreted(module.value.info))
        self.assertFalse(curryrt.icurry_is_jit(module.value.info))
      elif jit == 'eager':
        self.assertTrue(curryrt.icurry_is_jit(module.value.info))
        self.assertTrue(curryrt.icurry_is_jit(module.matches.info))
      else:
        self.assertTrue(curryrt.icurry_is_interpreted(module.value.info))
      self.assertTrue(Path(image._path(cytest.raw.interp(), str(source))).is_file())

  def test_aot(self):
    if not config.cxx_tool():
      self.skipTest('a C++ compiler is unavailable')
    self.check_route('off', 'off')

  def test_image(self):
    self.check_route('all', 'off')

  def test_llvm(self):
    if not llvmjit.available():
      self.skipTest('LLVM JIT is unavailable')
    self.check_route('all', 'eager', 'llvm')

  @cytest.hardreset
  def test_pi_matches_single_rounding(self):
    if config.frontend_version() != '3.1.0':
      self.skipTest('the corrected Prelude pin belongs to front end 3.1.0')
    curry.reset(interpret='all', jit='off')
    self.assertEqual(curry.eval(curry.parse('pi :: Float')).one(), math.pi)

  def test_source_literals_round_to_nearest(self):
    # Stock PAKCS 3.10.0 reports the same front-end version but lacks the lexer fix.
    frontend = config.curry_frontend()
    if (config.frontend_version() != '3.1.0' or not frontend or
        Path(frontend).resolve().stem == 'pakcs-frontend'):
      self.skipTest('requires the standalone 3.1.0 front end, not stock PAKCS')
    # Compile the two extremes in separate modules as in the original report.
    for literals in (
        [('a1', '2.2250738585072014e-308', '0010000000000000'),
         ('a3', '1.2345678901234567e200', '6979ce4ae6f82488'),
         ('a4', '9.999999999999999e-200', '169e9e369aa2b596'),
         ('a5', '4.9e-320', '00000000000026be'),
         ('a6', '1.7976931348623157e300', '7e45798ee2308c39')],
        [('b1', '1.7976931348623157e308', '7fefffffffffffff')],
        [('c1', '5.0e-324', '0000000000000001')]):
      module = curry.compile(''.join(
          f'{name} :: Float\n{name} = {literal}\n' for name, literal, _ in literals))
      for name, literal, bits in literals:
        with self.subTest(literal=literal):
          value = curry.eval(getattr(module, name)).one()
          self.assertEqual(struct.pack('>d', value).hex(), bits)

  def test_nonfinite_emission_and_work_counts(self):
    expected = [('std::numeric_limits<double>::infinity()', math.inf),
                ('-std::numeric_limits<double>::infinity()', -math.inf),
                ('std::numeric_limits<double>::quiet_NaN()', math.nan)]
    for spelling, value in expected:
      self.assertEqual(compiler._cxxshow(value), spelling)
    self.assertEqual(compiler._cxxshow(-0.0), '-0.0')
    self.assertEqual(compiler._cxxshow(1.25), '1.25')
    for size in (256, 512):
      with mock.patch.object(compiler.math, 'isfinite', wraps=math.isfinite) as check:
        for index in range(size):
          compiler._cxxshow(float(index))
      self.assertEqual(check.call_count, size)
      branches = [SimpleNamespace(lit=icurry.IFloat(float(index)), block=None)
                  for index in range(size)]
      case = SimpleNamespace(rigid=1, branches=branches)
      emitter = SimpleNamespace(compileS=lambda block: [])
      with mock.patch.object(compiler, '_cxxshow', wraps=compiler._cxxshow) as show:
        lines = list(compiler.CxxCompiler.vEmit_compileS_ICaseLit(emitter, case, 'selector', 'values'))
      self.assertEqual(show.call_count, size)
      self.assertEqual(sum(isinstance(line, str) and line.startswith('if(switch_value ==')
                           for line in lines), size)


if __name__ == '__main__':
  unittest.main()
