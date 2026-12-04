from ..icurry import readcurry, types as icurry_types, visit
from .. import config
from . import _filenames, _findcurry, _makecurry, _curry2icurry
from ..utility import formatDocstring
import hashlib, io, logging, os

__all__ = ['loadcurry', 'loadicurry']
logger = logging.getLogger(__name__)


class ImagePreparation:
  """An image receipt awaiting the importer's native publication transaction."""
  def __init__(self, source, path, header):
    self.filename = source
    self.path = path
    # Low-level readers use this path attribute; it carries no native owner.
    self._attached_image = path
    self.header = header
    self.session = header.session
    self.fullname = header['name']
    self.imports = tuple(header['imports'])
    self._image_inputs = header.inputs


def loadicurry(filename):
  """Read the translation record into the Python ICurry model."""
  filename = _filenames.icurryfilename(filename)
  source = _filenames.sourcefilename(filename)
  generation = _findcurry.generation_for_source(source)
  if generation is not None:
    _findcurry.verify_product(generation, filename)
  _findcurry.verify_loaded_product(filename)
  try:
    with open(filename, 'rb') as stream:
      data = stream.read()
    module = readcurry.load(io.StringIO(data.decode('utf-8')))
  except (AttributeError, TypeError) as exc:
    raise ValueError('invalid ICurry text: %s' % filename) from exc
  module.filename = source
  module._source_digest = hashlib.sha256(data).hexdigest()
  _implicit_imports(module)
  return module


def _implicit_imports(module):
  '''Complete runtime dependencies omitted by the ICurry import list.

  IOr uses Prelude.? even when overlapping source rules mention no Prelude
  name. An external without an implementation uses Prelude.prim_error.
  Resolve these dependencies before any consumer imports or emits the
  module; keep the translation text (including icurry compatibility) intact.
  '''
  if module.fullname == 'Prelude' or 'Prelude' in module.imports:
    return
  def require_prelude(node):
    if isinstance(node, (icurry_types.IOr, icurry_types.IExternal)):
      if 'Prelude' not in module.imports:
        module.imports += ('Prelude',)
  visit.visit(require_prelude, module)


@_curry2icurry.with_completion_checks
@_findcurry.with_resolution
@formatDocstring(config.python_package_name())
def loadcurry(plan, name, currypath=None, **kwds):
  """Prepare an image for the importer, or load a package/compiled module."""
  from ..backends.cxx import image
  search = currypath or plan.interp.path
  imagepath = _findcurry.import_path(plan.interp, _findcurry.imports_path(
      _findcurry.program_path(name, search, **kwds), **kwds))
  candidate = _findcurry.currentfile(plan, name, currypath, **kwds)
  effective = plan.interp.path if imagepath is None else imagepath
  if plan.interp.flags['interpret'] != 'off' and not os.path.isdir(candidate) \
      and not candidate.endswith(config.module_object_suffix()):
    icyfile = _filenames.icurryfilename(candidate)
    if os.path.isfile(icyfile) and not plan.is_stale(icyfile, imagepath):
      module = image.current(plan.interp, icyfile, imagepath)
      if module is not None:
        return module
      if not image.writable(icyfile):
        return image.load(plan.interp, icyfile, imagepath)
  session = plan.interp._session
  try:
    filename = _makecurry.makecurry(plan, name, currypath,
        **dict(kwds, image_importing=True))
    logger.debug('Found module %s at %s', name, filename)
    if os.path.isdir(filename):
      package = icurry_types.IPackage(name)
      package.filename = filename
      return package
    if filename.endswith(('.img', '.icy', '.cpp')):
      translation = (filename.original_icyfile
          if isinstance(filename, _filenames.ImageProduct)
          else _filenames.icurryfilename(filename))
      return image.load(plan.interp, translation, imagepath)
    return plan.interp._load(filename, from_plan=True)
  except Exception:
    # Reset can remove a compiled plan's dependencies after protected source
    # emission. Report that stale request, not a missing provenance/key. A
    # plan that successfully prepares again in the new session still succeeds.
    if session is not plan.interp._session:
      from ..exceptions import StaleError
      raise StaleError('the interpreter was reset during an import; import again')
    raise
