#pragma once
#include "curryrt/graph/cursor.hpp"
#include <atomic>
#include <set>
#include <vector>

namespace curryrt
{
  enum SkipOpt : bool { SKIPFWD = true, NOSKIPFWD = false };

  Expr copy_node(Cursor);
  Node * copy_node(Node *);

  // Owned by one converted pull. Completed strings are immutable leaves
  // of its snapshot; only their roots, not their cells, have entries.
  struct ResultStrings
  {
    std::atomic<bool> const * cancelled;
    std::vector<std::pair<Node *, std::u32string>> texts;
    size_t visits = 0, polls = 0;
  };

  Expr copy_result(Cursor, ResultStrings &, size_t & freevars, size_t & forward_reads);

  // ``freevars``, when given, takes up the number of free variables copied.
  // ``forward_reads`` accumulates the number of forward links followed.
  Expr copy_graph(
      Cursor
    , SkipOpt     skipfwd  = NOSKIPFWD
    , Set *       skipgrd  = nullptr
    , memo_type *          = nullptr
    , size_t *    freevars = nullptr
    , size_t *    forward_reads = nullptr
    );
}
