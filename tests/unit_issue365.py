'''Issue #365: every read of results from an earlier session is stale.'''
import cytest # from ./lib; must be first
import curry


class TestStaleResults(cytest.TestCase):
  def test_reset_between_wrapper_check_and_generator(self):
    for evaluate in (curry.eval, curry.solve):
      for bound in (False, True):
        with self.subTest(api=evaluate.__name__, bound=bound):
          curry.reset(interpret='all', jit='off')
          results = evaluate(curry.parse('x where x free' if bound else '1'))
          check = results._check
          def reset_after_check():
            check()
            # Force the reset at the boundary without scheduling or sleeps.
            results._check = check
            curry.reset(interpret='all', jit='off')
          results._check = reset_after_check
          with self.assertRaises(curry.StaleError) as first:
            next(results)
          message = str(first.exception)
          self.assertEqual(message, 'the interpreter was reset before consuming the results')
          for read in (next, list, lambda values: values.one()):
            with self.subTest(read=read):
              with self.assertRaises(curry.StaleError) as repeated:
                read(results)
              self.assertEqual(str(repeated.exception), message)

  def test_repeated_reads(self):
    for evaluate in (curry.eval, curry.solve):
      for half_read in (False, True):
        for bound in (False, True):
          with self.subTest(api=evaluate.__name__, half_read=half_read, bound=bound):
            curry.reset(interpret='all', jit='off')
            text = 'x where x free' if bound else '1 ? 2 ? 3'
            results = evaluate(curry.parse(text))
            if half_read:
              next(results)
            curry.reset(interpret='all', jit='off')
            message = ('the interpreter was reset while consuming results' if half_read
                else 'the interpreter was reset before consuming the results')
            for read in (next, list, lambda values: next(iter(values)),
                         lambda values: values.one(), next, list):
              with self.subTest(read=read):
                with self.assertRaises(curry.StaleError) as caught:
                  read(results)
                self.assertEqual(str(caught.exception), message)
            # Diagnostics must remain usable even after a stale read closed it.
            self.assertIn('Results', repr(results))

  def test_exhausted_and_closed_results_after_reset(self):
    curry.reset(interpret='all', jit='off')
    exhausted = curry.eval(curry.parse('1'))
    self.assertEqual(list(exhausted), [1])
    closed = curry.eval(curry.parse('2'))
    closed.close()
    self.assertEqual(list(closed), [])
    curry.reset(interpret='all', jit='off')
    for results in (exhausted, closed):
      for read in (next, list, lambda values: values.one()):
        with self.assertRaises(curry.StaleError):
          read(results)
