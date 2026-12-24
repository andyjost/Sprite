#include "curryrt/curryrt.hpp"
#include "curryrt/bigint.hpp"
#include "curryrt/currylib/prelude.hpp"
#include "curryrt/module.hpp"
#include <charconv>
#include <cstdint>
#include <cstring>
#include <limits>
#include <string>
#include <array>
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
  // Compare before decimal conversion: the accepted conversion is at most
  // 20 digits, even when the rejected input occupies millions of bits.
  bool word(Node * node, uint64_t & value, bool allow_signed)
  {
    if(!is_bigint(node))
    {
      auto integer = NodeU{node}.int_->value;
      if(!allow_signed && integer < 0) return false;
      value = static_cast<uint64_t>(integer);
      return true;
    }
    static Node * const zero = literal_node(&Int_Info, Arg(unboxed_int_type(0)));
    static Node * const maximum = integer("18446744073709551615", true);
    if(integer_compare(node, zero) < 0 || integer_compare(node, maximum) > 0)
      return false;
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

  std::string rejected_word(Node * node)
  {
    static Node * const zero = literal_node(&Int_Info, Arg(unboxed_int_type(0)));
    // A bounded description, with no conversion of the rejected magnitude.
    if(integer_compare(node, zero) < 0)
      return is_bigint(node) ? "negative integer with at least 64 magnitude bits"
                            : "negative signed 64-bit integer";
    return "positive integer with more than 64 bits";
  }

  // The prefix contains only checked integer values, in reverse order.
  // It is immutable graph data: pull-tabs share it safely, and the collector
  // sees it through the continuation. No native state survives a step.
  tag_type hash_finish(Cursor root, Node * prefix)
  {
    std::vector<uint64_t> words;
    for(Node * cell = prefix; cell->info->tag != T_NIL;
        cell = NodeU{cell}.cons->tail)
    {
      uint64_t bits;
      bool const valid = word(NodeU{cell}.cons->head, bits, true);
      assert(valid);
      (void) valid;
      words.push_back(bits);
    }
    XXH3_state_t state;
    XXH3_128bits_reset(&state);
    std::array<unsigned char, 1024> bytes;
    size_t used = 0;
    for(auto it = words.rbegin(); it != words.rend(); ++it)
    {
      for(unsigned shift = 0; shift < 64; shift += 8)
        bytes[used++] = static_cast<unsigned char>(*it >> shift);
      if(used == bytes.size())
      {
        XXH3_128bits_update(&state, bytes.data(), used);
        used = 0;
      }
    }
    XXH3_128bits_update(&state, bytes.data(), used);
    auto hash = XXH3_128bits_digest(&state);
    Node * high = box_word(hash.high64);
    Node * low = box_word(hash.low64);
    static Node * const base = integer("18446744073709551616", true);
    root->forward_to(integer_binary('+', integer_binary('*', high, base), low));
    return T_FWD;
  }

  extern InfoTable const hash_next_info;

  tag_type hash_next(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    for(;;)
    {
      Variable list = root[0];
      auto tag = rts->hnf(C, &list);
      if(tag < T_CTOR) return tag;
      Node * prefix = root->successors()[1].node;
      if(tag == T_NIL) return hash_finish(root, prefix);
      Variable head = list[0];
      tag = rts->hnf(C, &head);
      if(tag < T_CTOR) return tag;
      auto index = root->successors()[2].cid;
      uint64_t bits;
      if(!word(head.target, bits, true))
      {
        C->set_error("Data.Hash.xxh3_128Words: element at index "
            + std::to_string(index) + " outside [-2^63, 2^64-1]: "
            + rejected_word(head.target));
        return E_ERROR;
      }
      // Advance only after checking the head. Tail guards are preserved by
      // successor_node; hnf alone handles choices, failure and free cells.
      // Publish the progress before the next demand can interrupt this step.
      root->rewrite(&hash_next_info, list.successor_node(1),
          cons(head.target, prefix), index + 1);
    }
  }

  InfoTable const hash_next_info {T_FUNC, 3, sizeof(Node3), F_STATIC_OBJECT,
      "xxh3_128Words.next", "ppi", hash_next, nullptr};

  tag_type hash_words(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    root->forward_to(Node::create(&hash_next_info,
        root->successor_node(0), nil(), xid_type(0)));
    // Enter the continuation in this same step: a ground call still takes
    // one rewrite, and introduces no rotation between already-ground words.
    compress_fwd_chain(root);
    return hash_next(rts, C);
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
      C->set_error("Data.FloatBits.bitsToFloat: argument outside [0, 2^64-1]: "
          + rejected_word(value.target));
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
