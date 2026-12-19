import cytest # from ./lib; must be first
import curry
from curry.exceptions import EvaluationError
import re


CONSTANTS = (
    ('curryCompiler', 'String'),
    ('curryCompilerMajorVersion', 'Int'),
    ('curryCompilerMinorVersion', 'Int'),
    ('curryCompilerRevisionVersion', 'Int'),
    ('curryRuntime', 'String'),
    ('curryRuntimeMajorVersion', 'Int'),
    ('curryRuntimeMinorVersion', 'Int'),
    ('baseVersion', 'String'),
    ('installDir', 'FilePath'))


def declarations(module):
  return ('module %s where\ntype FilePath = String\n' % module
      + ''.join('%s :: %s\n%s external\n' % (name, type_, name)
          for name, type_ in CONSTANTS))


class TestIssue443(cytest.TestCase):
  def check_distribution(self):
    package = curry.compile(declarations('Language.Curry.Distribution'))
    library = curry.import_('Curry.Compiler.Distribution')
    unrelated = curry.compile(declarations('Issue443UnrelatedDistribution'))
    for name, _ in CONSTANTS:
      with self.subTest(constant=name):
        self.assertEqual(curry.eval(package[name]).one(),
                         curry.eval(library[name]).one())
      with self.subTest(unrelated=name):
        message = (unrelated[name].fullname
            + ': not implemented (no primitive in the runtime)')
        with self.assertRaisesRegex(EvaluationError, re.escape(message)):
          curry.eval(unrelated[name]).one()

  @cytest.with_flags(interpret='all', jit='off')
  def test_interpreted(self):
    self.check_distribution()

  @cytest.with_flags(interpret='off', jit='off')
  def test_compiled(self):
    self.check_distribution()
