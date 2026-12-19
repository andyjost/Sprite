"""Selection and regression decisions for the serial CPM index job."""
import cytest # from ./lib; must be first
from contextlib import closing
import csv
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sqlite3
import sys
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('cpm_index', ROOT / 'scripts/cpm-index-run.py')
survey = importlib.util.module_from_spec(spec)
spec.loader.exec_module(survey)
spec = importlib.util.spec_from_file_location('cpm_framework', ROOT / 'scripts/cpm-currycheck-prepare.py')
framework = importlib.util.module_from_spec(spec)
spec.loader.exec_module(framework)


class TestCPMIndex(cytest.TestCase):
  def test_load_selection_covers_names_outside_suites(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      for name, suite in [('suite', True), ('library', False)]:
        path = root / name / '1.0.0' / 'package.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'name': name, 'version': '1.0.0',
                                    'testsuite': suite}))
      suites = {'packages': {'suite': {'version': '1.0.0'}}}
      self.assertEqual([p['name'] for p in survey.select_load_packages(root, suites)],
                       ['library'])

  def test_load_record_covers_snapshot_complement(self):
    suites = json.loads((ROOT / 'tests/data/cpm/index-expected.json').read_text())
    loads = json.loads((ROOT / 'tests/data/cpm/load-expected.json').read_text())
    self.assertEqual(loads['index'], suites['index'])
    self.assertEqual(set(loads['packages']), set(suites['index']['versions']) -
                     set(suites['packages']))
    self.assertEqual(len(loads['packages']), 88)
    for name, pin in loads['packages'].items():
      self.assertEqual(pin['version'], max(loads['index']['versions'][name],
                                          key=survey.version))
      if pin['result'] == 'exception':
        self.assertEqual(pin['failure_class'], '5')
        self.assertTrue(pin['first_error'])

  def test_load_network_checkout_and_deadline(self):
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      index = root / 'index'
      manifest = index / 'sample/1.0.0/package.json'
      manifest.parent.mkdir(parents=True)
      manifest.write_text(json.dumps({'name': 'sample', 'version': '1.0.0'}))
      pin = dict(version='1.0.0', result='pass', modules={'src/Main.curry': 'pass'},
                 missing_primitives=[], resolution=[])
      expected = dict(packages={'sample': pin}, index={
          'versions': {'sample': ['1.0.0']}, 'sha256': survey.index_digest(index)})
      args = SimpleNamespace(work=root / 'work', index=index, shard=0, shards=1,
                             packages=None, cypm='cypm', sprite='sprite')
      commands = []
      def run(command, **kwargs):
        commands.append(command)
        if 'checkout' in command:
          target = Path(command[command.index('-o') + 1])
          # CPM uses cp -pR: it does not create the destination's parent.
          target.mkdir()
          (target / 'package.json').write_text(manifest.read_text())
        else:
          request = json.loads(Path(kwargs['env']['SPRITE_CPM_LOAD_CHILD']).read_text())
          self.assertEqual(request['paths'], [str(args.work / 'src/sample-1.0.0/src')])
          Path(request['output']).write_text(json.dumps({
              key: pin[key] for key in ('modules', 'missing_primitives')}))
        return mock.Mock(returncode=0, stdout='', stderr='')
      with mock.patch.dict(os.environ, {}, clear=True), \
           mock.patch.object(survey.subprocess, 'run', side_effect=run):
        self.assertEqual(survey.run_loads(args, expected), 0)
      self.assertEqual(len(commands), 2)
      self.assertIn('checkout', commands[0])
      self.assertIn('--kill-after=5', commands[0])
      self.assertNotIn('install', commands[0])
      with mock.patch.dict(os.environ, {}, clear=True), \
           mock.patch.object(survey.time, 'monotonic', side_effect=[0, 901, 901]), \
           mock.patch.object(survey.subprocess, 'run') as child:
        self.assertEqual(survey.run_loads(args, expected), 1)
        child.assert_not_called()
      result = json.loads((args.work / 'load-results.json').read_text())['sample']
      self.assertEqual(result['resolution'], ['package time limit exceeded'])

  def check_load_limit(self, phase=None, code=124, late=True, missing=False, empty=False, unreadable=False, invalid=False, append_error=False):
    import io
    from contextlib import redirect_stdout
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      index = root / 'index'
      manifests = [dict(name='sample', version='1.0.0',
                        dependencies={'dep': '>= 1.0.0'}),
                   dict(name='dep', version='1.0.0')]
      for data in manifests:
        path = index / data['name'] / '1.0.0/package.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(data))
      pin = dict(version='1.0.0', result='pass', modules={'src/Main.curry': 'pass'},
                 missing_primitives=[], resolution=[])
      expected = dict(packages={'sample': pin}, index={
          'versions': {d['name']: ['1.0.0'] for d in manifests},
          'sha256': survey.index_digest(index)})
      args = SimpleNamespace(work=root / 'work', index=index, shard=0, shards=1,
                             packages=None, cypm='cypm', sprite='sprite')
      elapsed = [0]
      def run(command, **kwargs):
        if 'checkout' in command:
          if phase == 'fetch' and command[command.index('checkout') + 1] == 'dep':
            elapsed[0] = 905 if late else 10
            return mock.Mock(returncode=code, stdout='', stderr='')
          target = Path(command[command.index('-o') + 1])
          target.mkdir()
        else:
          # A successful import before a diagnostic and an unfinished module.
          kwargs['stdout'].write('module start: src/First.curry\nmodule result: src/First.curry pass\ncompiler diagnostic\n')
          kwargs['stdout'].write('module start: src/Broken.curry\nmodule result: src/Broken.curry error\nmodule start: src/Pending.curry\n')
          kwargs['stdout'].write('diagnostic Other.curry pass\n')
          if empty:
            kwargs['stdout'].seek(0)
            kwargs['stdout'].truncate()
          if invalid:
            kwargs['stdout'].flush()
            kwargs['stdout'].buffer.write(b'\xff')
            kwargs['stdout'].buffer.flush()
          if phase == 'load':
            elapsed[0] = 905 if late else 10
            return mock.Mock(returncode=code)
          self.assertGreater(int(command[2]), 300)
          elapsed[0] = 350
          request = json.loads(Path(kwargs['env']['SPRITE_CPM_LOAD_CHILD']).read_text())
          Path(request['output']).write_text(json.dumps({
              key: pin[key] for key in ('modules', 'missing_primitives')}))
        return mock.Mock(returncode=0, stdout='', stderr='')
      original_read = Path.read_text
      original_open = Path.open
      def read(path, *a, **kw):
        if path == args.work / 'sample.log':
          if missing:
            raise FileNotFoundError('simulated missing log')
          if unreadable:
            raise PermissionError('simulated unreadable log')
        return original_read(path, *a, **kw)
      def open_log(path, *a, **kw):
        if append_error and path == args.work / 'sample.log' and a == ('a',):
          raise PermissionError('simulated append failure')
        return original_open(path, *a, **kw)
      summary = io.StringIO()
      with mock.patch.dict(os.environ, {}, clear=True), \
           mock.patch.object(survey.time, 'monotonic', side_effect=lambda: elapsed[0]), \
           mock.patch.object(survey.subprocess, 'run', side_effect=run), \
           mock.patch.object(Path, 'read_text', read), \
           mock.patch.object(Path, 'open', open_log), \
           redirect_stdout(summary):
        status = survey.run_loads(args, expected)
      row = json.loads((args.work / 'load-results.json').read_text())['sample']
      if phase:
        self.assertEqual(status, 1)
        if code == -9 and not late:
          self.assertEqual(row['result'], 'infrastructure')
          self.assertNotIn('timeout', row)
          return
        self.assertEqual(row['result'], 'timeout')
        self.assertEqual(row['timeout'], dict(phase=phase,
            package='dep-1.0.0' if phase == 'fetch' else 'sample-1.0.0',
            limit_seconds=900, **({'last_passed_module': None if missing or empty or unreadable or invalid else 'src/First.curry',
                'module_in_progress': None if missing or empty or unreadable or invalid else 'src/Pending.curry'}
                                  if phase == 'load' else {})))
        self.assertIn('CPM loads: 1 packages, 1 differences, 1 time limits (sample), '
                      '0 other differences', summary.getvalue())
      else:
        self.assertEqual(status, 0)
        self.assertEqual(row['seconds'], 350)
        self.assertNotIn('timeout', row)
        self.assertIn('CPM loads: 1 packages, 0 differences', summary.getvalue())

  def test_load_limit_during_dependency_fetch(self):
    self.check_load_limit('fetch')

  def test_load_limit_reports_last_passed_module(self):
    self.check_load_limit('load')

  def test_fetch_killed_at_deadline(self):
    self.check_load_limit('fetch', -9)

  def test_load_killed_at_deadline(self):
    self.check_load_limit('load', -9)

  def test_fetch_killed_early(self):
    self.check_load_limit('fetch', -9, late=False)

  def test_load_killed_early(self):
    self.check_load_limit('load', -9, late=False)

  def test_load_limit_missing_log(self):
    self.check_load_limit('load', missing=True)

  def test_load_limit_undecodable_log(self):
    self.check_load_limit('load', invalid=True)

  def test_load_limit_unreadable_log(self):
    self.check_load_limit('load', unreadable=True)

  def test_load_limit_append_error(self):
    self.check_load_limit('load', append_error=True)

  def test_load_progress_result_messages(self):
    with tempfile.TemporaryDirectory() as work:
      log = Path(work) / 'load.log'
      for message in ('cannot read B.curry now', ''):
        with self.subTest(message=message):
          log.write_text('module start: A.curry\nmodule result: A.curry ' + message + '\n')
          self.assertEqual(survey.load_progress(log), (None, None))

  def test_load_limit_empty_log(self):
    self.check_load_limit('load', empty=True)

  def test_load_over_old_limit_passes(self):
    self.check_load_limit()

  def test_load_containment_before_configuration_for_both_paths(self):
    import io
    import tarfile
    from types import SimpleNamespace
    for acquisition in ('network', 'archive'):
      with self.subTest(acquisition=acquisition), tempfile.TemporaryDirectory() as work:
        root = Path(work)
        index = root / 'index'
        data = dict(name='sample', version='1.0.0', configModule='Config')
        manifest = index / 'sample/1.0.0/package.json'
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps(data))
        expected = dict(packages={'sample': dict(version='1.0.0', result='pass',
            modules={}, missing_primitives=[], resolution=[])}, index={
            'versions': {'sample': ['1.0.0']}, 'sha256': survey.index_digest(index)})
        args = SimpleNamespace(work=root / 'work', index=index, shard=0, shards=1,
                               packages=None, cypm='cypm', sprite='sprite')
        outside = root / 'outside'
        outside.write_text('untouched')
        probe = root / 'symlink-probe'
        try:
          probe.symlink_to(outside)
        except OSError:
          self.skipTest('symlinks unavailable')
        probe.unlink()
        destination = args.work / 'src/sample-1.0.0'
        def unsafe_tree():
          (destination / 'src').mkdir(parents=True)
          (destination / 'src/Config.curry').symlink_to(outside)
          (destination / 'linked-directory').symlink_to(root, target_is_directory=True)
          (destination / 'dangling').symlink_to(root / 'absent')
          os.link(outside, destination / 'hardlink')
          if hasattr(os, 'mkfifo'):
            os.mkfifo(destination / 'pipe')
        environment = {}
        if acquisition == 'archive':
          # Also check a reused destination before extraction reads or writes it.
          unsafe_tree()
          environment['SPRITE_CPM_ARCHIVES'] = str(root)
          with tarfile.open(root / 'sample-1.0.0.tar.gz', 'w:gz') as stream:
            for name, content in [('package.json', json.dumps(data)),
                                  ('src/Config.curry', 'module Config where\n')]:
              member = tarfile.TarInfo(name)
              body = content.encode()
              member.size = len(body)
              stream.addfile(member, io.BytesIO(body))
        def run(command, **kwargs):
          if 'checkout' in command:
            unsafe_tree()
            (destination / 'package.json').write_text(json.dumps(data))
          else:
            self.assertEqual(outside.read_text(), 'untouched')
            self.assertFalse((destination / 'src/Config.curry').is_symlink())
            self.assertFalse((destination / 'linked-directory').is_symlink())
            self.assertFalse((destination / 'dangling').is_symlink())
            self.assertFalse((destination / 'hardlink').exists())
            self.assertFalse((destination / 'pipe').exists())
            request = json.loads(Path(kwargs['env']['SPRITE_CPM_LOAD_CHILD']).read_text())
            Path(request['output']).write_text(json.dumps(dict(modules={}, missing_primitives=[])))
          return mock.Mock(returncode=0, stdout='', stderr='')
        with mock.patch.dict(os.environ, environment, clear=True), \
             mock.patch.object(survey.subprocess, 'run', side_effect=run):
          self.assertEqual(survey.run_loads(args, expected), 0)
        self.assertEqual(outside.read_text(), 'untouched')
        row = json.loads((args.work / 'load-results.json').read_text())['sample']
        self.assertEqual(row['acquisition'][0]['result'], 'sanitized')
        self.assertIn('src/Config.curry', row['acquisition'][0]['removed'])

  def test_load_removals_survive_archive_manifest_refusal(self):
    self.check_load_removals_after_failure('archive', filesystem_error=False)

  def test_load_removals_survive_sanitizer_error(self):
    for acquisition in ('network', 'archive'):
      with self.subTest(acquisition=acquisition):
        self.check_load_removals_after_failure(acquisition, filesystem_error=True)

  def check_load_removals_after_failure(self, acquisition, filesystem_error):
    import io
    import tarfile
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      index = root / 'index'
      data = dict(name='sample', version='1.0.0', configModule='Config')
      manifest = index / 'sample/1.0.0/package.json'
      manifest.parent.mkdir(parents=True)
      manifest.write_text(json.dumps(data))
      expected = dict(packages={'sample': dict(version='1.0.0', result='pass',
          modules={}, missing_primitives=[], resolution=[])}, index={
          'versions': {'sample': ['1.0.0']}, 'sha256': survey.index_digest(index)})
      args = SimpleNamespace(work=root / 'work', index=index, shard=0, shards=1,
                             packages=None, cypm='cypm', sprite='sprite')
      destination = args.work / 'src/sample-1.0.0'
      (destination / 'src').mkdir(parents=True)
      outside = root / 'outside'
      outside.write_text('untouched')
      link = destination / 'src/Config.curry'
      later = destination / 'src/later'
      try:
        link.symlink_to(outside)
        if filesystem_error:
          later.symlink_to(outside)
      except OSError:
        self.skipTest('symlinks unavailable')
      if not filesystem_error:
        later.write_text('untouched')
      environment = {}
      if acquisition == 'archive':
        environment['SPRITE_CPM_ARCHIVES'] = str(root)
        with tarfile.open(root / 'sample-1.0.0.tar.gz', 'w:gz') as stream:
          body = json.dumps(dict(data, version='2.0.0')).encode()
          member = tarfile.TarInfo('package.json')
          member.size = len(body)
          stream.addfile(member, io.BytesIO(body))
      removal = 'source containment: removed non-regular entry src/Config.curry'
      def report_removal(*args, **kwargs):
        # The notification follows unlink and the append to the removal list.
        # Avoid OS removal details and comparing resolved paths with aliases.
        if filesystem_error and args == (removal,):
          raise OSError('containment removal failed')
        return print(*args, **kwargs)
      with mock.patch.dict(os.environ, environment, clear=True), \
           mock.patch.object(survey.subprocess, 'run',
                             return_value=mock.Mock(returncode=0, stdout='', stderr='')) as run, \
           mock.patch.object(survey, 'print', report_removal, create=True), \
           mock.patch.object(survey, 'package_configuration') as configure:
        self.assertEqual(survey.run_loads(args, expected), 1)
      configure.assert_not_called()
      self.assertEqual(run.call_count, int(acquisition == 'network'))
      row = json.loads((args.work / 'load-results.json').read_text())['sample']
      failure = ('containment removal failed' if filesystem_error else
                 'archive manifest differs from pinned index')
      self.assertEqual(row['result'], 'infrastructure' if filesystem_error else 'exception')
      self.assertEqual(row['resolution'], [failure])
      self.assertFalse(link.is_symlink())
      self.assertEqual(outside.read_text(), 'untouched')
      if filesystem_error:
        self.assertTrue(later.is_symlink())
      self.assertEqual(row.get('acquisition'), [dict(package='sample-1.0.0',
          result='sanitized', removed=['src/Config.curry'])])
      log = (args.work / 'sample.log').read_text()
      self.assertIn(failure, log)
      self.assertIn('source containment: removed non-regular entry src/Config.curry', log)

  def test_load_closure_order_and_conflicts(self):
    leaf = {'name': 'leaf', 'version': '1.0.0'}
    dep = {'name': 'dep', 'version': '1.0.0', 'dependencies': {'leaf': '>= 1.0.0'}}
    root = {'name': 'root', 'version': '1.0.0', 'dependencies': {'dep': '>= 1.0.0'}}
    catalog = {'dep': [dep], 'leaf': [leaf]}
    closure, conflicts = survey.load_closure(root, catalog)
    self.assertEqual([d['name'] for d in closure], ['leaf', 'dep'])
    self.assertEqual(conflicts, [])
    with self.assertRaisesRegex(ValueError, 'unresolved dependency: leaf'):
      survey.load_closure(root, {'dep': [dep]})
    dep['dependencies']['base'] = '< 2.0.0'
    self.assertEqual(survey.load_closure(root, catalog)[1],
                     ['dep: base < 2.0.0 excludes 3.4.0'])

  def test_load_comparison_detects_every_kind_of_change(self):
    original = dict(version='1.0.0', result='pass', modules={'src/Main.curry': 'pass'},
                    missing_primitives=['M.external'], resolution=[])
    self.assertEqual(survey.load_comparison(dict(original, seconds=1), original), [])
    for field, replacement in [('version', '2.0.0'), ('result', 'exception'),
                               ('modules', {}), ('missing_primitives', []),
                               ('resolution', ['unresolved dependency: dep'])]:
      self.assertEqual(survey.load_comparison(dict(original, **{field: replacement}),
                                             original), [field])

  def test_load_archive_rejects_traversal_and_ignores_links(self):
    import io
    import tarfile
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      data = {'name': 'sample', 'version': '1.0.0'}
      archive = root / 'source.tar.gz'
      with tarfile.open(archive, 'w:gz') as stream:
        body = json.dumps(data).encode()
        member = tarfile.TarInfo('sample/package.json')
        member.size = len(body)
        stream.addfile(member, io.BytesIO(body))
        link = tarfile.TarInfo('sample/link')
        link.type = tarfile.SYMTYPE
        link.linkname = '../../outside'
        stream.addfile(link)
      extracted = survey.archive_source(archive, root / 'src', data)
      self.assertEqual(extracted.name, 'sample')
      self.assertFalse((extracted / 'link').exists())
      with tarfile.open(archive, 'w:gz') as stream:
        member = tarfile.TarInfo('../escaped')
        member.size = 1
        stream.addfile(member, io.BytesIO(b'x'))
      with self.assertRaisesRegex(ValueError, 'escapes'):
        survey.archive_source(archive, root / 'bad', data)
      self.assertFalse((root / 'escaped').exists())

  def test_load_configuration_has_cpm_getters(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      data = {'name': 'sample', 'version': '1.0.0', 'configModule': 'Sample.Config',
              'executable': {'name': 'sample'}}
      survey.package_configuration(data, root, ['src', 'dependency'])
      text = (root / 'src/Sample/Config.curry').read_text()
      self.assertIn('packageVersion = "1.0.0"', text)
      self.assertIn('getPackageLoadPath :: IO [String]', text)
      self.assertIn('getPackageExecutable :: IO String', text)

  def test_load_child_imports_private_modules_without_running_main(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      source = root / 'src'
      source.mkdir()
      (source / 'ISS444LoadOnly.curry').write_text(
          'module ISS444LoadOnly where\nmain = error "must not run"\n'
          'missing :: Int\nmissing external\n')
      output = root / 'result.json'
      request = root / 'request.json'
      request.write_text(json.dumps(dict(root=str(root), source_dirs=['src'],
                                        paths=[str(source)], output=str(output))))
      env = dict(os.environ, SPRITE_CPM_LOAD_CHILD=str(request), SPRITE_CPM_PATH='0')
      result = subprocess.run([sys.executable, str(ROOT / 'scripts/cpm-index-run.py')],
                              env=env, capture_output=True, text=True, timeout=60)
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      observed = json.loads(output.read_text())
      self.assertEqual(observed['modules'], {'src/ISS444LoadOnly.curry': 'pass'})
      self.assertEqual(observed['missing_primitives'], ['ISS444LoadOnly.missing'])

  def test_refused_feature_diagnostics(self):
    message = ('ERROR: CLPB.prim_neg: not supported by Sprite: PAKCS constraint solvers; '
               'they are bound to the Prolog back end of PAKCS '
               '(see https://andyjost.github.io/Sprite/Compatibility.html)')
    self.assertEqual(survey.classify(message, 1), 'unsupported feature: ' + message)
    self.assertEqual(survey.failure_set('test', message), [
        'test: class: unsupported feature', 'test: diagnostic: ' + message])

  def test_snapshot_excludes_uploads_and_rejects_changed_metadata(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      source, target = root / 'source', root / 'overlay'
      pinned = source / 'sample/1.0.0/package.json'
      pinned.parent.mkdir(parents=True)
      data = {'name': 'sample', 'version': '1.0.0',
              'compilerCompatibility': {'pakcs': '>= 3.0.0'}}
      pinned.write_text(json.dumps(data))
      original = pinned.read_bytes()
      snapshot = {'versions': {'sample': ['1.0.0']},
                  'sha256': survey.index_digest(source)}
      upload = source / 'sample/1.1.0/package.json'
      upload.parent.mkdir(parents=True)
      upload.write_text(json.dumps({'name': 'sample', 'version': '1.1.0',
          'compilerCompatibility': {'future': 'a future constraint syntax'}}))
      survey.overlay.overlay(source, target, snapshot)
      self.assertFalse((target / 'sample/1.1.0').exists())
      self.assertEqual(pinned.read_bytes(), original)
      with closing(sqlite3.connect(target / 'REPOSITORY_CACHE.db')) as connection:
        self.assertEqual(connection.execute('SELECT count(*) FROM IndexEntry').fetchone(), (1,))
      data['synopsis'] = 'Changed pinned metadata'
      pinned.write_text(json.dumps(data))
      with self.assertRaisesRegex(ValueError, 'snapshot manifest digest'):
        survey.overlay.overlay(source, target, snapshot)

  def test_framework_preparation_preserves_properties(self):
    with tempfile.TemporaryDirectory() as work:
      home = Path(work)
      project = home / 'framework'
      (project / 'src').mkdir(parents=True)
      manifest = project / 'package.json'
      manifest.write_text(json.dumps({'name': 'currycheck', 'version': '4.0.0'}))
      source = project / 'src/CurryCheck.curry'
      source.write_text(framework.BEFORE + '\n' + framework.TYPE_BEFORE + '\npropertyBody = True\n')
      with mock.patch.dict(os.environ, HOME=str(home)):
        self.assertTrue(framework.prepare(project))
        self.assertIn('curryCompiler == "sprite"', source.read_text())
        self.assertTrue(source.read_text().endswith('\npropertyBody = True\n'))
        self.assertFalse(framework.prepare(project))
        before = source.read_bytes()
        manifest.write_text(json.dumps({'name': 'currycheck', 'version': '4.1.0'}))
        with self.assertRaisesRegex(ValueError, 'pinned CurryCheck'):
          framework.prepare(project)
        self.assertEqual(source.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, 'private CPM home'):
          framework.prepare(home.parent / 'outside')

  def test_incomplete_expectations_fail_before_running_packages(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      expected = root / 'expected.json'
      expected.write_text(json.dumps({'complete': False, 'packages': {}}))
      result = subprocess.run([sys.executable, str(ROOT / 'scripts/cpm-index-run.py'),
          '--expected', str(expected), '--cypm', 'unused', '--sprite', 'unused',
          '--index', str(root), '--work', str(root / 'uncreated')],
          text=True, capture_output=True)
      self.assertEqual(result.returncode, 2, result.stderr)
      self.assertIn('expected results are incomplete', result.stderr)
      self.assertFalse((root / 'uncreated').exists())

  def test_selection_and_missing_pin(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      for ver, base, suite in [('1.0.0', '>= 3.0.0', True),
                                ('2.0.0', '>= 4.0.0', True),
                                ('1.1.0', '>= 3.0.0', False)]:
        directory = root / 'sample' / ver
        directory.mkdir(parents=True)
        (directory / 'package.json').write_text(json.dumps({
            'name': 'sample', 'version': ver, 'testsuite': suite,
            'dependencies': {'base': base}}))
      self.assertEqual(survey.select_packages(root)[0]['version'], '1.0.0')
      expected = {'packages': {'sample': {'version': '1.0.0', 'result': 'pass'}}}
      self.assertEqual(survey.select_packages(root, expected)[0]['version'], '1.0.0')
      expected['packages']['sample']['version'] = '9.0.0'
      with self.assertRaisesRegex(ValueError, 'pinned versions missing'):
        survey.select_packages(root, expected)

  def test_comparison_does_not_bless_regressions(self):
    expected = {'packages': {
        'good': {'version': '1.0.0', 'result': 'pass'},
        'upstream': {'version': '1.0.0', 'result': 'exception',
                     'reason': 'fails under PAKCS 3.10.0 too'}}}
    rows = [{'package': name, 'version': '1.0.0', 'result': result}
            for name, result in [('good', 'timeout'), ('upstream', 'pass')]]
    failures, improvements = survey.compare(rows, expected)
    self.assertEqual(failures, ['good: timeout'])
    self.assertEqual(improvements, ['upstream: exception now passes'])
    rows[0].update(version='2.0.0', result='pass')
    self.assertEqual(survey.compare(rows, expected)[0], ['good: wrong pinned version'])

  def test_compilation_is_not_property_execution(self):
    self.assertTrue(survey.classify('No tests, just compiling', 0).startswith('Sprite error:'))
    self.assertEqual(survey.classify('OK', 124), 'timeout')
    self.assertTrue(survey.classify('prop: FAILED!', 1).startswith('test failure:'))
    self.assertEqual(survey.property_results('prop: OK\nother: FAILED!\n'), (1, 1))
    self.assertEqual(survey.property_results(
        'prop: EXECUTION FAILURE:\nfail error: IO action failed\n'), (0, 1))
    self.assertEqual(survey.property_results('Compiling Main\n'), ('not run', 'not run'))
    self.assertIn('std::bad_alloc', survey.classify('what(): std::bad_alloc', 134))
    self.assertEqual(survey.classify('*** Evaluation suspended!', 1),
                     'Sprite error: *** Evaluation suspended!')

  def test_open_issue_allows_only_the_recorded_failure(self):
    pin = {'version': '1.0.0', 'result': 'open', 'issue': '#TBD',
           'reason': 'Command primitive absent', 'failure_class': 'missing external',
           'failure_set': survey.failure_set('test', 'missing external: prim_command',
                                              outcome='missing external: prim_command')}
    expected = {'packages': {'sample': pin}}
    row = {'package': 'sample', 'version': '1.0.0',
           'result': 'missing external: prim_command'}
    row['failure_set'] = pin['failure_set']
    self.assertEqual(survey.compare([row], expected), ([], []))
    for result in ('timeout',
                   'missing external: another_primitive'):
      row['result'] = result
      row['failure_set'] = survey.failure_set('test', result, outcome=result)
      self.assertEqual(len(survey.compare([row], expected)[0]), 1)
    row['result'] = 'pass'
    self.assertEqual(survey.compare([row], expected),
                     ([], ['sample: open now passes']))

  def test_complete_failure_sets_and_improvements(self):
    original = ('first (module Sample, line 1): EXECUTION FAILURE:\n'
                'error: A.one: not implemented\n'
                'second (module Sample, line 2): EXECUTION FAILURE:\n'
                'error: A.two: not implemented\n')
    baseline = survey.failure_set('test', original)
    self.assertTrue(any('A.one' in f for f in baseline))
    self.assertTrue(any('A.two' in f for f in baseline))
    for kind in ('exception', 'open'):
      pin = {'version': '1.0.0', 'result': kind, 'failure_set': baseline}
      expected = {'packages': {'sample': pin}}
      row = {'package': 'sample', 'version': '1.0.0', 'result': 'missing external'}
      row['failure_set'] = survey.failure_set('test', original.replace('line 1', 'line 99'))
      self.assertEqual(survey.compare([row], expected), ([], []))
      for output, code in [(original + 'extra: FAILED!\n', 1),
                           ('error: A.three: not implemented', 1),
                           ('Segmentation fault', 139), ('', 124)]:
        row['failure_set'] = survey.failure_set('test', output, code)
        self.assertTrue(survey.compare([row], expected)[0])
      row['failure_set'] = survey.failure_set('test', original.split('second')[0])
      self.assertEqual(survey.compare([row], expected), ([], ['sample: failure set shrank']))
      row['result'] = 'pass'
      self.assertEqual(survey.compare([row], expected), ([], ['sample: ' + kind + ' now passes']))

  def test_compiler_diagnostic_blocks_keep_distinct_messages(self):
    first = "Sample.curry:10:7 Error:\n    Unexpected token `class'\n"
    second = "Sample.curry:20:7 Error:\n    Unexpected token `where'\n"
    baseline = survey.failure_set('test', first)
    both = survey.failure_set('test', first + '\n' + second)
    diagnostics = [f for f in both if ': diagnostic: ' in f]
    self.assertEqual(len(diagnostics), 2)
    self.assertTrue(any("Unexpected token `class'" in f for f in diagnostics))
    self.assertTrue(any("Unexpected token `where'" in f for f in diagnostics))
    expected = {'packages': {'sample': {'version': '1', 'result': 'exception',
                                       'failure_set': baseline}}}
    row = {'package': 'sample', 'version': '1', 'result': 'frontend',
           'failure_set': survey.failure_set('test', second)}
    self.assertTrue(survey.compare([row], expected)[0])
    self.assertEqual(baseline, survey.failure_set('test', first.replace('10:7', '99:2')))
    self.assertNotEqual(baseline, survey.failure_set('test', first.replace('Sample', 'Other')))

  def test_compiler_blocks_keep_unindented_and_multiline_messages(self):
    output = ("Sample.curry:10:7 Error:\nUnexpected token `class'\n"
              "    Expected a declaration\n\n"
              "Sample.curry:20:7 Error:\nUnexpected token `where'\n"
              "    Expected an expression\n")
    diagnostics = [f for f in survey.failure_set('test', output)
                   if ': diagnostic: ' in f]
    self.assertEqual(len(diagnostics), 2)
    self.assertTrue(any("`class' Expected a declaration" in f for f in diagnostics))
    self.assertTrue(any("`where' Expected an expression" in f for f in diagnostics))
    self.assertEqual(survey.normalize_failure('/build/Sample.curry:10:7 Error:'),
                     survey.normalize_failure(r'C:\build\Sample.curry:99:2 Error:'))

  def test_sanitized_and_live_source_paths_have_identical_members(self):
    forms = ['/build/package/src/Nested/Sample.curry',
             '<scratch>/package/src/Nested/Sample.curry',
             '<path>Sample.curry', '<scratch><path>Sample.curry',
             '<worktree>/src/Nested/Sample.curry', 'src/Nested/Sample.curry',
             r'C:\build\package\Sample.curry']
    for filename in ('Sample', 'TEST123', 'MAIN42'):
      expected = survey.failure_set('test', filename + '.curry:10:7 Error: Unexpected token')
      normalized = 'Sample' if filename == 'Sample' else '<generated>'
      for form in forms:
        path = form.replace('Sample', filename)
        with self.subTest(path=path):
          output = "Analyzing module 'Nested.Sample'\n" + path + ':10:7 Error: Unexpected token'
          self.assertEqual(survey.failure_set('test', output), expected)
          for quote in ("'", '"'):
            self.assertEqual(
                survey.normalize_failure('Source file ' + quote + path + quote + ' not found'),
                'Source file ' + quote + normalized + '.curry' + quote + ' not found')

  def test_acquisition_retries_with_healthy_index_and_reports_infrastructure(self):
    url = 'https://example.org/package.tar.gz'
    failed = mock.Mock(returncode=22, stdout=url, stderr='curl: (22) HTTP error')
    passed = mock.Mock(returncode=0, stdout='ready', stderr='')
    for results, attempts in [([failed, passed], 2), ([failed] * 3, 3)]:
      with mock.patch.object(survey.subprocess, 'run', side_effect=results) as run, \
           mock.patch.object(survey, 'wait_for_proxy', return_value=False), \
           mock.patch.object(survey.time, 'sleep'):
        result = survey.acquisition(['download'], 'sample')
        self.assertIs(result, results[-1])
        self.assertEqual(run.call_count, attempts)
    row = {'package': 'sample', 'version': '1.0.0', 'result': 'network: ' + url}
    for kind in ('pass', 'open', 'exception'):
      expected = {'packages': {'sample': {'version': '1.0.0', 'result': kind}}}
      self.assertEqual(survey.compare([row], expected), ([], []))
      self.assertEqual(survey.comparison_status([row], expected), 2)
    with mock.patch.object(sys, 'argv', ['survey', '--acquire', 'download']), \
         mock.patch.object(survey, 'acquisition', return_value=failed):
      self.assertEqual(survey.main(), 2)

  def test_workflow_validates_framework_without_open_reproducers(self):
    import re
    import unittest
    workflow = (ROOT / '.github/workflows/cpm-index.yml').read_text()
    step = workflow.split('name: Verify quantified properties run on Sprite', 1)[1]
    step = step.split('      - name:', 1)[0]
    self.assertNotIn('./run_tests -j 1 unit_cpm_search.py', step)
    targets = re.findall(r'unit_cpm_search\.[A-Za-z_.]+', step)
    self.assertTrue(targets)
    suite = unittest.defaultTestLoader.loadTestsFromNames(targets)
    for group in suite:
      for test in group:
        method = getattr(test, test._testMethodName)
        self.assertFalse(getattr(method, '__unittest_expecting_failure__', False))
    self.assertEqual(suite.countTestCases(), 1)

  @cytest.posix_only('CPM package scripts locate companions beside CURRYBIN')
  def test_workflow_compiler_has_working_cleanup_companion(self):
    import re
    from curry import config
    workflows = sorted(path for path in (ROOT / '.github/workflows').iterdir()
                       if path.suffix in ('.yml', '.yaml'))
    compilers = {compiler for workflow in workflows for compiler in re.findall(
        r'(?:CURRYBIN=|--sprite\s+)"?\$GITHUB_WORKSPACE/([^"\s]+)',
        workflow.read_text())}
    self.assertTrue(compilers)
    for relative in sorted(compilers):
      with self.subTest(compiler=relative), tempfile.TemporaryDirectory() as work:
        # runcurry's test.sh uses dirname(realpath(CURRYBIN))/cleancurry.
        compiler = Path(config.installed_path(*Path(relative).parts[1:])).resolve()
        cleaner = compiler.with_name('cleancurry')
        self.assertTrue(cleaner.is_file(), 'missing companion for ' + relative)
        root = Path(work)
        source = root / 'Main.curry'
        source.write_text('main = True\n')
        products = root / '.curry' / config.intermediate_subdir()
        products.mkdir(parents=True)
        (products / 'Main.icy').write_text('stale product\n')
        result = subprocess.run([str(cleaner)], cwd=root,
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(products.exists())
        self.assertEqual(source.read_text(), 'main = True\n')

  def test_network_retains_source_url(self):
    self.assertEqual(survey.classify('curl: (7) Failed to connect\nRecovered from cache', 0), 'pass')
    url = 'https://example.org/package.tar.gz'
    self.assertEqual(survey.classify(url + '\ncurl: (28) Connection timed out', 1),
                     'network: ' + url)
    kiel = 'https://www.informatik.uni-kiel.de/package.tar.gz'
    self.assertEqual(survey.classify('Downloading ' + kiel, 124), 'network: ' + kiel)

  def test_proxy_outage_is_polled_and_recovered(self):
    with mock.patch.object(survey.subprocess, 'run') as run, \
         mock.patch.object(survey.time, 'sleep') as sleep:
      run.side_effect = [mock.Mock(returncode=7), mock.Mock(returncode=7),
                         mock.Mock(returncode=0)]
      self.assertTrue(survey.wait_for_proxy())
      self.assertEqual(sleep.call_args_list, [mock.call(60), mock.call(60)])
      run.side_effect = None
      run.return_value.returncode = 0
      sleep.reset_mock()
      self.assertFalse(survey.wait_for_proxy())
      sleep.assert_not_called()
      run.return_value.returncode = 7
      with self.assertRaisesRegex(ConnectionError, 'thirty minutes'):
        survey.wait_for_proxy()
      self.assertEqual(sleep.call_count, 30)

  def test_snapshot_is_stable_and_covers_manifest_bytes(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      manifest = root / 'package.json'
      manifest.write_text('{}\n')
      digest = survey.index_digest(root)
      (root / 'REPOSITORY_CACHE.db').write_bytes(b'ignored')
      self.assertEqual(survey.index_digest(root), digest)
      manifest.write_text('{"name":"sample"}\n')
      self.assertNotEqual(survey.index_digest(root), digest)

  @cytest.posix_only('the survey uses timeout and prlimit')
  def test_pinned_run_fails_and_records_oracle(self):
    with tempfile.TemporaryDirectory() as work:
      root = Path(work)
      home = root / 'home'
      home.mkdir()
      index = root / 'index' / 'sample' / '1.0.0'
      index.mkdir(parents=True)
      (index / 'package.json').write_text(json.dumps({
          'name': 'sample', 'version': '1.0.0', 'testsuite': [{'modules': ['Main']}],
          'executable': {'name': 'sample-tool', 'main': 'Main'}}))
      expected = root / 'expected.json'
      expected.write_text(json.dumps({'packages': {
          'sample': {'version': '1.0.0', 'result': 'pass'}}}))
      cypm = root / 'cypm'
      cypm.write_text('#!' + sys.executable + '\n' + '''
import json, os, pathlib, sys
args = sys.argv[1:]
if 'install' in args and os.environ.get('FAKE_DOWNLOAD_FAILURES') and not any(a.startswith('BININSTALLPATH=') for a in args):
    counter = pathlib.Path.cwd() / 'attempts'
    count = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(count))
    if count <= int(os.environ['FAKE_DOWNLOAD_FAILURES']):
        print('https://example.org/sample.tar.gz')
        print('curl: (22) HTTP error')
        sys.exit(1)
if 'checkout' in args:
    target = pathlib.Path(args[args.index('-o') + 1])
    target.mkdir()
    (target / 'package.json').write_text('{"name":"sample","version":"1.0.0"}')
elif 'install' in args:
    destination = next((a.split('=', 1)[1] for a in args if a.startswith('BININSTALLPATH=')), None)
    if destination:
        (pathlib.Path(destination) / 'sample-tool').write_text('oracle')
elif 'test' in args:
    if (pathlib.Path(os.environ['PATH'].split(os.pathsep)[0]) / 'sample-tool').exists():
        print('prop: OK')
    else:
        print('prop: FAILED!')
        sys.exit(1)
''')
      cypm.chmod(0o755)
      # The test driver already imposes a smaller hard address-space cap.
      # Check the requested survey cap without trying to raise that hard cap.
      limiter = root / 'prlimit'
      limiter.write_text('#!/bin/sh\n[ "$1" = --as=8000000000 ] || exit 9\nshift\nexec "$@"\n')
      limiter.chmod(0o755)
      result = subprocess.run([sys.executable, str(ROOT / 'scripts/cpm-index-run.py'),
          '--cypm', str(cypm), '--sprite', sys.executable,
          '--index', str(root / 'index'), '--work', str(home / 'work'),
          '--csv', str(root / 'results.csv'), '--expected', str(expected),
          '--pakcs', sys.executable, '--pakcs-checker', str(root / 'oracle')],
          env=dict(os.environ, HOME=str(home), PATH=str(root) + os.pathsep + os.environ['PATH']),
          capture_output=True, text=True)
      self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
      self.assertIn('1 regressions', result.stdout)
      with (root / 'results.csv').open() as stream:
        row, = list(csv.DictReader(stream))
      self.assertEqual(row['pakcs_result'], 'pass', str(row) + result.stdout +
                       (home / 'work/sample.log').read_text())
      self.assertEqual(row['pakcs_properties_passed'], '1')
      self.assertEqual(row['properties_failed'], '1')
      self.assertIn('PAKCS test\nprop: OK', (home / 'work/sample.log').read_text())
      self.assertIn('PAKCS isolated install', (home / 'work/sample.log').read_text())
      before = (root / 'results.csv').read_bytes()
      (home / 'work/STOP').touch()
      stopped = subprocess.run(result.args, env=dict(os.environ, HOME=str(home)),
                               capture_output=True, text=True)
      self.assertEqual(stopped.returncode, 130, stopped.stdout + stopped.stderr)
      self.assertIn('Stopped between packages', stopped.stdout)
      self.assertEqual((root / 'results.csv').read_bytes(), before)
      (home / 'work/STOP').unlink()
      row['result'] = 'not run: survey stopped'
      with (root / 'results.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(row))
        writer.writeheader()
        writer.writerow(row)
      resumed = subprocess.run([*result.args, '--resume'],
          env=dict(os.environ, HOME=str(home), PATH=str(root) + os.pathsep + os.environ['PATH']),
          capture_output=True, text=True)
      self.assertEqual(resumed.returncode, 1, resumed.stdout + resumed.stderr)
      with (root / 'results.csv').open() as stream:
        retried, = list(csv.DictReader(stream))
      self.assertTrue(retried['result'].startswith('test failure:'), retried)

      curl = root / 'curl'
      curl.write_text('#!/bin/sh\nexit 0\n')
      curl.chmod(0o755)
      for failures, attempts, code in [(1, 2, 1), (9, 3, 2)]:
        (home / 'work/sample/attempts').unlink(missing_ok=True)
        network = subprocess.run(result.args, env=dict(os.environ, HOME=str(home),
            PATH=str(root) + os.pathsep + os.environ['PATH'],
            FAKE_DOWNLOAD_FAILURES=str(failures)), capture_output=True, text=True)
        self.assertEqual(network.returncode, code, network.stdout + network.stderr)
        self.assertEqual((home / 'work/sample/attempts').read_text(), str(attempts))
        if code == 2:
          self.assertIn('0 regressions, 1 infrastructure failures', network.stdout)
          self.assertIn('sample: network: https://example.org/sample.tar.gz', network.stdout)
