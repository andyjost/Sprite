'''Pinned coreutils installation and the Intel macOS workflow cache contract.'''
import cytest # from ./lib; must be first
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / '.github/scripts/install-coreutils-macos.sh'
VERSION = '9.12'
DIGEST = 'a480198559733e9b3da999e90543ac6f888a2caa544d8d664c5a1f17e528e210'


@cytest.posix_only('executes a CI bash script and fake build tools')
@unittest.skipUnless(all(shutil.which(tool) for tool in ('bash', 'curl', 'xz', 'make')),
                     'requires bash, curl, xz and make')
class TestCoreutilsMacos(cytest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory(prefix='sprite-coreutils-test-')
    self.addCleanup(directory.cleanup)
    self.work = Path(directory.name)
    self.prefix = self.work / 'prefix'

  def archive(self, configure_status=0, version=VERSION, timeout_status=124):
    source = self.work / ('coreutils-' + VERSION)
    source.mkdir()
    program = source / 'timeout'
    program.write_text('''#!/bin/bash
if [ "$1" = --version ]; then
  echo 'timeout (GNU coreutils) %s'
  exit 0
fi
[ "$*" = '1 sleep 5' ] || exit 99
exit %s
''' % (version, timeout_status))
    program.chmod(0o755)
    configure = source / 'configure'
    configure.write_text('''#!/bin/bash
set -eu
prefix=${1#--prefix=}
shift
[ "$*" = '--without-openssl --without-libgmp --without-selinux --disable-nls' ] || exit 98
exit_status=%s
[ "$exit_status" = 0 ] || exit "$exit_status"
printf 'all:\n\t@true\ninstall:\n\tmkdir -p "%%s/bin"\n\tcp timeout "%%s/bin/timeout"\n' "$prefix" "$prefix" > Makefile
''' % configure_status)
    configure.chmod(0o755)
    archive = self.work / 'good.tar.xz'
    with tarfile.open(archive, 'w:xz') as stream:
      stream.add(source, arcname=source.name)
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()

  def run_helper(self, urls, digest):
    result = subprocess.run(['bash', str(HELPER), str(self.prefix)],
        env=dict(os.environ, COREUTILS_URLS=' '.join(p.as_uri() for p in urls),
                 COREUTILS_SHA256=digest),
        capture_output=True, text=True, timeout=30)
    return result, result.stdout + result.stderr

  def test_fallback(self):
    good, digest = self.archive()
    missing = self.work / 'missing.tar.xz'
    bad = self.work / 'bad.tar.xz'
    bad.write_bytes(b'wrong digest')
    result, output = self.run_helper([missing, bad, good], digest)
    self.assertEqual(result.returncode, 0, output)
    self.assertTrue((self.prefix / 'bin/timeout').is_file())
    self.assertIn(missing.as_uri() + ': curl status ', output)
    self.assertIn(bad.as_uri() + ': SHA-256 ' + hashlib.sha256(bad.read_bytes()).hexdigest(), output)

  def test_no_archive(self):
    missing = self.work / 'missing.tar.xz'
    bad = self.work / 'bad.tar.xz'
    bad.write_bytes(b'wrong digest')
    result, output = self.run_helper([missing, bad], '0' * 64)
    self.assertNotEqual(result.returncode, 0, output)
    for path in (missing, bad):
      for attempt in (1, 2):
        self.assertIn('Attempt %d: %s:' % (attempt, path.as_uri()), output)
    self.assertFalse(self.prefix.exists(), output)

  def test_configure_failure(self):
    archive, digest = self.archive(configure_status=7)
    result, output = self.run_helper([archive], digest)
    self.assertNotEqual(result.returncode, 0, output)
    self.assertFalse(self.prefix.exists(), output)

  def test_wrong_version(self):
    archive, digest = self.archive(version='0.0')
    result, output = self.run_helper([archive], digest)
    self.assertNotEqual(result.returncode, 0, output)
    self.assertIn('Unexpected timeout version', output)
    self.assertFalse(self.prefix.exists(), output)

  def test_timeout_status(self):
    archive, digest = self.archive(timeout_status=0)
    result, output = self.run_helper([archive], digest)
    self.assertNotEqual(result.returncode, 0, output)
    self.assertIn('timeout check returned 0; expected 124', output)
    self.assertFalse(self.prefix.exists(), output)

  def test_nonempty_prefix(self):
    self.prefix.mkdir()
    marker = self.prefix / 'keep'
    marker.write_text('untouched')
    result, output = self.run_helper([self.work / 'missing'], '0' * 64)
    self.assertNotEqual(result.returncode, 0, output)
    self.assertEqual(marker.read_text(), 'untouched')
    self.assertEqual(list(self.prefix.iterdir()), [marker])

  def test_workflows(self):
    script = HELPER.read_text()
    self.assertIn('VERSION=' + VERSION + '\n', script)
    self.assertIn('SHA256=' + DIGEST + '\n', script)
    for name, selector, intel in [('ci', 'matrix.arch', 'x86_64'),
                                   ('frontend', 'matrix.runner', 'macos-15-intel')]:
      with self.subTest(workflow=name):
        text = (ROOT / ('.github/workflows/' + name + '.yml')).read_text()
        jobs = text.split('\njobs:', 1)[1]
        job = re.split(r'\n  [\w-]+:', jobs.split('\n  macos:\n', 1)[1], maxsplit=1)[0]
        # Include more deeply indented continuations of each if expression.
        job_conditions = re.findall(r'^    if *: *(.*(?:\n {5}.*)*)', job, re.M)
        if name == 'ci':
          self.assertEqual(job_conditions, [
              "github.event_name == 'workflow_dispatch' || github.ref == 'refs/heads/master' "
              "|| startsWith(github.ref, 'refs/heads/wt/macos')"])
          # The platform tier omits Intel; full and master retain both shards.
          # A literal Intel include would add it back to the platform tier.
          # Pin the whole matrix so that runner selection, architecture and
          # mandatory status cannot drift away from the coreutils conditions.
          matrix = job.split('      matrix:\n', 1)[1].split('    env:\n', 1)[0]
          self.assertEqual(matrix, '''\
        runner: ${{ fromJSON(inputs.tier == 'platform' && '["macos-15"]' || '["macos-15", "macos-15-intel"]') }}
        shard: ['1/2', '2/2']
        include:
          - arch: x86_64
            experimental: false
          - runner: macos-15
            arch: arm64
            experimental: false
''')
          self.assertIn('    runs-on: ${{ matrix.runner }}\n', job)
          self.assertIn('    continue-on-error: ${{ matrix.experimental }}\n', job)
        else:
          self.assertEqual(job_conditions, [])
          self.assertIn('runner: macos-15-intel', job)
        condition = selector + " == '" + intel + "'"
        branch = job.split('if [ "${{ ' + selector + ' }}" = ' + intel + ' ]; then', 1)[1].split('fi', 1)[0]
        intel_branch, arm_branch = branch.split('else', 1)
        self.assertNotIn('coreutils', intel_branch)
        self.assertIn('HOMEBREW_NO_INSTALL_UPGRADE=1', intel_branch)
        self.assertIn('brew install gmp coreutils make', arm_branch)
        steps = job.split('\n    steps:', 1)[1].split('\n      - ')[1:]

        def coreutils_step(action, expected):
          header = 'name: %s GNU coreutils\n' % action
          matches = [s for s in steps if s.startswith(header)]
          self.assertEqual(len(matches), 1, header)
          step = matches[0]
          conditions = re.findall(r'^        if *: *(.*(?:\n {9}.*)*)', step, re.M)
          self.assertEqual(conditions, [expected], action)
          return step

        miss = condition + " && steps.coreutils.outputs.cache-hit != 'true'"
        restore = coreutils_step('Restore', condition)
        build = coreutils_step('Build', miss)
        save = coreutils_step('Save', miss)
        use = coreutils_step('Use', condition)
        self.assertIn('        id: coreutils', restore.splitlines())
        self.assertIn('        uses: actions/cache/restore@v4', restore.splitlines())
        self.assertIn('        uses: actions/cache/save@v4', save.splitlines())
        key = re.search(r'          key: (.+)', restore).group(1)
        self.assertEqual(re.search(r'          key: (.+)', save).group(1), key)
        self.assertEqual(key, "coreutils-macos-x86_64-${{ hashFiles('.github/scripts/install-coreutils-macos.sh') }}")
        for step in (restore, save):
          self.assertIn('path: ~/sprite-coreutils', step)
        self.assertIn('        run: .github/scripts/install-coreutils-macos.sh "$HOME/sprite-coreutils"',
                      build.splitlines())
        self.assertEqual(steps.index(save), steps.index(build) + 1)
        self.assertLess(steps.index(restore), steps.index(build))
        self.assertLess(steps.index(save), steps.index(use))
        self.assertIn('"$HOME/sprite-coreutils/bin/timeout" --version', use)
        self.assertIn('echo "$HOME/sprite-coreutils/bin" >> "$GITHUB_PATH"', use)
