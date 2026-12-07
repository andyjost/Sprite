#include "curryrt/object_mapping.hpp"
#include "curryrt/object_digest.hpp"
#include "curryrt/bom.hpp"
#include "curryrt/evaluation.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/platform.hpp"
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <unordered_map>
#if defined(_WIN32)
#include <windows.h>
#include <io.h>
#else
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace curryrt
{
  namespace
  {
    struct File
    {
      ObjectMapping facts;
      std::vector<unsigned char> bytes;
      explicit File(std::string const & path)
      {
#if defined(_WIN32)
        auto raw = _wfopen(std::filesystem::u8path(path).c_str(), L"rb");
#else
        auto raw = std::fopen(path.c_str(), "rb");
#endif
        if(!raw) return;
        std::unique_ptr<FILE, int(*)(FILE*)> file(raw, std::fclose);
#if defined(_WIN32)
        BY_HANDLE_FILE_INFORMATION info;
        if(GetFileInformationByHandle(reinterpret_cast<HANDLE>(_get_osfhandle(_fileno(raw))), &info))
        {
          facts.identity = true;
          facts.device = info.dwVolumeSerialNumber;
          facts.inode = (uint64_t(info.nFileIndexHigh)<<32) | info.nFileIndexLow;
        }
#else
        struct stat info;
        if(fstat(fileno(raw), &info) == 0)
        {
          facts.identity = true;
          facts.device = info.st_dev;
          facts.inode = info.st_ino;
        }
#endif
        unsigned char buffer[65536];
        while(auto n = std::fread(buffer, 1, sizeof(buffer), raw))
          bytes.insert(bytes.end(), buffer, buffer+n);
        if(std::ferror(raw)) { bytes.clear(); return; }
        facts.size = bytes.size();
        // mapping_open reads this before opening the target. These are NOT
        // certified mapped bytes: publication before the loader is issue #361.
        // The failed-open inventory can only read a discovered dependency
        // afterwards; pre-open evidence there needs a caller-selected file.
        auto start = std::chrono::steady_clock::now();
        facts.sha256 = object_sha256(bytes.data(), bytes.size());
        facts.digest_seconds = std::chrono::duration<double>(
            std::chrono::steady_clock::now()-start).count();
      }
      uint64_t number(size_t offset, unsigned width, bool little=true) const
      {
        if(offset > bytes.size() || width > bytes.size()-offset)
          throw std::out_of_range("object header");
        uint64_t n=0;
        for(unsigned i=0; i<width; ++i)
          n = (n<<8) | bytes[offset+(little ? width-1-i : i)];
        return n;
      }
      std::string string(size_t offset) const
      {
        if(offset >= bytes.size()) throw std::out_of_range("object string");
        auto end = std::find(bytes.begin()+offset, bytes.end(), 0);
        if(end == bytes.end()) throw std::out_of_range("object string");
        return std::string(bytes.begin()+offset, end);
      }
    };

    std::string module_name(std::string const & soname)
    {
      if(soname.compare(0, 7, "sprite-") != 0) return {};
      auto end = soname.rfind(".so.");
      if(end == std::string::npos || end <= 7 || end+4 == soname.size()) return {};
      if(!std::all_of(soname.begin()+end+4, soname.end(), [](char c){return c>='0' && c<='9';})) return {};
      return soname.substr(7, end-7);
    }
    struct Names
    {
      std::string own;
      std::vector<std::pair<std::string, std::string>> imports;
    };

    // Read names only; malformed/foreign headers are left to the OS loader.
    // ELF program headers work even when the section table was stripped.
    Names inspect(File const & f)
    {
      Names out;
      try
      {
        auto n = [&](size_t p, unsigned w){return f.number(p,w);};
        if(n(0,4) == 0x464c457f)
        {
          bool wide = n(4,1)==2, little = n(5,1)==1;
          auto e = [&](size_t p, unsigned w){return f.number(p,w,little);};
          auto ph = e(wide?32:28,wide?8:4);
          auto stride = e(wide?54:42,2), count=e(wide?56:44,2);
          uint64_t dynamic=0, length=0;
          struct Segment { uint64_t offset, address, size; };
          std::vector<Segment> segments;
          for(size_t i=0; i<count; ++i)
          {
            auto p=ph+i*stride, type=e(p,4);
            auto off=e(p+(wide?8:4),wide?8:4), addr=e(p+(wide?16:8),wide?8:4);
            auto size=e(p+(wide?32:16),wide?8:4);
            if(type==1) segments.push_back({off,addr,size});
            if(type==2) { dynamic=off; length=size; }
          }
          uint64_t strings=0, own=0;
          std::vector<uint64_t> needed;
          for(size_t p=dynamic; dynamic && p<dynamic+length; p+=wide?16:8)
          {
            auto tag=e(p,wide?8:4), value=e(p+(wide?8:4),wide?8:4);
            if(!tag) break;
            if(tag==5) strings=value;
            if(tag==14) own=value;
            if(tag==1) needed.push_back(value);
          }
          for(auto s: segments)
            if(strings>=s.address && strings-s.address<s.size)
            {
              auto base=s.offset+strings-s.address;
              if(own) out.own=module_name(f.string(base+own));
              for(auto offset: needed)
              {
                auto path=f.string(base+offset), name=module_name(path);
                if(!name.empty()) out.imports.emplace_back(name,path);
              }
              break;
            }
        }
        else if(n(0,4)==0xfeedfacf || n(0,4)==0xcffaedfe)
        {
          bool little=n(0,4)==0xfeedfacf;
          auto e=[&](size_t p,unsigned w){return f.number(p,w,little);};
          auto count=e(16,4);
          size_t p=32;
          for(size_t i=0; i<count; ++i)
          {
            auto cmd=e(p,4)&0x7fffffff, size=e(p+4,4);
            if(size<8) break;
            if(cmd==0xc || cmd==0xd || cmd==0x18 || cmd==0x1f || cmd==0x23)
            {
              auto path=f.string(p+e(p+8,4)), name=module_name(path);
              if(cmd==0xd) out.own=name;
              else if(!name.empty()) out.imports.emplace_back(name,path);
            }
            p+=size;
          }
        }
        else if(n(0,2)==0x5a4d)
        {
          auto nt=n(0x3c,4), opt=nt+24, sections=n(nt+6,2), optsize=n(nt+20,2);
          if(n(nt,4)!=0x4550 || n(opt,2)!=0x20b) return out;
          auto base=n(opt+24,8), headers=n(opt+60,4);
          auto offset=[&](uint64_t rva)->size_t {
            if(rva<headers) return rva;
            for(size_t i=0;i<sections;++i)
            {
              auto s=opt+optsize+i*40;
              auto addr=n(s+12,4), size=n(s+16,4);
              if(rva>=addr && rva-addr<size) return n(s+20,4)+rva-addr;
            }
            throw std::out_of_range("PE address");
          };
          auto at=[&](uint64_t rva,unsigned w){return n(offset(rva),w);};
          auto exports=n(opt+112,4);
          if(!exports) return out;
          auto count=at(exports+24,4), funcs=at(exports+28,4);
          auto names=at(exports+32,4), ords=at(exports+36,4);
          for(size_t i=0;i<count;++i)
            if(f.string(offset(at(names+4*i,4)))=="_bom_")
            {
              auto record=at(funcs+4*at(ords+2*i,2),4);
              if(at(record,4)!=bom::VERSION) break;
              auto fullname=at(record+8,8);
              if(fullname) out.own=f.string(offset(fullname-base));
              auto imports=at(record+24,8), count=at(record+32,4);
              for(size_t j=0;j<count;++j)
              {
                auto name=f.string(offset(at(imports-base+8*j,8)-base));
                out.imports.emplace_back(name,name+".dll");
              }
              break;
            }
        }
      }
      catch(std::out_of_range const &) {}
      return out;
    }

    struct Store
    {
      std::mutex mutex; // Leaf: snapshots and transitions only.
      std::vector<ObjectMapping> entries;
    };
    Store & store() { static auto * s=new Store; return *s; }
    [[noreturn]] void uncertain(ObjectMapping const & entry)
    {
      throw DynloadError("Cannot load compiled object for module '" + entry.name +
          "': the first load of its compiled object failed after the object was mapped: '" +
          entry.failure + "'. Start a new process.");
    }
    void check_name(std::string const & name)
    {
      if(name.empty()) return;
      std::lock_guard<std::mutex> lock(store().mutex);
      for(auto const & e: store().entries)
        if(e.name==name && e.state=="uncertain") uncertain(e);
    }
    size_t append(ObjectMapping facts, std::string const & name,
                  std::string const & requested, std::string const & path, void * handle)
    {
      facts.name=name; facts.requested_path=requested; facts.load_path=path; facts.handle=handle;
      std::lock_guard<std::mutex> lock(store().mutex);
      facts.first=std::none_of(store().entries.begin(),store().entries.end(),
          [&](auto const & e){return e.name==name;});
      store().entries.push_back(std::move(facts));
      return store().entries.size()-1;
    }
    bool recorded(void * handle)
    {
      std::lock_guard<std::mutex> lock(store().mutex);
      for(auto const & e: store().entries) if(e.handle==handle) return true;
      return false;
    }
    void * reuse(std::string const & requested, std::string const & path,
                  std::string const & name)
    {
      if(auto handle=platform::retain_loaded(path))
      {
        bool known=recorded(handle);
        platform::unload(handle,nullptr);
        if(!known) return nullptr;
        mapping_check(handle);
        auto record=static_cast<bom::Module const *>(platform::symbol(handle,"_bom_"));
        if(!name.empty() && record && record->version==bom::VERSION && record->fullname && name!=record->fullname)
        {
          auto failure="cannot load " + requested + ": module name " + record->fullname + " differs from stated name " + name;
          mapping_failed(handle,failure);
          throw DynloadError(failure);
        }
        return handle;
      }
      return nullptr;
    }
    void inventory(Names const & names, std::string const & failure)
    {
      for(auto const & imp: names.imports)
        if(auto handle=platform::retain_loaded(imp.second))
        {
          if(recorded(handle)) { platform::unload(handle,nullptr); continue; }
          auto addr=platform::symbol(handle,"_bom_");
          auto path=addr ? platform::path_of_object_holding(addr) : imp.second;
          File file(path);
          append(file.facts,imp.first,path,imp.second,handle);
          mapping_failed(handle,failure);
          inventory(inspect(file),failure);
        }
    }
  }

  void mapping_preflight(std::string const & name) { check_name(name); }

  ObjectMapping object_file_digest(std::string const & path) { return File(path).facts; }

  std::vector<ObjectMapping> object_mappings(std::string const & name)
  {
    std::lock_guard<std::mutex> lock(store().mutex);
    std::vector<ObjectMapping> out;
    for(auto const & e: store().entries)
      if(name.empty() || name==e.name) out.push_back(e);
    return out;
  }

  bool first_object_matches(std::string const & name, std::string const & path)
  {
    auto entries=object_mappings(name);
    if(entries.empty()) return false;
    auto file=object_file_digest(path);
    return !file.sha256.empty() && file.size==entries[0].size && file.sha256==entries[0].sha256;
  }

  void mapping_check(void * handle)
  {
    std::lock_guard<std::mutex> lock(store().mutex);
    for(auto const & e: store().entries)
      if(e.handle==handle)
      {
        if(e.state=="uncertain") uncertain(e);
        // A shortcut can reuse an older bound handle after another mapping
        // of this name failed. The quarantine belongs to the whole name.
        if(!e.name.empty())
          for(auto const & other: store().entries)
            if(other.name==e.name && other.state=="uncertain") uncertain(other);
        return;
      }
    throw DynloadError("compiled object has no mapping record");
  }

  void mapping_failed(void * handle, std::string const & failure)
  {
    std::lock_guard<std::mutex> lock(store().mutex);
    for(auto & e: store().entries)
      if(e.handle==handle && e.state!="uncertain") { e.state="uncertain"; e.failure=failure; }
  }

  void mapping_bound(void * handle)
  {
    mapping_check(handle);
    std::lock_guard<std::mutex> lock(store().mutex);
    for(auto & e: store().entries) if(e.handle==handle) e.state="bound";
  }

  void * mapping_open(std::string const & requested, std::string const & path,
                      std::string const & stated)
  {
    // The heap gate serializes the complete transaction, including Binder.
    // No OS loader or runtime call occurs with the leaf mutex held.
    HeapScope heap;
    check_name(stated);
    // No digest is needed for a retained mapping: this operation opens no file.
    if(!stated.empty())
      if(auto handle=reuse(requested,path,stated)) return handle;
    File file(path);
    Names names=inspect(file);
    auto name=stated.empty() ? names.own : stated;
    check_name(name);
    // A no-load reference cannot map anything. Deduplicate by retained handle,
    // not path or digest; a path may now name different bytes (#361).
    if(stated.empty())
      if(auto handle=reuse(requested,path,name)) return handle;
    size_t index=append(file.facts,name,requested,path,nullptr);
    std::string error;
    auto handle=platform::load(path,&error);
    if(!handle)
    {
      // OS failure alone proves nothing. Query target and known dependencies.
      handle=platform::retain_loaded(path);
      if(handle)
      {
        { std::lock_guard<std::mutex> lock(store().mutex); store().entries[index].handle=handle; }
        mapping_failed(handle,error);
      }
      inventory(names,error);
      if(!handle)
      {
        std::lock_guard<std::mutex> lock(store().mutex);
        store().entries.erase(store().entries.begin()+index);
      }
      throw DynloadError(error);
    }
    // Distinct spellings can still resolve to the same retained handle.
    // The reservation did not create a second mapping in that case.
    if(recorded(handle))
    {
      platform::unload(handle,nullptr);
      {
        std::lock_guard<std::mutex> lock(store().mutex);
        store().entries.erase(store().entries.begin()+index);
      }
      mapping_check(handle);
      auto record=static_cast<bom::Module const *>(platform::symbol(handle,"_bom_"));
      if(!name.empty() && record && record->version==bom::VERSION && record->fullname && name!=record->fullname)
      {
        auto failure="cannot load " + requested + ": module name " + record->fullname + " differs from stated name " + name;
        mapping_failed(handle,failure);
        throw DynloadError(failure);
      }
      return handle;
    }
    // The open's reference is transferred immediately, before even _bom_.
    { std::lock_guard<std::mutex> lock(store().mutex); store().entries[index].handle=handle; }
    try
    {
      auto record=static_cast<bom::Module const *>(platform::symbol(handle,"_bom_"));
      if(!record) throw DynloadError("no symbol _bom_ in " + requested);
      if(record->version!=bom::VERSION)
        throw DynloadError("cannot load " + requested + ": its bill of materials has layout version " +
            std::to_string(record->version) + ", and this runtime reads version " +
            std::to_string(bom::VERSION) + ".  Compile the module again.");
      if(!record->fullname || !*record->fullname)
        throw DynloadError("cannot load " + requested + ": the module has no name");
      if(name.empty())
      {
        name=record->fullname;
        std::lock_guard<std::mutex> lock(store().mutex);
        auto & e=store().entries[index]; e.name=name;
        e.first=std::none_of(store().entries.begin(),store().entries.begin()+index,
            [&](auto const & prior){return prior.name==name;});
      }
      check_name(name);
      if(name!=record->fullname)
        throw DynloadError("cannot load " + requested + ": module name " + record->fullname + " differs from stated name " + name);
    }
    catch(std::exception const & e) { mapping_failed(handle,e.what()); throw; }
    return handle;
  }
}
