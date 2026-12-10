"""Saved payloads and headerless LLVM caches require their compiler generation."""
import cytest # from ./lib; must be first
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import mock


class TestIssue440B(cytest.TestCase):
  def test_saved_object_generation(self):
    self.check_saved_generation(program=False)

  def test_saved_program_generation(self):
    self.check_saved_generation(program=True)

  def check_saved_generation(self, program):
    import curry
    from curry.backends.cxx import compiler
    from curry.interpreter import loadsave
    curry.reset(interpret='all', jit='off')
    # Keep dependencies unchanged while changing only the saved generation.
    module = curry.compile('value :: Bool\nvalue = True\n',
        name='GenerationSaved%s440B' % ('Program' if program else 'Object'))
    current = compiler.FORMAT_VERSION
    original = loadsave.record_saved_imports
    for generation in (current, None, current - 1, current + 1):
      with self.subTest(generation=generation), tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'saved'
        records = []
        def record(interp, module, filename):
          original(interp, module, filename)
          receipt = Path(filename + '.imports')
          data = json.loads(receipt.read_text())
          records.append(dict(data))
          if generation is None:
            data.pop('compiler', None)
          elif generation != current:
            data['compiler'] = generation
          receipt.write_text(json.dumps(data) + '\n')
        with mock.patch.object(loadsave, 'record_saved_imports', record):
          curry.save(module, path, **({'main': 'value'} if program else {}))
        if program:
          self.assertEqual(len(records), 1)
          command = [str(path)] if sys.platform == 'win32' else [sys.executable, str(path)]
        else:
          command = [sys.executable, '-c',
              "import curry; curry.reset(interpret='new', jit='off'); "
              "m = curry.load(%r); print(curry.eval(m.value).one())" % str(path)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=120,
            env=dict(os.environ, SPRITE_INTERPRETER_FLAGS='backend:cxx,interpret:new,jit:off'))
        if generation == current:
          self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
          self.assertEqual(result.stdout.splitlines(), ['True'])
          self.assertEqual(records[0].get('compiler'), current)
        else:
          self.assertNotEqual(result.returncode, 0, 'stale saved payload ran: ' + result.stdout)
          reason = ('compiler generation missing' if generation is None else
              'compiler generation %s does not match %s' % (generation, current))
          self.assertIn('saved object dependencies changed; save it again (%s)' % reason,
              result.stderr)

  def test_llvm_cache_generation_without_headers(self):
    import hashlib
    import zlib
    from curry.backends.cxx import compiler, llvmjit, toolchain
    # The target is fixed; this test needs the key/reader, not LLVM codegen.
    jit = mock.Mock(triple='test-target')
    jit.llvm.llvm_version_info = (22, 0, 0)
    jit.llvm.get_host_cpu_name.return_value = 'test-cpu'
    header = dict(name='GenerationJIT440B', body='same body', compiler=compiler.FORMAT_VERSION)
    with mock.patch.object(toolchain, 'runtime_digest', return_value=None), \
        mock.patch.dict(sys.modules, llvmlite=mock.Mock(__version__='test-version')), \
        tempfile.TemporaryDirectory() as directory:
      self.assertIsNone(llvmjit._abi_digest()[0])
      key = llvmjit._cache_key(jit, header)
      # A real envelope exercises admission and the current-generation hit.
      payload = zlib.compress(b'cached native object')
      stamp = 2000000000
      index = dict(key=key, objects=[dict(functions=[['GenerationJIT440B.f', 's0', []]],
          size=len(payload), digest=hashlib.sha256(payload).hexdigest())], size=0, mtime_ns=stamp)
      while True:
        encoded = json.dumps(index).encode('ascii')
        size = llvmjit._CACHE_PREFIX.size + len(encoded) + len(payload)
        if index['size'] == size:
          break
        index['size'] = size
      path = Path(directory) / 'cached.jit'
      path.write_bytes(llvmjit._CACHE_PREFIX.pack(llvmjit._CACHE_MAGIC, len(encoded),
          hashlib.sha256(encoded).digest()) + encoded + payload)
      os.utime(path, ns=(stamp, stamp))
      found = llvmjit._read_cache(path, llvmjit._cache_key(jit, dict(header)))
      try:
        self.assertEqual(next(iter(found))[1].read(), b'cached native object')
      finally:
        found.close()
      for generation in (compiler.FORMAT_VERSION - 1, compiler.FORMAT_VERSION + 1):
        with self.subTest(generation=generation):
          changed = dict(header, compiler=generation)
          with self.assertRaisesRegex(ValueError, 'stale JIT object'):
            found = llvmjit._read_cache(path, llvmjit._cache_key(jit, changed))
            found.close()
