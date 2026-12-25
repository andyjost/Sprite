'''Completed character lists at a converted search boundary.'''
import cytest # from ./lib; must be first
import curry
from curry.backends.cxx import curryrtbindings as rt
from curry.interpreter.conversions import ToPython
from unittest.mock import patch

native = rt._curryrtbindings
SOURCE = r'''
import Control.SetFunctions
data Record = Record { first :: String, second :: String }
shared :: String -> (Record, [String])
shared s = (Record s s, [s,s])
pair :: String -> (String,String)
pair s = (s,s)
branches :: (String,String)
branches = pair ['a',c,c] where c = 'b' ? 'c'
collected :: [String]
collected = sortValues (set0 ("cat" ? "dog"))
nul :: String
nul = "a\0b"
action :: IO String
action = return nul
'''


def measured(action):
  before = native._string_result_counts()
  result = action()
  return result, tuple(a-b for a, b in zip(native._string_result_counts(), before))


class TestStringResult(cytest.TestCase):
  def setUp(self):
    curry.reset(interpret='all', jit='off')
    self.module = curry.compile(SOURCE, name='StringResult')

  def test_code_points(self):
    p = curry.import_('Prelude')
    for text in ('', '\0', 'a\0b', '\u03bb\U0001f642\U0010ffff'):
      self.assertEqual(curry.eval(curry.term(text)).one(), text)
    self.assertEqual(curry.eval(self.module.nul).one(), 'a\0b')
    # String input is UTF-8, but a Curry Char can hold a lone surrogate.
    with self.assertRaises(UnicodeEncodeError):
      curry.term('\ud800')
    for cp, expected in ((0xd800, '\ud800'), (0xdfff, '\udfff'), (0x110000, '\ufffd')):
      term = p[':'](p.prim_chr(cp), 'xyz')
      result, work = measured(lambda: curry.eval(term).one())
      self.assertEqual(result, expected + 'xyz')
      self.assertEqual(work[:2], (4, 1))

  def test_choices_sets_and_lifetime(self):
    results = curry.eval(self.module.branches)
    first = next(results)
    rt.gc_collect()
    second = next(results)
    self.assertEqual(list(results), [])
    self.assertEqual(curry.eval(self.module.collected).one(), ['cat', 'dog'])
    curry.reset()
    rt.gc_collect()
    # Pull-tabbing the interior choice gives the two fields distinct
    # spines. The deterministic pair below retains one shared root.
    self.assertEqual(sorted([first, second]), [('abb', 'abb'), ('acc', 'acc')])

  def test_io_result(self):
    value, work = measured(lambda: curry.eval(self.module.action).one())
    self.assertEqual((value, work), ('a\0b', (3, 1, 0)))
    stream = curry.stream(self.module.action)
    outputs, work = measured(lambda: list(stream))
    self.assertEqual(outputs, [])
    self.assertEqual((stream.result, work), ('a\0b', (3, 1, 0)))

  def test_sharing_and_reuse(self):
    for size in (128, 256):
      text = 'a\0\U0001f642b' * size
      for fn in (self.module.shared, self.module.pair):
        goal = fn(text)
        value, work = measured(lambda: curry.eval(goal).one())
        self.assertEqual(work, (len(text), 1, 0))
        if isinstance(value[1], list):
          record, items = value
          rt.gc_collect()
          self.assertEqual(curry.eval(record).one().args, (text, text))
          value = (*record.args, *items)
        for item in value:
          self.assertEqual(item, text)
          self.assertIs(item, value[0])

  def test_spines_and_bindings(self):
    p = curry.import_('Prelude')
    x = curry.free('x', type='String')
    goal = p['&>'](p['=:='](x, 'bound value'), x)
    answer = curry.solve(goal).one()
    self.assertEqual(answer.value, 'bound value')
    self.assertEqual(answer.bindings['x'], 'bound value')
    tail = curry.term('shared suffix')
    term = (p[':'](curry.Char('x'), tail), tail, tail)
    value = curry.eval(term).one()
    self.assertEqual(value, ('xshared suffix', 'shared suffix', 'shared suffix'))
    self.assertIs(value[1], value[2])

  def test_partial_and_raw(self):
    p = curry.import_('Prelude')
    tail = curry.free('tail', type='String')
    c = curry.free('c', type='Char')
    value, work = measured(lambda: curry.eval(p[':'](curry.Char('a'), tail)).one())
    self.assertEqual(work[1], 0)
    self.assertIs(value.args[1], tail)
    self.assertEqual(value.args[0], 'a')
    value, work = measured(lambda: curry.eval(curry.term([curry.Char('a'), c])).one())
    self.assertEqual(work[1], 0)
    self.assertIs(value[1], c)
    for term in (curry.term([1, 2, 3]), curry.term([])):
      value, work = measured(lambda: curry.eval(term).one())
      self.assertEqual(work, (0, 0, 0))
      self.assertEqual(value, ToPython()(term._node))
    node, work = measured(lambda: cytest.raw.values(curry.term('ab')).one())
    self.assertEqual(work, (0, 0, 0))
    self.assertEqual(ToPython()(node, convert_strings=False), [curry.Char('a'), curry.Char('b')])
    # Even below a suspended computation, the probe must not force a thunk.
    lazy = cytest.raw.expr(cytest.raw.cons(curry.Char('x'), [p.id, 'tail']))
    copy, work = measured(lambda: native._test_string_result(lazy))
    self.assertIsInstance(copy, curry.backends.Node)
    self.assertEqual(work[1], 0)
    self.assertEqual(copy.successor(1).info.name, 'id')

  def test_work_and_heap(self):
    for size in (8192, 16384, 1000000):
      text = 'x' * size
      # Start after input construction. Neither a snapshot nor Python Char
      # construction belongs to this pull, even for the million-cell case.
      state = rt.RuntimeState(cytest.raw.interp(), rt.Node.create_string(text))
      state._string_results = True
      values = state.generate_values()
      allocations = rt.gc_allocation_count()
      entries = native._heap_status()['entries']
      result, work = measured(lambda: next(values))
      # One uninterrupted pull and the status read itself.
      self.assertEqual(native._heap_status()['entries'] - entries, 2)
      self.assertEqual(rt.gc_allocation_count(), allocations)
      self.assertIs(type(result), str)
      self.assertEqual(result, text)
      self.assertEqual(work, (size, 1, size // 4096))
      self.assertEqual(list(values), [])
      state.close()

  def test_shared_partial_work(self):
    cons = curry.import_('Prelude')[':']
    for size in (20, 40):
      tail = curry.free('xs', type='String')
      for _ in range(size):
        tail = cons(curry.Char('t'), tail)
      goal = curry.term([cons(curry.Char('a'), tail) for _ in range(size)])
      values, work = measured(lambda: curry.eval(goal).one())
      self.assertEqual(len(values), size)
      self.assertTrue(all(v.args[1] is values[0].args[1] for v in values))
      self.assertEqual(work, (2*size, 0, 0))

  def test_record_work(self):
    for size in (128, 256):
      fields = ('x'*size, 'y'*size)
      goal = self.module.Record(*fields)
      with patch.object(ToPython, '_steps', autospec=True, side_effect=ToPython._steps) as steps:
        value, work = measured(lambda: curry.eval(goal).one())
      self.assertEqual(value.args, fields)
      self.assertEqual(steps.call_count, 3)
      self.assertEqual(work, (2*size, 2, 0))

  def test_cancel(self):
    node = rt.Node.create_string('x'*16384)
    with self.assertRaisesRegex(rt.EvaluationError, 'evaluation interrupted'):
      native._test_string_result(node, cancel=True)
    self.assertEqual(native._test_string_result(node), 'x'*16384)


if __name__ == '__main__':
  import unittest
  unittest.main()
