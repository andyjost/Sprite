#include "curryrt/object_mapping.hpp"
#include "curryrt/object_digest.hpp"
#include "curryrt/bom.hpp"
#include "curryrt/evaluation.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/platform.hpp"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <memory>
#include <list>
#include <map>
#include <mutex>
#include <stdexcept>
#include <unordered_map>
#if defined(_WIN32)
#include <io.h>
#else
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace curryrt
{
  namespace
  {
    thread_local std::vector<std::weak_ptr<std::string>> test_faults;
    void checkpoint(char const * point)
    {
      while(!test_faults.empty() && test_faults.back().expired()) test_faults.pop_back();
      if(!test_faults.empty())
        if(auto fault=test_faults.back().lock())
          if(*fault==point) throw DynloadError(std::string("injected failure after ")+point);
    }
    struct Reference
    {
      void * handle;
      explicit Reference(void * handle): handle(handle) {}
      ~Reference() { if(handle) platform::unload(handle,nullptr); }
      void * release() { auto result=handle; handle=nullptr; return result; }
    };
    struct Counters
    {
      std::atomic<uint64_t> bytes_read{0}, bytes_hashed{0}, opens{0}, stats{0};
      std::atomic<uint64_t> inspect_ns{0}, digest_ns{0}, read_ns{0}, lock_ns{0}, wait_ns{0};
    };
    Counters & counters() { static Counters value; return value; }
    struct File
    {
      mutable ObjectMapping facts;
      mutable std::map<size_t, std::vector<unsigned char>> blocks;
      std::unique_ptr<FILE, int(*)(FILE*)> stream{nullptr, std::fclose};
      explicit File(std::string const & path, bool hash=true,
                    std::string const & supplied="", intptr_t descriptor=-1)
      {
        auto start=std::chrono::steady_clock::now();
#if defined(_WIN32)
        stream.reset(_wfopen(std::filesystem::u8path(path).c_str(), L"rb"));
#else
        stream.reset(std::fopen(path.c_str(), "rb"));
#endif
        facts.file_opens=1;
        if(!stream) return;
#if defined(_WIN32)
        auto own=platform::file_identity(_get_osfhandle(_fileno(stream.get())));
#else
        auto own=platform::file_identity(fileno(stream.get()));
#endif
        facts.file_opens=1; facts.file_stats=1;
        facts.identity=own.valid; facts.device=own.device; facts.inode=own.inode;
        facts.size=own.size; facts.mtime_ns=own.mtime;
        facts.read_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
        if(descriptor!=-1) ++facts.file_stats;
        if(descriptor!=-1 && supplied.size()==64 && own==platform::file_identity(descriptor))
        {
          facts.sha256=supplied;
          facts.digest_supplied=true;
        }
        else if(hash) digest();
      }
      ~File()
      {
        auto & c=counters();
        c.bytes_read+=facts.bytes_read; c.bytes_hashed+=facts.bytes_hashed;
        c.opens+=facts.file_opens; c.stats+=facts.file_stats;
        c.inspect_ns+=uint64_t(facts.inspect_seconds*1e9);
        c.digest_ns+=uint64_t(facts.digest_seconds*1e9);
        c.read_ns+=uint64_t(facts.read_seconds*1e9);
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
          facts.bytes_read+=n; facts.bytes_hashed+=n;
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
          facts.bytes_read+=bytes.size();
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
      struct Timer
      {
        ObjectMapping & facts;
        std::chrono::steady_clock::time_point start=std::chrono::steady_clock::now();
        ~Timer() { facts.inspect_seconds+=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count(); }
      } timer{f.facts};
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
          size_t lo=0, hi=count;
          while(lo<hi)
          {
            auto mid=lo+(hi-lo)/2;
            auto symbol=f.string(offset(at(names+4*mid,4)));
            if(symbol<"_bom_") lo=mid+1;
            else hi=mid;
          }
          if(lo<count && f.string(offset(at(names+4*lo,4)))=="_bom_")
          {
            auto record=at(funcs+4*at(ords+2*lo,2),4);
            auto length=n(opt+116,4);
            if(record>=exports && record-exports<length) return out;
            if(at(record,4)!=bom::VERSION) return out;
            auto fullname=at(record+8,8);
            if(fullname) out.own=f.string(offset(fullname-base));
          }
        }
      }
      catch(std::out_of_range const &) {}
      return out;
    }

    struct Entry;
    using Handles = std::map<void *, Entry *>;
    struct Entry : ObjectMapping
    {
      Handles::node_type handle_node;
      bool declined = false;
    };
    struct Store
    {
      std::mutex mutex; // Leaf; every public entry first takes HeapScope.
      std::list<Entry> entries;
      std::unordered_map<std::string, std::vector<Entry *>> names;
      Handles handles;
      std::unordered_map<Entry *, std::list<Entry>::iterator> positions;
    };
    Store & store() { static auto * s=new Store; return *s; }
    struct RecordLock
    {
      std::chrono::steady_clock::time_point start=std::chrono::steady_clock::now(), acquired;
      RecordLock()
      {
        store().mutex.lock();
        acquired=std::chrono::steady_clock::now();
        counters().wait_ns+=std::chrono::duration_cast<std::chrono::nanoseconds>(acquired-start).count();
      }
      ~RecordLock()
      {
        auto held=std::chrono::steady_clock::now()-acquired;
        store().mutex.unlock();
        counters().lock_ns+=std::chrono::duration_cast<std::chrono::nanoseconds>(held).count();
      }
    };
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
      RecordLock lock;
      check_name_locked(name);
    }
    Entry * append(ObjectMapping facts, std::string const & name,
                  std::string const & requested, std::string const & path, void * handle)
    {
      facts.name=name; facts.requested_path=requested; facts.load_path=path; facts.handle=handle;
      RecordLock lock;
      store().entries.emplace_back();
      auto position=std::prev(store().entries.end());
      auto & e=*position;
      static_cast<ObjectMapping &>(e)=std::move(facts);
      try
      {
        auto & named=store().names[name];
        e.first=named.empty();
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
      return &e;
    }
    void discard(Entry * entry)
    {
      RecordLock lock;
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
      RecordLock lock;
      return store().handles.count(handle);
    }
    void attach(Entry * entry, void * handle)
    {
      RecordLock lock;
      entry->handle_node.key()=handle;
      store().handles.insert(std::move(entry->handle_node));
      entry->handle=handle;
    }
    void validate(void * handle, std::string const & requested, std::string const & name)
    {
      mapping_check(handle);
      {
        RecordLock lock;
        if(store().handles.at(handle)->state=="bound") return;
      }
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
        check_name(name);
        if(name!=record->fullname)
          throw DynloadError("cannot load " + requested + ": module name " + record->fullname + " differs from stated name " + name);
      }
      catch(std::exception const & e) { mapping_failed(handle,e.what()); throw; }
    }
  }

  MappingTestFault::MappingTestFault(std::string point)
    : token(std::make_shared<std::string>(std::move(point))), thread(std::this_thread::get_id())
    { test_faults.push_back(token); }
  MappingTestFault::~MappingTestFault() = default;
  void MappingTestFault::check_thread() const
  {
    if(thread!=std::this_thread::get_id()) throw std::runtime_error("mapping fault must exit on its entering thread");
  }
  void mapping_adoption_checkpoint() { checkpoint("adoption steps"); }
  void mapping_preflight(std::string const & name) { HeapScope heap; check_name(name); }
  bool mapping_is_refusal(std::string const & text)
  {
    HeapScope heap;
    std::string prefix="Cannot load compiled object for module '";
    if(text.compare(0,prefix.size(),prefix)!=0) return false;
    auto end=text.find("':",prefix.size());
    if(end==std::string::npos) return false;
    RecordLock lock;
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
  ObjectMapping mapping_counters()
  {
    auto & c=counters();
    ObjectMapping out;
    out.bytes_read=c.bytes_read; out.bytes_hashed=c.bytes_hashed;
    out.file_opens=c.opens; out.file_stats=c.stats;
    out.inspect_seconds=c.inspect_ns*1e-9; out.digest_seconds=c.digest_ns*1e-9;
    out.read_seconds=c.read_ns*1e-9; out.lock_seconds=c.lock_ns*1e-9;
    out.wait_seconds=c.wait_ns*1e-9;
    return out;
  }
  ObjectMapping object_file_digest(std::string const & path) { return File(path).facts; }

  std::vector<ObjectMapping> object_mappings(std::string const & name)
  {
    HeapScope heap;
    RecordLock lock;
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
    RecordLock lock;
    auto found=store().handles.find(handle);
    if(found==store().handles.end()) throw DynloadError("compiled object has no mapping record");
    if(found->second->state=="uncertain") throw MappingRefusal(refusal(*found->second));
    check_name_locked(found->second->name);
  }
  void mapping_failed(void * handle, std::string const & failure)
  {
    HeapScope heap;
    RecordLock lock;
    auto & e=*store().handles.at(handle);
    if(e.state=="opening") { e.state="uncertain"; e.failure=failure; }
  }
  void mapping_bound(void * handle)
  {
    HeapScope heap;
    mapping_check(handle);
    RecordLock lock;
    store().handles.at(handle)->state="bound";
  }
  void mapping_conflict(std::string const & name)
  {
    HeapScope heap;
    RecordLock lock;
    check_name_locked(name);
    auto entry=first_entry(name);
    if(!entry) throw DynloadError("compiled object has no mapping record");
    entry->declined=true;
    throw MappingRefusal(conflict(name));
  }
  bool mapping_taken(std::string const & name)
  {
    HeapScope heap;
    RecordLock lock;
    return first_entry(name)!=nullptr;
  }
  void mapping_require(std::string const & name, std::string const & path,
                       std::string const & recipe)
  {
    HeapScope heap;
    check_name(name);
    auto entry=first_entry(name);
    if(!entry) return;
    if(!recipe.empty() && recipe==entry->recipe) return;
    File file(path);
    if(file.facts.sha256.empty() || file.facts.sha256!=entry->sha256 || file.facts.size!=entry->size)
      mapping_conflict(name);
  }

  void * mapping_open(std::string const & requested, std::string const & path,
                      std::string const & stated, bool * os_failed,
                      std::string const & digest, intptr_t descriptor,
                      std::string const & recipe)
  {
    ForkWork work;
    HeapScope heap;
    if(os_failed) *os_failed=false;
    auto start=std::chrono::steady_clock::now();
    bool bare=!std::filesystem::u8path(path).has_parent_path();
    std::string evidence_path=bare ? std::string() : path;
    if(bare)
    {
      Reference known(platform::retain_loaded(path));
      if(known.handle) evidence_path=platform::loaded_path(known.handle);
    }
    File file(evidence_path,true,digest,descriptor);
    auto own=inspect(file).own;
    if(!stated.empty() && !own.empty() && stated!=own)
      throw DynloadError("cannot load " + requested + ": module name " + own + " differs from stated name " + stated);
    auto name=stated.empty() ? own : stated;
    if(name.empty()) throw DynloadError("Cannot load compiled object without a module name: state the name before opening the object.");
    check_name(name);
    if(auto prior=first_entry(name))
    {
      if(!((!file.facts.sha256.empty() && file.facts.sha256==prior->sha256 && file.facts.size==prior->size) ||
           (!recipe.empty() && recipe==prior->recipe))) mapping_conflict(name);
      // Other openers serialize on the heap. Only initializer re-entry can
      // reach an unfinished open, including after the handle is attached.
      if(prior->state=="opening") throw DynloadError("compiled object is still opening for module '"+name+"'");
      validate(prior->handle,requested,name);
      return prior->handle;
    }
    file.facts.recipe=recipe;
    Entry * entry=append(file.facts,name,requested,evidence_path,nullptr);
    struct Reservation
    {
      Entry * entry;
      ~Reservation() { if(entry && !entry->handle) discard(entry); }
    } reservation{entry};
    std::string error;
    auto load_start=std::chrono::steady_clock::now();
    checkpoint("loader error");
    Reference opened(platform::load(path,&error));
    auto loader_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-load_start).count();
    if(!opened.handle)
    {
      if(os_failed) *os_failed=true;
      throw DynloadError(error);
    }
    auto handle=opened.handle;
    if(recorded(handle))
    {
      discard(entry);
      reservation.entry=entry=nullptr;
    }
    else
    {
      attach(entry,handle);
      opened.release();
    }
    try
    {
      checkpoint("attachment");
      if(entry && bare && !file.facts.identity)
      {
        // Preserve the first OS search when there was no inspectable path.
        // A later request has this selected file available for inspection.
        auto actual=platform::loaded_path(handle);
        File evidence(actual);
        entry->load_path=actual;
        entry->sha256=evidence.facts.sha256; entry->size=evidence.facts.size;
        entry->identity=evidence.facts.identity; entry->device=evidence.facts.device;
        entry->inode=evidence.facts.inode; entry->mtime_ns=evidence.facts.mtime_ns;
        entry->bytes_read+=evidence.facts.bytes_read;
        entry->bytes_hashed+=evidence.facts.bytes_hashed;
        entry->file_opens+=evidence.facts.file_opens;
        entry->file_stats+=evidence.facts.file_stats;
        entry->read_seconds+=evidence.facts.read_seconds;
        entry->digest_seconds+=evidence.facts.digest_seconds;
      }
      validate(handle,requested,name);
      if(entry)
      {
        entry->loader_seconds=loader_seconds;
        entry->open_seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-start).count();
      }
      return handle;
    }
    catch(std::exception const & e) { if(entry) mapping_failed(handle,e.what()); throw; }
    catch(...) { if(entry) mapping_failed(handle,"unknown failure after attachment"); throw; }
  }
}
