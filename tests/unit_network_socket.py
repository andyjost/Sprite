"""Network.Socket 3.0.0: bounded loopback integration tests.

The package source and addition example below are verbatim CPM fixtures.
Each scenario runs in a child with a 30-second deadline, including Curry waits.
"""
import cytest # from ./lib; must be first
from pathlib import Path
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import curry


PACKAGE_LICENSE = """
Copyright (c) 2018, Michael Hanus
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are
met:

1. Redistributions of source code must retain the above copyright
   notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright
   notice, this list of conditions and the following disclaimer in the
   documentation and/or other materials provided with the distribution.

3. Neither the names of the copyright holders nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""

SOCKET_SOURCE = r'''
------------------------------------------------------------------------------
--- Library to support network programming with sockets.
--- In standard applications, the server side uses the operations
--- `listenOn` and `socketAccept` to provide some service
--- on a socket, and the client side uses the operation
--- `connectToSocket` to request a service.
---
--- @author Michael Hanus
--- @version December 2018
------------------------------------------------------------------------------

module Network.Socket
  (Socket, listenOn, listenOnFresh,
   accept, waitForSocketAccept, close, connectToSocket)
 where

import System.IO (Handle)

--- The abstract type of sockets.
external data Socket

---------------------------------------------------------------------
-- Server side operations:

--- Creates a server side socket bound to a given port number.
listenOn :: Int -> IO Socket
listenOn port = prim_listenOn $# port

prim_listenOn :: Int -> IO Socket
prim_listenOn external

--- Creates a server side socket bound to a free port.
--- The port number and the socket is returned.
listenOnFresh :: IO (Int,Socket)
listenOnFresh external


--- Returns a connection of a client to a socket.
--- The connection is returned as a pair consisting of a string identifying
--- the client (the format of this string is implementation-dependent)
--- and a handle to a stream communication with the client.
--- The handle is both readable and writable.
--- Only IPv4 connections are currently possible.
accept :: Socket -> IO (String,Handle)
accept s = prim_socketAccept $## s

prim_socketAccept :: Socket -> IO (String,Handle)
prim_socketAccept external


--- Waits until a connection of a client to a socket is available.
--- If no connection is available within the time limit, it returns Nothing,
--- otherwise the connection is returned as a pair consisting
--- of a string identifying the client
--- (the format of this string is implementation-dependent)
--- and a handle to a stream communication with the client.
--- @param socket - a socket
--- @param timeout - milliseconds to wait for input (< 0 : no time out)
waitForSocketAccept :: Socket -> Int -> IO (Maybe (String,Handle))
waitForSocketAccept s timeout = (prim_waitForSocketAccept $## s) $# timeout

prim_waitForSocketAccept :: Socket -> Int -> IO (Maybe (String,Handle))
prim_waitForSocketAccept external


--- Closes a server socket.
close :: Socket -> IO ()
close s = prim_sClose $## s

prim_sClose :: Socket -> IO ()
prim_sClose external


---------------------------------------------------------------------
-- Client side operations:

--- Creates a new connection to a Unix socket.
--- Only IPv4 connections are currently possible.
--- @param host - the host name of the connection
--- @param port - the port number of the connection
--- @return the handle of the stream (connected to the port port@host)
---         which is both readable and writable
connectToSocket :: String -> Int -> IO Handle
connectToSocket host port = (prim_connectToSocket $## host) $# port

prim_connectToSocket :: String -> Int -> IO Handle
prim_connectToSocket external

---------------------------------------------------------------------
'''

ADD_SERVER_SOURCE = r'''
------------------------------------------------------------------------------
--- A simple "addition" server to test the Socket library.
---
--- @author Michael Hanus
--- @version November 2020
------------------------------------------------------------------------------

import Network.Socket
import System.IO

-- Choose a free port number:
portnr :: Int
portnr = 65502

sendTo :: String -> String -> IO ()
sendTo host msg = do
  h <- connectToSocket host portnr
  hPutStr h msg
  hClose h

stopServer :: String -> IO ()
stopServer host = sendTo host "TERMINATE\n"


-- An "addition" server:
addServer :: IO ()
addServer = do
  socket <- listenOn portnr
  putStrLn $ "Serving port: " ++ show portnr
  addServeSocket socket

addServeSocket :: Socket -> IO ()
addServeSocket socket = do
  (chost,stream) <- accept socket
  putStrLn $ "Connection from "++chost
  serverLoop stream
 where
   serverLoop h = do
     l1 <- hGetLine h
     if l1=="TERMINATE"
      then do hClose h
              close socket
      else do l2 <- hGetLine h
              hPutStrLn h (show ((read l1 :: Int) + (read l2 :: Int)))
              hClose h
              addServeSocket socket

addClient :: String -> Int -> Int -> IO ()
addClient host x y = do
  h <- connectToSocket host portnr
  hPutStr h (unlines (map show [x,y]))
  hFlush h
  answer <- hGetLine h
  putStrLn $ "Answer: "++answer
  hClose h

{-
Test with PAKCS:

:fork addServer
addClient "localhost" 3 4
stopServer "localhost"

-}
'''

PROGRAM = r'''
module SocketProbe where
import Network.Socket
import System.IO
dropListeners :: Int -> IO ()
dropListeners n = if n == 0 then return () else do
  _ <- listenOnFresh
  dropListeners (n-1)
exitServer :: IO ()
exitServer = do
  (port,s) <- listenOnFresh
  print port
  hFlush stdout
  (_,h) <- accept s
  hPutStr h "goodbye\n"
workerMixed :: Handle -> Handle -> IO Int
workerMixed a b = if length [1..3000] == 3000
  then hWaitForInputs [a,b] (-1) else error "length"
workerAccept :: Socket -> IO (String,Handle)
workerAccept s = if length [1..3000] == 3000 then accept s else error "length"
receive :: Socket -> IO (String,String)
receive s = do
  (peer,h) <- accept s
  ready <- hWaitForInput h 5000
  if ready then do
    line <- hGetLine h
    hPutStr h (line ++ " reply\n")
    hFlush h
    hClose h
    return (peer,line)
   else error "socket input timeout"
client :: String -> Int -> IO String
client host port = do
  h <- connectToSocket host port
  hPutStr h "hello\n"
  hFlush h
  ready <- hWaitForInput h 5000
  if ready then do
    line <- hGetLine h
    hClose h
    return line
   else error "socket input timeout"
timed :: Socket -> Int -> IO String
timed s delay = do
  result <- waitForSocketAccept s delay
  case result of
    Nothing -> return "Nothing"
    Just (peer,h) -> do
      hPutStr h "accepted\n"
      hFlush h
      hClose h
      return peer
'''


def evaluate(goal):
  return curry.eval(goal).one()


def peer_thread(action):
  errors = []
  def run():
    try:
      action()
    except BaseException as error:
      errors.append(error)
  thread = threading.Thread(target=run, daemon=True)
  thread.start()
  return thread, errors


def finish_peer(peer):
  thread, errors = peer
  thread.join(10)
  assert not thread.is_alive(), 'peer did not finish'
  if errors:
    raise errors[0]


def scenario(name, root):
  if name in ('poll_accept', 'poll_connect', 'poll_resolver', 'poll_worker'):
    from unittest.mock import patch
    import errno
    import signal
    if name == 'poll_worker':
      curry.reset(interpret='all', jit='off', stack_limit=65536, worker_stack=64 << 20)
    curry.path.insert(0, root)
    network = curry.import_('Network.Socket')
    transport = MemorySocket()
    transport.connect_ex = lambda address: errno.EINPROGRESS
    signalled = []
    waiting = threading.Event()
    def interrupt():
      if name == 'poll_worker':
        assert waiting.wait(10), 'worker never entered socket wait'
      time.sleep(.1)
      signalled.append(time.monotonic())
      os.kill(os.getpid(), signal.SIGINT)
    def wait(r, w, x, delay):
      waiting.set()
      time.sleep(delay)
      return [], [], []
    def resolve(*args):
      time.sleep(1)
      return []
    with patch('socket.socket', return_value=transport), \
         patch('select.select', side_effect=wait), \
         patch('socket.getaddrinfo', side_effect=resolve):
      if name in ('poll_accept', 'poll_worker'):
        resource = evaluate(network.listenOn(41234))
        goal = network.accept(resource)
        if name == 'poll_worker':
          from curry.backends.generic.eval.evaluator import Evaluator
          probe = curry.import_('SocketProbe')
          evaluator = Evaluator(cytest.raw.interp(),
              cytest.raw.expr(probe.workerAccept, resource, typed=True))
      else:
        host = 'localhost' if name == 'poll_resolver' else '127.0.0.1'
        goal = network.connectToSocket(host, 41234)
      peer = peer_thread(interrupt)
      try:
        if name == 'poll_worker':
          next(evaluator.evaluate())
        else:
          evaluate(goal)
      except KeyboardInterrupt:
        if name == 'poll_worker':
          assert evaluator.rts._escalated, 'evaluation did not move to the worker'
        print('%s: %.3f seconds from signal to interruption' %
              (name, time.monotonic() - signalled[0]))
      else:
        raise AssertionError('wait ignored interruption')
      finish_peer(peer)
      if name in ('poll_accept', 'poll_worker'):
        evaluate(network.close(resource))
      if name != 'poll_resolver':
        assert transport.closed
    return
  curry.path.insert(0, root)
  network = curry.import_('Network.Socket')
  probe = curry.import_('SocketProbe')
  if name == 'connect':
    with socket.socket() as listener:
      listener.bind(('127.0.0.1', 0))
      listener.listen()
      listener.settimeout(5)
      def server():
        with listener.accept()[0] as client:
          client.settimeout(5)
          with client.makefile('rwb') as stream:
            assert stream.readline() == b'hello\n'
            stream.write(b'hello reply\n')
            stream.flush()
      peer = peer_thread(server)
      assert evaluate(probe.client('localhost', listener.getsockname()[1])) == 'hello reply'
      finish_peer(peer)
    return
  if name == 'port_in_use':
    with socket.socket() as listener:
      listener.bind(('127.0.0.1', 0))
      listener.listen()
      port = listener.getsockname()[1]
      try:
        evaluate(network.listenOn(port))
      except curry.exceptions.CurryIOError as error:
        assert 'listenOn' in str(error) and str(port) in str(error), str(error)
      else:
        raise AssertionError('occupied port accepted')
    return
  port, listener = evaluate(network.listenOnFresh)
  assert 0 < port < 65536, port
  try:
    if name == 'fresh':
      return
    if name in ('listen', 'restart'):
      evaluate(network.close(listener))
      listener = evaluate(network.listenOn(port))
      with socket.create_connection(('127.0.0.1', port), timeout=5) as client:
        assert evaluate(probe.timed(listener, 5000)) == '127.0.0.1'
        with client.makefile('rb') as incoming:
          assert incoming.read() == b'accepted\n'  # Read through the server's FIN.
      if name == 'restart':
        # Restart after an active close, while the connection is in TIME_WAIT.
        evaluate(network.close(listener))
        listener = evaluate(network.listenOn(port))
    elif name == 'accept':
      def client():
        with socket.create_connection(('127.0.0.1', port), timeout=5) as conn:
          with conn.makefile('rwb') as stream:
            stream.write('hello \u03bb\n'.encode())
            stream.flush()
            assert stream.readline().decode() == 'hello \u03bb reply\n'
      peer = peer_thread(client)
      assert evaluate(probe.receive(listener)) == ('127.0.0.1', 'hello \u03bb')
      finish_peer(peer)
    elif name == 'timeout':
      assert evaluate(probe.timed(listener, 0)) == 'Nothing'
      assert evaluate(probe.timed(listener, 25)) == 'Nothing'
    elif name == 'timed_accept':
      for delay in (5000, -1):
        def client():
          with socket.create_connection(('127.0.0.1', port), timeout=5) as conn:
            with conn.makefile('rb') as stream:
              assert stream.readline() == b'accepted\n'
        peer = peer_thread(client)
        assert evaluate(probe.timed(listener, delay)) == '127.0.0.1'
        finish_peer(peer)
    elif name == 'close':
      evaluate(network.close(listener))
      evaluate(network.close(listener))
      try:
        socket.create_connection(('127.0.0.1', port), timeout=5).close()
      except ConnectionRefusedError:
        pass
      else:
        raise AssertionError('closed listener accepted a connection')
    elif name == 'curry_peer':
      code = ('import cytest, curry, sys; curry.path.insert(0, sys.argv[1]); '
              'm = curry.import_("SocketProbe"); '
              'assert curry.eval(m.client("127.0.0.1", int(sys.argv[2]))).one() '
              '== "hello reply"')
      child = subprocess.Popen([sys.executable, '-c', code, root, str(port)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
      try:
        assert evaluate(probe.receive(listener)) == ('127.0.0.1', 'hello')
        out, err = child.communicate(timeout=15)
        assert child.returncode == 0, out + err
      finally:
        if child.poll() is None:
          child.kill()
          child.communicate()
    elif name == 'example':
      # Run the unchanged package server function on a system-chosen port.
      example = curry.import_('AddServer')
      def client():
        with socket.create_connection(('127.0.0.1', port), timeout=5) as conn:
          with conn.makefile('rwb') as stream:
            stream.write(b'3\n4\n')
            stream.flush()
            assert stream.readline() == b'7\n'
        with socket.create_connection(('127.0.0.1', port), timeout=5) as conn:
          conn.sendall(b'TERMINATE\n')
      peer = peer_thread(client)
      evaluate(example.addServeSocket(listener))
      finish_peer(peer)
    elif name == 'interrupt':
      import signal
      def interrupt():
        time.sleep(.1)
        os.kill(os.getpid(), signal.SIGINT)
      peer = peer_thread(interrupt)
      started = time.monotonic()
      try:
        evaluate(network.accept(listener))
      except KeyboardInterrupt:
        print('accept interrupted after %.3f seconds' % (time.monotonic() - started))
      else:
        raise AssertionError('accept ignored interruption')
      finish_peer(peer)
    else:
      raise AssertionError(name)
  finally:
    evaluate(network.close(listener))


def review_scenario(name, root):
  from unittest.mock import patch
  from curry.backends.cxx import curryrtbindings as native
  if name.startswith('replacement_'):
    mode = name.removeprefix('replacement_')
    curry.reset(interpret=mode, jit='off')
    # Loaded DLLs remain mapped until process exit, as in unit_windows_aot.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as local:
      source = Path(local) / 'Network'
      source.mkdir()
      (source / 'Socket.curry').write_text(
          'module Network.Socket where\ndata Socket = Local\n'
          'value :: Socket\nvalue = Local\n'
          'use :: Socket -> Int\nuse Local = 42\n', encoding='ascii')
      curry.path[:0] = [local, root]
      module = curry.import_('Network.Socket')
      assert curry.show(evaluate(module.value)) == 'Local'
      assert evaluate(module.use(module.Local)) == 42
      print(name + ': Local; use Local = 42')
    return
  curry.reset(interpret='all', jit='off', stack_limit=65536, worker_stack=64 << 20)
  curry.path.insert(0, root)
  network = curry.import_('Network.Socket')
  probe = curry.import_('SocketProbe')
  if name in ('retired_memory', 'retired_descriptors'):
    resources = []
    counts = []
    real_socket = socket.socket
    def create(*args):
      # Reset the threshold on each allocation, as the collector grows it.
      native.gc_set_threshold(64)
      if name == 'retired_memory':
        resource = MemorySocket()
        resources.append(resource)
        counts.append(sum(not item.closed for item in resources))
      else:
        counts.append(len(os.listdir('/proc/self/fd')))
        resource = real_socket(*args)
      return resource
    before = native.gc_collections()
    with patch('socket.socket', side_effect=create):
      evaluate(probe.dropListeners(400))
    peak = max(counts) - counts[0]
    print('%s: collector=%s collections=%d peak growth=%d' %
          (name, native.gc_backend(), native.gc_collections() - before, peak), flush=True)
    assert native.gc_collections() > before
    assert peak < 64, peak
    return
  if name == 'shutdown_memory':
    transport = MemorySocket()
    with patch('socket.socket', return_value=transport):
      handle = evaluate(network.connectToSocket('127.0.0.1', 41234))
      io = curry.import_('System.IO')
      evaluate(io.hPutStr(handle, 'goodbye\n'))
      assert transport.sent == b''
      native._shutdown_native()
    print('shutdown sent: %r' % bytes(transport.sent), flush=True)
    assert transport.sent == b'goodbye\n'
    return
  if name in ('exit_interpreter', 'exit_saved'):
    if name == 'exit_saved':
      saved = str(Path(root) / 'saved-socket')
      curry.save(probe, saved, main='exitServer')
      command = [saved] if sys.platform == 'win32' else [sys.executable, saved]
    else:
      code = ('import cytest, curry, sys; curry.path.insert(0, sys.argv[1]); '
              'm = curry.import_("SocketProbe"); curry.eval(m.exitServer).one()')
      command = [sys.executable, '-c', code, root]
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    received = []
    def client():
      line = child.stdout.readline()
      assert line.strip().isdigit(), 'server did not report a port: ' + line
      with socket.create_connection(('127.0.0.1', int(line)), timeout=5) as conn:
        with conn.makefile('rb') as stream:
          received.append(stream.readline())
    peer = peer_thread(client)
    try:
      child.wait(timeout=20)
      error = child.stderr.read()
      assert child.returncode == 0, error
      finish_peer(peer)
      assert received == [b'goodbye\n'], received
    finally:
      if child.poll() is None:
        child.kill()
        child.wait()
      child.stdout.close()
      child.stderr.close()
    return
  if name == 'mixed_worker':
    import signal
    from curry.backends.generic.eval.evaluator import Evaluator
    # A real idle command pipe and a socket adapter over an idle pipe let
    # the worker cancellation path run even where OS sockets are forbidden.
    readfd, writefd = os.pipe()
    transport = MemorySocket()
    transport.fileno = lambda: readfd
    transport.close = lambda: None
    with patch('socket.socket', return_value=transport):
      handle = evaluate(network.connectToSocket('127.0.0.1', 41234))
    io = curry.import_('System.IO')
    curry.path.insert(0, str(Path('data/curry/cpm_index').resolve()))
    commands = curry.import_('System.IOExts')
    command = evaluate(commands.connectToCommand('sleep 20'))
    evaluator = Evaluator(cytest.raw.interp(),
        cytest.raw.expr(probe.workerMixed, handle, command, typed=True))
    waiting = threading.Event()
    signalled = []
    import select
    select_call = select.select
    def wait(*args):
      waiting.set()
      return select_call(*args)
    def interrupt():
      assert waiting.wait(10), 'worker never entered mixed wait'
      time.sleep(.1)
      signalled.append(time.monotonic())
      os.kill(os.getpid(), signal.SIGINT)
    peer = peer_thread(interrupt)
    try:
      with patch('select.select', side_effect=wait):
        try:
          next(evaluator.evaluate())
        except KeyboardInterrupt:
          elapsed = time.monotonic() - signalled[0]
          print('mixed_worker: %.3f seconds; escalated=%s' %
                (elapsed, evaluator.rts._escalated), flush=True)
          assert evaluator.rts._escalated
          assert elapsed < 2, elapsed  # timing-ok: cancellation latency is the subject
        else:
          raise AssertionError('mixed wait ignored cancellation')
      finish_peer(peer)
    finally:
      evaluate(io.hClose(handle))
      evaluate(io.hClose(command))
      os.close(readfd)
      os.close(writefd)
    return
  raise AssertionError(name)


def cleanup_scenario(name, root):
  import gc
  from unittest.mock import patch
  from curry.backends.cxx import curryrtbindings as native
  curry.reset(interpret='all', jit='off')
  curry.path.insert(0, root)
  network = curry.import_('Network.Socket')
  io = curry.import_('System.IO')
  shutdown = name.startswith('shutdown_')
  memory = name.endswith('_memory')
  handles, streams, peers, patches, waits = [], [], [], [], []
  if memory:
    def select_idle(readers, writers, errors, delay):
      waits.append(delay)
      time.sleep(delay)
      return [], [], []
    patches = [patch('socket.socket', side_effect=StalledSocket),
               patch('select.select', side_effect=select_idle)]
    for item in patches: item.start()
    port = 41234
  else:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    listener.bind(('127.0.0.1', 0))
    listener.listen()
    listener.settimeout(5)
    port = listener.getsockname()[1]
    peers.append(listener)
  for _ in range(3 if shutdown else 1):
    handle = evaluate(network.connectToSocket('127.0.0.1', port))
    handles.append(handle)
    stream = native._command_streams[max(native._command_streams)]
    streams.append(stream)
    if not memory:
      peer, _ = listener.accept()
      peers.append(peer)  # Stay connected without ever reading.
      peer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
      stream.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    evaluate(io.hPutStr(handle, 'trailing output'))
    # Leave output for cleanup, without triggering write()'s explicit flush.
    stream.output.extend(b'x' * (1 << 20))
  if not memory:
    import select
    for stream in streams:
      # Buffer sizes are hints, especially on Windows. Fill the actual send
      # path and let transient writability settle before timing cleanup.
      payload = b'x' * 65536
      sent, blocked = 0, False
      deadline = time.monotonic() + 5
      while sent < 64 << 20 and time.monotonic() < deadline:
        try:
          count = stream.socket.send(payload)
          assert count > 0, 'peer closed while filling send path'
          sent += count
        except BlockingIOError:
          if not select.select([], [stream.socket], [], .1)[1]:
            blocked = True
            break
      assert blocked, 'send path did not block within 64 MiB and five seconds'
      print('%s: send blocked after %d bytes' % (name, sent), flush=True)
  assert all(stream.output for stream in streams), 'cleanup needs unsent output'
  del handle
  if not shutdown:
    handles.clear()
    gc.collect()
    before = native.gc_collections()
    native.gc_collect()
    assert native.gc_collections() > before
    assert not streams[0].closed, 'collection must only queue retirement'
  started = time.monotonic()
  print(name + ': entering cleanup with full output buffers', flush=True)

  def verify():
    elapsed = time.monotonic() - started
    try:
      assert all(stream.closed and not stream.output for stream in streams)
      if shutdown:
        assert len(handles) == 3  # Keep all three handles live through exit.
        assert 1.8 <= elapsed < 10, elapsed  # timing-ok: shared two-second shutdown budget
      else:
        assert elapsed < 5, elapsed  # timing-ok: retirement must not wait
        if memory:
          assert not waits, waits
          assert streams[0].socket.sent == (b'trailing output' + b'x' * 32)[:32]
      if memory:
        assert len(streams[0].socket.sent) == 32
        assert all(stream.socket.closed for stream in streams)
      else:
        assert all(stream.socket.fileno() == -1 for stream in streams)
      print('%s: closed %d streams in %.3f seconds' %
            (name, len(streams), elapsed), flush=True)
    finally:
      for peer in peers: peer.close()
      for item in reversed(patches): item.stop()

  if shutdown:
    return verify  # The parent-installed atexit observer runs after native shutdown.
  _, fresh = evaluate(network.listenOnFresh)
  verify()
  evaluate(network.close(fresh))


class SocketFixture(cytest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.directory = tempfile.TemporaryDirectory()
    cls.addClassCleanup(cls.directory.cleanup)
    root = Path(cls.directory.name)
    (root / 'Network').mkdir()
    (root / 'Network/Socket.curry').write_text(SOCKET_SOURCE, encoding='utf-8')
    (root / 'SocketProbe.curry').write_text(PROGRAM, encoding='utf-8')
    (root / 'AddServer.curry').write_text(ADD_SERVER_SOURCE, encoding='utf-8')


class TestNetworkSocket(SocketFixture):
  def check(self, name):
    code = 'from unit_network_socket import scenario; import sys; scenario(*sys.argv[1:])'
    result = subprocess.run([sys.executable, '-c', code, name, self.directory.name],
                            capture_output=True, text=True, timeout=30)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    if result.stdout:
      print(result.stdout, end='')

  def test_fresh(self): self.check('fresh')
  def test_listen(self): self.check('listen')
  @unittest.skipUnless(sys.platform.startswith('linux'),
                       'only Linux uses SO_REUSEADDR without admitting an occupied port')
  def test_restart(self): self.check('restart')
  def test_accept(self): self.check('accept')
  def test_connect(self): self.check('connect')
  def test_timeout(self): self.check('timeout')
  def test_timed_accept(self): self.check('timed_accept')
  def test_close(self): self.check('close')
  def test_port_in_use(self): self.check('port_in_use')
  def test_curry_peer(self): self.check('curry_peer')
  def test_package_example(self): self.check('example')

  @cytest.posix_only('SIGINT delivery uses POSIX signals')
  def test_interrupt(self): self.check('interrupt')



class TestSocketReview(SocketFixture):
  def check(self, name):
    code = 'from unit_network_socket import review_scenario; import sys; review_scenario(*sys.argv[1:])'
    result = subprocess.run([sys.executable, '-c', code, name, self.directory.name],
                            capture_output=True, text=True, timeout=60)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    print(result.stdout, end='')

  def test_replacement_interpreted(self): self.check('replacement_all')
  def test_replacement_compiled(self): self.check('replacement_off')
  def test_retired_listeners(self): self.check('retired_memory')
  @unittest.skipUnless(sys.platform.startswith('linux'), 'descriptor counts use procfs')
  def test_retired_listener_descriptors(self): self.check('retired_descriptors')
  def test_shutdown_buffer(self): self.check('shutdown_memory')
  def test_exit_interpreter(self): self.check('exit_interpreter')
  @cytest.skipUnlessObjectsLoad('the saved program loads compiled objects')
  def test_exit_saved(self): self.check('exit_saved')
  @cytest.posix_only('SIGINT and an idle POSIX command pipe')
  def test_mixed_worker_cancellation(self): self.check('mixed_worker')


class MemorySocket:
  """A byte transport for checking the bridge when sockets are forbidden."""
  def __init__(self, chunks=()):
    self.chunks = list(chunks)
    self.sent = bytearray()
    self.closed = False
    self.address = ('0.0.0.0', 41234)
    self.connection = None
    self.options = {}

  def setsockopt(self, level, option, value): self.options[level, option] = value
  def bind(self, address): self.address = (address[0], address[1] or 41234)
  def listen(self): pass
  def setblocking(self, blocking): assert not blocking
  def getsockname(self): return self.address
  def connect_ex(self, address): self.address = address; return 0
  def close(self): self.closed = True
  def accept(self): return self.connection, ('127.0.0.1', 12345)
  def recv(self, count):
    if not self.chunks: raise BlockingIOError()
    return self.chunks.pop(0)
  def send(self, data): self.sent.extend(data); return len(data)


class StalledSocket(MemorySocket):
  """A connected peer that accepts 32 bytes and never reads them."""
  def __init__(self, *args): super().__init__()

  def send(self, data):
    count = min(len(data), 32 - len(self.sent))
    if not count: raise BlockingIOError()
    self.sent.extend(data[:count])
    return count


class TestSocketCleanup(SocketFixture):
  def check(self, name):
    # Register the observer before importing Curry, so actual normal-exit
    # hooks close the sockets before the observer checks their state.
    code = '''
import atexit, os, sys, traceback
state = {}
def verify():
  try:
    if state.get('verify'): state['verify']()
  except BaseException:
    traceback.print_exc()
    os._exit(1)
atexit.register(verify)
from unit_network_socket import cleanup_scenario
state['verify'] = cleanup_scenario(*sys.argv[1:])
'''
    try:
      result = subprocess.run([sys.executable, '-c', code, name, self.directory.name],
                              capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as error:
      self.fail('%s exceeded the 30-second child bound; output: %r' % (name, error.stdout))
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    print(result.stdout, end='')

  def test_shutdown_stalled_memory(self): self.check('shutdown_memory')
  def test_shutdown_stalled_socket(self): self.check('shutdown_socket')
  def test_retirement_stalled_memory(self): self.check('retirement_memory')
  def test_retirement_stalled_socket(self): self.check('retirement_socket')


class TestSocketBridge(SocketFixture):
  @cytest.posix_only('SIGINT delivery uses POSIX signals')
  def test_polling_interrupt_latency(self):
    for name in ('poll_accept', 'poll_connect', 'poll_resolver', 'poll_worker'):
      with self.subTest(wait=name):
        TestNetworkSocket.check(self, name)

  def modules(self):
    curry.path.insert(0, self.directory.name)
    return curry.import_('Network.Socket'), curry.import_('SocketProbe')

  def test_accept_handle_and_unicode(self):
    from unittest.mock import patch
    network, probe = self.modules()
    listener = MemorySocket()
    peer = listener.connection = MemorySocket([b'hello \xce', b'\xbb\n'])
    with patch('socket.socket', return_value=listener), \
         patch('select.select', side_effect=lambda r, w, x, t: (r, w, [])):
      port, resource = evaluate(network.listenOnFresh)
      self.assertEqual(port, 41234)
      if sys.platform == 'win32':
        options = {(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE): 1}
      elif sys.platform.startswith('linux'):
        options = {(socket.SOL_SOCKET, socket.SO_REUSEADDR): 1}
      else:
        options = {}
      self.assertEqual(listener.options, options)
      self.assertEqual(curry.show(resource), '<Socket>')
      self.assertEqual(evaluate(probe.receive(resource)), ('127.0.0.1', 'hello \u03bb'))
      self.assertEqual(peer.sent, 'hello \u03bb reply\n'.encode())
      self.assertTrue(peer.closed)
      evaluate(network.close(resource))
      evaluate(network.close(resource))
      self.assertTrue(listener.closed)

  def test_connect_handle(self):
    from unittest.mock import patch
    network, probe = self.modules()
    peer = MemorySocket([b'hello reply\n'])
    with patch('socket.socket', return_value=peer):
      self.assertEqual(evaluate(probe.client('127.0.0.1', 41234)), 'hello reply')
    self.assertEqual(peer.sent, b'hello\n')
    self.assertTrue(peer.closed)

  def test_explicit_stalled_flush_and_close(self):
    from unittest.mock import patch
    from curry.backends.cxx import curryrtbindings as native
    network, _ = self.modules()
    io = curry.import_('System.IO')
    for name in ('hFlush', 'hClose'):
      with self.subTest(operation=name):
        peer = StalledSocket()
        with patch('socket.socket', return_value=peer):
          handle = evaluate(network.connectToSocket('127.0.0.1', 41234))
        stream = native._command_streams[max(native._command_streams)]
        evaluate(io.hPutStr(handle, 'x' * 64))
        with patch.object(native, '_socket_wait', side_effect=KeyboardInterrupt) as wait:
          with self.assertRaises(KeyboardInterrupt):
            evaluate(getattr(io, name)(handle))
        wait.assert_called_once_with([], [peer], -1)
        self.assertEqual(peer.sent, b'x' * 32)
        if name == 'hClose':
          self.assertTrue(peer.closed)
          self.assertFalse(stream.output)
        else:
          self.assertFalse(peer.closed)
          self.assertEqual(stream.output, b'x' * 32)
          stream.output.clear()
          evaluate(io.hClose(handle))

  def test_maybe_and_port(self):
    from unittest.mock import patch
    network, probe = self.modules()
    listener = MemorySocket()
    peer = listener.connection = MemorySocket()
    with patch('socket.socket', return_value=listener):
      resource = evaluate(network.listenOn(41235))
      self.assertEqual(listener.address, ('0.0.0.0', 41235))
      with patch('select.select', return_value=([], [], [])):
        self.assertEqual(evaluate(probe.timed(resource, 0)), 'Nothing')
      with patch('select.select', side_effect=lambda r, w, x, t: (r, w, [])):
        self.assertEqual(evaluate(probe.timed(resource, 0)), '127.0.0.1')
      self.assertEqual(peer.sent, b'accepted\n')
      self.assertTrue(peer.closed)
      evaluate(network.close(resource))

  def test_os_error_and_interrupt_cleanup(self):
    from unittest.mock import patch
    network, probe = self.modules()
    with patch('socket.socket', side_effect=OSError('address already in use')):
      with self.assertRaisesRegex(curry.exceptions.CurryIOError, 'listenOn.*41234.*address already in use'):
        evaluate(network.listenOn(41234))
    listener = MemorySocket()
    with patch('socket.socket', return_value=listener):
      resource = evaluate(network.listenOn(41234))
    with patch('select.select', side_effect=KeyboardInterrupt):
      with self.assertRaises(KeyboardInterrupt):
        evaluate(network.accept(resource))
    evaluate(network.close(resource))
    self.assertTrue(listener.closed)


if __name__ == '__main__':
  unittest.main()
