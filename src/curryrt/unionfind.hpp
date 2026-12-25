#pragma once
#include "curryrt/fwd.hpp"
#include "curryrt/densemap.hpp"
#include <algorithm>
#include <iosfwd>
#include <vector>

namespace curryrt
{
  struct UnionFind
  {
    UnionFind() = default;
    struct Item
    {
      xid_type parent;
      size_t size = 1;
      // The rank forest is independent of the representative chosen by
      // the historical weights above (which can double and wrap). Only
      // its roots use representative/rank. This preserves every public
      // group id while bounding a find by log2(number of members) links.
      xid_type link;
      xid_type representative;
      unsigned rank = 0;
    };
    // Absent identifiers are singleton classes. Only identifiers passed to
    // unite need entries, independently of the process-wide counter.
    DenseMap<Item> data;
    // Endpoints of real unions, in insertion order. Every member of a
    // non-singleton class occurs here, so the collector can keep its free
    // variable alive without scanning the identifier space.
    StoreLog united;

    xid_type root(xid_type) const;
    bool find(xid_type, xid_type) const;
    void unite(xid_type, xid_type);

    friend std::ostream & operator<<(std::ostream &, UnionFind const &);

  private:

    xid_type get(xid_type) const;
    xid_type leader(xid_type) const;
    Item item(xid_type) const;
  };
}

#include "curryrt/unionfind.hxx"
