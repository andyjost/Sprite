#pragma once
#include "curryrt/fwd.hpp"
#include <cassert>
#include <iterator>
#include <stdexcept>
#include <type_traits>
#include <unordered_set>
#include <utility>

namespace curryrt
{
  // Internal work counters, shared by the runtime and its Python bindings.
  // Not part of curry.stats(). Access is serialized by the runtime heap lock.
  struct StoreCounters
  {
    size_t copied_blocks = 0;
    size_t allocated_blocks = 0;
    size_t read_blocks = 0;
    size_t iterated_blocks = 0;
    size_t released_blocks = 0;
    size_t union_hops = 0;
  };
  extern CURRYRT_DATA StoreCounters store_counters;

  // A scan owns its memo. Blocks and store handles must remain alive and
  // structurally unchanged until the scan ends; relocation is permitted.
  using StoreScanMemo = std::unordered_set<void const *>;

  // Sparse radix tree, with sixteen words (or fixed-size records) per leaf.
  // A copy holds one more reference to the root; a write detaches only its
  // path. Unlike fingerprint blocks, leaves have presence bits and full
  // values, and absent subtrees are null. The fingerprint's branch layout
  // and pool therefore cannot be used without changing their meaning.
  //
  // With radix depth H, lookup and update cost O(H), copying at most H+1
  // blocks. H <= (bits(xid_type)-1)/4. Size/empty/copy/swap cost O(1).
  // Iteration visits present leaves in key order, costing O(n + L*H) for
  // n entries in L leaves. It never scans gaps in the identifier space.
  // References/iterators must not survive a write to the same map.
  template<class T>
  class DenseMap
  {
    static_assert(std::is_trivially_copyable<T>::value, "store values are words");
    static constexpr unsigned SHIFT = 4, WIDTH = 1 << SHIFT, MASK = WIDTH - 1;
    struct Block { size_t refs = 1; };
    struct Branch: Block { Block * next[WIDTH] = {}; };
    using Entry = std::pair<xid_type, T>;
    struct Leaf: Block
    {
      unsigned used = 0;
      Entry entries[WIDTH] = {};
    };

    Block * tree = nullptr;
    unsigned height = 0;
    size_t count_ = 0;

    static void hold(Block * p) { if(p) ++p->refs; }
    static void release(Block * p, unsigned h)
    {
      if(!p || --p->refs) return;
      ++store_counters.released_blocks;
      if(h)
      {
        auto branch = static_cast<Branch *>(p);
        for(Block * child: branch->next) release(child, h - 1);
        delete branch;
      }
      else delete static_cast<Leaf *>(p);
    }

    static void writable(Block * & p, unsigned h)
    {
      if(!p)
      {
        p = h ? static_cast<Block *>(new Branch) : new Leaf;
        ++store_counters.allocated_blocks;
      }
      else if(p->refs > 1)
      {
        Block * copy;
        if(h)
        {
          auto branch = new Branch(*static_cast<Branch *>(p));
          for(Block * child: branch->next) hold(child);
          copy = branch;
        }
        else copy = new Leaf(*static_cast<Leaf *>(p));
        --p->refs;
        copy->refs = 1;
        p = copy;
        ++store_counters.copied_blocks;
        ++store_counters.allocated_blocks;
      }
    }

    bool fits(xid_type id) const
    {
      return height == (sizeof(id) * 8 - 1) / SHIFT
          || (id >> ((height + 1) * SHIFT)) == 0;
    }

    Leaf * read_leaf(xid_type id) const
    {
      if(!fits(id)) return nullptr;
      Block * p = tree;
      for(unsigned h = height; p && h; --h)
      {
        ++store_counters.read_blocks;
        p = static_cast<Branch *>(p)->next[(id >> (h * SHIFT)) & MASK];
      }
      if(p) ++store_counters.read_blocks;
      return static_cast<Leaf *>(p);
    }

    Leaf * write_leaf(xid_type id)
    {
      while(!fits(id))
      {
        auto branch = new Branch;
        ++store_counters.allocated_blocks;
        branch->next[0] = tree;
        tree = branch;
        ++height;
      }
      Block ** p = &tree;
      for(unsigned h = height; h; --h)
      {
        writable(*p, h);
        p = &static_cast<Branch *>(*p)->next[(id >> (h * SHIFT)) & MASK];
      }
      writable(*p, 0);
      return static_cast<Leaf *>(*p);
    }

    static void remove(Block * & p, unsigned h, xid_type id)
    {
      writable(p, h);
      if(h)
      {
        auto branch = static_cast<Branch *>(p);
        remove(branch->next[(id >> (h * SHIFT)) & MASK], h - 1, id);
        for(Block * child: branch->next) if(child) return;
        delete branch;
      }
      else
      {
        auto leaf = static_cast<Leaf *>(p);
        leaf->used &= ~(1u << (id & MASK));
        leaf->entries[id & MASK].second = T{};
        if(leaf->used) return;
        delete leaf;
      }
      p = nullptr;
      ++store_counters.released_blocks;
    }

    // Finds the first occupied leaf at or beyond id. Tree edges strictly
    // descend, so the walk needs no visited-node memo, only O(H) stack.
    static Leaf * lower_leaf(Block * p, unsigned h, xid_type id)
    {
      if(!p) return nullptr;
      ++store_counters.iterated_blocks;
      if(!h)
      {
        auto leaf = static_cast<Leaf *>(p);
        return leaf->used ? leaf : nullptr;
      }
      auto branch = static_cast<Branch *>(p);
      unsigned const start = (id >> (h * SHIFT)) & MASK;
      for(unsigned i = start; i < WIDTH; ++i)
        if(auto leaf = lower_leaf(branch->next[i], h - 1, i == start ? id : 0))
          return leaf;
      return nullptr;
    }

    // Prune shared subtrees before descent, including shared branches of
    // different versions. Count attempted visits so a repeated walk cannot
    // hide behind a deduplicated leaf callback. The fixed fanout makes a
    // scan of many handles O(distinct blocks + handles), expected, with
    // O(distinct blocks) memo space and O(height) stack.
    template<bool Mutable, class Visitor>
    static bool scan_blocks(Block * p, unsigned h, StoreScanMemo & memo,
                            Visitor & visit)
    {
      if(!p) return true;
      ++store_counters.iterated_blocks;
      if(!memo.insert(p).second) return true;
      if(h)
      {
        for(Block * child: static_cast<Branch *>(p)->next)
          if(!scan_blocks<Mutable>(child, h - 1, memo, visit)) return false;
      }
      else
      {
        auto leaf = static_cast<Leaf *>(p);
        for(unsigned i = 0; i < WIDTH; ++i)
          if(leaf->used & (1u << i))
          {
            using Reference = std::conditional_t<Mutable, Entry &, Entry const &>;
            if(!visit(static_cast<Reference>(leaf->entries[i]))) return false;
          }
      }
      return true;
    }

  public:
    DenseMap() = default;
    DenseMap(DenseMap const & other)
      : tree(other.tree), height(other.height), count_(other.count_)
      { hold(tree); }
    DenseMap(DenseMap && other) noexcept { swap(other); }
    DenseMap & operator=(DenseMap other) noexcept { swap(other); return *this; }
    ~DenseMap() { release(tree, height); }
    void swap(DenseMap & other) noexcept
    {
      std::swap(tree, other.tree);
      std::swap(height, other.height);
      std::swap(count_, other.count_);
    }
    size_t size() const { return count_; }
    bool empty() const { return count_ == 0; }

    template<bool Mutable> class Iterator
    {
      friend class DenseMap;
      DenseMap const * map = nullptr;
      Leaf * leaf = nullptr;
      unsigned offset = 0;
      Iterator(DenseMap const * m, Leaf * p, unsigned i): map(m), leaf(p), offset(i) {}
    public:
      using iterator_category = std::forward_iterator_tag;
      using value_type = Entry;
      using difference_type = std::ptrdiff_t;
      using reference = std::conditional_t<Mutable, Entry &, Entry const &>;
      using pointer = std::conditional_t<Mutable, Entry *, Entry const *>;
      Iterator() = default;
      reference operator*() const { return leaf->entries[offset]; }
      pointer operator->() const { return &**this; }
      bool operator==(Iterator const & rhs) const
        { return leaf == rhs.leaf && (!leaf || offset == rhs.offset); }
      bool operator!=(Iterator const & rhs) const { return !(*this == rhs); }
      Iterator & operator++()
      {
        xid_type const id = leaf->entries[offset].first;
        while(++offset < WIDTH)
          if(leaf->used & (1u << offset)) return *this;
        xid_type const next = (id | MASK) + 1;
        leaf = next && map->fits(next) ? lower_leaf(map->tree, map->height, next) : nullptr;
        offset = 0;
        if(leaf) while(!(leaf->used & (1u << offset))) ++offset;
        return *this;
      }
      Iterator operator++(int) { auto old = *this; ++*this; return old; }
    };
    using const_iterator = Iterator<false>;
    const_iterator end() const { return {this, nullptr, 0}; }
    const_iterator begin() const
    {
      auto leaf = lower_leaf(tree, height, 0);
      unsigned i = 0;
      if(leaf) while(!(leaf->used & (1u << i))) ++i;
      return {this, leaf, i};
    }
    const_iterator find(xid_type id) const
    {
      auto leaf = read_leaf(id);
      unsigned const offset = id & MASK;
      return leaf && (leaf->used & (1u << offset))
          ? const_iterator(this, leaf, offset) : end();
    }
    size_t count(xid_type id) const { return find(id) != end(); }
    T const & at(xid_type id) const
    {
      auto p = find(id);
      if(p == end()) throw std::out_of_range("dense store key");
      return p->second;
    }
    T & operator[](xid_type id)
    {
      auto leaf = write_leaf(id);
      unsigned const offset = id & MASK;
      if(!(leaf->used & (1u << offset)))
      {
        leaf->entries[offset] = {id, T{}};
        leaf->used |= 1u << offset;
        ++count_;
      }
      return leaf->entries[offset].second;
    }
    size_t erase(xid_type id)
    {
      if(!count(id)) return 0;
      remove(tree, height, id);
      --count_;
      return 1;
    }

    // The moving collector fixes physical pointers in every shared leaf.
    // This is relocation of the same value in all alternatives, not a
    // semantic write. All other iteration is const and cannot bypass COW.
    struct GcEntries
    {
      DenseMap & map;
      Iterator<true> begin() const
      {
        auto p = map.begin();
        return {&map, p.leaf, p.offset};
      }
      Iterator<true> end() const { return {&map, nullptr, 0}; }
    };
    GcEntries gc_entries() { return {*this}; }

    // A false callback aborts the scan. Discard the memo before retrying:
    // an interrupted subtree can contain entries not visited yet.
    template<class Visitor>
    bool scan(StoreScanMemo & memo, Visitor visit) const
      { return scan_blocks<false>(tree, height, memo, visit); }
    template<class Visitor>
    bool gc_scan(StoreScanMemo & memo, Visitor visit)
      { return scan_blocks<true>(tree, height, memo, visit); }
  };

  // Append-only log on the same blocks. Keys are positions, so duplicates
  // and insertion order survive forks exactly. Appends cost O(log n).
  class StoreLog
  {
    DenseMap<xid_type> entries;
  public:
    void push_back(xid_type id) { entries[entries.size()] = id; }
    size_t size() const { return entries.size(); }
    bool empty() const { return entries.empty(); }
    // Addressable positions; unlike a vector, no prefix reservation is
    // needed. Kept for internal clients of the former vector interface.
    size_t capacity() const { return NOLIMIT; }
    void swap(StoreLog & rhs) noexcept { entries.swap(rhs.entries); }
    struct iterator
    {
      using iterator_category = std::forward_iterator_tag;
      using value_type = xid_type;
      using difference_type = std::ptrdiff_t;
      using pointer = xid_type const *;
      using reference = xid_type const &;
      DenseMap<xid_type>::const_iterator p;
      reference operator*() const { return p->second; }
      iterator & operator++() { ++p; return *this; }
      bool operator!=(iterator const & rhs) const { return p != rhs.p; }
      bool operator==(iterator const & rhs) const { return p == rhs.p; }
    };
    iterator begin() const { return {entries.begin()}; }
    iterator end() const { return {entries.end()}; }
    template<class Visitor>
    bool scan(StoreScanMemo & memo, Visitor visit) const
      { return entries.scan(memo, [&](auto const & pair) { return visit(pair.second); }); }
  };
}
