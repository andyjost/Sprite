"""Private library interfaces for front-end and translator commands."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import shutil
import os
import stat
import sys
import tempfile
import weakref
from .. import config
from ..utility.locking import Lock


_views = {}
_slots = {}
_lock = Lock()


def _remove_view(owner, directory):
  # A fork child must not remove a view still in use by its parent.
  if os.getpid() == owner:
    def retry(function, path, unused):
      try:
        os.chmod(path, stat.S_IRWXU)
        function(path)
      except (OSError, TypeError):
        pass # Cleanup remains best effort, as before.
    if sys.version_info >= (3, 12):
      shutil.rmtree(directory, onexc=retry)
    else:
      shutil.rmtree(directory, onerror=retry)


def _unlink(path):
  try:
    path.unlink(missing_ok=True)
  except PermissionError:
    # copy2 preserves read-only source modes. Windows requires clearing
    # the private copy's read-only bit before replacing or retiring it.
    path.chmod(path.stat().st_mode | stat.S_IWUSR)
    path.unlink(missing_ok=True)


class _Writers:
  """A max heap with indexed deletion, bounded by the live alias writers."""
  def __init__(self):
    self.rows = []
    self.positions = {}
    self.identity = None

  def add(self, row):
    if row not in self.positions:
      self.positions[row] = len(self.rows)
      self.rows.append(row)
      self._sift(len(self.rows) - 1)

  def discard(self, row):
    index = self.positions.pop(row, None)
    if index is not None:
      last = self.rows.pop()
      if index < len(self.rows):
        self.rows[index] = last
        self.positions[last] = index
        self._sift(index)

  def _sift(self, index):
    rows = self.rows
    while index:
      parent = (index - 1) // 2
      if rows[parent] >= rows[index]:
        break
      self._swap(parent, index)
      index = parent
    while 2 * index + 1 < len(rows):
      child = 2 * index + 1
      if child + 1 < len(rows) and rows[child + 1] > rows[child]:
        child += 1
      if rows[index] >= rows[child]:
        break
      self._swap(index, child)
      index = child

  def _swap(self, left, right):
    rows = self.rows
    rows[left], rows[right] = rows[right], rows[left]
    self.positions[rows[left]] = left
    self.positions[rows[right]] = right


class _View:
  def __init__(self, outdir, layout):
    work = Path(tempfile.mkdtemp(prefix='sprite-interfaces-'))
    self.cleanup = weakref.finalize(self, _remove_view, os.getpid(), work)
    self.root = work / 'interfaces-0'
    self.serial = 0
    self.library = self.root.joinpath(*(['parent'] * outdir.parts.count('..')))
    self.library.mkdir(parents=True)
    self.layout = layout
    self.products = {}
    self.locations = {}
    self.writers = {}
    self.users = 0

  def relocate(self, outdir):
    # Retire the old spelling without recopying its contents. A timestamp
    # or content change still gives callers a different view path.
    self.serial += 1
    root = self.root.with_name('interfaces-%d' % self.serial)
    self.root.rename(root)
    self.root = root
    self.library = root.joinpath(*(['parent'] * outdir.parts.count('..')))

  def forget(self, row):
    locations = self.locations.pop(row, {})
    for writers in locations.values():
      writers.discard(row)
    return locations

  def conflicts(self, paths, keep_live=False):
    # Preserve the old sorted-write precedence when different spellings
    # identify one file. stat uses the same identity as samefile, without
    # enumerating distinct files that happen to have case-folded names.
    groups = {}
    for path in paths:
      relative, key = _path_key(path, self.root)
      try:
        info = path.stat()
      except FileNotFoundError:
        continue
      group = self.writers.get((key, info.st_dev, info.st_ino))
      if group is not None:
        groups[relative] = group
    # Detach identities only for files about to be unlinked. During
    # removal, keep files with surviving writers indexed until the sorted
    # rewrite, so a new alias joins their group instead of splitting it.
    for group in groups.values():
      if not keep_live or not group.rows:
        self.writers.pop(group.identity, None)
        group.identity = None
    return groups, {group.rows[0] for group in groups.values() if group.rows}

  def record(self, row, paths, groups):
    locations = self.locations[row] = {}
    for path in paths:
      relative, key = _path_key(path, self.root)
      info = path.stat()
      identity = key, info.st_dev, info.st_ino
      group = self.writers.get(identity) or groups.get(relative) or _Writers()
      if group.identity is not None:
        self.writers.pop(group.identity, None)
      group.identity = identity
      self.writers[identity] = group
      group.add(row)
      locations[relative] = group


def _view_path(path, root):
  # Strip the private root so keys survive relocation. Normalize the '..'
  # components of an output directory against the view's padding.
  # Check just the one possible ancestor: relative_to can copy every prefix.
  parts = path.parts
  depth = len(parts) - len(root.parts)
  if depth == 0 and path == root:
    return os.curdir
  if 0 < depth <= len(path.parents) and path.parents[depth - 1] == root:
    # Join once, keeping even a drive-like first component relative.
    path = type(path)('./' + '/'.join(parts[-depth:]))
  # A path on another drive keeps its absolute spelling.
  return os.path.normpath(path)


def _path_key(path, root):
  relative = _view_path(path, root)
  # Filesystem identity distinguishes files with the same folded spelling.
  return relative, relative.casefold()


def _retire(key):
  # Called under the file-only lock. Four slots retain the most recent
  # library/loaded and interface/source views; other views need a reader.
  entry = _views.get(key)
  if entry is not None and not entry[2].users and key not in _slots.values():
    del _views[key]


def _paths(library, outdir, name, suffix):
  parts = name.split('.')
  target = Path(str(library.joinpath(*parts)) + suffix)
  yield target
  if suffix != '.curry':
    nested = library.joinpath(*(outdir.parts[1:] if outdir.anchor else outdir.parts), *parts)
    nested = Path(str(nested) + suffix)
    if nested != target:
      yield nested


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
  stamp = [(name, suffix, time, digest)
           for name, suffix, _, time, digest in products]
  layout = (os.getpid(), config.installed_path('curry', 'lib'),
            config.frontend_subdir(), config.intermediate_subdir(), str(outdir))
  key = layout, tuple(stamp)
  slot = loaded_only, sources
  # Translation can hold a product lock. This mutex protects only private
  # files and never enters the native metadata gate or spans a translation.
  with _lock:
    previous = _slots.get(slot)
    cached = _views.get(key)
    if cached is not None and Path(cached[1]).is_dir():
      state = cached[2]
    else:
      idle = _views.get(previous)
      if idle is not None and not idle[2].users and \
          idle[2].layout == layout and idle[2].library.is_dir():
        state = idle[2]
        # Remove the old key before editing. A failed update is not cached.
        del _views[previous]
        state.relocate(outdir)
      else:
        state = _View(outdir, layout)
      current = {(name, suffix): (time, digest) for name, suffix, time, digest in stamp}
      dirty = set()
      removed = state.products.keys() - current.keys()
      # Remove every departed writer before querying any maximum. Heap
      # lookup then needs no scan past writers absent from this snapshot.
      for row in removed:
        state.forget(row)
      for name, suffix in removed:
        paths = list(_paths(state.library, outdir, name, suffix))
        groups, conflicts = state.conflicts(paths, keep_live=True)
        dirty.update(conflicts)
        for target in paths:
          group = groups.get(_view_path(target, state.root))
          if group is not None and group.rows:
            continue # The sorted rewrite will replace this surviving file.
          _unlink(target)
          parent = target.parent
          while parent != state.library:
            try:
              parent.rmdir()
            except OSError:
              break # A directory still used by another product.
            parent = parent.parent
      for name, suffix, product, time, digest in products:
        row = name, suffix
        if state.products.get(row) == (time, digest) and row not in dirty:
          continue
        paths = list(_paths(state.library, outdir, name, suffix))
        groups, conflicts = state.conflicts(paths)
        dirty.update(conflicts)
        previous_groups = state.forget(row)
        previous_groups.update(groups)
        target = paths[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        _unlink(target)
        if isinstance(product, bytes):
          target.write_bytes(product)
        else:
          shutil.copy2(product, str(target))
        if suffix == '.curry':
          os.utime(target, (0, 0))
        for nested in paths[1:]:
          nested.parent.mkdir(parents=True, exist_ok=True)
          _unlink(nested)
          shutil.copy2(target, str(nested))
        state.record(row, paths, previous_groups)
      state.products = current
      _views[key] = stamp, str(state.library), state
    _slots[slot] = key
    state.users += 1
    _retire(previous)
  try:
    yield str(state.library)
  finally:
    with _lock:
      state.users -= 1
      _retire(key)
