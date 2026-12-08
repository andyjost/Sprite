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
      'module Parent.Child where\nanswer :: Int\nanswer = 42\n'
      'ident :: Int -> Int\nident x = x\n', encoding='ascii')
  if module_parent:
    (root / 'Parent.curry').write_text('module Parent where\n', encoding='ascii')
  curry.path.insert(0, directory)
  parent = curry.import_('Parent')
  registry = interp.modules
  publish = importer._ImportTransaction.publish
  injected, escaped, held = [], [], []
  entered, observed, rolled_back = [threading.Event() for _ in range(3)]

  def reader():
    assert entered.wait(20), 'publication did not pause'
    try:
      escaped.append(parent.Child)
    finally:
      observed.set()
    assert rolled_back.wait(20), 'publication did not roll back'
    check_stale()

  def check_stale():
    module, = escaped
    term, function = held
    uses = [
        ('symbol lookup', lambda: module.answer),
        ('call', lambda: function(1)),
        ('eval', lambda: curry.eval(term).one()),
        ('typeof', lambda: curry.typeof(term)),
        ('show', lambda: curry.show(term)),
    ]
    for name, use in uses:
      try:
        use()
      except curry.StaleError:
        pass
      else:
        raise AssertionError(name + ' accepted a rolled-back module')

  module_loaded = interp.backend.module_loaded

  def loaded(owner, module, path):
    module_loaded(owner, module, path)
    if module.__name__ == 'Parent.Child':
      # Capture terms before the publication takes the Python state lock.
      held.extend((module.answer, module.ident))

  def broken(transaction, mapping, key, value):
    publish(transaction, mapping, key, value)
    if mapping is registry and key == 'Parent.Child':
      assert parent.Child is value
      assert 'answer' in getHandle(value).symbols
      if not module_parent:
        assert getHandle(parent).icurry['Child'] is getHandle(value).icurry
      injected.append(key)
      entered.set()
      assert observed.wait(20), 'reader did not retain the published child'
      raise ValueError('injected publication failure')

  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    future = pool.submit(reader)
    try:
      with mock.patch.object(importer._ImportTransaction, 'publish', broken), \
           mock.patch.object(interp.backend, 'module_loaded', loaded):
        try:
          curry.import_('Parent.Child')
        except ValueError as error:
          assert str(error) == 'injected publication failure'
        else:
          raise AssertionError('publication should have failed')
    finally:
      rolled_back.set()
    future.result(timeout=20)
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
  check_stale()
print('ok')
''')

  def test_namespace_compiler_child_succeeds(self):
    self.check_compiler(module_parent=False, fail=False)

  def test_namespace_compiler_child_fails(self):
    self.check_compiler(module_parent=False, fail=True)

  def test_module_compiler_child_succeeds(self):
    self.check_compiler(module_parent=True, fail=False)

  def test_module_compiler_child_fails(self):
    self.check_compiler(module_parent=True, fail=True)

  def check_compiler(self, module_parent, fail):
    self.child('module_parent, fail = %r, %r\n' % (module_parent, fail) + r'''
from curry.backends.cxx import image, curryrtbindings as rt
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = pathlib.Path(directory)
  (root / 'Parent' / 'Middle').mkdir(parents=True)
  source = root / 'Parent' / 'Middle' / 'Child.curry'
  source.write_text('module Parent.Middle.Child where\nanswer :: Int\nanswer = 42\n',
      encoding='ascii')
  if module_parent:
    (root / 'Parent' / 'Middle.curry').write_text(
        'module Parent.Middle where\n', encoding='ascii')
  curry.path.insert(0, directory)
  parent = curry.import_('Parent.Middle')
  outer = interp.modules['Parent']
  # A prior namespace binding must survive the compiler's temporary child.
  from curry import icurry
  package = icurry.IPackage('Parent.Middle.Child')
  package.filename = str(source.with_suffix(''))
  previous = interp._import_(package)
  registry = interp.modules
  entered, observed = threading.Event(), threading.Event()
  escaped, namespace_entries = [], []
  write = image.write

  def paused(owner, raw, *args, **kwargs):
    if raw.fullname == 'Parent.Middle.Child' and interp.modules is not registry:
      module = interp.modules[raw.fullname]
      assert 'answer' in getHandle(module).symbols
      assert interp.modules is not registry
      entered.set()
      assert observed.wait(20), 'reader did not inspect compiler child'
      if fail:
        raise ValueError('injected compiler failure')
    return write(owner, raw, *args, **kwargs)

  def reader():
    assert entered.wait(20), 'compiler did not import its temporary child'
    try:
      escaped.append(parent.Child)
      assert outer.Middle is parent
      if not module_parent:
        namespace_entries.append(getHandle(parent).icurry['Child'])
      assert interp.modules is registry
      assert registry['Parent.Middle.Child'] is previous
    finally:
      observed.set()

  plan = plans.makeplan(flags=plans.MAKE_ICURRY)
  icy = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    future = pool.submit(reader)
    with mock.patch.object(image, 'write', paused):
      try:
        toolchain.ICurry2Cpp(interp)(icy, [directory], is_sourcefile=True)
      except ValueError as error:
        assert fail and str(error) == 'injected compiler failure'
      else:
        assert not fail, 'compiler should have failed'
    future.result(timeout=20)
  assert entered.is_set()
  assert parent.Child is previous
  assert registry['Parent.Middle.Child'] is previous
  assert 'Parent.Middle.Child' not in rt.Module.getall(interp._its)
  assert escaped == [previous], 'temporary compiler child escaped through its parent'
  if not module_parent:
    assert namespace_entries == [getHandle(previous).icurry]
    assert getHandle(parent).icurry['Child'] is getHandle(previous).icurry
  child = curry.import_(source)
  assert parent.Child is child
  assert curry.eval(child.answer).one() == 42
print('ok')
''')
