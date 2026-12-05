'''Issue #337: implicit dictionaries carry their module generations.'''
import cytest # from ./lib; must be first
import curry


class TestImplicitOwners(cytest.TestCase):


  def numeric_fixture(self):
    curry.reset(interpret='all', jit='off')
    base = curry.compile('data Number = Number Int\n', name='Number337')
    text = 'instance Num Number where\n  fromInt n = Number (n + 1)\n'
    owner = curry.compile(text, name='Numeric337', imports=[base])
    return base, owner, text


  def test_cursor_session_reset_is_rejected(self):
    base, owner, text = self.numeric_fixture()
    held = curry.term(iter([3]), type='[Number337.Number]')
    from curry.typecheck.builder import IteratorCursor
    cursor = IteratorCursor.of_node(held._node)
    curry.reset(interpret='all', jit='off')
    with self.assertRaisesRegex(curry.StaleError, 'reset'):
      next(cursor)
