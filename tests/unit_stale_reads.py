'''Behaviour of live reads across resets and changing dependencies.'''
import cytest # from ./lib; must be first
import curry
import os
from unittest import skipUnless
from unittest.mock import patch


def write_term(value, name, contents):
  # This test builds an internal state the package never exposes.
  object.__setattr__(value, name, contents)


class TestStaleReads(cytest.TestCase):
  def test_slotted_dependencies(self):
    from curry.objects.terms import Term
    from curry.typecheck.builder import _IteratorSession
    for field in ('_iterator_sessions', '_operator_modules', '_text'):
      for nested in (False, True):
        for read in (curry.show, str, curry.typeof):
          with self.subTest(field=field, nested=nested, read=read.__name__):
            curry.reset(interpret='all', jit='off')
            peer = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
            foreign = peer.import_('Prelude')
            p = curry.import_('Prelude')
            cls = type('Slotted', (Term,), {'__slots__': (field,)})
            value = cls(curry._interpreter_, p.id._form, p.id.symbol)
            write_term(value, '_signature', 'Int')
            if field == '_iterator_sessions':
              record = _IteratorSession(curry._interpreter_)
              record.validate(foreign)
              write_term(value, '_iterator_sessions', (record,))
            elif field == '_operator_modules':
              write_term(value, '_operator_modules', (foreign,))
            else:
              write_term(value, '_text', 'x')
              write_term(value, '_free_vars', {'x': foreign.id})
            root = p.id(value) if nested else value
            if nested:
              # Isolate the child's fields from construction's dependency copy.
              write_term(root, '_operator_modules', ())
              write_term(root, '_iterator_sessions', ())
              write_term(root, '_held_vars', ())
            curry.typeof(root)
            peer.reset()
            with self.assertRaises(curry.StaleError):
              read(root)


  def test_display_scopes(self):
    from curry.objects.terms import Term, Var
    from curry.expressions import typed
    curry.reset(interpret='all', jit='off')
    p = curry.import_('Prelude')
    t = p.id(1)
    b = curry.Bindings([('x', t)])
    self.assertEqual(curry.show([b, b]), '[{x=id 1},{x=id 1}]')
    # Variables and iterators have their own display; typed forms expose sharing.
    v = Var(curry._interpreter_, 'v')
    write_term(v, '_form', [t, t])
    self.assertEqual(curry.show([v, v]), '[v,v]')
    value = Term(curry._interpreter_, iter([t, t]))
    self.assertEqual(curry.show([value, value]), '[<iterator>,<iterator>]')
    value = p.id(0)
    write_term(value, '_operator_modules', (p, p))
    self.assertEqual(curry.show(value), 'id 0')
    self.assertEqual(curry.show([typed(t, 'Int'), typed(t, 'Int')]),
                     'let x1 = id 1 in [x1,x1]')

  def test_constructor_overlay_keeps_original_child_owner(self):
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    symbol = curry.import_('Prelude').Just.symbol
    child = curry.Data(other, [symbol._info, 1], symbol, (1,))
    module = curry.compile('data Box = Box (Maybe Int) Int')
    value = module.Box(child, 0)
    other.reset()
    self._assert_stale_reads(value)

  def test_retained_constructor_class_replacement(self):
    from curry.objects.terms import Term
    for nested in (False, True):
      curry.reset(interpret='all', jit='off')
      other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
      constructor = curry.import_('Prelude').Just
      original = constructor.symbol
      try:
        value = Term(curry._interpreter_, (0, (constructor, 1)) if nested else constructor)
        curry.show(value)
        curry.typeof(value)
        str(value)
        constructor.symbol = other.import_('Prelude').Just.symbol
        other.reset()
        for read in (curry.eval, curry.show, curry.typeof, str):
          with self.subTest(nested=nested, read=read.__name__):
            with self.assertRaises(curry.StaleError):
              read(value)
      finally:
        constructor.symbol = original

  def test_mutable_forms_observe_new_content(self):
    from curry.objects.terms import Term, ValueList, LetForm
    from curry.expressions import typed
    for kind in ('list', 'value-list', 'typed', 'let'):
      curry.reset(interpret='all', jit='off')
      other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
      foreign = other.import_('Prelude').id(1)
      form = {'list': [1], 'value-list': ValueList([1]),
              'typed': typed(1, 'Int'), 'let': LetForm(1, {})}[kind]
      value = Term(curry._interpreter_, form)
      curry.show(value)
      curry.typeof(value)
      if isinstance(form, list):
        form.append(foreign)
      elif kind == 'let':
        form.bindings['x'] = foreign
      else:
        form.value = foreign
      other.reset()
      for read in (curry.eval, curry.show, curry.typeof, str):
        with self.subTest(kind=kind, read=read.__name__):
          with self.assertRaises(curry.StaleError):
            read(value)

  def test_warmed_bindings_observe_new_content(self):
    from curry.objects.terms import check_live
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    bindings = curry.Bindings([('x', 1)])
    value = curry.Answer(0, bindings)
    check_live(value)
    curry.show(value)
    bindings._items['x'] = other.import_('Prelude').id(1)
    other.reset()
    for read in (check_live, curry.show, str):
      with self.subTest(read=read.__name__):
        with self.assertRaises(curry.StaleError):
          read(value)

  def test_warmed_iterator_records_observe_new_owners(self):
    from curry.typecheck.builder import _IteratorSession
    for kind in ('source', 'iterator', 'nested-record'):
      curry.reset(interpret='all', jit='off')
      other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
      source = iter([1])
      value = (curry.Term(curry._interpreter_, source) if kind == 'iterator'
               else curry.term(source, type='[Int]'))
      curry.show(value)
      curry.typeof(value)
      record = value._iterator_sessions[0]
      if kind == 'nested-record':
        record.retain([_IteratorSession(other)])
      else:
        record.validate(other.import_('Prelude'))
      other.reset()
      for read in (curry.eval, curry.show, curry.typeof, str):
        with self.subTest(kind=kind, read=read.__name__):
          with self.assertRaises(curry.StaleError):
            read(value)

  def test_warmed_parsed_variable_observes_new_owner(self):
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    value = curry.parse('x where x free')
    curry.show(value)
    curry.typeof(value)
    other.import_('Prelude').id(value.free_vars['x'])
    other.reset()
    for read in (curry.eval, curry.show, curry.typeof, str):
      with self.subTest(read=read.__name__):
        with self.assertRaises(curry.StaleError):
          read(value)

  def test_warmed_raw_forms_keep_the_containing_session(self):
    from curry import expressions as X
    from curry.typecheck.builder import Description
    from curry.typecheck.engine import Lit
    from curry.objects.terms import check_live
    # These compatibility forms expose no children to walk_forms. Their
    # containing term still owns the graph and rejects its retired session.
    factories = (
        lambda: curry.term(1)._node, lambda: X.free(),
        lambda: X.choice(1, 2), lambda: X.cons(1, X.nil),
        lambda: X.anchor(1, name='x'), lambda: X.fwd(1),
        lambda: X.nil, lambda: X.fail, lambda: Lit(1),
        lambda: Description(curry._interpreter_, (1,)))
    for factory in factories:
      curry.reset(interpret='all', jit='off')
      form = factory()
      value = curry.Term(curry._interpreter_, form)
      check_live(value)
      curry.typeof(value)
      curry.reset()
      for read in (curry.eval, curry.show, curry.typeof, str):
        with self.subTest(kind=type(form).__name__, read=read.__name__):
          with self.assertRaises(curry.StaleError):
            read(value)

  def test_variable_acquires_foreign_owner_after_warm_read(self):
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    variable = curry.free('x')
    value = curry.import_('Prelude').id(variable)
    curry.show(value)
    curry.typeof(value)
    other.import_('Prelude').id(variable)
    other.reset()
    for read in (curry.eval, curry.show, curry.typeof, str):
      with self.subTest(read=read.__name__):
        with self.assertRaises(curry.StaleError):
          read(value)

  def test_symbol_owner_replacement(self):
    curry.reset(interpret='all', jit='off')
    other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
    owner = other.import_('Prelude')
    value = curry.import_('Prelude').id(1)
    curry.show(value)
    value.symbol.module = owner
    other.reset()
    for read in (curry.eval, curry.show, curry.typeof, str):
      with self.subTest(read=read.__name__):
        with self.assertRaises(curry.StaleError):
          read(value)

  def test_term_public_symbol_assignment_is_refused(self):
    def outcome(read, value):
      result = read(value)
      if isinstance(result, curry.Results):
        try:
          return list(result)
        finally:
          result.close()
      return result

    reads = (curry.eval, curry.show, curry.typeof, str)
    for kind in ('call', 'nested', 'literal'):
      curry.reset(interpret='all', jit='off')
      other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
      # Another constructor, not the same function of another interpreter:
      # a read that followed the assigned symbol would give another result.
      replacement = other.import_('Prelude').Just.symbol
      p = curry.import_('Prelude')
      child = curry.term(1) if kind == 'literal' else p.id(1)
      value = p.id(child) if kind == 'nested' else child
      before = [outcome(read, value) for read in reads]
      with self.assertRaisesRegex(AttributeError, 'term is immutable'):
        child.symbol = replacement
      other.reset()
      for read, expected in zip(reads, before):
        with self.subTest(kind=kind, read=read.__name__):
          self.assertEqual(outcome(read, value), expected)

  def test_term_stored_symbol_replacement(self):
    for kind in ('call', 'nested', 'literal'):
      curry.reset(interpret='all', jit='off')
      other = curry.interpreter.Interpreter(flags={'interpret': 'all', 'jit': 'off'})
      replacement = other.import_('Prelude').id.symbol
      p = curry.import_('Prelude')
      child = curry.term(1) if kind == 'literal' else p.id(1)
      value = p.id(child) if kind == 'nested' else child
      curry.show(value)
      curry.typeof(value)
      write_term(child, '.symbol', replacement)
      other.reset()
      for read in (curry.eval, curry.show, curry.typeof, str):
        with self.subTest(kind=kind, read=read.__name__):
          with self.assertRaises(curry.StaleError):
            read(value)

  @skipUnless(hasattr(os, 'fork'), 'process-fork callbacks require POSIX fork')
  def test_render_spanning_busy_fork(self):
    result = cytest.run_in_subprocess(r'''
import curry, os
from unittest.mock import patch
from curry.utility.procfork import _native
curry.reset(interpret='all', jit='off')
value = curry.import_('Prelude').id(1)
info = value.symbol._info
scheme = info._get_scheme()
parent = os.getpid()
child = None
def fork_read():
    global child
    if child is None:
        child = os.fork()
    return scheme
native = _native()
owner = native._fork_work_begin()
try:
    with patch.object(info, '_get_scheme', side_effect=fork_read):
        try:
            str(value)
        except curry.ForkError:
            if os.getpid() != parent:
                os._exit(0)
            raise
        else:
            if os.getpid() != parent:
                os._exit(3)
finally:
    native._fork_work_end(owner)
assert child is not None
_, status = os.waitpid(child, 0)
assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, status
print('ok')
''', timeout=45)
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertEqual(result.stdout.splitlines(), ['ok'])

  def test_render_spanning_reset(self):
    for read in (curry.show, str):
      for arg in (1, [1]):
        for fail in (False, True):
          curry.reset(interpret='all', jit='off')
          value = curry.import_('Prelude').id(arg)
          read(value)
          info = value.symbol._info
          scheme = info._get_scheme()
          def reset_during_read():
            curry.reset(interpret='all', jit='off')
            if fail:
              raise ValueError('read failed after reset')
            return scheme
          with self.subTest(read=read.__name__, arg=arg, fail=fail):
            with patch.object(info, '_get_scheme', side_effect=reset_during_read):
              with self.assertRaises(curry.StaleError):
                read(value)


  def _assert_stale_reads(self, value):
    with self.assertRaises(curry.StaleError) as expected:
      curry.eval(value)
    for read in (curry.show, curry.typeof, str):
      with self.subTest(read=read.__name__):
        with self.assertRaises(curry.StaleError) as actual:
          read(value)
        self.assertEqual(str(actual.exception), str(expected.exception))
