"""Landing path classification; runnable without a staged installation."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / '.github/scripts/ci-tier.py'
spec = importlib.util.spec_from_file_location('ci_tier', SCRIPT)
ci_tier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_tier)


class TestTier(unittest.TestCase):
    def check_paths(self, tier, paths):
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(ci_tier.classify([path]), tier)

    def test_preserves_docs_route_even_in_platform_directories(self):
        self.check_paths('docs', ['docs/source/REPL.rst', 'docs/Makefile',
                                 'docs/source/conf.py', 'README.pypi.md',
                                 'AGENTS.md', 'src/curryrt/design.md', 'notes.rst'])

    def test_local(self):
        self.check_paths('local', ['tests/unit_issue184.py', 'tests/func_expr.py',
            'tests/data/curry/Foo.curry', 'examples/one/go.py',
            'tests/data/sample.txt', 'tests/README', 'curry/lib/Data/List.curry'])

    def test_platform_boundaries(self):
        self.check_paths('platform', ['src/curryrt/tiered.hpp',
            'src/python/backends/cxx/curryrtbindings/module.cpp',
            'src/python/backends/cxx/llvmjit.py', 'src/python/config.py',
            'src/python/toolchain/_productlock.py', 'src/python/utility/procfork.py',
            'src/python/utility/windowsjob.py', 'src/python/utility/encoding.py',
            'src/python/tools/make.py', 'src/python/interpreter/loadsave.py',
            'src/python/typecheck/builder.py', 'src/python/utility/strings.py',
            'src/python/toolchain/flat2icurry/compiler.py',
            'src/python/tools/repl/repl.py', 'src/python/__init__.pyi',
            'src/python/py.typed', 'src/new-area/notes.txt', 'src/export/curry',
            'CMakeLists.txt', 'Makefile', 'pyproject.toml', 'VERSION',
            'getsprite', '.gitattributes', 'extern/pybind11', '.gitmodules',
            'conda/recipe.yaml', 'frontend/setup.py',
            '.github/workflows/windows.yml', '.github/scripts/ci-tier.py',
            'scripts/build-package.py', 'tests/run_tests.py', 'tests/run_tests',
            'tests/lib/testrunner/selection.py', 'tests/lib/unit_helper.py',
            'tests/manifest.json', 'tests/update_manifest.py', 'tests/oracle',
            'scripts/update-manifest.py',
            'curry/lib/.curry/sprite-pakcs-3.10.0/Prelude.icy',
            'curry/lib/Data/.curry/sprite-pakcs-3.10.0/List.fint'])

    def test_review_platform_regressions(self):
        self.check_paths('platform', [
            'src/python/interpreter/session.py',
            'src/python/toolchain/flat2icurry/flatcurry.py',
            'src/python/cache.py', 'src/python/interpreter/stats.py',
            'src/python/__init__.py', 'src/python/tools/repl/commands.py',
            'src/python/utility/__init__.py', 'src/python/utility/curryname.py',
            'src/python/toolchain/flat2icurry/interfaces.py',
            'src/python/typecheck/sigtable.py'])

    def test_local_allowlist_does_not_cover_nearby_paths(self):
        self.check_paths('platform', [
            'tests/units.py', 'tests/unit_test.sh', 'tests/func_test.so',
            'tests/dataset/tool.py', 'examples-extra/demo.py',
            'curry/lib/Data/List.fint', 'curry/other.curry',
            'notes.txt', 'requirements.txt', 'LICENSE'])

    def test_unknown_and_malformed_fail_closed(self):
        self.check_paths('platform', ['new-area/code.py', 'tests/new_driver.py',
            'src/python/new_binary.so', '', '/docs/a.md', '../docs/a.md',
            './docs/a.md', 'docs//a.md', 'docs\\a.md'])
        self.assertEqual(ci_tier.classify([]), 'platform')

    def test_mixed_change_and_renamed_paths(self):
        self.assertEqual(ci_tier.classify(['README.md', 'tests/unit_issue184.py']), 'local')
        self.assertEqual(ci_tier.classify(['src/python/typecheck/builder.py',
            'src/python/backends/cxx/builder.py']), 'platform')
        self.assertEqual(ci_tier.classify(['curry/lib/Data/List.curry',
            'curry/lib/Data/.curry/sprite-pakcs-3.10.0/List.icy']), 'platform')

    def test_cli_inputs(self):
        cases = [([], '', 'platform'), ([], 'docs/source/REPL.rst\n', 'docs'),
            ([], 'README.md\nunknown\n', 'platform'),
            (['--null'], 'docs/a\nb.rst\0', 'docs'),
            (['--null'], 'tests/unit_issue184.py\0README.md\0', 'local'),
            (['src/curryrt/tiered.hpp'], '', 'platform'),
            (['--null'], 'examples/a b.py\0tests/lib/runner.py\0', 'platform')]
        for args, data, tier in cases:
            with self.subTest(args=args, data=data):
                result = subprocess.run([sys.executable, str(SCRIPT), *args],
                    input=data, text=True, capture_output=True, check=True)
                self.assertEqual(result.stdout, tier + '\n')

    def test_cli_rejects_invalid_arguments(self):
        for args in (['--null', 'README.md'], ['--unknown-option'], ['--help']):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(SCRIPT), *args],
                    input='', text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')

    def test_cli_rejects_invalid_classifier_output(self):
        with patch.object(ci_tier, 'classify', return_value='unexpected'), \
                patch('sys.stdout') as stdout, patch('sys.stderr'):
            with self.assertRaises(SystemExit) as caught:
                ci_tier.main(['README.md'])
            self.assertNotEqual(caught.exception.code, 0)
            stdout.write.assert_not_called()


if __name__ == '__main__':
    unittest.main()
