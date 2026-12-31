#pragma once
#include <cassert>
#include "curryrt/fwd.hpp"
#include "curryrt/smallvec.hpp"
#include <string>
#include <utility>
#include "curryrt/graph/arg.hpp"

namespace curryrt
{
  struct Cursor
  {
    Arg * arg;
    char  kind;

    Cursor() : arg(nullptr), kind('u') {}
    Cursor(Arg & value, char kind)     : arg(&value)        , kind(kind) {}
    Cursor(Node *& value)              : arg((Arg *) &value), kind('p')  {}
    Cursor(unboxed_int_type   & value) : arg((Arg *) &value), kind('i')  {}
    Cursor(unboxed_float_type & value) : arg((Arg *) &value), kind('f')  {}
    Cursor(unboxed_char_type  & value) : arg((Arg *) &value), kind('c')  {}
    Cursor(unboxed_ptr_type   & value) : arg((Arg *) &value), kind('x')  {}

    friend bool operator==(Cursor lhs, Cursor rhs) { return lhs.arg == rhs.arg; }
    friend bool operator!=(Cursor lhs, Cursor rhs) { return !(lhs==rhs); }
    explicit operator bool() const { return arg; }
    Node * operator->() const { return this->arg->node; }
    Node *& operator*() const { return this->arg->node; }
    operator Node *&() const { assert(arg && kind=='p'); return **this; }
    void * id() const
        { return kind=='p' ? (void *) this->arg->node : (void *) this->arg; }
    Cursor & skipfwd(); // inspect.hxx
    Cursor fwd_chain_target() const; // inspect.hxx
    Variable operator[](index_type) const;
    std::string str() const;
    std::string str(SubstFreevars, ShowMonitor * = nullptr) const;
    std::string str(Variable const &) const;
    std::string str(Variable const &, SubstFreevars) const;
    std::string repr() const;
  };

  // A position in the expression of a step: the slot that holds the node,
  // the path to it from the root of the step, and the set guards crossed on
  // the way.  A step builds one for every argument it reads, so the path and
  // the guards have inline room (see smallvec.hpp): an argument access makes
  // no heap call.  The indexer and the subscript are in indexing.hxx.
  struct Variable
  {
    mutable Cursor target;
    RealPath       realpath;
    GuardList      guards;

    Variable() {}
    Variable(Variable const &) = default;
    Variable(Variable &&) = default;
    Variable & operator=(Variable const &) = default;
    // As for skip, force the annotated members inline: GCC can leave their
    // path and guard operations out of line in generated steps.
    __attribute__((always_inline)) Variable & operator=(Variable &&) = default;
    __attribute__((always_inline)) Variable(Node *, index_type, bool update_fwd_nodes=true); // indexing.hxx
    Variable operator[](index_type) const;                      // indexing.hxx

    // The node that successor ``pos`` of the target denotes, for an argument
    // that a step only passes on: what (*this)[pos].rvalue() yields, without
    // the Variable when none is needed.  See indexing.hxx.
    __attribute__((always_inline)) Node * successor_node(index_type pos) const;

    // The node this variable denotes, wrapped in any set guards crossed on
    // the way to it.  An unassigned variable yields nullptr.  Generated code
    // relies on this for a recursive let: a forward reference is built with a
    // null successor, then patched with set_successor.
    Node * rvalue() const;

    // Writes successor ``pos`` of the target node.  Used by INodeAssign to
    // patch a forward reference in a recursive let.
    void set_successor(index_type pos, Arg value) const;

    void update_escape_sets();

    std::string str() const;
    std::string str(SubstFreevars) const;

  private:
    // Indexes from ``root`` to its successor ``pos`` and appends the path
    // and the guards crossed.  ``skip`` steps over forward nodes and set
    // guards at the target; ``parent`` is the node whose slot the target is,
    // or null at the root.
    __attribute__((always_inline)) void index(Node * root, index_type pos, bool update_fwd_nodes);
    // Always inline: an argument access of a step makes no call (see
    // indexing.hxx), whatever the optimizer decides; without strict
    // aliasing GCC left it out of line (unit_cxx_heap.py checks).
    __attribute__((always_inline)) void skip(Node *& parent, bool update_fwd_nodes);
    Node * guarded_rvalue() const; // cursor.cpp
  };


  struct Expr
  {
    Arg  arg;
    char kind; // 'p': pointer (i.e., Node *)
               // 'i': unboxed integer
               // 'f': unboxed float
               // 'c': unboxed char
               // 'x': unboxed pointer
               // 'u': undefined

    Expr()                         : arg((Node *) nullptr), kind('u') {}
    Expr(Cursor cur)               : arg(*cur.arg), kind(cur.kind) {}
    Expr(Arg arg, char kind)       : arg(arg), kind(kind) {}
    Expr(Node * node)              : arg(node), kind('p') {}
    Expr(unboxed_int_type   value) : arg(value), kind('i') {}
    Expr(unboxed_float_type value) : arg(value), kind('f') {}
    Expr(unboxed_char_type  value) : arg(value), kind('c') {}
    Expr(unboxed_ptr_type  value)  : arg(value), kind('x') {}

    explicit operator bool() const { return kind != 'u'; }
  };
}

#include "curryrt/graph/cursor.hxx"
