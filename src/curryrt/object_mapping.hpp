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
    uint64_t size = 0, device = 0, inode = 0, mtime_ns = 0;
    bool digest_supplied = false;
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
  struct MappingTestFault
  {
    explicit MappingTestFault(std::string point);
    ~MappingTestFault();
    MappingTestFault(MappingTestFault const &) = delete;
    MappingTestFault & operator=(MappingTestFault const &) = delete;
    std::string point;
    MappingTestFault * previous;
  };
  void mapping_adoption_checkpoint();
  struct MappingEvidence
  {
    explicit MappingEvidence(ObjectMapping const & facts);
    ~MappingEvidence();
    MappingEvidence(MappingEvidence const &) = delete;
    MappingEvidence & operator=(MappingEvidence const &) = delete;
    ObjectMapping facts;
    ObjectMapping const * previous;
  };
  void mapping_conflict(std::string const &);
  bool mapping_taken(std::string const &);
  void mapping_require(std::string const & name, std::string const & path);
  std::string mapping_inventory_error();
  bool mapping_is_refusal(std::string const &);
  void mapping_rethrow_refusal(std::string const &);

  // Callers hold the heap gate throughout open, binding and adoption.
  // The returned handle is borrowed; the process record retains it for life.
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
