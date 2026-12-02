'''Issue #320: image optimization must not bind shared package children.'''
import cytest # from ./lib; must be first
import unittest
import unit_free_threading as concurrency


class TestIssue320(cytest.TestCase):
  child = concurrency.TestFreeThreading.child

  def test_namespace_replacement_during_image_optimization(self):
    self.child(r'''
from curry.backends.cxx import image
from curry.icurry import analysis
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
entered, observed = threading.Event(), threading.Event()
optimize = interp._optimize
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = pathlib.Path(directory)
  (root / 'Image320').mkdir()
  source = root / 'Image320' / 'Child.curry'
  source.write_text('module Image320.Child where\nvalue = True\n', encoding='ascii')
  parent = root / 'Image320.curry'
  parent.write_text('module Image320 where\nanswer = True\n', encoding='ascii')
  curry.path.insert(0, directory)
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  curry.toolchain.makecurry(plan, str(parent), [directory], is_sourcefile=True)
  registry = interp.modules

  def paused(module):
    # A public import calls the optimizer again during materialization;
    # pause only the first call, while the image's private bindings stand.
    if module.fullname == 'Image320.Child' and not entered.is_set():
      assert interp.modules is not registry
      assert analysis.lookup_module(module.fullname, interp.modules) is module
      assert getattr(_productlock._local, 'held', {})
      entered.set()
      assert observed.wait(60), 'reader did not finish while optimizer was bound'
    return optimize(module)

  with mock.patch.object(interp, '_optimize', paused):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
      writer = pool.submit(curry.import_, source)
      try:
        assert entered.wait(60), 'writer did not enter optimizer'
        assert interp.modules is registry and 'Image320.Child' not in registry
        # Production reader: namespace replacement preserves Python children
        # named by the package ICurry. A compiler-only child has no attribute.
        loaded = curry.import_(parent)
        assert curry.eval(loaded.answer).one() is True
        assert not hasattr(loaded, 'Child')
      finally:
        observed.set()
        writer.result(timeout=60)
print('ok')
''')

  def test_namespace_image_bytes(self):
    self.check_image_bytes(module_prefix=False)

  def test_module_prefix_image_bytes(self):
    self.check_image_bytes(module_prefix=True)

  def check_image_bytes(self, module_prefix):
    self.child('module_prefix = %r\n' % module_prefix + r'''
from curry import icurry
from curry.backends.cxx import image
from curry.icurry import analysis
from curry.utility.binding import binding
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=sys.platform == 'win32') as directory:
  root = pathlib.Path(directory)
  (root / 'A').mkdir()
  (root / 'D').mkdir()
  (root / 'D' / 'E.curry').write_text(
      'module D.E where\nflipBool :: Bool -> Bool\n'
      'flipBool True = False\nflipBool False = True\n', encoding='ascii')
  source = root / 'A' / 'B.curry'
  source.write_text(
      'module A.B where\nimport D.E\n'
      'count :: Int -> Int\ncount n = if n <= 0 then 0 else 1 + count (n - 1)\n'
      'answer :: Bool\nanswer = flipBool True\n', encoding='ascii')
  curry.path.insert(0, directory)
  if module_prefix:
    (root / 'A.curry').write_text('module A where\nvalue = True\n', encoding='ascii')
    curry.import_('A')
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  optimize, passes = image.optimize, interp._optimize
  checked = []

  def checked_optimize(owner, module, currypath=None, summaries=None):
    assert summaries is not None
    entries = [(module.fullname, module)] + [
        (getHandle(dep).fullname, summary) for dep, summary in summaries]
    def check(complete):
      # The complete module and every dependency must resolve directly,
      # even when the prefix itself is a module instead of a package.
      for name, summary in entries:
        assert owner.modules[name] is summary
        assert analysis.lookup_module(name, owner.modules) is summary
        for fun in summary.functions.values():
          assert analysis.lookup_function(fun.fullname, owner.modules) is fun
      assert not isinstance(complete.functions['count'].body.block, icurry.IExempt)
      passes(complete)
      assert 'all.inline_body' not in complete.functions['count'].metadata
      assert complete.functions['answer'].metadata.get('all.inline_body')
      checked.append(complete)
    with mock.patch.object(owner, '_optimize', check):
      return optimize(owner, module, currypath, summaries)

  def legacy_binding(owner, module, currypath=None, summaries=None):
    # Retain the old package bindings as a byte-for-byte reference, like
    # the object/interpreted comparison of #308. No second thread runs here.
    with contextlib.ExitStack() as stack:
      for name, summary in [(module.fullname, module)] + [
          (getHandle(dep).fullname, summary) for dep, summary in summaries]:
        parent, _, local = name.rpartition('.')
        package = owner.modules.get(parent)
        package_ir = getattr(package, '.icurry', package)
        if isinstance(package_ir, icurry.IPackage):
          stack.enter_context(binding(package_ir, local, summary))
      return checked_optimize(owner, module, currypath, summaries)

  # Load dependency images before installing hooks meant for A.B alone.
  curry.import_('D.E')
  with mock.patch.object(image, 'optimize', legacy_binding):
    path, _ = image.ensure(interp, icyfile)
  reference = pathlib.Path(path).read_bytes()
  pathlib.Path(path).unlink()
  with mock.patch.object(image, 'optimize', checked_optimize):
    path, _ = image.ensure(interp, icyfile)
  actual = pathlib.Path(path).read_bytes()
  assert len(checked) == 2, 'both images must run all optimizer passes'
  assert actual == reference, 'package binding changed the image bytes'
  output = os.environ.get('IMGPUB1_IMAGES')
  if output:
    pathlib.Path(output).mkdir(parents=True, exist_ok=True)
    pathlib.Path(output, 'module.img' if module_prefix else 'namespace.img').write_bytes(actual)
  loaded = curry.import_('A.B')
  assert curry.eval(loaded.count(3)).one() == 3
  assert curry.eval(loaded.answer).one() is False
print('ok')
''')


if __name__ == '__main__':
  unittest.main()
