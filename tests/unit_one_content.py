'''One content per name: retained public objects across session operations.'''
import cytest # from ./lib; must be first
import curry
import gc
import importlib
import pathlib
import tempfile
import threading
import weakref
from contextlib import ExitStack
from unittest import mock


TEXT = 'data Color = Red | Blue\nf :: Int -> Int\nf x = x + 1\n'


class TestOneContent(cytest.TestCase):
  def fixture(self):
    curry.reset(interpret='all', jit='off')
    module = curry.compile(TEXT, name='HeldContent')
    info = curry.info(module)
    return module, module.f(1), info.symbols['f'], info.types['Color'], info

  def assert_live(self, held):
    module, term, symbol, datatype, info = held
    self.assertEqual(curry.eval(module.f(2)).one(), 3)
    self.assertEqual(curry.eval(term).one(), 2)
    self.assertEqual(symbol.name, 'f')
    self.assertEqual(symbol.signature, 'Int -> Int')
    self.assertEqual(datatype.name, 'Color')
    self.assertEqual(info.name, 'HeldContent')

  def assert_stale(self, held):
    module, term, symbol, datatype, info = held
    for read in (lambda: module.f, lambda: curry.eval(term),
                 lambda: datatype.name, lambda: info.name):
      with self.assertRaisesRegex(curry.StaleError, r'curry.reset\(\)'):
        read()
    # A kept symbol record refuses its reads like the records beside it (#354).
    for read in (lambda: symbol.name, lambda: symbol.fullname,
                 lambda: symbol.signature):
      with self.assertRaisesRegex(curry.StaleError, r'curry.reset\(\)'):
        read()

  def test_reset(self):
    held = self.fixture()
    curry.reset()
    self.assert_stale(held)

  def test_package_reload(self):
    held = self.fixture()
    importlib.reload(curry)
    self.assert_stale(held)

  def test_cached_symbol_after_reset(self):
    self.cached_symbol_after_restart(curry.reset)

  def test_cached_symbol_after_package_reload(self):
    self.cached_symbol_after_restart(lambda: importlib.reload(curry))

  def cached_symbol_after_restart(self, restart):
    curry.reset(interpret='all', jit='off')
    module = curry.compile('f :: Int\nf = 1\n', name='CachedContent')
    symbol = curry.info(module).symbols['f']
    self.assertEqual(curry.eval(curry.term(symbol)).one(), 1)
    self.assertIn('f', getattr(module, '.info')._terms)
    restart()
    with self.assertRaises(curry.StaleError) as caught:
      curry.term(symbol)
    self.assertEqual(str(caught.exception),
        'module CachedContent was held before curry.reset(); '
        'build it again from CachedContent')

  def test_failed_compile_and_load(self):
    held = self.fixture()
    with self.assertRaises(curry.CompileError):
      curry.compile('broken = )\n', name='BrokenContent')
    self.assert_live(held)
    with tempfile.TemporaryDirectory() as directory:
      with self.assertRaises(curry.LoadError):
        curry.load(pathlib.Path(directory, 'missing-object'))
    self.assert_live(held)

  def test_expression_release(self):
    held = self.fixture()
    expression = curry.parse('f 2', imports=[held[0]])
    self.assertEqual(curry.eval(expression).one(), 3)
    self.assert_live(held)
    curry.reset()
    self.assert_stale(held)
    with self.assertRaisesRegex(curry.StaleError, 'reset'):
      curry.eval(expression)

  def test_failed_publication_and_interrupt(self):
    from curry.utility.binding import Binding
    for error in (MemoryError, KeyboardInterrupt):
      with self.subTest(error=error.__name__):
        held = self.fixture()
        interp = curry._interpreter_
        commit = Binding.commit
        reached = []
        def fail(binding):
          commit(binding)
          if binding.mapping is interp._modules and binding.key == 'FailedContent':
            reached.append(True)
            raise error('injected after publication')
        with mock.patch.object(Binding, 'commit', fail):
          with self.assertRaises(error):
            curry.compile(TEXT, name='FailedContent')
        self.assertEqual(reached, [True])
        self.assertNotIn('FailedContent', curry.modules)
        self.assert_live(held)
        module = curry.compile(TEXT, name='FailedContent')
        self.assertEqual(curry.eval(module.f(2)).one(), 3)

  def test_interrupted_reset_before_and_after_session_publication(self):
    from curry.backends.cxx import tiered
    held = self.fixture()
    with mock.patch.object(tiered, 'cancel', side_effect=KeyboardInterrupt):
      with self.assertRaises(KeyboardInterrupt):
        curry.reset()
    self.assert_live(held)
    interp = curry._interpreter_
    with mock.patch.object(interp, '_unlink_modules', side_effect=KeyboardInterrupt):
      with self.assertRaises(KeyboardInterrupt):
        curry.reset()
    self.assert_stale(held)
    curry.reset()
    self.assertEqual(curry.eval(1).one(), 1)

  def test_reset_during_import_preparation(self):
    from curry.interpreter.import_ import ImportEx
    held = self.fixture()
    prepared, proceed = threading.Event(), threading.Event()
    original = ImportEx._prepare_module
    outcomes = []
    def prepare(importer, module, session):
      result = original(importer, module, session)
      if module.fullname == 'WaitingContent':
        prepared.set()
        self.assertTrue(proceed.wait(60))
      return result
    def importing(source):
      try:
        curry.import_(source)
      except BaseException as error:
        outcomes.append(error)
    with tempfile.TemporaryDirectory() as directory:
      source = pathlib.Path(directory, 'WaitingContent.curry')
      source.write_text('module WaitingContent where\n' + TEXT, encoding='ascii')
      with mock.patch.object(ImportEx, '_prepare_module', prepare):
        worker = threading.Thread(target=importing, args=(source,))
        worker.start()
        try:
          self.assertTrue(prepared.wait(60))
          curry.reset()
        finally:
          proceed.set()
          worker.join(60)
        self.assertFalse(worker.is_alive())
    self.assertEqual(len(outcomes), 1)
    self.assertIsInstance(outcomes[0], curry.StaleError)
    self.assert_stale(held)

  def test_infix_uses_implicit_dictionary_owner(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile('data Number = Number Int\n', name='OperatorType')
    curry.compile('instance Num Number where\n  fromInt n = Number n\n'
        '(+++) :: Number -> Number -> Int\n_ +++ _ = 42\n',
        name='OperatorOwner', imports=[base])
    term = curry.term(1, type='OperatorType.Number')
    self.assertEqual(curry.eval(term.__infix__('+++', term)).one(), 42)
    self.assertEqual(curry.eval(term.__rinfix__('+++', term)).one(), 42)

  def test_metadata_read_spanning_reset(self):
    from curry.objects.terms import ModuleInfo
    held = self.fixture()
    info = held[-1]
    original = ModuleInfo._file
    def file(record):
      result = original(record)
      if record is info:
        curry.reset()
      return result
    with mock.patch.object(ModuleInfo, '_file', file):
      with self.assertRaisesRegex(curry.StaleError, 'reset'):
        info.file
    held = self.fixture()
    datatype = held[3]
    raw = datatype._datatype
    original_name = type(raw).name
    def name(record):
      result = original_name.fget(record)
      if record is raw:
        curry.reset()
      return result
    with mock.patch.object(type(raw), 'name', property(name)):
      with self.assertRaisesRegex(curry.StaleError, 'reset'):
        datatype.name

  def test_dictionary_selection_spanning_reset(self):
    from curry.typecheck.builder import TypedBuilder
    curry.reset(interpret='all', jit='off')
    text = 'data Number = Number Int\ninstance Num Number where\n  fromInt n = Number n\n'
    curry.compile(text, name='SelectedContent')
    original = TypedBuilder.dictionary_symbol
    reached = []
    def selected(builder, instance):
      if instance.modulename == 'SelectedContent' and not reached:
        reached.append(True)
        curry.reset(interpret='all', jit='off')
        curry.compile(text, name='SelectedContent')
      return original(builder, instance)
    with mock.patch.object(TypedBuilder, 'dictionary_symbol', selected):
      with self.assertRaises(curry.StaleError):
        curry.term(1, type='SelectedContent.Number')
    self.assertEqual(reached, [True])


  def test_iterator_wrapper_spanning_reset(self):
    import sys
    from curry.objects import terms
    curry.reset(interpret='all', jit='off')
    held = curry.term(iter([1]), type='[Int]')
    original = terms.check_live
    constructor = terms.Term.__init__.__wrapped__.__code__
    reached = []
    def checked(value):
      original(value)
      if (value is held and not reached
          and sys._getframe(1).f_code is constructor):
        reached.append(True)
        curry.reset(interpret='all', jit='off')
    with mock.patch.object(terms, 'check_live', checked):
      with self.assertRaisesRegex(curry.StaleError, 'reset'):
        wrapped = curry.term(held, type='[Int]')
        curry.eval(wrapped)
    self.assertEqual(reached, [True])


  def test_dictionary_selection_after_failed_publication(self):
    self.dictionary_retry('selection')

  def test_dictionary_owner_after_failed_publication(self):
    self.dictionary_retry('predicates')

  def test_dictionary_node_after_failed_publication(self):
    self.dictionary_retry('node')

  def test_dictionary_owner_after_collected_publication(self):
    self.dictionary_retry('predicates', collect=True)

  def test_dictionary_node_after_collected_publication(self):
    self.dictionary_retry('node', collect=True)

  def test_dictionary_retry_interrupted_start(self):
    from curry.utility.binding import Binding
    original_thread = threading.Thread
    original_commit = Binding.commit
    gate, entered, finished = [threading.Event() for _ in range(3)]
    workers, patched, bootstrap_errors = [], [], []
    patches = ExitStack()
    class InterruptedThread(original_thread):
      def __init__(thread, *args, **kwds):
        super().__init__(*args, **kwds)
        workers.append(thread)
        if len(workers) == 1:
          wait = thread._started.wait
          first = True
          def interrupted_wait(timeout=None):
            nonlocal first
            if first:
              first = False
              if not entered.wait(5):
                raise AssertionError('native thread did not enter bootstrap')
              raise KeyboardInterrupt('injected after native launch')
            gate.set()
            return wait(timeout)
          patches.enter_context(mock.patch.object(thread._started, 'wait',
              interrupted_wait))
      def _bootstrap_inner(thread):
        if thread is workers[0]:
          entered.set()
          if not gate.wait(5):
            bootstrap_errors.append('bootstrap gate timed out (5 s)')
        # Even a failed hold must finish CPython's startup bookkeeping.
        super()._bootstrap_inner()
      def run(thread):
        patched.append(Binding.commit is not original_commit)
        try:
          super().run()
        finally:
          finished.set()
    try:
      with mock.patch.object(threading, 'Thread', InterruptedThread):
        with self.assertRaisesRegex(KeyboardInterrupt, 'after native launch'):
          self.dictionary_retry('selection')
      # Inspect before the safety drain: cleanup must already have joined it.
      self.assertTrue(finished.is_set(), 'cleanup missed the launched thread')
      self.assertEqual(patched, [True], 'target ran outside the patch contexts')
      self.assertFalse(workers[0].is_alive())
      self.assertTrue(all(not thread._started.is_set() for thread in workers[1:]))
    finally:
      # Drain even the broken fixture when demonstrating the regression.
      gate.set()
      patches.close()
      drain_errors = []
      if workers:
        thread = workers[0]
        try:
          if not thread._started.wait(5):
            drain_errors.append('safety startup handshake timed out (5 s)')
          if not finished.wait(120):
            drain_errors.append('safety target completion timed out (120 s)')
        finally:
          # Attempt the join even if the handshake fails; assert only after it.
          thread.join(120)
        if not finished.is_set() or thread.is_alive():
          drain_errors.append('safety completion timed out (120 s)')
      self.assertFalse(bootstrap_errors + drain_errors,
          '; '.join(bootstrap_errors + drain_errors))

  def test_dictionary_retry_body_failure(self):
    error, calls, workers, body_error, _ = self.cleanup_finding('body')
    self.assertIs(error, body_error)
    self.assertIn(workers[0].name, error.__notes__[0])
    self.assertIn('startup (5 s) timed out', error.__notes__[0])
    self.assertEqual(calls, [('wait', 0, 5), ('wait', 1, 5), ('join', 1, 120)])

  def test_dictionary_retry_cleanup_finding(self):
    error, calls, workers, _, _ = self.cleanup_finding('finding')
    # Check the actual arguments before the diagnostic, including on round 1.
    self.assertEqual(calls, [('wait', 0, 5), ('wait', 1, 5), ('join', 1, 120)])
    self.assertIsInstance(error, AssertionError)
    for thread, description in zip(workers, ('startup (5 s) timed out',
        'join (120 s): RuntimeError: injected join failure')):
      self.assertIn(thread.name, str(error))
      self.assertIn(description, str(error))

  def test_dictionary_retry_cleanup_interrupt(self):
    error, calls, _, _, interrupt = self.cleanup_finding('interrupt')
    self.assertIs(error, interrupt)
    self.assertEqual([(op, index) for op, index, _ in calls], [('wait', 0)],
        'cleanup continued after the interrupt')

  def cleanup_finding(self, failure):
    original_thread = threading.Thread
    workers, calls = [], []
    body_error = ValueError('injected body failure')
    interrupt = KeyboardInterrupt('injected cleanup interrupt')
    with ExitStack() as patches:
      class CleanupThread(original_thread):
        def __init__(thread, *args, **kwds):
          super().__init__(*args, **kwds)
          thread.index = len(workers)
          workers.append(thread)
        def start(thread):
          super().start()
          wait = thread._started.wait
          def cleanup_wait(timeout=None):
            calls.append(('wait', thread.index, timeout))
            if thread.index == 0 and len(calls) == 1:
              if failure == 'interrupt':
                raise interrupt
              return False
            return wait(timeout)
          patches.enter_context(mock.patch.object(thread._started, 'wait',
              cleanup_wait))
        def join(thread, timeout=None):
          if calls:
            calls.append(('join', thread.index, timeout))
          super().join(timeout)
          if not calls and failure == 'body':
            raise body_error
          if calls and failure == 'finding' and thread.index == 1:
            raise RuntimeError('injected join failure')
      try:
        with mock.patch.object(threading, 'Thread', CleanupThread):
          try:
            self.dictionary_retry('selection')
          except BaseException as error:
            caught = error
          else:
            caught = None
      finally:
        # Real joins bypass injection, including for the earlier fixtures.
        for thread in workers:
          if thread._started.is_set():
            original_thread.join(thread, 120)
        alive = [thread.name for thread in workers if thread.is_alive()]
        self.assertFalse(alive, 'the safety drain left a thread running')
      return caught, calls, workers, body_error, interrupt

  def dictionary_retry(self, pause, collect=False):
    from curry.typecheck.builder import TypedBuilder
    from curry.utility.binding import Binding
    held = self.fixture()
    base = curry.compile('data Number = Number Int\n'
        'pair :: Number -> a -> (Int, a)\npair _ x = (7, x)\n', name='RetryType')
    interp = curry._interpreter_
    session = interp._session
    published, selected, proceed = [threading.Event() for _ in range(3)]
    resolved, retry_published, collected = [threading.Event() for _ in range(3)]
    retry_owners, retry_failures = [], []
    original_commit = Binding.commit
    original_symbol = TypedBuilder.dictionary_symbol
    pair = base.pair
    deferred = curry.import_('Prelude').read('1') if pause == 'predicates' else None
    original_lookup = interp._symbol
    original_node = TypedBuilder.dict_node
    local = threading.local()
    failures, outcomes = [], []
    def commit(binding):
      original_commit(binding)
      if (binding.mapping is interp._modules and binding.key == 'RetryOwner'
          and not published.is_set()):
        published.set()
        if not selected.wait(60):
          raise AssertionError('inference did not select the provisional instance')
        raise MemoryError('injected publication failure')
      elif (collect and binding.mapping is interp._modules
          and binding.key == 'RetryOwner'):
        retry_owners.append(weakref.ref(interp.modules['RetryOwner']))
        retry_published.set()
        if not resolved.wait(60):
          raise AssertionError('construction did not resolve the retry symbol')
        raise MemoryError('injected retry publication failure')
    def symbol(builder, instance):
      if (pause == 'selection' and instance.modulename == 'RetryOwner'
          and not selected.is_set()):
        wait_for_retry()
      return original_symbol(builder, instance)
    def wait_for_retry():
      selected.set()
      if not proceed.wait(60):
        raise AssertionError('replacement import did not finish')
    def lookup(name, *args, **kwds):
      # dictionary_symbol already compared the selected token with A.
      # Resume this name lookup only after rollback and publication of B.
      phase = 'node' if getattr(local, 'in_node', False) else 'predicates'
      if (pause == phase and name.startswith('RetryOwner.')
          and threading.current_thread() is reader and not selected.is_set()):
        wait_for_retry()
      result = original_lookup(name, *args, **kwds)
      if (collect and name.startswith('RetryOwner.')
          and threading.current_thread() is reader):
        # Keep only the raw symbol while B rolls back and is collected.
        # This is before dict_node takes its metadata gate.
        resolved.set()
        if not collected.wait(60):
          raise AssertionError('retry owner was not collected')
      return result
    def node(builder, dictionary):
      previous = getattr(local, 'in_node', False)
      local.in_node = True
      try:
        return original_node(builder, dictionary)
      finally:
        local.in_node = previous
    def importing():
      try:
        curry.compile('instance Num Number where\n  fromInt n = Number n\n',
            name='RetryOwner', imports=[base])
      except BaseException as error:
        failures.append(error)
    def retrying():
      try:
        curry.compile('instance Num Number where\n  fromInt n = Number (n + 10)\n',
            name='RetryOwner', imports=[base])
      except BaseException as error:
        # Do not retain the traceback: it owns the provisional module.
        retry_failures.append((type(error), str(error)))
    def constructing():
      try:
        if not published.wait(60):
          raise AssertionError('import did not publish')
        if pause == 'predicates':
          outcomes.append(pair(1, deferred))
        else:
          outcomes.append(curry.term(1, type='RetryType.Number'))
      except BaseException as error:
        outcomes.append(error)
    with mock.patch.object(Binding, 'commit', commit), \
         mock.patch.object(TypedBuilder, 'dictionary_symbol', symbol), \
         mock.patch.object(interp, '_symbol', lookup), \
         mock.patch.object(TypedBuilder, 'dict_node', node):
      importer = threading.Thread(target=importing)
      reader = threading.Thread(target=constructing)
      retry = threading.Thread(target=retrying)
      attempted = []
      def start(thread):
        attempted.append(thread)
        thread.start()
      body_error = None
      try:
        start(importer)
        start(reader)
        importer.join(60)
        self.assertFalse(importer.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], MemoryError)
        self.assertNotIn('RetryOwner', curry.modules)
        if collect:
          start(retry)
          self.assertTrue(retry_published.wait(60))
          proceed.set()
          retry.join(60)
          self.assertFalse(retry.is_alive())
          self.assertEqual(retry_failures,
              [(MemoryError, 'injected retry publication failure')])
          self.assertNotIn('RetryOwner', curry.modules)
          self.assertEqual(len(retry_owners), 1)
          gc.collect()
          self.assertIsNone(retry_owners[0]())
        else:
          curry.compile('instance Num Number where\n  fromInt n = Number (n + 10)\n',
              name='RetryOwner', imports=[base])
      except BaseException as error:
        body_error = error
        raise
      finally:
        # Release every wait even when a later start or an assertion fails.
        for event in (published, selected, proceed, resolved,
                      retry_published, collected):
          event.set()
        cleanup_errors = []
        # An interrupt during cleanup escapes at once: the run is ending.
        for thread in attempted:
          description = '%s: startup (5 s)' % thread.name
          try:
            # ident can still be unset after an interrupted native launch.
            if not thread._started.wait(5):
              cleanup_errors.append(description + ' timed out')
              continue
            description = '%s: join (120 s)' % thread.name
            thread.join(120)
            if thread.is_alive():
              cleanup_errors.append(description + ' timed out')
          except Exception as error:
            cleanup_errors.append('%s: %s: %s' %
                (description, type(error).__name__, error))
        if cleanup_errors:
          diagnostics = '; '.join(cleanup_errors)
          if body_error is not None:
            body_error.add_note(diagnostics)
          else:
            self.fail(diagnostics)
      self.assertFalse(reader.is_alive())
    self.assertIs(interp._session, session)
    self.assertEqual(len(outcomes), 1)
    self.assertIsInstance(outcomes[0], curry.StaleError)
    if collect:
      # Both publications failed. The final dictionary_symbol check rejects
      # the retained first owner before record_symbol sees the collected retry.
      self.assertEqual(str(outcomes[0]),
          'module RetryOwner was rolled back; import it again')
    self.assert_live(held)

  def test_symbol_map_key_retains_module_token(self):
    from curry.typecheck.builder import symbol_map
    from curry.utility.binding import Binding
    curry.reset(interpret='all', jit='off')
    interp = curry._interpreter_
    session = interp._session
    commit = Binding.commit
    captured = []
    def fail(binding):
      commit(binding)
      if binding.mapping is interp._modules and binding.key == 'MapContent':
        module = interp.modules['MapContent']
        table = symbol_map(interp)
        captured.append((weakref.ref(module), getattr(module, '.version'),
            interp._info_symbols[0], table))
        raise MemoryError('injected after caching provisional symbols')
    with mock.patch.object(Binding, 'commit', fail):
      with self.assertRaises(MemoryError):
        curry.compile('f :: Int\nf = 1\n', name='MapContent')
    self.assertNotIn('MapContent', interp.modules)
    self.assertEqual(len(captured), 1)
    old, token, key, table = captured.pop()
    gc.collect()
    self.assertIsNone(old())
    module = curry.compile('f :: Int\nf = 2\n', name='MapContent')
    self.assertIs(interp._session, session)
    self.assertEqual(curry.eval(module.f).one(), 2)
    fresh = symbol_map(interp)
    symbol = getattr(module, '.symbols')['f']
    self.assertIs(fresh[id(symbol.info)].module, module)
    self.assertIsNot(fresh, table)
    # Allocator address reuse is not portable. Inspect the saved key: its
    # immutable token must survive collection, independently of numeric id.
    entry = next(entry for entry in key if entry[0] == 'MapContent')
    self.assertTrue(any(part is token for part in entry),
        'symbol-map key discarded the module token')


import unittest
from curry import config


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestLoadFallback(cytest.TestCase):
  def test_source_fallback_keeps_held_dependency_objects(self):
    from unit_free_threading import CHILD
    from unit_issue323 import FIXTURE, scenario_modules
    from unit_issue336 import PREPARE
    with tempfile.TemporaryDirectory() as directory:
      prefix = CHILD + FIXTURE + '\ndirectory = %r\n' % directory
      prepared = cytest.run_in_subprocess(
          scenario_modules(prefix + PREPARE, 'OneContent'), 180,
          address_space=2_000_000_000)
      self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
      code = r'''
root = pathlib.Path(directory)
dep_source = root / 'Dep323.curry'
dep_source.write_text('module Dep323 where\ndata Color = Blue | Red\n', encoding='ascii')
curry.reset(interpret='new', jit='off')
curry.path.insert(0, directory)
dep = curry.import_(dep_source)
term = curry.term(dep.Red)
symbol = curry.info(dep).symbols['Red']
datatype = curry.info(dep).types['Color']
consumer = curry.load(root / ('saved' + config.module_object_suffix()))
assert getHandle(consumer).sofilename is None, 'fallback did not interpret source'
assert curry.eval(consumer.choose(dep.Red)).one() is True
assert curry.eval(term).one().symbol.name == 'Red'
assert symbol.name == 'Red'
assert datatype.name == 'Color'
assert dep.Red is not None
print('ok')
'''
      result = cytest.run_in_subprocess(
          scenario_modules(prefix + code, 'OneContent'), 180,
          address_space=2_000_000_000)
      self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
      self.assertEqual(result.stdout.splitlines(), ['ok'])
