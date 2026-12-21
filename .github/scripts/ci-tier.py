#!/usr/bin/env python3
"""Classify repository-relative changed paths for landing checks.

The old docs route is preserved exactly: a nonempty list entirely matching
``docs/*``, ``*.md`` or ``*.rst`` is docs (including AGENTS.md). These shell
patterns match slashes too. Unknown paths and an empty list require platform.
The inherited docs rule takes precedence even inside src/. All other src/
paths require platform; unrecognized text files do too. Mixed changes take
platform over local over docs. Feed both names of a rename
with ``git diff --no-renames --name-only -z BASE...HEAD | ... --null``.
"""

import argparse
from fnmatch import fnmatchcase
import sys


# First match wins. Keep the docs rule first, including inside build directories.
RULES = (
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
    ('curry/lib/*.curry', 'local', 'Curry source without changed pinned products'),
    ('tests/unit_*.py', 'local', 'Unit test code'),
    ('tests/func_*.py', 'local', 'Functional test code'),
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
