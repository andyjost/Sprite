'''Issue #385: parallel standalone conversions share a private import.'''
import cytest # from ./lib; must be first
import unit_issue333 as build_images


# Change the completed import after the first target links, before the
# second conversion can reuse it. This hook exists only in the test probe.
REPLACE_PRODUCT = r'''
if os.environ.get('ISS385_REPLACE'):
    original_compile = Cpp2So.__call__
    def replace_after_first(compiler, *args, **kwds):
        result = original_compile(compiler, *args, **kwds)
        if _filenames.module_name(result) == 'Main333':
            event = next(event for event in compiled if event['name'] == 'Dep333')
            path = Path(event[os.environ['ISS385_REPLACE']])
            path.write_bytes(path.read_bytes() + b'outside replacement')
        return result
    Cpp2So.__call__ = replace_after_first
'''


class TestSharedStandaloneImport(cytest.TestCase):
  def test_jobs_shared_private_import(self):
    self.build()

  def test_jobs_replaced_shared_object(self):
    self.build('object')

  def test_jobs_replaced_shared_stamp(self):
    self.build('stamp')

  def build(self, replace=None):
    # Reuse the compiler-child probe: every Cpp2So call is counted and any
    # attempt to map a native module fails. Both conversions run in the
    # parent, so a missing installed stamp forces the bug without a race.
    build_images.TestBuildImages.build(self, r'''
        import shutil
        from collections import Counter
        run('--so', dep)
        library = pathlib.Path(root, 'library')
        shutil.copytree(config.system_curry_path(), library)
        shutil.copy2(dep, library / 'Dep333.curry')
        stem = _filenames.icurryfilename(dep)[:-4]
        target = _filenames.icurryfilename(str(library / 'Dep333.curry'))[:-4]
        for product in pathlib.Path(stem).parent.glob('Dep333.*'):
            shutil.copy2(product, pathlib.Path(target).parent / product.name)
            product.unlink()
        pathlib.Path(dep).unlink()
        other = pathlib.Path(root, 'Other333.curry')
        other.write_text('module Other333 where\nimport Dep333\nmain = value\n')
        os.environ['OBJMAKE_LIBRARY'] = str(library)
        cmd = [sys.executable, '-m', 'curry.tools.make']
        child = subprocess.run(cmd + ['--icy', main, str(other)],
            timeout=240, capture_output=True, text=True)
        assert child.returncode == 0, child.stdout + child.stderr
        standalone = pathlib.Path(root, 'standalone')
        standalone.mkdir()
        inputs = []
        for source in (main, str(other)):
            original = _filenames.icurryfilename(source)
            icy = standalone / (pathlib.Path(source).stem + '.icy')
            for suffix in ('.icy', '.fint', '.icurry', '.icy.imports'):
                shutil.copy2(original[:-4] + suffix, icy.with_suffix(suffix))
            inputs.append(str(icy))
        pathlib.Path(target + config.module_object_suffix() + '.abi').unlink()
        before_library = {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in library.rglob('*') if p.is_file()}
        countdir = pathlib.Path(os.environ['OBJMAKE_COUNTS'])
        before = set(countdir.glob('*.json'))
        replace = REPLACEMENT_KIND
        if replace:
            os.environ['ISS385_REPLACE'] = replace
        child = subprocess.run(cmd + ['--jobs', '2', '--so'] + inputs,
            timeout=240, capture_output=True, text=True)
        records = [json.loads(p.read_text()) for p in set(countdir.glob('*.json')) - before]
        events = [event for record in records for event in record['compiled']]
        observed = Counter(event['name'] for event in events)
        print('parallel standalone compile counts:', observed, flush=True)
        if replace:
            assert child.returncode == 1, child.stdout + child.stderr
            assert 'completed product of module Dep333 changed outside this batch' in child.stderr, child.stderr
            assert 'run sprite-make again' in child.stderr, child.stderr
            assert observed == Counter(Dep333=1, Main333=1), observed
        else:
            assert child.returncode == 0, child.stdout + child.stderr
            assert observed == Counter(Dep333=1, Main333=1, Other333=1), observed
        for event in events:
            assert event['stamped'], event
            destination = pathlib.Path(event['object'])
            if event['name'] == 'Dep333':
                assert not destination.is_relative_to(root), event
            else:
                assert destination.parent == standalone, event
        assert before_library == {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in library.rglob('*') if p.is_file()}, 'installation changed'
        '''.replace('REPLACEMENT_KIND', repr(replace)), roles=None, extra_probe=REPLACE_PRODUCT)


if __name__ == '__main__':
  import unittest
  unittest.main()
