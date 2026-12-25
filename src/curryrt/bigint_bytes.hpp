#pragma once
#include "curryrt/bigint.hpp"
#include <cstddef>

namespace curryrt
{
  // Private Python interchange, absent from curryrt.hpp and generated code.
  // Magnitude bytes are little-endian; the sign is separate.
  Node * integer_from_bytes(unsigned char const *, size_t, bool negative,
                           bool literal=false);
  size_t integer_import_work();
  std::string integer_to_bytes(Node *, bool & negative);
  size_t integer_export_work();
}
