#pragma once
#include <cstddef>
#include <cstdint>
#include <string>

namespace curryrt
{
  // Private loader utility; no dependency on the generated-code headers.
  std::string object_sha256(unsigned char const *, size_t);
}
