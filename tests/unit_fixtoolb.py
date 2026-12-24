'''Work counts and unchanged results for the FIXTOOLB translation batch.'''
import cytest # from ./lib; must be first
from curry import common
from curry.icurry import types
from curry.icurry.analysis import aliases, monadic
from curry.interpreter import optimize
from curry.toolchain.flat2icurry import casecompletion, compiler
from curry.toolchain.flat2icurry import flatcurry as fc, icurrytypes as ic
from types import SimpleNamespace
from unittest.mock import patch
import collections, cProfile, curry, sys, unittest


def function(name, expr, arity=0):
  return types.IFunction('M.' + name, arity, modulename='M',
      body=types.IFuncBody(types.IBlock([], [], types.IReturn(expr))))


def chain(n, cycle=False):
  functions = [function('f%d' % i, types.IFCall('M.f%d' % (i + 1), []))
               for i in range(n)]
  end = types.IFCall('M.f0', []) if cycle else types.ILit(types.IInt(7))
  functions.append(function('f%d' % n, end))
  return types.IModule('M', [], [], functions)


class TestAliases(cytest.TestCase):
  def test_pass_work(self):
    counts = []
    for n in (256, 512):
      module = chain(n)
      interp = SimpleNamespace(modules={'M': module},
                               backend=SimpleNamespace(backend_name='cxx'))
      with patch.object(aliases, 'lookup_function', wraps=aliases.lookup_function) as lookup:
        optimize.optimize(interp, module, [('%s.opt.inline_aliases', optimize.inline_aliases)])
      counts.append(lookup.call_count)
      for i in range(n):
        self.assertEqual(module.functions['f%d' % i].body.block.stmt.expr.symbolname,
                         'M.f%d' % n)
      self.assertLessEqual(counts[-1], 3 * (n + 1))
    self.assertLessEqual(counts[1], 2 * counts[0] + 2)
    print('497 pass lookups:', counts)

  def test_cycle_and_stops(self):
    for n in (256, 512):
      module = chain(n, cycle=True)
      module.functions['prefix'] = function('prefix', types.IFCall('M.f0', []))
      resolver = aliases._AliasResolver({'M': module})
      with patch.object(aliases, 'lookup_function', wraps=aliases.lookup_function) as lookup:
        for f in module.functions.values():
          self.assertEqual(resolver(f.fullname, 0), f.fullname)
      self.assertEqual(lookup.call_count, n + 2)
    module = chain(2)
    resolver = aliases._AliasResolver({'M': module})
    self.assertEqual(resolver('M.f0', 1), 'M.f0')
    self.assertEqual(resolver('Missing.f', 0), 'Missing.f')
    self.assertEqual(resolver('M.f0', 0), 'M.f2')
    # A fresh pass sees changed bodies and newly loaded modules.
    module.functions['f2'].body.block.stmt.expr = types.IFCall('Missing.f', [])
    self.assertEqual(aliases.resolve_alias('M.f0', {'M': module}, 0), 'M.f2')
    missing = types.IModule('Missing', [], [], [types.IFunction('Missing.f', 0,
        body=types.IFuncBody(types.IBlock([], [], types.IReturn(types.ILit(types.IInt(9))))))])
    self.assertEqual(aliases.resolve_alias('M.f0', {'M': module, 'Missing': missing}, 0),
                     'Missing.f')


class TestMonadic(cytest.TestCase):
  @cytest.hardreset
  def test_compile_beyond_stack_limit(self):
    counts = []
    for n in (4096, 8192):
      curry.reset(interpret='new')
      source = '\n'.join('f%05d :: Int -> Int\nf%05d x = f%05d x' % (i, i, i + 1)
                         for i in range(n))
      source += '\nf%05d :: Int -> Int\nf%05d x = x' % (n, n)
      profile = cProfile.Profile()
      profile.enable()
      try:
        module = curry.compile(source, name='FixtoolbDepth%d' % n)
      finally:
        profile.disable()
      work = [sum(s.callcount for s in profile.getstats() if s.code is code)
              for code in (aliases.lookup_function.__code__,
                           monadic.set_monadic_metadata.__code__)]
      self.assertLessEqual(work[0], 6 * n)
      self.assertEqual(work[1], n + 1)
      self.assertEqual(list(curry.eval(module.f00000(7))), [7])
      counts.append(work)
    self.assertLessEqual(counts[1][0], 2 * counts[0][0] + 2)
    self.assertLessEqual(counts[1][1], 2 * counts[0][1])
    print('497/498 compiled alias lookups and monadic calls:', counts)

  def test_deep_call_graph_work(self):
    counts, depths = [], []
    for n in (4096, 8192):
      module = chain(n)
      count, depth = 0, 0
      def profile(frame, event, arg):
        nonlocal count, depth
        if event == 'call' and frame.f_code is monadic._lookupfunction.__code__:
          count += 1
          d = 0
          while frame:
            d += 1
            frame = frame.f_back
          depth = max(depth, d)
      sys.setprofile(profile)
      try:
        for f in module.functions.values():
          self.assertFalse(monadic.set_monadic_metadata(f, {'M': module}))
      finally:
        sys.setprofile(None)
      self.assertEqual(count, n)
      self.assertTrue(all(f.metadata['all.monadic'] is False
                          for f in module.functions.values()))
      counts.append(count)
      depths.append(depth)
    self.assertEqual(counts[1], 2 * counts[0])
    self.assertEqual(depths[0], depths[1])
    print('498 call edges:', counts, 'Python stack depths:', depths)

  def test_monadic_and_unsafe_and_cycles(self):
    for n in (32, 64):
      module = chain(n)
      module.functions['f%d' % n].update_metadata({'all.flags': common.F_MONADIC})
      self.assertTrue(monadic.set_monadic_metadata(module.functions['f0'], {'M': module}))
      self.assertTrue(all(f.metadata['all.monadic'] is True
                          for f in module.functions.values()))
    module = chain(2, cycle=True)
    self.assertFalse(monadic.set_monadic_metadata(module.functions['f0'], {'M': module}))
    effect = function('effect', types.ILit(types.IInt(0)))
    effect.update_metadata({'all.flags': common.F_MONADIC})
    safe = function('safe', types.IFCall('System.IO.Unsafe.unsafePerformIO',
                                       [types.IFCall('M.effect', [])]))
    cycle = function('cycle', types.IFCall('M.root', []))
    root = function('root', types.ICCall('M.Pair', [types.IFCall('M.cycle', []),
                                                 types.IFCall('M.effect', [])]))
    module = types.IModule('M', [], [], [effect, safe, cycle, root])
    self.assertFalse(monadic.set_monadic_metadata(safe, {'M': module}))
    self.assertTrue(monadic.set_monadic_metadata(root, {'M': module}))
    # Preserve the old DFS's completed False result on the back edge.
    self.assertIs(cycle.metadata['all.monadic'], False)
    self.assertFalse(monadic.set_monadic_metadata(None, {'M': module}))


class CountedSequence(list):
  def __init__(self, values):
    super().__init__(values)
    self.work = 0

  def __iter__(self):
    for value in super().__iter__():
      self.work += 1
      yield value

  def __getitem__(self, key):
    value = super().__getitem__(key)
    if isinstance(key, slice):
      self.work += len(value)
    return value


class TestRecursiveBindings(cytest.TestCase):
  def test_work_and_assignments(self):
    counts = []
    for n in (256, 512):
      bindings = CountedSequence((i, ic.ICCall(('M', 'Cons', 0),
          [ic.ILit(ic.IInt(i)), ic.IVar((i + 1) % n)])) for i in range(n))
      result = compiler.recursive_assigns(bindings)
      self.assertEqual(result, [ic.INodeAssign(i, [1], ic.IVar(i + 1))
                                for i in range(n - 1)])
      self.assertLessEqual(bindings.work, 2 * n)
      counts.append(bindings.work)
    self.assertEqual(counts[1], 2 * counts[0])
    print('500 binding items:', counts)

  def test_repeated_binding_and_self_reference(self):
    bindings = [(0, ic.IVar(1)), (1, ic.IVar(0)), (0, ic.IVar(0)),
                (2, ic.IVar(8))]
    self.assertEqual(compiler.recursive_assigns(bindings), [
        ic.INodeAssign(0, [], ic.IVar(1)), ic.INodeAssign(1, [], ic.IVar(0)),
        ic.INodeAssign(0, [], ic.IVar(0))])


def constructor_case(n):
  names = [('M', 'C%d' % i) for i in range(n)]
  decls = [(('M', 'T'), [(name, 0) for name in names])]
  branches = [fc.Branch(fc.Pattern(name, []), fc.Var(i))
              for i, name in reversed(list(enumerate(names)))]
  return decls, fc.Case(fc.Flex, fc.Var(0), branches)


class TestCaseCompletion(cytest.TestCase):
  def test_branch_work_and_order(self):
    counts = []
    for n in (64, 128):
      decls, case = constructor_case(n)
      profile = cProfile.Profile()
      profile.enable()
      result = casecompletion.complete_exp(decls, case)
      profile.disable()
      count = sum(s.callcount for s in profile.getstats()
                  if s.code is fc.Branch.pattern.fget.__code__)
      self.assertEqual(result.branches, list(reversed(case.branches)))
      self.assertLess(count, 40 * n)
      counts.append(count)
    self.assertLessEqual(counts[1], 2 * counts[0] + 4)
    print('501 branch property reads:', counts)

  def test_type_lookup_work(self):
    counts = []
    for n in (64, 128):
      decls = CountedSequence((('M', 'T%d' % i), [(('M', 'C%d' % i), 0)])
                             for i in range(n))
      case = fc.Case(fc.Flex, fc.Var(0),
          [fc.Branch(fc.Pattern(('M', 'C%d' % (n - 1)), []), fc.Var(0))])
      prog = fc.Prog('M', [], [], [fc.Func(('M', 'f%d' % i), 1, fc.Public,
          fc.TVar(0), fc.Rule([0], case)) for i in range(n)], [])
      self.assertEqual(casecompletion.complete_prog(decls, prog), prog)
      self.assertEqual(decls.work, n)
      counts.append(decls.work)
    self.assertEqual(counts[1], 2 * counts[0])
    print('501 declaration items:', counts)

  def test_missing_duplicates_and_preserved_order(self):
    decls, case = constructor_case(3)
    first = case.branches[0]
    duplicate = fc.Branch(first.pattern, fc.Var(99))
    case = fc.Case(fc.Flex, fc.Var(0), [first, duplicate, case.branches[1]])
    result = casecompletion.complete_exp(decls, case)
    self.assertEqual(result.branches, [casecompletion.failed_branch(('M', 'C0'), 0),
                                      case.branches[2], first])
    preserved = fc.Case(fc.Flex, fc.Var(0), list(reversed(result.branches)))
    self.assertEqual(casecompletion.complete_exp(decls, preserved, True), preserved)
    literal = fc.Case(fc.Rigid, fc.Var(0),
                     [fc.Branch(fc.LPattern(fc.Intc(1)), fc.Var(1))])
    self.assertEqual(casecompletion.complete_exp([], literal), literal)
    with self.assertRaisesRegex(casecompletion.Flat2ICurryError,
                                "^Type of constructor 'C2' not found!$"):
      casecompletion.complete_exp([], case)
    # Duplicate constructor declarations have always used the first type.
    self.assertEqual(casecompletion.complete_exp(decls + [(('M', 'Other'),
        [(('M', 'C2'), 0)])], case), result)


class CountedPath(list):
  entries = 0

  def __add__(self, rhs):
    result = super().__add__(rhs)
    type(self).entries += len(result)
    return type(self)(result)


class TestVariablePaths(cytest.TestCase):
  def test_work_with_and_without_variable_leaves(self):
    for variable in (False, True):
      counts = []
      for n in (256, 512):
        expr = ic.IVar(7) if variable else ic.ICCall(('M', 'Z', 0), [])
        for _ in range(n):
          expr = ic.ICCall(('M', 'S', 1), [expr])
        appends = 0
        def profile(frame, event, arg):
          nonlocal appends
          if (event == 'c_call' and frame.f_code is compiler.var_pos.__code__
              and getattr(arg, '__name__', '') == 'append'):
            appends += 1
        CountedPath.entries = 0
        with patch.object(compiler, 'list', CountedPath, create=True):
          sys.setprofile(profile)
          try:
            result = compiler.var_pos([], expr)
          finally:
            sys.setprofile(None)
        self.assertEqual(result, [(7, [0] * n)] if variable else [])
        self.assertEqual(CountedPath.entries, n if variable else 0)
        work = appends + CountedPath.entries
        self.assertLessEqual(work, 3 * n + 1)
        counts.append(work)
      self.assertLessEqual(counts[1], 2 * counts[0] + 1)
      print('504 variable=%s path work:' % variable, counts)

  def test_paths_order_prefix_and_errors(self):
    shared = ic.IOr(ic.IVar(1), ic.IFPCall(('M', 'f', 0), 1, [ic.IVar(2)]))
    expr = ic.ICCall(('M', 'Pair', 0), [shared, shared,
        ic.IVarAccess(0, [1]), ic.ILit(ic.IInt(4)),
        ic.ICPCall(('M', 'C', 0), 1, [ic.IVar(3)])])
    prefix = [9]
    result = compiler.var_pos(prefix, expr)
    self.assertEqual(result, [(1, [9, 0, 0]), (2, [9, 0, 1, 0]),
                              (1, [9, 1, 0]), (2, [9, 1, 1, 0]),
                              (3, [9, 4, 0])])
    result[0][1].append(99)
    self.assertEqual(prefix, [9])
    self.assertEqual(result[2], (1, [9, 1, 0]))
    with self.assertRaisesRegex(TypeError, '^not an ICurry expression: 17$'):
      compiler.var_pos([], 17)


class CountedFunctions(collections.OrderedDict):
  work = 0

  def values(self):
    table = self
    values = super().values()
    class Values:
      def __iter__(self):
        for value in values:
          table.work += 1
          yield value

      def __reversed__(self):
        for value in reversed(values):
          table.work += 1
          yield value
    return Values()


class TestGrowingFunctionQueue(cytest.TestCase):
  def test_new_function_suffix_work_and_order(self):
    counts = []
    for n in (64, 128):
      functions = [function('f%d' % i, types.ILit(types.IInt(i))) for i in range(n)]
      module = types.IModule('M', [], [], functions)
      module.functions = CountedFunctions(module.functions)
      interp = SimpleNamespace(modules={'M': module},
                               backend=SimpleNamespace(backend_name='cxx'))
      visited = []
      def grow(interp, f, module):
        visited.append(f.name)
        if f.name.startswith('f'):
          for suffix in ('a', 'b'):
            name = 'g' + f.name[1:] + suffix
            module.functions[name] = function(name, types.ILit(types.IInt(0)))
      # A custom optimizer keeps its behavior even if it uses the alias key.
      optimize.optimize(interp, module, [('%s.opt.inline_aliases', grow)])
      self.assertEqual(visited, ['f%d' % i for i in range(n)] +
          ['g%d%s' % (i, suffix) for i in range(n) for suffix in ('a', 'b')])
      self.assertLessEqual(module.functions.work, 12 * n)
      counts.append(module.functions.work)
    self.assertEqual(counts[1], 2 * counts[0])
    print('500 optimizer queue function items:', counts)


if __name__ == '__main__':
  unittest.main()
