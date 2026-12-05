from ..evaluation import report_error
from . import commands
from . import options
from .resolve import resolve
import importlib, os, sys
curry = importlib.import_module(__package__[:__package__.find('.')])

__all__ = ['REPL']

def trap(fatal=False):
  def decorator(f):
    def decorated(*args, **kwds):
      try:
        f(*args, **kwds)
      except SystemExit:
        raise
      except KeyboardInterrupt as error:
        for note in getattr(error, '__notes__', ()):
          print(note, file=sys.stderr)
        if fatal:
          sys.exit(1)
      except BaseException as e:
        args[0].status = report_error(e)
        if fatal:
          sys.exit(1)
    return decorated
  return decorator

class REPL(object):
  '''A Curry read-eval-print loop.'''
  def __new__(cls, args, **kwds):
    self = object.__new__(cls)
    curry.program_arguments = []
    self.status = 0
    self.verbosity = 1
    self.pakcs_options = {}
    self.command = None
    self.args = None
    self.module = None
    self.added = []
    self.added_names = []
    self.reload_pending = False
    # The last load, retained across a reset or an unsuccessful retry.
    self.loaded = None
    self.loaded_name = None
    self.loaded_source = None
    self.action = kwds.pop('action', cls.defaultaction)
    self.options = options.Options(self)
    return self

  @trap(fatal=True)
  def __init__(self, args, **kwds):
    '''
    Initialize the REPL.

    Command-line arguments are processed, and an exception is raised if any of
    them fail.
    '''
    if '--' in args:
      boundary = args.index('--')
      curry.program_arguments = args[boundary + 1:]
      args = args[:boundary]
    self.batch = bool(args)
    args = args[::-1]
    illegal = []
    cmds = []
    while args:
      command = args.pop()
      if not command.startswith(':'):
        illegal.append(command)
      else:
        subargs = []
        while args:
          if args[-1].startswith(':'):
            break
          else:
            subargs.append(args.pop())
        cmds += [(command, subargs)]
    if illegal:
      raise ValueError("Illegal arguments: %s" % (' '.join(illegal),))
    for self.command, self.args in cmds:
      self.eval()
      if self.status:
        sys.exit(self.status)
    # Settings alone configure a session whose commands arrive on stdin.
    self.batch = any(resolve(command, commands.COMMANDS, 'command') != ':set'
                     for command, _ in cmds)
    if self.loaded is None:
      self.command = ':load'
      self.args = ['Prelude']
      self.eval()

  def read(self):
    '''Read user input.'''
    try:
      line = input('%s> ' % (self.module.__name__ if self.module is not None else ''))
    except EOFError:
      sys.exit(self.status)
    if not line:
      self.command = None
      self.args = None
    elif line.startswith(':'):
      command, *tail = line.split(maxsplit=1)
      self.command = resolve(command, commands.COMMANDS, 'command')
      text = tail[0] if tail else ''
      self.args = [text] if self.command in (':eval', ':type', ':load', ':save') and text else text.split()
    else:
      self.command = ':eval'
      self.args = [line]

  def eval(self):
    '''Evaluate a command.'''
    if not self.command:
      return
    else:
      commands.eval(self.command, self)

  def set_flags(self, **flags):
    """Reset with validated flags, then import the session's module again."""
    from ...interpreter.flags import get_default_flags, getflags
    defaults = dict(get_default_flags(), **getflags())
    settings = dict({name: value for name, value in curry.flags.items()
        if value != defaults[name]}, **flags)
    program_name = curry.program_name
    program_arguments = list(curry.program_arguments)
    # Remember names separately from live modules: a failed restart has no
    # expression scope, but the next restart must try the entire program.
    reset_done = False
    try:
      self.reload_pending = self.loaded is not None
      self.module = None
      self.added = []
      curry.reset(**settings)
      reset_done = True
      self.options.values.update(curry.flags)
      self.options.values.update(flags)
      if self.loaded_source is not None and not os.path.isfile(self.loaded_source):
        raise curry.ModuleLookupError(
            'source file for %r is missing; searched curry.path' % self.loaded_name)
      module = curry.import_(self.loaded_name or 'Prelude')
      added = [curry.import_(name) for name in self.added_names]
      self.module, self.added = module, added
      self.reload_pending = False
    except (Exception, KeyboardInterrupt) as failure:
      self.reload_pending = self.loaded is not None
      # An ordinary load error already has a new session with a Prelude.
      # Complete another reset if reset or an import was interrupted.
      needs_reset = not reset_done or isinstance(failure, KeyboardInterrupt)
      interrupted = None
      while True:
        try:
          self.module, self.added = None, []
          if needs_reset:
            curry.reset(**settings)
          self.options.values.update(curry.flags)
          self.options.values.update(flags)
          self.module = curry.import_('Prelude')
          break
        except KeyboardInterrupt as error:
          # Finish recovery even if the interrupt arrived while handling
          # a load error. Report the interrupt once the prompt is usable.
          interrupted = error
          needs_reset = True
      if interrupted is not None:
        raise interrupted
      raise
    finally:
      curry.program_name = program_name
      curry.program_arguments = program_arguments

  def defaultaction(self, value):
    '''The default handler for values.'''
    print(curry.show(value))

  def enter(self):
    '''Enter the loop.'''
    @trap(fatal=False)
    def body(repl):
      self.read()
      self.eval()
    while True:
      body(self)
