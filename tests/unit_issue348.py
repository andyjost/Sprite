'''Issue #348: a retained type record belongs to one module generation.'''
import cytest # from ./lib; must be first
import curry


OLD = 'data Color = Red | Blue\n'


class TestTypeRecords(cytest.TestCase):
  def fixture(self):
    curry.reset(interpret='all', jit='off')
    owner = curry.compile(OLD, name='Dep348')
    return owner, curry.info(owner).types['Color']


  def readers(self, kept):
    return {name: lambda name=name: getattr(kept, name) for name in (
        'name', 'fullname', 'module', 'constructors', 'cls', 'datatype', 'icurry')}


  def test_reset_rejects_all_attributes(self):
    owner, kept = self.fixture()
    old_hash = hash(kept)
    index = {kept: 'held'}
    raw = kept._datatype
    curry.reset(interpret='all', jit='off')
    for name, read in self.readers(kept).items():
      with self.subTest(name=name):
        with self.assertRaisesRegex(curry.StaleError, 'reset'):
          read()
    self.assertEqual(hash(kept), old_hash)
    self.assertEqual(index[kept], 'held')
    self.assertEqual(kept, raw)
    self.assertEqual(kept, kept)


  def test_constructor_class_exposes_same_checked_record(self):
    owner, kept = self.fixture()
    cls = curry.info(owner).types['Color'].cls
    self.assertIs(owner.Red.datatype, kept)
    self.assertIsInstance(owner.Red, cls)
