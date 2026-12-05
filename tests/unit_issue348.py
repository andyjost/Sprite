'''Issue #348: a retained type record belongs to one module generation.'''
import cytest # from ./lib; must be first
import curry


OLD = 'data Color = Red | Blue\n'
NEW = 'data Color = Green | Red | Blue\n'


class TestTypeRecords(cytest.TestCase):
  def fixture(self):
    curry.reset(interpret='all', jit='off')
    owner = curry.compile(OLD, name='Dep348')
    return owner, curry.info(owner).types['Color']

  def test_00_successful_reload(self):
    owner, kept = self.fixture()
    self.assertEqual([str(c) for c in kept.constructors], ['Red', 'Blue'])
    curry.reload(owner, text=NEW)
    self.assertEqual([str(c) for c in curry.info(owner).types['Color'].constructors],
        ['Green', 'Red', 'Blue'])
    with self.assertRaisesRegex(curry.StaleError, 'reload'):
      tuple(kept.constructors)

  def readers(self, kept):
    return {name: lambda name=name: getattr(kept, name) for name in (
        'name', 'fullname', 'module', 'constructors', 'cls', 'datatype', 'icurry')}

  def test_removed_constructor_and_removed_type(self):
    for text in ('data Color = Green | Blue\n', 'data Other = Other\n'):
      owner, kept = self.fixture()
      old_hash = hash(kept)
      index = {kept: 'held'}
      raw = kept._datatype
      curry.reload(owner, text=text)
      for name, read in self.readers(kept).items():
        with self.subTest(text=text, name=name):
          with self.assertRaisesRegex(curry.StaleError, 'Dep348.Color.*reload'):
            read()
      self.assertEqual(hash(kept), old_hash)
      self.assertEqual(index[kept], 'held')
      self.assertEqual(kept, raw)
      self.assertEqual(kept, kept)

  def test_reset_rejects_all_attributes(self):
    owner, kept = self.fixture()
    old_hash = hash(kept)
    curry.reset(interpret='all', jit='off')
    for name, read in self.readers(kept).items():
      with self.subTest(name=name):
        with self.assertRaisesRegex(curry.StaleError, 'reset'):
          read()
    self.assertEqual(hash(kept), old_hash)

  def test_reads_during_reload_are_rejected(self):
    import concurrent.futures, contextvars, threading
    from unittest import mock
    from curry.interpreter import session
    owner, kept = self.fixture()
    retired, observed = threading.Event(), threading.Event()
    original = session._publish_replacement
    def pause(*args, **kwds):
      retired.set()
      self.assertTrue(observed.wait(60), 'record reader did not finish')
      return original(*args, **kwds)
    def read():
      self.assertTrue(retired.wait(60), 'reload did not retire the module')
      try:
        for name, action in self.readers(kept).items():
          with self.subTest(name=name):
            with self.assertRaisesRegex(curry.StaleError, 'reload'):
              action()
      finally:
        observed.set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      future = pool.submit(contextvars.Context().run, read)
      with mock.patch.object(session, '_publish_replacement', pause):
        curry.reload(owner, text=NEW)
      future.result(timeout=60)

  def test_read_spanning_reload_is_rejected(self):
    import concurrent.futures, contextvars, threading
    from unittest import mock
    from curry.objects import CurryDataType
    owner, kept = self.fixture()
    reading, released = threading.Event(), threading.Event()
    original = CurryDataType.name
    def pause(datatype):
      result = original.__get__(datatype)
      if datatype is kept._datatype:
        reading.set()
        self.assertTrue(released.wait(60), 'record read was not released')
      return result
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      with mock.patch.object(CurryDataType, 'name', property(pause)):
        future = pool.submit(contextvars.Context().run, lambda: kept.name)
        try:
          self.assertTrue(reading.wait(60), 'record read did not start')
          curry.reload(owner, text='data Other = Other\n')
        finally:
          released.set()
        with self.assertRaisesRegex(curry.StaleError, 'reload'):
          future.result(timeout=60)

  def test_read_error_spanning_reload_is_stale(self):
    import concurrent.futures, contextvars, threading
    from unittest import mock
    from curry.objects.terms import ModuleInfo
    owner, kept = self.fixture()
    metadata = curry.info(owner)
    reading, released = threading.Event(), threading.Event()
    original = ModuleInfo._symbol_cache
    def pause(record):
      if record is metadata:
        reading.set()
        self.assertTrue(released.wait(60), 'record read was not released')
        raise KeyError('Red')
      return original(record)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      with mock.patch.object(ModuleInfo, '_symbol_cache', pause):
        future = pool.submit(contextvars.Context().run, lambda: kept.constructors)
        try:
          self.assertTrue(reading.wait(60), 'record read did not start')
          curry.reload(owner, text='data Other = Other\n')
        finally:
          released.set()
        with self.assertRaisesRegex(curry.StaleError, 'reload'):
          future.result(timeout=60)

  def test_constructor_class_exposes_same_checked_record(self):
    owner, kept = self.fixture()
    cls = curry.info(owner).types['Color'].cls
    self.assertIs(owner.Red.datatype, kept)
    self.assertIsInstance(owner.Red, cls)
    curry.reload(owner, text=NEW)
    with self.assertRaisesRegex(curry.StaleError, 'reload'):
      kept.cls
    self.assertIsNot(curry.info(owner).types['Color'].cls, cls)
