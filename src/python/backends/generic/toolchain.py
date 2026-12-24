from ...toolchain import _filenames, _findcurry, _loadcurry, _system, _productlock
from ... import cache, exceptions, icurry as icurry_types
from ...objects import CurryPackage
from ...utility import binding, filesys, curryname
from ...utility.locking import native_metadata
from ...objects.handle import getHandle
import copy, types

class ICurry2TargetSource(object):
  manages_product_lock = True
  def __init__(self, interp):
    self.interp = interp

  def __repr__(self):
    return self.NAME

  @_system.updateCheck
  def __call__(self, file_in, currypath, **ignored):
    from ...toolchain import _destination
    # Capture before imports: completed work cannot be relabeled after reset.
    session = native_metadata(lambda: self.interp._session)()
    file_in = _destination.canonical(file_in)
    icurry = _loadcurry.loadicurry(file_in)
    _findcurry.reject_library_shadow(icurry.fullname, icurry.filename, self.interp)
    # Dependencies are real imports. Only the bootstrap module stays in a
    # private registry; dropping its imports would lose source-relative scope.
    imports = _findcurry.imports_path(currypath, **ignored)
    self.interp._import_(icurry.imports,
        currypath=_findcurry.import_path(self.interp, imports))
    selected = _destination.select(file_in,
        _destination.images(self.interp, icurry.imports))
    if selected != file_in:
      file_in = selected
      icurry = _loadcurry.loadicurry(file_in)
    # Capture the emitter's dependency symbols before raw materialization.
    # Resolver captures each descriptor/symbol pair. The
    # protected phase checks these identities again before it can bind.
    from ..cxx import image
    def capture():
      # Expression modules can leave the registry under the state lock alone.
      # Snapshot before reading descriptors; unrelated modules are not inputs.
      modules = self.interp._module_scope(icurry)
      inputs = {}
      pending = list(icurry.imports)
      while pending:
        name = pending.pop()
        if name in inputs:
          continue
        module = modules.get(name)
        raw = (getHandle(module).icurry if module is not None
            and not isinstance(module, CurryPackage) else None)
        inputs[name] = raw
        if raw is not None:
          pending.extend(raw.imports)
      return inputs
    inputs = native_metadata(capture)()
    resolved = image.Resolver(self.interp, icurry).inputs
    inputs = {name: raw if resolved.get(name) is raw else None
        for name, raw in inputs.items()}
    publications = []
    file_in, file_out, text = self._bootstrap(file_in, currypath, icurry, session, inputs,
        publications=publications, **ignored)
    # Only immutable serialized products escape the temporary native owner.
    for path, data in publications:
      image._publish(path, data)
    _system.makeOutputDir(file_out)
    with _productlock.locked(file_out):
      try:
        with open(file_out, encoding='utf-8') as stream:
          current = stream.read()
      except OSError:
        current = None
      if current != text or filesys.newer(file_in, file_out):
        cache.write_file(file_out, text)
    return file_out

  @native_metadata
  def _bootstrap(self, file_in, currypath, icurry, session, inputs, **ignored):
    from ...interpreter.import_ import _ImportTransaction
    from ..cxx import curryrtbindings as rt
    if session is not self.interp._session:
      raise exceptions.StaleError(
          'the interpreter was reset during an import; import again')
    # Capture the view under the same hold as validation, raw materialization,
    # rendering and retirement. This also rejects an enclosing stale view.
    with self.interp._private_modules(icurry):
      native = rt.Module.getall(self.interp._its)
      for name, module in self.interp.modules.items():
        if isinstance(module, CurryPackage):
          continue
        if (getattr(module, '.session', None) is not session
            or getHandle(module).backend_handle is not native.get(name)):
          raise exceptions.StaleError(
              'module %r does not belong to the current native session; import again' % name)
      for name, raw in inputs.items():
        module = self.interp.modules.get(name)
        if module is None or getHandle(module).icurry is not raw:
          raise exceptions.CompileError(
              'module %r changed during image translation' % name)
      existing = self.interp.modules.get(icurry.fullname)
      if existing is not None and not isinstance(existing, CurryPackage):
        return self._generate(file_in, currypath, icurry, **ignored)
      with _ImportTransaction(self.interp) as temporary:
        # Give the temporary child private parent bindings. Undoing stores
        # in shared parents cannot revoke references taken by other threads.
        for prefix in list(curryname.prefixes(icurry.fullname))[:-1]:
          package = self.interp.modules.get(prefix)
          if package is not None:
            private = types.ModuleType.__new__(type(package), package.__name__)
            vars(private).update(vars(package))
            raw = getHandle(package).icurry
            if isinstance(raw, icurry_types.IPackage):
              setattr(private, '.icurry', copy.copy(raw))
            self.interp.modules[prefix] = private
            parent, _, local = prefix.rpartition('.')
            if parent:
              ancestor = self.interp.modules[parent]
              setattr(ancestor, local, private)
              if isinstance(ancestor, CurryPackage):
                getHandle(ancestor).icurry[local] = getHandle(private).icurry
        try:
          temporary.owner = rt.Module.find_or_create(
              self.interp._its, icurry.fullname, runtime_tables=True)
        except BaseException:
          temporary.owner = rt.Module.getall(self.interp._its).get(icurry.fullname)
          raise
        return self._generate(file_in, currypath, icurry, **ignored)

  def _generate(self, file_in, currypath, icurry, publications=None, **ignored):
    # The importer creates parent namespaces without loading their modules:
    # a parent module may itself import this child (issue #168).
    # The module is imported only to bootstrap the call to 'save'.  Remove it
    # when done so that a subsequent step can import the real module produced.
    existing = self.interp.modules.get(icurry.fullname)
    if existing is not None and not isinstance(existing, CurryPackage):
      # An earlier target can already have imported this module. Render
      # its immutable generation rather than bootstrapping the name again.
      file_out = _filenames.replacesuffix(file_in, self.SUFFIX)
      text = self.interp._save(existing, None, module_main=False)
    else:
      if self.interp.backend.backend_name == 'cxx':
        from ... import toolchain
        from ..cxx import image
        toolchain.mergebuiltins(icurry, self.interp.backend)
        toolchain.validatemodule(icurry)
        image.optimize(self.interp, icurry,
            _findcurry.imports_path(currypath, **ignored))
      from ...toolchain import _destination
      selected = _destination.select(file_in,
          _destination.images(self.interp, icurry.imports))
      if selected != file_in:
        file_in = selected
        icurry.filename = _filenames.sourcefilename(selected)
      with binding.binding(self.interp.modules, icurry.fullname, binding.del_):
        # The imports of a program given as a file are searched on the path
        # of the step, which names its directory first; those of a module
        # given by name on the path of the interpreter, as before.
        module = self.interp._import_(
            icurry, currypath=_findcurry.imports_path(currypath, **ignored)
          )
        if self.interp.backend.backend_name == 'cxx':
          from ..cxx import image
          image.write(self.interp, getattr(module, '.icurry'), currypath,
              publications=publications)
        file_out = _filenames.replacesuffix(file_in, self.SUFFIX)
        text = self.interp._save(module, None, module_main=False)
    assert self.interp.modules.get(icurry.fullname) is existing
    return file_in, file_out, text
