'''Issue #335: parent packages expose only completed child modules.'''
import cytest # from ./lib; must be first
import unit_free_threading as concurrency


class TestIssue335(cytest.TestCase):
  child = concurrency.TestFreeThreading.child

  def test_namespace_child_construction_succeeds(self):
    self.check_construction(module_parent=False, fail=False)

  def test_namespace_child_construction_fails(self):
    self.check_construction(module_parent=False, fail=True)

  def test_module_child_construction_succeeds(self):
    self.check_construction(module_parent=True, fail=False)

  def test_module_child_construction_fails(self):
    self.check_construction(module_parent=True, fail=True)

  def check_construction(self, module_parent, fail):
    self.child('module_parent, fail = %r, %r\n' % (module_parent, fail) + r'''
from curry.interpreter.import_ import load
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = pathlib.Path(directory)
  (root / 'Parent').mkdir()
  (root / 'Parent' / 'Child.curry').write_text(
      'module Parent.Child where\nanswer :: Int\nanswer = 42\n', encoding='ascii')
  if module_parent:
    (root / 'Parent.curry').write_text('module Parent where\n', encoding='ascii')
  curry.path.insert(0, directory)
  parent = curry.import_('Parent')
  entered, observed = threading.Event(), threading.Event()
  escaped, namespace_entries = [], []
  original = load.loadSymbols
  registry = interp.modules

  def paused(interp, raw, module, *args, **kwargs):
    if getattr(raw, 'fullname', None) == 'Parent.Child':
      # Construction still resolves itself through the private registry.
      assert interp.modules is not registry
      assert interp.modules['Parent.Child'] is module
      entered.set()
      assert observed.wait(20), 'reader did not inspect the parent'
      if fail:
        raise ValueError('injected construction failure')
    return original(interp, raw, module, *args, **kwargs)

  def reader():
    assert entered.wait(20), 'importer did not reach symbol construction'
    try:
      try:
        escaped.append(parent.Child)
      except AttributeError:
        pass
      if not module_parent and 'Child' in getHandle(parent).icurry:
        namespace_entries.append(getHandle(parent).icurry['Child'])
      assert interp.modules is registry
      assert 'Parent.Child' not in registry
    finally:
      observed.set()

  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    future = pool.submit(reader)
    with mock.patch.object(load, 'loadSymbols', paused):
      try:
        child = curry.import_('Parent.Child')
      except ValueError as error:
        assert fail and str(error) == 'injected construction failure'
      else:
        assert not fail, 'construction should have failed'
    future.result(timeout=20)
  assert not escaped, 'the unfinished child escaped through its parent'
  assert not namespace_entries, 'the unfinished child entered the namespace'
  if fail:
    assert not hasattr(parent, 'Child')
    assert 'Parent.Child' not in registry
    if not module_parent:
      assert 'Child' not in getHandle(parent).icurry
    # A failed construction must also leave the name available for retry.
    child = curry.import_('Parent.Child')
  assert parent.Child is child is registry['Parent.Child']
  if not module_parent:
    assert getHandle(parent).icurry['Child'] is getHandle(child).icurry
  assert curry.eval(child.answer).one() == 42
print('ok')
''')

  def test_namespace_child_publication_rolls_back(self):
    self.check_publication(module_parent=False)

  def test_module_child_publication_rolls_back(self):
    self.check_publication(module_parent=True)

  def check_publication(self, module_parent):
    self.child('module_parent = %r\n' % module_parent + r'''
importer = importlib.import_module('curry.interpreter.import_')
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = pathlib.Path(directory)
  (root / 'Parent').mkdir()
  (root / 'Parent' / 'Child.curry').write_text(
      'module Parent.Child where\nanswer :: Int\nanswer = 42\n', encoding='ascii')
  if module_parent:
    (root / 'Parent.curry').write_text('module Parent where\n', encoding='ascii')
  curry.path.insert(0, directory)
  parent = curry.import_('Parent')
  registry = interp.modules
  publish = importer._ImportTransaction.publish
  injected = []

  def broken(transaction, mapping, key, value):
    publish(transaction, mapping, key, value)
    if mapping is registry and key == 'Parent.Child':
      assert parent.Child is value
      assert 'answer' in getHandle(value).symbols
      if not module_parent:
        assert getHandle(parent).icurry['Child'] is getHandle(value).icurry
      injected.append(key)
      raise ValueError('injected publication failure')

  with mock.patch.object(importer._ImportTransaction, 'publish', broken):
    try:
      curry.import_('Parent.Child')
    except ValueError as error:
      assert str(error) == 'injected publication failure'
    else:
      raise AssertionError('publication should have failed')
  assert injected == ['Parent.Child']
  assert not hasattr(parent, 'Child')
  assert 'Parent.Child' not in registry
  if not module_parent:
    assert 'Child' not in getHandle(parent).icurry
  child = curry.import_('Parent.Child')
  assert parent.Child is child is registry['Parent.Child']
  if not module_parent:
    assert getHandle(parent).icurry['Child'] is getHandle(child).icurry
  assert curry.eval(child.answer).one() == 42
print('ok')
''')
