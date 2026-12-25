"""Exact test expectations for cau-placc/curry-frontend#154."""


CORRECT_PI = '3.141592653589793'
UPSTREAM_PI = '3.1415926535897927'
PI_FUNCTION = (
    b'(IFunction ("Prelude","_impl#pi#Prelude.Floating#Prelude.Float#",416) '
    b'0 Public [] (IFuncBody (IBlock [] [] (IReturn (ILit (IFloat '
    b'3.141592653589793))))))')


def library_icy_form(name, pinned, actual):
  """Check every byte and report which permitted product form was seen."""
  if pinned == actual:
    return 'exact pin'
  if name != 'Prelude':
    raise AssertionError('%s differs from its pin' % name)
  # cau-placc/curry-frontend#154: exactly this function and this literal.
  # Counting its complete record rejects absent, changed or duplicate pi records.
  if pinned.count(PI_FUNCTION) != 1:
    raise AssertionError('expected exactly one corrected Prelude.pi function')
  old = PI_FUNCTION.replace(CORRECT_PI.encode(), UPSTREAM_PI.encode())
  if pinned.replace(PI_FUNCTION, old, 1) == actual:
    return 'upstream Prelude.pi (%s)' % UPSTREAM_PI
  raise AssertionError('Prelude differs beyond the permitted pi literal')
