#!/usr/bin/env python3
"""Prepare the staged package and compile its Curry library with its own tools.

CMake builds the native files first. This step owns the source inventories,
interfaces and pinned products; it never writes products into the checkout.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import time


def jit_cache_fill(modules):
  '''The optional stage fill, also usable with a small library in tests.'''
  if os.environ.get('SPRITE_STAGE_JIT_CACHE') == '0':
    return "print('library JIT cache fill skipped: SPRITE_STAGE_JIT_CACHE=0', flush=True)\n"
  return (
      "import curry\n"
      "from curry.backends.cxx import llvmjit\n"
      "from curry.toolchain._destination import stage_library\n"
      "if not llvmjit.available():\n"
      "  print('library JIT cache not filled: ' + str(llvmjit._reason), flush=True)\n"
      "else:\n"
      "  print('filling library JIT cache', flush=True)\n"
      "  try:\n"
      "    with stage_library(): curry.reset(interpret='all', jit='eager', jit_backend='llvm')\n"
      "  except Exception as exc: print('library JIT cache setup: %s' % exc, flush=True)\n"
      "  for name in " + repr(modules) + ":\n"
      "    try:\n"
      "      with stage_library(): curry.import_(name)\n"
      "    except Exception as exc:\n"
      "      print('library JIT cache: %s: %s' % (name, exc), flush=True)\n"
    )


def copy(source, target):
  target.parent.mkdir(parents=True, exist_ok=True)
  if target.is_file() and source.read_bytes() == target.read_bytes():
    return
  if target.is_symlink():
    target.unlink()
  shutil.copy2(source, target)


def link(source, target):
  target.parent.mkdir(parents=True, exist_ok=True)
  if target.is_symlink() or target.exists():
    target.unlink()
  try:
    target.symlink_to(source)
  except OSError:
    # Windows grants symbolic links to administrators and to developer mode
    # alone; the stage copies a file it cannot link and skips the rest.
    if sys.platform != 'win32':
      raise
    if Path(source).is_file():
      shutil.copy2(source, target)
    else:
      print('cannot link %s -> %s; skipped' % (target, source), flush=True)


def compiler_tool(prefix, compiler, launcher=''):
  """
  tools/cxx, the compiler of generated code: a link to the compiler, or a
  wrapper script where a link named cxx cannot run it.  ccache resolves the
  compiler by the name it is invoked as, and the compiler shims of macOS
  (/usr/bin/c++) dispatch on their invoked name through xcode-select, which
  knows no tool called cxx.
  """
  path = prefix / 'tools/cxx'
  if compiler and sys.platform == 'win32':
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
      path.unlink()
    path.write_text(compiler, encoding='utf-8')
    return
  if compiler:
    link(compiler, path)
  elif path.exists() or path.is_symlink():
    path.unlink()
  by_name = Path(compiler).resolve().name == 'ccache' if compiler else False
  if compiler and (launcher or by_name or sys.platform == 'darwin'):
    import shlex
    path.unlink()
    command = ([launcher] if launcher else []) + [compiler]
    path.write_text('#!/bin/sh\nexec %s "$@"\n' % shlex.join(command))
    path.chmod(0o755)


def build_environment(prefix):
  env = os.environ.copy()
  for key in list(env):
    if key.startswith('SPRITE_') and key not in ('SPRITE_PRODUCT_CACHE',):
      env.pop(key)
  for key in ['CURRYPATH', 'CFLAGS', 'CXXFLAGS']:
    env.pop(key, None)
  # The package of the stage first, then the path of the caller: in the
  # isolated build of pip (the sdist) it names the site of the build
  # environment, where an explicitly selected front-end console script
  # finds its module. The front end can run twice in a stage,
  # once from here over the library and once from the staged sprite-make,
  # so the one environment of the stage carries the path.
  pythonpath = os.pathsep.join(
      p for p in [str(Path(prefix) / 'python'), os.environ.get('PYTHONPATH', '')]
        if p)
  env.update(SPRITE_HOME=str(prefix), PYTHONPATH=pythonpath,
             SPRITE_FRONTEND_WARNINGS='0')
  return env


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  for name in ['source', 'prefix', 'frontend', 'pakcs', 'icurry', 'cxx', 'ccache']:
    parser.add_argument('--' + name, default='')
  parser.add_argument('--wheel', action='store_true')
  parser.add_argument('--jobs', default='auto')
  parser.add_argument('--rebuild-icy', default='OFF')
  args = parser.parse_args()
  args.jobs = os.environ.get('SPRITE_BUILD_JOBS', args.jobs)
  source, prefix = Path(args.source).resolve(), Path(args.prefix).resolve()
  package = prefix / 'python/curry'
  for path in package.rglob('*.py'):
    if not (source / 'src/python' / path.relative_to(package)).is_file():
      path.unlink()
      shutil.rmtree(path.parent / '__pycache__', ignore_errors=True)
  for path in sorted(package.rglob('*'), reverse=True):
    if path.is_dir() and not any(path.iterdir()):
      path.rmdir()
  for path in (prefix / 'curry').rglob('*.py'):
    path.unlink()
  for path in (source / 'src/python').rglob('*'):
    if path.suffix not in ('.py', '.pyi', '.typed'):
      continue
    copy(path, prefix / 'python/curry' / path.relative_to(source / 'src/python'))
  for path in (source / 'src/curryrt').rglob('*'):
    if path.suffix in ('.hpp', '.hxx', '.def'):
      copy(path, prefix / 'include/curryrt' / path.relative_to(source / 'src/curryrt'))
  for name, value in [('python', sys.executable),
                      ('curry-frontend', args.frontend), ('pakcs', args.pakcs),
                      ('icurry', args.icurry)]:
    target = prefix / 'tools' / name
    if value:
      link(value, target)
    elif target.is_symlink() or target.exists():
      target.unlink()
  compiler_tool(prefix, args.cxx, args.ccache)
  for path in (source / 'src/export/bin').glob('*.script'):
    private = path.stem in ('curry', 'cleancurry', 'sprite-frontend', 'cypm')
    target = prefix / ('curry/bin' if private else 'bin') / path.stem
    copy(path, target)
    target.chmod(0o755)
  for name in ['python', 'pakcs', 'coverage']:
    link('sprite-invoke', prefix / 'bin' / name)
  modules = (prefix / 'sysconfig/currylib_module_names').read_text().split()
  unsupported = (prefix / 'sysconfig/currylib_unsupported_modules').read_text().split()
  for name in ('LICENSE', 'README.md', 'package.json', 'NOTICE'):
    copy(source / 'curry/containers' / name, prefix / 'curry/containers' / name)
  build_library(args, source / 'curry/lib', prefix, 'curry/lib', modules,
                unsupported, ('LICENSE', 'NOTICE'))
  build_library(args, source / 'curry/containers/src', prefix,
                'curry/containers/src', ['Data.Map', 'Data.Set'], [], ())


def build_library(args, source_root, prefix, directory, modules, unsupported, notices):
  import library_pins
  object_suffix = '.dll' if sys.platform == 'win32' else '.so'
  lib = prefix / directory
  sources = sorted(p for p in source_root.rglob('*.curry') if '.curry' not in p.parts)
  for path in sources + [source_root / name for name in notices]:
    copy(path, lib / path.relative_to(source_root))
  env = build_environment(prefix)
  def run(*command, cwd=lib):
    print(' '.join(map(str, command)), flush=True)
    subprocess.run(list(map(str, command)), cwd=cwd, env=env, check=True)
  def setting(name):
    return (prefix / 'sysconfig' / name).read_text().strip()
  frontend_subdir = setting('frontend_subdir')
  intermediate_subdir = setting('intermediate_subdir')
  frontend_flags = shlex.split(setting('frontend_flags'))
  rebuild = args.rebuild_icy.upper() in ('1', 'ON', 'TRUE')
  use_pinned = setting('frontend_version') == '3.1.0' and not rebuild
  import_path = os.pathsep.join(('.', str(prefix / 'curry/lib')))
  flat = lib / '.curry' / frontend_subdir
  suffixes = ['.fcy', '.fint', '.icurry']
  needs_interfaces = any(
      not (flat / path.relative_to(source_root).with_suffix(s)).exists()
      or (flat / path.relative_to(source_root).with_suffix(s)).stat().st_mtime
          < path.stat().st_mtime
      for path in sources for s in suffixes)
  if needs_interfaces and args.frontend:
    run(args.frontend, '--flat', '-o', flat, '--no-verb', '--no-warn',
        '--no-overlap-warn', *frontend_flags, '-i', import_path, *modules)
  analysis = lib / '.curry' / setting('analysis_subdir')
  if args.frontend:
    # Keep stock reader products separate from the FlatCurry that Sprite
    # rewrites. The front end writes hierarchical modules below this root.
    run(args.frontend, '--flat', '--acy', '-o', analysis, '--no-verb',
        '--no-warn', '--no-overlap-warn', *frontend_flags, '-i', import_path, *modules)
  else:
    for path in sources:
      if library_pins.problem(path):
        raise RuntimeError('%s: %s' % (path.name, library_pins.problem(path)))
      rel = path.relative_to(source_root)
      for suffix in ('.fcy', '.fint', '.acy'):
        copy(library_pins.product(path).with_suffix(suffix),
             analysis / rel.with_suffix(suffix))
  for path in sources:
    rel = path.relative_to(source_root)
    # Stock analyses have independent provenance from runtime recompilations.
    (analysis / rel.with_suffix('.source')).write_text(
        hashlib.sha256((lib / rel).read_bytes()).hexdigest() + '\n', encoding='ascii')
  for path in sources:
    rel = path.relative_to(source_root)
    dest = lib / rel.parent / '.curry' / intermediate_subdir / rel.stem
    pinned = library_pins.product(path)
    valid_pin = use_pinned and library_pins.problem(path) is None
    if not args.frontend and not valid_pin:
      raise RuntimeError('%s: %s' % (rel, library_pins.problem(path)))
    for suffix in ['.fint', '.icurry']:
      interface = flat / rel.with_suffix(suffix) if args.frontend else pinned.with_suffix(suffix)
      copy(interface, dest.with_suffix(suffix))
      if not args.frontend:
        copy(interface, flat / rel.with_suffix(suffix))
    if valid_pin:
      icy = dest.with_suffix('.icy')
      marker = Path(str(icy) + '.pinned')
      bundle = hashlib.sha256()
      for suffix in library_pins.SUFFIXES:
        bundle.update(suffix.encode('ascii') + b'\0')
        bundle.update(pinned.with_suffix(suffix).read_bytes())
        bundle.update(b'\0')
      digest = bundle.hexdigest()
      if not icy.exists() or not marker.exists() or marker.read_text() != digest:
        if icy.exists() and icy.read_bytes() != pinned.read_bytes():
          # Package extraction can preserve older times, and .source may
          # still match: invalidate derivatives of changed pinned bytes.
          # Keep the published object until its replacement is ready.
          for suffix in ('.img', '.cpp', object_suffix + '.abi'):
            dest.with_suffix(suffix).unlink(missing_ok=True)
        copy(pinned, icy)
        for suffix in ('.icy.source', '.icy.imports'):
          copy(pinned.with_suffix(suffix), dest.with_suffix(suffix))
        marker.write_text(digest)
        # The pin already carries the import record of these interfaces.
      elif not Path(str(icy) + '.imports').exists():
        copy(pinned.with_suffix('.icy.imports'), dest.with_suffix('.icy.imports'))
      # A copied pinned artifact is current even in a fresh checkout.
      if dest.with_suffix('.icy').stat().st_mtime < (lib / rel).stat().st_mtime:
        os.utime(dest.with_suffix('.icy'), None)
    elif rebuild:
      # A forced retranslation can change bytes without changing the source
      # digest. Remove derived products rather than trusting their stamps.
      for suffix in ('.icy', '.img', '.cpp', object_suffix + '.abi'):
        dest.with_suffix(suffix).unlink(missing_ok=True)
      run(sys.executable, '-m', 'curry.tools.make', '--stage-library', '--rewrite-flat', lib / rel,
          '-o', dest.with_suffix('.icy'))
  make = [sys.executable, '-m', 'curry.tools.make', '--stage-library']
  supported = [m for m in modules if m not in unsupported]
  run(*make, '--image', *supported)
  # An unsupported module gets no image, but its ICurry and interfaces are
  # installed all the same (the inspection and the oracle tests read them);
  # a pinned build has the .icy already, a build from the front end writes it here.
  unsupported_present = [m for m in modules if m in unsupported]
  if unsupported_present:
    run(*make, '--icy', *unsupported_present)
  if args.wheel:
    # A reused build directory may hold objects from an earlier local stage.
    for cached in lib.rglob('*.jit'):
      cached.unlink()
  elif sys.platform != 'win32':
    # Machine-specific objects belong to a local stage, never to a wheel.
    if os.environ.get('SPRITE_STAGE_JIT_CACHE') == '0':
      print('library JIT cache fill skipped: SPRITE_STAGE_JIT_CACHE=0', flush=True)
    else:
      run(sys.executable, '-c', jit_cache_fill(supported))
  # Wheel installers need not preserve file times or extraction order.
  # These existing provenance sidecars identify unchanged shipped sources.
  for path in sources:
    rel = path.relative_to(source_root)
    icy = lib / rel.parent / '.curry' / intermediate_subdir / (rel.stem + '.icy')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    Path(str(icy) + '.source').write_text(digest)
  supported = [m for m in modules if m not in unsupported]
  library_start = time.perf_counter()
  if args.cxx:
    run(*make, '--so', '--jobs', args.jobs, *supported)
  else:
    # An explicitly compiler-free stage keeps ICurry and images.
    print('no compiler of generated code: the library is not compiled', flush=True)
  # All compiler children have exited. Retired library generations and
  # obsolete per-load copies are build debris, never installation products.
  for pattern in ('*.old-*', '*.tiered'):
    for retired in lib.rglob(pattern):
      retired.unlink()
  if args.wheel:
    # pip has no post-install prefix rewrite. Keep the digest and express
    # its installation provenance relative to the stamp's own directory.
    for stamp in lib.rglob('*' + object_suffix + '.abi'):
      lines = stamp.read_text().splitlines()
      lines[1] = os.path.relpath(prefix, stamp.parent)
      stamp.write_text('\n'.join(lines) + '\n')
  library_seconds = time.perf_counter() - library_start
  (prefix / 'sysconfig' / ('cxx_library_build_seconds' if directory == 'curry/lib'
                         else 'cxx_containers_build_seconds')).write_text('%.3f\n' % library_seconds)
  print('%s build: %.3f seconds' % (directory, library_seconds), flush=True)
  expected = ['.img', '.cpp', object_suffix, object_suffix + '.abi'] if args.cxx else ['.img']
  for path in sources:
    rel = path.relative_to(source_root)
    if '.'.join(rel.with_suffix('').parts) not in unsupported:
      for suffix in expected:
        product = lib / rel.parent / '.curry' / intermediate_subdir / (rel.stem + suffix)
        if not product.is_file():
          raise RuntimeError('prebuild did not write %s for %s' % (suffix, rel))


if __name__ == '__main__':
  main()
