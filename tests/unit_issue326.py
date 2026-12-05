'''Issue #326: reload rebuilds the loaded reverse import closure.'''
import cytest # from ./lib; must be first
import concurrent.futures, contextvars, os, pathlib, tempfile, threading, unittest
from unittest import mock
import curry
from curry import config
from curry.interpreter import session
from curry.objects.handle import getHandle
from curry.backends.cxx import curryrtbindings as rt

OLD = 'module Dep326 where\ndata Color = Red | Blue\nmake :: Color\nmake = Red\n'
NEW = OLD.replace('Red | Blue', 'Blue | Red').replace('make = Red', 'make = Blue')
READER = '''module Reader326 where
import Dep326
choose :: Color -> Bool
choose Red = True
choose Blue = False
makeReader :: Color
makeReader = make
colors :: [Color]
colors = [make]
'''
MID = READER.replace('Reader326', 'Mid326').replace('makeReader', 'makeMid')
TOP = '''module Top326 where
import Mid326
chooseTop x = choose x
value :: Bool
value = choose makeMid
'''


class TestReloadImporters(cytest.TestCase):
  def setUp(self):
    super().setUp()
    curry.reset(interpret='all', jit='off', inline_budget=1000)
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.root = pathlib.Path(self.directory.name)
    curry.path.insert(0, str(self.root))
    self.write('Dep326', OLD)
    self.dep = curry.import_('Dep326')

  def write(self, name, text):
    path = self.root / (name + '.curry')
    path.write_text(text, encoding='ascii')
    return path

  def reader(self):
    self.write('Reader326', READER)
    return curry.import_('Reader326')

  def chain(self):
    self.write('Mid326', MID)
    self.write('Top326', TOP)
    return curry.import_('Mid326'), curry.import_('Top326')

  def value(self, goal):
    return curry.eval(goal).one()

  def test_reproducer(self):
    reader = self.reader()
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)
    curry.reload(self.dep, text=NEW)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)
    self.assertIs(self.value(reader.choose(self.dep.Blue)), False)

  def test_chain(self):
    mid, top = self.chain()
    self.assertIs(self.value(top.chooseTop(self.dep.Red)), True)
    curry.reload(self.dep, text=NEW)
    self.assertIs(self.value(top.chooseTop(self.dep.Red)), True)
    self.assertIs(self.value(top.value), False)

  def test_inlined_importer(self):
    reader = self.reader()
    impl = curry.inspect.getimpl(reader.colors)
    self.assertIn('<Red>', impl)
    self.assertNotIn('<make>', impl)
    self.assertEqual(curry.show(self.value(reader.colors)), '[Red]')
    curry.reload(self.dep, text=NEW)
    self.assertEqual(curry.show(self.value(reader.colors)), '[Blue]')

  def test_diamond(self):
    self.reader()
    self.write('Mid326', MID)
    self.write('Diamond326', '''module Diamond326 where
import qualified Reader326
import qualified Mid326
both x = Reader326.choose x && Mid326.choose x
''')
    diamond = curry.import_('Diamond326')
    published = []
    publish = session._publish_replacement
    def observe(interp, module, *args, **kwds):
      result = publish(interp, module, *args, **kwds)
      published.append(module.__name__)
      return result
    with mock.patch.object(session, '_publish_replacement', observe):
      curry.reload(self.dep, text=NEW)
    self.assertEqual(set(published), {'Dep326', 'Reader326', 'Mid326', 'Diamond326'})
    self.assertEqual(len(published), 4)
    self.assertEqual(published[0], 'Dep326')
    self.assertEqual(published[-1], 'Diamond326')
    self.assertIs(self.value(diamond.both(self.dep.Red)), True)

  def test_importer_rereads_its_file(self):
    reader = self.reader()
    self.write('Reader326', READER + 'added :: Int\nadded = 42\n')
    curry.reload(self.dep, text=NEW)
    self.assertEqual(self.value(reader.added), 42)

  def test_text_importer(self):
    reader = curry.compile('choose :: Color -> Bool\nchoose Red = True\nchoose Blue = False\n',
        name='Text326', imports=[self.dep])
    curry.reload(self.dep, text=NEW)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)
    curry.reload(self.dep, text=OLD)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_expression_over_importer_retires(self):
    mid, top = self.chain()
    goal = curry.parse('value', imports=[top])
    self.assertIs(self.value(goal), True)
    curry.reload(self.dep, text=NEW)
    with self.assertRaisesRegex(curry.StaleError, 'reload'):
      self.value(goal)
    self.assertIs(self.value(curry.parse('value', imports=[top])), False)

  def test_preflight_refusal_keeps_every_generation(self):
    mid, top = self.chain()
    held = [self.dep.make, mid.makeMid, top.value]
    modules = (self.dep, mid, top)
    versions = [getattr(module, '.version') for module in modules]
    interp = cytest.raw.interp()
    registry = dict(interp.modules)
    native = dict(rt.Module.getall(interp._its))
    from curry.backends.cxx import llvmjit, tiered
    jit = llvmjit._jit
    pending = None if jit is None else list(jit.pending)
    tier_records = dict(tiered._state.records)
    tickets = [rt.icurry_work(getHandle(module).symbols[name].info)
        for module, name in [(self.dep, 'make'), (mid, 'makeMid'), (top, 'value')]]
    validity = [ticket.valid for ticket in tickets]
    with self.assertRaisesRegex(curry.CompileError, 'Mid326'):
      curry.reload(self.dep, text='module Dep326 where\ndata Color = Green\n')
    self.assertEqual(interp.modules, registry)
    self.assertEqual(dict(rt.Module.getall(interp._its)), native)
    self.assertIs(llvmjit._jit, jit)
    self.assertEqual(None if jit is None else list(jit.pending), pending)
    self.assertEqual(tiered._state.records, tier_records)
    self.assertEqual([ticket.valid for ticket in tickets], validity)
    self.assertEqual(versions, [getattr(module, '.version') for module in modules])
    self.assertEqual(curry.show(self.value(held[0])), 'Red')
    self.assertEqual(curry.show(self.value(held[1])), 'Red')
    self.assertIs(self.value(held[2]), True)
    self.assertIs(self.value(top.chooseTop(self.dep.Red)), True)

  def test_failure_in_second_importer_resets_session(self):
    mid, top = self.chain()
    interp = cytest.raw.interp()
    previous = interp._session
    failure = RuntimeError('second importer publication failed')
    publish = session._publish_replacement
    def fail(interp, module, *args, **kwds):
      result = publish(interp, module, *args, **kwds)
      if module is top:
        raise failure
      return result
    with mock.patch.object(session, '_publish_replacement', fail):
      with self.assertRaisesRegex(curry.LoadError, 'interpreter was reset') as caught:
        curry.reload(self.dep, text=NEW)
    self.assertIs(caught.exception.__cause__, failure)
    self.assertIsNot(interp._session, previous)
    self.assertEqual(set(curry.modules), {'Prelude'})
    self.assertEqual(set(rt.Module.getall(interp._its)), {'Prelude'})
    for module in (self.dep, mid, top):
      with self.assertRaisesRegex(curry.StaleError, 'reset'):
        curry.info(module)

  def test_second_interpreter_is_untouched(self):
    from curry.interpreter import Interpreter
    reader = self.reader()
    other = Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    other.path.insert(0, str(self.root))
    dep2 = session.import_(other, 'Dep326')
    reader2 = session.import_(other, 'Reader326')
    raw = getHandle(reader2).icurry
    version = getattr(reader2, '.version')
    curry.reload(self.dep, text=NEW)
    self.assertIs(getHandle(reader2).icurry, raw)
    self.assertIs(getattr(reader2, '.version'), version)
    self.assertIs(curry.eval(reader2.choose(dep2.Red)).one(), True)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_held_identity_and_terms(self):
    mid, top = self.chain()
    old = [mid.makeMid, top.value]
    curry.reload(self.dep, text=NEW)
    self.assertIs(curry.modules['Mid326'], mid)
    self.assertIs(curry.modules['Top326'], top)
    self.assertIs(self.value(top.value), False)
    for term in old:
      with self.assertRaisesRegex(curry.StaleError, 'reload'):
        self.value(term)

  def test_thread_before_and_after_reload(self):
    reader = self.reader()
    held = reader.choose(self.dep.Red)
    prepared, evaluated, replaced = (threading.Event() for _ in range(3))
    original_wait = session.wait
    def at_gap(*args, **kwds):
      original_wait(*args, **kwds)
      prepared.set()
      self.assertTrue(evaluated.wait(60), 'old evaluation did not finish')
    def evaluate():
      self.assertTrue(prepared.wait(60), 'preflight did not finish')
      try:
        self.assertIs(self.value(held), True)
      finally:
        evaluated.set()
      self.assertTrue(replaced.wait(60), 'reload did not finish')
      with self.assertRaisesRegex(curry.StaleError, 'reload'):
        self.value(held)
      self.assertIs(self.value(reader.choose(self.dep.Red)), True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      future = pool.submit(contextvars.Context().run, evaluate)
      try:
        with mock.patch.object(session, 'wait', at_gap):
          curry.reload(self.dep, text=NEW)
      finally:
        replaced.set()
      future.result(timeout=60)

  def test_importer_loaded_after_preflight(self):
    self.write('Reader326', READER)
    original_wait = session.wait
    held = []
    def at_gap(*args, **kwds):
      original_wait(*args, **kwds)
      if not held:
        held.append(curry.import_('Reader326'))
    with mock.patch.object(session, 'wait', at_gap):
      curry.reload(self.dep, text=NEW)
    self.assertIs(self.value(held[0].choose(self.dep.Red)), True)

  def test_repl_add_keeps_scope(self):
    from curry.tools.repl import repl, commands
    self.write('Reader326', READER)
    prompt = repl.REPL([':load', str(self.root / 'Dep326.curry')])
    prompt.args = ['Reader326']
    commands.cmdAdd(prompt)
    reader, = prompt.added
    scope = commands.imports(prompt)
    path = self.root / 'Dep326.curry'
    before = path.stat().st_mtime_ns
    self.write('Dep326', NEW)
    stat = path.stat()
    if stat.st_mtime_ns <= before:
      os.utime(path, ns=(stat.st_atime_ns, before + 1))
    prompt.args = []
    commands.cmdReload(prompt)
    self.assertIsNot(prompt.module, self.dep)
    self.assertIsNot(prompt.added[0], reader)
    self.assertEqual([m.__name__ for m in commands.imports(prompt)],
        [m.__name__ for m in scope])
    with self.assertRaises(curry.StaleError):
      self.value(reader.choose(self.dep.Red))
    reader = prompt.added[0]
    self.assertIs(self.value(reader.choose(prompt.module.Red)), True)
    self.assertEqual(curry.show(self.value(curry.parse('colors',
        imports=commands.imports(prompt)))), '[Blue]')

  def test_unrelated_expression_and_module_stay_live(self):
    reader = self.reader()
    other = curry.compile('value :: Int\nvalue = 17', name='Other326')
    term = other.value
    parsed = curry.parse('value', imports=[other])
    version = getattr(other, '.version')
    curry.reload(self.dep, text=NEW)
    self.assertIs(getattr(other, '.version'), version)
    self.assertEqual(self.value(term), 17)
    self.assertEqual(self.value(parsed), 17)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_changed_import_order(self):
    self.write('Alpha326', READER.replace('Reader326', 'Alpha326'))
    self.write('Beta326', READER.replace('Reader326', 'Beta326'))
    alpha = curry.import_('Alpha326')
    beta = curry.import_('Beta326')
    self.write('Alpha326', 'module Alpha326 where\nimport Beta326\n'
        'value :: Bool\nvalue = choose makeReader\n')
    self.write('Beta326', READER.replace('Reader326', 'Beta326')
        .replace('makeReader = make', 'makeReader = Blue'))
    order = []
    publish = session._publish_replacement
    def observe(interp, module, *args, **kwds):
      result = publish(interp, module, *args, **kwds)
      order.append(module.__name__)
      return result
    with mock.patch.object(session, '_publish_replacement', observe):
      curry.reload(self.dep, text=NEW)
    self.assertEqual(order, ['Dep326', 'Beta326', 'Alpha326'])
    self.assertIs(self.value(alpha.value), False)
    self.assertIs(self.value(beta.choose(self.dep.Red)), True)

  def test_replacement_holds_gate_through_last_importer(self):
    from curry.backends.cxx.curryrtbindings import _curryrtbindings as native
    reader = self.reader()
    published, attempting, waiting = (threading.Event() for _ in range(3))
    publish = session._publish_replacement
    def observe(interp, module, *args, **kwds):
      result = publish(interp, module, *args, **kwds)
      if module is self.dep:
        published.set()
        self.assertTrue(attempting.wait(60), 'evaluation did not approach gate')
        self.assertTrue(waiting.wait(60), 'evaluation did not wait at gate')
      return result
    # Observe the gate wait counter from a third thread; the two workers
    # cannot execute Python callbacks while blocked in the native gate.
    count = native._test_heap_waits()
    from curry.utility.locking import native_metadata
    def evaluate():
      self.assertTrue(published.wait(60), 'target was not published')
      attempting.set()
      native_metadata(lambda: None)()
      return self.value(reader.choose(self.dep.Red))
    def observe_wait():
      self.assertTrue(attempting.wait(60), 'evaluation did not start')
      import time
      deadline = time.monotonic() + 60
      while native._test_heap_waits() == count:
        if time.monotonic() >= deadline: # timing-ok: 60 s hang guard
          raise AssertionError('evaluation never waited at gate')
      waiting.set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
      future = pool.submit(contextvars.Context().run, evaluate)
      observer = pool.submit(contextvars.Context().run, observe_wait)
      with mock.patch.object(session, '_publish_replacement', observe):
        curry.reload(self.dep, text=NEW)
      observer.result(timeout=60)
      self.assertIs(future.result(timeout=60), True)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_old_llvm_work_is_invalid_and_new_work_is_eligible(self):
    from curry.backends.cxx import llvmjit
    if not llvmjit.available():
      self.skipTest('the JIT is unavailable in this installation')
    reader = self.reader()
    # Capture a real compiled step, then queue and post old-generation work
    # without depending on the scheduling of a background compiler.
    info = reader.choose.symbol.info
    addresses = []
    set_step = rt.icurry_set_step
    def record(info, address, ticket):
      addresses.append(address)
      return set_step(info, address, ticket)
    with mock.patch.object(rt, 'icurry_set_step', record):
      llvmjit.compile(info, 'Reader326.choose')
    address = addresses[-1]
    ticket = rt.icurry_work(info)
    self.assertTrue(ticket.valid)
    llvmjit.enqueue(info, 'Reader326.choose')
    rt.icurry_post_step(ticket, address)
    curry.reload(self.dep, text=NEW)
    self.assertFalse(ticket.valid)
    self.assertFalse(any(name.startswith('Reader326.')
        for work, name in llvmjit._jit.pending))
    rt.icurry_apply_posted()
    self.assertFalse(rt.icurry_set_step(info, address, ticket))
    current = rt.icurry_work(reader.choose.symbol.info)
    self.assertTrue(current.valid)
    llvmjit.compile(reader.choose.symbol.info, 'Reader326.choose')
    self.assertTrue(rt.icurry_is_jit(reader.choose.symbol.info))
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_posted_cxx_importer_cannot_publish(self):
    code = r'''
import curry, pathlib, tempfile, os
from unittest import mock
from curry.interpreter import session
from curry.backends.cxx import tiered, curryrtbindings as rt
os.environ['SPRITE_JIT_THRESHOLD'] = '1'
curry.reset(interpret='new', jit='hot', jit_backend='cxx')
interp = curry._interpreter_
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    curry.path.insert(0, directory)
    old = 'module QueuedDep326 where\ndata Color = Red | Blue\n'
    new = old.replace('Red | Blue','Blue | Red')
    (root/'QueuedDep326.curry').write_text(old)
    (root/'QueuedReader326.curry').write_text('module QueuedReader326 where\nimport QueuedDep326\nchoose :: Color -> Bool\nchoose Red = True\nchoose Blue = False\n')
    dep=curry.import_('QueuedDep326')
    reader=curry.import_('QueuedReader326')
    wait=session.wait
    armed=[]
    def gap(*args, **kwds):
        wait(*args, **kwds)
        if not armed:
            armed.append(True)
            assert curry.eval(reader.choose(dep.Red)).one() is True
            assert rt.tiered_wait(60), 'old compile did not finish'
            assert rt.tiered_status()['swapped_modules'] == 0
    with mock.patch.object(session,'wait',gap):
        curry.reload(dep,text=new)
    assert rt.icurry_is_interpreted(reader.choose.symbol.info)
    results=tiered.poll(interp)
    assert not results, results
    assert curry.eval(reader.choose(dep.Red)).one() is True
    assert tiered.wait(60, interp), 'new work did not finish'
    assert not rt.icurry_is_interpreted(reader.choose.symbol.info)
    assert curry.eval(reader.choose(dep.Red)).one() is True
    tiered.cancel(interp)
    assert tiered.wait(60,interp), 'cancelled jobs did not finish'
print('ok')
'''
    proc = cytest.run_in_subprocess(code, 120, address_space=2000000000)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_compiled_importer_becomes_interpreted(self):
    # Compile in another process; this process never replaces a mapped file.
    self.write('Reader326', READER)
    code = '''import curry, pathlib
curry.reset(interpret='off', jit='off')
curry.path.insert(0, %r)
curry.import_('Reader326')
''' % str(self.root)
    built = cytest.run_in_subprocess(code, 120, address_space=2000000000)
    self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
    code = '''import cytest, curry
from curry.backends.cxx import curryrtbindings as rt
curry.reset(interpret='new', jit='off')
curry.path.insert(0, %r)
dep = curry.import_('Dep326')
reader = curry.import_('Reader326')
assert not rt.icurry_is_interpreted(reader.choose.symbol.info)
curry.reload(dep, text=%r)
assert rt.icurry_is_interpreted(reader.choose.symbol.info)
assert curry.eval(reader.choose(dep.Red)).one() is True
print('ok')
''' % (str(self.root), NEW)
    checked = cytest.run_in_subprocess(code, 120, address_space=2000000000)
    self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
    self.assertEqual(checked.stdout.splitlines(), ['ok'])


  def test_reversal_refused_before_retirement(self):
    reader = self.reader()
    self.write('Reader326', 'module Reader326 where\nvalue :: Int\nvalue = 2\n')
    state = cytest.raw.interp()._session
    versions = [getattr(m, '.version') for m in (self.dep, reader)]
    with self.assertRaisesRegex(curry.LoadError, 'Dep326.*Reader326.*reset'):
      curry.reload(self.dep, text='module Dep326 where\nimport Reader326\n'
          'number :: Int\nnumber = value\n')
    self.assertIs(cytest.raw.interp()._session, state)
    self.assertEqual(versions, [getattr(m, '.version') for m in (self.dep, reader)])
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_unloaded_bridge_orders_final_generations(self):
    self.write('Alpha326', 'module Alpha326 where\nimport Dep326\n'
        'value :: Int\nvalue = 1\ncolor = make\n')
    beta_text = 'module Beta326 where\nimport Dep326\nvalue :: Int\nvalue = 1\ncolor = make\n'
    self.write('Beta326', beta_text)
    alpha = curry.import_('Alpha326')
    beta = curry.import_('Beta326')
    self.write('Bridge326', 'module Bridge326 where\nimport qualified Beta326\n'
        'box :: [Int]\nbox = [Beta326.value]\n')
    self.write('Alpha326', 'module Alpha326 where\nimport Bridge326\n'
        'boxes :: [[Int]]\nboxes = [box]\n')
    self.write('Beta326', beta_text.replace('value = 1', 'value = 2'))
    self.assertNotIn('Bridge326', curry.modules)
    curry.reload(self.dep, text=NEW)
    bridge = curry.modules['Bridge326']
    self.assertEqual(self.value(beta.value), 2)
    self.assertEqual(curry.show(self.value(bridge.box)), '[2]')
    self.assertEqual(curry.show(self.value(alpha.boxes)), '[[2]]')
    self.assertNotIn('<value>', curry.inspect.getimpl(bridge.box))
    captured = dict(getHandle(bridge).icurry._loaded_generation.imports)
    self.assertIs(captured['Beta326'], getHandle(beta).icurry._loaded_generation)

  def test_cycle_refused_before_retirement(self):
    reader = self.reader()
    state = cytest.raw.interp()._session
    with self.assertRaisesRegex(curry.LoadError, 'Dep326.*Reader326.*reset'):
      curry.reload(self.dep, text=NEW.replace('where\n', 'where\nimport Reader326\n', 1))
    self.assertIs(cytest.raw.interp()._session, state)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_reserved_importer_refused_before_retirement(self):
    for name, importer in [('Data.List', 'Control.SetFunctions')]:
      with self.subTest(name=name):
        curry.reset(interpret='all', jit='off')
        held = curry.import_(importer)
        dep = curry.import_(name)
        state = cytest.raw.interp()._session
        version = getattr(held, '.version')
        with self.assertRaisesRegex(curry.LoadError, importer + '.*reset'):
          curry.reload(dep)
        self.assertIs(cytest.raw.interp()._session, state)
        self.assertIs(getattr(held, '.version'), version)
        self.assertTrue(curry.info(held).symbols)

  def test_reserved_target_refused_before_retirement(self):
    prelude = curry.import_('Prelude')
    state = cytest.raw.interp()._session
    with self.assertRaisesRegex(curry.LoadError, 'Prelude.*reset'):
      curry.reload(prelude)
    self.assertIs(cytest.raw.interp()._session, state)
    self.assertEqual(self.value(curry.parse('1 + 1')), 2)

  def test_metadata_reader_sees_retired_batch(self):
    reader = self.reader()
    self.write('Reader326', READER + 'added :: Int\nadded = 42\n')
    published, observed = threading.Event(), threading.Event()
    publish = session._publish_replacement
    records = [curry.info(m) for m in (self.dep, reader)]
    before = [set(record.symbols) for record in records]
    def pause(interp, module, *args, **kwds):
      result = publish(interp, module, *args, **kwds)
      if module is self.dep:
        published.set()
        self.assertTrue(observed.wait(60), 'metadata reader did not finish')
      return result
    def read():
      self.assertTrue(published.wait(60), 'target was not published')
      try:
        result = []
        for module in (self.dep, reader):
          try:
            result.append(set(curry.info(module).symbols))
          except curry.StaleError as error:
            self.assertIn('reload', str(error))
            result.append('retired')
        retained = []
        for record in records:
          for field in ('symbols', 'types', 'name', 'file'):
            try:
              value = getattr(record, field)
            except curry.StaleError as error:
              self.assertIn('reload', str(error))
              retained.append('retired')
            else:
              retained.append(('readable', field,
                  tuple(sorted(value)) if field in ('symbols', 'types') else value))
        return result, retained
      finally:
        observed.set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      future = pool.submit(contextvars.Context().run, read)
      with mock.patch.object(session, '_publish_replacement', pause):
        curry.reload(self.dep, text=NEW + 'added :: Int\nadded = 7\n')
      seen = future.result(timeout=60)
    self.assertEqual(seen[0], ['retired', 'retired'])
    self.assertEqual(seen[1], ['retired'] * 8)
    for old, module in zip(before, (self.dep, reader)):
      self.assertNotIn('added', old)
      self.assertIn('added', curry.info(module).symbols)
    for record, module in zip(records, (self.dep, reader)):
      self.assertEqual(set(record.symbols), set(curry.info(module).symbols))
      self.assertIn('added', record.symbols)
      self.assertEqual(record.name, curry.info(module).name)
      self.assertEqual(record.file, curry.info(module).file)
    curry.reset(interpret='all', jit='off')
    for record in records:
      for field in ('symbols', 'types', 'name', 'file'):
        with self.assertRaisesRegex(curry.StaleError, 'reset'):
          getattr(record, field)

  def test_metadata_read_spanning_reload_is_rejected(self):
    from curry.objects.terms import ModuleInfo
    record = curry.info(self.dep)
    reading, release = threading.Event(), threading.Event()
    original = ModuleInfo._symbol_cache
    def pause(metadata):
      result = original(metadata)
      if metadata is record:
        reading.set()
        self.assertTrue(release.wait(60), 'metadata read not released')
      return result
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      with mock.patch.object(ModuleInfo, '_symbol_cache', pause):
        future = pool.submit(contextvars.Context().run, lambda: record.symbols)
        try:
          self.assertTrue(reading.wait(60), 'metadata read did not start')
          curry.reload(self.dep, text=NEW)
        finally:
          release.set()
        with self.assertRaisesRegex(curry.StaleError, 'reload'):
          future.result(timeout=60)

  def test_importer_stamp_describes_checked_bytes(self):
    from curry.interpreter.import_ import edited_source
    reader = self.reader()
    path = self.write('Reader326', READER + 'added :: Int\nadded = 1\n')
    stamp = path.stat().st_mtime_ns
    original_wait = session.wait
    def edit(*args, **kwds):
      original_wait(*args, **kwds)
      self.write('Reader326', READER + 'added :: Int\nadded = 2\n')
      os.utime(path, ns=(stamp + 1000000000, stamp + 1000000000))
    with mock.patch.object(session, 'wait', edit):
      curry.reload(self.dep, text=NEW)
    self.assertEqual(self.value(reader.added), 1)
    self.assertEqual(getHandle(reader).source_mtime, stamp)
    self.assertEqual(edited_source(reader), str(path))

  def test_registry_retry_is_bounded_and_clean(self):
    reader = self.reader()
    other = curry.compile('value :: Int\nvalue = 1', name='Churn326')
    versions = [getattr(m, '.version') for m in (self.dep, reader)]
    state = cytest.raw.interp()._session
    preflight = session._preflight_reload
    attempts = []
    def changing(*args, **kwds):
      result = preflight(*args, **kwds)
      attempts.append(True)
      if len(attempts) > 8:
        raise AssertionError('reload retry is unbounded')
      setattr(other, '.version', object())
      return result
    with mock.patch.object(session, '_preflight_reload', changing):
      with self.assertRaisesRegex(curry.LoadError, 'changed.*retry'):
        curry.reload(self.dep, text=NEW)
    self.assertLessEqual(len(attempts), 8)
    self.assertIs(cytest.raw.interp()._session, state)
    self.assertEqual(versions, [getattr(m, '.version') for m in (self.dep, reader)])
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_jit_preparation_failure_resets(self):
    from curry.backends.cxx import llvmjit, tiered
    reader = self.reader()
    interp = cytest.raw.interp()
    # Hook only the reload's first call; recovery must use the real operation.
    for owner, name, signal in [(tiered, 'cancel', RuntimeError('cancel')),
                               (llvmjit, 'invalidate', KeyboardInterrupt('invalidate')),
                               (llvmjit, 'refresh', RuntimeError('refresh'))]:
      with self.subTest(name=name):
        if name != 'cancel':
          curry.reset(interpret='all', jit='off')
          self.dep = curry.import_(str(self.root / 'Dep326.curry'))
          reader = curry.import_(str(self.root / 'Reader326.curry'))
        state = interp._session
        operation = getattr(owner, name)
        calls = []
        def fail(*args, **kwds):
          if not calls:
            calls.append(True)
            operation(*args, **kwds)
            raise signal
          return operation(*args, **kwds)
        with mock.patch.object(owner, name, fail), \
             mock.patch.object(tiered, 'enabled', return_value=True):
          if isinstance(signal, Exception):
            with self.assertRaisesRegex(curry.LoadError, 'interpreter was reset'):
              curry.reload(self.dep, text=NEW)
          else:
            with self.assertRaises(KeyboardInterrupt) as caught:
              curry.reload(self.dep, text=NEW)
            self.assertTrue(any('interpreter was reset' in n
                for n in getattr(caught.exception, '__notes__', ())))
        self.assertTrue(calls)
        self.assertIsNot(interp._session, state)
        self.assertEqual(set(curry.modules), {'Prelude'})

  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_retained_expression_still_becomes_hot(self):
    code = r"""
import curry, os
from curry.backends.cxx import tiered, curryrtbindings as rt
os.environ['SPRITE_JIT_THRESHOLD'] = '1'
curry.reset(interpret='new', jit='hot', jit_backend='cxx')
interp = curry._interpreter_
dep = curry.compile('value :: Int\nvalue = 1', name='HotDep326')
term = curry.parse('1 + 2')
expression = interp._expression_modules[-1]
info = getattr(expression, '.symbols')['compiled_expression'].info
assert rt.icurry_is_interpreted(info)
curry.reload(dep, text='value :: Int\nvalue = 2')
assert curry.eval(term).one() == 3
assert tiered.wait(60, interp), 'expression work did not finish'
assert not rt.icurry_is_interpreted(info), 'retained expression lost its job'
tiered.cancel(interp)
assert tiered.wait(60, interp)
print('ok')
"""
    proc = cytest.run_in_subprocess(code, 120, address_space=2000000000)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])


  @unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
  def test_pending_expression_rearmed_once_during_transfer(self):
    code = r"""
import concurrent.futures, contextvars, threading, os
from unittest import mock
import curry
from curry import config, toolchain
from curry.backends.cxx import tiered, curryrtbindings as rt
os.environ['SPRITE_JIT_THRESHOLD'] = '1'
curry.reset(interpret='new', jit='hot', jit_backend='cxx')
interp = curry._interpreter_
dep = curry.compile('value :: Int\nvalue = 1', name='HotDep326')
attached, transfer, popped, finish = (threading.Event() for _ in range(4))
held, armed, paths = [], [], []
original = toolchain.str2module
loaded = tiered.module_loaded
state_lock = interp._state_lock
initial_expressions = interp._expression_modules
main_thread = threading.get_ident()
def pause(*args, **kwds):
    result = original(*args, **kwds)
    if config.is_expression_modname(kwds.get('modulename', '')):
        held.append(result[0])
        paths.append(tuple(args[2]))
        attached.set()
        assert transfer.wait(60), 'transfer not released'
    return result
class Registry(dict):
    def pop(self, name, *args):
        result = super().pop(name, *args)
        if held and name == held[0].__name__ and threading.get_ident() != main_thread:
            popped.set()
            assert finish.wait(60), 'transfer append not released'
        return result
class StateLock:
    def __enter__(self):
        state_lock.acquire()
        return self
    def __exit__(self, *exc):
        state_lock.release()
        if threading.get_ident() == main_thread and not transfer.is_set() \
                and interp._expression_modules is not initial_expressions:
            transfer.set()
            assert popped.wait(60), 'transfer did not pop the expression'
def arm(owner, module, path):
    if held and module is held[0]:
        armed.append(tuple(path))
    return loaded(owner, module, path)
with mock.patch.object(interp, '_modules', Registry(interp._modules)), \
     mock.patch.object(interp, '_state_lock', StateLock()), \
     mock.patch.object(toolchain, 'str2module', pause), \
     mock.patch.object(tiered, 'module_loaded', arm):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(contextvars.Context().run, lambda: curry.parse('1 + 2'))
        try:
            assert attached.wait(60), 'expression did not attach'
            info = getattr(held[0], '.symbols')['compiled_expression'].info
            assert rt.icurry_is_interpreted(info)
            curry.reload(dep, text='value :: Int\nvalue = 2')
        finally:
            transfer.set()
            finish.set()
        term = future.result(timeout=60)
        assert curry.eval(term).one() == 3
        assert tiered.wait(60, interp), 'expression work did not finish'
        assert not rt.icurry_is_interpreted(info), 'pending expression lost its job'
        assert armed == paths, ('expected one rearm with the effective path', armed, paths)
tiered.cancel(interp)
assert tiered.wait(60, interp)
print('ok')
"""
    proc = cytest.run_in_subprocess(code, 120, address_space=2000000000)
    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
    self.assertEqual(proc.stdout.splitlines(), ['ok'])

  def test_expression_transfer_is_not_an_importer(self):
    from curry import toolchain
    reader = self.reader()
    attached, release = threading.Event(), threading.Event()
    original = toolchain.str2module
    held = []
    def pause(*args, **kwds):
      result = original(*args, **kwds)
      if config.is_expression_modname(kwds.get('modulename', '')):
        held.append(result[0])
        attached.set()
        self.assertTrue(release.wait(60), 'expression transfer not released')
      return result
    def parse():
      try:
        return curry.parse('choose Red', imports=[reader, self.dep])
      except curry.StaleError as error:
        self.assertIn('reload', str(error))
        return None
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      with mock.patch.object(toolchain, 'str2module', pause):
        future = pool.submit(contextvars.Context().run, parse)
        try:
          self.assertTrue(attached.wait(60), 'expression did not attach')
          curry.reload(self.dep, text=NEW)
        finally:
          release.set()
        term = future.result(timeout=60)
    self.assertEqual(len(held), 1)
    self.assertNotIn(held[0].__name__, curry.modules)
    if term is not None:
      with self.assertRaises(curry.StaleError):
        self.value(term)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_expression_transfer_cannot_be_lost_by_filter(self):
    from curry import toolchain
    interp = cytest.raw.interp()
    curry.parse('True') # Keep one unrelated expression in the list.
    attached, release, progress = (threading.Event() for _ in range(3))
    original = toolchain.str2module
    held, parsing_thread = [], []
    state_lock = interp._state_lock
    class TransferLock:
      def __enter__(lock):
        if parsing_thread == [threading.get_ident()] and release.is_set():
          if not state_lock.acquire(False):
            progress.set() # Transfer is excluded by the filtering lock.
            state_lock.acquire()
        else:
          state_lock.acquire()
        return lock
      def __exit__(lock, *exc):
        state_lock.release()
        if parsing_thread == [threading.get_ident()] and release.is_set():
          progress.set() # The transfer's append completed without exclusion.
    def pause(*args, **kwds):
      result = original(*args, **kwds)
      if config.is_expression_modname(kwds.get('modulename', '')):
        held.append(result[0])
        attached.set()
        self.assertTrue(release.wait(60), 'expression transfer not released')
      return result
    class Expressions(list):
      def __iter__(items):
        yield from list(items[:])
        # Pause between reading the old list and assigning its filtered copy.
        release.set()
        self.assertTrue(progress.wait(60), 'transfer neither finished nor waited')
    interp._expression_modules = Expressions(interp._expression_modules)
    def parse():
      parsing_thread.append(threading.get_ident())
      try:
        return curry.parse('False')
      finally:
        progress.set() # Without exclusion, the append has completed.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      with mock.patch.object(toolchain, 'str2module', pause), \
           mock.patch.object(interp, '_state_lock', TransferLock()):
        future = pool.submit(contextvars.Context().run, parse)
        try:
          self.assertTrue(attached.wait(60), 'expression did not attach')
          curry.reload(self.dep, text=NEW)
        finally:
          release.set()
        term = future.result(timeout=60)
    self.assertIn(held[0], interp._expression_modules)
    self.assertIs(self.value(term), False)


  def test_cycle_between_importers_refused(self):
    self.write('Alpha326', MID.replace('Mid326', 'Alpha326'))
    self.write('Beta326', MID.replace('Mid326', 'Beta326'))
    alpha, beta = curry.import_('Alpha326'), curry.import_('Beta326')
    self.write('Alpha326', 'module Alpha326 where\nimport Beta326\nvalue = other\n')
    self.write('Beta326', 'module Beta326 where\nimport Alpha326\nother = value\n')
    state = cytest.raw.interp()._session
    with self.assertRaisesRegex(curry.LoadError, 'Alpha326.*Beta326|Beta326.*Alpha326') as error:
      curry.reload(self.dep, text=NEW)
    self.assertIn('cyclic', str(error.exception))
    self.assertIn('reset', str(error.exception))
    self.assertIs(cytest.raw.interp()._session, state)
    self.assertIs(self.value(alpha.choose(self.dep.Red)), True)
    self.assertIs(self.value(beta.choose(self.dep.Red)), True)

  def test_uncertifiable_graph_refused(self):
    reader = self.reader()
    self.write('Reader326', READER.replace('import Dep326',
        'import Dep326\nimport Absent326'))
    state = cytest.raw.interp()._session
    with self.assertRaisesRegex(curry.LoadError, 'Reader326.*Absent326.*reset'):
      curry.reload(self.dep, text=NEW)
    self.assertIs(cytest.raw.interp()._session, state)
    self.assertIs(self.value(reader.choose(self.dep.Red)), True)

  def test_system_io_reload_follows_loaded_import_graph(self):
    from curry.toolchain import _findcurry
    io = curry.import_('System.IO')
    either = curry.import_('Data.Either')
    interp = cytest.raw.interp()
    snapshot = session._reload_snapshot(interp)
    graph = {name: session._module_imports(module)
        for name, (module, version) in snapshot.items()}
    pending, dependencies = list(graph['System.IO']), set()
    while pending:
      name = pending.pop()
      if name not in dependencies:
        dependencies.add(name)
        pending.extend(graph.get(name, ()))
    imports_either = 'Data.Either' in dependencies
    reserved = _findcurry.reserved_module_names()
    state = interp._session
    native = dict(rt.Module.getall(interp._its))
    raw = {name: getHandle(module).icurry
        for name, (module, version) in snapshot.items()}
    if imports_either and 'System.IO' in reserved:
      with self.assertRaisesRegex(curry.LoadError, r"runtime module 'System\.IO'.*reset"):
        curry.reload(either)
      self.assertEqual(session._reload_snapshot(interp), snapshot)
      self.assertEqual(dict(rt.Module.getall(interp._its)), native)
      for name, (module, version) in snapshot.items():
        self.assertIs(getHandle(module).icurry, raw[name])
    else:
      self.assertIs(curry.reload(either), either)
      self.assertIsNot(getattr(either, '.version'), snapshot['Data.Either'][1])
      self.assertIs(curry.modules['System.IO'], io)
      if imports_either:
        self.assertIsNot(getattr(io, '.version'), snapshot['System.IO'][1])
        self.assertIsNot(getHandle(io).icurry, raw['System.IO'])
      else:
        self.assertIs(getattr(io, '.version'), snapshot['System.IO'][1])
        self.assertIs(getHandle(io).icurry, raw['System.IO'])
    self.assertIs(interp._session, state)
    self.assertTrue(curry.info(io).symbols)
    self.assertEqual(curry.show(self.value(io.ReadMode)), 'ReadMode')
    self.assertIs(self.value(either.isLeft(curry.parse('Left 1'))), True)

  def test_refused_preflight_products_remain_safe(self):
    code = r"""
import curry, pathlib, json, os, sys, subprocess, shutil, sqlite3, hashlib
from contextlib import closing
from curry import cache
from curry.toolchain import _interfaceview
from curry.objects.handle import getHandle
mode = MODE
root = pathlib.Path(DIRECTORY) / 'residue'
root.mkdir()
directory = str(root)
os.environ['SPRITE_CACHE_FILE'] = str(root/'cache.db')
os.environ['SPRITE_PRODUCT_CACHE'] = str(root/'products')
os.environ['SPRITE_JIT_CACHE'] = str(root/'jit')
cache.reset()
curry.reset(interpret='all', jit='off')
curry.path.insert(0,directory)
old = 'module FileDep326 where\nvalue :: Int\nvalue = 1\n'
new = old.replace('Int', 'Bool').replace('value = 1', 'value = True')
(root/'FileDep326.curry').write_text(old)
(root/'FileReader326.curry').write_text('module FileReader326 where\nimport FileDep326\nreadValue :: Int\nreadValue = value\n')
(root/'New326.curry').write_text('module New326 where\nimport FileDep326\nbox = [value]\n')
(root/'FileAlpha326.curry').write_text('module FileAlpha326 where\nimport FileDep326\nold = value\n')
dep=curry.import_('FileDep326')
alpha=curry.import_('FileAlpha326')
if mode == 'importer':
    (root/'FileAlpha326.curry').write_text('module FileAlpha326 where\nimport New326\nboxes = [box]\n')
else:
    (root/'New326.curry').write_text('module New326 where\nbox :: [Int]\nbox = [1]\n')
reader=curry.import_('FileReader326')
state = curry._interpreter_._session
versions = [getattr(m,'.version') for m in (dep,reader)]
before = set(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())
views=set(_interfaceview._views)
try:
    curry.reload(dep,text=new if mode == 'importer' else new.replace('where\n', 'where\nimport New326\n'))
except Exception as e:
    print('refusal',type(e).__name__,str(e))
else:
    raise AssertionError('expected refusal')
after=set(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())
print('files added',json.dumps(sorted(after-before)))
print('new interface views',len(set(_interfaceview._views)-views))
print('views files',json.dumps(sorted(set(p.relative_to(pathlib.Path(v[1])).as_posix() for k,v in _interfaceview._views.items() if k not in views for p in pathlib.Path(v[1]).rglob('*') if p.is_file()))))
with closing(sqlite3.connect(root/'cache.db')) as db:
    print('cache rows', db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
assert state is curry._interpreter_._session
assert versions == [getattr(m,'.version') for m in (dep,reader)]
assert curry.eval(reader.readValue).one() == 1
# Snapshot before either read can repair the refused check's products.
# The test parent owns all directories until this child and its children exit.
def manifest(path):
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in path.rglob('*') if p.is_file()}
residue = manifest(root)
same, fresh, clean_root = (root.parent / name for name in ('same', 'fresh', 'clean'))
for destination in (same, fresh, clean_root):
    shutil.copytree(root, destination)
    assert manifest(destination) == residue, 'copy changed refused products'
curry.path[0] = str(same)
os.environ['SPRITE_CACHE_FILE'] = str(same/'cache.db')
os.environ['SPRITE_PRODUCT_CACHE'] = str(same/'products')
os.environ['SPRITE_JIT_CACHE'] = str(same/'jit')
cache.reset()
n=curry.import_('New326')
actual=(curry.show(curry.eval(n.box).one()),str(curry.typeof(n.box)))
assert manifest(fresh) == residue, 'same-session import repaired fresh-process input'
def check(path, clean=False):
    code='import curry; curry.reset(interpret="all", jit="off"); curry.path.insert(0,%r); n=curry.import_("New326"); print(curry.show(curry.eval(n.box).one()),str(curry.typeof(n.box)))' % str(path)
    env = dict(os.environ, SPRITE_CACHE_FILE='' if clean else str(path/'cache.db'),
               SPRITE_PRODUCT_CACHE=str(path/'products'), SPRITE_JIT_CACHE=str(path/'jit'))
    result=subprocess.run([sys.executable,'-c',code],env=env,capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stderr
    return result.stdout.strip()
result=check(fresh)
assert manifest(clean_root) == residue, 'earlier checks repaired clean-build input'
shutil.rmtree(clean_root/'.curry')
for name in ('products', 'jit'):
    if (clean_root/name).exists():
        shutil.rmtree(clean_root/name)
clean=check(clean_root, clean=True)
print(mode, 'same session',actual,'new process',result,'clean',clean)
assert actual==('[1]','[Int]')
assert result==clean=='[1] [Int]'
assert manifest(root) == residue, 'checks modified the original refused products'

"""
    for mode in ('target', 'importer'):
      with self.subTest(mode=mode):
        directory = self.root / mode
        directory.mkdir()
        proc = cytest.run_in_subprocess(
            'MODE = %r\nDIRECTORY = %r\n' % (mode, str(directory)) + code,
            120, address_space=2000000000)
        print(proc.stdout)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == '__main__':
  unittest.main()
