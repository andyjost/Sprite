#!/usr/bin/env python3
"""Gate the 3.1.0 patches. Requires unpatched, list-only and combined binaries; float-only is optional.

All products and logs stay in --output (which must be a fresh directory).
No Sprite installation or Haskell compiler is needed to run this script.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import statistics
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
# The first 29 literals are the upstream #155 verification corpus.
LITERALS = [
    '0.1',
    '3.141592653589793238',
    '1.2345678901234567e200',
    '2.2250738585072014e-308',
    '2.2250738585072011e-308',
    '5.0e-324',
    '5e-324',
    '4.9e-324',
    '2.4703282292062327e-324',
    '2.4703282292062328e-324',
    '1.7976931348623157e308',
    '1.7976931348623158e308',
    '1.7976931348623159e308',
    '1.8e308',
    '123456789.123456789',
    '123456789012345678901234567890.0',
    '9007199254740993.0',
    '9007199254740992.5',
    '0.000000000000000000000000000001',
    '1e22',
    '1e23',
    '1.0e23',
    '8.41e21',
    '5e-320',
    '1e1000000000',
    '1e-1000000000',
    '0.0',
    '000.5e+003',
    '1.0E5',
]
# Retain the earlier tie and long-significand regressions as well.
LITERALS += [
    '9.999999999999999e-200', '4.9e-320', '1.7976931348623157e300',
    '1.0e309',
    '1.00000000000000011102230246251565404236316680908203125',
    '1.00000000000000033306690738754696212708950042724609375',
    '2.225073858507201e-308', '1.0e-1000000000', '1.0e1000000000',
    '1234567890' * 100 + '.0e-999',
    '0.' + '0' * 1000 + '123456789e1009',
]

CONSTRAINTS = '''module Constraints where
explicit :: (Num a, Eq b, Ord c, Show d) => a -> b -> c -> d -> ([a], Bool, Bool, [Char])
explicit a b c d = ([a, 1, a+2], b == b, c <= c, show d)
inferred a b c d = ([a, 1, a+2], b == b, c <= c, show d)
reordered d c b a = (show d, c <= c, b == b, [a, 1, a+2])
nested a b = [[a,1], [b,2]]
listExplicit :: (Num a, Eq b, Show c) => a -> b -> c -> [(a, Bool, String)]
listExplicit x y z = [(x+1,y==y,show z),(x,y==y,show z)]
listInferred x y z = [(x+1,y==y,show z),(x,y==y,show z)]
listReordered x y z = [(show z,y==y,x+1),(show z,y==y,x)]
'''
CASES = {
    'Constraints': (CONSTRAINTS, None),
    'DefaultInt': ('''module DefaultInt where
default (Int)
value = [show (1+2), show (3+4)]
''', None),
    'DefaultFloat': ('''module DefaultFloat where
default (Float)
value = [show (1+2), show (3+4)]
''', None),
    'Ambiguous': ('''module Ambiguous where
value = [show failed, show failed]
''', 'Ambiguous type variable'),
}


def compile_module(binary, source, library, expected_error=None):
  command = [str(binary), '--flat', '--acy', '--extended', '-D__PAKCS__=310',
      '--force', '-o', '.curry/pakcs-3.10.0', '-i', str(library), source.stem]
  start = time.perf_counter()
  result = subprocess.run(command, cwd=source.parent, stdout=subprocess.PIPE,
      stderr=subprocess.STDOUT, timeout=300)
  elapsed = time.perf_counter() - start
  source.with_suffix('.log').write_bytes(result.stdout)
  if expected_error is not None:
    assert result.returncode != 0, 'Expected rejection: ' + source.name
    assert expected_error.encode() in result.stdout, (source.name, result.stdout)
  elif result.returncode:
    raise RuntimeError(source.name + ': ' + result.stdout.decode(errors='replace'))
  return elapsed


def product(source, suffix):
  return source.parent / '.curry/pakcs-3.10.0' / (source.stem + suffix)


def equal(expected, actual):
  if expected.read_bytes() != actual.read_bytes():
    raise AssertionError('Product differs: %s versus %s' % (expected, actual))


def upstream_pi(relative, suffix, data):
  """The sole upstream exception: Prelude.pi, curry-frontend#154 (Q77)."""
  if relative == Path('Prelude.curry') and suffix in ('.fcy', '.acy'):
    corrected = b'Floatc 3.141592653589793)'
    assert data.count(corrected) == 1, 'expected exactly one corrected Prelude.pi'
    return data.replace(corrected, b'Floatc 3.1415926535897927)')
  return data


def check_library_product(label, relative, suffix, expected, actual):
  if label in ('baseline', 'list'):
    expected = upstream_pi(relative, suffix, expected)
  # All four writers use writeModule's text handle (native newlines).
  # The pins are LF on every checkout; compare the output as written.
  if sys.platform == 'win32':
    expected = expected.replace(b'\n', b'\r\n')
  assert expected == actual, (label, relative.name, suffix)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  for name in ('binary', 'baseline-binary', 'list-binary', 'output'):
    parser.add_argument('--' + name, required=True, type=Path)
  parser.add_argument('--float-binary', type=Path)
  args = parser.parse_args()
  args.output.mkdir(parents=True, exist_ok=False)
  roots = {}
  for label, binary in [('baseline', args.baseline_binary),
                        ('list', args.list_binary), ('float', args.float_binary),
                        ('combined', args.binary)]:
    if binary is None:
      continue
    binary = binary.resolve()
    root = (args.output / label).resolve()
    library = root / 'lib'
    shutil.copytree(ROOT / 'curry/lib', library,
        ignore=shutil.ignore_patterns('.curry', '__pycache__'))
    sources = sorted(p for p in library.rglob('*.curry') if p.is_file())
    for source in sources:
      compile_module(binary, source, library)
    for source in sources:
      relative = source.relative_to(library)
      original = ROOT / 'curry/lib' / relative
      for suffix in ('.fcy', '.fint', '.acy', '.icurry'):
        pin = original.parent / '.curry/sprite-pakcs-3.10.0' / (original.stem + suffix)
        check_library_product(label, relative, suffix, pin.read_bytes(),
                              product(source, suffix).read_bytes())
        if label == 'list':
          # The list patch must preserve every byte, independent of pins.
          baseline_source = roots['baseline'] / 'lib' / source.relative_to(library)
          equal(product(baseline_source, suffix), product(source, suffix))
    roots[label] = root
    for name, (text, expected_error) in CASES.items():
      source = root / (name + '.curry')
      source.write_text(text)
      # Identical relative paths keep progress lines comparable too; retain
      # every diagnostic byte, including constraint order and source spans.
      compile_module(binary, source, library.relative_to(root), expected_error)
      if label != 'baseline':
        baseline_source = roots['baseline'] / source.name
        equal(baseline_source.with_suffix('.log'), source.with_suffix('.log'))
        if expected_error is None:
          for suffix in ('.fcy', '.fint', '.acy', '.icurry'):
            equal(product(baseline_source, suffix), product(source, suffix))
      print('PASS: %s %s %s' %
            (label, name, 'rejected' if expected_error else 'compiled'), flush=True)
    if label in ('float', 'combined'):
      for index, literal in enumerate(LITERALS):
        source = root / ('Float%d.curry' % index)
        source.write_text('module %s where\nvalue :: Float\nvalue = %s\n' % (source.stem, literal))
        compile_module(binary, source, library)
        values = re.findall(r'Floatc\s+\(?(-?(?:Infinity|NaN|[0-9.]+(?:[eE][+-]?[0-9]+)?))',
                            product(source, '.fcy').read_text())
        assert values, 'No Floatc for ' + literal
        assert all(struct.pack('!d', float(v)) == struct.pack('!d', float(literal))
                   for v in values), (literal, values)
        print('PASS: %s literal %s bits=%s' %
              (label, literal, struct.pack('!d', float(literal)).hex()), flush=True)
    if label in ('list', 'combined'):
      timings = {}
      for size in (256, 512, 1024):
        source = root / ('List%d.curry' % size)
        source.write_text('module %s where\nvalue = [%s]\n' %
                         (source.stem, ','.join(map(str, range(size)))))
        timings[size] = statistics.median(compile_module(binary, source, library) for _ in range(5))
      ratio = timings[1024] / timings[512]
      (root / 'timings.json').write_text(json.dumps(dict(seconds=timings, ratio=ratio), indent=2))
      assert ratio < 3, (label, timings, ratio)  # timing-ok: list compilation scaling
  print('PASS: library pins, constraint products/diagnostics, defaulting, float rounding, and list scaling')


if __name__ == '__main__':
  main()
