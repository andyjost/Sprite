'''Issue #346: temporary import contexts restore the caller after one exit interrupt.'''
import cytest # from ./lib; must be first
import unittest
from unit_issue345 import run_child


CONTEXTS = r'''
def selection(interp):
  return {
      'path': (type(interp)._using_path.__wrapped__, interp._path_view),
      'effective': (_frontend.effective_imports.__wrapped__, _frontend._effective_imports),
      'inputs': (_findcurry.loader_inputs.__wrapped__, _findcurry._loader_inputs),
      'resolving': (_findcurry.resolving.__wrapped__, _findcurry._translation_interp)
  }[kind]

@contextlib.contextmanager
def caller_value(interp):
  function, variable = selection(interp)
  token = None
  if nondefault:
    from curry.interpreter import Interpreter
    resolver = Interpreter({'backend': 'cxx', 'interpret': 'all', 'jit': 'off'})
    value = {
        'path': list(curry.path), 'effective': True,
        'inputs': _findcurry._LoaderInputs(None, interp), 'resolving': resolver
    }[kind]
    token = variable.set(value)
  try:
    yield function, variable, variable.get()
  finally:
    if token is not None:
      variable.reset(token)

boundaries, resumed, active = [], set(), set()
with fixture('Discovery', literate=True) as (interp, caller, source, path):
  with caller_value(interp) as (function, variable, previous_value):
    # Discovery assumes successful single-yield contexts.
    # Keep an entered frame active across its yield; its next call resumes it.
    def record(frame, event, arg):
      if frame.f_code is function.__code__:
        if event == 'call':
          if frame in active:
            resumed.add(frame)
          active.add(frame)
        if event == 'line' and frame in resumed and len(active) == 1:
          if frame.f_lineno not in boundaries:
            boundaries.append(frame.f_lineno)
        if event == 'return' and frame in resumed:
          resumed.remove(frame)
          active.remove(frame)
      return record
    previous = sys.gettrace()
    try:
      sys.settrace(record)
      curry.import_(path)
    finally:
      sys.settrace(previous)
      active.clear()
      resumed.clear()
assert boundaries, ('no context cleanup boundaries', kind)

for target in boundaries:
  with fixture('Exit%d' % target, literate=True) as (interp, caller, source, path):
    with caller_value(interp) as (function, variable, previous_value):
      direct = _frontend.searchdirs(str(path), [str(caller)])
      with inject(function, target, outer=True):
        curry.import_(path)
      assert variable.get() is previous_value, ('context leaked', kind, target)
      assert _frontend.searchdirs(str(path), [str(caller)]) == direct
      def later(name):
        return curry.eval(curry.import_(name + path.stem).value).one()
      for local, remote in (('LaterLocal', 'LaterThread'), ('ResetLocal', 'ResetThread')):
        assert later(local) == 11, ('caller path changed', kind, local)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
          assert pool.submit(later, remote).result(timeout=30) == 11
        public_recovery(path)
        assert variable.get() is previous_value, ('reset changed caller context', kind)
    assert _frontend.searchdirs(str(path), [str(caller)])[0] == str(source)
print('all context cleanup boundaries passed', kind, nondefault, len(boundaries))
'''


class TestIssue346(cytest.TestCase):
  def scenario(self, kind):
    for nondefault in (False, True):
      with self.subTest(nondefault=nondefault):
        result = run_child('kind = %r\nnondefault = %r\n'
            % (kind, nondefault) + CONTEXTS, tag='346')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

  def test_path(self):
    self.scenario('path')

  def test_effective_imports(self):
    self.scenario('effective')

  def test_loader_inputs(self):
    self.scenario('inputs')

  def test_resolving(self):
    self.scenario('resolving')


if __name__ == '__main__':
  unittest.main()
