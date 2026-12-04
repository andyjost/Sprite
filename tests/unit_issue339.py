'''Issue #339: a failed attachment leaves native C++ work armed.'''
import cytest # from ./lib; must be first
import json
import unittest
from curry import config
from unit_issue323 import run_scenario
from unit_issue327 import FAILED_CXX_SCENARIO


# Observe native work separately from the Python records above. Per-module
# cancellation needs runtime/binding support; interpreter-wide cancellation
# would discard unrelated compiles (#339).
ARMED_CXX_SCENARIO = FAILED_CXX_SCENARIO.replace(
    "  assert key not in tiered._state.records, 'failed attachment kept C++ record'\n"
    "  assert key not in tiered._state.pending, 'failed attachment kept pending record'\n"
    "  assert key not in tiered._state.modules, 'failed attachment kept module reference'\n", '').replace(
    '  assert curry.eval(module.value).one() is True',
    "  before = rt.tiered_status()\n"
    "  rt.icurry_set_hot_threshold(interp._its, 1, llvm=False)\n"
    "  assert curry.eval(module.value).one() is True\n"
    "  assert tiered.wait(timeout=60, interp=interp), 'native work did not finish'\n"
    "  after = rt.tiered_status()\n"
    "  print(json.dumps(dict(before=before, after=after), sort_keys=True))")


@unittest.skipIf(config.cxx_tool() is None, 'no C++ compiler is installed')
class TestFailedArmedAttachment(cytest.TestCase):
  def setUp(self):
    lines = run_scenario(self, ARMED_CXX_SCENARIO)
    self.assertEqual(lines[-1:], ['ok'])
    self.state = json.loads(lines[0])
    print(json.dumps(self.state, sort_keys=True))

  @unittest.expectedFailure # #339: no per-module native cancellation binding.
  def test_failed_attachment_does_not_arm_its_retry(self):
    self.assertEqual(self.state['after'], self.state['before'])


if __name__ == '__main__':
  unittest.main()
