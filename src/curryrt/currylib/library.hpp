#pragma once
#include <string>
#include <functional>
#include <exception>
#include "curryrt/fwd.hpp"

namespace curryrt
{
  // Private work counters for the term-inspection regression tests. Access
  // under the heap lock, just like the primitive itself. Reading resets them.
  struct InspectWork
  {
    size_t nodes = 0, edges = 0, path_items = 0, guard_items = 0;
    size_t scan_steps = 0;
    size_t class_items = 0, name_lookups = 0, constructor_lookups = 0, integer_hashes = 0;
    size_t frame_items = 0, path_peak = 0, frames_peak = 0, seen_peak = 0;
  };
  InspectWork inspect_work(bool enable);
  bool test_inspection_guards(size_t depth);

  bool is_handle(InfoTable const * info);
  bool is_socket(InfoTable const * info);
  Node * make_host_handle(int token, bool socket);
  int host_handle_token(Node * node, bool socket);
  // Propagate the evaluating worker's cancellation to hosted IO waits.
  struct HostIOScope
  {
    RuntimeState * previous;
    explicit HostIOScope(RuntimeState *);
    ~HostIOScope();
  };
  bool host_io_cancelled();
  // Host control flow must bypass native IO error handlers.
  struct stream_control { std::exception_ptr cause; };
  void shutdown_handles();
  void drain_retired_sockets();
  bool test_handle_shutdown_race();
  bool test_handle_mutex_held();
  void release_handle(Node * node);
  void gc_register_handle(Node * node);
  // The Python host supplies current standard streams; files stay in C++.
  using stream_hook = std::function<std::string(int, std::string const &,
                                               std::string const &, long long)>;
  void set_stream_hook(stream_hook hook);
  std::string standard_stream(int stream, std::string const & operation,
                              std::string const & text = "", long long value = 0);
  bool is_io_ref(InfoTable const * info);

  // Supplied by the Python runtime at startup, including relocated installs.
  void set_install_prefix(std::string const & prefix);
}
