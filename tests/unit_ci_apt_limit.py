'''Test CI apt deadlines using atomic admission and two EOF observations.

Assertions use ordered observations, not assumptions about process scheduling.
Finite guards may fail a correct script under sufficient delay. Guard failures
name the guard and show the script's reports; they cannot turn into passes.

Guards:
* Hung-writer: 120 s from deadline initialization before admission, over 54
  times the 2.2 s timeout/grace path. With prompt admission, delaying TERM by
  about 118 s or KILL by 117.8 s lets fallback win. Failure names
  "hung-writer guard (120 s fallback or cleanup stop)".
* Admission: APT_LIMIT=2 s, 20 times a 0.1 s launch/work allowance.
  Delayed startup or work can consume an attempt before its claim. Failure
  names "admission guard (APT_LIMIT=2 s, APT_ATTEMPTS=10 per phase)" and
  allows for failure in an earlier phase.
* Retry budget: ten attempts per phase, five times the usual two in the
  selected phase. Exhaustion, including admission only on the last attempt,
  fails the "retry-budget guard (APT_ATTEMPTS=10 per phase, APT_LIMIT=2 s)".
* Script/stderr completion: 600 s in the case and a fresh 600 s in cleanup.
  Delayed script work, descendants or observation can consume this wait.
  Failure names "script/stderr completion guard" and its case/cleanup context.
* FIFO EOF: a fresh 600 s after stderr EOF, which excludes future openers.
  Delayed descriptor teardown or observation can exhaust this wait.
  Failure names "FIFO EOF guard" and its case/cleanup context.

Each 600 s guard is 80 times the 7.5 s loaded whole-file allowance.
These are margins, not bounds on scheduling; the 0.1 s allowance is not
a measured maximum. The claimant marks voluntary release before closing
its writer, and neither FIFO open blocks.

On macOS, delayed creation of the fake can overlap the group KILL's
member-collection/signalling window after the attempt limit has elapsed.
A surviving claimant can reach fallback and fail the hung-writer guard;
this is the accepted group-signalling limitation.
'''
import cytest # from ./lib; must be first
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


HELPER = Path(__file__).resolve().parent.parent / '.github/scripts/apt-install.sh'

FAKE = r'''import os
from pathlib import Path
import signal
import sys
import time

work = Path(os.environ['APT_LIMIT_TEST_WORK'])
name = sys.argv.pop(1)
if name == 'id':
    print('0')
elif name == 'sudo':
    sys.exit('unexpected sudo branch in apt limit fixture')
elif name == 'apt-cache':
    print('  Candidate: 1.0')
elif name == 'apt-get':
    phase = 'update' if 'update' in sys.argv else 'install'
    if phase != os.environ['APT_LIMIT_TEST_PHASE']:
        sys.exit(0)
    if (work / 'stop').exists() or (work / 'ready').exists():
        sys.exit(0)
    deadline = time.monotonic() + 120  # timing-ok: fallback is a failed guard
    signal.signal(signal.SIGTERM,
                  signal.SIG_IGN if phase == 'install' else signal.SIG_DFL)
    if phase == 'install' and 'Dpkg::Use-Pty=0' not in sys.argv:
        os.setsid()
    # ENXIO, not a blocked open, if teardown has already closed the reader.
    writer = os.open(work / 'hung', os.O_WRONLY | os.O_NONBLOCK)
    try:
        claim = os.open(work / 'ready', os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600)
    except FileExistsError:
        os.close(writer)
        sys.exit(0)
    os.close(claim)
    # The atomic claim both publishes a prepared writer and admits retries.
    # No child is started, and no normal return may close it without a marker.
    try:
        while not (work / 'stop').exists() and time.monotonic() < deadline:
            time.sleep(0.05)  # timing-ok: pace stop polling; not evidence of progress
    finally:
        os.close(os.open(work / 'released', os.O_WRONLY | os.O_CREAT, 0o600))
        os.close(writer)
    sys.exit(100)
'''


@cytest.posix_only('executes a CI shell script with fake system tools')
@unittest.skipUnless(shutil.which('sh') and shutil.which('python3'),
                     'requires sh and python3')
class TestAptLimit(cytest.TestCase):
  def setUp(self):
    # No finalizer may remove tools while a cleanup guard leaves users alive.
    self.work = Path(tempfile.mkdtemp(prefix='sprite-apt-limit-'))
    self.process = self.reader = self.output = None
    self.stderr = ''
    self.addCleanup(self.cleanup_processes)
    binary = self.work / 'bin'
    binary.mkdir()
    # Two-line /bin/sh launchers exec quoted paths, allowing spaces and long
    # paths on Linux/macOS; the original Python path preserves venv/conda use.
    for name, executable in (('sh', shutil.which('sh')),
                             ('python3', sys.executable),
                             ('sleep', shutil.which('sleep'))):
      path = binary / name
      path.write_text('#!/bin/sh\nexec ' + shlex.quote(executable) + ' "$@"\n')
      path.chmod(0o755)
    fake = self.work / 'fake.py'
    fake.write_text(FAKE)
    for name in ('id', 'sudo', 'apt-get', 'apt-cache', 'dpkg'):
      path = binary / name
      path.write_text('#!/bin/sh\nexec python3 ' + shlex.quote(str(fake))
                      + ' ' + shlex.quote(name) + ' "$@"\n')
      path.chmod(0o755)
    os.mkfifo(self.work / 'hung', 0o600)
    self.reader = os.open(self.work / 'hung', os.O_RDONLY | os.O_NONBLOCK)
    self.output = (self.work / 'output').open('w+')

  def cleanup_processes(self):
    # This callback owns the directory: remove it before launch or after both
    # drains succeed; otherwise retain it without a finalizer.
    safe_to_remove = self.process is None
    try:
      if self.process is not None:
        (self.work / 'stop').touch(exist_ok=False)
        # Do not kill the watchdog and strand its separate attempt session.
        # stderr covers even descendants that have not opened the FIFO yet.
        self.wait_for_script('cleanup')
        self.wait_for_fifo_eof('cleanup')
        safe_to_remove = True
    except Exception as error:
      self.fail_with_reports(
          f'cleanup incomplete for fixture at {self.work}; fixture removal was not attempted\n'
          + str(error))
    finally:
      if self.process is not None and self.process.stderr is not None:
        self.process.stderr.close()
      if self.output is not None:
        self.output.close()
      if self.reader is not None:
        os.close(self.reader)
      if safe_to_remove:
        shutil.rmtree(self.work)

  def diagnostic(self, message):
    # A separate file description leaves the live stdout writer's offset alone
    # when reporting a timeout. Partial reports are labelled as such by context.
    output = self.work / 'output'
    reports = output.read_text() if output.exists() else ''
    return (message + '\nscript reports:\n' + (reports or '(none)\n')
            + 'script stderr:\n' + (self.stderr or '(none)\n'))

  def fail_with_reports(self, message):
    detail = self.diagnostic(message)
    print(detail, file=sys.stderr, flush=True)
    self.fail(detail)

  def wait_for_script(self, context):
    try:
      _, self.stderr = self.process.communicate(timeout=600)  # timing-ok: completion guard
    except subprocess.TimeoutExpired as error:
      self.stderr = error.stderr or ''
      if isinstance(self.stderr, bytes):
        self.stderr = self.stderr.decode(errors='replace')
      self.fail_with_reports(
          f'script/stderr completion guard (600 s; {context}) expired')

  def wait_for_fifo_eof(self, context):
    # Final teardown may close stderr before the higher-numbered FIFO writer.
    # stderr EOF excludes future openers; wait for the existing writers too.
    deadline = time.monotonic() + 600  # timing-ok: descriptor teardown guard
    while True:
      try:
        data = os.read(self.reader, 1)
      except BlockingIOError:
        remaining = deadline - time.monotonic()
        if remaining <= 0:  # timing-ok: descriptor teardown guard
          self.fail_with_reports(f'FIFO EOF guard (600 s; {context}) expired')
        if not select.select([self.reader], [], [], remaining)[0]:
          self.fail_with_reports(f'FIFO EOF guard (600 s; {context}) expired')
      else:
        if data != b'':
          self.fail_with_reports('unexpected data in the lifetime FIFO')
        return

  def check_limit(self, phase):
    env = dict(os.environ, APT_LIMIT_TEST_WORK=str(self.work),
               APT_LIMIT_TEST_PHASE=phase,
               PATH=str(self.work / 'bin'),
               APT_ATTEMPTS='10', APT_PAUSE='0', APT_LIMIT='2', APT_GRACE='0.2')
    # Only the mutation runs set this; the checked-in script stays untouched.
    helper = os.environ.get('APT_LIMIT_TEST_SCRIPT', str(HELPER))
    self.process = subprocess.Popen(['sh', helper, 'test-package'], env=env,
        stdout=self.output, stderr=subprocess.PIPE, text=True)
    self.wait_for_script('case')
    if not (self.work / 'ready').exists():
      self.fail_with_reports(
          f'admission guard (APT_LIMIT=2 s, APT_ATTEMPTS=10 per phase): '
          f'no {phase} claim; startup or an earlier phase may have '
          'exhausted the attempts')
    self.wait_for_fifo_eof('case')
    if (self.work / 'released').exists():
      self.fail_with_reports(
          phase + ': hung-writer guard (120 s fallback or cleanup stop): '
          'hung writer released voluntarily instead of watchdog termination')
    if self.process.returncode != 0:
      self.fail_with_reports(
          'retry-budget guard (APT_ATTEMPTS=10 per phase, APT_LIMIT=2 s): '
          'script did not complete successfully after admission')
    self.output.seek(0)
    reports = self.output.read()
    if not re.search(
        rf'(?s){phase} attempt \d+/10 ended with status 124\n.*'
        rf'{phase} attempt \d+/10 ended with status 0\n', reports):
      self.fail_with_reports(
          phase + ': report check: expected status 124 followed by status 0')

  def test_update_limit_retries(self):
    self.check_limit('update')

  def test_install_limit_kills_term_resistant_process(self):
    self.check_limit('install')
