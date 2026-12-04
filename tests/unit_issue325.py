'''Issue #325: a reset cannot publish an attachment from its old session.'''
import cytest # from ./lib; must be first
import json
import unittest
from unit_issue323 import run_scenario


RESET_SCENARIO = r'''
from curry.toolchain import _loadcurry
from curry.backends.cxx import curryrtbindings as rt
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
prepared, reset = threading.Event(), threading.Event()
entered, published = threading.Event(), threading.Event()
local = threading.local()
loadcurry = curry.toolchain.loadcurry
measured = {}
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  source = root / 'Owner325.curry'
  source.write_text('module Owner325 where\nvalue :: Bool\nvalue = True\n', encoding='ascii')
  curry.path.insert(0, directory)
  old_session = interp._session
  def loaded(*args, **kwds):
    if reuse and getattr(local, 'importing', False):
      entered.set()
      assert published.wait(60), 'competing import did not publish'
    result = loadcurry(*args, **kwds)
    if result.fullname == 'Owner325' and getattr(local, 'importing', False) and not prepared.is_set():
      assert ('Owner325' in interp.modules) == reuse
      prepared.set()
      assert reset.wait(60), 'reset did not complete'
    return result
  def importing():
    local.importing = True
    try:
      module = curry.import_(source)
    except curry.StaleError as error:
      assert ('no longer current' if remove else 'reset during an import') in str(error), str(error)
      assert 'Owner325' not in interp.modules
      measured.update(stale=True, message=str(error))
      module = curry.import_(source)
    else:
      measured['stale'] = False
    native = rt.Module.getall(interp._its)['Owner325']
    info = getHandle(module).symbols['value'].info
    registered = native.get_infotable('value')
    measured.update(published=interp.modules['Owner325'] is module,
        current_session=getattr(module, '.session') is interp._session,
        native_matches=registered is not None and
            rt.icurry_address(registered) == rt.icurry_address(info),
        value=curry.eval(module.value).one())
    # Only resolve the later consumer if the native registry has the symbol;
    # the old failure would otherwise hide the ownership measurement.
    if measured['native_matches']:
      later = curry.compile('module Later325 where\nimport Owner325\n'
          'answer :: Bool\nanswer = value\n')
      measured['later_value'] = curry.eval(later.answer).one()
    else:
      measured['later_value'] = None
  def resetting():
    if reuse:
      assert entered.wait(60), 'first importer did not reach loader'
      curry.import_(source)
      published.set()
    assert prepared.wait(60), 'import did not reach its hand-off'
    if remove:
      from curry.utility.locking import native_metadata
      native_metadata(getHandle(interp.modules['Owner325']).unlink)(interp)
      assert interp._session is old_session
    else:
      curry.reset(interpret='all', jit='off')
      assert interp._session is not old_session
    reset.set()
  with mock.patch.object(curry.toolchain, 'loadcurry', loaded):
    together(importing, resetting)
assert prepared.is_set() and reset.is_set()
print(json.dumps(measured, sort_keys=True))
print('ok')
'''


class TestIssue325(cytest.TestCase):
  def check_reset(self, reuse, remove=False):
    lines = run_scenario(self, 'reuse, remove = %r, %r\n' % (reuse, remove) + RESET_SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    state = json.loads(lines[0])
    print(json.dumps(state, sort_keys=True))
    self.assertTrue(state['published'])
    self.assertTrue(state['current_session'])
    self.assertTrue(state['value'])
    self.assertTrue(state['native_matches'], state)
    self.assertIs(state['later_value'], True)
    self.assertTrue(state['stale'], state)

  def test_reset_after_loader_before_importer(self):
    self.check_reset(False)

  def test_reset_after_loader_reuses_a_published_descriptor(self):
    self.check_reset(True)

  def test_unlinked_warm_descriptor_cannot_be_republished(self):
    self.check_reset(True, remove=True)


if __name__ == '__main__':
  unittest.main()
