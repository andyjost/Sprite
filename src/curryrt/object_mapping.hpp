#pragma once
#include "curryrt/exceptions.hpp"
#include <cstdint>
#include <string>
#include <vector>

namespace curryrt
{
  struct ObjectMapping
  {
    std::string name, requested_path, load_path, sha256, failure;
    uint64_t size = 0, device = 0, inode = 0;
    bool identity = false, first = false;
    std::string state = "opening";
    void * handle = nullptr;
    bool found_mapped = false, evidence_after_mapping = false;
    double digest_seconds = 0, read_seconds = 0, inspect_seconds = 0;
    double loader_seconds = 0, wait_seconds = 0;
    double inventory_seconds = 0, open_seconds = 0;
  };

  struct MappingRefusal : DynloadError { using DynloadError::DynloadError; };
  // Deterministic native regression seam; disabled unless explicitly armed.
  void mapping_test_adoption_failure(bool);
  void mapping_adoption_checkpoint();
  void mapping_acquire(void *);
  void mapping_release(void *);
  void mapping_pin(void *);
  std::string mapping_inventory_error();
  void mapping_rethrow_refusal(std::string const &);

  // Callers hold the heap gate throughout open, binding and adoption.
  // The returned handle is borrowed from the process record, owned by the record. Standalone owners call acquire/release.
  void * mapping_open(std::string const & requested, std::string const & path,
                      std::string const & name, bool * os_failed = nullptr);
  void mapping_preflight(std::string const & name);
  void mapping_bound(void *);
  void mapping_failed(void *, std::string const &);
  void mapping_check(void *);
  std::vector<ObjectMapping> object_mappings(std::string const & name);
  ObjectMapping object_file_digest(std::string const & path);
  bool first_object_matches(std::string const & name, std::string const & path);
}
