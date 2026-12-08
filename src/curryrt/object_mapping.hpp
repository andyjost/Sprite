#pragma once
#include "curryrt/exceptions.hpp"
#include <cstdint>
#include <string>
#include <memory>
#include <thread>
#include <vector>

namespace curryrt
{
  struct ObjectMapping
  {
    std::string name, requested_path, load_path, sha256, failure;
    uint64_t size = 0, device = 0, inode = 0, mtime_ns = 0;
    bool digest_supplied = false;
    bool identity = false, first = false;
    std::string state = "opening";
    void * handle = nullptr;
    std::string recipe;
    uint64_t bytes_read=0, bytes_hashed=0, file_opens=0, file_stats=0;
    double digest_seconds = 0, read_seconds = 0, inspect_seconds = 0;
    double loader_seconds = 0, wait_seconds = 0;
    double open_seconds = 0, lock_seconds = 0;
  };

  struct MappingRefusal : DynloadError { using DynloadError::DynloadError; };
  // Deterministic native regression seam; disabled unless explicitly armed.
  struct MappingTestFault
  {
    explicit MappingTestFault(std::string point);
    ~MappingTestFault();
    MappingTestFault(MappingTestFault const &) = delete;
    MappingTestFault & operator=(MappingTestFault const &) = delete;
    void check_thread() const;
    std::shared_ptr<std::string> token;
    std::thread::id thread;
  };
  void mapping_adoption_checkpoint();
  struct TieredJob;
  struct TieredResult;
  TieredResult tiered_adopt_evidence(TieredJob, bool, std::string const &, intptr_t);
  void mapping_conflict(std::string const &);
  bool mapping_taken(std::string const &);
  void mapping_require(std::string const & name, std::string const & path,
                       std::string const & recipe = "");
  bool mapping_is_refusal(std::string const &);
  void mapping_rethrow_refusal(std::string const &);

  // Hold the heap across reservation and OS open. The caller retains its
  // outer hold through binding and initialization.
  // The returned handle is borrowed; the process record retains it for life.
  void * mapping_open(std::string const & requested, std::string const & path,
                      std::string const & name, bool * os_failed = nullptr,
                      std::string const & digest = "", intptr_t descriptor = -1,
                      std::string const & recipe = "");
  void mapping_preflight(std::string const & name);
  void mapping_bound(void *);
  void mapping_failed(void *, std::string const &);
  void mapping_check(void *);
  std::vector<ObjectMapping> object_mappings(std::string const & name);
  ObjectMapping mapping_counters();
  ObjectMapping object_file_digest(std::string const & path);
  bool first_object_matches(std::string const & name, std::string const & path);
}
