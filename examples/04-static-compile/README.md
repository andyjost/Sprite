# Session

The script evaluates Hello from lesson 01 and waits for its background
compilation with curry.wait(Hello).  It then compiles a small text module,
holds answer, resets and compiles new text, catches StaleError from the held
term, and evaluates the rebuilt answer.  reset starts a new session.

save(M, path) writes a module object; reset starts a fresh session, retains
the search path and leaves Prelude registered; load registers the saved
module.  Loading the same file again returns the registered module.
save(M, path, main=M.answer) writes an executable program that loads its
embedded object and prints that goal's answers.  The script runs it in a
child process.  Both forms belong to the backend that saved them.  All
products live in a temporary directory and are removed on exit.

On Windows, saving with a main goal builds a small native launcher that
runs the program with Python. It embeds the module and uses the saving
interpreter and falls back to `python` on PATH when that file is gone.
A matching Sprite installation and Python remain required. On Windows a
parent process owns the lesson's temporary directory and removes it after
the evaluating child exits, when the saved module is no longer mapped.

Text modules are compiled again after curry.reset().  For a file module,
reset and run the import lines again to read its source.  Held modules,
terms and values belong to the previous session and become stale.  This
lesson compiles the text again under the same name in the new session.

A process keeps one compiled object for each module name until it ends.
Under interpret:off, compiling different text under that name after reset
raises LoadError. Start a new process to use the changed compiled object.
With the default interpret:new, the new text starts interpreted.

Run "make stage" at the repository root, then "./run" here.  expected.out
records the output, including the stale-term message and the saved
program's 42.  The matching detour has been removed; see
13-regex-nondeterminism for matching and the guide's session-control
section for session rules.
