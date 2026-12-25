'''Work counts for image tags and C++ expression emission (#502, #503).'''
import cytest
import curry
from curry import icurry
from curry.backends.cxx import image
from curry.backends.cxx import compiler as cxx
from types import SimpleNamespace
from unittest import mock
import sys
import tempfile


class TestImageTags(cytest.TestCase):
  def test_tag_work_and_refresh(self):
    counts = []
    for n in (32, 64):
      constructors = [icurry.IConstructor(f'Tags.C{k}', 0) for k in range(n)]
      datatype = icurry.IDataType('Tags.T', constructors)
      other = icurry.IDataType('Tags.Other', [icurry.IConstructor('Tags.X', 0)])
      module = icurry.IModule('Tags', [], [datatype, other], [])
      count = [0]
      original = icurry.IConstructor.name.fget
      def name(ctor):
        count[0] += 1
        return original(ctor)
      with mock.patch.object(icurry.IConstructor, 'name', property(name)):
        resolver = image.Resolver(SimpleNamespace(modules={}), module)
        self.assertEqual([resolver.tag(f'Tags.C{k}') for k in range(n)], list(range(n)))
        self.assertEqual(resolver.tag('Tags.X'), 0)
      counts.append(count[0])
      self.assertEqual(count[0], n + 1)
      # Optimization can change the local declarations before emission.
      datatype.constructors.reverse()
      resolver.refresh()
      self.assertEqual([resolver.tag(f'Tags.C{k}') for k in range(n)], list(reversed(range(n))))
      resolver.references['Foreign.C'] = ('R', 'Foreign', 'C')
      resolver.tags['Foreign.C'] = 7
      self.assertEqual(resolver.tag('Foreign.C'), 7)
      with self.assertRaises(KeyError) as caught:
        resolver.tag('Tags.Missing')
      self.assertEqual(str(caught.exception), "'Tags.Missing'")
    self.assertLessEqual(counts[1], 2 * counts[0])
    print('tag index plus lookups, sizes 32/64:', counts, flush=True)


class TestExpressionText(cytest.TestCase):
  def test_nested_work_and_text(self):
    for kind in ('call', 'partial', 'choice'):
      counts = []
      for n in (256, 512):
        emit = object.__new__(cxx.CxxCompiler)
        emit.importSymbol = lambda name: 'CyI1M1C'
        expr = icurry.IVar(1)
        for _ in range(n):
          if kind == 'call':
            expr = icurry.ICCall('M.C', [expr])
          elif kind == 'partial':
            expr = icurry.ICPCall('M.C', 1, [expr])
          else:
            expr = icurry.IOr(expr, icurry.IVar(2))
        count = [0, 0]
        def profile(frame, event, arg):
          if event != 'return' or frame.f_code.co_filename != cxx.__file__:
            return
          name = frame.f_code.co_name
          if name == '_call_expression':
            count[0] += sum(len(p) for p in arg.parts if isinstance(p, str))
          elif name == '__iter__' and isinstance(arg, str):
            count[1] += len(arg)
          elif name.startswith('vEmit_compileE_') and isinstance(arg, str):
            count[0] += len(arg)
        sys.setprofile(profile)
        try:
          text = emit.compileE(expr, primary=True)
        finally:
          sys.setprofile(None)
        create = 'Node::create_partial' if kind == 'partial' else 'Node::create'
        prefix = create + '(CyX1M1C, '
        suffix = ', _2)' if kind == 'choice' else ')'
        # Exact postorder and argument positions, with a constant bracket
        # depth even on compilers that accept the old deeply nested text.
        lines = [prefix + '([&]() {']
        arg = '_1'
        for i in range(n - 2):
          lines.append('Node * node%d = %s%s%s;' % (i, prefix, arg, suffix))
          arg = 'node%d' % i
        lines.extend(['return ' + prefix + arg + suffix + ';', '}())' + suffix])
        self.assertEqual(text, '\n'.join(lines))
        self.assertEqual(text.count(prefix), n)
        self.assertEqual(count[1], len(text))
        self.assertLessEqual(sum(count), 3 * len(text))
        counts.append(sum(count))
        # Both compile entry points retain their string results. The
        # primary flag changes only the outer call, except for partials.
        self.assertEqual(emit.compileArgs([expr]), [text])
        nonprimary = emit.compileE(expr)
        self.assertEqual(nonprimary, text if kind == 'partial'
            else text[len('Node::create('):-1])
      # Temporary names gain decimal digits.
      self.assertLessEqual(counts[1], 2.1 * counts[0])
      print(kind, 'emitted characters, sizes 256/512:', counts, flush=True)

  def test_singletons_and_nullary_partial(self):
    emit = object.__new__(cxx.CxxCompiler)
    for h_info, text in cxx.PINNED.items():
      expr = icurry.ICCall('Pinned.C', [])
      self.assertEqual(str(emit.vEmit_compileE_ICall(expr, h_info, [], True)), text)
      self.assertEqual(str(emit.vEmit_compileE_ICall(expr, h_info, [], False)),
          cxx._slot(h_info))
    expr = icurry.ICPCall('M.C', 2, [])
    emit.internPartialNode = mock.Mock(return_value='partial_node')
    for primary in (True, False):
      self.assertEqual(emit.vEmit_compileE_IPartialCall(expr, 'CyI1M1C', [], primary),
          'partial_node')
    self.assertEqual(emit.internPartialNode.call_args_list,
        [mock.call('CyI1M1C', 2), mock.call('CyI1M1C', 2)])


class TestPublicReproducers(cytest.TestCase):
  def test_502_constructor_cases(self):
    counts = []
    for n in (256, 512, 1024):
      curry.reset(interpret='new')
      count = [0, 0, 0]
      def profile(frame, event, arg):
        if event != 'call':
          return
        parent = frame.f_back.f_code
        if parent.co_name == 'branch_for_cons':
          count[0] += 1
        if (frame.f_code.co_name == 'name' and parent.co_name == 'tag'
            and parent.co_filename.endswith('/cxx/image.py')):
          count[1] += 1
        if frame.f_code == image.Resolver.tag.__code__:
          count[2] += 1
      c = n // 16
      source = 'data T = ' + ' | '.join(f'C{k}' for k in range(c)) + '\n'
      source += '\n'.join(f'f{j} :: T -> Int\n' + '\n'.join(
          f'f{j} C{k} = {k+j}' for k in range(c)) for j in range(16))
      sys.setprofile(profile)
      try:
        module = curry.compile(source, name=f'Cases{n}')
      finally:
        sys.setprofile(None)
      counts.append(count)
      print(n, 'branch_calls,tag_names', count[:2], 'tag calls', count[2], flush=True)
      self.assertGreaterEqual(count[2], n)
      self.assertEqual(curry.eval(module.f0(getattr(module, f'C{c-1}'))).one(), c-1)
      self.assertEqual(curry.eval(module.f15(module.C0)).one(), 15)
    self.assertEqual([count[1] for count in counts], [0, 0, 0])

  def test_503_nested_constructor(self):
    counts = []
    work = []
    for n in (256, 512, 1024):
      curry.reset(interpret='new')
      count = [0]
      emitted = [0]
      def profile(frame, event, arg):
        if (event == 'return' and frame.f_code.co_name == 'vEmit_compileE_ICall'
            and isinstance(arg, str)):
          count[0] += len(arg)
        if event == 'return' and frame.f_code.co_filename == cxx.__file__:
          if frame.f_code.co_name == '_call_expression':
            emitted[0] += sum(len(p) for p in arg.parts if isinstance(p, str))
          elif frame.f_code.co_name == '__iter__' and isinstance(arg, str):
            emitted[0] += len(arg)
      source = 'data T = Z | S T\nmain :: T\nmain = ' + 'S (' * n + 'Z' + ')' * n
      sys.setprofile(profile)
      try:
        module = curry.compile(source, name=f'Emit{n}')
        with tempfile.TemporaryDirectory() as directory:
          curry.save(module, directory + '/module.so')
      finally:
        sys.setprofile(None)
      counts.append(count[0])
      work.append(emitted[0])
      print(n, 'intermediate_chars', count[0], 'OK', flush=True)
      print(n, 'fragment construction plus flattening characters', emitted[0], flush=True)
      self.assertEqual(curry.show(curry.eval(module.main).one()),
          'S (' * (n - 1) + 'S Z' + ')' * (n - 1))
    self.assertLessEqual(work[2], 2.2 * work[1])
    self.assertLessEqual(work[1], 2.2 * work[0])


class TestStatementDepth(cytest.TestCase):
  @staticmethod
  def emitter(events=None):
    emit = object.__new__(cxx.CxxCompiler)
    def symbol(name):
      if events is not None:
        events.append(name)
      return SimpleNamespace(typename='M.T', info=SimpleNamespace(tag=0))
    emit.interp = SimpleNamespace(_symbol=symbol)
    emit.importDataType = lambda name: 'CyD1M1T'
    emit.importSymbol = lambda name: 'CyI7Prelude3Int'
    emit.internValueSetLiteral = lambda values: 'values'
    emit.internBigInt = lambda value: 'big_integer'
    return emit

  @staticmethod
  def nested(depth, kind):
    block = icurry.IBlock([], [], icurry.IExempt())
    for _ in range(depth):
      if kind == 'cons':
        case = icurry.ICaseCons(1, [icurry.IConsBranch('M.C', 0, block)])
      else:
        lit = {'int': icurry.IInt(1), 'char': icurry.IChar('x'),
               'float': icurry.IFloat(1.5), 'bigint': icurry.IInt(2**80),
               'fallback': icurry.IFloat(1.5), 'probe': icurry.IInt(1)}[kind]
        leaf = icurry.IBlock([], [], icurry.IExempt())
        branches = [icurry.ILitBranch(lit, leaf if kind == 'fallback' else block)]
        if kind in ('fallback', 'probe'):
          branches.append(icurry.ILitBranch(None, block if kind == 'fallback' else leaf))
        case = icurry.ICaseLit(1, branches, rigid=2 if kind == 'probe' else False)
      block = icurry.IBlock([], [], case)
    return block

  def test_case_depth_and_work(self):
    # Count Python line events in the emitter, including coroutine driving
    # and list traversal, rather than just successful symbol lookups.
    for kind in ('cons', 'int', 'char', 'float', 'bigint', 'fallback', 'probe'):
      counts = []
      for depth in (1000, 2000):
        block = self.nested(depth, kind)
        emit = self.emitter()
        work = [0]
        def trace(frame, event, arg):
          if frame.f_code.co_filename == cxx.__file__:
            if event == 'line':
              work[0] += 1
            return trace
          return None
        sys.settrace(trace)
        try:
          lines = list(emit.compileS(block))
        finally:
          sys.settrace(None)
        self.assertTrue(lines)
        counts.append(work[0])
      self.assertLessEqual(counts[1], 2 * counts[0] + 100)
      print(kind, 'statement work, depths 1000/2000:', counts, flush=True)

  def test_case_text_and_error_order(self):
    import hashlib
    # Complete depth-two output captured from the pre-fix staged emitter.
    goldens = {
      'cons': '5d7440a8f49a6332b62556a49dd038a6b52255687dfb1433110832e631762fdc',
      'int': '91e0ca57357a5204e3e198103146e59c8c01656d283bb92e3c966717fbd08327',
      'char': 'f454ab978a4d577b66b622d142a717932a1ae614d670f38cb8cbbf54b14dd11f',
      'float': '74af448de2df06205d142053a29b85b1af837e4ec146874bd287b0c31580cf2f',
      'bigint': '678ad06386c6f4fd0d581b369c0813227553bb3a5b0322b930f84c1fb7604d08',
      'fallback': '59545e827684ded1b1a969d9096d5ecc45abe6159d8c186e93e988199caf688e',
      'probe': '2154208ee7da6bea5a4009705bbf9b3d98200868802baf8af47538bbcb2ee5e5',
    }
    for kind, expected in goldens.items():
      lines = list(self.emitter().compileS(self.nested(2, kind)))
      text = cxx._CXX_RENDERER.renderLines(lines)
      self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), expected, kind)
      self.assertEqual(text, cxx.renderer.CXX_RENDERER.renderLines(lines))

    events = []
    emit = self.emitter(events)
    original = emit.interp._symbol
    def symbol(name):
      result = original(name)
      if name == 'M.Bad':
        raise KeyError(name)
      return result
    emit.interp._symbol = symbol
    bad = icurry.IBlock([], [], icurry.ICaseCons(1, [
        icurry.IConsBranch('M.Bad', 0, icurry.IBlock([], [], icurry.IExempt()))]))
    case = icurry.ICaseCons(1, [icurry.IConsBranch('M.First', 0, bad),
        icurry.IConsBranch('M.Last', 0, bad)])
    lines = emit.compileS(case)
    self.assertEqual(next(lines), 'auto tag = rts->hnf(C, &_1, CyY1M1T);')
    self.assertEqual(next(lines), 'switch(tag)')
    with self.assertRaises(KeyError) as caught:
      next(lines)
    self.assertEqual(str(caught.exception), "'M.Bad'")
    self.assertEqual(events, ['M.First', 'M.First', 'M.Bad'])
    # Literal defaults compile before literal arms, including errors.
    events.clear()
    case = icurry.ICaseLit(1, [
        icurry.ILitBranch(icurry.IInt(1), self.nested(1, 'cons')),
        icurry.ILitBranch(None, bad)])
    with self.assertRaises(KeyError) as caught:
      list(emit.compileS(case))
    self.assertEqual(str(caught.exception), "'M.Bad'")
    self.assertEqual(events, ['M.Bad'])

  def test_hundred_thousand_cases(self):
    for kind in ('cons', 'fallback'):
      lines = list(self.emitter().compileS(self.nested(100000, kind)))
      # Removing indentation only for this traversal check avoids creating
      # quadratic output bytes. The normal-indentation test pins those bytes.
      with mock.patch.object(cxx._CXX_RENDERER, 'INDENT', 0):
        count = sum(1 for line in cxx._CXX_RENDERER.format(lines))
      self.assertEqual(count, 800001 if kind == 'cons' else 700001)
      print(kind, 'depth 100000 rendered lines:', count, flush=True)

  def test_renderer_depth_and_work(self):
    from curry.backends.generic import compiler as generic
    import io
    counts = []
    for depth in (1000, 2000):
      # Use write_module itself so this catches downstream renderer recursion.
      lines = ['leaf;']
      for _ in range(depth):
        lines = [lines]
      target = {name: [] for name in generic.TargetObject.SECTIONS}
      target['.stepfuncs'] = lines
      work = [0]
      def trace(frame, event, arg):
        if frame.f_code.co_filename in (cxx.__file__, cxx.renderer.__file__):
          if event == 'line':
            work[0] += 1
          return trace
        return None
      stream = io.StringIO()
      sys.settrace(trace)
      try:
        cxx.write_module(target, stream, section_headers=False, module_main=False)
      finally:
        sys.settrace(None)
      # Indentation bytes themselves are quadratic; traversal must be linear.
      expected = '\n'.join(['  ' * i + '{' for i in range(depth)]
          + ['  ' * depth + 'leaf;']
          + ['  ' * i + '}' for i in reversed(range(depth))]) + '\n\n'
      self.assertEqual(stream.getvalue(), expected)
      counts.append(work[0])
    self.assertLessEqual(counts[1], 2 * counts[0] + 100)
    print('renderer work, depths 1000/2000:', counts, flush=True)


if __name__ == '__main__':
  cytest.unittest.main()
