'''Issue #393: repeated reads of a stream from an earlier session.'''
import cytest # from ./lib; must be first
import curry


class TestStaleStream(cytest.TestCase):
  def test_repeated_reads(self):
    for half_read in (False, True):
      with self.subTest(half_read=half_read):
        curry.reset()
        if half_read:
          stream = curry.stream(curry.import_('StreamChannel').three)
          self.assertEqual(next(stream), 1)
        else:
          stream = curry.stream(curry.parse('return (1 :: Int)'))
        self.addCleanup(stream.close)
        curry.reset()
        with self.assertRaises(curry.StaleError) as first:
          next(stream)
        message = str(first.exception)
        self.assertEqual(message,
            'the interpreter was reset while consuming results' if half_read
            else 'the interpreter was reset before consuming the stream')
        for read in (list, next, lambda values: next(iter(values)), list, next):
          with self.subTest(read=read):
            with self.assertRaises(curry.StaleError) as repeated:
              read(stream)
            self.assertEqual(str(repeated.exception), message)
