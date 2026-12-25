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
  def test_partial_list_type_names(self):
    from curry.typecheck import sigtable
    prelude = curry.import_('Prelude')
    counts = []
    for n in (128, 256):
      head = curry.free('x0')
      for i in range(1, n):
        head = (curry.free('x%d' % i), head)
      goal = prelude['++']([curry.term(head)], curry.free('tail'))
      work = [0]
      def profile(frame, event, arg):
        if event == 'call' and frame.f_code is sigtable.typevar_name.__code__:
          work[0] += 1
      sys.setprofile(profile)
      try:
        value = curry.eval(goal).one()
        signature = value._signature  # Include the deferred rendering.
      finally:
        sys.setprofile(None)
      print('partial-list-type-names', n, work[0], flush=True)
      counts.append(work[0])
      expected = sigtable.typevar_name(n - 1)
      for i in reversed(range(n - 1)):
        expected = '(%s, %s)' % (sigtable.typevar_name(i), expected)
      self.assertEqual(signature, '[%s]' % expected)
      self.assertEqual(list(value.free_vars),
          ['x%d' % i for i in reversed(range(n))] + ['tail'])
    self.assertLessEqual(counts[0], 3 * 128)
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_partial_list_shared_term_validation(self):
    from curry.objects import terms
    prelude = curry.import_('Prelude')
    module = curry.import_('CxxVariable')
    counts = []
    for n in (64, 128):
      shared = module.Leaf(1)
      for _ in range(n):
        shared = module.Wrap(shared)
      goal = prelude['++']([(shared, i) for i in range(n)], curry.free('tail'))
      work = [0, 0, 0]
      def profile(frame, event, arg):
        code = frame.f_code
        structural = (event == 'c_call' and getattr(arg, '__name__', '') == 'pop'
            and (code is terms.walk_forms.__code__ or code.co_name == '_check_value_source'))
        checking = event == 'call' and code is terms.check_term.__code__
        if structural or checking:
          parent = frame.f_back
          while parent is not None:
            if parent.f_code is ToPython._value.__code__:
              work[2 if checking else 0 if code is terms.walk_forms.__code__ else 1] += 1
              break
            parent = parent.f_back
      sys.setprofile(profile)
      try:
        value = curry.eval(goal).one()
      finally:
        sys.setprofile(None)
      print('partial-list-shared-validation', n, *work, flush=True)
      counts.append(sum(work))
      first = value._value_args[0][0]
      suffix = value
      for i in range(n):
        head, suffix = suffix._value_args
        self.assertIs(head[0], first)
        self.assertEqual(head[1], i)
      self.assertIs(suffix, value.free_vars['tail'])
      for _ in range(n):
        first, = first._value_args
      self.assertEqual(first._value_args, (1,))
    self.assertLessEqual(counts[0], 16 * 64)
    self.assertLessEqual(counts[1], 2 * counts[0] + 16)

  def test_supplied_type_names(self):
    from curry.typecheck import sigtable
    from curry.toolchain.flat2icurry import flatcurry as fc
    supplied = {90: 'a', 91: 'c', 92: 'z1', 93: None}
    names = sigtable._Names(supplied)
    self.assertEqual([names(i) for i in (0, 1, 0, 90, 93, 91)],
        ['b', 'd', 'b', 'a', 'e', 'c'])
    self.assertEqual(supplied, {90: 'a', 91: 'c', 92: 'z1', 93: None})
    for n in (128, 256):
      supplied = {i: sigtable.typevar_name(i) for i in range(n)}
      work = [0]
      def profile(frame, event, arg):
        if event == 'call' and frame.f_code is sigtable.typevar_name.__code__:
          work[0] += 1
      sys.setprofile(profile)
      try:
        names = sigtable._Names(supplied)
        actual = [names(i) for i in range(n, 2 * n)]
      finally:
        sys.setprofile(None)
      print('supplied-type-names', n, work[0], flush=True)
      self.assertEqual(actual, [sigtable.typevar_name(i) for i in range(n, 2 * n)])
      self.assertLessEqual(work[0], 2 * n)
    # An unused unhashable supplied value must not fail before allocation.
    self.assertEqual(sigtable.show_type(fc.TCons(('Prelude', 'Int'), []),
        names={0: []}), 'Int')
    with self.assertRaises(TypeError):
      sigtable.show_type(fc.TVar(1), names={0: []})

  def test_supplied_name_hashing(self):
    from curry.typecheck import sigtable
    from curry.toolchain.flat2icurry import flatcurry as fc

    class Name(str):
      calls = 0
      fail_at = None
      def __hash__(self):
        self.calls += 1
        if self.calls == self.fail_at:
          raise RuntimeError('name hashing failed')
        return str.__hash__(self)

    # The review's reproducer: hashing must still fail at the second new
    # variable, even though the supplied name is not itself rendered.
    supplied = Name('z')
    supplied.fail_at = 2
    with self.subTest(case='review reproducer'):
      with self.assertRaisesRegex(RuntimeError, '^name hashing failed$'):
        sigtable.show_type(fc.FuncType(fc.TVar(0), fc.TVar(1)),
            names={2: supplied})
      self.assertEqual(supplied.calls, 2)

    for n in (128, 256):
      with self.subTest(n=n):
        supplied = Name('reserved')
        names = sigtable._Names({-1: supplied})
        self.assertIs(names(-1), supplied)
        self.assertEqual(supplied.calls, 0)
        work = [0]
        def profile(frame, event, arg):
          if event == 'call' and frame.f_code is sigtable.typevar_name.__code__:
            work[0] += 1
        sys.setprofile(profile)
        try:
          actual = [names(i) for i in range(n)]
          repeated = [names(i) for i in range(n)]
        finally:
          sys.setprofile(None)
        print('supplied-name-hooks', n, supplied.calls, work[0], flush=True)
        self.assertEqual(actual, [sigtable.typevar_name(i) for i in range(n)])
        self.assertEqual(repeated, actual)
        # Custom hashing and candidate comparisons retain the old work and
        # order. Existing-name lookups perform neither operation.
        self.assertEqual(supplied.calls, n)
        self.assertEqual(work[0], n * (n + 3) // 2)

  def test_shared_immutable_source_checks(self):
    from curry.objects import terms
    from unittest.mock import patch
    prelude = curry.import_('Prelude')
    module = curry.import_('CxxVariable')
    shared = prelude.Just(module.Leaf(1))
    original = ToPython.__call__
    counts = []
    def convert(*args, **kwargs):
      # Count owner checks only during outbound conversion.
      with patch.object(terms, 'check_term', wraps=terms.check_term) as checks:
        result = original(*args, **kwargs)
      counts.append(checks.call_count)
      return result
    for n in (16, 32):
      goal = prelude.Just([shared] * n)
      with patch.object(ToPython, '__call__', convert):
        items, = curry.eval(goal).one().args
      self.assertEqual(len(items), n)
      self.assertTrue(all(item is items[0] for item in items))
    self.assertEqual(counts, [2, 2])  # Prelude and CxxVariable once per result.

  def test_source_dependency_rechecks(self):
    from curry.interpreter import conversions
    from curry.objects.terms import _convert
    from unittest.mock import patch
    prelude = curry.import_('Prelude')
    module = curry.import_('CxxVariable')
    shared = prelude.Just(module.Wrap(module.Leaf(1)))
    goal = prelude['++']([(shared, 0), (shared, 1)], curry.free('tail'))
    states = []
    original = conversions._check_value_source
    def capture(value, state):
      states.append(state)
      return original(value, state)
    with patch.object(conversions, '_check_value_source', capture):
      value = curry.eval(goal).one()
    state = states[0]
    self.assertTrue(all(s is state for s in states))
    shared = value._value_args[0][0]
    interp = cytest.raw.interp()
    def cached():
      token = conversions._conversion.set(state)
      try:
        return conversions._value_source(interp, (shared, 2), {})[0]
      finally:
        conversions._conversion.reset(token)
    self.assertIs(cached(), shared)
    self.assertIsNone(conversions._conversion.get())
    # The original converter decides the diagnostic, including which owner
    # fails first when several modules are stale. A cached frontier must read
    # current state on every use, and must not cache a failed check either.
    for owner in (module, prelude):
      with patch.object(owner, '.retired', True, create=True):
        with self.assertRaises(curry.StaleError) as before:
          _convert(interp, shared)
        with self.assertRaises(curry.StaleError) as after:
          cached()
        self.assertEqual(str(after.exception), str(before.exception))
      self.assertIs(cached(), shared)
    with patch.object(module, '.retired', True, create=True), \
        patch.object(prelude, '.retired', True, create=True):
      with self.assertRaises(curry.StaleError) as before:
        _convert(interp, shared)
      with self.assertRaises(curry.StaleError) as after:
        cached()
      self.assertEqual(str(after.exception), str(before.exception))
    with patch.object(interp, '_session', object()):
      with self.assertRaises(curry.StaleError) as before:
        _convert(interp, shared)
      with self.assertRaises(curry.StaleError) as after:
        cached()
      self.assertEqual(str(after.exception), str(before.exception))
    self.assertIs(cached(), shared)

  def test_shared_partial_list_head(self):
    from curry.objects.terms import _convert
    prelude = curry.import_('Prelude')
    counts = []
    for depth in (8, 9):
      head = curry.term(1, type='Int')
      for _ in range(depth):
        head = prelude['(,)'](head, head)
      goal = prelude['++']([head], curry.free('tail'))
      work = [0]
      def profile(frame, event, arg):
        if (event == 'c_call' and getattr(arg, '__name__', '') == 'pop'
            and (frame.f_code in (ToPython._value.__code__, _convert.__code__)
                 or frame.f_code.co_name in ('_value_source', '_value_metadata'))):
          work[0] += 1
      sys.setprofile(profile)
      try:
        value = curry.eval(goal).one()
      finally:
        sys.setprofile(None)
      print('shared-partial-head', depth, work[0], flush=True)
      counts.append(work[0])
      source, converted = value._args[0], value._value_args[0]
      for _ in range(depth):
        self.assertIs(source[0], source[1])
        self.assertIs(converted[0], converted[1])
        source, converted = source[0], converted[0]
      self.assertEqual(source, 1)
      self.assertEqual(converted, 1)
      self.assertEqual(list(value.free_vars), ['tail'])
      self.assertIs(value.free_vars['tail'], value._value_args[1])
    self.assertLessEqual(counts[1] - counts[0], 12)

  def test_type_rendering_work(self):
    from curry.toolchain.flat2icurry import flatcurry as fc
    from curry.typecheck import sigtable
    counts = []
    for depth in (256, 512):
      ty = fc.TCons(('Prelude', 'Int'), [])
      for _ in range(depth):
        ty = fc.TCons(('Prelude', '[]'), [ty])
      work = [0]
      def profile(frame, event, arg):
        if frame.f_code is sigtable._show_walk.__code__:
          if event == 'return' and isinstance(arg, str):
            work[0] += len(arg)
          elif event == 'c_call' and getattr(arg, '__name__', '') == 'append':
            part = frame.f_locals.get('part')
            if isinstance(part, str):
              work[0] += len(part)
      sys.setprofile(profile)
      try:
        text = sigtable.show_type(ty)
      finally:
        sys.setprofile(None)
      print('type-rendering', depth, len(text), work[0], flush=True)
      self.assertEqual(text, '[' * depth + 'Int' + ']' * depth)
      self.assertLessEqual(work[0], 3 * len(text))
      counts.append(work[0])
    self.assertLessEqual(counts[1], 2 * counts[0])

  def test_source_metadata_depth_order_and_mutation(self):
    from curry.interpreter.conversions import _value_source, _value_metadata
    first, second, other = curry.free('x'), curry.free('x'), curry.free('a')
    counts = []
    for depth in (256, 512):
      value = (first, second, first, other)
      for _ in range(depth):
        value = (value, value)
      sources, retained = {}, {}
      work = [0]
      def profile(frame, event, arg):
        if (event == 'c_call' and getattr(arg, '__name__', '') == 'pop'
            and frame.f_code in (_value_source.__code__, _value_metadata.__code__)):
          work[0] += 1
      sys.setprofile(profile)
      try:
        source = _value_source(cytest.raw.interp(), value, sources)
        metadata = _value_metadata([value], sources, retained)
        before = work[0]
        again = _value_source(cytest.raw.interp(), value, sources)
        repeated = _value_metadata([value], sources, retained)
      finally:
        sys.setprofile(None)
      self.assertIs(source, again)
      self.assertIs(metadata.parts[0], repeated.parts[0])
      self.assertEqual(work[0] - before, 2)
      self.assertEqual(len(sources), depth + 1)
      self.assertEqual(len(retained), depth + 1)
      print('source-metadata', depth, before, 'cached', work[0] - before, flush=True)
      self.assertLessEqual(before, 6 * depth + 12)
      counts.append(before)
      for _ in range(depth):
        self.assertIs(source[0], source[1])
        source = source[0]
      self.assertIs(source[0], first)
      self.assertIs(source[1], second)
      self.assertEqual(list(metadata), ['x', 'a'])
      self.assertIs(metadata['x'], first)
    self.assertLessEqual(counts[1], 2 * counts[0])

    # Shared tuples containing mutable lists must keep independent copies.
    items = [first]
    pair = (items, 1)
    value = (pair, pair)
    sources, retained = {}, {}
    source = _value_source(cytest.raw.interp(), value, sources)
    self.assertIsNot(source[0], source[1])
    self.assertIsNot(source[0][0], source[1][0])
    self.assertEqual(list(_value_metadata([value], sources, retained)), ['x'])
    items[:] = [other]
    self.assertEqual(list(_value_metadata([value], sources, retained)), ['a'])
    self.assertFalse(sources)
    self.assertFalse(retained)

  def test_argument_matching_first_binding(self):
    from curry.interpreter.conversions import _argument_types
    from curry.toolchain.flat2icurry import flatcurry as fc
    from types import SimpleNamespace
    variable = fc.TVar(0)
    first = fc.TCons(('Prelude', 'Int'), [])
    second = fc.TCons(('Prelude', 'Bool'), [])
    for pattern, actual in (
        (fc.TCons(('Prelude', '(,)'), [variable, variable]),
         fc.TCons(('Prelude', '(,)'), [first, second])),
        (fc.FuncType(variable, variable), fc.FuncType(first, second))):
      scheme = SimpleNamespace(typeexpr=fc.FuncType(variable, pattern))
      self.assertIs(_argument_types(scheme, actual, 1, partial=True)[0], first)

  def test_argument_matching_depth_and_sharing(self):
    from curry.interpreter.conversions import _argument_types
    from curry.toolchain.flat2icurry import flatcurry as fc
    from types import SimpleNamespace
    for shared in (False, True):
      counts = []
      for depth in ((2000, 4000) if not shared else (8, 9)):
        pattern = fc.TVar(0)
        actual = leaf = fc.TCons(('Prelude', 'Int'), [])
        for _ in range(depth):
          if shared:
            pattern = fc.TCons(('Prelude', '(,)'), [pattern, pattern])
            actual = fc.TCons(('Prelude', '(,)'), [actual, actual])
          else:
            pattern = fc.TCons(('Prelude', '[]'), [pattern])
            actual = fc.TCons(('Prelude', '[]'), [actual])
        scheme = SimpleNamespace(typeexpr=fc.FuncType(fc.TVar(0), pattern))
        work = [0]
        def profile(frame, event, arg):
          if event == 'call' and frame.f_code.co_name == 'match':
            work[0] += 1
          if (event == 'c_call' and frame.f_code is _argument_types.__code__
              and getattr(arg, '__name__', '') == 'pop'):
            work[0] += 1
        sys.setprofile(profile)
        try:
          result = _argument_types(scheme, actual, 1)
        finally:
          sys.setprofile(None)
        print('argument-matching', shared, depth, work[0], flush=True)
        self.assertIs(result[0], leaf)
        self.assertLessEqual(work[0], 2 * depth + 1)
        counts.append(work[0])
      self.assertLessEqual(counts[1], 2 * counts[0])

  def test_integer_subclass_formatting(self):
    class DisplayInt(int):
      def __str__(self):
        return '123'
    class BrokenInt(int):
      def __str__(self):
        raise RuntimeError('format failed')
    info = curry.import_('Prelude').Int.info
    self.assertEqual(rt.make_node(info, DisplayInt(1 << 63)).successor(0), 123)
    with self.assertRaisesRegex(RuntimeError, '^format failed$'):
      rt.make_node(info, BrokenInt(1 << 63))
    # Small subclasses still use the machine-word path, without formatting.
    self.assertEqual(rt.make_node(info, BrokenInt(123)).successor(0), 123)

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
