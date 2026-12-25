"""Private library interfaces for front-end and translator commands."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import shutil
import os
import tempfile
import weakref
from .. import config
from ..utility.locking import Lock


_views = {}
_views_lock = Lock()
_MAX_VIEWS = 2


def _remove_view(owner, directory):
  # A fork child must not remove a view still in use by its parent.
  if os.getpid() == owner:
    shutil.rmtree(directory, ignore_errors=True)


class _View:
  def __init__(self, directory):
    # Cache entries and active context managers both pin this owner. Eviction
    # cannot remove a directory while another translation still reads it.
    self.cleanup = weakref.finalize(self, _remove_view, os.getpid(), directory)


def interface_view(outdir, sources=False):
  return _view(outdir, loaded_only=False, sources=sources)


@contextmanager
def loaded_interface_view(outdir, search, sources=False):
  from ._findcurry import _translation_interp, loaded_generation
  interp = _translation_interp.get()
  if not any(loaded_generation(name) is not None
             for name in getattr(interp, 'modules', {}).copy()):
    yield None
    return
  with _view(outdir, loaded_only=True, sources=sources) as library:
    yield library


@contextmanager
def _view(outdir, loaded_only, sources=False):
  outdir = Path(outdir)
  products = []
  from ._findcurry import _translation_interp, loaded_source, loaded_generation
  interp = _translation_interp.get()
  names = set() if loaded_only else set(config.syslibs()) | {'Data.Map', 'Data.Set'}
  if interp is not None:
    names.update(interp.modules.copy())
  for name in sorted(names):
    parts = name.split('.')
    generation = loaded_generation(name)
    installed = (config.installed_path('curry', 'containers', 'src')
                 if name in ('Data.Map', 'Data.Set') else config.installed_path('curry', 'lib'))
    if sources:
      # Legacy FlatCurry.Files searches all source roots before looking for
      # interfaces. A private source anchors its lookup at these interfaces
      # instead of the external translator's own installed library.
      sourcefile = (generation.source if generation is not None else
                    loaded_source(name) or os.path.join(installed, *parts) + '.curry')
      if sourcefile and Path(sourcefile).is_file():
        data = Path(sourcefile).read_bytes()
        if generation is not None and generation.source_info is not None and \
            hashlib.sha256(data).hexdigest() != generation.source_info.digest:
          raise ValueError('the source of module %s changed since it was loaded; reset the interpreter and import again' % name)
        products.append((name, '.curry', data, 0, hashlib.sha256(data).digest()))
    if generation is not None:
      for suffix in ('.fint', '.icurry'):
        data = generation.texts.get(suffix)
        if data is not None:
          products.append((name, suffix, data, 0, hashlib.sha256(data).digest()))
      continue
    loaded = loaded_source(name)
    if loaded is not None:
      from ._filenames import icurryfilename
      source = Path(icurryfilename(loaded)).with_suffix('')
    else:
      source = Path(installed).joinpath(*parts[:-1],
          '.curry', config.intermediate_subdir(), parts[-1])
    for suffix in ('.fint', '.icurry'):
      product = source.with_suffix(source.suffix + suffix)
      if product.is_file():
        stat = product.stat()
        products.append((name, suffix, product, stat.st_mtime_ns,
                         hashlib.sha256(product.read_bytes()).digest()))
  key = (tuple((name, suffix, digest) for name, suffix, _, _, digest in products), os.getpid(), config.installed_path('curry', 'lib'),
         config.frontend_subdir(), config.intermediate_subdir(), str(outdir))
  stamp = [(name, suffix, time, digest)
           for name, suffix, _, time, digest in products]
  with _views_lock:
    cached = _views.get(key)
  if cached and cached[0] == stamp and Path(cached[1]).is_dir():
    yield cached[1]
    return
  # Translation can hold a product lock: allocating this file-only view
  # must not enter the native metadata gate.
  work = Path(tempfile.mkdtemp(prefix='sprite-interfaces-'))
  owner = _View(work)
  library = work.joinpath('interfaces', *(['parent'] * outdir.parts.count('..')))
  library.mkdir(parents=True)
  for name, suffix, product, _, _ in products:
    parts = name.split('.')
    target = library.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(product, bytes):
      Path(str(target) + suffix).write_bytes(product)
    else:
      shutil.copy2(product, str(target) + suffix)
    if suffix == '.curry':
      os.utime(str(target) + suffix, (0, 0))
      continue
    nested = library.joinpath(*(outdir.parts[1:] if outdir.anchor else outdir.parts), *parts)
    if nested != target:
      nested.parent.mkdir(parents=True, exist_ok=True)
      if isinstance(product, bytes):
        Path(str(nested) + suffix).write_bytes(product)
      else:
        shutil.copy2(product, str(nested) + suffix)
  with _views_lock:
    _views[key] = stamp, str(library), owner
    # Keep two reusable views (installed and loaded), not one complete copy
    # for every prefix of a growing session. Active evicted views stay pinned.
    while len(_views) > _MAX_VIEWS:
      del _views[next(iter(_views))]
  yield str(library)
