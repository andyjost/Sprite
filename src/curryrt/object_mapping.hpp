#pragma once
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
    double digest_seconds = 0;
  };

  // Callers hold the heap gate throughout open, binding and adoption.
  // The returned handle is borrowed from the process record, never closed.
  void * mapping_open(std::string const & requested, std::string const & path,
                      std::string const & name);
  void mapping_preflight(std::string const & name);
  void mapping_bound(void *);
  void mapping_failed(void *, std::string const &);
  void mapping_check(void *);
  std::vector<ObjectMapping> object_mappings(std::string const & name);
  ObjectMapping object_file_digest(std::string const & path);
  bool first_object_matches(std::string const & name, std::string const & path);
}
