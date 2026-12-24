'''Work counts for partial-list and integer boundary conversion.'''
import cytest  # from ./lib; must be first
import curry
import sys
import unittest
from curry.interpreter.conversions import _FreeVars
from curry.interpreter.conversions import ToPython
from curry.backends.cxx import curryrtbindings as rt
from curry.backends.cxx.curryrtbindings import _curryrtbindings as native


class TestFixConv(cytest.TestCase):
  def test_partial_list(self):
    append = curry.import_('Prelude')['++']
    curry.eval(append([curry.free('warm')], curry.free('tail'))).one()
    counts = []
    for n in (256, 512, 1024):
      goal = append([curry.free('x%d' % i) for i in range(n)], curry.free('tail'))
      count = [0, 0, 0]
      def profile(frame, event, arg):
        if (event == 'c_call' and frame.f_code.co_name == '_value'
            and getattr(arg, '__name__', '') == 'update'):
          count[0] += 1
          count[1] += len(frame.f_locals['arg']._free_vars)
        if event == 'return' and frame.f_code is _FreeVars.__init__.__code__:
          count[2] += len(frame.f_locals['self'].parts)
      sys.setprofile(profile)
      try:
        value = curry.eval(goal).one()
      finally:
        sys.setprofile(None)
      print('partial-list', n, *count, flush=True)
      self.assertEqual(count[:2], [0, 0])
      self.assertEqual(count[2], 2 * n)
      counts.append(count[2])
      visits = [0]
      def materialize_profile(frame, event, arg):
        if (event == 'c_call' and frame.f_code is _FreeVars._leaves.__code__
            and getattr(arg, '__name__', '') == 'add'):
          visits[0] += 1
      sys.setprofile(materialize_profile)
      try:
        variables = value.free_vars
      finally:
        sys.setprofile(None)
      self.assertEqual(visits[0], 4 * n + 2)
      print('metadata-visits', n, visits[0], flush=True)
      self.assertEqual(len(value.free_vars), n + 1)
      suffix = value
      for i in range(n):
        head, tail = suffix._value_args
        self.assertIs(head, variables['x%d' % i])
        if i:
          self.assertIsNone(suffix._free_vars.flat)
        suffix = tail
      self.assertIs(suffix, variables['tail'])
      self.assertEqual(list(value._value_args[1].free_vars),
          ['x%d' % i for i in range(1, n)] + ['tail'])
    self.assertLessEqual(counts[-1], 2 * counts[-2])

  def test_metadata_order_and_identity(self):
    first, second = object(), object()
    a = _FreeVars([{'x': first, 'a': first}])
    b = _FreeVars([{'x': second, 'b': second}])
    shared = _FreeVars([a, b, a])
    result = dict(shared)
    self.assertEqual(list(result), ['x', 'a', 'b'])
    self.assertIs(result['x'], first)
    self.assertIsNone(a.flat)
    self.assertIsNone(b.flat)

  def test_integer_input(self):
    curry.term(1, type='Int')
    counts = []
    for n in (10000, 20000, 40000):
      value = 10 ** (n - 1)
      count = [0, 0]
      def profile(frame, event, arg):
        if event == 'c_call' and arg is divmod and frame.f_code.co_name == 'int_text':
          count[0] += 1
          count[1] += frame.f_locals['value'].bit_length()
      before = native._integer_import_work()
      sys.setprofile(profile)
      try:
        term = curry.term(value, type='Int')
      finally:
        sys.setprofile(None)
      work = native._integer_import_work() - before
      self.assertEqual(curry.eval(term).one(), value)
      self.assertEqual(count, [0, 0])
      self.assertEqual(work, (value.bit_length() + 7) // 8)
      counts.append(work)
      print('integer-input', n, *count, 'bytes', work, flush=True)
    self.assertLessEqual(counts[-1], 2 * counts[-2] + 1)

  def test_integer_output(self):
    module = curry.compile('''f :: Int -> Int
f n = 2 ^ n
g :: Int -> Bool
g n = f n > 0
''', name='FixConvInteger')
    for name in ('g', 'f'):
      counts = []
      for n in (16384, 32768, 65536):
        goal = getattr(module, name)(n)
        bits = [0]
        def profile(frame, event, arg):
          if (event == 'c_call' and frame.f_code.co_name == 'parse_int'
              and getattr(arg, '__name__', '') == 'len'
              and 'chunk' in frame.f_locals):
            bits[0] += frame.f_locals['value'].bit_length()
        before = native._integer_export_work()
        sys.setprofile(profile)
        try:
          value = curry.eval(goal).one()
        finally:
          sys.setprofile(None)
        work = native._integer_export_work() - before
        self.assertEqual(value, 1 << n if name == 'f' else True)
        self.assertEqual(bits[0], 0)
        self.assertEqual(work, n // 8 + 1 if name == 'f' else 0)
        counts.append(work)
        print('integer-output', name, n, bits[0], 'bytes', work, flush=True)
      self.assertLessEqual(counts[-1], 2 * counts[-2])

  def test_integer_accessors_and_reference_conversion(self):
    counts = []
    for n in (16384, 32768):
      # Dense and mixed bits exercise every limb seam, in both signs.
      value = -int.from_bytes(b'\xa5\x7f' * (n // 16), 'little')
      node = rt.make_integer(value)
      counts.append([])
      for get in (lambda: node.successor(0), lambda: node.successors[0],
                  lambda: node[0], lambda: node[-1],
                  lambda: ToPython(native=False)(node)):
        before = native._integer_export_work()
        self.assertEqual(get(), value)
        work = native._integer_export_work() - before
        self.assertEqual(work, n // 8)
        counts[-1].append(work)
      print('integer-accessors', n, counts[-1], flush=True)
    self.assertEqual(counts[-1], [2 * work for work in counts[-2]])

  def test_integer_seams_and_target(self):
    values = [0, 1, -1]
    for n in (7, 15, 28, 30, 31, 60, 63, 64, 65, 120, 128, 1024, 8192):
      for delta in (-1, 0, 1):
        values.extend([(1 << n) + delta, -((1 << n) + delta)])
    for value in values:
      term = curry.term(value, type='Int')
      self.assertEqual(curry.eval(term).one(), value)
      node = rt.make_integer(value)
      self.assertEqual(node.successor(0), value)
      self.assertEqual(node.info.format, 'i' if -(1 << 63) <= value < (1 << 63) else 'x')
    prelude = curry.import_('Prelude')
    info = prelude.Int.info
    for value in (1 << 8192, -(1 << 8192)):
      target = rt.make_node(prelude.id.info, rt.make_integer(1))
      result = rt.make_node(info, value, target=target)
      self.assertIs(result, target)
      self.assertEqual(ToPython()(result.successor(0)), value)
      with self.assertRaisesRegex(ValueError, '^cannot forward a value of type Int$'):
        rt.make_node(info, value, target=rt.make_integer(1))

  def test_integer_literal_loading(self):
    from curry.common import T_FUNC
    from curry.backends.cxx.bytecode import OP
    owner = rt.Module.find_or_create(cytest.raw.interp()._its, 'FixConvLiteral')
    owner.keep_tables()
    counts = []
    for n in (8192, 16384):
      value = -((1 << n) - 1)
      info = owner.create_infotable('f%d' % n, 0, T_FUNC, 0)
      before = native._integer_import_work()
      rt.icurry_attach(owner, info, [OP['PUSH_CONST'], 0, OP['RET_REF']],
          [('I', value)], 0, 0, 1)
      work = native._integer_import_work() - before
      self.assertEqual(work, n // 8)
      counts.append(work)
      node = cytest.raw.values(rt.make_node(info)).one()
      self.assertEqual(ToPython()(node), value)
      print('integer-literal', n, 'bytes', work, flush=True)
    self.assertEqual(counts[-1], 2 * counts[-2])

  def test_shared_metadata_walk(self):
    counts = []
    for n in (256, 512):
      value = _FreeVars([{'x': object()}])
      for _ in range(n):
        value = _FreeVars([value, value])
      visits = [0]
      def profile(frame, event, arg):
        if (event == 'c_call' and frame.f_code is _FreeVars._leaves.__code__
            and getattr(arg, '__name__', '') == 'add'):
          visits[0] += 1
      sys.setprofile(profile)
      try:
        self.assertEqual(list(dict(value)), ['x'])
      finally:
        sys.setprofile(None)
      self.assertEqual(visits[0], 2 * (n + 2))
      counts.append(visits[0])
    self.assertLessEqual(counts[-1], 2 * counts[-2])


if __name__ == '__main__':
  unittest.main()
