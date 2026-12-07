#include "curryrt/object_mapping.hpp"
#include <algorithm>
#include <atomic>
#include <cstring>
#include "curryrt/builtins.hpp"
#include "curryrt/evaluation.hpp"
#include "curryrt/currylib/prelude.hpp"
#include "curryrt/currylib/setfunctions.hpp"
#include "curryrt/graph/infotable.hpp"
#include "curryrt/icurry.hpp"
#include "curryrt/module.hpp"
#include "curryrt/state/configuration.hpp"
#include "curryrt/platform.hpp"
#include <iostream>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>

using namespace curryrt;

namespace
{
  struct BuiltinModuleData
  {
    bool reserved = false;
    TypeTable   types;
    SymbolTable symbols;
  };

  auto & primitive_names()
  {
    static auto value = new std::unordered_set<std::string>;
    return *value;
  }

  auto & all_modules = *new std::vector<std::weak_ptr<Module>>;
  // Process modules outlive Python wrappers and interpreter resets.
  auto & process_modules = *new std::vector<std::shared_ptr<Module>>;
  using KeptKey = std::pair<size_t, std::string>;
  auto & builtin_modules()
  {
    static auto * value = new std::unordered_map<std::string, BuiltinModuleData>;
    return *value;
  }

  // The tables and types kept when a module with interpreted functions was
  // cleared (Module::clear), by registry identity, module and symbol name.  A module of the
  // same name made later takes them back (Module::create_infotable,
  // Module::create_type, and Module::bind_infotable and Module::bind_type
  // for the load of a compiled object), so a symbol keeps its address across
  // a reload of the interpreter: the bytecode of other modules, the Python
  // objects and the slots of the compiled objects (curryrt/dynload.hpp) name
  // the tables by address.
  // Retain the stores for module finalizers after library static teardown.
  auto & g_kept_symbols = *new std::map<KeptKey, SymbolTable>;
  auto & g_kept_types = *new std::map<KeptKey, TypeTable>;
  // The compiled objects of the modules whose tables were kept: the kept
  // tables hold their steps and their names, so an object bound to them
  // stays loaded for the life of the process.
  auto & g_kept_libraries = *new std::vector<std::shared_ptr<SharedCurryModule>>;

  // The kept table of a symbol with the given shape, taken out of the kept
  // store, or null.  See Module::clear.
  InfoTable * take_kept_symbol(
      KeptKey const & modulename, std::string const & name
    , tag_type tag, index_type arity
    )
  {
    auto kept_module = g_kept_symbols.find(modulename);
    if(kept_module == g_kept_symbols.end())
      return nullptr;
    auto kept = kept_module->second.find(name);
    if(kept == kept_module->second.end())
      return nullptr;
    InfoTable * info = const_cast<InfoTable *>(kept->second);
    if(info->tag != tag || info->arity != arity)
      return nullptr;
    kept_module->second.erase(kept);
    return info;
  }
}

namespace curryrt
{
  ModuleRegistry::ModuleRegistry()
  {
    static std::atomic<size_t> next_id{0};
    storage = std::make_shared<Storage>();
    storage->id = ++next_id;
  }

  ModuleRegistry & process_registry()
  {
    static auto * registry = new ModuleRegistry;
    return *registry;
  }

  struct Module::Impl
  {
    SymbolTable symbols;
    TypeTable types;
    std::shared_ptr<SharedCurryModule> shlib;
    bool keep = false;
    bool pinned = false;
    // The tables and types made at run time by this module, which clear
    // frees or keeps.  A table taken back from the kept store (see
    // create_infotable and bind_infotable) is one of these as well.
    std::vector<InfoTable *> owned_tables;
    std::vector<DataType *> owned_types;
  };

  void ModuleRegistry::refresh(std::string const & excluded)
  {
    auto generation = storage->generation.load();
    for(auto const & entry: storage->modules)
    {
      if(entry.first == excluded) continue;
      auto module = entry.second.lock();
      if(!module) continue;
      for(auto const & symbol: module->impl->symbols)
      {
        auto info = symbol.second;
        auto bc = const_cast<Bytecode *>(icurry_bytecode(info));
        if(!bc || bc->owner != storage || icurry_is_jit(info)) continue;
        bc->generation = generation;
        bc->calls = 0;
      }
    }
  }

  std::vector<std::string> Module::builtin_module_names()
  {
    std::vector<std::string> names;
    for(auto const & item: builtin_modules())
      if(item.second.reserved) names.push_back(item.first);
    std::sort(names.begin(), names.end());
    return names;
  }

  std::vector<std::string> Module::registered_names(std::string const & module)
  {
    std::vector<std::string> names;
    auto found = builtin_modules().find(module);
    if(found != builtin_modules().end())
      for(auto const & item: found->second.symbols) names.push_back(item.first);
    std::sort(names.begin(), names.end());
    return names;
  }

  void Module::register_primitive(std::string const & qualified_name,
                                   InfoTable const * info)
  {
    auto dot = qualified_name.rfind('.');
    if(dot == std::string::npos || dot == 0 || dot + 1 == qualified_name.size())
      throw std::invalid_argument("a primitive needs a qualified name");
    auto module = qualified_name.substr(0, dot);
    auto name = qualified_name.substr(dot + 1);
    auto & symbols = builtin_modules()[module].symbols;
    auto found = symbols.find(name);
    if(found != symbols.end())
    {
      if(found->second == info) return;
      throw std::invalid_argument("primitive already registered with another table: " + qualified_name);
    }
    if(std::any_of(all_modules.begin(), all_modules.end(), [&](auto const & weak)
        { auto m = weak.lock(); return m && m->name == module; }))
      throw std::invalid_argument("new primitive; register before the import: " + qualified_name);
    symbols[name] = info;
    primitive_names().insert(qualified_name);

  }

  void Module::register_builtin_module(
      std::string const & name, TypeTable && types, SymbolTable && symbols
    )
  {
    assert(builtin_modules().count(name) == 0);
    BuiltinModuleData data{true, std::move(types), std::move(symbols)};
    auto rv = builtin_modules().try_emplace(name, std::move(data));
    (void) rv;
    assert(rv.second);
  }

  std::shared_ptr<Module> Module::find_or_create(
      ModuleRegistry registry, std::string name, bool runtime_tables)
  {
    if(!runtime_tables)
      if(auto module = find(registry, name)) return module;
    auto & slot = registry.storage->modules[name];
    if(auto handle = slot.lock())
      return handle;
    struct Removal : PendingHeapAction
    {
      Module * value = nullptr;
      void apply(bool) noexcept override { delete value; }
    };
    auto removal = std::make_unique<Removal>();
    auto * object = new Module(registry, name);
    // The last shared owner may be a Python cycle collected under the JIT
    // lock. Keep the entire module alive until its heap-side cleanup can run.
    auto handle = std::shared_ptr<Module>(object,
        [action = removal.release()](Module * value) noexcept
        {
          action->value = value;
          heap_dispose(action);
        });
    slot = handle;
    all_modules.erase(std::remove_if(all_modules.begin(), all_modules.end(),
        [](auto const & weak) { return weak.expired(); }), all_modules.end());
    all_modules.push_back(handle);
    if(object->shared())
    {
      object->impl->pinned = true;
      process_modules.push_back(handle);
    }
    return handle;
  }

  std::shared_ptr<Module> Module::find(ModuleRegistry const & registry, std::string const & name)
  {
    auto p = registry.storage->modules.find(name);
    if(p != registry.storage->modules.end())
      if(auto module = p->second.lock()) return module;
    if(registry.storage != process_registry().storage)
      return find(process_registry(), name);
    return nullptr;
  }

  InfoTable const * Module::find_symbol(
      ModuleRegistry const & registry, std::string const & modulename, std::string const & name
    )
  {
    auto module = Module::find(registry, modulename);
    return module ? module->get_infotable(name) : nullptr;
  }

  std::map<std::string, std::shared_ptr<Module>> Module::getall(ModuleRegistry const & registry)
  {
    std::map<std::string, std::shared_ptr<Module>> out;
    if(registry.storage != process_registry().storage)
      out = getall(process_registry());
    for(auto && item: registry.storage->modules)
      if(auto p = item.second.lock()) out[item.first] = p;
    return out;
  }

  Module::Module(ModuleRegistry registry, std::string name)
    : registry(std::move(registry)), name(name), impl(new Impl)
  {
    this->seed_builtins();
  }

  bool Module::shared() const
  {
    return registry.storage == process_registry().storage;
  }

  void Module::publish()
  {
    if(shared()) return;
    auto handle = find(registry, name);
    process_registry().storage->modules[name] = handle;
    registry = process_registry();
  }

  Module::~Module()
  {
    HeapScope heap(false);
    this->clear();
  }

  void Module::link(std::shared_ptr<SharedCurryModule> const & shlib)
  {
    if(!shlib) return;
    mapping_check(shlib->handle());
    mapping_pin(shlib->handle());
    try
    {
      assert(shared());
      if(!impl->pinned)
      {
        process_modules.push_back(find(registry, name));
        impl->pinned = true;
      }
      if(this->impl->shlib)
      {
        // The library linked already, or one that joined its registry
        // entry: nothing changes.
        if(this->impl->shlib == shlib || this->impl->shlib->bom() == shlib->bom())
          return;
        // A second library of the module: the object of a later compile,
        // loaded over the tables of the first (the compile on first use of
        // a module whose object was loaded before, say).  The tables may
        // hold steps of either, so the first stays mapped for the life of
        // the process, and the module names the newest.
        g_kept_libraries.push_back(this->impl->shlib);
      }
      this->impl->shlib = shlib;
      for(auto && typedef_: shlib->info()->bom->types)
      {
        DataType const * ty = std::get<2>(typedef_);
        this->impl->types[ty->name] = ty;
        for(size_t i=0; i<ty->size; ++i)
        {
          InfoTable const * info = ty->ctors[i];
          this->impl->symbols[info->name] = info;
        }
      }
      for(auto && funcdef: shlib->info()->bom->functions)
      {
        InfoTable const * info = std::get<2>(funcdef);
        // The table is keyed by the name of the info table, which is the
        // Curry name of the function; a primitive behind an external must
        // carry its Curry name as well, or it shadows the function that
        // wraps it (prim_error against error).
        [[maybe_unused]] auto found = this->impl->symbols.find(info->name);
        assert(found == this->impl->symbols.end() || found->second == info);
        this->impl->symbols[info->name] = info;
      }
    }
    catch(std::exception const & e)
    {
      mapping_failed(shlib->handle(), e.what());
      throw;
    }
  }


  // The tables made at run time are freed with the module, unless one of
  // its functions is interpreted (curryrt/icurry.hpp) or the materializer asked
  // to keep them (keep_tables).  The bytecode of an interpreted function
  // names the tables and types of the modules it uses by pointer, and so
  // do the slots of a compiled object bound to them (curryrt/dynload.hpp), so
  // a module whose functions another module interprets must outlive that
  // module.
  // Such tables are kept for the life of the process, as the static tables
  // of a compiled module are kept with its library, and a module of the same
  // name made later takes them back.  A kept table keeps its step: a swapped
  // table points into the object of the module, which is kept with it.  A
  // module without tables made at run time (one loaded from its object) has
  // nothing to keep, and its object goes with it.
  void Module::clear()
  {
    bool keep = this->impl->keep && !this->impl->owned_tables.empty();
    for(InfoTable * info: this->impl->owned_tables)
      if(info->aux)
        keep = true;
    if(keep)
    {
      auto & kept_symbols = g_kept_symbols[{registry.storage->id, this->name}];
      auto & kept_types = g_kept_types[{registry.storage->id, this->name}];
      for(InfoTable * info: this->impl->owned_tables)
        kept_symbols[info->name] = info;
      for(DataType * type: this->impl->owned_types)
        kept_types[type->name] = type;
      if(this->impl->shlib)
        g_kept_libraries.push_back(this->impl->shlib);
    }
    else
    {
      for(InfoTable * info: this->impl->owned_tables)
        delete[] (char *) info;
      for(DataType * type: this->impl->owned_types)
        delete[] (char *) type;
    }
    this->impl->owned_tables.clear();
    this->impl->owned_types.clear();
    this->impl->symbols.clear();
    this->impl->types.clear();
    this->impl->shlib.reset();
    // The built-ins of the runtime belong to every incarnation of the
    // module.  A retired module survives while a Python object names it, and
    // the next incarnation takes it back: without this seed it would
    // resolve applyS of Control.SetFunctions to a fresh table without a
    // step and crash (issue #114).
    this->seed_builtins();
  }

  void Module::seed_builtins()
  {
    auto bi = builtin_modules().find(this->name);
    if(bi != builtin_modules().end())
    {
      this->impl->types = bi->second.types;
      // Registered functions need a matching external declaration before
      // they enter the loaded module. Intrinsics and constructors stay seeded.
      for(auto const & symbol: bi->second.symbols)
        if(!primitive_names().count(this->name + "." + symbol.first))
          this->impl->symbols.insert(symbol);
    }
  }

  void Module::keep_tables()
  {
    this->impl->keep = true;
  }

  void Module::retire()
  {
    if(shared()) return;
    this->impl->keep = true;
    this->clear();
  }

  std::shared_ptr<SharedCurryModule> Module::shlib() const
  {
    return this->impl->shlib;
  }

  // The load of the object did the work already: it bound the slots of the
  // object to the tables of this module (the binding in
  // curryrt/dynload.hpp), so its code makes nodes of the tables the
  // interpreter made, and it gave every table without compiled code (the
  // interpreter, or the trap step of the compile on first use under
  // interpret:off) the step of the object (bind_infotable).  A table in
  // ``steps`` that still lacks code, a symbol the binding did not reach,
  // takes the step function of the object by its symbol.  The tables keep
  // their flags: they stay tables made at run time, which clear frees or
  // keeps, and which the materializer never takes for built-ins.
  size_t Module::adopt(
      std::shared_ptr<SharedCurryModule> const & shlib
    , std::vector<std::pair<std::string, InfoTable const *>> const & steps
    )
  {
    assert(shlib);
    mapping_check(shlib->handle());
    mapping_pin(shlib->handle());
    try
    {
      size_t swapped = 0;
      for(auto const & step: steps)
      {
        InfoTable * info = const_cast<InfoTable *>(step.second);
        if(!info)
          continue;
        if(is_interpreted_step(info->step))
        {
          auto compiled = (stepfunc_type) platform::symbol(
              shlib->handle(), step.first.c_str()
            );
          if(!compiled)
            continue;
          info->step = compiled;
          info->aux = nullptr;
        }
        if(info->step && !is_interpreted_step(info->step))
          ++swapped;
      }
      mapping_adoption_checkpoint();
      this->link(shlib);
      return swapped;
    }
    catch(std::exception const & error)
    {
      mapping_failed(shlib->handle(), error.what());
      throw;
    }
  }

  // The binding of a compiled object; see module.hpp.
  InfoTable const * Module::bind_infotable(InfoTable const * object)
  {
    assert(object);
    if(InfoTable const * found = this->get_infotable(object->name))
    {
      // The swap of tiered execution: a table of this module without
      // compiled code (the interpreter, the trap, or no step yet) takes the
      // step of the object.  The bytecode stays allocated (curryrt/icurry.cpp):
      // a step in flight finishes on it.
      InfoTable * live = const_cast<InfoTable *>(found);
      if(live != object && live->tag == T_FUNC && object->step
          && (!live->step || is_interpreted_step(live->step)))
      {
        live->step = object->step;
        live->aux  = nullptr;
      }
      // The slots of the object name the table now: it lives for the
      // process, whatever becomes of this module (a module of the code
      // generator's import, say, which goes before the module loaded from
      // the object links it; clear keeps the tables of a module that
      // keeps).
      if(!is_static(*live))
        this->impl->keep = true;
      return live;
    }
    InfoTable * kept = take_kept_symbol(
        {registry.storage->id, this->name}, object->name, object->tag, object->arity
      );
    if(!kept)
      return object;
    kept->flags = object->flags & ~F_STATIC_OBJECT;
    kept->step  = object->step;
    kept->type  = object->type;
    kept->aux   = nullptr;
    this->impl->symbols[kept->name] = kept;
    this->impl->owned_tables.push_back(kept);
    this->impl->keep = true;
    return kept;
  }

  DataType const * Module::bind_type(DataType const * object)
  {
    assert(object);
    if(DataType const * live = this->get_type(object->name))
    {
      // As in bind_infotable: a type made at run time lives for the
      // process once an object names it.
      if(!is_static(*live))
        this->impl->keep = true;
      return live;
    }
    // A kept type is taken back with every constructor, each of the shape
    // the object gives it, or not at all.
    auto kept_module = g_kept_types.find({registry.storage->id, this->name});
    if(kept_module == g_kept_types.end())
      return object;
    auto kept = kept_module->second.find(object->name);
    if(kept == kept_module->second.end() || kept->second->size != object->size)
      return object;
    auto kept_symbols = g_kept_symbols.find({registry.storage->id, this->name});
    for(index_type j=0; j<object->size; ++j)
    {
      InfoTable const * ctor = object->ctors[j];
      if(kept_symbols == g_kept_symbols.end())
        return object;
      auto found = kept_symbols->second.find(ctor->name);
      if(found == kept_symbols->second.end()
          || found->second->tag != ctor->tag
          || found->second->arity != ctor->arity)
        return object;
    }
    DataType * type = const_cast<DataType *>(kept->second);
    kept_module->second.erase(kept);
    InfoTable const ** ctor_list = const_cast<InfoTable const **>(type->ctors);
    type->flags = object->flags & ~F_STATIC_OBJECT;
    for(index_type j=0; j<object->size; ++j)
    {
      InfoTable const * ctor = object->ctors[j];
      InfoTable * taken = take_kept_symbol(
          {registry.storage->id, this->name}, ctor->name, ctor->tag, ctor->arity
        );
      assert(taken);
      taken->flags = ctor->flags & ~F_STATIC_OBJECT;
      taken->step  = ctor->step;
      taken->type  = type;
      taken->aux   = nullptr;
      ctor_list[j] = taken;
      this->impl->symbols[taken->name] = taken;
      this->impl->owned_tables.push_back(taken);
    }
    this->impl->types[type->name] = type;
    this->impl->owned_types.push_back(type);
    this->impl->keep = true;
    return type;
  }

  InfoTable const * Module::get_infotable(std::string const & name) const
  {
    auto p = this->impl->symbols.find(name);
    return (p != this->impl->symbols.end()) ? p->second : nullptr;
  }

  InfoTable const * Module::create_infotable(
      std::string const & name
    , index_type          arity
    , tag_type            tag
    , flag_type           flags
    )
  {
    assert(!this->get_infotable(name));
    // A kept table of the same shape is taken back (see clear).
    auto kept_module = g_kept_symbols.find({registry.storage->id, this->name});
    if(kept_module != g_kept_symbols.end())
    {
      auto kept = kept_module->second.find(name);
      if(kept != kept_module->second.end())
      {
        InfoTable * info = const_cast<InfoTable *>(kept->second);
        if(info->tag == tag && info->arity == arity)
        {
          kept_module->second.erase(kept);
          info->flags = flags;
          info->step  = nullptr;
          info->type  = nullptr;
          info->aux   = nullptr;
          this->impl->symbols[name] = info;
          this->impl->owned_tables.push_back(info);
          return info;
        }
      }
    }
    size_t const bytes = sizeof(InfoTable) + name.size() + arity + 2;
    std::unique_ptr<char[]> mem(new char[bytes]);
    InfoTable * info = (InfoTable *) mem.get();
    char * info_name = (char *) (mem.get() + sizeof(InfoTable));
    char * format = info_name + name.size() + 1;
    info->tag        = tag;
    info->arity      = arity;
    info->alloc_size = sizeof(void *) * std::max(arity + 1, 2);
    info->flags      = flags;
    info->name       = info_name;
    info->format     = format;
    info->step       = nullptr;
    info->type       = nullptr;
    info->aux        = nullptr;
    std::strcpy(info_name, name.c_str());
    index_type i=0;
    for(; i<arity; ++i)
      format[i] = 'p';
    format[i] = '\0';
    assert(&format[i+1] == mem.get() + bytes);
    assert(this->impl->symbols.count(name) == 0);
    this->impl->symbols[name] = (InfoTable const *) mem.release();
    this->impl->owned_tables.push_back(info);
    return info;
  }

  DataType const * Module::get_type(std::string const & name) const
  {
    auto p = this->impl->types.find(name);
    return (p != this->impl->types.end()) ? p->second : nullptr;
  }

  DataType const * Module::create_type(
      std::string const & name
    , std::vector<InfoTable const *> constructors
    , flag_type flags
    )
  {
    assert(!this->get_type(name));
    if(name.compare(0, 6, "_Dict#") == 0)
      flags |= F_DICTIONARY;
    // A kept type with the same number of constructors is taken back (see
    // clear).
    auto kept_module = g_kept_types.find({registry.storage->id, this->name});
    if(kept_module != g_kept_types.end())
    {
      auto kept = kept_module->second.find(name);
      if(kept != kept_module->second.end())
      {
        DataType * type = const_cast<DataType *>(kept->second);
        if(type->size == constructors.size())
        {
          kept_module->second.erase(kept);
          InfoTable const ** ctor_list = const_cast<InfoTable const **>(type->ctors);
          type->flags = flags;
          for(size_t i=0; i<constructors.size(); ++i)
          {
            auto ctor = const_cast<InfoTable *>(constructors[i]);
            ctor_list[i] = ctor;
            ctor->type = type;
          }
          this->impl->types[name] = type;
          this->impl->owned_types.push_back(type);
          return type;
        }
      }
    }
    size_t const bytes = sizeof(DataType) + sizeof(void *) * constructors.size() + name.size() + 1;
    std::unique_ptr<char[]> mem(new char[bytes]);
    DataType * type = (DataType *) mem.get();
    InfoTable const ** ctor_list = (InfoTable const **) (type + 1);
    char * type_name = (char *) &ctor_list[constructors.size()];
    type->ctors = ctor_list;
    type->size = constructors.size();
    type->kind = 't';
    type->flags = flags;
    type->name = type_name;
    size_t i=0;
    for(; i<constructors.size(); ++i)
    {
      auto ctor = const_cast<InfoTable *>(constructors[i]);
      ctor_list[i] = ctor;
      ctor->type = type;
    }
    std::strcpy(type_name, name.c_str());
    assert(type_name + name.size() + 1 == mem.get() + bytes);
    this->impl->types[name] = (DataType const *) mem.release();
    this->impl->owned_types.push_back(type);
    return type;
  }

  // A built-in is a table the runtime registered under the name of this
  // module (register_builtin_module).  The static flag does not tell one
  // apart from a table of a compiled object: a module loaded from its
  // object has static tables too, and the compiler of curry.save took every
  // function of such a module for a built-in and wrote no step function
  // (issue #113).
  DataType const * Module::get_builtin_type(std::string const & name) const
  {
    return Module::builtin_type(this->name, name);
  }

  InfoTable const * Module::bind_builtin_symbol(std::string const & name,
                                                index_type arity)
  {
    auto info = this->get_builtin_symbol(name);
    if(info && info->arity != arity)
      throw std::invalid_argument("primitive arity does not match external");
    if(info) this->impl->symbols[name] = info;
    return info;
  }

  InfoTable const * Module::get_builtin_symbol(std::string const & name) const
  {
    return Module::builtin_symbol(this->name, name);
  }

  InfoTable const * Module::builtin_symbol(
      std::string const & modulename, std::string const & name
    )
  {
    auto bi = builtin_modules().find(modulename);
    if(bi == builtin_modules().end())
      return nullptr;
    auto p = bi->second.symbols.find(name);
    return (p != bi->second.symbols.end()) ? p->second : nullptr;
  }

  DataType const * Module::builtin_type(
      std::string const & modulename, std::string const & name
    )
  {
    auto bi = builtin_modules().find(modulename);
    if(bi == builtin_modules().end())
      return nullptr;
    auto p = bi->second.types.find(name);
    return (p != bi->second.types.end()) ? p->second : nullptr;
  }

  // The trap step (see module.hpp).
  namespace
  {
    trap_hook_type g_trap_hook = nullptr;

    std::string trap_message(InfoTable const * info, std::string const & reason)
    {
      std::string const owner = owner_of(info);
      std::string text = "cannot evaluate function '";
      if(!owner.empty())
        text += owner + ".";
      text += info->name;
      text += "': the function has no compiled code (its module was imported "
              "from an ICurry object under interpret:off)";
      if(!reason.empty())
        text += ": " + reason;
      return text;
    }
  }

  void set_trap_hook(trap_hook_type hook)
  {
    g_trap_hook = hook;
  }

  std::string owner_of(InfoTable const * info)
  {
    if(info)
      for(auto const & weak: all_modules)
        if(auto module = weak.lock())
          if(module->get_infotable(info->name) == info)
            return module->name;
    return {};
  }

  tag_type trap_step(RuntimeState * rts, Configuration * C)
  {
    InfoTable const * info = C->cursor()->info;
    std::string reason;
    if(g_trap_hook)
      reason = g_trap_hook(info);
    else
      reason = "no compile hook is installed";
    // The hook gave the table its code: run it on the same redex.
    if(info->step != &trap_step)
      return info->step(rts, C);
    C->set_error(trap_message(info, reason));
    return E_ERROR;
  }

  bool is_trapped(InfoTable const * info)
  {
    return info && info->step == &trap_step;
  }

  void install_trap(InfoTable * info)
  {
    if(!info)
      throw std::invalid_argument("install_trap: a null argument");
    if(info->tag != T_FUNC)
      throw std::invalid_argument(
          std::string("install_trap: ") + info->name + " is not a function"
        );
    if(is_static(*info))
      throw std::invalid_argument(
          std::string("install_trap: ") + info->name
          + " is a static info table (a built-in or a compiled module)"
        );
    if(info->step && info->step != &trap_step)
      throw std::invalid_argument(
          std::string("install_trap: ") + info->name + " has a step already"
        );
    info->step = &trap_step;
  }
}

