#include "curryrt/object_digest.hpp"
#include <cstring>
#include <algorithm>

namespace curryrt
{
  namespace
  {
    uint32_t rotate(uint32_t x, unsigned n) { return (x >> n) | (x << (32 - n)); }
    void block(uint32_t * h, unsigned char const * p)
    {
      static uint32_t const k[] = {
        0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
        0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
        0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
        0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
        0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
        0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
        0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
        0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
      };
      uint32_t w[64];
      for(unsigned i=0; i<16; ++i)
        w[i] = uint32_t(p[4*i])<<24 | uint32_t(p[4*i+1])<<16 |
               uint32_t(p[4*i+2])<<8 | p[4*i+3];
      for(unsigned i=16; i<64; ++i)
      {
        auto x = w[i-15], y = w[i-2];
        w[i] = w[i-16] + (rotate(x,7)^rotate(x,18)^(x>>3)) + w[i-7]
             + (rotate(y,17)^rotate(y,19)^(y>>10));
      }
      auto a=h[0], b=h[1], c=h[2], d=h[3], e=h[4], f=h[5], g=h[6], v=h[7];
      for(unsigned i=0; i<64; ++i)
      {
        auto t = v + (rotate(e,6)^rotate(e,11)^rotate(e,25)) + ((e&f)^(~e&g)) + k[i] + w[i];
        auto u = (rotate(a,2)^rotate(a,13)^rotate(a,22)) + ((a&b)^(a&c)^(b&c));
        v=g; g=f; f=e; e=d+t; d=c; c=b; b=a; a=t+u;
      }
      h[0]+=a; h[1]+=b; h[2]+=c; h[3]+=d; h[4]+=e; h[5]+=f; h[6]+=g; h[7]+=v;
    }
  }

  void ObjectDigest::update(unsigned char const * data, size_t count)
  {
    size += count;
    if(used)
    {
      auto n=std::min(count,64-used);
      std::memcpy(tail+used,data,n);
      used+=n; data+=n; count-=n;
      if(used==64) { block(h,tail); used=0; }
    }
    while(count>=64) { block(h,data); data+=64; count-=64; }
    if(count) { std::memcpy(tail,data,count); used=count; }
  }
  std::string ObjectDigest::finish()
  {
    unsigned char final[128] = {};
    std::memcpy(final,tail,used);
    final[used]=0x80;
    size_t end=used<56 ? 64 : 128;
    uint64_t bits=size*8;
    for(unsigned i=0;i<8;++i) final[end-1-i]=(bits>>(8*i))&255;
    block(h,final);
    if(end==128) block(h,final+64);
    std::string result;
    for(auto word: h)
      for(int shift=28;shift>=0;shift-=4)
        result += "0123456789abcdef"[(word>>shift)&15];
    return result;
  }
  std::string object_sha256(unsigned char const * data, size_t size)
  {
    ObjectDigest digest;
    digest.update(data,size);
    return digest.finish();
  }
}
