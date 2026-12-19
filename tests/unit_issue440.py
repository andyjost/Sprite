"""Every executable product requires the current compiler generation (#440)."""
import cytest # from ./lib; must be first
import contextlib
import json
from pathlib import Path
import tempfile
from unittest import mock


class TestIssue440(cytest.TestCase):
  def setUp(self):
    import curry
    curry.reset(interpret='all', jit='off')

  def test_images_require_current_compiler(self):
    import curry
    from curry.backends.cxx import compiler, image
    with tempfile.TemporaryDirectory() as directory:
      source = Path(directory) / 'GenerationImage440.curry'
      source.write_text('module GenerationImage440 where\nvalue = True\n')
      curry.import_(str(source))
      path = image._path(cytest.raw.interp(), str(source))
      header = image.read(path)
      with self.subTest(record='writer'):
        self.assertEqual(header.get('compiler'), compiler.FORMAT_VERSION)
      image._check(cytest.raw.interp(), str(source), path)
      for generation in (None, compiler.FORMAT_VERSION - 1,
                         compiler.FORMAT_VERSION + 1):
        stale = dict(header)
        if generation is None:
          stale.pop('compiler', None)
        else:
          stale['compiler'] = generation
        with self.subTest(generation=generation):
          with mock.patch.object(image, 'read', return_value=stale):
            with self.assertRaisesRegex(ValueError, 'stale module image'):
              image._check(cytest.raw.interp(), str(source), path)

  def test_image_plan_requires_current_compiler(self):
    import curry
    from curry import toolchain
    from curry.backends.cxx import compiler, image
    from curry.toolchain._icurry2image import ICurry2Image
    with tempfile.TemporaryDirectory() as directory:
      source = str(Path(directory) / 'GenerationPlan440.curry')
      Path(source).write_text('module GenerationPlan440 where\nvalue = True\n')
      interp = cytest.raw.interp()
      plan = toolchain.plans.makeplan(interp,
          toolchain.plans.MAKE_ICURRY | toolchain.plans.MAKE_IMAGE)
      search = [directory] + list(curry.path)
      path = toolchain.makecurry(plan, source, search, is_sourcefile=True)
      header = image.read(path)
      for check_budget in (True, False):
        step = ICurry2Image(interp, check_budget=check_budget)
        self.assertFalse(step.is_stale(path, search))
        for generation in (None, compiler.FORMAT_VERSION - 1, compiler.FORMAT_VERSION + 1):
          stale = dict(header)
          if generation is None:
            stale.pop('compiler', None)
          else:
            stale['compiler'] = generation
          with self.subTest(budget=check_budget, generation=generation):
            with mock.patch.object(image, 'read', return_value=stale):
              self.assertTrue(step.is_stale(path, search))

  def test_stale_images_rebuild_privately(self):
    import curry
    from curry.backends.cxx import compiler, image
    for generation in (None, compiler.FORMAT_VERSION - 1):
      with self.subTest(generation=generation), tempfile.TemporaryDirectory() as directory:
        source = str(Path(directory) / 'GenerationReadonly440.curry')
        Path(source).write_text('module GenerationReadonly440 where\nvalue = True\n')
        curry.reset(interpret='all', jit='off')
        curry.import_(source)
        path = Path(image._path(cytest.raw.interp(), source))
        header = image.read(path)
        data = path.read_bytes()
        _, _, size = image.PREFIX.unpack_from(data)
        if generation is None:
          header.pop('compiler', None)
        else:
          header['compiler'] = generation
        encoded = json.dumps(header, sort_keys=True, separators=(',', ':')).encode('ascii')
        stale = (image.PREFIX.pack(image.MAGIC, image.VERSION, len(encoded))
            + encoded + data[image.PREFIX.size + size:])
        curry.reset(interpret='all', jit='off')
        path.write_bytes(stale)
        with mock.patch.object(image, 'writable', return_value=False):
          module = curry.import_(source)
        self.assertIs(curry.eval(module.value).one(), True)
        current = image._path(cytest.raw.interp(), source)
        self.assertNotEqual(str(path), current)
        self.assertEqual(path.read_bytes(), stale)
        self.assertEqual(image.read(current).get('compiler'), compiler.FORMAT_VERSION)
        # A current image in a read-only location needs no new translation.
        curry.reset(interpret='all', jit='off')
        path.write_bytes(Path(current).read_bytes())
        with mock.patch.object(image, 'writable', return_value=False), \
            mock.patch.object(image, 'optimize',
                side_effect=AssertionError('current image was rebuilt')):
          module = curry.import_(source)
        self.assertIs(curry.eval(module.value).one(), True)

  def test_object_generation_without_headers_or_cpp(self):
    import curry
    from curry import toolchain
    from curry.backends.cxx import compiler, toolchain as cxx
    curry.reset(interpret='off', jit='off')
    with tempfile.TemporaryDirectory() as directory:
      source = str(Path(directory) / 'GenerationObject440.curry')
      Path(source).write_text('module GenerationObject440 where\nvalue = True\n')
      interp = cytest.raw.interp()
      plan = toolchain.plans.makeplan(interp, toolchain.plans.MAKE_ALL)
      search = [directory] + list(curry.path)
      path = toolchain.makecurry(plan, source, search, is_sourcefile=True)
      step = cxx.Cpp2So(interp)
      stamp = Path(step.stampfile(path))
      lines = stamp.read_text().splitlines()
      original = json.loads(lines[2])
      Path(path).with_suffix('.cpp').unlink()
      for headers in (True, False):
        guard = (contextlib.nullcontext() if headers else
            mock.patch.object(cxx, 'runtime_digest', return_value=None))
        with guard:
          self.assertEqual(bool(step.accepted_digests()), headers)
          stamp.write_text('\n'.join(lines) + '\n')
          for check_source in (True, False):
            self.assertTrue(step.stamp_is_current(path, search,
                check_source=check_source))
          for generation in (None, compiler.FORMAT_VERSION - 1,
                             compiler.FORMAT_VERSION + 1):
            record = json.loads(json.dumps(original))
            if generation is None:
              record['input'].pop('compiler', None)
            else:
              record['input']['compiler'] = generation
            stamp.write_text('\n'.join(lines[:2] + [json.dumps(record)]) + '\n')
            for check_source in (True, False):
              with self.subTest(headers=headers, generation=generation,
                                source=check_source):
                self.assertFalse(step.stamp_is_current(path, search,
                    check_source=check_source))

  def test_generated_cpp_generation_reaches_object_stamp(self):
    import curry
    from curry import toolchain
    from curry.backends.cxx import compiler, toolchain as cxx
    with tempfile.TemporaryDirectory() as directory:
      source = str(Path(directory) / 'GenerationCpp440.curry')
      Path(source).write_text('module GenerationCpp440 where\nvalue = True\n')
      interp = cytest.raw.interp()
      plan = toolchain.plans.makeplan(interp, toolchain.plans.MAKE_ALL
          & ~toolchain.plans.MAKE_TARGET_OBJECT, disk=True)
      search = [directory] + list(curry.path)
      path = toolchain.makecurry(plan, source, search, is_sourcefile=True)
      original = Path(path).read_text()
      self.assertFalse(cxx.source_is_stale(path, search, interp))
      for generation in (None, compiler.FORMAT_VERSION - 1,
                         compiler.FORMAT_VERSION + 1):
        with self.subTest(generation=generation):
          lines = original.splitlines()
          for index, line in enumerate(lines):
            if line.startswith('// INPUT: '):
              record = json.loads(line[len('// INPUT: '):])
              if generation is None:
                record.pop('compiler', None)
              else:
                record['compiler'] = generation
              lines[index] = '// INPUT: ' + json.dumps(record, sort_keys=True)
              break
          else:
            self.fail('generated C++ has no input record')
          Path(path).write_text('\n'.join(lines) + '\n')
          if generation is None:
            # Older C++ already records its generation in // FORMAT.
            # A new object must retain that proof in its own input record.
            self.assertFalse(cxx.source_is_stale(path, search, interp))
            self.assertEqual(cxx.source_record(path).get('compiler'), compiler.FORMAT_VERSION)
            objects = toolchain.plans.makeplan(interp, toolchain.plans.MAKE_ALL, disk=True)
            objectfile = toolchain.makecurry(objects, source, search, is_sourcefile=True)
            step = cxx.Cpp2So(interp)
            stamp = json.loads(Path(step.stampfile(objectfile)).read_text().splitlines()[2])
            self.assertEqual(stamp['input']['compiler'], compiler.FORMAT_VERSION)
            self.assertTrue(step.stamp_is_current(objectfile, search))
          else:
            self.assertTrue(cxx.source_is_stale(path, search, interp))
            toolchain.makecurry(plan, source, search, is_sourcefile=True)
          self.assertEqual(cxx.source_record(path)['compiler'], compiler.FORMAT_VERSION)
          self.assertFalse(cxx.source_is_stale(path, search, interp))
