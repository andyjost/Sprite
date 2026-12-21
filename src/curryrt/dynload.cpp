#include <cassert>
#include <filesystem>
#include "curryrt/dynload.hpp"
#include "curryrt/object_mapping.hpp"
#include "curryrt/evaluation.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/module.hpp"
#include "curryrt/platform.hpp"
#include <iostream>
#include <sstream>
#include <unordered_map>

namespace
{
  using namespace curryrt;

  // The runtime library itself, opened once more with RTLD_GLOBAL at its
  // load.  The name is the one the toolchain links against (libcurryrt.so,
  // or .dylib on macOS); the file is the one this code was loaded from,
  // found through dladdr, so the dynamic linker opens the mapped copy by
  // its path and no search by name is needed on either platform.
  #if defined(__APPLE__)
  static char const * const CURRYRT_LIBRARY = "libcurryrt.dylib";
  #elif defined(_WIN32)
  static char const * const CURRYRT_LIBRARY = "libcurryrt.dll";
  #else
  static char const * const CURRYRT_LIBRARY = "libcurryrt.so";
  #endif
  static std::string curryrt_library_path()
  {
    std::string const path = platform::path_of_object_holding((void const *) &curryrt_library_path);
    return path.empty() ? std::string(CURRYRT_LIBRARY) : path;
  }
  static SharedLib const libcurryrt(CURRYRT_LIBRARY, curryrt_library_path());
  std::unordered_map<std::string, std::weak_ptr<SharedCurryModuleInfo const>> registry;

  // A mapped object's slots are initialized once, including on reopening.
  struct BoundObject
  {
    std::shared_ptr<SharedCurryModuleInfo const> info;
    std::shared_ptr<Module> owner;
  };
  std::unordered_map<void *, BoundObject> bound_objects;

  // The decoder of one module record.  It memoizes the metadata by the
  // address of the record, so a record shared between symbols gives one
  // Metadata object.
  struct Decoder
  {
    ModuleBOM & out;
    std::unordered_map<bom::Metadata const *, Metadata const *> seen;

    static std::string text(char const * s)
    {
      return s ? std::string(s) : std::string();
    }

    static MDValue value(bom::Entry const & entry)
    {
      switch(entry.kind)
      {
        case bom::STRING:
          return MDValue(std::in_place_type<std::string>, text(entry.text));
        case bom::INTEGER:
          return MDValue(std::in_place_type<int>, entry.number);
        case bom::BOOLEAN:
          return MDValue(std::in_place_type<bool>, entry.number != 0);
      }
      std::stringstream ss;
      ss << "bad kind " << int(entry.kind) << " of metadata entry "
         << text(entry.key);
      throw DynloadError(ss.str());
    }

    static void fill(Metadata & md, bom::Metadata const * table)
    {
      if(!table)
        return;
      for(unsigned i=0; i<table->size; ++i)
      {
        bom::Entry const & entry = table->entries[i];
        md.emplace(text(entry.key), value(entry));
      }
    }

    Metadata const * metadata(bom::Metadata const * table)
    {
      auto found = this->seen.find(table);
      if(found != this->seen.end())
        return found->second;
      Metadata & md = this->out.metadata_store.emplace_back();
      fill(md, table);
      this->seen[table] = &md;
      return &md;
    }

    void run(bom::Module const & record)
    {
      this->out.fullname = text(record.fullname);
      this->out.filename = text(record.filename);
      for(unsigned i=0; i<record.n_imports; ++i)
        this->out.imports.push_back(text(record.imports[i]));
      fill(this->out.metadata, record.metadata);
      for(unsigned i=0; i<record.n_aliases; ++i)
        this->out.aliases.emplace(
            text(record.aliases[i].name), text(record.aliases[i].target)
          );
      // The bound tables (see the binding in dynload.hpp): the slots were
      // filled before the record is decoded.
      for(unsigned i=0; i<record.n_types; ++i)
      {
        bom::Type const & type = record.types[i];
        std::vector<Metadata const *> ctors;
        if(type.type)
          for(index_type j=0; j<type.type->size; ++j)
            ctors.push_back(this->metadata(type.constructors[j]));
        this->out.types.emplace_back(
            this->metadata(type.metadata), std::move(ctors), *type.slot
          );
      }
      for(unsigned i=0; i<record.n_functions; ++i)
      {
        bom::Function const & function = record.functions[i];
        this->out.functions.emplace_back(
            bool(function.visibility), this->metadata(function.metadata)
          , *function.slot
          );
      }
    }
  };

  // The binder of one module record; see the binding in dynload.hpp.  The
  // tables of the symbols the module defines come from the module of its
  // name in the registry (Module::bind_infotable, Module::bind_type), when
  // one is loaded: the Python side makes it before it loads an object over
  // the tables the interpreter made (loader.py and tiered.py); the load of
  // a module nobody interprets, the Prelude at the start of a process, say,
  // finds none and takes the tables of the object.  The tables of the
  // other symbols come from the modules that define them, or from the
  // built-ins of the runtime.
  struct Binder
  {
    std::string const & sofilename;
    bom::Module const & record;
    std::shared_ptr<Module> owner;
    ModuleRegistry const & references;

    Binder(std::string const & sofilename, bom::Module const & record,
           ModuleRegistry const & references)
      : sofilename(sofilename), record(record)
      , owner(Module::find(process_registry(), record.fullname)), references(references)
    {}

    [[noreturn]] void unresolved(
        char const * what, char const * module, char const * name
      )
    {
      std::stringstream ss;
      ss << "cannot load " << sofilename << ": the " << what << " "
         << (name ? name : "") << " of module " << (module ? module : "")
         << " is not loaded";
      throw DynloadError(ss.str());
    }

    void run()
    {
      for(unsigned i=0; i<record.n_types; ++i)
      {
        bom::Type const & type = record.types[i];
        bool const socket = std::string(record.fullname) == "Network.Socket"
                         && std::string(type.type->name) == "Socket";
        DataType const * bound = (!socket || type.type->size == 0
                                  || (type.type->flags & F_BUILTIN))
            ? Module::builtin_type(record.fullname, type.type->name) : nullptr;
        if(!bound) bound = owner ? owner->bind_type(type.type) : type.type;
        *type.slot = bound;
        for(index_type j=0; j<type.type->size; ++j)
        {
          assert(std::string(bound->ctors[j]->name) == type.type->ctors[j]->name);
          *type.ctor_slots[j] = bound->ctors[j];
        }
      }
      for(unsigned i=0; i<record.n_functions; ++i)
      {
        bom::Function const & function = record.functions[i];
        auto builtin = (function.info->flags & F_BUILTIN) ?
            (owner ? owner->bind_builtin_symbol(function.info->name, function.info->arity) :
                     Module::builtin_symbol(record.fullname, function.info->name)) : nullptr;
        if(builtin && builtin->arity != function.info->arity)
          throw DynloadError("primitive arity does not match external");
        if(!builtin && (function.info->flags & F_BUILTIN))
          throw DynloadError(std::string("primitive ") + record.fullname + "." +
              function.info->name + " is not registered in this runtime");
        *function.slot = builtin ? builtin : owner ? owner->bind_infotable(function.info)
                                                 : function.info;
      }
      for(unsigned i=0; i<record.n_info_slots; ++i)
      {
        bom::InfoSlot const & slot = record.info_slots[i];
        InfoTable const * info = nullptr;
        if(auto module = Module::find(references, slot.module))
          info = module->get_infotable(slot.name);
        if(!info)
        {
          auto builtin = Module::builtin_symbol(slot.module, slot.name);
          if(builtin && builtin->tag != T_FUNC) info = builtin;
        }
        if(!info)
          this->unresolved("symbol", slot.module, slot.name);
        *slot.slot = info;
      }
      for(unsigned i=0; i<record.n_type_slots; ++i)
      {
        bom::TypeSlot const & slot = record.type_slots[i];
        DataType const * type = nullptr;
        if(auto module = Module::find(references, slot.module))
          type = module->get_type(slot.name);
        if(!type)
          type = Module::builtin_type(slot.module, slot.name);
        if(!type)
          this->unresolved("type", slot.module, slot.name);
        *slot.slot = type;
      }
    }
  };
}

namespace curryrt
{
  std::unique_ptr<ModuleBOM> ModuleBOM::decode(bom::Module const & record)
  {
    auto out = std::make_unique<ModuleBOM>();
    Decoder decoder{*out, {}};
    decoder.run(record);
    return out;
  }

  SharedLib::SharedLib(std::string const & sofilename)
    : _handle(nullptr), _sofilename(sofilename)
  {
    std::string error;
    this->_handle = platform::load(sofilename, &error);
    if(!this->_handle) throw DynloadError(error);
  }

  SharedLib::SharedLib(
      std::string const & sofilename, std::string const & loadpath
    )
    : _handle(nullptr), _sofilename(sofilename)
  {
    std::string error;
    this->_handle = platform::load(loadpath, &error);
    if(!this->_handle)
      throw DynloadError(error);
  }

  SharedLib::~SharedLib()
  {
    if(this->_recorded) return;
    if(!this->_handle) return;
    std::string error;
    if(!platform::unload(this->_handle, &error))
      std::cerr << error << std::endl;
  }

  SharedCurryModule::SharedCurryModule(std::string const & sofilename)
    : SharedLib(), _info()
  {
    open(sofilename, sofilename, false, process_registry(), "");
  }

  SharedCurryModule::SharedCurryModule(
      std::string const & sofilename, std::string const & loadpath)
    : SharedLib(), _info()
  {
    open(sofilename, loadpath, true, process_registry(), "");
  }

  SharedCurryModule::SharedCurryModule(std::string const & sofilename,
      ModuleRegistry const & references, std::string const & name)
    : SharedLib(), _info()
  {
    open(sofilename, sofilename, false, references, name);
  }

  SharedCurryModule::SharedCurryModule(std::string const & sofilename,
      std::string const & loadpath, ModuleRegistry const & references,
      std::string const & name)
    : SharedLib(), _info()
  {
    open(sofilename, loadpath, true, references, name);
  }

  void SharedCurryModule::open(std::string const & sofilename,
      std::string const & loadpath, bool fresh, ModuleRegistry const & references,
      std::string const & name)
  {
    ForkWork work;
    // Native callers need the same uninterrupted hold as Python and the tier:
    // both OS constructors and the literal initializer run under the heap.
    HeapScope heap;
    _sofilename = sofilename;
    _recorded = true;
    _handle = mapping_open(sofilename, loadpath, name);
    auto prior=bound_objects.find(_handle);
    bool preserve=prior!=bound_objects.end() && prior->second.info;
    try
    {
      init(fresh, references);
      mapping_bound(_handle);
    }
    catch(MappingRefusal const &) { throw; }
    catch(std::exception const & e) { if(!preserve) mapping_failed(_handle, e.what()); throw; }
    catch(...) { if(!preserve) mapping_failed(_handle, "unknown failure during binding or initialization"); throw; }
  }

  SharedCurryModule::SharedCurryModule(std::string const & filename, void * handle,
      ModuleRegistry const & references, bool fresh) : SharedLib(), _info()
  {
    HeapScope heap;
    _sofilename=filename; _handle=handle; _recorded=true;
    mapping_check(handle);
    auto prior=bound_objects.find(handle);
    bool preserve=prior!=bound_objects.end() && prior->second.info;
    try
    {
      init(fresh,references);
      // A first tier adoption completes only after Module::adopt succeeds.
      if(!fresh) mapping_bound(handle);
    }
    catch(MappingRefusal const &) { throw; }
    catch(std::exception const & e) { if(!preserve) mapping_failed(handle,e.what()); throw; }
    catch(...) { if(!preserve) mapping_failed(handle,"unknown failure during binding or initialization"); throw; }
  }

  // A mapped generation retains the slots chosen at its first load.
  void SharedCurryModule::init(bool fresh, ModuleRegistry const & references)
  {
    auto & bound = bound_objects[this->handle()];
    if(auto existing = bound.info)
    {
      this->_info = existing;
      if(fresh)
        if(auto requested=Module::find(references,existing->fullname))
          check_owner(requested.get());
      registry[existing->fullname] = existing;
      if(!fresh)
        if(auto owner = bound.owner)
          process_registry().storage->modules[existing->fullname] = owner;
      return;
    }
    std::string const & sofilename = this->sofilename();
    auto addr = platform::symbol(this->handle(), "_bom_");
    if(!addr)
      throw DynloadError("no symbol _bom_ in " + sofilename);
    bom::Module const * record = (bom::Module const *) addr;
    if(record->version != bom::VERSION)
    {
      std::stringstream ss;
      ss << "cannot load " << sofilename << ": its bill of materials has "
         << "layout version " << record->version << ", and this runtime "
         << "reads version " << bom::VERSION << ".  Compile the module again.";
      throw DynloadError(ss.str());
    }
    if(!record->fullname)
      throw DynloadError(
          "cannot load " + sofilename + ": the module has no name"
        );

    auto pinfo = registry.find(record->fullname);
    if(pinfo != registry.end() && !fresh)
      this->_info = pinfo->second.lock();
    Binder binder(sofilename, *record, references);
    binder.run();
    if(!this->_info)
    {
      // The initializer makes the nodes of the literals of the module from
      // the bound tables (see backends/cxx/compiler.py).  A library without
      // one (a record written by hand) makes no nodes.
      if(auto init = platform::symbol(this->handle(), "_sprite_init_"))
        ((void (*)()) init)();
      this->_info = std::make_shared<SharedCurryModuleInfo>(
          record->fullname, sofilename, ModuleBOM::decode(*record)
        , this->handle()
        );
      if(pinfo == registry.end())
      {
        auto rv = registry.emplace(record->fullname, this->_info);
        (void) rv;
        assert(rv.second);
      }
      else
        pinfo->second = this->_info;
    }
    bound_objects[this->handle()] = {this->_info, binder.owner};
    assert(this->_info);
  }

  void SharedCurryModule::check_owner(Module const * requested) const
  {
    mapping_check(handle());
    auto found=bound_objects.find(handle());
    if(found==bound_objects.end()) return;
    auto const & bound=found->second;
    if(bound.owner)
    {
      if(bound.owner.get()!=requested) mapping_conflict(info()->fullname);
      return;
    }
    // The decoded BOM retains the first table identities even when a
    // native caller bound the static tables before any runtime owner.
    for(auto const & def: bound.info->bom->types)
    {
      auto table=std::get<2>(def);
      auto other=requested->get_type(table->name);
      if(other && other!=table) mapping_conflict(info()->fullname);
      for(size_t i=0;i<table->size;++i)
      {
        auto other=requested->get_infotable(table->ctors[i]->name);
        if(other && other!=table->ctors[i]) mapping_conflict(info()->fullname);
      }
    }
    for(auto const & def: bound.info->bom->functions)
    {
      auto table=std::get<2>(def);
      auto other=requested->get_infotable(table->name);
      if(other && other!=table) mapping_conflict(info()->fullname);
    }
  }

  SharedCurryModuleInfo const * SharedCurryModule::info() const
  {
    return this->_info.get();
  }

  ModuleBOM const * SharedCurryModule::bom() const
  {
    return this->_info->bom.get();
  }

  SharedCurryModuleInfo const * SharedCurryModule::find(char const * module_fullname)
  {
    auto pinfo = registry.find(module_fullname);
    if(pinfo != registry.end())
      if(auto ptr = pinfo->second.lock())
        return ptr.get();
    return nullptr;
  }

  InfoTable const * SharedCurryModule::symbol(
      char const * module_fullname, char const * symbolname
    )
  {
    auto * info = SharedCurryModule::find(module_fullname);
    if(info)
      return (InfoTable const *) platform::symbol(info->dlhandle, symbolname);
    else
      return nullptr;
  }
}
