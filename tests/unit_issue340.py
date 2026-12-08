'''Issue #340: importing a module visits only relevant loaded generations.'''
import cytest # from ./lib; must be first
import curry, json, pathlib, shutil, tempfile, unittest
from contextlib import contextmanager
from unittest import mock
from curry.objects.handle import getHandle
from curry.toolchain import _findcurry
from curry.utility.locking import native_metadata


class TestIssue340(cytest.TestCase):
  @contextmanager
  def inherited_receipt(self):
    interp = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    interp.import_('Prelude')
    with tempfile.TemporaryDirectory() as directory:
      root = pathlib.Path(directory)
      snapshot = root / 'snapshot' / 'Prelude.curry'
      snapshot.parent.mkdir()
      installed = curry.config.installed_path('curry', 'lib', 'Prelude.curry')
      shutil.copyfile(installed, snapshot)
      (root / 'Receipt340.curry').write_text(
          'module Receipt340 where\nanswer :: Int\nanswer = 1\n', encoding='ascii')
      interp.path.insert(0, directory)
      with _findcurry.loader_inputs():
        _findcurry.record_loader_input('Prelude', snapshot, installed)
        module = interp.import_('Receipt340')
      yield interp, str(snapshot), module

  def test_shared_receipt_work_is_independent_of_holders(self):
    self.check_shared_receipt_work(cold=False)

  def test_cold_shared_receipt_work_is_independent_of_holders(self):
    # Force front-end translation even when another file warmed the cache.
    with mock.patch.object(curry.cache, 'icurry_cache_enabled', return_value=False):
      self.check_shared_receipt_work(cold=True)

  def check_shared_receipt_work(self, cold):
    with self.inherited_receipt() as (interp, snapshot, first):
      snapshot = str(pathlib.Path(snapshot).resolve())
      root = pathlib.Path(snapshot).parent.parent
      visits, assignments, all_visits = [], [], []
      selecting_receipt = False
      index = interp._generation_index
      original_receipt = index.receipt
      def receipt(path, modules):
        nonlocal selecting_receipt
        selecting_receipt = True
        try:
          return original_receipt(path, modules)
        finally:
          selecting_receipt = False

      class Registry(dict):
        def get(self, name, default=None):
          if name.startswith('Receipt340'):
            all_visits.append(name)
            if selecting_receipt:
              visits.append(name)
          return super().get(name, default)

        def copy(self):
          return Registry(self)

      class Inputs(_findcurry._LoaderInputs):
        def __setitem__(self, path, record):
          if path == snapshot:
            assignments.append(path)
          super().__setitem__(path, record)

      interp._modules = Registry(interp._modules)
      counts, total_counts = [], []
      for target in (4, 40):
        for number in range(len([n for n in interp.modules
            if n.startswith('Receipt340')]), target):
          name = 'Receipt340_%d' % number
          (root / (name + '.curry')).write_text(
              'module %s where\nanswer :: Int\nanswer = 1\n' % name,
              encoding='ascii')
          holder = interp.import_(name)
          self.assertTrue(_findcurry.is_loader_snapshot('Prelude', snapshot,
              getHandle(holder).icurry._loaded_generation.inputs))
        name = 'Consumer340_%d' % target
        (root / (name + '.curry')).write_text(
            'module %s where\nanswer :: Int\nanswer = 2\n' % name,
            encoding='ascii')
        # Compilation need not add a receipt: both cold and warm holders
        # share precisely this one path and record. Check the premise.
        self.assertEqual(set(index.receipts), {snapshot})
        records = index.receipts[snapshot]
        self.assertEqual(len(records), 1)
        self.assertEqual(sum(name.startswith('Receipt340')
            for name in next(iter(records.values()))), target)
        visits.clear()
        all_visits.clear()
        assignments.clear()
        with mock.patch.object(index, 'receipt', receipt), \
            mock.patch.object(_findcurry, '_LoaderInputs', Inputs):
          consumer = interp.import_(name)
        counts.append((len(visits), len(assignments)))
        total_counts.append(len(all_visits))
        native_metadata(getHandle(consumer).unlink)(interp)
      print('shared receipt holder visits/assignments:', counts)
      self.assertEqual(counts, [(1, 1), (1, 1)])
      print('all holder lookups (cold=%s):' % cold, total_counts)
      return total_counts

  @unittest.expectedFailure
  def test_cold_import_lookups_do_not_grow_with_holders(self):
    # Two interface views consult every loaded module during a translation
    # (#391); the selection of the receipt, checked above, does not.
    with mock.patch.object(curry.cache, 'icurry_cache_enabled', return_value=False):
      total_counts = self.check_shared_receipt_work(cold=True)
    self.assertEqual(total_counts[0], total_counts[1], total_counts)

  def test_retained_name_receipt_work_is_independent_of_holders(self):
    with self.inherited_receipt() as (interp, snapshot, first):
      root = pathlib.Path(snapshot).parent.parent
      path = str(pathlib.Path(snapshot).resolve())
      generation = getHandle(first).icurry._loaded_generation
      receipt = tuple(sorted(generation.inputs[path].items()))
      index = interp._generation_index
      visits = []
      class Owners(dict):
        def items(self):
          for name, refs in super().items():
            visits.append(name)
            yield name, refs

      counts = []
      module = first
      for target in (4, 40):
        for number in range(len([n for n in interp.modules
            if n.startswith('Receipt340')]), target):
          name = 'Receipt340_%d' % number
          (root / (name + '.curry')).write_text(
              'module %s where\nanswer :: Int\nanswer = 1\n' % name,
              encoding='ascii')
          holder = interp.import_(name)
          self.assertTrue(_findcurry.is_loader_snapshot('Prelude', snapshot,
              getHandle(holder).icurry._loaded_generation.inputs))
        owners = index.receipts[path][receipt]
        self.assertEqual(len(owners), target)
        order = tuple(owners)
        index.receipts[path][receipt] = Owners(owners)
        native_metadata(getHandle(module).unlink)(interp)
        visits.clear()
        module = interp.import_('Receipt340')
        counts.append(len(visits))
        replacement = getHandle(module).icurry._loaded_generation
        self.assertIsNot(replacement, generation)
        self.assertTrue(_findcurry.is_loader_snapshot('Prelude', snapshot,
            replacement.inputs))
        owners = index.receipts[path][receipt]
        self.assertEqual(tuple(owners), order)
        self.assertIn(id(generation), owners['Receipt340'])
        self.assertIn(id(replacement), owners['Receipt340'])
      print('retained name receipt owner visits:', counts)
      self.assertEqual(counts, [0, 0])

  def test_copied_scope_keeps_inherited_receipt(self):
    with self.inherited_receipt() as (interp, snapshot, module):
      with _findcurry.loader_inputs(interp=interp) as inherited:
        with _findcurry.loader_inputs(records=inherited):
          self.assertTrue(_findcurry.is_loader_snapshot('Prelude', snapshot))

  def test_generation_capture_exports_inherited_receipt(self):
    with self.inherited_receipt() as (interp, snapshot, module):
      with _findcurry.loader_inputs(interp=interp):
        _findcurry.capture_generation(module, interp)
      records = getHandle(module).icurry._loaded_generation.inputs
      self.assertTrue(_findcurry.is_loader_snapshot('Prelude', snapshot, records))

  def test_make_job_exports_inherited_receipt(self):
    from curry.tools.make import Job
    with self.inherited_receipt() as (interp, snapshot, module):
      with _findcurry.loader_inputs(interp=interp):
        records = Job('Receipt340', getHandle(module).icurry.filename).loader_inputs
      self.assertTrue(_findcurry.is_loader_snapshot('Prelude', snapshot, records))

  def test_tiered_environment_exports_inherited_receipt(self):
    from curry.backends.cxx import msvc, tiered
    with self.inherited_receipt() as (interp, snapshot, module):
      with _findcurry.loader_inputs(interp=interp):
        with mock.patch.object(msvc, 'environment', return_value={}):
          env = dict(item.split('=', 1) for item in tiered._environment(interp))
      records = json.loads(env['_SPRITE_LOADER_INPUTS'])
      self.assertTrue(_findcurry.is_loader_snapshot('Prelude', snapshot, records))

  def test_import_work_does_not_visit_unrelated_modules(self):
    interp = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    visits = []
    class Registry(dict):
      def get(self, name, default=None):
        visits.append(name)
        return super().get(name, default)

      def copy(self):
        return Registry(self)

    interp._modules = Registry(interp._modules)
    with tempfile.TemporaryDirectory() as directory:
      path = pathlib.Path(directory) / 'Consumer340.curry'
      path.write_text('module Consumer340 where\nimport Data.List\n'
          'import Data.Maybe\nanswer :: Int\n'
          'answer = length (catMaybes [Just True, Nothing])\n', encoding='ascii')
      interp.path.insert(0, directory)
      def unlink(module):
        native_metadata(getHandle(module).unlink)(interp)
      # Retain the previous generation at both sizes: weak index cleanup
      # must not make the first import differ from the later warm import.
      module = interp.import_('Consumer340')
      unlink(module)
      counts = []
      registry_counts = []
      for target in (30, 300):
        while len(interp.modules) < target:
          interp.import_(curry.icurry.IModule('Filler340_%d' % len(interp.modules), [], [], []))
        with mock.patch.object(_findcurry, 'loaded_generation',
            wraps=_findcurry.loaded_generation) as lookup:
          visits.clear()
          module = interp.import_('Consumer340')
          counts.append(lookup.call_count)
          registry_counts.append(len(visits))
        unlink(module)
      print('import generation/registry lookups:', counts, registry_counts)
      self.assertEqual(counts[0], counts[1], counts)
      self.assertEqual(registry_counts[0], registry_counts[1], registry_counts)

  def test_nested_receipt_scope_and_unlink(self):
    interp = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    interp.import_('Prelude')
    with tempfile.TemporaryDirectory() as directory:
      root = pathlib.Path(directory)
      snapshot = root / 'snapshot' / 'Prelude.curry'
      snapshot.parent.mkdir()
      installed = curry.config.installed_path('curry', 'lib', 'Prelude.curry')
      shutil.copyfile(installed, snapshot)
      (root / 'Owner340.curry').write_text(
          'module Owner340 where\nanswer :: Int\nanswer = 1\n', encoding='ascii')
      interp.path.insert(0, directory)
      with _findcurry.loader_inputs():
        _findcurry.record_loader_input('Prelude', snapshot, installed)
        module = interp.import_('Owner340')
      with _findcurry.loader_inputs():
        with _findcurry.loader_inputs(interp=interp):
          self.assertTrue(_findcurry.is_loader_snapshot('Prelude', str(snapshot)))
      with _findcurry.loader_inputs(interp=interp):
        native_metadata(getHandle(module).unlink)(interp)
        with _findcurry.loader_inputs(interp=interp):
          self.assertTrue(_findcurry.is_loader_snapshot('Prelude', str(snapshot)))
      with _findcurry.loader_inputs(interp=interp):
        self.assertFalse(_findcurry.is_loader_snapshot('Prelude', str(snapshot)))


if __name__ == '__main__':
  unittest.main()
