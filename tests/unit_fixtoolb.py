'''Work counts and unchanged results for the FIXTOOLB translation batch.'''
import cytest # from ./lib; must be first
from curry import common
from curry.icurry import types
from curry.icurry.analysis import aliases, monadic, inlining
from curry.interpreter import optimize
from curry.toolchain.flat2icurry import casecompletion, caselifting, compiler
from curry.toolchain.flat2icurry import flatcurry as fc, icurrytypes as ic
from types import SimpleNamespace
from unittest.mock import patch
import collections, copy, cProfile, curry, unittest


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
  def test_inliner_new_alias_edge_work(self):
    for default in (False, True):
      counts = []
      for n in (64, 128):
        module = chain(n)
        ident = function('ident', types.IVar(1), arity=1)
        ident.body.block.vardecls = [types.IVarDecl(1)]
        ident.body.block.assigns = [types.IVarAssign(1, types.IVarAccess(0, [0]))]
        module.functions['ident'] = ident
        for i in range(n):
          name = 'g%d' % i
          module.functions[name] = function(name,
              types.IFCall('M.ident', [types.IFCall('M.f0', [])]))
        interp = SimpleNamespace(modules={'M': module}, flags={},
                                 backend=SimpleNamespace(backend_name='cxx'))
        # Count actual edge inspections, not lookups hidden by the name memo.
        with patch.object(aliases, 'alias_target', wraps=aliases.alias_target) as edges:
          if default:
            optimize.optimize(interp, module)
          else:
            optimize.optimize(interp, module,
                [('%s.opt.inline_calls', optimize.inline_calls)])
        counts.append(edges.call_count)
        for i in range(n):
          self.assertEqual(module.functions['g%d' % i].body.block.stmt.expr.symbolname,
                           'M.f%d' % (n if default else 2 * inlining.MAX_DEPTH - 1))
      print('H1 new aliases, default=%s edge inspections:' % default, counts)
      with self.subTest(default=default):
        self.assertLessEqual(counts[0], 8 * 64)
        self.assertLessEqual(counts[1], 2 * counts[0] + 8)

  def test_specialization_keeps_unrelated_alias_memo(self):
    counts = []
    for n in (64, 128):
      module = chain(n)
      callee = function('_def#helper', types.ILit(types.IInt(1)))
      shape = SimpleNamespace(body=callee.body)
      for i in range(n):
        name = 'g%d' % i
        module.functions[name] = function(name, types.ICCall('M.Box', []))
      interp = SimpleNamespace(modules={'M': module}, flags={},
                               backend=SimpleNamespace(backend_name='cxx'))
      def rewrite(inliner, f):
        if f.name.startswith('g'):
          self.assertEqual(inliner.resolve_alias('M.f0', 0), 'M.f%d' % n)
          # Distinct keys exercise the production specialization callback.
          callee.fullname = 'M._def#' + f.name
          inliner.specialize(callee, shape, types.IFCall(callee.fullname, []), True)
      with patch.object(inlining.Inliner, 'rewrite', rewrite), \
           patch.object(aliases, 'alias_target', wraps=aliases.alias_target) as edges:
        optimize.optimize(interp, module,
            [('%s.opt.inline_calls', optimize.inline_calls)])
      counts.append(edges.call_count)
      self.assertEqual(len(module._dictionary_specializations), n)
    print('H1 specialization edge inspections:', counts)
    self.assertLessEqual(counts[0], 2 * 64)
    self.assertLessEqual(counts[1], 2 * counts[0] + 2)

  def test_alias_invalidation_dependencies_and_work(self):
    class CountedDict(dict):
      work = 0
      def pop(self, *args):
        self.work += 1
        return super().pop(*args)
      def get(self, *args):
        self.work += 1
        return super().get(*args)

    counts = []
    for n in (64, 128):
      module = chain(n, cycle=True)
      module.functions['prefix'] = function('prefix', types.IFCall('M.f0', []))
      module.functions['stable'] = function('stable', types.ILit(types.IInt(9)))
      resolver = aliases._AliasResolver({'M': module})
      self.assertEqual(resolver('M.prefix', 0), 'M.prefix')
      self.assertEqual(resolver('M.stable', 0), 'M.stable')
      resolver.dependents = CountedDict(resolver.dependents)
      # Break the cycle: every predecessor changes, the unrelated endpoint
      # remains cached. The reverse-index walk must be linear, not recursive.
      module.functions['f%d' % n].body.block.stmt.expr = types.ILit(types.IInt(7))
      resolver.invalidate('M.f%d' % n)
      counts.append(resolver.dependents.work)
      self.assertEqual(resolver.resolved, {('M.stable', 0): 'M.stable'})
      with patch.object(aliases, 'alias_target', wraps=aliases.alias_target) as edges:
        for f in module.functions.values():
          expected = 'M.stable' if f.name == 'stable' else 'M.f%d' % n
          self.assertEqual(resolver(f.fullname, 0), expected)
      self.assertEqual(edges.call_count, n + 2)
      # Repeated retargeting removes old reverse edges instead of accumulating
      # a history of invalidated generations.
      for i in range(n):
        root = module.functions['f%d' % n]
        root.body.block.stmt.expr = types.IFCall('M.absent%d' % i, [])
        resolver.invalidate(root.fullname)
        self.assertEqual(resolver('M.prefix', 0), root.fullname)
        self.assertEqual(len(resolver.dependencies), n + 3)
        self.assertEqual(len(resolver.dependents), n + 4)
    print('H1 dependent invalidation index operations:', counts)
    self.assertLessEqual(counts[0], 8 * 64)
    self.assertLessEqual(counts[1], 2 * counts[0] + 2)

    # Stopped edges must be remembered even without a resolved target entry.
    for missing in (False, True):
      module = chain(2)
      module.functions['f2'].body.block.stmt.expr = types.IFCall('M.stop', [])
      if not missing:
        module.functions['stop'] = function('stop', types.IVar(1), arity=1)
      resolver = aliases._AliasResolver({'M': module})
      self.assertEqual(resolver('M.f0', 0), 'M.f2')
      module.functions['stop'] = function('stop', types.ILit(types.IInt(8)))
      resolver.invalidate('M.stop')
      self.assertEqual(resolver('M.f0', 0), 'M.stop')
      # Changing an interior edge removes only its upstream answers.
      module.functions['f1'].body.block.stmt.expr = types.ILit(types.IInt(3))
      resolver.invalidate('M.f1')
      self.assertEqual(resolver('M.f0', 0), 'M.f1')
      self.assertEqual(resolver('M.f2', 0), 'M.stop')

  def test_specialization_invalidates_prior_missing_target(self):
    module = chain(1)
    module.functions['f1'].body.block.stmt.expr = types.IFCall('M._dictspec0', [])
    module.functions['caller'] = function('caller', types.ICCall('M.Box', []))
    callee = function('_def#helper', types.ILit(types.IInt(7)))
    interp = SimpleNamespace(modules={'M': module}, flags={},
                             backend=SimpleNamespace(backend_name='cxx'))
    def rewrite(inliner, f):
      if f.name == 'caller':
        self.assertEqual(inliner.resolve_alias('M.f0', 0), 'M.f1')
        call = inliner.specialize(callee, SimpleNamespace(body=callee.body),
                                 types.IFCall(callee.fullname, []), True)
        self.assertEqual(inliner.resolve_alias('M.f0', 0), call.symbolname)
    with patch.object(inlining.Inliner, 'rewrite', rewrite):
      optimize.optimize(interp, module,
          [('%s.opt.inline_calls', optimize.inline_calls)])

  def test_inliner_invalidates_changed_alias_graph(self):
    # The first caller caches an endpoint. A later rewrite turns that
    # endpoint into an alias. The next caller must see the new endpoint.
    module = types.IModule('M', [], [], [
        function('before', types.ICCall('M.Box', [types.IFCall('M.target', [])])),
        function('target', types.ICCall('M.Box', [])),
        function('after', types.ICCall('M.Box', [types.IFCall('M.target', [])])),
        function('end', types.ILit(types.IInt(7)))])
    interp = SimpleNamespace(modules={'M': module}, flags={},
                             backend=SimpleNamespace(backend_name='cxx'))
    answers = []
    def rewrite(inliner, f):
      if f.name == 'target':
        f.body.block.stmt.expr = types.IFCall('M.end', [])
      elif f.name in ('before', 'after'):
        answers.append(inliner.resolve_alias('M.target', 0))
    with patch.object(inlining.Inliner, 'rewrite', rewrite):
      optimize.optimize(interp, module, [('%s.opt.inline_calls', optimize.inline_calls)])
    self.assertEqual(answers, ['M.target', 'M.end'])
    # Standalone calls own fresh state and observe a new registry entry.
    module.functions['end'].body.block.stmt.expr = types.IFCall('M.missing', [])
    def resolve(inliner, f):
      answers.append(inliner.resolve_alias('M.target', 0))
    with patch.object(inlining.Inliner, 'rewrite', resolve):
      optimize.inline_calls(interp, module.functions['before'], module)
      module.functions['missing'] = function('missing', types.ILit(types.IInt(8)))
      optimize.inline_calls(interp, module.functions['after'], module)
    self.assertEqual(answers[-2:], ['M.end', 'M.missing'])

  def test_inliner_alias_work(self):
    counts = []
    for n in (64, 128):
      module = chain(n)
      for i in range(n):
        name = 'g%d' % i
        module.functions[name] = function(name,
            types.ICCall('M.Box', [types.IFCall('M.f0', [])]))
      interp = SimpleNamespace(modules={'M': module}, flags={},
                               backend=SimpleNamespace(backend_name='cxx'))
      with patch.object(aliases, 'lookup_function', wraps=aliases.lookup_function) as lookup:
        optimize.optimize(interp, module)
      counts.append(lookup.call_count)
      self.assertEqual(module.functions['g0'].body.block.stmt.expr.symbolname, 'M.Box')
    print('H1 default optimizer alias lookups:', counts)
    self.assertLessEqual(counts[0], 20 * 64)
    self.assertLessEqual(counts[1], 2 * counts[0] + 32)

  def test_equal_optimizer_wrapper_is_called(self):
    calls = []
    class Wrapper:
      def __eq__(self, other):
        return optimize.inline_aliases == other

      def __call__(self, *args):
        calls.append('wrapped')
        return optimize.inline_aliases(*args)
    module = chain(0)
    interp = SimpleNamespace(modules={'M': module},
                             backend=SimpleNamespace(backend_name='cxx'))
    optimize.optimize(interp, module, [('%s.opt.inline_aliases', Wrapper())])
    self.assertEqual(calls, ['wrapped'])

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
    per_pass = []
    mode = curry.flags['interpret']
    for n in (4096, 8192):
      curry.reset()
      self.assertEqual(curry.flags['interpret'], mode)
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
      print('497/498 mode', mode, 'size', n, 'work:', work, flush=True)
      # Native object production can analyze a second copy before loading
      # it. Each complete pass visits the n+1 functions; compare work per
      # actual pass, allowing at most two in native mode.
      passes, remainder = divmod(work[1], n + 1)
      self.assertEqual(remainder, 0)
      self.assertIn(passes, (1, 2) if mode == 'off' else (1,))
      self.assertGreaterEqual(work[0], n)
      self.assertLessEqual(work[0], passes * 6 * n + 2)
      self.assertEqual(list(curry.eval(module.f00000(7))), [7])
      counts.append(work)
      per_pass.append([work[0] / passes, work[1] / passes])
    self.assertLessEqual(per_pass[1][0], 2 * per_pass[0][0] + 2)
    self.assertLessEqual(per_pass[1][1], 2 * per_pass[0][1])
    print('497/498 mode', mode, 'compiled alias lookups and monadic calls:', counts)

  def test_deep_call_graph_work(self):
    counts, depths = [], []
    for n in (4096, 8192):
      module = chain(n)
      active, depth = 0, 0
      analyze = monadic.set_monadic_metadata
      def counted_analysis(*args):
        nonlocal active, depth
        active += 1
        depth = max(depth, active)
        try:
          return analyze(*args)
        finally:
          active -= 1
      # Measure analysis nesting, independent of comprehension/helper frames.
      with patch.object(monadic, 'set_monadic_metadata', counted_analysis), \
           patch.object(monadic, '_lookupfunction', wraps=monadic._lookupfunction) as lookup:
        for f in module.functions.values():
          self.assertFalse(monadic.set_monadic_metadata(f, {'M': module}))
      count = lookup.call_count
      self.assertEqual(count, n)
      self.assertEqual(active, 0)
      self.assertEqual(depth, 1)
      self.assertTrue(all(f.metadata['all.monadic'] is False
                          for f in module.functions.values()))
      counts.append(count)
      depths.append(depth)
    self.assertEqual(counts[1], 2 * counts[0])
    self.assertEqual(depths[0], depths[1])
    print('498 call edges:', counts, 'active analysis calls:', depths)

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
      self.assertGreaterEqual(count, n)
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
        CountedPath.entries = 0
        profile = cProfile.Profile()
        with patch.object(compiler, 'list', CountedPath, create=True):
          profile.enable()
          try:
            result = compiler.var_pos([], expr)
          finally:
            profile.disable()
        # Count Python getters, not specialized builtin append events or
        # their caller frames. The shared code includes the leaf's var read.
        reads = sum(s.callcount for s in profile.getstats()
                    if s.code is ic.ICCall.args.fget.__code__)
        self.assertEqual(reads, n + 1)
        self.assertEqual(result, [(7, [0] * n)] if variable else [])
        self.assertEqual(CountedPath.entries, n if variable else 0)
        work = reads + CountedPath.entries
        self.assertLessEqual(work, 4 * n + 3)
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


class TestSharedExpressions(cytest.TestCase):
  def test_shared_wide_variable_projection(self):
    counts = []
    for n in (64, 128):
      empty = ic.ICCall(('M', 'Z', 0), [])
      wide = ic.ICCall(('M', 'Wide', 0), [empty] * n + [ic.IVar(7)])
      expr = ic.ICCall(('M', 'Root', 0), [wide] * n)
      profile = cProfile.Profile()
      profile.enable()
      result = compiler.var_pos([], expr)
      profile.disable()
      counts.append(sum(s.callcount for s in profile.getstats()
                        if s.code is ic.ICCall.args.fget.__code__))
      self.assertEqual(result, [(7, [i, n]) for i in range(n)])
    # Generated properties share one code object: the counter includes
    # the variable-id read for each of the n returned positions.
    print('H2 wide shared variable DAG property reads:', counts)
    self.assertEqual(counts, [67, 131])

  def test_completed_sharing_and_lifting(self):
    decls, case = constructor_case(3)
    # An effectful, order-sensitive subsequent pass must still lift each
    # occurrence independently, with the same fresh function names.
    expr = fc.Comb(fc.ConsCall, ('M', 'Pair'), [case, case])
    expanded = fc.Comb(fc.ConsCall, ('M', 'Pair'),
        [copy.deepcopy(case), copy.deepcopy(case)])
    for preserve in (False, True):
      completed = casecompletion.complete_exp(decls, expr, preserve)
      independent = casecompletion.complete_exp(decls, expanded, preserve)
      self.assertIs(completed.args[0], completed.args[1])
      def program(body):
        return fc.Prog('M', [], [], [fc.Func(('M', 'f'), 1, fc.Public,
            fc.TVar(0), fc.Rule([0], body))], [])
      self.assertEqual(caselifting.lift_prog(program(completed)),
                       caselifting.lift_prog(program(independent)))
    with self.assertRaisesRegex(TypeError, '^not an expression: 17$'):
      casecompletion.complete_exp([], fc.Or(fc.Var(1), 17))
    # An independent call must see mutations of the caller-owned lists.
    expr.args[1] = fc.Var(99)
    self.assertEqual(casecompletion.complete_exp(decls, expr).args[1], fc.Var(99))

  def test_shared_monadic_effect_order(self):
    effect = function('effect', types.ILit(types.IInt(0)))
    effect.update_metadata({'all.flags': common.F_MONADIC})
    shared = types.IFCall('M.effect', [])
    root = function('root', types.ICCall('M.Pair', [
        types.IFCall('System.IO.Unsafe.unsafePerformIO', [shared]), shared]))
    module = types.IModule('M', [], [], [root, effect])
    self.assertTrue(monadic.set_monadic_metadata(root, {'M': module}))

  def test_variable_free_dag_work(self):
    counts = []
    for n in (12, 14):
      expr = ic.ICCall(('M', 'Z', 0), [])
      for _ in range(n):
        expr = ic.ICCall(('M', 'Pair', 0), [expr, expr])
      profile = cProfile.Profile()
      profile.enable()
      result = compiler.var_pos([], expr)
      profile.disable()
      counts.append(sum(s.callcount for s in profile.getstats()
                        if s.code is ic.ICCall.args.fget.__code__))
      self.assertEqual(result, [])
    print('H2 variable-free DAG argument reads:', counts)
    self.assertGreaterEqual(counts[0], 13)
    self.assertGreaterEqual(counts[1], 15)
    self.assertLessEqual(counts[0], 10 * 13)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_monadic_dag_work(self):
    counts = []
    for n in (12, 14):
      expr = types.ICCall('M.Z', [])
      for _ in range(n):
        expr = types.ICCall('M.Pair', [expr, expr])
      f = function('root', expr)
      with patch.object(monadic, '_lookupfunction', return_value=None) as lookup:
        self.assertFalse(monadic.set_monadic_metadata(f, {}))
      counts.append(lookup.call_count)
    print('H2 monadic DAG lookups:', counts)
    self.assertEqual(counts, [13, 15])

  def test_completion_dag_work(self):
    counts = []
    for n in (12, 14):
      expr = fc.Comb(fc.ConsCall, ('M', 'Z'), [])
      for _ in range(n):
        expr = fc.Comb(fc.ConsCall, ('M', 'Pair'), [expr, expr])
      # Count requested nodes, including memo hits, rather than profiler
      # call events for generator entry/resumption.
      with patch.object(casecompletion, '_complete', wraps=casecompletion._complete) as complete:
        result = casecompletion.complete_exp([], expr)
      counts.append(complete.call_count)
      self.assertEqual(counts[-1], 2 * n + 1)
      for _ in range(n):
        self.assertEqual(result.name, ('M', 'Pair'))
        result = result.args[0]
      self.assertEqual(result.name, ('M', 'Z'))
    print('H2 completion DAG node requests:', counts)
    self.assertLessEqual(counts[0], 10 * 13)
    self.assertLessEqual(counts[1], 2 * counts[0])


class TestImportWork(cytest.TestCase):
  def test_ordered_addition_work_and_exceptions(self):
    class Imports(tuple):
      work = 0

      def __new__(cls, values=()):
        result = super().__new__(cls, values)
        cls.work += len(result)
        return result

      def __iter__(self):
        for value in super().__iter__():
          type(self).work += 1
          yield value

      def __add__(self, rhs):
        result = super().__add__(rhs)
        type(self).work += len(result)
        return tuple.__new__(type(self), result)

    for route in ('join', 'alias', 'apply'):
      counts = []
      for n in (64, 128):
        module = types.IModule('M', [], [], [])
        module.imports = Imports(['Old'] * n)
        names = ['N%03d.f' % i for i in range(n)]
        def lookup(name, modules):
          return SimpleNamespace(modulename=name.split('.')[0])
        Imports.work = 0
        with patch.object(optimize, 'tuple', Imports, create=True), \
             patch.object(optimize.analysis, 'lookup_symbol', lookup):
          if route == 'join':
            optimize.join_imports(module, list(reversed(names)) + names, {})
          else:
            for i, name in enumerate(names):
              expr = (types.IFCall('M.alias%d' % i, []) if route == 'alias'
                      else types.IFCall('M.apply%d' % i, []))
              f = function('f%d' % i, expr)
              module.functions[f.name] = f
            interp = SimpleNamespace(modules={'M': module},
                                     backend=SimpleNamespace(backend_name='cxx'))
            if route == 'alias':
              def resolve(self, name, arity):
                return names[int(name.split('alias')[1])]
              with patch.object(aliases._AliasResolver, '__call__', resolve), \
                   patch.object(optimize.analysis, 'lookup_function', lookup):
                optimize.optimize(interp, module,
                    [('%s.opt.inline_aliases', optimize.inline_aliases)])
            else:
              def saturate(expr, modules):
                return types.IFCall(names[int(expr.symbolname.split('apply')[1])], [])
              with patch.object(optimize.analysis, 'is_apply',
                                lambda e, m: e.symbolname.startswith('M.apply')), \
                   patch.object(optimize.analysis, 'saturate', saturate), \
                   patch.object(optimize.analysis, 'nullary_body', return_value=None):
                optimize.optimize(interp, module,
                    [('%s.opt.saturate_applies', optimize.saturate_applies)])
        counts.append(Imports.work)
        self.assertEqual(module.imports, tuple(['Old'] * n +
            ['N%03d' % i for i in range(n)]))
      print('H3', route, 'import entries read/copied:', counts)
      self.assertLessEqual(counts[0], 20 * 64)
      self.assertLessEqual(counts[1], 2 * counts[0])
    module = types.IModule('M', ['Old'], [], [])
    def lookup(name, modules):
      if name == 'Z.fail':
        raise ValueError('lookup failed')
      return SimpleNamespace(modulename='A')
    with patch.object(optimize.analysis, 'lookup_symbol', lookup):
      with self.assertRaisesRegex(ValueError, '^lookup failed$'):
        optimize.join_imports(module, ['Z.fail', 'A.f'], {})
    self.assertEqual(module.imports, ('Old', 'A'))
    module = types.IModule('M', ['Old'], [], [
        function('first', types.IFCall('A.f', [])),
        function('second', types.IFCall('A.g', []))])
    interp = SimpleNamespace(modules={'M': module},
                             backend=SimpleNamespace(backend_name='cxx'))
    with patch.object(aliases._AliasResolver, '__call__',
                      side_effect=['N.f', ValueError('resolution failed')]), \
         patch.object(optimize.analysis, 'lookup_function',
                      return_value=SimpleNamespace(modulename='N')):
      with self.assertRaisesRegex(ValueError, '^resolution failed$'):
        optimize.optimize(interp, module,
            [('%s.opt.inline_aliases', optimize.inline_aliases)])
    self.assertEqual(module.imports, ('Old', 'N'))
    self.assertNotIn('cxx.opt.inline_aliases', module.metadata)

  def test_pass_import_reads(self):
    for passes in ([('%s.opt.inline_aliases', optimize.inline_aliases)],
                   optimize.default_optimizers):
      counts = []
      for n in (128, 256):
        module = types.IModule('M', [], [], [
            function('f%d' % i, types.ILit(types.IInt(7))) for i in range(n)])
        imports = CountedSequence('Import%d' % i for i in range(n))
        module.imports = imports
        interp = SimpleNamespace(modules={'M': module}, flags={},
                                 backend=SimpleNamespace(backend_name='cxx'))
        optimize.optimize(interp, module, passes)
        counts.append(imports.work)
        self.assertEqual(list(module.imports), list(imports))
      print('H3 pass import entries:', counts)
      self.assertLessEqual(counts[0], 10 * 128)
      self.assertLessEqual(counts[1], 2 * counts[0])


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
