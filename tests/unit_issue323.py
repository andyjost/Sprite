'''Issue #323: attachment must use the captured dependency generations.'''
import cytest # from ./lib; must be first
import re, unittest
from unit_free_threading import CHILD


FIXTURE = r'''
def sources323(root):
  dep_source = root / 'Dep323.curry'
  dep_source.write_text('module Dep323 where\ndata Color = Red | Blue\n', encoding='ascii')
  source = root / 'Reader323.curry'
  source.write_text('module Reader323 where\nimport Dep323\n'
      'choose :: Color -> Bool\nchoose Red = True\nchoose Blue = False\n'
      'make :: Color\nmake = Red\n', encoding='ascii')
  return dep_source, source
'''


def scenario_modules(text, suffix):
  if suffix == '323':
    return text
  return text.replace('Dep323', 'Dep' + suffix).replace(
      'Reader323', 'Reader' + suffix)


def run_scenario(test, code):
  match = re.search(r'(?:^|\.)unit_issue(\d+)$', type(test).__module__)
  suffix = match.group(1) if match else '323'
  text = scenario_modules(CHILD + FIXTURE + code, suffix)
  proc = cytest.run_in_subprocess(text, 180, address_space=2 << 30)
  test.assertEqual(proc.returncode, 0, proc.stderr)
  return proc.stdout.splitlines()


AUDIT_SCENARIO = r'''
from curry.backends.cxx import image
from curry.toolchain import _findcurry
curry.reset(interpret='all', jit='off')
interp = cytest.raw.interp()
with tempfile.TemporaryDirectory() as directory:
  root = pathlib.Path(directory)
  dep_source, source = sources323(root)
  curry.path.insert(0, directory)
  dep = curry.import_(dep_source)
  plan = plans.makeplan(interp, flags=plans.MAKE_ICURRY)
  icyfile = curry.toolchain.makecurry(plan, str(source), [directory], is_sourcefile=True)
  path, header = image.ensure(interp, icyfile, [directory], importing=True)
  if route == 'header_copies':
    copies = [dict(header), dict(header, name=header['name']),
        json.loads(json.dumps(header))]
    for copied in copies:
      with mock.patch.object(image, '_bind', side_effect=AssertionError('bound unchecked header')), \
           mock.patch.object(image, 'ensure', return_value=(path, copied)):
        try:
          image.load(interp, icyfile, [directory])
        except curry.CompileError as exc:
          assert 'Reader323' in str(exc) and 'witness' in str(exc), str(exc)
        else:
          raise AssertionError('accepted a lost witness')
    # Explicit standalone callers are warned and checked anew, not trusted
    # as a preparation receipt. This includes the heap-edge test helper.
    with mock.patch.object(image.logger, 'warning') as warned:
      raw = image.attach(interp, str(source), path, dict(header))
    assert warned.call_count == 1
    assert raw._image_inputs['Dep323'] is getHandle(dep).icurry
    module = interp._import_(raw)
    assert curry.eval(module.choose(module.make)).one() is True
  elif route == 'generation_without_witness':
    module = curry.import_(source)
    raw = getHandle(module).icurry
    generation = raw._loaded_generation
    assert generation.image is not None
    del raw._image_inputs
    with mock.patch.object(image, '_witness', wraps=image._witness) as walked:
      retained_path, retained = image.ensure(interp, icyfile, [directory], importing=True)
    assert walked.call_count == 1
    assert retained_path == generation.image
    assert retained.inputs['Dep323'] is getHandle(dep).icurry
    assert image.attach(interp, str(source), retained_path, retained).fullname == 'Reader323'
  elif route == 'witness_without_generation':
    module = curry.import_(source)
    raw = getHandle(module).icurry
    from curry import icurry
    # An in-memory declaration has no products or captured generation.
    memory = icurry.IModule('Dep323', [], [], [])
    assert not hasattr(memory, '_loaded_generation')
    raw._image_inputs = dict(raw._image_inputs, Dep323=memory)
    assert _findcurry.loaded_generation('Dep323', interp) is not None
    _findcurry.capture_generation(module, interp)
    assert dict(raw._loaded_generation.imports)['Dep323'] is None
  else:
    raise AssertionError(route)
print('ok')
'''


class TestIssue323(cytest.TestCase):


  def test_header_copies_lose_witness_loudly(self):
    self.assertEqual(run_scenario(self, "route = 'header_copies'\n" + AUDIT_SCENARIO), ['ok'])


  def test_witness_without_generation_records_none(self):
    self.assertEqual(run_scenario(self,
        "route = 'witness_without_generation'\n" + AUDIT_SCENARIO), ['ok'])


  def test_generation_image_without_retained_witness(self):
    self.assertEqual(run_scenario(self,
        "route = 'generation_without_witness'\n" + AUDIT_SCENARIO), ['ok'])



if __name__ == '__main__':
  unittest.main()
