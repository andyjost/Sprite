#include "curryrt/bigint.hpp"
#include "curryrt/graph/equality.hpp"
#include "curryrt/graph/forward.hpp"
#include "curryrt/graph/memory.hpp"
#include "curryrt/inspect.hpp"
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace
{
  using namespace curryrt;

  struct GraphEquality
  {
    bool skipfwd;
    bool sharing;
    std::unordered_map<void *, void *> left_to_right, right_to_left;
    // The memo is keyed by the addresses of the nodes: no node may move
    // while the comparison runs.
    GcClamp gc_clamp;
    ForwardMemo forwards;
    std::unordered_map<void *, std::unordered_set<void *>> memo;

    using pending_type = std::vector<std::pair<Cursor, Cursor>>;

    GraphEquality(bool skipfwd, bool sharing=false)
      : skipfwd(skipfwd), sharing(sharing) {}

    // Compares two graphs.  The traversal keeps its own stack, so a deep
    // graph such as a long list cannot overflow the C stack.
    bool apply(Cursor lhs, Cursor rhs)
    {
      pending_type pending{{lhs, rhs}};
      while(!pending.empty())
      {
        auto [l, r] = pending.back();
        pending.pop_back();
        if(!this->visit(l, r, pending))
          return false;
      }
      return true;
    }

    // Compares one pair of nodes.  Equal compound nodes push their successor
    // pairs onto ``pending``; the leftmost pair goes on top.
    bool visit(Cursor lhs, Cursor rhs, pending_type & pending)
    {
      if(sharing)
      {
        lhs = forwards.resolve(lhs);
        rhs = forwards.resolve(rhs);
      }
      if(sharing && lhs.kind == 'p' && rhs.kind == 'p')
      {
        auto [l, fresh_l] = left_to_right.emplace(lhs.id(), rhs.id());
        auto [r, fresh_r] = right_to_left.emplace(rhs.id(), lhs.id());
        if(!fresh_l || !fresh_r)
          return l->second == rhs.id() && r->second == lhs.id();
      }
      auto p = memo.find(lhs.id());
      if(p != memo.end() && p->second.find(rhs.id()) != p->second.end())
        return true;
      if(lhs.kind != rhs.kind)
        return false;
      switch(lhs.kind)
      {
        case 'i':
          return lhs.arg->ub_int == rhs.arg->ub_int;
        case 'f':
          return lhs.arg->ub_float == rhs.arg->ub_float;
        case 'c':
          return lhs.arg->ub_char == rhs.arg->ub_char;
        // An unboxed pointer: the head of a partial application, or the set
        // of a set guard.
        case 'x':
          return lhs.arg->blob == rhs.arg->blob;
      }
      assert(lhs.kind == 'p');
      auto && bucket = p==memo.end() ? memo[lhs.id()] : p->second;
      bucket.insert(rhs.id());
      if(is_int(*lhs->info) && is_int(*rhs->info))
        return integer_compare(*lhs, *rhs) == 0;
      if(lhs->info != rhs->info)
        return false;
      for(index_type i=lhs->info->arity; i-->0;)
      {
        Cursor l = lhs->successor(i);
        Cursor r = rhs->successor(i);
        if(skipfwd)
        {
          l = forwards.resolve(l);
          r = forwards.resolve(r);
        }
        pending.emplace_back(l, r);
      }
      return true;
    }
  };
}

namespace curryrt
{
  bool graph_equal(Cursor lhs, Cursor rhs, size_t * forward_reads)
  {
    GraphEquality equality(true, true);
    bool result = equality.apply(lhs, rhs);
    if(forward_reads)
      *forward_reads += equality.forwards.reads;
    return result;
  }

  bool equal(Cursor lhs, Cursor rhs, bool skipfwd)
  {
    auto && equality = GraphEquality(skipfwd);
    return equality.apply(lhs, rhs);
  }
}
