#include "curryrt/curryrt.hpp"
#include "curryrt/bigint.hpp"
#include "curryrt/module.hpp"
#include <charconv>
#include <cstdint>
#include <cstring>
#include <limits>
#include <string>
#include <vector>

// This is the only translation unit that includes the vendored implementation.
// XXH_INLINE_ALL gives every xxHash function internal linkage.
#define XXH_INLINE_ALL
#include "xxhash.h"

using namespace curryrt;

namespace
{
  static_assert(sizeof(unboxed_float_type) == sizeof(uint64_t)
      && std::numeric_limits<unboxed_float_type>::is_iec559
      && std::numeric_limits<unboxed_float_type>::digits == 53
      && std::numeric_limits<unboxed_float_type>::max_exponent == 1024,
      "Data.FloatBits requires IEEE binary64 Float");

  // BigInt nodes are canonical: all signed 64-bit values use Int_Info.
  // Parse larger positive values exactly, without conversion through double.
  bool word(Node * node, uint64_t & value, bool allow_signed)
  {
    if(!is_bigint(node))
    {
      auto integer = NodeU{node}.int_->value;
      if(!allow_signed && integer < 0) return false;
      value = static_cast<uint64_t>(integer);
      return true;
    }
    auto text = integer_string(node);
    auto parsed = std::from_chars(text.data(), text.data() + text.size(), value);
    return parsed.ec == std::errc() && parsed.ptr == text.data() + text.size();
  }

  Node * box_word(uint64_t value)
  {
    if(value <= uint64_t(std::numeric_limits<unboxed_int_type>::max()))
      return int_(static_cast<unboxed_int_type>(value));
    return integer(std::to_string(value).c_str());
  }

  // Extend the path in place, as the registered Python bridge does. Copying
  // the whole Variable at each cons cell would make the walk quadratic.
  void descend(Variable & value, Cursor parent, index_type index)
  {
    auto child = parent[index];
    value.target = child.target;
    value.realpath.append(child.realpath.begin(), child.realpath.end());
    value.guards.append(child.guards.begin(), child.guards.end());
  }

  tag_type hash_words(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    Variable value = root[0];
    std::vector<unsigned char> bytes;
    size_t index = 0;
    for(;; ++index)
    {
      auto tag = rts->hnf(C, &value);
      if(tag < T_CTOR) return tag;
      if(tag == T_NIL) break;
      Cursor cell = value.target;
      auto path_size = value.realpath.size();
      auto guards_size = value.guards.size();
      descend(value, cell, 0);
      tag = rts->hnf(C, &value);
      if(tag < T_CTOR) return tag;
      uint64_t bits;
      if(!word(value.target, bits, true))
      {
        C->set_error("Data.Hash.xxh3_128Words: element at index "
            + std::to_string(index) + " outside [-2^63, 2^64-1]");
        return E_ERROR;
      }
      for(unsigned shift = 0; shift < 64; shift += 8)
        bytes.push_back(static_cast<unsigned char>(bits >> shift));
      value.realpath.resize(path_size);
      value.guards.resize(guards_size);
      descend(value, cell, 1);
    }
    auto hash = XXH3_128bits(bytes.data(), bytes.size());
    Node * high = box_word(hash.high64);
    Node * low = box_word(hash.low64);
    Node * base = integer("18446744073709551616");
    root->forward_to(integer_binary('+', integer_binary('*', high, base), low));
    return T_FWD;
  }

  tag_type float_to_bits(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    Variable value = root[0];
    auto tag = rts->hnf(C, &value);
    if(tag < T_CTOR) return tag;
    uint64_t bits;
    std::memcpy(&bits, &NodeU{value.target}.float_->value, sizeof(bits));
    root->forward_to(box_word(bits));
    return T_FWD;
  }

  tag_type bits_to_float(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    Variable value = root[0];
    auto tag = rts->hnf(C, &value);
    if(tag < T_CTOR) return tag;
    uint64_t bits;
    if(!word(value.target, bits, false))
    {
      C->set_error("Data.FloatBits.bitsToFloat: argument outside [0, 2^64-1]");
      return E_ERROR;
    }
    unboxed_float_type result;
    std::memcpy(&result, &bits, sizeof(bits));
    return root->rewrite(&Float_Info, result);
  }

  InfoTable const hash_info {T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
      "xxh3_128Words", "p", hash_words, nullptr};
  InfoTable const to_bits_info {T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
      "floatToBits", "p", float_to_bits, nullptr};
  InfoTable const from_bits_info {T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
      "bitsToFloat", "p", bits_to_float, nullptr};

  int const registered = [] {
    Module::register_primitive("Data.Hash.xxh3_128Words", &hash_info);
    Module::register_primitive("Data.FloatBits.floatToBits", &to_bits_info);
    Module::register_primitive("Data.FloatBits.bitsToFloat", &from_bits_info);
    return 0;
  }();
}
