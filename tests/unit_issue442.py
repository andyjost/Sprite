"""Saved objects keep the user's filename at the native loader boundary."""
import cytest # from ./lib; must be first
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from curry import config


@unittest.skipUnless(config.cxx_tool(), 'saving objects needs a C++ compiler')
class TestIssue442(cytest.TestCase):
  def test_saved_object_names(self):
    # The parent owns the directory: Windows cannot remove mapped DLLs until
    # both the saving process and the fresh loading process have exited.
    script = r'''
import ctypes
from pathlib import Path
import subprocess, sys
import curry
from curry.backends.cxx import msvc
root = Path(sys.argv[1])
curry.reset(interpret='all', jit='off')
source = root / 'query.cpp'
source.write_text(r"""
#include "curryrt/platform.hpp"
#if defined(_WIN32)
#define EXPORT __declspec(dllexport)
#else
#define EXPORT
#endif
extern "C" EXPORT int query(char const * path) {
  using namespace curryrt::platform;
  bool const present = loaded(path);
  void * held = retain_loaded(path);
  bool const retained = held != nullptr;
  if(held && !unload(held, nullptr)) return -1;
  return int(present) + 2 * int(retained);
}
""")
helper = root / ('query' + curry.config.module_object_suffix())
include = curry.config.installed_path('include')
runtime = curry.config.installed_path('lib',
    'libcurryrt.lib' if sys.platform == 'win32' else curry.config.curryrt_lib_name())
if sys.platform == 'win32':
  command = [curry.config.cxx_tool(), '/LD', '/MD', '/std:c++17', '/EHsc',
      '/I' + include, str(source), '/link', '/OUT:' + str(helper), runtime]
else:
  command = [curry.config.cxx_tool(), '-shared', '-fPIC', '-std=c++17',
      '-I' + include, str(source), runtime, '-o', str(helper)]
compiled = subprocess.run(command, env=msvc.environment(), cwd=root,
    capture_output=True, text=True, timeout=120)
assert compiled.returncode == 0, compiled.stdout + compiled.stderr
probe = ctypes.CDLL(str(helper))
probe.query.argtypes, probe.query.restype = [ctypes.c_char_p], ctypes.c_int
for index, filename in enumerate(('saved', 'saved.object', 'saved.dll')):
  curry.reset(interpret='all', jit='off')
  module = curry.compile('value :: Bool\nvalue = True\n', name='SavedName442_%d' % index)
  path = root / filename
  curry.save(module, path)
  assert path.is_file()
  assert not Path(str(path) + '.dll').exists()
  encoded = str(path).encode('utf-8')
  assert probe.query(encoded) == 0, 'query must not load an object'
  # Reset the interpreter, keeping this process and its native mappings.
  curry.reset(interpret='new', jit='off')
  loaded = curry.load(path)
  assert curry.eval(loaded.value).one() is True
  assert probe.query(encoded) == 3, 'both native path queries must find the object'
  # Only extensionless Windows paths get separator normalization. Suffixed
  # paths keep the original Windows API behavior, including separator rules.
  if filename == 'saved' or sys.platform != 'win32':
    assert probe.query(path.as_posix().encode('utf-8')) == 3
  assert curry.load(path) is loaded
  child = subprocess.run([sys.executable, '-c',
      "import curry; m = curry.load(%r); print(curry.eval(m.value).one())" % str(path)],
      capture_output=True, text=True, timeout=120)
  assert child.returncode == 0, child.stdout + child.stderr
  assert child.stdout.splitlines() == ['True'], child.stdout
print('saved names and native queries passed')
'''
    with tempfile.TemporaryDirectory(prefix='sprite.saved-') as directory:
      # A dot in the parent must not count as an extension of the filename.
      child = subprocess.run([sys.executable, '-c', script, directory],
          capture_output=True, text=True, timeout=240,
          env=dict(os.environ, SPRITE_INTERPRETER_FLAGS='backend:cxx,interpret:new,jit:off'))
      self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
      self.assertIn('saved names and native queries passed', child.stdout)
