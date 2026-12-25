#include "curryrt/graph/indexing.hpp"
#include "curryrt/state/rts.hpp"
#include "curryrt/state/scan.hpp"

namespace curryrt
{
  void Scan::operator++()
  {
    while(true)
    {
      if(this->search.size() == this->callstack.back())
        return;
      switch(this->search.size())
      {
        case 1: this->search.pop_back();
        case 0: return;
      }
      Level & parent = this->search[this->search.size() - 2];
      ++parent.index;
      if(parent.index >= parent.end)
        this->search.pop_back();
      else
      {
        this->search.back().cur = parent.cur->successor(parent.index);
        return;
      }
    }
  }

  size_t Scan::path_steps = 0;

  void Scan::enter(Path & path)
  {
    Cursor anchor = cursor();
    if(path.levels.empty()) path.levels.push_back(Level(anchor));
    else path.levels[0].cur = anchor;
    callstack.push_back(0);
    std::swap(search, path.levels);
    path.parent = outer;
    outer = &path;
  }

  void Scan::leave()
  {
    std::swap(search, outer->levels);
    outer = outer->parent;
    callstack.pop_back();
  }

  // Only whole-position observers (guards, checker, trace) need a flat
  // view. The scheduler and ordinary reductions use only the active suffix.
  Scan::Levels const & Scan::frames() const
  {
    if(!outer) return search;
    auto & result = outer->joined;
    size_t n = search.size();
    for(auto p = outer; p; p = p->parent) n += p->levels.size() - 1;
    result.resize(n);
    n -= search.size();
    std::copy(search.begin(), search.end(), result.begin() + n);
    for(auto p = outer; p; p = p->parent)
    {
      n -= p->levels.size() - 1;
      std::copy(p->levels.begin(), p->levels.end() - 1, result.begin() + n);
    }
    return result;
  }

  void Scan::push(Variable const * inductive)
  {
    size_t ret = this->search.size();
    size_t first = 0;
    if(prepared && prepared->variable == inductive)
    {
      enter(*prepared);
      prepared = nullptr;
      first = search.size() - 1;
    }
    else
      this->callstack.push_back(ret);
    auto const & path = inductive->realpath;
    assert(first <= path.size());
    path_steps += path.size() - first;
    for(size_t i = first; i < path.size(); ++i)
    {
      auto pos = path[i];
      Level & parent = this->search.back();
      parent.index = pos;
      parent.end = pos + 1;
      Cursor succ = parent.cur->successor(pos);
      this->search.push_back(Level(succ));
    }
  }

  Node * Scan::copy_spine(
      Node * root, Node * end, xid_type cid, Cursor * target, size_t start
    )
  {
    // From the level ``start`` below the deepest one up to the root.
    auto * levels = &search;
    auto * prefix = outer;
    size_t i = levels->size();
    while(true)
    {
      if(!i)
      {
        if(!prefix) break;
        levels = &prefix->levels;
        i = levels->size() - 1;
        prefix = prefix->parent;
        continue;
      }
      Level & level = (*levels)[--i];
      if(start) { --start; continue; }
      if(cid != NOXID && level.cur.kind == 'p' && level.cur->info->tag == T_SETGRD)
        if(Set * set = NodeU{level.cur}.setgrd->set)
          set->escape_set.insert(cid);
      Node * tmp = copy_node(*level.cur);
      *tmp->successor(level.index) = end;
      if(target)
      {
        *target = tmp->successor(level.index);
        target = nullptr;
      }
      end = tmp;
      if(*level.cur == root)
        break;
    }
    return end;
  }
}
