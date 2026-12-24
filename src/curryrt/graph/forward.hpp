#pragma once
#include "curryrt/builtins.hpp"
#include "curryrt/graph/node.hpp"
#include <unordered_map>

namespace curryrt
{
  struct SkipFwd
  {
    Node ** operator()(Node * node, Set * = nullptr) const
    {
      return node->info->tag == T_FWD ? &NodeU{node}.fwd->target : nullptr;
    }
  };

  // For one read-only traversal under its GcClamp. A copy may also skip
  // matching guards. Remember the source endpoint, not its copy: a free
  // variable must still be counted at every occurrence.
  struct ForwardMemo
  {
    std::unordered_map<Node *, Node *> ends;
    size_t reads = 0;

    template<typename Skip = SkipFwd>
    Cursor resolve(Cursor cur, Skip skip = {})
    {
      if(cur.kind != 'p') return cur;
      Node * start = cur;
      while(Node ** target = skip(*cur))
      {
        auto [it, fresh] = ends.try_emplace(*cur, nullptr);
        if(fresh)
        {
          if(cur->info->tag == T_FWD) ++reads;
          it->second = *target;
        }
        // References to map entries survive rehash. A cycle of skipped
        // nodes keeps following its links without growing the map.
        cur = Cursor(it->second);
      }
      // Retrace only the memo, never the source links. A previously
      // resolved suffix costs just one hop.
      Node * end = cur;
      while(start != end)
      {
        Node *& next = ends.at(start);
        start = next;
        next = end;
      }
      return cur;
    }
  };
}
