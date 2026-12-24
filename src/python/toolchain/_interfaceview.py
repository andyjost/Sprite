"""Private library interfaces for front-end and translator commands."""
from contextlib import contextmanager
from pathlib import Path
import atexit
import hashlib
import shutil
import os
import tempfile
from .. import config


_views = {}
_products = {}


def _remove_view(owner, directory):
  # A fork child must not remove a view still in use by its parent.
  if os.getpid() == owner:
    shutil.rmtree(directory, ignore_errors=True)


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
  if not _views:
    _products.clear()
  outdir = Path(outdir)
  products = []
  from ._findcurry import _translation_interp, loaded_source, loaded_generation
  interp = _translation_interp.get()
  names = set() if loaded_only else set(config.syslibs())
  if interp is not None:
    names.update(interp.modules.copy())
  for name in sorted(names):
    parts = name.split('.')
    generation = loaded_generation(name)
    if sources:
      # Legacy FlatCurry.Files searches all source roots before looking for
      # interfaces. A private source anchors its lookup at these interfaces
      # instead of the external translator's own installed library.
      sourcefile = (generation.source if generation is not None else
                    loaded_source(name) or config.installed_path('curry', 'lib',
                        os.path.join(*parts) + '.curry'))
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
      source = Path(config.installed_path('curry', 'lib')).joinpath(*parts[:-1],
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
  cached = _views.get(key)
  if cached and cached[0] == stamp and Path(cached[1]).is_dir():
    yield cached[1]
    return
  # Translation can hold a product lock: allocating this file-only view
  # must not enter the native metadata gate.
  work = Path(tempfile.mkdtemp(prefix='sprite-interfaces-'))
  atexit.register(_remove_view, os.getpid(), work)
  library = work.joinpath('interfaces', *(['parent'] * outdir.parts.count('..')))
  library.mkdir(parents=True)
  for name, suffix, product, time, digest in products:
    parts = name.split('.')
    target = library.joinpath(*parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    target = Path(str(target) + suffix)
    # A larger view needs new directory entries, not another copy of every
    # unchanged interface. Publish only complete files; concurrent builders
    # can safely publish different files for the same immutable product.
    product_key = (os.getpid(), name, suffix, time, digest)
    previous = _products.get(product_key)
    if previous is not None and previous.is_file():
      os.link(previous, target)
    else:
      if isinstance(product, bytes):
        target.write_bytes(product)
      else:
        shutil.copy2(product, target)
      if suffix == '.curry':
        os.utime(target, (0, 0))
      _products[product_key] = target
    if suffix == '.curry':
      continue
    nested = library.joinpath(*(outdir.parts[1:] if outdir.anchor else outdir.parts), *parts)
    nested = Path(str(nested) + suffix)
    if nested != target:
      nested.parent.mkdir(parents=True, exist_ok=True)
      os.link(target, nested)
  _views[key] = stamp, str(library)
  yield str(library)
