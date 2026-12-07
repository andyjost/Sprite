"""Child environments for tests that create throwaway git repositories."""
import os


def isolated_git_env(environ=None):
  """Return a new mapping with no caller Git state except GIT_EXEC_PATH.

  Drop caller GIT_* variables, ignoring case on every platform. Disable
  global and system configuration, global ignores and global attributes.
  The caller's mapping is unchanged. A fixture needing its own GIT_* setting
  must add it to the returned mapping after this call.

  The two configuration files are named through variables that git reads
  since 2.32. An older git still reads the caller's configuration files, as
  it did without this helper.

  This does not sandbox the rest of the environment: PATH, HOME, TMPDIR,
  PYTHON* and all other non-GIT_* entries stay the caller's. Tool diagnostic
  and cache destinations selected by those entries remain caller instructions.
  """
  env = {key: value for key, value in
      (os.environ if environ is None else environ).items()
      if not key.upper().startswith('GIT_') or key.upper() == 'GIT_EXEC_PATH'}
  env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
      GIT_CONFIG_COUNT='2', GIT_CONFIG_KEY_0='core.excludesFile',
      GIT_CONFIG_VALUE_0=os.devnull, GIT_CONFIG_KEY_1='core.attributesFile',
      GIT_CONFIG_VALUE_1=os.devnull)
  return env
