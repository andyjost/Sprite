#!/usr/bin/env python3
"""Classify repository-relative changed paths for landing checks.

Except for the front-end packaging input ``frontend/README.pypi.md``, a
nonempty list entirely matching ``docs/*``, ``*.md`` or ``*.rst`` is docs
(including AGENTS.md). These shell patterns match slashes too. Unknown paths
and an empty list require platform. The inherited docs rule takes precedence
even inside src/. All other src/ paths require platform; unrecognized text
files do too. Mixed changes take
platform over local over docs. Feed both names of a rename
with ``git diff --no-renames --name-only -z BASE...HEAD | ... --null``.
"""

import argparse
from fnmatch import fnmatchcase
import sys


# First match wins. The packaging README precedes the inherited docs rules.
RULES = (
    ('frontend/README.pypi.md', 'platform', 'Required front-end packaging input'),
    ('docs/*', 'docs', 'Existing documentation route'),
    ('*.md', 'docs', 'Existing Markdown route'),
    ('*.rst', 'docs', 'Existing reStructuredText route'),
    ('src/*', 'platform', 'All package, runtime, binding and launcher code'),
    ('CMakeLists.txt', 'platform', 'Build configuration'),
    ('Makefile', 'platform', 'Build and stage commands'),
    ('pyproject.toml', 'platform', 'Distribution configuration'),
    ('VERSION', 'platform', 'Package and ABI version'),
    ('getsprite*', 'platform', 'Installation entry points'),
    ('.gitmodules', 'platform', 'Submodule dependencies'),
    ('.gitattributes', 'platform', 'Checkout line endings and attributes'),
    ('.github/*', 'platform', 'Workflows and CI scripts'),
    ('scripts/*', 'platform', 'Build, packaging and development scripts'),
    ('conda/*', 'platform', 'Environment and package recipes'),
    ('frontend/*', 'platform', 'Front-end distribution'),
    ('extern/*', 'platform', 'Native submodules'),
    ('tests/lib/*', 'platform', 'Shared test runner and harness'),
    ('tests/manifest.json', 'platform', 'CI selection and resource budgets'),
    ('curry/lib/*/.curry/*', 'platform', 'Pinned compiler products'),
    ('curry/lib/.curry/*', 'platform', 'Pinned root compiler products'),
    ('curry/lib/*.curry', 'platform', 'Library source can invalidate pinned products'),
    ('tests/unit_ci_tier.py', 'platform', 'Landing classifier regression tests'),
    ('tests/unit_free_threading.py', 'platform', 'Free-threaded workflow probe'),
    ('tests/unit_cpm_repl.py', 'platform', 'Workflow CPM probe'),
    ('tests/unit_readshowterm.py', 'platform', 'Workflow CPM probe'),
    ('tests/unit_community.py', 'platform', 'Workflow community probe'),
    ('tests/unit_cpm_search.py', 'platform', 'CPM index quantified-property probe'),
    ('tests/unit_build.py', 'platform', 'Distribution workflow path filter'),
    ('tests/unit_windows_aot.py', 'platform', 'Windows AOT probe'),
    ('tests/unit_cxx_tiered.py', 'platform', 'Windows swap probe'),
    ('tests/unit_make.py', 'platform', 'Windows compilation probe'),
    ('tests/unit_cxx_interp.py', 'platform', 'Windows compilation probe'),
    ('tests/unit_loadsave.py', 'platform', 'Windows saved-program probe'),
    # Suite globs do not promote individual tests to platform.
    ('tests/unit_*.py', 'local', 'Unit test files'),
    ('tests/func_*.py', 'local', 'Functional test files'),
    ('tests/data/cxx/*', 'platform', 'Compiler inputs in macOS CI'),
    ('tests/data/cpm/*', 'platform', 'CPM workflow expectations and budgets'),
    # Test programs stay local before the broader overlay discovery rules.
    ('tests/data/curry/*', 'local', 'Curry test programs and data'),
    ('tests/overlay/*', 'platform', 'Workflow make overlay inputs'),
    ('tests/*.curry', 'platform', 'Overlay source discovery, including nested sources'),
    ('tests/*.lcurry', 'platform', 'Overlay literate-source discovery'),
    ('tests/*.icy', 'platform', 'Overlay product discovery'),
    ('tests/*/.curry/*', 'platform', 'Overlay compiler products'),
    ('tests/.cache/*', 'platform', 'Workflow cache and log paths'),
    ('examples/Peano.curry', 'platform', 'Distribution and release smoke program'),
    ('examples/.curry/*', 'platform', 'Distribution smoke compiled products'),
    ('examples/04-static-compile/*', 'platform', 'Windows static-compilation example'),
    ('examples/01-run-with-python/*', 'platform', 'Static-compilation example imports'),
    ('examples/15-dependency-solver/*', 'platform', 'Nightly dependency benchmark'),
    ('examples/21-cxx-types-overloads/*', 'platform', 'Nightly overload benchmark'),
    ('examples/cxx/*', 'platform', 'Overload benchmark Curry imports'),
    ('tests/data/*', 'local', 'Test data and Curry programs'),
    ('examples/*', 'local', 'Example programs'),
    ('tests/README', 'local', 'Unbuilt test guide'),
)


def path_tier(path):
    # Git paths are relative, use '/', and contain no dot navigation. Fail
    # closed for malformed input rather than normalizing it into a local rule.
    if not path or path.startswith('/') or '\\' in path or any(
            part in ('', '.', '..') for part in path.split('/')):
        return 'platform'
    for pattern, tier, _ in RULES:
        if fnmatchcase(path, pattern):
            return tier
    return 'platform'


def classify(paths):
    tiers = [path_tier(path) for path in paths]
    return max(tiers, key=('docs', 'local', 'platform').index) if tiers else 'platform'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument('--null', action='store_true', help='read NUL-separated stdin')
    parser.add_argument('paths', nargs='*', help='changed paths; default: one per stdin line')
    args = parser.parse_args(argv)
    if args.paths and args.null:
        parser.error('--null accepts stdin only')
    if args.paths:
        paths = args.paths
    else:
        text = sys.stdin.read()
        delimiter = '\0' if args.null else '\n'
        paths = text.split(delimiter) if text else []
        if paths and paths[-1] == '':
            paths.pop()
    tier = classify(paths)
    if tier not in ('docs', 'local', 'platform'):
        parser.error('classifier returned an invalid tier')
    print(tier)


if __name__ == '__main__':
    main()
