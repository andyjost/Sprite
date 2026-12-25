#include "pybind11/pybind11.h"
#include <structmember.h>
#include "curryrt/evaluation.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/platform.hpp"
#include "heap.hpp"
#include <atomic>
#include <cerrno>
#include <csignal>
#include <exception>
#include <fcntl.h>
#include <system_error>
#include <chrono>
#include <thread>
#ifndef _WIN32
#include <pthread.h>
#include <sys/wait.h>
#include <unistd.h>
#else
#include <io.h>
#endif

namespace curryrt { namespace python
{
  void register_constants(pybind11::module_);
  void register_dynload(pybind11::module_);
  void register_checker(pybind11::module_);
  void register_evaluator(pybind11::module_);
  void register_exceptions(pybind11::module_);
  void register_fingerprint(pybind11::module_);
  void register_graph(pybind11::module_);
  void register_icurry(pybind11::module_);
  void register_module(pybind11::module_);
  void register_tiered(pybind11::module_);
}}

namespace
{
  pybind11::object command_call(long long owner, bool builtin_only,
                               pybind11::object operation,
                               pybind11::args args, pybind11::kwargs kwargs)
  {
    // Enter the built-in directly after checking ownership. Buffered IO can
    // block or take locks, so signals must remain unmasked throughout it.
    if(builtin_only && !PyCFunction_Check(operation.ptr()))
      throw pybind11::type_error("command operation must be a built-in method");
    if(owner != curryrt::platform::process_id()) throw curryrt::ForkError();
    auto result = pybind11::reinterpret_steal<pybind11::object>(
        PyObject_Call(operation.ptr(), args.ptr(), kwargs.ptr()));
    if(!result) throw pybind11::error_already_set();
    return result;
  }

#ifndef _WIN32
  pybind11::tuple command_posix_call(long long owner, int operation,
                                     pid_t pid, int value)
  {
    if(operation < 0 || operation > 2)
      throw pybind11::value_error("unknown bounded command operation");
    struct SignalMask
    {
      sigset_t previous;
      SignalMask()
      {
        sigset_t blocked;
        sigfillset(&blocked);
        auto error = pthread_sigmask(SIG_BLOCK, &blocked, &previous);
        if(error) throw std::system_error(error, std::generic_category());
      }
      ~SignalMask() { pthread_sigmask(SIG_SETMASK, &previous, nullptr); }
    };
    int result = 0, status = 0, error = 0;
    bool owned;
    {
      SignalMask mask;
      owned = owner == curryrt::platform::process_id();
      // No Python calls, lock acquisition or blocking waits under the mask.
      if(owned)
      {
        if(operation == 0)
          result = killpg(pid, value);
        else if(operation == 1)
          result = waitpid(pid, &status, WNOHANG);
        else
        {
#ifdef WNOWAIT
          siginfo_t info{};
          result = waitid(P_PID, pid, &info, WEXITED | WNOWAIT | WNOHANG);
          status = info.si_pid != 0;
#else
          result = -1;
          errno = ENOSYS;
#endif
        }
        error = errno;
      }
    }
    if(!owned) throw curryrt::ForkError();
    if(result < 0)
    {
      errno = error;
      PyErr_SetFromErrno(PyExc_OSError);
      throw pybind11::error_already_set();
    }
    return pybind11::make_tuple(result, status);
  }
#endif

  thread_local size_t lock_depth = 0;
  thread_local bool logs_pending = false;
  constexpr double entry_wait_timeout = 0.05;
  thread_local int drain_snapshot_signal = 0, drain_between_signal = 0;
  PyObject * drain_logs = nullptr; // retained with the host hooks
  bool python_lock_held()
  {
    return lock_depth != 0;
  }
  void leave_lock()
  {
    if(!--lock_depth && logs_pending)
      pybind11::reinterpret_borrow<pybind11::function>(drain_logs)();
  }

  void drain_signal(int & pending)
  {
    if(pending)
    { int sig = pending; pending = 0; std::raise(sig); }
    if(PyErr_CheckSignals() < 0) throw pybind11::error_already_set();
  }

  void drain_messages(pybind11::object local, pybind11::function write)
  {
    namespace py = pybind11;
    if(py::getattr(local, "draining", py::bool_(false)).cast<bool>()) return;
    py::list messages = py::getattr(local, "messages", py::list());
    py::list empty, suppressed;
    size_t next = 0, lost = 0;
    size_t const size = messages.size();
    std::exception_ptr failure;
    try
    {
      // No Python bytecode separates detachment, pending state and the
      // cleanup region. The snapshot stays owned here until it is accounted.
      local.attr("suppressed") = suppressed;
      local.attr("draining") = true;
      local.attr("messages") = empty;
      logs_pending = false;
      drain_signal(drain_snapshot_signal);
      while(next < size)
      {
        // A signal outside a logging attempt preserves the unattempted tail.
        if(next) drain_signal(drain_between_signal);
        try
        {
          // Record the attempt and enter the handler in one native step.
          py::tuple record = messages[next++];
          py::tuple args = record[3];
          record[0].attr("log")(record[1], record[2], *args);
        }
        catch(py::error_already_set const &)
        { if(!failure) failure = std::current_exception(); }
      }
    }
    catch(...) { failure = std::current_exception(); }
    try
    {
      if(next < size)
      {
        py::object tail = messages;
        if(next)
        {
          tail = py::reinterpret_steal<py::object>(
              PyList_GetSlice(messages.ptr(), next, size));
          if(!tail) throw py::error_already_set();
        }
        local.attr("messages") = tail;
        logs_pending = true;
      }
    }
    catch(...)
    {
      // Allocation failure must not turn an interrupted snapshot into an
      // unreported loss. Use the same handler-free count as recursive logs.
      lost = size - next;
      if(!failure) failure = std::current_exception();
    }
    // Restore state before reporting too; even an interrupted write cannot
    // leave this thread permanently suppressing diagnostics.
    local.attr("draining") = false;
    try
    {
      size_t const count = suppressed.size() + lost;
      if(count)
        write(2, py::bytes("Sprite logging: suppressed " + std::to_string(count)
            + " recursive records\n"));
    }
    catch(py::error_already_set const & error)
    {
      if(!failure || !error.matches(PyExc_OSError))
        failure = std::current_exception();
    }
    if(failure) std::rethrow_exception(failure);
    if(PyErr_CheckSignals() < 0) throw py::error_already_set();
  }

  // No Python bytecode between changing the mutex and its ownership record.
  // In particular __enter__ itself is native: a Python wrapper would reopen
  // the signal window before the caller's with statement installs cleanup.
  struct HostLock
  {
    pybind11::object mutex;
    pybind11::function acquire_mutex, release_mutex;
    pybind11::tuple nonblocking_args;
    std::atomic<unsigned long> owner{0};
    size_t count = 0;
    int acquire_signal = 0, release_signal = 0;
    explicit HostLock(bool recurse)
    {
      auto thread = pybind11::module_::import("_thread");
      mutex = thread.attr(recurse ? "RLock" : "allocate_lock")();
      acquire_mutex = mutex.attr("acquire");
      release_mutex = mutex.attr("release");
      nonblocking_args = pybind11::make_tuple(false);
    }
    bool acquire(bool blocking, double timeout)
    {
      ++lock_depth; // Pending acquisition obeys the boundary too.
      bool acquired;
      try
      {
        // These retained methods are implemented in C by _thread, never in
        // Python. Keep the original mutex's fast path, timeouts and handoff
        // behavior; a wait may dispatch signals before it owns the mutex.
        acquired = acquire_mutex(blocking, timeout).cast<bool>();
      }
      catch(...) { leave_lock(); throw; }
      if(!acquired)
      { leave_lock(); return false; }
      if(acquire_signal)
      { int sig = acquire_signal; acquire_signal = 0; std::raise(sig); }
      owner.store(PyThread_get_thread_ident());
      ++count;
      // Dispatch a signal forced during the transition only after recording
      // ownership, and undo this acquisition if its handler refuses entry.
      try
      { if(PyErr_CheckSignals() < 0) throw pybind11::error_already_set(); }
      catch(...) { release(); throw; }
      return true;
    }
    // Cleanup already owns a product mutex. A blocking Python lock acquire
    // can dispatch signals on EINTR, so poll its nonblocking C entry instead.
    void acquire_deferred()
    {
      for(;;)
      {
        PyObject * result = PyObject_Call(acquire_mutex.ptr(), nonblocking_args.ptr(), nullptr);
        if(!result) throw pybind11::error_already_set();
        bool acquired = result == Py_True;
        Py_DECREF(result); // Exact immortal bool, never a finalizer.
        if(acquired) break;
        pybind11::gil_scoped_release unlocked;
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
      }
      ++lock_depth;
      owner.store(PyThread_get_thread_ident());
      ++count;
      if(acquire_signal)
      { int sig = acquire_signal; acquire_signal = 0; std::raise(sig); }
    }
    void release(bool dispatch = true)
    {
      if(owner.load() != PyThread_get_thread_ident())
        throw std::runtime_error("cannot release un-acquired lock");
      // Clear before unlocking so a free-threaded successor cannot race this
      // record update. The retained C builtin runs no Python bytecode here.
      if(!--count) owner.store(0);
      try
      {
        PyObject * result = PyObject_CallNoArgs(release_mutex.ptr());
        if(!result) throw pybind11::error_already_set();
        Py_DECREF(result); // The retained _thread builtin returns None.
      }
      catch(...) { owner.store(PyThread_get_thread_ident()); ++count; throw; }
      if(release_signal)
      { int sig = release_signal; release_signal = 0; std::raise(sig); }
      leave_lock();
      if(dispatch && PyErr_CheckSignals() < 0) throw pybind11::error_already_set();
    }
  };
  HostLock & lock_state(pybind11::object self)
  {
    return self.attr("_native_state").cast<HostLock &>();
  }
  struct Holding {};

  // The registry serializes this cell. Unlike a Python integer, decrementing
  // it needs no allocation, even when hundreds of users share the product.
  struct ProductUsers
  {
    size_t value = 0;
    void increment()
    {
      if(value == SIZE_MAX) throw std::overflow_error("too many product lock users");
      ++value;
    }
  };

  // Retain both the native state and the exact _thread release entry point.
  // Calling that METH_NOARGS implementation directly avoids the fallible
  // recursion guard in Python's generic call dispatcher. Its owned-lock path
  // only unlocks and returns None; it cannot allocate or dispatch Python.
  struct ProductRelease
  {
    pybind11::object retained;
    HostLock & state;
    PyCFunction release;
    PyObject * receiver;
    explicit ProductRelease(pybind11::object lock)
      : retained(lock.attr("_native_state")), state(retained.cast<HostLock &>())
    {
      PyObject * method = state.release_mutex.ptr();
      if(!PyCFunction_Check(method) || PyCFunction_GET_FLAGS(method) != METH_NOARGS)
        throw pybind11::type_error("product lock release must be a native no-argument method");
      release = PyCFunction_GET_FUNCTION(method);
      receiver = PyCFunction_GET_SELF(method);
    }
    void validate() const
    {
      if(state.owner.load() != PyThread_get_thread_ident() || !state.count)
        throw std::runtime_error("cannot release un-acquired lock");
    }
    void operator()() const noexcept
    {
      if(!--state.count) state.owner.store(0);
      PyObject * result = release(receiver, nullptr);
      // Ownership was checked before the mark; no intervening Python can
      // release this lock. The retained _thread method always returns None.
      assert(result == Py_None);
      Py_DECREF(result);
      if(state.release_signal)
      { int sig = state.release_signal; state.release_signal = 0; std::raise(sig); }
      --lock_depth; // Draining logs belongs after the last release.
    }
  };

#ifndef _WIN32
  // A ticket joins this intrusive list in the same native critical section
  // as open, and leaves it in the same section as close. Neither section may
  // call Python or acquire the GIL: fork can be waiting with the GIL held.
  // Python before-fork callbacks can raise without cancelling fork, so they
  // cannot provide this exclusion or own its release.
  struct ProductDescriptor
  {
    int number = -1;
    ProductDescriptor * next = nullptr;
    ProductDescriptor ** previous = nullptr;
    static pthread_mutex_t mutex;
    static ProductDescriptor * head;
    static void prepare() { pthread_mutex_lock(&mutex); }
    static void parent() { pthread_mutex_unlock(&mutex); }
    static void child()
    {
      while(head)
      {
        auto item = head;
        head = item->next;
        // Do not unlock the shared open description. Close only our copy.
        ::close(item->number);
        item->number = -1;
        item->previous = nullptr;
        item->next = nullptr;
      }
      pthread_mutex_unlock(&mutex);
    }
    static void register_fork()
    {
      static int const error = pthread_atfork(prepare, parent, child);
      if(error) throw std::system_error(error, std::generic_category());
    }
    int open(char const * name, int flags)
    {
      prepare();
      number = ::open(name, flags, 0666);
      int const error = errno;
      if(number >= 0)
      {
        next = head;
        previous = &head;
        if(next) next->previous = &next;
        head = this;
      }
      parent();
      errno = error;
      return number;
    }
    int close()
    {
      prepare();
      *previous = next;
      if(next) next->previous = previous;
      int const result = ::close(number);
      int const error = errno;
      number = -1;
      previous = nullptr;
      next = nullptr;
      parent();
      errno = error;
      return result;
    }
    ~ProductDescriptor() { if(number >= 0) close(); }
  };
  pthread_mutex_t ProductDescriptor::mutex = PTHREAD_MUTEX_INITIALIZER;
  ProductDescriptor * ProductDescriptor::head = nullptr;
#endif

  // Product ownership must be retired without Python bytecode between the
  // individual stores. Two enclosing finally clauses may call this ticket;
  // the second call also covers a failure before the first call commits.
  struct ProductLockExit
  {
    long long pid;
    pybind11::object path, mutex, registry, locks, descriptors, held, descriptor;
    std::unique_ptr<ProductRelease> release_mutex;
    ProductRelease release_registry;
    pybind11::object entry;
    ProductUsers * users;
    int fd = -1;
#ifndef _WIN32
    ProductDescriptor file;
#endif
    int close_error = 0, close_signal = 0;
    int fail_once = 0;
    bool done = false, counted = false, acquired = false, waited = false;
    int entry_signal = 0, entry_step = 0;
    std::atomic<int> waiting{0};
    ProductLockExit(long long pid, pybind11::object path,
        pybind11::object mutex, pybind11::object registry,
        pybind11::object locks, pybind11::object descriptors)
      : pid(pid), path(path), mutex(mutex), registry(registry),
        locks(locks), descriptors(descriptors),
        release_mutex(std::make_unique<ProductRelease>(mutex)), release_registry(registry)
    {
      namespace py = pybind11;
      if(!PyUnicode_CheckExact(path.ptr()) || !PyDict_CheckExact(locks.ptr()) ||
          !PySet_CheckExact(descriptors.ptr()))
        throw py::type_error("invalid product lock containers");
      // Allocate the candidate and its release before owning any resource.
      // Selection of an existing entry belongs inside the registry lock.
      if(PyObject_Hash(path.ptr()) == -1) throw py::error_already_set();
      py::list candidate;
      candidate.append(mutex);
      candidate.append(py::cast(ProductUsers{}));
      entry = candidate;
      users = py::cast<ProductUsers *>(candidate[1]);
    }
    void entry_transition(int step)
    {
      fault(step + 5);
      if(entry_step == step) drain_signal(entry_signal);
    }
    void wait_for(HostLock & lock, int step)
    {
      // Inject before the wait without dispatching Python's pending handler.
      if(entry_step == step && entry_signal)
      { int sig = entry_signal; entry_signal = 0; std::raise(sig); }
      // A signal recorded just before acquisition cannot interrupt that wait.
      // Bound every platform's wait and dispatch pending signals after each
      // slice. The probe observes this interval, not a blocked syscall.
      for(;;)
      {
        bool result;
        waiting.store(step);
        try { result = lock.acquire(true, entry_wait_timeout); }
        catch(...) { waiting.store(0); throw; }
        waiting.store(0);
        if(result) return;
        if(PyErr_CheckSignals() < 0) throw pybind11::error_already_set();
      }
    }
    bool enter()
    {
      namespace py = pybind11;
      bool registry_owned = false;
      try
      {
        if(!release_registry.state.acquire(false, -1))
          wait_for(release_registry.state, 6);
        registry_owned = true;
        PyObject * value = PyDict_GetItemWithError(locks.ptr(), path.ptr());
        if(!value && PyErr_Occurred()) throw py::error_already_set();
        if(value)
        {
          if(!PyList_CheckExact(value) || PyList_GET_SIZE(value) != 2)
            throw py::type_error("invalid product lock entry");
          entry = py::reinterpret_borrow<py::object>(value);
          mutex = py::reinterpret_borrow<py::object>(PyList_GET_ITEM(value, 0));
          fault(12); // Replacement-release allocation before transition 1.
          release_mutex = std::make_unique<ProductRelease>(mutex);
          users = py::cast<ProductUsers *>(py::handle(PyList_GET_ITEM(value, 1)));
        }
        entry_transition(1);
        if(!value)
        {
          fault(13); // A failed dictionary insertion leaves no entry.
          if(PyDict_SetItem(locks.ptr(), path.ptr(), entry.ptr()) < 0)
            throw py::error_already_set();
        }
        users->increment();
        counted = true;
        release_registry();
        registry_owned = false;
        entry_transition(2);
        acquired = release_mutex->state.acquire(false, -1);
        waited = !acquired;
        if(!acquired)
        {
          wait_for(release_mutex->state, 5);
          acquired = true;
        }
        entry_transition(3);
        return waited;
      }
      catch(...)
      {
        if(registry_owned) release_registry();
        // The ticket already exists; retire a counted waiter as well as an
        // acquired user before the entry exception reaches Python.
        auto failure = std::current_exception();
        (*this)();
        std::rethrow_exception(failure);
      }
    }
    pybind11::object open(pybind11::object filename, pybind11::object entries)
    {
      namespace py = pybind11;
      if(!PyUnicode_CheckExact(filename.ptr()) || !PyDict_CheckExact(entries.ptr()))
        throw py::type_error("invalid product lock descriptor");
      held = entries;
#ifdef _WIN32
      int const flags = _O_RDWR | _O_CREAT | _O_NOINHERIT;
#else
      int const flags = O_RDWR | O_CREAT | O_CLOEXEC;
#endif
      // Preserve os.open's audit event before the syscall. A refusing hook
      // still runs inside the ticket's established cleanup region.
      if(PySys_Audit("open", "OOi", filename.ptr(), Py_None, flags) < 0)
        throw py::error_already_set();
      int number, error;
#ifdef _WIN32
      std::unique_ptr<wchar_t, decltype(&PyMem_Free)> name(
          PyUnicode_AsWideCharString(filename.ptr(), nullptr), &PyMem_Free);
      if(!name) throw py::error_already_set();
      for(;;)
      {
        {
          py::gil_scoped_release unlocked;
          number = ::_wopen(name.get(), flags, 0666);
          error = errno;
        }
        if(number >= 0 || error != EINTR) break;
        if(PyErr_CheckSignals() < 0) throw py::error_already_set();
      }
#else
      PyObject * encoded = nullptr;
      if(!PyUnicode_FSConverter(filename.ptr(), &encoded)) throw py::error_already_set();
      auto name = py::reinterpret_steal<py::object>(encoded);
      for(;;)
      {
        {
          py::gil_scoped_release unlocked;
          number = file.open(PyBytes_AS_STRING(name.ptr()), flags);
          error = errno;
        }
        if(number >= 0 || error != EINTR) break;
        if(PyErr_CheckSignals() < 0) throw py::error_already_set();
      }
#endif
      if(number < 0)
      {
        errno = error;
        PyErr_SetFromErrnoWithFilenameObject(PyExc_OSError, filename.ptr());
        throw py::error_already_set();
      }
      // Record the raw fd before allocating its Python integer or dispatching
      // a signal. The enclosing with owns this ticket even if either fails.
      fd = number;
      entry_transition(4);
      descriptor = py::int_(number);
      return descriptor;
    }
    void fault(int operation)
    {
      if(fail_once == operation)
      { fail_once = 0; throw std::bad_alloc(); }
    }
    void operator()()
    {
      namespace py = pybind11;
      if(done || pid != curryrt::platform::process_id()) return;
      // An interrupted registry wait acquired nothing. Do not wait for that
      // same registry again merely to retire an empty ticket.
      if(!counted) { done = true; return; }
      int close_result = 0, close_errno = 0;
      // Faults formerly injected at the allocating lookup/integer operations
      // now exercise retry before commitment. The operands are all retained;
      // there is no corresponding allocating operation after the mark.
      fault(1);
      if(acquired) release_mutex->validate();
      fault(2);
      fault(3);
      fault(4);
      release_registry.state.acquire_deferred();
      // From this mark to the last release: exact, retained objects and native
      // values only. No Python call dispatcher, exception conversion or drain.
      done = true;
      if(fd >= 0)
      {
        // Invariant: these module-private dictionaries are never handed out and never watched.
        // A failing dict watcher could allocate and run Python during deletion.
        if(PyDict_Contains(held.ptr(), path.ptr()) == 1)
          PyDict_DelItem(held.ptr(), path.ptr());
        if(descriptor) PySet_Discard(descriptors.ptr(), descriptor.ptr());
        // Close once, including EINTR, as os.close does. Retrying could close
        // a reused fd. Save errno without Python error/signal processing.
        // Use the existing thread state, avoiding pybind's internals lookup.
        PyThreadState * thread = PyEval_SaveThread();
#ifdef _WIN32
        close_result = ::_close(fd);
#else
        close_result = file.close();
#endif
        close_errno = errno;
        PyEval_RestoreThread(thread);
        if(close_error)
        {
          close_result = -1;
          close_errno = close_error;
          if(close_signal) std::raise(close_signal);
        }
      }
      // Invariant: these module-private dictionaries are never handed out and never watched.
      // A failing dict watcher could allocate and run Python during deletion.
      if(counted && !--users->value)
        PyDict_DelItem(locks.ptr(), path.ptr());
      if(acquired) (*release_mutex)();
      release_registry();
      // Every fallible operation is now beyond both releases, including log
      // delivery and construction of an error for the native close result.
      if(!lock_depth && logs_pending)
        py::reinterpret_borrow<py::function>(drain_logs)();
      if(close_result < 0)
      {
        fault(5);
        errno = close_errno;
        PyErr_SetFromErrno(PyExc_OSError);
        throw py::error_already_set();
      }
      if(PyErr_CheckSignals() < 0) throw py::error_already_set();
    }
  };

  PyObject * fast_fork_error = nullptr;
  PyObject * fast_reentrancy_error = nullptr;

  PyObject * descriptor_session_key = nullptr;
  PyObject * descriptor_interp_key = nullptr;
  PyObject * descriptor_retired_key = nullptr;

  struct SymbolDescriptor
  {
    PyObject_HEAD
    PyObject * name;
    PyObject * info;
    PyObject * reader;
    PyObject * public_value;
    PyObject * session;
    char warm;
  };

  int symbol_descriptor_init(PyObject * self, PyObject * args, PyObject *)
  {
    auto descriptor = reinterpret_cast<SymbolDescriptor *>(self);
    PyObject * name = nullptr, * info = nullptr, * reader = nullptr;
    PyObject * public_value = nullptr, * session = nullptr;
    if(!PyArg_ParseTuple(args, "OOO|OO", &name, &info, &reader,
        &public_value, &session)) return -1;
    if(descriptor->name != nullptr)
    {
      PyErr_SetString(PyExc_TypeError, "symbol descriptors are immutable");
      return -1;
    }
    Py_INCREF(name);
    Py_INCREF(info);
    Py_INCREF(reader);
    Py_XINCREF(public_value);
    Py_XINCREF(session);
    descriptor->name = name;
    descriptor->info = info;
    descriptor->reader = reader;
    descriptor->public_value = public_value;
    descriptor->session = session;
    descriptor->warm = public_value != nullptr;
    return 0;
  }

  int symbol_descriptor_traverse(PyObject * self, visitproc visit, void * arg)
  {
    auto descriptor = reinterpret_cast<SymbolDescriptor *>(self);
    Py_VISIT(descriptor->name);
    Py_VISIT(descriptor->info);
    Py_VISIT(descriptor->reader);
    Py_VISIT(descriptor->public_value);
    Py_VISIT(descriptor->session);
    return 0;
  }

  int symbol_descriptor_clear(PyObject * self)
  {
    auto descriptor = reinterpret_cast<SymbolDescriptor *>(self);
    Py_CLEAR(descriptor->name);
    Py_CLEAR(descriptor->info);
    Py_CLEAR(descriptor->reader);
    Py_CLEAR(descriptor->public_value);
    Py_CLEAR(descriptor->session);
    return 0;
  }

  void symbol_descriptor_dealloc(PyObject * self)
  {
    PyObject_GC_UnTrack(self);
    symbol_descriptor_clear(self);
    Py_TYPE(self)->tp_free(self);
  }

  bool set_check_reentrancy_error()
  {
    try
    {
      curryrt::check_reentrancy();
    }
    catch(curryrt::ForkError const & error)
    {
      PyErr_SetString(fast_fork_error, error.what());
      return true;
    }
    catch(curryrt::ReentrancyError const & error)
    {
      PyErr_SetString(fast_reentrancy_error, error.what());
      return true;
    }
    return false;
  }

  int descriptor_dict_get(PyObject * dict, PyObject * key, PyObject ** result)
  {
#if defined(Py_GIL_DISABLED) && PY_VERSION_HEX >= 0x030D0000
    return PyDict_GetItemRef(dict, key, result);
#else
    *result = PyDict_GetItemWithError(dict, key);
    if(*result != nullptr) return 1;
    return PyErr_Occurred() ? -1 : 0;
#endif
  }

  void descriptor_dict_release(PyObject * value)
  {
#if defined(Py_GIL_DISABLED) && PY_VERSION_HEX >= 0x030D0000
    Py_XDECREF(value);
#else
    (void) value;
#endif
  }

  int descriptor_weakref_get(PyObject * ref, PyObject ** result)
  {
#if PY_VERSION_HEX >= 0x030D0000
    return PyWeakref_GetRef(ref, result);
#else
    PyObject * value = PyWeakref_GetObject(ref);
    if(value == nullptr) return -1;
    if(value == Py_None)
    {
      *result = nullptr;
      return 0;
    }
    Py_INCREF(value);
    *result = value;
    return 1;
#endif
  }

  PyObject * symbol_descriptor_get(PyObject * self, PyObject * obj, PyObject *)
  {
    auto descriptor = reinterpret_cast<SymbolDescriptor *>(self);
    if(descriptor->name == nullptr)
    {
      PyErr_SetString(PyExc_TypeError, "uninitialized symbol descriptor");
      return nullptr;
    }
    if(obj == nullptr)
    {
      Py_INCREF(self);
      return self;
    }
    // Publication of a submodule writes the instance dict directly. Only
    // interpret our own metadata; let __getattr__ restore a deleted entry.
    PyObject * dict = PyModule_GetDict(obj);
    if(dict == nullptr) return nullptr;
    PyObject * entry = nullptr;
    int found = descriptor_dict_get(dict, descriptor->name, &entry);
    if(found <= 0)
    {
      if(found == 0) PyErr_SetObject(PyExc_AttributeError, descriptor->name);
      return nullptr;
    }
    if(entry != descriptor->info)
    {
      Py_INCREF(entry);
      descriptor_dict_release(entry);
      return entry;
    }
    descriptor_dict_release(entry);
    if(descriptor->public_value != nullptr)
    {
      PyObject * public_value = nullptr;
      int weak_status = descriptor_weakref_get(descriptor->public_value, &public_value);
      if(weak_status < 0) return nullptr;
      if(weak_status > 0)
      {
        PyObject * session = nullptr, * interp = nullptr, * retired = nullptr;
        int status = descriptor_dict_get(dict, descriptor_session_key, &session);
        if(status >= 0)
          status = descriptor_dict_get(dict, descriptor_interp_key, &interp);
        if(status >= 0)
          status = descriptor_dict_get(dict, descriptor_retired_key, &retired);
        auto release = [&] {
            descriptor_dict_release(session);
            descriptor_dict_release(interp);
            descriptor_dict_release(retired);
          };
        if(status < 0)
        {
          Py_DECREF(public_value);
          release();
          return nullptr;
        }
        bool current_ids = session == descriptor->session
            && session != nullptr && interp != nullptr;
        int retired_truth = 0;
        if(current_ids && retired != nullptr) retired_truth = PyObject_IsTrue(retired);
        if(retired_truth < 0)
        {
          Py_DECREF(public_value);
          release();
          return nullptr;
        }
        bool current = current_ids && !retired_truth;
        if(current)
        {
          if(set_check_reentrancy_error())
          {
            Py_DECREF(public_value);
            release();
            return nullptr;
          }
          release();
          return public_value;
        }
        Py_DECREF(public_value);
        release();
      }
    }
    return PyObject_CallFunctionObjArgs(
        descriptor->reader, obj, descriptor->info, self, nullptr);
  }

  int symbol_descriptor_set(PyObject * self, PyObject * obj, PyObject * value)
  {
    auto descriptor = reinterpret_cast<SymbolDescriptor *>(self);
    if(descriptor->name == nullptr)
    {
      PyErr_SetString(PyExc_TypeError, "uninitialized symbol descriptor");
      return -1;
    }
    Py_INCREF(self);
    int result;
    if(PyObject_DelAttr(reinterpret_cast<PyObject *>(Py_TYPE(obj)), descriptor->name) < 0)
      result = -1;
    else if(value == nullptr)
      result = PyObject_DelAttr(obj, descriptor->name);
    else
      result = PyObject_SetAttr(obj, descriptor->name, value);
    Py_DECREF(self);
    return result;
  }

  PyMemberDef symbol_descriptor_members[] = {
    {"name", T_OBJECT_EX, offsetof(SymbolDescriptor, name), READONLY, nullptr},
    {"info", T_OBJECT_EX, offsetof(SymbolDescriptor, info), READONLY, nullptr},
    {"warm", T_BOOL, offsetof(SymbolDescriptor, warm), READONLY, nullptr},
    {nullptr, 0, 0, 0, nullptr}
  };

  PyTypeObject SymbolDescriptorType = { PyVarObject_HEAD_INIT(nullptr, 0) };

  bool prepare_symbol_descriptor_type()
  {
    if(SymbolDescriptorType.tp_name != nullptr) return true;
    SymbolDescriptorType.tp_name = "_curryrtbindings.SymbolDescriptor";
    SymbolDescriptorType.tp_basicsize = sizeof(SymbolDescriptor);
    SymbolDescriptorType.tp_flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC;
    SymbolDescriptorType.tp_traverse = symbol_descriptor_traverse;
    SymbolDescriptorType.tp_clear = symbol_descriptor_clear;
    SymbolDescriptorType.tp_dealloc = symbol_descriptor_dealloc;
    SymbolDescriptorType.tp_init = symbol_descriptor_init;
    SymbolDescriptorType.tp_new = PyType_GenericNew;
    SymbolDescriptorType.tp_free = PyObject_GC_Del;
    SymbolDescriptorType.tp_descr_get = symbol_descriptor_get;
    SymbolDescriptorType.tp_descr_set = symbol_descriptor_set;
    SymbolDescriptorType.tp_members = symbol_descriptor_members;
    return PyType_Ready(&SymbolDescriptorType) == 0;
  }

  void register_host_locks(pybind11::module_ mod)
  {
    namespace py = pybind11;
#ifndef _WIN32
    ProductDescriptor::register_fork();
#endif
    py::object locking = py::module_::import("curry.utility.locking");
    py::object drain = locking.attr("_drain");
    drain_logs = drain.release().ptr();
    py::class_<HostLock>(mod, "_HostLock")
      .def(py::init<bool>());
    py::class_<ProductUsers>(mod, "_ProductUsers")
      .def(py::init<>())
      .def("increment", &ProductUsers::increment)
      .def_readonly("value", &ProductUsers::value);
    py::class_<ProductLockExit>(mod, "_ProductLockExit")
      .def(py::init([](
          long long pid, py::object path, py::object mutex,
          py::object registry, py::object locks, py::object descriptors)
        { return new ProductLockExit(pid, path, mutex, registry,
                                     locks, descriptors); }))
      .def("__enter__", &ProductLockExit::enter)
      .def("__exit__", [](ProductLockExit & self, py::args) { self(); })
      .def_readonly("mutex", &ProductLockExit::mutex)
      .def_readonly("_descriptor", &ProductLockExit::fd)
      .def_property_readonly("_waiting", [](ProductLockExit & self)
        { return self.waiting.load(); })
      .def("open", &ProductLockExit::open)
      .def("_signal_at_entry", [](ProductLockExit & self, int step, int sig)
        { self.entry_step = step; self.entry_signal = sig; })
      .def("_fail_once", [](ProductLockExit & self, int operation)
        { self.fail_once = operation; })
      .def("_close_result", [](ProductLockExit & self, int error, int sig)
        { self.close_error = error; self.close_signal = sig; })
      .def("__call__", &ProductLockExit::operator());
    py::class_<Holding>(mod, "_Holding")
      .def(py::init<>())
      .def("__enter__", [](Holding &)
        {
          ++lock_depth;
          try
          { if(PyErr_CheckSignals() < 0) throw py::error_already_set(); }
          catch(...) { leave_lock(); throw; }
        })
      .def("__exit__", [](Holding &, py::args) { leave_lock(); });
    mod.def("_locks_held", &python_lock_held);
    // Locks constructed during package bootstrap have never escaped to a
    // public caller. Upgrade them before enabling the runtime boundary.
    for(auto item: locking.attr("_bootstrap_locks"))
    {
      py::object lock = py::reinterpret_borrow<py::object>(item);
      lock.attr("_native_state") = mod.attr("_HostLock")(lock.attr("_recursive"));
    }
    locking.attr("_bootstrap_locks").attr("clear")();
    locking.attr("_native") = mod;
    locking.attr("holding") = mod.attr("_Holding");
    locking.attr("_held") = mod.attr("_locks_held");
    locking.attr("check_entry") = mod.attr("_check_reentrancy");
    mod.def("_set_logs_pending", [](bool pending) { logs_pending = pending; });
    locking.attr("_set_logs_pending") = mod.attr("_set_logs_pending");
    mod.def("_drain_logs", &drain_messages);
    mod.def("_signal_at_drain_transition", [](std::string const & step, int sig)
      {
        if(step == "snapshot") drain_snapshot_signal = sig;
        else if(step == "between") drain_between_signal = sig;
        else throw py::value_error("unknown drain transition");
      });
    logs_pending = py::len(py::getattr(locking.attr("_local"), "messages", py::list())) != 0;
    py::object cls = locking.attr("Lock");
    cls.attr("acquire") = py::cpp_function([](py::object self, bool blocking, double timeout)
      { return lock_state(self).acquire(blocking, timeout); }, py::is_method(cls),
      py::arg("blocking") = true, py::arg("timeout") = -1);
    cls.attr("release") = py::cpp_function([](py::object self)
      { lock_state(self).release(); }, py::is_method(cls));
    cls.attr("__enter__") = py::cpp_function([](py::object self)
      { lock_state(self).acquire(true, -1); return self; }, py::is_method(cls));
    cls.attr("__exit__") = py::cpp_function([](py::object self, py::args)
      { lock_state(self).release(); }, py::is_method(cls));
    cls.attr("locked") = py::cpp_function([](py::object self)
      { return lock_state(self).owner.load() != 0; }, py::is_method(cls));
    cls.attr("_signal_at_transition") = py::cpp_function(
      [](py::object self, std::string const & step, int sig)
      {
        auto & lock = lock_state(self);
        if(step == "acquire") lock.acquire_signal = sig;
        else if(step == "release") lock.release_signal = sig;
        else throw py::value_error("unknown lock transition");
      }, py::is_method(cls));
  }
  void python_wait(void (*wait)(void *), void * data)
  {
    // Native destructors can enter the heap without a bound-function
    // frame.  They obey the same lock order as an ordinary Python entry.
    if(PyGILState_Check())
    {
      pybind11::gil_scoped_release release;
      wait(data);
    }
    else wait(data);
  }

  void python_poll()
  {
    pybind11::gil_scoped_acquire gil;
    if(PyErr_CheckSignals() < 0)
      throw pybind11::error_already_set();
  }
}

PYBIND11_MODULE(_curryrtbindings, mod, pybind11::mod_gil_not_used())
{
  mod.def("_fork_prepare", &curryrt::fork_prepare);
  mod.def("_fork_check", &curryrt::fork_check);
  mod.def("_fork_poisoned", &curryrt::fork_poisoned);
  mod.def("_fork_work_begin", &curryrt::fork_work_begin);
  mod.def("_fork_work_end", &curryrt::fork_work_end);
  mod.def("_command_call", &command_call);
#ifndef _WIN32
  mod.def("_command_posix_call", &command_posix_call);
#endif
  mod.def("_fork_abandon", [](pybind11::object value) {
    // Retain inherited executable owners without invoking LLVM destructors
    // or acquiring any of the vanished compiler thread's internal locks.
    (void) new pybind11::object(std::move(value));
  });
  mod.def("_check_reentrancy", &curryrt::check_reentrancy);
  {
    pybind11::object exceptions = pybind11::module_::import("curry.exceptions");
    fast_fork_error = pybind11::object(exceptions.attr("ForkError")).release().ptr();
    fast_reentrancy_error = pybind11::object(exceptions.attr("ReentrancyError")).release().ptr();
    descriptor_session_key = PyUnicode_FromString(".session");
    descriptor_interp_key = PyUnicode_FromString(".interp");
    descriptor_retired_key = PyUnicode_FromString(".retired");
    if(descriptor_session_key == nullptr || descriptor_interp_key == nullptr
        || descriptor_retired_key == nullptr)
      throw pybind11::error_already_set();
    PyUnicode_InternInPlace(&descriptor_session_key);
    PyUnicode_InternInPlace(&descriptor_interp_key);
    PyUnicode_InternInPlace(&descriptor_retired_key);
    if(!prepare_symbol_descriptor_type()) throw pybind11::error_already_set();
    mod.add_object("_SymbolDescriptor", pybind11::reinterpret_borrow<pybind11::object>(
        reinterpret_cast<PyObject *>(&SymbolDescriptorType)));
  }
  register_host_locks(mod);
  curryrt::set_host_lock_held(&python_lock_held);
  // Group native metadata operations and their Python publication without
  // acquiring a Python mutex before a heap wait. Never used for stepping.
  mod.def("_metadata_call", [](pybind11::function action) { return action(); },
      curryrt::python::heap_access());
  mod.def("_heap_drain", []
    {
      pybind11::gil_scoped_release release;
      curryrt::HeapScope heap;
      curryrt::heap_drain();
    });
  curryrt::set_host_poll(&python_poll);
  curryrt::set_host_wait(&python_wait);
  curryrt::python::register_checker(mod);
  curryrt::python::register_constants(mod);
  curryrt::python::register_dynload(mod);
  curryrt::python::register_evaluator(mod);
  curryrt::python::register_exceptions(mod);
  curryrt::python::register_fingerprint(mod);
  curryrt::python::register_graph(mod);
  curryrt::python::register_icurry(mod);
  curryrt::python::register_module(mod);
  curryrt::python::register_tiered(mod);
}
