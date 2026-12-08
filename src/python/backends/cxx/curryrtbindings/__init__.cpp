#include "pybind11/pybind11.h"
#include "curryrt/evaluation.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/platform.hpp"
#include "heap.hpp"
#include <atomic>
#include <cerrno>
#include <csignal>
#include <exception>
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

  // Product ownership must be retired without Python bytecode between the
  // individual stores. Two enclosing finally clauses may call this ticket;
  // the second call also covers an interrupt before the first call starts.
  struct ProductLockExit
  {
    long long pid;
    pybind11::object path, mutex, registry, locks, descriptors, held;
    int fd = -1;
    int close_error = 0, close_signal = 0;
    bool done = false;
    ProductLockExit(long long pid, pybind11::object path,
        pybind11::object mutex, pybind11::object registry,
        pybind11::object locks, pybind11::object descriptors)
      : pid(pid), path(path), mutex(mutex), registry(registry),
        locks(locks), descriptors(descriptors)
    {}
    void file(int descriptor, pybind11::object entries)
    { fd = descriptor; held = entries; }
    void operator()()
    {
      namespace py = pybind11;
      if(done || pid != curryrt::platform::process_id()) return;
      int close_result = 0, close_errno = 0;
      std::exception_ptr failure;
      auto finish = [&](auto action)
      {
        try { action(); }
        catch(...) { if(!failure) failure = std::current_exception(); }
      };
      lock_state(registry).acquire_deferred();
      done = true;
      if(fd >= 0)
      {
        // These containers hold only exact strings and integers. Use the C
        // APIs so method calls cannot allocate GC-tracked argument tuples.
        finish([&] {
          if(PyDict_Contains(held.ptr(), path.ptr()) == 1 &&
              PyDict_DelItem(held.ptr(), path.ptr()) < 0)
            throw py::error_already_set();
        });
        finish([&] {
          py::int_ descriptor(fd);
          if(PySet_Discard(descriptors.ptr(), descriptor.ptr()) < 0)
            throw py::error_already_set();
        });
        // Match os.close: close once, including after EINTR. Linux retires
        // the descriptor before a close error; Darwin's fp_close_and_unlock
        // also frees it on its error path. Retrying could close a reused fd.
        // Windows owns a CRT descriptor from os.open: _close retires both
        // that descriptor and its OS handle (and releases its byte lock).
        // No Python errno handling until the mutexes have been released.
        {
          py::gil_scoped_release unlocked;
#ifdef _WIN32
          close_result = ::_close(fd);
#else
          close_result = ::close(fd);
#endif
          close_errno = errno;
        }
        // Inject the native result at its consumption point, after closing
        // the real descriptor. Never call Python from this test seam.
        if(close_error)
        {
          close_result = -1;
          close_errno = close_error;
          if(close_signal) std::raise(close_signal);
        }
      }
      // Keep the removed entry alive until after both releases. Its mutex
      // reference must not be destroyed under the registry mutex.
      py::object retired;
      finish([&]
      {
        PyObject * entry = PyDict_GetItemWithError(locks.ptr(), path.ptr());
        if(!entry) throw py::error_already_set();
        retired = py::reinterpret_borrow<py::object>(entry);
        size_t users = PyLong_AsSize_t(PyList_GetItem(entry, 1));
        if(PyErr_Occurred()) throw py::error_already_set();
        if(users == 1)
        {
          if(PyDict_DelItem(locks.ptr(), path.ptr()) < 0)
            throw py::error_already_set();
        }
        else
        {
          PyObject * remaining = PyLong_FromSize_t(users - 1);
          if(!remaining) throw py::error_already_set();
          if(PyList_SetItem(entry, 1, remaining) < 0)
            throw py::error_already_set();
        }
      });
      // Neither transition may dispatch a handler while the other mutex is
      // held: a handler may wait for a worker entering the product registry.
      finish([&] { lock_state(mutex).release(false); });
      finish([&] { lock_state(registry).release(false); });
      if(failure) std::rethrow_exception(failure);
      if(close_result < 0)
      {
        errno = close_errno;
        PyErr_SetFromErrno(PyExc_OSError);
        throw py::error_already_set();
      }
      if(PyErr_CheckSignals() < 0) throw py::error_already_set();
    }
  };

  void register_host_locks(pybind11::module_ mod)
  {
    namespace py = pybind11;
    py::object locking = py::module_::import("curry.utility.locking");
    py::object drain = locking.attr("_drain");
    drain_logs = drain.release().ptr();
    py::class_<HostLock>(mod, "_HostLock")
      .def(py::init<bool>());
    py::class_<ProductLockExit>(mod, "_ProductLockExit")
      .def(py::init([](
          long long pid, py::object path, py::object mutex,
          py::object registry, py::object locks, py::object descriptors)
        { return new ProductLockExit(pid, path, mutex, registry,
                                     locks, descriptors); }))
      .def("file", &ProductLockExit::file)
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
