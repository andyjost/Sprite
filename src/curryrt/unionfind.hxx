#include <algorithm>
#include <iostream>

namespace curryrt
{
  inline xid_type UnionFind::root(xid_type i) const
  {
    return this->item(this->leader(i)).representative;
  }

  inline UnionFind::Item UnionFind::item(xid_type i) const
  {
    auto p = data.find(i);
    return p == data.end() ? Item{i, 1, i, i, 0} : p->second;
  }

  inline xid_type UnionFind::leader(xid_type i) const
  {
    // No compression: reads neither allocate nor detach shared blocks.
    // The structural rank, unlike the legacy weight, never wraps.
    for(;;)
    {
      ++store_counters.union_hops;
      xid_type next = this->item(i).link;
      if(i == next) return i;
      i = next;
    }
  }

  inline bool UnionFind::find(xid_type i, xid_type j) const
  {
    return this->root(i) == this->root(j);
  }

  inline void UnionFind::unite(xid_type p, xid_type q)
  {
    xid_type a = this->leader(p), b = this->leader(q);
    Item A = item(a), B = item(b);
    xid_type i = A.representative, j = B.representative;
    Item I = item(i), J = item(j);
    if(i == j)
    {
      // Keep the historical representative weight, including unsigned
      // wraparound. Replayed equalities affect later root choices even
      // though they add no class member and need no collector log entry.
      I.size += I.size;
      this->data[i] = I;
      return;
    }
    // Initialize singleton records before changing any fields: the
    // structural roots and semantic representatives can name the same id.
    this->data[a] = A;
    this->data[b] = B;
    if(i != a) this->data[i] = I;
    if(j != b) this->data[j] = J;
    this->united.push_back(p);
    this->united.push_back(q);
    if(I.size < J.size)
    {
      this->data[i].parent = j;
      this->data[j].size += I.size;
    }
    else
    {
      this->data[j].parent = i;
      this->data[i].size += J.size;
    }
    xid_type const representative = I.size < J.size ? j : i;
    if(A.rank < B.rank) std::swap(a, b);
    this->data[b].link = a;
    this->data[a].representative = representative;
    if(A.rank == B.rank) ++this->data[a].rank;
  }

  inline xid_type UnionFind::get(xid_type i) const
  {
    auto const item = this->data.find(i);
    return item == this->data.end() ? i : item->second.parent;
  }

  inline std::ostream & operator<<(std::ostream & os, UnionFind const & self)
  {
    os << '{';
    size_t count = 0;
    std::vector<xid_type> ids;
    ids.reserve(self.data.size());
    for(auto const & item: self.data)
      ids.push_back(item.first);
    std::sort(ids.begin(), ids.end());
    for(xid_type i: ids)
    {
      auto j = self.get(i);
      if(i != j)
      {
        if(count++)
          os << ',';
        os << i << ':' << j;
      }
    }
    os << '}';
    return os;
  }
}
