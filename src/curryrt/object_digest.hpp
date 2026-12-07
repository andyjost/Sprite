#pragma once
#include <cstddef>
#include <cstdint>
#include <string>

namespace curryrt
{
  // Private loader utility; no dependency on the generated-code headers.
  class ObjectDigest
  {
    uint32_t h[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,
                     0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    unsigned char tail[64] = {};
    uint64_t size = 0;
    size_t used = 0;
  public:
    void update(unsigned char const *, size_t);
    std::string finish();
  };
  std::string object_sha256(unsigned char const *, size_t);
}
