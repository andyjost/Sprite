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
    if name == 'listen':
      evaluate(network.close(listener))
      listener = evaluate(network.listenOn(port))
      with socket.create_connection(('127.0.0.1', port), timeout=5):
        assert evaluate(probe.timed(listener, 5000)) == '127.0.0.1'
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



class MemorySocket:
  """A byte transport for checking the bridge when sockets are forbidden."""
  def __init__(self, chunks=()):
    self.chunks = list(chunks)
    self.sent = bytearray()
    self.closed = False
    self.address = ('0.0.0.0', 41234)
    self.connection = None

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
