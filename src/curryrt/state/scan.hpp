#pragma once
#include "curryrt/graph/node.hpp"
#include "curryrt/smallvec.hpp"

namespace curryrt
{
  // The position of the scan of a configuration: one level per nesting of
  // the expression on the way from the root to the current position, and
  // the levels at which the nested evaluations of a step began (push and
  // pop).  Both have inline room (see smallvec.hpp), so a configuration
  // costs one block, and a shallow scan makes no heap call.
  struct Scan
  {
    struct Level
    {
      Cursor cur;
      index_type index = (index_type)(-1);
      index_type end = 0;

      Level(Cursor const & cur=Cursor()) : cur(cur) {}
    };
    using Levels = SmallVec<Level, 4>;

    // A detachable suffix of the scan. While active it holds the caller's
    // levels instead. The two segments overlap at the caller's cursor.
    struct Path
    {
      Levels levels;
      Path * parent = nullptr;
      Variable const * variable = nullptr;
      mutable Levels joined;

      void truncate(size_t edges)
      {
        if(levels.size() > edges + 1) levels.resize(edges + 1);
      }
    };

    Scan() {}
    Scan(Cursor root);

    explicit operator bool() const;
    void operator++();
    void extend();
    void push(Variable const *);
    void pop();
    Cursor cursor() const;
    size_t size() const;
    void resize(size_t);
    void reset();
    Node * copy_spine(
        Node * root, Node * end, xid_type cid=NOXID
      , Cursor * target=nullptr, size_t start=1
      );
    Node * copy_spine(Node * root, Node * end, xid_type cid, size_t start);
    Levels const & frames() const;
    Level const & local_level(size_t i) const { return search[i]; }
    Node * caller() const
      { return search[callstack.back() ? callstack.back() - 1 : 0].cur; }
    void enter(Path &);
    void leave();
    // With a variable, attach the suffix only during its nested demands.
    // On exceptions the demand itself may not have popped its levels.
    struct Scope
    {
      Scan & scan;
      Path & path;
      size_t depth;
      Scope(Scan & scan, Path & path, Variable const * var = nullptr)
        : scan(scan), path(path), depth(scan.callstack.size())
      {
        path.variable = var;
        if(var) scan.prepared = &path;
        else scan.enter(path);
      }
      ~Scope()
      {
        if(scan.outer == &path)
        {
          scan.callstack.resize(depth + 1);
          scan.leave();
        }
        scan.prepared = nullptr;
      }
    };
    static size_t path_steps;
  private:
    Levels               search;
    SmallVec<size_t, 6>  callstack;
    Path * outer = nullptr;
    Path * prepared = nullptr;
  };
}

#include "curryrt/state/scan.hxx"
