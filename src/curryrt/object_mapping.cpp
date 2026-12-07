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
#define NOMINMAX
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
    thread_local MappingTestFault * test_fault=nullptr;
    thread_local ObjectMapping const * supplied_evidence=nullptr;
    void checkpoint(char const * point)
    {
      if(test_fault && test_fault->point==point)
        throw DynloadError(std::string("injected failure after ")+point);
    }
    struct Reference
    {
      void * handle;
      explicit Reference(void * handle): handle(handle) {}
      ~Reference() { if(handle) platform::unload(handle,nullptr); }
      void * release() { auto result=handle; handle=nullptr; return result; }
    };
    struct File
    {
      mutable ObjectMapping facts;
      mutable std::map<size_t, std::vector<unsigned char>> blocks;
      std::unique_ptr<FILE, int(*)(FILE*)> stream{nullptr, std::fclose};
      explicit File(std::string const & path, bool hash=true,
                    ObjectMapping const * supplied=nullptr)
      {
        auto start=std::chrono::steady_clock::now();
#if defined(_WIN32)
        stream.reset(_wfopen(std::filesystem::u8path(path).c_str(), L"rb"));
#else
        stream.reset(std::fopen(path.c_str(), "rb"));
#endif
        if(!stream) return;
#if defined(_WIN32)
        BY_HANDLE_FILE_INFORMATION info;
        if(GetFileInformationByHandle(reinterpret_cast<HANDLE>(_get_osfhandle(_fileno(stream.get()))), &info))
        {
          facts.identity=true;
          facts.device=info.dwVolumeSerialNumber;
          facts.inode=(uint64_t(info.nFileIndexHigh)<<32)|info.nFileIndexLow;
          facts.size=(uint64_t(info.nFileSizeHigh)<<32)|info.nFileSizeLow;
          auto ticks=(uint64_t(info.ftLastWriteTime.dwHighDateTime)<<32)|info.ftLastWriteTime.dwLowDateTime;
          facts.mtime_ns=(ticks-116444736000000000ULL)*100;
        }
#else
        struct stat info;
        if(fstat(fileno(stream.get()), &info)==0)
        {
          facts.identity=true; facts.device=info.st_dev; facts.inode=info.st_ino;
          facts.size=info.st_size;
#if defined(__APPLE__)
          facts.mtime_ns=uint64_t(info.st_mtimespec.tv_sec)*1000000000+info.st_mtimespec.tv_nsec;
#else
          facts.mtime_ns=uint64_t(info.st_mtim.tv_sec)*1000000000+info.st_mtim.tv_nsec;
#endif
        }
#endif
        facts.read_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
        if(supplied && supplied->identity && facts.identity &&
            facts.device==supplied->device && facts.inode==supplied->inode &&
            facts.size==supplied->size && facts.mtime_ns==supplied->mtime_ns &&
            supplied->sha256.size()==64)
        {
          facts.sha256=supplied->sha256;
          facts.digest_supplied=true;
        }
        else if(hash) digest();
      }
      void digest()
      {
        if(!stream || !facts.sha256.empty()) return;
        std::rewind(stream.get());
        ObjectDigest digest;
        unsigned char buffer[65536];
        for(;;)
        {
          auto start=std::chrono::steady_clock::now();
          auto n=std::fread(buffer,1,sizeof(buffer),stream.get());
          facts.read_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
          if(!n) break;
          start=std::chrono::steady_clock::now();
          digest.update(buffer,n);
          facts.digest_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
        }
        if(!std::ferror(stream.get())) facts.sha256=digest.finish();
      }
      unsigned char byte(size_t offset) const
      {
        auto base=offset/65536*65536;
        auto found=blocks.find(base);
        if(found==blocks.end())
        {
          if(!stream || offset>=facts.size) throw std::out_of_range("object header");
          auto start=std::chrono::steady_clock::now();
#if defined(_WIN32)
          if(_fseeki64(stream.get(),base,SEEK_SET)) throw std::out_of_range("object header");
#else
          if(fseeko(stream.get(),base,SEEK_SET)) throw std::out_of_range("object header");
#endif
          std::vector<unsigned char> bytes(65536);
          bytes.resize(std::fread(bytes.data(),1,bytes.size(),stream.get()));
          found=blocks.emplace(base,std::move(bytes)).first;
          facts.read_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
        }
        if(offset-base>=found->second.size()) throw std::out_of_range("object header");
        return found->second[offset-base];
      }
      uint64_t number(size_t offset, unsigned width, bool little=true) const
      {
        uint64_t n=0;
        for(unsigned i=0;i<width;++i) n=(n<<8)|byte(offset+(little ? width-1-i : i));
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

    // Only an ordinary, image-defined data export may be resolved. In
    // particular this rejects ELF IFUNCs and PE forwarded exports before
    // asking the loader for any address.
    bool defines_bom(File const & f)
    {
      try
      {
        auto n=[&](size_t p,unsigned w){return f.number(p,w);};
        if(n(0,4)==0x464c457f)
        {
          bool wide=n(4,1)==2, little=n(5,1)==1;
          auto e=[&](size_t p,unsigned w){return f.number(p,w,little);};
          auto ph=e(wide?32:28,wide?8:4), stride=e(wide?54:42,2), count=e(wide?56:44,2);
          struct Segment { uint64_t offset,address,size,flags; };
          std::vector<Segment> segments;
          uint64_t dynamic=0,length=0;
          for(size_t i=0;i<count;++i)
          {
            auto p=ph+i*stride, type=e(p,4);
            auto off=e(p+(wide?8:4),wide?8:4), addr=e(p+(wide?16:8),wide?8:4);
            auto size=e(p+(wide?32:16),wide?8:4);
            if(type==1) segments.push_back({off,addr,size,e(p+(wide?4:24),4)});
            if(type==2) { dynamic=off; length=size; }
          }
          auto offset=[&](uint64_t addr)->size_t {
            for(auto s: segments) if(addr>=s.address && addr-s.address<s.size) return s.offset+addr-s.address;
            throw std::out_of_range("ELF address");
          };
          uint64_t strings=0,symbols=0,hash=0,gnu=0,syment=wide?24:16;
          for(size_t p=dynamic; dynamic && p<dynamic+length; p+=wide?16:8)
          {
            auto tag=e(p,wide?8:4), value=e(p+(wide?8:4),wide?8:4);
            if(!tag) break;
            if(tag==5) strings=value;
            if(tag==6) symbols=value;
            if(tag==4) hash=value;
            if(tag==11) syment=value;
            if(tag==0x6ffffef5) gnu=value;
          }
          if(!strings || !symbols || !syment) return false;
          uint64_t total=0;
          if(hash) total=e(offset(hash)+4,4);
          else if(gnu)
          {
            auto h=offset(gnu), buckets=e(h,4), first=e(h+4,4), bloom=e(h+8,4);
            auto b=h+16+bloom*(wide?8:4), chains=b+4*buckets;
            total=first;
            for(size_t i=0;i<buckets;++i) total=std::max(total,e(b+4*i,4));
            if(total>=first && total)
            {
              while(!(e(chains+4*(total-first),4)&1)) ++total;
              ++total;
            }
          }
          auto table=offset(symbols), text=offset(strings);
          for(size_t i=0;i<total;++i)
          {
            auto p=table+i*syment;
            if(f.string(text+e(p,4))!="_bom_") continue;
            auto type=e(p+(wide?4:12),1)&15, section=e(p+(wide?6:14),2);
            auto addr=e(p+(wide?8:4),wide?8:4), size=e(p+(wide?16:8),wide?8:4);
            if(type!=1 || !section || size<sizeof(bom::Module)) return false;
            for(auto s: segments)
              if(!(s.flags&1) && addr>=s.address && addr-s.address<=s.size &&
                  sizeof(bom::Module)<=s.size-(addr-s.address)) return true;
            return false;
          }
        }
        else if(n(0,2)==0x5a4d)
        {
          auto nt=n(0x3c,4), opt=nt+24, count=n(nt+6,2), optsize=n(nt+20,2);
          if(n(nt,4)!=0x4550 || n(opt,2)!=0x20b) return false;
          auto offset=[&](uint64_t rva)->size_t {
            for(size_t i=0;i<count;++i)
            {
              auto s=opt+optsize+i*40, addr=n(s+12,4), size=n(s+16,4);
              if(rva>=addr && rva-addr<size) return n(s+20,4)+rva-addr;
            }
            throw std::out_of_range("PE address");
          };
          auto at=[&](uint64_t r,unsigned w){return n(offset(r),w);};
          auto exports=n(opt+112,4), length=n(opt+116,4);
          if(!exports) return false;
          auto names=at(exports+32,4), ords=at(exports+36,4), funcs=at(exports+28,4);
          for(size_t i=0;i<at(exports+24,4);++i)
            if(f.string(offset(at(names+4*i,4)))=="_bom_")
            {
              auto rva=at(funcs+4*at(ords+2*i,2),4);
              if(rva>=exports && rva-exports<length) return false;
              for(size_t j=0;j<count;++j)
              {
                auto s=opt+optsize+j*40, addr=n(s+12,4), size=n(s+16,4);
                if(!(n(s+36,4)&0x20000000) && rva>=addr && rva-addr<=size &&
                    sizeof(bom::Module)<=size-(rva-addr)) return true;
              }
              return false;
            }
        }
        else if(n(0,4)==0xfeedfacf || n(0,4)==0xcffaedfe)
        {
          bool little=n(0,4)==0xfeedfacf;
          auto e=[&](size_t p,unsigned w){return f.number(p,w,little);};
          struct Section { uint64_t addr,size,flags; };
          std::vector<Section> sections;
          uint64_t symbols=0,count=0,strings=0;
          size_t p=32;
          for(size_t i=0;i<e(16,4);++i)
          {
            auto cmd=e(p,4), size=e(p+4,4);
            if(size<8) return false;
            if(cmd==2) { symbols=e(p+8,4); count=e(p+12,4); strings=e(p+16,4); }
            if(cmd==0x19)
              for(size_t j=0;j<e(p+64,4);++j)
              {
                auto s=p+72+j*80;
                sections.push_back({e(s+32,8),e(s+40,8),e(s+64,4)});
              }
            p+=size;
          }
          for(size_t i=0;i<count;++i)
          {
            auto s=symbols+i*16;
            if(f.string(strings+e(s,4))!="__bom_") continue;
            auto type=e(s+4,1), section=e(s+5,1), addr=e(s+8,8);
            if((type&0xe)!=0xe || (type&0xe0) || !(type&1) || !section || section>sections.size()) return false;
            auto data=sections[section-1];
            return !(data.flags&0x80000400) && addr>=data.addr && addr-data.addr<=data.size &&
                sizeof(bom::Module)<=data.size-(addr-data.addr);
          }
        }
      }
      catch(std::out_of_range const &) {}
      return false;
    }

    struct Entry;
    using Handles = std::map<void *, Entry *>;
    struct Entry : ObjectMapping
    {
      uint64_t order = 0;
      Handles::node_type handle_node;
      bool declined = false;
    };
    struct Store
    {
      std::mutex mutex; // Leaf; every public entry first takes HeapScope.
      std::string inventory_error;
      std::unordered_map<std::string, std::pair<uintptr_t,uint64_t>> seen;
      uint64_t next_order = 0;
      std::list<Entry> entries;
      std::unordered_map<std::string, std::vector<Entry *>> names;
      Handles handles;
      std::unordered_map<Entry *, std::list<Entry>::iterator> positions;
    };
    Store & store() { static auto * s=new Store; return *s; }
    Entry * first_entry(std::string const & name)
    {
      auto found=store().names.find(name);
      return found==store().names.end() || found->second.empty() ? nullptr : found->second.front();
    }
    std::string conflict(std::string const & name)
    {
      return "Cannot load compiled object for module '"+name+
          "': this process already mapped a different object for that name. Start a new process; curry.reset() does not unload compiled objects.";
    }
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
      if(e.name==name) return;
      std::string replacement=name;
      auto inserted=store().names.try_emplace(name);
      auto & entries=inserted.first->second;
      auto position=std::lower_bound(entries.begin(),entries.end(),e.order,
          [](Entry const * prior, uint64_t order) { return prior->order<order; });
      bool first=position==entries.begin();
      try { entries.insert(position,&e); }
      catch(...)
      {
        if(inserted.second) store().names.erase(inserted.first);
        throw;
      }
      // Everything after insertion is non-allocating: either both indexes
      // describe the new name, or neither has changed on an exception.
      auto old=store().names.find(e.name);
      auto & prior=old->second;
      prior.erase(std::remove(prior.begin(),prior.end(),&e),prior.end());
      if(prior.empty()) store().names.erase(old);
      else prior.front()->first=true;
      if(first && entries.size()>1) entries[1]->first=false;
      e.first=first;
      e.name.swap(replacement);
    }
    Entry * append(ObjectMapping facts, std::string const & name,
                  std::string const & requested, std::string const & path, void * handle)
    {
      facts.name=name; facts.requested_path=requested; facts.load_path=path; facts.handle=handle;
      std::lock_guard<std::mutex> lock(store().mutex);
      store().entries.emplace_back();
      auto position=std::prev(store().entries.end());
      auto & e=*position;
      static_cast<ObjectMapping &>(e)=std::move(facts);
      try
      {
        auto & named=store().names[name];
        e.first=named.empty();
        e.order=store().next_order;
        named.push_back(&e);
        store().positions.emplace(&e,position);
        Handles temporary;
        temporary.emplace(handle,&e);
        e.handle_node=temporary.extract(handle);
        if(handle) store().handles.insert(std::move(e.handle_node));
        checkpoint("insertion");
      }
      catch(...)
      {
        if(handle) store().handles.erase(handle);
        store().positions.erase(&e);
        auto found=store().names.find(name);
        if(found!=store().names.end())
        {
          auto & named=found->second;
          named.erase(std::remove(named.begin(),named.end(),&e),named.end());
          if(named.empty()) store().names.erase(found);
        }
        store().entries.erase(position);
        throw;
      }
      ++store().next_order;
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
      entry->handle_node.key()=handle;
      store().handles.insert(std::move(entry->handle_node));
      entry->handle=handle;
    }
    double inventory()
    {
      auto start=std::chrono::steady_clock::now();
      double evidence_seconds=0;
      std::string error;
      auto images=platform::image_inventory(&error);
      store().inventory_error=std::move(error);
      for(auto const & image: images)
      {
        auto const & path=image.path;
        if(path.empty()) continue;
        auto token=std::make_pair(image.address,image.generation);
        auto seen=store().seen.find(path);
        if(seen!=store().seen.end() && seen->second==token) continue;
        // Inspect file exports before resolving any symbol. Foreign images
        // are inspected without hashing their entire executable contents.
        File file(path,false);
        auto accepted=defines_bom(file);
        if(!accepted) { store().seen[path]=token; continue; }
        Reference own(platform::retain_loaded(path));
        if(!own.handle) continue;
        checkpoint("retain");
        if(!recorded(own.handle))
        {
          auto record=static_cast<bom::Module const *>(platform::symbol(own.handle,"_bom_"));
#if defined(__APPLE__)
          // The dyld inventory obtains this path from the image header with
          // dladdr. Comparing the export's owner uses the same image identity
          // without loaded_path's scan and retain of every loaded image.
          if(!record || platform::path_of_object_holding(record)!=path)
#else
          if(!record || platform::path_of_object_holding(record)!=platform::loaded_path(own.handle))
#endif
            continue;
          // The export inspection proves the data extent. Its resolved
          // address must also belong to the retained image.
          if(platform::path_of_object_holding(reinterpret_cast<char const *>(record)+sizeof(*record)-1)
              !=platform::path_of_object_holding(record)) continue;
          auto name=inspect(file).own;
          if(record->version==bom::VERSION && record->fullname) name=record->fullname;
          file.digest();
          evidence_seconds+=file.facts.read_seconds+file.facts.digest_seconds;
          file.facts.found_mapped=true; file.facts.evidence_after_mapping=true;
          file.facts.state="found";
          auto e=append(file.facts,name,path,path,own.handle);
          own.release();
        }
        store().seen[path]=token;
      }
      return std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count()-evidence_seconds;
    }
    void validate(void * handle, std::string const & requested, std::string name)
    {
      {
        std::lock_guard<std::mutex> lock(store().mutex);
        auto & entry=*store().handles.at(handle);
        if(entry.name.empty() && !name.empty()) name_entry(entry,name);
      }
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

  MappingTestFault::MappingTestFault(std::string point)
    : point(std::move(point)), previous(test_fault) { test_fault=this; }
  MappingTestFault::~MappingTestFault() { test_fault=previous; }
  void mapping_adoption_checkpoint() { checkpoint("adoption steps"); }
  std::string mapping_inventory_error()
  {
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    return store().inventory_error;
  }
  void mapping_preflight(std::string const & name) { HeapScope heap; check_name(name); }
  bool mapping_is_refusal(std::string const & text)
  {
    HeapScope heap;
    std::string prefix="Cannot load compiled object for module '";
    if(text.compare(0,prefix.size(),prefix)!=0) return false;
    auto end=text.find("':",prefix.size());
    if(end==std::string::npos) return false;
    std::lock_guard<std::mutex> lock(store().mutex);
    auto found=store().names.find(text.substr(prefix.size(),end-prefix.size()));
    if(found!=store().names.end())
      for(auto e: found->second)
        if((e->state=="uncertain" && refusal(*e)==text) || (e->declined && conflict(e->name)==text)) return true;
    return false;
  }
  void mapping_rethrow_refusal(std::string const & text)
  {
    if(mapping_is_refusal(text)) throw MappingRefusal(text);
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
  MappingEvidence::MappingEvidence(ObjectMapping const & facts)
    : facts(facts), previous(supplied_evidence) { supplied_evidence=&this->facts; }
  MappingEvidence::~MappingEvidence() { supplied_evidence=previous; }
  void mapping_conflict(std::string const & name)
  {
    HeapScope heap;
    std::lock_guard<std::mutex> lock(store().mutex);
    check_name_locked(name);
    auto entry=first_entry(name);
    if(!entry) throw DynloadError("compiled object has no mapping record");
    entry->declined=true;
    throw MappingRefusal(conflict(name));
  }
  bool mapping_taken(std::string const & name)
  {
    HeapScope heap;
    inventory();
    std::lock_guard<std::mutex> lock(store().mutex);
    return first_entry(name)!=nullptr;
  }
  void mapping_require(std::string const & name, std::string const & path)
  {
    HeapScope heap;
    inventory();
    check_name(name);
    auto entry=first_entry(name);
    if(!entry) return;
    File file(path,true,supplied_evidence);
    if(file.facts.sha256.empty() || file.facts.sha256!=entry->sha256 || file.facts.size!=entry->size)
      mapping_conflict(name);
  }

  void * mapping_open(std::string const & requested, std::string const & path,
                      std::string const & stated, bool * os_failed)
  {
    if(os_failed) *os_failed=false;
    auto start=std::chrono::steady_clock::now();
    HeapScope heap;
    auto wait=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
    check_name(stated);
    auto before_inventory=inventory();
    bool bare=!std::filesystem::u8path(path).has_parent_path();
    // A bare name already in the loader has a discoverable selected file.
    // Never substitute a guessed search path for the loader's first request.
    std::string evidence_path=bare ? std::string() : path;
    if(bare)
    {
      Reference known(platform::retain_loaded(path));
      if(known.handle) evidence_path=platform::loaded_path(known.handle);
    }
    File file(evidence_path,true,supplied_evidence);
    auto name=stated.empty() ? inspect(file).own : stated;
    if(name.empty()) throw DynloadError("Cannot load compiled object without a module name: state the name before opening the object.");
    check_name(name);
    if(auto prior=first_entry(name))
    {
      if(file.facts.sha256.empty() || file.facts.sha256!=prior->sha256 || file.facts.size!=prior->size)
        mapping_conflict(name);
      if(!prior->handle) throw DynloadError("compiled object is still opening for module '"+name+"'");
      validate(prior->handle,requested,name);
      return prior->handle;
    }
    file.facts.wait_seconds=wait;
    auto entry=append(file.facts,name,requested,path,nullptr);
    std::string error;
    auto load_start=std::chrono::steady_clock::now();
    Reference opened(platform::load(path,&error));
    entry->loader_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-load_start).count();
    if(!opened.handle)
    {
      Reference target(bare ? nullptr : platform::retain_loaded(path));
      if(target.handle && !recorded(target.handle))
      {
        try { attach(entry,target.handle); }
        catch(...) { discard(entry); throw; }
        mapping_failed(target.release(),error);
      }
      else discard(entry);
      inventory();
      if(os_failed) *os_failed=true;
      throw DynloadError(error);
    }
    auto handle=opened.handle;
    if(recorded(handle))
    {
      discard(entry);
      entry=nullptr;
    }
    else
    {
      try { attach(entry,handle); }
      catch(...) { discard(entry); throw; }
      opened.release(); // The record owns the reference, including on failure.
    }
    try
    {
      checkpoint("attachment");
      if(entry && bare)
      {
        auto actual=platform::loaded_path(handle);
        File evidence(actual);
        entry->load_path=actual;
        entry->sha256=evidence.facts.sha256; entry->size=evidence.facts.size;
        entry->identity=evidence.facts.identity; entry->device=evidence.facts.device;
        entry->inode=evidence.facts.inode; entry->mtime_ns=evidence.facts.mtime_ns;
        entry->found_mapped=true; entry->evidence_after_mapping=true;
      }
      auto inventory_seconds=before_inventory+inventory();
      validate(handle,requested,name);
      if(entry)
      {
        entry->inventory_seconds=inventory_seconds;
        entry->open_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
      }
      return handle;
    }
    catch(std::exception const & e) { mapping_failed(handle,e.what()); throw; }
    catch(...) { mapping_failed(handle,"unknown failure after attachment"); throw; }
  }
}
