"""The installed-wheel smoke must inspect every shipped library product (#440)."""
import cytest # from ./lib; must be first
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


SMOKE = Path(__file__).resolve().parents[1] / 'scripts/wheels/smoke.py'

# Import the runtime from the real installation before redirecting its library
# and configuration to a private copy. No compiler or native library is copied.
RUN = '''
import runpy
import sys
import curry
import contextlib
from curry.toolchain import _destination
from pathlib import Path
from unittest.mock import patch
root = Path(sys.argv[1])
smoke = sys.argv[2]
readonly = sys.argv[3] == 'readonly'
curry.path[:] = [str(root / 'curry/lib')]
sys.argv = [smoke]
with patch.object(curry.config, 'prefix', return_value=str(root)), \
    (patch.object(_destination, 'writable', return_value=False)
     if readonly else contextlib.nullcontext()):
    runpy.run_path(smoke, run_name='__main__')
'''


class TestWheelSmoke(cytest.TestCase):
  def run_smoke(self, damage=None, mode='new', readonly=False):
    import curry
    from curry.backends.cxx import image, compiler
    from curry.backends.cxx.toolchain import Cpp2So
    with tempfile.TemporaryDirectory() as directory:
      root = Path(directory)
      shutil.copytree(curry.config.system_curry_path(), root / 'curry/lib')
      shutil.copytree(Path(curry.config.prefix()) / 'sysconfig', root / 'sysconfig')
      # Wheels use relative installation receipts so relocation keeps them.
      for stamp in (root / 'curry/lib').rglob('*.abi'):
        lines = stamp.read_text().splitlines()
        lines[1] = os.path.relpath(root, stamp.parent)
        stamp.write_text('\n'.join(lines) + '\n')
      product = root / 'curry/lib/.curry' / curry.config.intermediate_subdir() / 'Numeric'
      if damage == 'image':
        path = product.with_suffix('.img')
        data = path.read_bytes()
        header = image.read(str(path))
        header.pop('compiler')
        _, _, size = image.PREFIX.unpack_from(data)
        encoded = json.dumps(header, sort_keys=True, separators=(',', ':')).encode('ascii')
        path.write_bytes(image.PREFIX.pack(image.MAGIC, image.VERSION, len(encoded))
            + encoded + data[image.PREFIX.size + size:])
      elif damage == 'object':
        path = Path(Cpp2So.stampfile(str(product) + curry.config.module_object_suffix()))
        lines = path.read_text().splitlines()
        record = json.loads(lines[2])
        record['input']['compiler'] = compiler.FORMAT_VERSION - 1
        path.write_text('\n'.join(lines[:2] + [json.dumps(record)]) + '\n')
      env = dict(os.environ, SPRITE_INTERPRETER_FLAGS='interpret:%s,jit:off' % mode,
          SPRITE_CACHE_FILE='', SPRITE_PRODUCT_CACHE='', SPRITE_CPM_PATH='0')
      return subprocess.run([sys.executable, '-c', RUN, str(root), str(SMOKE),
          'readonly' if readonly else 'writable'],
          env=env, cwd=root, text=True, capture_output=True, timeout=120)

  def test_current_library(self):
    import curry
    count = len(curry.config.syslibs())
    for mode in ('new', 'off'):
      for readonly in (False, True):
        with self.subTest(mode=mode, readonly=readonly):
          result = self.run_smoke(mode=mode, readonly=readonly)
          self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
          self.assertIn('%d images loaded unchanged (interpret:all)' % count, result.stdout)
          self.assertIn('%d objects current and mapped (interpret:%s)' % (count, mode),
              result.stdout)

  def test_image_without_generation(self):
    for readonly in (False, True):
      with self.subTest(readonly=readonly):
        result = self.run_smoke('image', readonly=readonly)
        self.assertNotEqual(result.returncode, 0,
            'smoke accepted a shipped Numeric image without its compiler generation')
        self.assertIn('shipped library image rebuilt', result.stdout + result.stderr)

  def test_object_with_another_generation(self):
    for mode in ('new', 'off'):
      with self.subTest(mode=mode):
        result = self.run_smoke('object', mode=mode)
        self.assertNotEqual(result.returncode, 0,
            'smoke accepted a shipped Numeric object of another compiler generation')
        self.assertIn('stale shipped library object: Numeric', result.stdout + result.stderr)
