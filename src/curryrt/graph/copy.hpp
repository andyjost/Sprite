#pragma once
#include "curryrt/graph/cursor.hpp"
#include <set>

namespace curryrt
{
  enum SkipOpt : bool { SKIPFWD = true, NOSKIPFWD = false };

  Expr copy_node(Cursor);
  Node * copy_node(Node *);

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
