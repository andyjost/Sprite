'''Issue #340: importing a module visits only relevant loaded generations.'''
import cytest # from ./lib; must be first
import curry, pathlib, shutil, tempfile, unittest
from unittest import mock
from curry.objects.handle import getHandle
from curry.toolchain import _findcurry
from curry.utility.locking import native_metadata


class TestIssue340(cytest.TestCase):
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
      unlink(interp.import_('Consumer340'))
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
