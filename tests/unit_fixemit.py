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
        self.assertEqual(text, prefix * n + '_1' + suffix * n)
        self.assertEqual(count[1], len(text))
        self.assertLessEqual(sum(count), 3 * len(text))
        counts.append(sum(count))
        # Both compile entry points retain their string results. The
        # primary flag changes only the outer call, except for partials.
        self.assertEqual(emit.compileArgs([expr]), [text])
        nonprimary = emit.compileE(expr)
        self.assertEqual(nonprimary, text if kind == 'partial'
            else text[len('Node::create('):-1])
      self.assertLessEqual(counts[1], 2 * counts[0])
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


if __name__ == '__main__':
  cytest.unittest.main()
