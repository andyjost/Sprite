"""Exact test expectations for cau-placc/curry-frontend#154."""
from curry import config
from curry.toolchain import _frontend
from pathlib import Path
import re
import shlex
import subprocess
import tempfile


CORRECT_PI = '3.141592653589793'
UPSTREAM_PI = '3.1415926535897927'
PI_FUNCTION = (
    b'(IFunction ("Prelude","_impl#pi#Prelude.Floating#Prelude.Float#",416) '
    b'0 Public [] (IFuncBody (IBlock [] [] (IReturn (ILit (IFloat '
    b'3.141592653589793))))))')


def frontend_pi_literal():
  """Probe the selected executable, independent of its package/version label."""
  with tempfile.TemporaryDirectory(prefix='frontend-pi-') as directory:
    root = Path(directory)
    (root / 'FrontendPi.curry').write_text(
        'module FrontendPi where\nvalue :: Float\n'
        'value = 3.141592653589793238\n', encoding='ascii')
    subprocess.run([
        config.curry_frontend(), '--flat', '--no-verb', '--no-warn',
        '--no-overlap-warn', *shlex.split(config.frontend_flags()),
        '-i', config.system_curry_path(), '-o', 'products', 'FrontendPi.curry'],
        cwd=root, env=_frontend.frontend_environment(), check=True,
        capture_output=True, text=True, timeout=120)
    text = (root / 'products/FrontendPi.fcy').read_text(encoding='utf-8')
  literals = re.findall(r'\(Floatc ([^)]+)\)', text)
  if literals not in ([CORRECT_PI], [UPSTREAM_PI]):
    raise AssertionError('unexpected front-end pi probe: %r' % literals)
  return literals[0]


def library_icy_for_frontend(name, pinned, pi_literal):
  """Adjust only the complete pinned Prelude.pi record, never actual output."""
  if pi_literal not in (CORRECT_PI, UPSTREAM_PI):
    raise AssertionError('unexpected front-end pi literal: %r' % pi_literal)
  if name != 'Prelude' or pi_literal == CORRECT_PI:
    return pinned
  # cau-placc/curry-frontend#154: exactly this function and this literal.
  # Counting its complete record rejects absent, changed or duplicate pi records.
  if pinned.count(PI_FUNCTION) != 1:
    raise AssertionError('expected exactly one corrected Prelude.pi function')
  old = PI_FUNCTION.replace(CORRECT_PI.encode(), UPSTREAM_PI.encode())
  return pinned.replace(PI_FUNCTION, old, 1)
