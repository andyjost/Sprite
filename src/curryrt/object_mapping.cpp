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
#include <list>
#include <iostream>
#include <map>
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
      // Only header/data blocks are retained for inspection; executable code
      // is hashed directly from the stream and discarded.
      std::map<size_t, std::vector<unsigned char>> blocks;
      explicit File(std::string const & path)
      {
        auto read_start=std::chrono::steady_clock::now();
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
        facts.read_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-read_start).count();
        ObjectDigest digest;
        unsigned char buffer[65536];
        std::vector<std::pair<uint64_t,uint64_t>> ranges;
        bool keep_all=false;
        for(;;)
        {
          auto start=std::chrono::steady_clock::now();
          auto n=std::fread(buffer,1,sizeof(buffer),raw);
          facts.read_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
          if(!n) break;
          start=std::chrono::steady_clock::now();
          digest.update(buffer,n);
          facts.digest_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
          start=std::chrono::steady_clock::now();
          if(!facts.size)
          {
            blocks[0]={buffer,buffer+n};
            // Inspect the file headers from the first block, before streaming
            // the rest. ELF names/BOM data and PE exports are in data segments.
            try
            {
              if(number(0,4)==0x464c457f)
              {
                bool wide=number(4,1)==2, little=number(5,1)==1;
                auto e=[&](size_t p,unsigned w){return number(p,w,little);};
                auto ph=e(wide?32:28,wide?8:4), stride=e(wide?54:42,2), count=e(wide?56:44,2);
                for(size_t i=0;i<count;++i)
                {
                  auto p=ph+i*stride;
                  auto flags=e(p+(wide?4:24),4);
                  if(e(p,4)==1 && !(flags&1))
                  {
                    auto offset=e(p+(wide?8:4),wide?8:4);
                    ranges.emplace_back(offset,offset+e(p+(wide?32:16),wide?8:4));
                  }
                }
              }
              else if(number(0,2)==0x5a4d)
              {
                auto nt=number(0x3c,4), opt=nt+24, count=number(nt+6,2), size=number(nt+20,2);
                for(size_t i=0;i<count;++i)
                {
                  auto p=opt+size+i*40;
                  if(!(number(p+36,4)&0x20000000))
                  {
                    auto offset=number(p+20,4);
                    ranges.emplace_back(offset,offset+number(p+16,4));
                  }
                }
              }
              else if(number(0,4)==0xfeedfacf || number(0,4)==0xcffaedfe)
                ranges.emplace_back(0,32+number(20,4,number(0,4)==0xfeedfacf));
            }
            catch(std::out_of_range const &) { keep_all=true; }
          }
          else if(keep_all || std::any_of(ranges.begin(),ranges.end(),[&](auto range) {
              return facts.size<range.second && facts.size+n>range.first;
            })) blocks[facts.size]={buffer,buffer+n};
          facts.size+=n;
          facts.inspect_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
        }
        if(std::ferror(raw)) { blocks.clear(); facts.sha256.clear(); return; }
        // Identity and digest come from this same stream, once. They do not
        // certify bytes mapped after a concurrent publication (issue #361).
        auto start=std::chrono::steady_clock::now();
        facts.sha256=digest.finish();
        facts.digest_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
      }
      unsigned char byte(size_t offset) const
      {
        auto i=blocks.upper_bound(offset);
        if(i==blocks.begin()) throw std::out_of_range("object header");
        --i;
        if(offset-i->first>=i->second.size()) throw std::out_of_range("object header");
        return i->second[offset-i->first];
      }
      uint64_t number(size_t offset, unsigned width, bool little=true) const
      {
        uint64_t n=0;
        for(unsigned i=0;i<width;++i)
          n=(n<<8)|byte(offset+(little ? width-1-i : i));
        return n;
      }
      std::string string(size_t offset) const
      {
        std::string result;
        while(auto c=byte(offset++)) result+=char(c);
        return result;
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
          for(size_t p=dynamic; dynamic && p<dynamic+length; p+=wide?16:8)
          {
            auto tag=e(p,wide?8:4), value=e(p+(wide?8:4),wide?8:4);
            if(!tag) break;
            if(tag==5) strings=value;
            if(tag==14) own=value;
          }
          for(auto s: segments)
            if(strings>=s.address && strings-s.address<s.size)
            {
              auto base=s.offset+strings-s.address;
              if(own) out.own=module_name(f.string(base+own));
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
            if(cmd==0xd) out.own=module_name(f.string(p+e(p+8,4)));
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
              break;
            }
        }
      }
      catch(std::out_of_range const &) {}
      return out;
    }

    struct Entry : ObjectMapping
    {
      size_t owners = 0;
      uint64_t order = 0;
      bool pinned = false;
    };
    struct Store
    {
      std::mutex mutex; // Leaf; every public entry first takes HeapScope.
      std::string inventory_error;
      uint64_t next_order = 0;
      std::list<Entry> entries;
      std::unordered_map<std::string, std::vector<Entry *>> names;
      std::unordered_map<void *, Entry *> handles;
      std::unordered_map<Entry *, std::list<Entry>::iterator> positions;
    };
    Store & store() { static auto * s=new Store; return *s; }
    std::string refusal(ObjectMapping const & entry)
    {
      return "Cannot load compiled object for module '" + entry.name +
          "': the first load of its compiled object failed after the object was mapped: '" +
          entry.failure + "'. Start a new process.";
    }
    void check_name_locked(std::string const & name)
    {
      if(name.empty()) return;
      auto found=store().names.find(name);
      if(found!=store().names.end())
        for(auto e: found->second)
          if(e->state=="uncertain") throw MappingRefusal(refusal(*e));
    }
    void check_name(std::string const & name)
    {
      std::lock_guard<std::mutex> lock(store().mutex);
      check_name_locked(name);
    }
    void name_entry(Entry & e, std::string const & name)
    {
      auto & old=store().names[e.name];
      old.erase(std::remove(old.begin(),old.end(),&e),old.end());
      if(old.empty()) store().names.erase(e.name);
      else old.front()->first=true;
      e.name=name;
      auto & entries=store().names[name];
      auto position=std::lower_bound(entries.begin(),entries.end(),e.order,
          [](Entry const * prior, uint64_t order) { return prior->order<order; });
      e.first=position==entries.begin();
      if(e.first && !entries.empty()) entries.front()->first=false;
      entries.insert(position,&e);
    }
    Entry * append(ObjectMapping facts, std::string const & name,
                  std::string const & requested, std::string const & path, void * handle)
    {
      facts.requested_path=requested; facts.load_path=path; facts.handle=handle;
      std::lock_guard<std::mutex> lock(store().mutex);
      store().entries.emplace_back();
      auto & e=store().entries.back();
      e.order=store().next_order++;
      store().positions[&e]=std::prev(store().entries.end());
      static_cast<ObjectMapping &>(e)=std::move(facts);
      name_entry(e,name);
      if(handle) store().handles[handle]=&e;
      return &e;
    }
    void discard(Entry * entry)
    {
      std::lock_guard<std::mutex> lock(store().mutex);
      auto & named=store().names[entry->name];
      named.erase(std::remove(named.begin(),named.end(),entry),named.end());
      if(named.empty()) store().names.erase(entry->name);
      else named.front()->first=true;
      auto position=store().positions.at(entry);
      store().positions.erase(entry);
      store().entries.erase(position);
    }
    bool recorded(void * handle)
    {
      std::lock_guard<std::mutex> lock(store().mutex);
      return store().handles.count(handle);
    }
    void attach(Entry * entry, void * handle)
    {
      std::lock_guard<std::mutex> lock(store().mutex);
      entry->handle=handle;
      store().handles[handle]=entry;
    }
    double inventory()
    {
      auto start=std::chrono::steady_clock::now();
      double evidence_seconds=0;
      // No record mutex across enumeration, symbol lookup, or loader calls.
      // NOLOAD does not replay dependency search or create a mapping.
      // Recorded handles skip inspection. Non-Curry images are re-probed:
      // foreign unloads can recycle their handles between snapshots.
      std::string error;
      auto images=platform::mapped_images(&error);
      {
        std::lock_guard<std::mutex> lock(store().mutex);
        store().inventory_error=std::move(error);
      }
      for(auto const & path: images)
      {
        if(path.empty()) continue;
        auto handle=platform::retain_loaded(path);
        if(!handle) continue; // A foreign unload raced the snapshot.
        if(recorded(handle)) { platform::unload(handle,nullptr); continue; }
        auto record=static_cast<bom::Module const *>(platform::symbol(handle,"_bom_"));
        if(!record) { platform::unload(handle,nullptr); continue; }
        auto actual=platform::path_of_object_holding(record);
        // dlsym also searches dependencies: retain the image that owns _bom_.
        auto own=platform::retain_loaded(actual);
        platform::unload(handle,nullptr);
        if(!own) continue;
        if(recorded(own)) { platform::unload(own,nullptr); continue; }
        File file(actual);
        auto inspect_start=std::chrono::steady_clock::now();
        auto name=inspect(file).own;
        file.facts.inspect_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-inspect_start).count();
        evidence_seconds+=file.facts.read_seconds+file.facts.inspect_seconds+file.facts.digest_seconds;
        if(record->version==bom::VERSION && record->fullname) name=record->fullname;
        file.facts.found_mapped=true;
        file.facts.evidence_after_mapping=true;
        file.facts.state="found";
        auto e=append(file.facts,name,actual,actual,own);
        e->pinned=true;
      }
      return std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count()-evidence_seconds;
    }
    void validate(void * handle, std::string const & requested, std::string name)
    {
      mapping_check(handle);
      try
      {
        auto record=static_cast<bom::Module const *>(platform::symbol(handle,"_bom_"));
        if(!record) throw DynloadError("no symbol _bom_ in " + requested);
        if(record->version!=bom::VERSION)
          throw DynloadError("cannot load " + requested + ": its bill of materials has layout version " +
              std::to_string(record->version) + ", and this runtime reads version " +
              std::to_string(bom::VERSION) + ".  Compile the module again.");
        if(!record->fullname)
          throw DynloadError("cannot load " + requested + ": the module has no name");
        if(name.empty())
        {
          name=record->fullname;
          std::lock_guard<std::mutex> lock(store().mutex);
          auto & e=*store().handles.at(handle);
          if(e.name!=name) name_entry(e,name);
        }
        check_name(name);
        if(name!=record->fullname)
          throw DynloadError("cannot load " + requested + ": module name " + record->fullname + " differs from stated name " + name);
      }
      catch(std::exception const & e) { mapping_failed(handle,e.what()); throw; }
    }
  }

  namespace { thread_local bool adoption_failure=false; }
  void mapping_test_adoption_failure(bool enabled) { adoption_failure=enabled; }
  void mapping_adoption_checkpoint()
  {
    if(adoption_failure)
    {
      adoption_failure=false;
      throw DynloadError("injected failure after adoption steps");
    }
  }
  std::string mapping_inventory_error()
  {
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    return store().inventory_error;
  }
  void mapping_preflight(std::string const & name) { HeapScope heap; check_name(name); }
  void mapping_rethrow_refusal(std::string const & text)
  {
    HeapScope heap;
    std::string prefix="Cannot load compiled object for module '";
    if(text.compare(0,prefix.size(),prefix)!=0) return;
    auto end=text.find("':",prefix.size());
    if(end==std::string::npos) return;
    std::lock_guard<std::mutex> lock(store().mutex);
    auto found=store().names.find(text.substr(prefix.size(),end-prefix.size()));
    if(found!=store().names.end())
      for(auto e: found->second)
        if(e->state=="uncertain" && refusal(*e)==text) throw MappingRefusal(text);
  }
  ObjectMapping object_file_digest(std::string const & path) { return File(path).facts; }

  std::vector<ObjectMapping> object_mappings(std::string const & name)
  {
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    std::vector<ObjectMapping> out;
    if(name.empty())
      for(auto const & e: store().entries) out.push_back(e);
    else
    {
      auto found=store().names.find(name);
      if(found!=store().names.end())
        for(auto e: found->second) out.push_back(*e);
    }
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
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    auto found=store().handles.find(handle);
    if(found==store().handles.end()) throw DynloadError("compiled object has no mapping record");
    if(found->second->state=="uncertain") throw MappingRefusal(refusal(*found->second));
    check_name_locked(found->second->name);
  }
  void mapping_failed(void * handle, std::string const & failure)
  {
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    auto & e=*store().handles.at(handle);
    if(e.state!="uncertain") { e.state="uncertain"; e.failure=failure; }
  }
  void mapping_bound(void * handle)
  {
    HeapScope heap;
    mapping_check(handle);
    std::lock_guard<std::mutex> lock(store().mutex);
    store().handles.at(handle)->state="bound";
  }
  void mapping_acquire(void * handle)
  {
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    ++store().handles.at(handle)->owners;
  }
  void mapping_pin(void * handle)
  {
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    store().handles.at(handle)->pinned=true;
  }
  void mapping_release(void * handle)
  {
    // Finalizers in an unusable fork child must not touch inherited locks.
    if(fork_poisoned()) return;
    HeapScope heap(false);
    bool release=false;
    {
      std::lock_guard<std::mutex> lock(store().mutex);
      auto found=store().handles.find(handle);
      if(found==store().handles.end()) return;
      auto & e=*found->second;
      if(e.owners && --e.owners==0 && !e.pinned && e.state=="bound")
      {
        e.state="released";
        e.handle=nullptr;
        store().handles.erase(found);
        release=true;
      }
    }
    // The round 1 compatibility exception lives here alone.
    if(release)
    {
      std::string error;
      if(!platform::unload(handle,&error)) std::cerr << error << std::endl;
    }
  }

  void * mapping_open(std::string const & requested, std::string const & path,
                      std::string const & stated, bool * os_failed)
  {
    if(os_failed) *os_failed=false;
    auto start=std::chrono::steady_clock::now();
    HeapScope heap;
    double wait=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
    check_name(stated);
    // A foreign caller may already have mapped this very target. Discover
    // that origin before reserving an explicit open, including relative paths.
    // The actual load below still selects the handle, and is inventoried too.
    double before_inventory=inventory();
    // Even a retained full-path mapping goes through the actual load: this
    // preserves loader selection and promotion from local to global scope.
    // The no-load query only avoids hashing evidence we already retain.
    if(std::filesystem::u8path(path).is_absolute())
      if(auto queried=platform::retain_loaded(path))
      {
        bool known=recorded(queried);
        platform::unload(queried,nullptr);
        if(known)
        {
          mapping_check(queried);
          std::string error;
          auto handle=platform::load(path,&error);
          if(!handle)
          {
            inventory();
            if(os_failed) *os_failed=true;
            throw DynloadError(error);
          }
          if(recorded(handle)) platform::unload(handle,nullptr);
          else
          {
            auto actual=platform::loaded_path(handle);
            File evidence(actual);
            evidence.facts.found_mapped=true;
            evidence.facts.evidence_after_mapping=true;
            append(evidence.facts,stated,requested,actual,handle);
          }
          inventory();
          validate(handle,requested,stated);
          return handle;
        }
      }
    bool bare=!std::filesystem::u8path(path).has_parent_path();
    File file(bare ? std::string() : path);
    auto inspect_start=std::chrono::steady_clock::now();
    Names names=inspect(file);
    file.facts.inspect_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-inspect_start).count();
    file.facts.wait_seconds=wait;
    auto name=stated.empty() ? names.own : stated;
    check_name(name);
    auto entry=append(file.facts,name,requested,path,nullptr);
    std::string error;
    auto load_start=std::chrono::steady_clock::now();
    auto handle=platform::load(path,&error);
    entry->loader_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-load_start).count();
    if(!handle)
    {
      // Settle the target separately. A surviving target keeps its own
      // reservation; dependencies discovered below are merely found mapped.
      auto target=bare ? nullptr : platform::retain_loaded(path);
      if(target && !recorded(target))
      {
        attach(entry,target);
        mapping_failed(target,error);
      }
      else
      {
        if(target) platform::unload(target,nullptr);
        inventory();
        discard(entry); // The loader did not map an unrecorded target.
        if(os_failed) *os_failed=true;
        throw DynloadError(error);
      }
      inventory();
      if(os_failed) *os_failed=true;
      throw DynloadError(error);
    }
    if(recorded(handle))
    {
      platform::unload(handle,nullptr);
      discard(entry);
      entry=nullptr;
    }
    else
    {
      attach(entry,handle); // Own the loader reference before _bom_.
      if(bare)
      {
        auto actual=platform::loaded_path(handle);
        File evidence(actual);
        auto duration=entry->loader_seconds;
        std::lock_guard<std::mutex> lock(store().mutex);
        static_cast<ObjectMapping &>(*entry)=evidence.facts;
        entry->name=name; entry->requested_path=requested; entry->load_path=actual;
        entry->handle=handle; entry->first=store().names[name].front()==entry;
        entry->found_mapped=true; entry->evidence_after_mapping=true;
        entry->loader_seconds=duration; entry->wait_seconds=wait;
      }
    }
    double inventory_seconds=before_inventory+inventory();
    validate(handle,requested,name);
    if(entry)
    {
      std::lock_guard<std::mutex> lock(store().mutex);
      entry->inventory_seconds=inventory_seconds;
      entry->open_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
    }
    return handle;
  }
}
