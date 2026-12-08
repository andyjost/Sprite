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
    self.session_populated = False
    self.reload_pending = False
    # The last load, retained across a reset or an unsuccessful retry.
    self.loaded = None
    self.loaded_name = None
    self.loaded_source = None
    self.loaded_target = None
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
      self.session_populated = False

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

  def set_flags(self, *, _loading=None, _restart=True, **flags):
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
      if _restart:
        curry.reset(**settings)
      reset_done = True
      self.session_populated = True
      self.options.values.update(curry.flags)
      module = (curry.import_(_loading) if _loading is not None else
          commands.load_program(self.loaded_target or 'Prelude')[0])
      added = ([] if _loading is not None else
          [curry.import_(name) for name in self.added_names])
      self.module, self.added = module, added
      self.reload_pending = False
      if _restart and module.__name__ == 'Prelude' and not added:
        self.session_populated = False
    except (Exception, KeyboardInterrupt) as failure:
      self.reload_pending = self.loaded is not None
      # An ordinary load error already has a new session with a Prelude.
      # Complete another reset if reset or an import was interrupted.
      needs_reset = not reset_done or isinstance(failure, KeyboardInterrupt)
      interrupted = None
      reported = False
      while True:
        try:
          self.module, self.added = None, []
          if needs_reset:
            curry.reset(**settings)
          self.session_populated = True
          self.options.values.update(curry.flags)
          self.module = curry.import_('Prelude')
          break
        except KeyboardInterrupt as error:
          # Finish recovery even if the interrupt arrived while handling
          # a load error. Report the interrupt once the prompt is usable.
          if not reported:
            self.status = report_error(failure)
            reported = True
          error.add_note('KeyboardInterrupt during recovery')
          interrupted = error
          needs_reset = True
        except Exception as recovery:
          # reset can fail after establishing Prelude. Use only the current
          # registry, never a module from the discarded session.
          self.module = curry.modules.get('Prelude')
          if self.module is not None:
            try:
              curry.info(self.module)
            except Exception:
              self.module = None
          if not reported:
            self.status = report_error(failure)
          if interrupted is not None:
            for note in interrupted.__notes__:
              print(note, file=sys.stderr)
          raise
      if interrupted is not None:
        raise interrupted
      raise
    finally:
      self.options.values.update(curry.flags)
      curry.program_name = program_name
      curry.program_arguments = program_arguments

    if (_loading is None and self.loaded is not None
        and self.loaded_target != 'Prelude'):
      self._record_program(module)

  def _record_program(self, module):
    """Record the program imported by load or a successful restart."""
    info = curry.info(module)
    self.loaded_name = module.__name__
    self.loaded_source = info.file
    curry.program_name = info.name
    if info.file is not None:
      dirname = os.path.dirname(os.path.abspath(info.file))
      if dirname not in curry.path:
        curry.path.insert(0, dirname)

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
