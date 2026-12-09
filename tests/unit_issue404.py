"""A retired compiled library is retained once across repeated resets."""
import cytest
import json


class TestIssue404(cytest.TestCase):
  def test_repeated_resets_keep_library_once(self):
    result = cytest.run_in_subprocess(r"""
import curry
import json
import sys
from curry.backends.cxx.interface import _retired_libraries as kept
curry.reset(interpret='new', jit='off')
curry.import_('Prelude')
curry.reset()
before = tuple(kept)
print(json.dumps({'retired_libraries': len(before)}))
if not before:
    sys.exit(0)
for _ in range(320):
    curry.reset()
assert len(kept) == len(before), (len(kept) - len(before), len({id(x) for x in kept}))
assert all(any(old is current for current in kept) for old in before)
assert len(kept) == len({id(x) for x in kept})
assert curry.eval(curry.import_('Prelude').id(7)).one() == 7
""", 240)
    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    if not json.loads(result.stdout)['retired_libraries']:
      self.skipTest('child loaded no compiled library')
