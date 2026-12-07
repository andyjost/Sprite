#include "curryrt/platform.hpp"
#include <atomic>
#include <filesystem>
#include <cstdlib>
#include <cerrno>
#include <cstring>
#include <limits>
#include <memory>
#include <ctime>
#include <mutex>
#include <unordered_map>

#if defined(_WIN32)
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <process.h>
#include <psapi.h>
#include <malloc.h>
#include <cstring>
#else
#if defined(__APPLE__)
#include <mach-o/dyld.h>
#else
#include <link.h>
#endif
#include <pthread.h>
#include <dlfcn.h>
#include <unistd.h>
#include <signal.h>
#include <sys/resource.h>
#include <cstdint>
#include <cstdlib>
#endif

namespace curryrt { namespace platform {

  long long process_cpu_milliseconds()
  {
#if defined(_WIN32)
    FILETIME created, exited, kernel, user;
    if(!GetProcessTimes(GetCurrentProcess(), &created, &exited, &kernel, &user))
      return 0;
    ULARGE_INTEGER k, u;
    k.LowPart = kernel.dwLowDateTime;
    k.HighPart = kernel.dwHighDateTime;
    u.LowPart = user.dwLowDateTime;
    u.HighPart = user.dwHighDateTime;
    return static_cast<long long>((k.QuadPart + u.QuadPart) / 10000);
#else
    auto const ticks = std::clock();
    return ticks < 0 ? 0 : static_cast<long long>(1000.0 * ticks / CLOCKS_PER_SEC);
#endif
  }

  int set_environment(std::string const & name, std::string const & value)
  {
#if defined(_WIN32)
    return _putenv_s(name.c_str(), value.c_str());
#else
    return setenv(name.c_str(), value.c_str(), 1) == 0 ? 0 : errno;
#endif
  }

  int unset_environment(std::string const & name)
  {
#if defined(_WIN32)
    return _putenv_s(name.c_str(), "");
#else
    return unsetenv(name.c_str()) == 0 ? 0 : errno;
#endif
  }


#if defined(_WIN32)

  namespace
  {
    struct Start { void * (*main)(void *); void * arg; };

    unsigned __stdcall trampoline(void * raw)
    {
      Start start = *static_cast<Start *>(raw);
      delete static_cast<Start *>(raw);
      start.main(start.arg);
      return 0;
    }

    std::string last_error_text()
    {
      DWORD const code = GetLastError();
      char * text = nullptr;
      DWORD const n = FormatMessageA(
          FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS
        , nullptr, code, 0, reinterpret_cast<char *>(&text), 0, nullptr);
      std::string result = n && text ? std::string(text, n) : "error " + std::to_string(code);
      if(text) LocalFree(text);
      while(!result.empty() && (result.back() == '\n' || result.back() == '\r' || result.back() == ' '))
        result.pop_back();
      return result;
    }

    std::wstring widen(std::string const & text)
    {
      if(text.empty()) return std::wstring();
      int const n = MultiByteToWideChar(CP_UTF8, 0, text.data(), (int) text.size(), nullptr, 0);
      std::wstring wide(n, L'\0');
      MultiByteToWideChar(CP_UTF8, 0, text.data(), (int) text.size(), &wide[0], n);
      return wide;
    }
  }

  bool start(Thread & thread, size_t stack_size, void * (*main)(void *), void * arg, std::string * error)
  {
    if(stack_size > std::numeric_limits<unsigned>::max())
    {
      if(error) *error = "worker stack reservation exceeds the thread API limit";
      return false;
    }
    auto * boxed = new Start{main, arg};
    // The stack size is a reservation, committed page by page as the thread
    // descends, as pthread_attr_setstacksize reserves on Linux.
    unsigned const flags = stack_size ? STACK_SIZE_PARAM_IS_A_RESERVATION : 0;
    uintptr_t const handle = _beginthreadex(nullptr, static_cast<unsigned>(stack_size), trampoline, boxed, flags, nullptr);
    if(!handle)
    {
      delete boxed;
      if(error) *error = "cannot create a thread: " + std::string(std::strerror(errno));
      return false;
    }
    thread.handle = reinterpret_cast<void *>(handle);
    thread.started = true;
    return true;
  }

  void join(Thread & thread)
  {
    if(!thread.started) return;
    HANDLE const handle = reinterpret_cast<HANDLE>(thread.handle);
    WaitForSingleObject(handle, INFINITE);
    CloseHandle(handle);
    thread.handle = nullptr;
    thread.started = false;
  }

  void set_current_thread_name(char const * name)
  {
    // SetThreadDescription exists since Windows 10 1607; the import is
    // resolved at run time so that the runtime loads where it is absent.
    using Setter = HRESULT (WINAPI *)(HANDLE, PCWSTR);
    static Setter const setter = reinterpret_cast<Setter>(
        GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "SetThreadDescription"));
    if(setter) setter(GetCurrentThread(), widen(name).c_str());
  }

  void at_fork(void (*)(), void (*)(), void (*)()) {}

  char const * stack_floor_of_this_thread()
  {
    static thread_local char const * const floor = [] {
      ULONG_PTR low = 0, high = 0;
      GetCurrentThreadStackLimits(&low, &high);
      return reinterpret_cast<char const *>(low);
    }();
    return floor;
  }

  void * aligned_allocate(size_t alignment, size_t size) { return _aligned_malloc(size, alignment); }
  void aligned_release(void * memory) { _aligned_free(memory); }

  void * load(std::string const & path, std::string * error)
  {
    HMODULE const module = LoadLibraryExW(widen(path).c_str(), nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
    if(!module && error) *error = last_error_text();
    return module;
  }

  void * retain_loaded(std::string const & path)
  {
    HMODULE module = nullptr;
    return GetModuleHandleExW(0, widen(path).c_str(), &module) ? module : nullptr;
  }

  bool loaded(std::string const & path)
  {
    HMODULE module = nullptr;
    // GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT: a query, not a load.
    return GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, widen(path).c_str(), &module) && module;
  }

  void * symbol(void * handle, char const * name)
  {
    return reinterpret_cast<void *>(GetProcAddress(static_cast<HMODULE>(handle), name));
  }

  bool unload(void * handle, std::string * error)
  {
    if(FreeLibrary(static_cast<HMODULE>(handle))) return true;
    if(error) *error = last_error_text();
    return false;
  }

  std::string path_of_object_holding(void const * address)
  {
    HMODULE module = nullptr;
    if(!GetModuleHandleExW(
        GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT
      , reinterpret_cast<LPCWSTR>(address), &module))
      return std::string();
    wchar_t buffer[32768];
    DWORD const n = GetModuleFileNameW(module, buffer, 32768);
    if(!n || n >= 32768) return std::string();
    int const bytes = WideCharToMultiByte(CP_UTF8, 0, buffer, (int) n, nullptr, 0, nullptr, nullptr);
    std::string path(bytes, '\0');
    WideCharToMultiByte(CP_UTF8, 0, buffer, (int) n, &path[0], bytes, nullptr, nullptr);
    return path;
  }

  long long process_id() { return GetCurrentProcessId(); }

#else

  bool start(Thread & thread, size_t stack_size, void * (*main)(void *), void * arg, std::string * error)
  {
    // No allocation may fail after pthread_create has launched the worker.
    auto id = std::make_unique<pthread_t>();
    pthread_attr_t attr;
    int rc = pthread_attr_init(&attr);
    if(rc != 0)
    {
      if(error) *error = "cannot initialize thread attributes: " + std::string(std::strerror(rc));
      return false;
    }
    if(rc == 0 && stack_size)
      rc = pthread_attr_setstacksize(&attr, stack_size);
    if(rc == 0)
      rc = pthread_create(id.get(), &attr, main, arg);
    pthread_attr_destroy(&attr);
    if(rc != 0)
    {
      if(error) *error = "cannot create a thread: " + std::string(std::strerror(rc));
      return false;
    }
    thread.handle = id.release();
    thread.started = true;
    return true;
  }

  void join(Thread & thread)
  {
    if(!thread.started) return;
    auto * id = static_cast<pthread_t *>(thread.handle);
    pthread_join(*id, nullptr);
    delete id;
    thread.handle = nullptr;
    thread.started = false;
  }

  void set_current_thread_name(char const * name)
  {
    #if defined(__APPLE__)
    pthread_setname_np(name);
    #elif defined(__linux__)
    pthread_setname_np(pthread_self(), name);
    #else
    (void) name;
    #endif
  }

  void at_fork(void (*prepare)(), void (*parent)(), void (*child)())
  {
    pthread_atfork(prepare, parent, child);
  }

  static char const * probe_stack_floor()
  {
    #if defined(__linux__)
    pthread_attr_t attr;
    if(pthread_getattr_np(pthread_self(), &attr) == 0)
    {
      void * addr = nullptr;
      size_t size = 0;
      int const rc = pthread_attr_getstack(&attr, &addr, &size);
      pthread_attr_destroy(&attr);
      if(rc == 0 && addr)
        return static_cast<char const *>(addr);
    }
    #elif defined(__APPLE__)
    return static_cast<char const *>(pthread_get_stackaddr_np(pthread_self()))
        - pthread_get_stacksize_np(pthread_self());
    #endif
    struct rlimit limit;
    if(getrlimit(RLIMIT_STACK, &limit) == 0 && limit.rlim_cur != RLIM_INFINITY)
    {
      char probe;
      std::uintptr_t const here = (std::uintptr_t) &probe;
      if(here > limit.rlim_cur)
        return (char const *) (here - limit.rlim_cur);
    }
    return nullptr;
  }

  char const * stack_floor_of_this_thread()
  {
    // A child inherits the caller's TLS, but must probe its own reservation.
    static thread_local long long process = 0;
    static thread_local char const * floor = nullptr;
    auto const current = process_id();
    bool stale = process != current;
#if defined(__linux__)
    // The main thread's pthread floor follows the soft stack limit. Check
    // every entry, including after a worker becomes the sole thread at fork.
    // Checking all threads avoids a separate main-thread identity cache.
    static thread_local rlim_t soft_limit = RLIM_INFINITY;
    struct rlimit limit;
    bool const have_limit = getrlimit(RLIMIT_STACK, &limit) == 0;
    stale = stale || !have_limit || soft_limit != limit.rlim_cur;
    if(have_limit) soft_limit = limit.rlim_cur;
#endif
    if(stale)
    {
      floor = probe_stack_floor();
      process = current;
    }
    return floor;
  }

  void * aligned_allocate(size_t alignment, size_t size) { return std::aligned_alloc(alignment, size); }
  void aligned_release(void * memory) { std::free(memory); }

  void * load(std::string const & path, std::string * error)
  {
    void * handle = dlopen(path.c_str(), RTLD_LAZY | RTLD_GLOBAL);
    if(!handle && error)
    {
      char const * msg = dlerror();
      *error = msg ? msg : "unknown error";
    }
    return handle;
  }

  void * retain_loaded(std::string const & path)
  {
    return dlopen(path.c_str(), RTLD_LAZY | RTLD_LOCAL | RTLD_NOLOAD);
  }

  bool loaded(std::string const & path)
  {
    if(void * mapped = dlopen(path.c_str(), RTLD_LAZY | RTLD_LOCAL | RTLD_NOLOAD))
    {
      dlclose(mapped);
      return true;
    }
    return false;
  }

  void * symbol(void * handle, char const * name) { return dlsym(handle, name); }

  bool unload(void * handle, std::string * error)
  {
    if(dlclose(handle) == 0) return true;
    if(error)
    {
      char const * msg = dlerror();
      *error = msg ? msg : "unknown error";
    }
    return false;
  }

  std::string path_of_object_holding(void const * address)
  {
    Dl_info info;
    if(dladdr(const_cast<void *>(address), &info) && info.dli_fname)
      return info.dli_fname;
    return std::string();
  }

  long long process_id() { return getpid(); }

#endif

#if defined(__APPLE__)
  namespace
  {
    struct DyldImages
    {
      std::mutex mutex;
      std::unordered_map<mach_header const *, MappedImage> paths;
      uint64_t next_generation=0;
    };
    DyldImages & dyld_images() { static auto * images=new DyldImages; return *images; }
    void dyld_added(mach_header const * header, intptr_t)
    {
      auto path=path_of_object_holding(header);
      auto & images=dyld_images();
      std::lock_guard<std::mutex> lock(images.mutex);
      images.paths[header]={std::move(path), reinterpret_cast<uintptr_t>(header), ++images.next_generation};
    }
    void dyld_removed(mach_header const * header, intptr_t)
    {
      auto & images=dyld_images();
      std::lock_guard<std::mutex> lock(images.mutex);
      images.paths.erase(header);
    }
  }
#endif

#if defined(_WIN32)
  namespace
  {
    std::atomic<uint64_t> image_unloads{0};
    void CALLBACK image_notification(ULONG reason, void const *, void *)
    {
      if(reason==2) ++image_unloads;
    }
  }
#endif

  std::vector<MappedImage> image_inventory(std::string * error)
  {
    if(error) error->clear();
    std::vector<MappedImage> paths;
#if defined(_WIN32)
    // The notification does no loader work and takes no runtime lock.
    static bool notifications=[] {
      using Register = LONG (WINAPI *)(ULONG, decltype(&image_notification), void *, void **);
      auto reg=reinterpret_cast<Register>(GetProcAddress(GetModuleHandleW(L"ntdll.dll"), "LdrRegisterDllNotification"));
      static void * cookie=nullptr;
      return reg && reg(0,&image_notification,nullptr,&cookie)>=0;
    }();
    // Without notifications, invalidate the cache each time conservatively.
    static uint64_t fallback_generation=0;
    auto generation=notifications ? image_unloads.load() : ++fallback_generation;
    std::vector<HMODULE> modules(128);
    DWORD needed = 0;
    for(;;)
    {
      if(!K32EnumProcessModules(GetCurrentProcess(), modules.data(),
          static_cast<DWORD>(modules.size()*sizeof(HMODULE)), &needed))
      {
        if(error) *error="K32EnumProcessModules: " + last_error_text();
        return {}; // Report unavailable inventory, never invent a load refusal.
      }
      if(needed <= modules.size()*sizeof(HMODULE)) break;
      modules.resize(needed/sizeof(HMODULE));
    }
    for(size_t i=0; i<needed/sizeof(HMODULE); ++i)
      paths.push_back({path_of_object_holding(modules[i]), reinterpret_cast<uintptr_t>(modules[i]), generation});
#elif defined(__APPLE__)
    // Iterating _dyld_image_count is not thread safe. Registration visits
    // existing images and callbacks maintain that same list under dyld.
    static bool registered=[] {
      // A foreign load callback can own this mutex without the runtime heap.
      // Fork takes it on the surviving thread and releases it in both images.
      at_fork([] { dyld_images().mutex.lock(); },
              [] { dyld_images().mutex.unlock(); },
              [] { dyld_images().mutex.unlock(); });
      _dyld_register_func_for_remove_image(dyld_removed);
      _dyld_register_func_for_add_image(dyld_added);
      return true;
    }();
    (void) registered;
    auto & images=dyld_images();
    std::lock_guard<std::mutex> lock(images.mutex);
    for(auto const & image: images.paths) paths.push_back(image.second);
#else
    dl_iterate_phdr([](dl_phdr_info * info, size_t, void * data) {
      if(info->dlpi_name && *info->dlpi_name)
        static_cast<std::vector<MappedImage> *>(data)->push_back(
            {info->dlpi_name, static_cast<uintptr_t>(info->dlpi_addr), info->dlpi_subs});
      return 0;
    }, &paths);
#endif
    return paths;
  }

  std::vector<std::string> mapped_images(std::string * error)
  {
    std::vector<std::string> paths;
    for(auto const & image: image_inventory(error)) paths.push_back(image.path);
    return paths;
  }

  std::string loaded_path(void * handle)
  {
#if defined(_WIN32)
    return path_of_object_holding(handle);
#elif !defined(__APPLE__)
    link_map * image=nullptr;
    if(dlinfo(handle,RTLD_DI_LINKMAP,&image)==0 && image && image->l_name)
      return image->l_name;
    return {};
#else
    for(auto const & path: mapped_images())
      if(auto retained=retain_loaded(path))
      {
        bool same=retained==handle;
        unload(retained,nullptr);
        if(same) return path;
      }
    return {};
#endif
  }

  bool windows_publication()
  {
#if defined(_WIN32)
    return true;
#else
    char const * value = std::getenv("SPRITE_TEST_WINDOWS_PUBLICATION");
    return value && std::strcmp(value, "1") == 0;
#endif
  }

  namespace
  {
    bool process_alive(long long pid)
    {
#if defined(_WIN32)
      HANDLE process = OpenProcess(SYNCHRONIZE, FALSE, static_cast<DWORD>(pid));
      if(!process) return GetLastError() != ERROR_INVALID_PARAMETER;
      bool alive = WaitForSingleObject(process, 0) != WAIT_OBJECT_0;
      CloseHandle(process);
      return alive;
#else
      return kill(static_cast<pid_t>(pid), 0) == 0 || errno != ESRCH;
#endif
    }
  }

  void cleanup_object_generations(std::string const & path)
  {
    if(!windows_publication()) return;
    namespace fs = std::filesystem;
    auto file = fs::absolute(fs::u8path(path));
    std::string prefix = file.filename().u8string() + ".old-";
    std::error_code ec;
    fs::directory_iterator entries(file.parent_path(), ec), end;
    for(; !ec && entries != end; entries.increment(ec))
    {
      std::string name = entries->path().filename().u8string();
      if(name.compare(0, prefix.size(), prefix) != 0) continue;
      std::string tail = name.substr(prefix.size());
      auto dot = tail.find('-');
      if(dot == std::string::npos || dot + 1 == tail.size()
          || tail.find_first_not_of("0123456789", dot + 1) != std::string::npos) continue;
      auto digits = tail.substr(0, dot);
      if(digits.empty() || digits.find_first_not_of("0123456789") != std::string::npos)
        continue;
      long long pid;
      try { pid = std::stoll(digits); } catch(...) { continue; }
      if(pid <= 0 || process_alive(pid)) continue;
      std::error_code ignored;
      fs::remove(entries->path(), ignored);
    }
  }

  bool publish_object(std::string const & source, std::string const & target,
                      std::string * error)
  {
    namespace fs = std::filesystem;
    std::error_code ec;
    std::string generation;
    if(windows_publication())
    {
      cleanup_object_generations(target);
#if defined(_WIN32)
      char const * force = std::getenv("SPRITE_TEST_WINDOWS_PUBLICATION");
      if(!force || std::strcmp(force, "1") != 0)
      {
        if(MoveFileExW(fs::u8path(source).c_str(), fs::u8path(target).c_str(),
                       MOVEFILE_REPLACE_EXISTING)) return true;
        DWORD status = GetLastError();
        if(status != ERROR_ACCESS_DENIED && status != ERROR_SHARING_VIOLATION)
        {
          if(error) *error = std::error_code(status, std::system_category()).message();
          return false;
        }
      }
#endif
      if(fs::exists(fs::u8path(target), ec))
      {
        static std::atomic<unsigned long long> counter{0};
        do {
          generation = target + ".old-" + std::to_string(process_id())
              + "-" + std::to_string(++counter);
        } while(fs::exists(fs::u8path(generation), ec));
        fs::rename(fs::u8path(target), fs::u8path(generation), ec);
        if(ec) { if(error) *error = ec.message(); return false; }
      }
    }
    fs::rename(fs::u8path(source), fs::u8path(target), ec);
    if(ec)
    {
      if(error) *error = ec.message();
      if(!generation.empty())
      {
        std::error_code ignored;
        fs::rename(fs::u8path(generation), fs::u8path(target), ignored);
      }
      return false;
    }
    return true;
  }
}}
