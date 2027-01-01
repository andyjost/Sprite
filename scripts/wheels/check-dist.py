#!/usr/bin/env python3
"""Gate publication on the complete interpreter/architecture matrix and sdist."""
import argparse
from email.parser import BytesParser
import os
import re
from pathlib import Path
import tarfile
import zipfile


PYTHONS = [('cp311', 'cp311'), ('cp312', 'cp312'), ('cp313', 'cp313'),
           ('cp314', 'cp314'), ('cp314', 'cp314t'), ('cp315', 'cp315')]
# The platform tag of each target and the report beside its wheels:
# auditwheel show on Linux, the load commands on macOS (repair.py).
PLATFORMS = [('manylinux_2_28_x86_64', '.auditwheel.txt'),
             ('manylinux_2_28_aarch64', '.auditwheel.txt'),
             ('macosx_14_0_arm64', '.otool.txt'),
             ('macosx_14_0_x86_64', '.otool.txt'),
             ('win_amd64', '.dumpbin.txt')]
SDIST_FILES = ['pyproject.toml', 'VERSION', 'README.pypi.md', 'LICENSE',
               'CMakeLists.txt', 'scripts/build-package.py',
               'src/curryrt/curryrt.hpp', 'src/python/__init__.pyi',
               'scripts/library_pins.py', 'curry/lib/Prelude.curry',
               *['curry/lib/.curry/sprite-pakcs-3.10.0/Prelude' + suffix
                 for suffix in ('.icy', '.fint', '.icurry', '.icy.imports', '.icy.source')],
               'extern/pybind11/include/pybind11/pybind11.h',
               'extern/pybind11/tools/pybind11Common.cmake',
               'extern/pybind11/CMakeLists.txt', 'extern/pybind11/LICENSE',
               'extern/xxhash/xxhash.h', 'extern/xxhash/LICENSE',
               *['curry/lib/Data/' + module + '.curry'
                 for module in ('Hash', 'FloatBits')],
               *['curry/lib/Data/.curry/sprite-pakcs-3.10.0/' + module + suffix
                 for module in ('Hash', 'FloatBits')
                 for suffix in ('.icy', '.fint', '.icurry', '.icy.imports',
                                '.icy.source', '.fcy', '.acy')]]


CONTAINERS = 'curry/containers/'
CONTAINER_SUFFIXES = ('.icy', '.fint', '.icurry', '.icy.imports', '.icy.source', '.fcy', '.acy')
SDIST_FILES += [CONTAINERS + name for name in ('LICENSE', 'NOTICE', 'README.md', 'package.json')]
SDIST_FILES += [CONTAINERS + 'src/Data/' + name + '.curry' for name in ('Map', 'Set')]
SDIST_FILES += [CONTAINERS + 'src/Data/.curry/sprite-pakcs-3.10.0/' + name + suffix
                for name in ('Map', 'Set') for suffix in CONTAINER_SUFFIXES]


def containers_wheel_files(platform_tag, version):
  root = 'curry/_sprite/' + CONTAINERS
  version = re.match(r'\d+\.\d+\.\d+', version).group()
  native = '.dll' if platform_tag == 'win_amd64' else '.so'
  files = [root + name for name in ('LICENSE', 'NOTICE', 'README.md', 'package.json')]
  for name in ('Map', 'Set'):
    files.append(root + 'src/Data/' + name + '.curry')
    files.extend(root + 'src/Data/.curry/sprite-pakcs-3.10.0/' + name + suffix
                 for suffix in ('.icy', '.fint', '.icurry', '.icy.imports',
                                '.icy.source', '.img', native, native + '.abi'))
    files.extend(root + 'src/.curry/sprite-' + version + '/Data/' + name + suffix
                 for suffix in ('.fcy', '.fint', '.acy', '.source'))
  return files


def check(directory, version, tag=''):
  directory = Path(directory)
  expected = {(py, abi, tag) for py, abi in PYTHONS for tag, _ in PLATFORMS}
  found = set()
  wheels = sorted(directory.glob('*.whl'))
  assert len(wheels) == 30, f'Expected thirty wheels, got {len(wheels)}'
  for wheel in wheels:
    name, actual_version, py, abi, platform = wheel.stem.split('-')
    assert (name, actual_version) == ('curry', version), wheel
    tags = platform.split('.')
    matches = [(t, suffix) for t, suffix in PLATFORMS if t in tags]
    assert len(matches) == 1, wheel
    platform_tag, suffix = matches[0]
    report = wheel.with_suffix(suffix)
    kind = 'auditwheel show' if suffix == '.auditwheel.txt' else 'load commands'
    assert report.is_file(), f'Missing {kind} report for {wheel.name}'
    entry = (py, abi, platform_tag)
    assert entry in expected and entry not in found, entry
    found.add(entry)
    with zipfile.ZipFile(wheel) as archive:
      metadata = BytesParser().parsebytes(archive.read(f'curry-{version}.dist-info/METADATA'))
      assert metadata['Name'] == 'curry' and metadata['Version'] == version
      # The front end the package needs, and the extra jit (llvmlite).
      assert metadata.get_all('Requires-Dist') == [
          'curry-frontend>=3.1.0.post3', 'llvmlite>=0.50; extra == "jit"'
        ], metadata.get_all('Requires-Dist')
      assert metadata.get_all('Provides-Extra') == ['jit'], metadata.get_all('Provides-Extra')
      assert 'Development Status :: 3 - Alpha' in metadata.get_all('Classifier')
      assert metadata['License-Expression'] == 'BSD-3-Clause'
      # The bitcode of the JIT helpers: the LLVM backend needs it.
      names = set(archive.namelist())
      license_name = 'extern/xxhash/LICENSE'
      assert license_name in metadata.get_all('License-File', []), wheel.name
      assert f'curry-{version}.dist-info/licenses/{license_name}' in names, wheel.name
      assert 'curry/_sprite/licenses/xxhash-LICENSE' in names, wheel.name
      for module in ('Hash', 'FloatBits'):
        assert f'curry/_sprite/curry/lib/Data/{module}.curry' in names, wheel.name
        for suffix in ('.icy', '.fint', '.icurry', '.icy.imports', '.icy.source', '.img'):
          assert ('curry/_sprite/curry/lib/Data/.curry/sprite-pakcs-3.10.0/'
                  + module + suffix) in names, wheel.name
      for required in containers_wheel_files(platform_tag, version):
        assert required in names, f'{wheel.name} is missing bundled containers product {required}'
      assert 'curry/_sprite/lib/curryrt-helpers.bc' in names, \
          f'{wheel.name} has no bitcode of the JIT helpers'
      assert archive.read('curry/_sprite/sysconfig/jit_bitcode').strip() == b'lib/curryrt-helpers.bc', \
          f'{wheel.name} does not record the bitcode of the JIT helpers'
  assert found == expected, expected - found
  sdists = list(directory.glob('*.tar.gz'))
  assert len(sdists) == 1 and sdists[0].name == f'curry-{version}.tar.gz', sdists
  with tarfile.open(sdists[0]) as archive:
    names = set(archive.getnames())
    for name in SDIST_FILES:
      assert f'curry-{version}/' + name in names, name
  if tag:
    assert tag == 'v' + version, (tag, version)
  print(f'Validated thirty wheels, manylinux_2_28, macOS and Windows, each with the bitcode '
        f'of the JIT helpers, and the sdist for {version}.')


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('directory', type=Path)
  args = parser.parse_args()
  check(args.directory, Path('VERSION').read_text().strip(), os.environ.get('RELEASE_TAG', ''))
