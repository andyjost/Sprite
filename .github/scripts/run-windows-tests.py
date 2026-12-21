#!/usr/bin/env python3
"""Split the runner's Windows selection just as run-tests.sh splits Linux.

Selection comes from the runner, not a second list. Sorted index slicing is
stable across jobs. The runner owns scheduling, including EXCLUSIVE files.
--list prints only filenames and needs no Windows installation.
"""

import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests' / 'lib'))
from testrunner import cli
from testrunner.manifest import Manifest


# Existing compiler probes also follow file ownership. Files outside the unit
# tier belong to shard 1; different modes may exercise a file again there.
PROBES = {
    'aot': (
        'unit_windows_aot',
        'unit_cxx_tiered.TestSwap.test_edited_module_swaps_to_its_new_code',
        'unit_make.TestMake.test_sprite_make_so',
        'unit_cxx_interp.TestFirstUse.test_compiled_on_first_use',
        'unit_cxx_interp.TestFirstUse.test_pending_import_compiles_first',
        'unit_loadsave.TestRoundTrip.test_round_trip',
        'unit_loadsave.TestRoundTrip.test_cold_cache_hot_cxx',
        'unit_loadsave.TestRoundTrip.test_all_refuses_the_swap_with_a_reason',
        'unit_loadsave.TestSavedProgram',
        'unit_loadsave.TestPublicObjects.test_saved_constrained_program_prints_the_defaulted_goal',
        'unit_loadsave.TestPublicObjects.test_nonstandard_suffix_maps_the_requested_file',
    ),
    'discovery': ('unit_windows_aot', 'unit_make.TestMake.test_sprite_make_so'),
}


def probe_targets(kind, k, n, selected):
    owners = {name: index % n + 1 for index, name in enumerate(selected)}
    return [target for target in PROBES[kind]
            if owners.get(target.split('.')[0] + '.py', 1) == k]


def selected_files():
    selected, _ = cli.select(cli.parse_args(['--windows-unit']), ['cxx'],
                             Manifest.load(missing_ok=False), pakcs_available=False)
    return sorted(item.filename for item in selected)


def shard_spec(text):
    try:
        k, n = map(int, text.split('/'))
        if not 1 <= k <= n:
            raise ValueError
        return k, n
    except ValueError:
        raise argparse.ArgumentTypeError('expected k/n with 1 <= k <= n') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shard', type=shard_spec, default=(1, 1))
    parser.add_argument('--list', action='store_true')
    parser.add_argument('--probes', choices=PROBES)
    args = parser.parse_args()
    k, n = args.shard
    selected = selected_files()
    if args.probes:
        targets = probe_targets(args.probes, k, n, selected)
        if args.list:
            print('\n'.join(targets))
            return 0
        return subprocess.call([sys.executable, '-m', 'unittest', '-v', *targets],
                               cwd=ROOT / 'tests') if targets else 0
    files = selected[k - 1::n]
    if not files:
        parser.error('empty shard')
    if args.list:
        print('\n'.join(files))
        return 0
    return subprocess.call([
        sys.executable, str(ROOT / 'tests' / 'run_tests.py'),
        '-j', '2', '--timeout', '600', *files,
    ])


if __name__ == '__main__':
    sys.exit(main())
