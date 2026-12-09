'''Issue #345: an interrupted native close reports only after unlocking.'''
import cytest # from ./lib; must be first
import unittest


CLOSE = r'''
import errno, os, signal, tempfile, threading
from curry.toolchain import _productlock
with tempfile.TemporaryDirectory() as root:
  filename = os.path.join(root, 'Close.img')
  ready, proceed, done = (threading.Event() for _ in range(3))
  def worker():
    ready.set()
    assert proceed.wait(20)
    with _productlock.locked(filename):
      pass
    done.set()
  thread = threading.Thread(target=worker, daemon=True)
  thread.start()
  assert ready.wait(20)
  handled = []
  def handler(signum, frame):
    proceed.set()
    assert done.wait(10), 'close error dispatched handler before mutex releases'
    handled.append(True)
    if raises:
      raise KeyboardInterrupt
  previous = signal.signal(signal.SIGINT, handler)
  context = _productlock._locked(filename)
  try:
    try:
      with context:
        saved = context.gen.gi_frame.f_locals
        ticket, fd = saved['cleanup'], saved['fd']
        ticket._close_result(errno.EINTR, signal.SIGINT if with_signal else 0)
    except KeyboardInterrupt:
      assert with_signal and raises
    except OSError as error:
      assert error.errno == errno.EINTR, error
      assert not raises
    else:
      raise AssertionError('close error was lost')
  finally:
    signal.signal(signal.SIGINT, previous)
    proceed.set()
    thread.join(20)
  assert not thread.is_alive()
  assert handled == ([True] if with_signal else [])
  assert saved['path'] not in _productlock._locks
  assert saved['path'] not in _productlock._local.held
  assert fd not in _productlock._descriptors
  try:
    os.fstat(fd)
  except OSError as error:
    assert error.errno == errno.EBADF
  else:
    raise AssertionError('descriptor leaked')
  replacement = os.open(saved['path'], os.O_RDONLY)
  try:
    os.dup2(replacement, fd)
    ticket() # A second exit must never close a reused descriptor.
    os.fstat(fd)
  finally:
    os.close(replacement)
    if fd != replacement:
      os.close(fd)
print('interrupted close retired ownership and closed exactly once')
'''


class TestProductClose(cytest.TestCase):
  def scenario(self, with_signal, raises):
    result = cytest.run_in_subprocess(
        'import cytest\nwith_signal = %r\nraises = %r\n'
        % (with_signal, raises) + CLOSE,
        timeout=90, address_space=2 << 30)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_close_signal_raises(self):
    self.scenario(True, True)

  def test_close_signal_returns(self):
    self.scenario(True, False)

  def test_close_errno(self):
    self.scenario(False, False)


if __name__ == '__main__':
  unittest.main()
