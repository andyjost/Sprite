#include "curryrt/bigint.hpp"
#include <cstring>
#include "curryrt/currylib/library.hpp"
#include "curryrt/builtins.hpp"
#include "curryrt/currylib/setfunctions.hpp"
#include "curryrt/evaluation.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/graph/copy.hpp"
#include "curryrt/graph/forward.hpp"
#include "curryrt/graph/memory.hpp"
#include "curryrt/graph/node.hpp"
#include "curryrt/utf8.hpp"
#include <type_traits>
#include <vector>

namespace curryrt
{
  Expr copy_node(Cursor expr)
  {
    if(expr.kind != 'p')
      return expr;
    return Expr{copy_node(*expr), 'p'};
  }

  // A free variable is shared, not copied: one node stands for one id, the
  // one in the free-variable table (see state/rts.hpp).  A copy with the
  // same id would narrow apart from the variable, and a value handed to
  // Python would hold a node the runtime cannot find by its id.  So is a
  // pinned constructor ([], (), True, False, failed): its one node is the
  // static object.  The collector tells that object by the flag of its info
  // table and neither marks nor sweeps it, so a heap copy with the same
  // table would be freed under its holder (see gc/wdgc.cpp).
  static inline bool is_shared(Node * node)
  {
    return is_handle(node->info) || is_bigint(node) || node->info->tag == T_FREE || is_pinned(*node->info);
  }

  // A copy of a generator node owns a reference of its own (see
  // biGeneratorNode in builtins.hpp).
  static inline void acquire_resource(Node * copy)
  {
    if(copy->info == &_biGenerator_Info)
      generator_acquire(NodeU{copy}.generator->data);
  }

  Node * copy_node(Node * node)
  {
    if(is_shared(node))
      return node;
    auto const alloc_size = node->info->alloc_size;
    Node * copy;
    do
    {
      copy = node_reserve(alloc_size);
      std::memcpy(copy, node, alloc_size);
    } while(!node_commit(copy, alloc_size));
    acquire_resource(copy);
    // The copy is a new node of the heap: the collector must know a
    // generator node to release its iterator, and a SetEval node to free
    // its queue (the graph copier below makes its copies through
    // Node::create, which registers them).
    if(copy->info == &_biGenerator_Info)
      gc_register_generator(copy);
    else if(copy->info == &SetEval_Info)
      gc_register_seteval(copy);
    return copy;
  }

  namespace
  {
    struct SkipNothing
    {
      Node ** operator()(Node *, Set *) { return nullptr; }
    };

    struct SkipGrd
    {
      Node ** operator()(Node * expr, Set * skipgrd)
      {
        if(expr->info->tag == T_SETGRD)
          if(skipgrd == NodeU{expr}.setgrd->set)
            return &NodeU{expr}.setgrd->value;
        return nullptr;
      }
    };

    struct SkipBoth : SkipGrd
    {
      // Only inside a caller payload may a cached endpoint skip boxes.
      // Elsewhere the first box marks the boundary of that payload.
      ForwardMemo payload;

      Node ** operator()(Node * expr, Set * skipgrd)
      {
        NodeU u{expr};
        switch(expr->info->tag)
        {
          case T_FWD:
            return &u.fwd->target;
          case T_SETGRD:
            if(skipgrd == u.setgrd->set)
              return &u.setgrd->value;
            break;
        }
        return nullptr;
      }
    };

    template<typename Skipper, bool ConvertStrings = false>
    struct GraphCopier
    {
      static constexpr bool capsule = std::is_same_v<Skipper, SkipBoth>;

      GraphCopier(memo_type & memo, Set * skipgrd=nullptr)
        : memo(memo), skipgrd(skipgrd), skip()
      {}

      memo_type & memo;
      Set *       skipgrd;
      Skipper     skip;
      // The memo is keyed by the addresses of the nodes: no node may move
      // while the copier lives.
      GcClamp     gc_clamp;
      ForwardMemo forwards;
      // The number of free variables copied.
      size_t      freevars = 0;
      bool share_markers = false;

      ResultStrings * strings = nullptr;
      bool partial_string = false;

      // Only the outer, normalized configuration takes this path. Follow
      // transparent links in the copier's private memo, never in the graph.
      // A guard, variable or thunk is not evidence of immutable text.
      bool read_string(Node * root)
      {
        std::u32string text;
        Node * cell = root;
        Node * checkpoint = root;
        while(cell->info == &Cons_Info)
        {
          Node * head = forwards.resolve(cell->successor(0));
          if(!is_char(*head->info)) break;
          auto cp = NodeU{head}.char_->value;
          text.push_back(cp > MAX_CODE_POINT ? REPLACEMENT_CHAR : cp);
          if((++strings->visits & 4095) == 0)
          {
            ++strings->polls;
            if(strings->cancelled->load(std::memory_order_relaxed))
              throw EvaluationError("evaluation interrupted");
            host_poll();
          }
          cell = forwards.resolve(cell->successor(1));
          // A suspended argument can hide a cycle. Brent's checkpoints
          // require neither a second walk nor a visited set per string.
          if(cell == checkpoint) break;
          if(!(text.size() & (text.size() - 1))) checkpoint = cell;
          // A prior failed prefix has already been snapshotted. Stop at
          // that suffix instead of rescanning it for every partial list.
          if(partial_string)
          {
            auto known = memo.find(cell);
            if(known != memo.end() && known->second.node != cell) break;
          }
        }
        if(cell->info != &Nil_Info)
        {
          if(!text.empty()) partial_string = true;
          return false;
        }
        strings->texts.emplace_back(root, std::move(text));
        return true;
      }

      // A node whose copy is under construction.  ``copy`` starts as a
      // shallow copy of ``node``.  The copies of the successors replace the
      // originals one by one.  ``next`` is the index of the successor copied
      // next.
      struct Frame
      {
        Node *     node;
        Node *     copy;
        index_type next;
      };

      // Copies the graph at ``expr``.  The traversal keeps its own stack, so
      // a deep graph such as a long list cannot overflow the C stack.  The
      // copy of a node is allocated, and recorded in ``memo``, before its
      // successors are copied.  So a node reached by several paths is copied
      // once, the copy keeps the sharing, and a cycle in the graph becomes a
      // cycle in the copy.
      Arg operator()(Cursor expr)
      {
        std::vector<Frame> stack;
        size_t suspended = 0;
        size_t payload_depth = 0;
        Cursor cur = expr;
        Arg value;
        while(true)
        {
          // Descend from ``cur`` until a value is at hand.
          while(true)
          {
            if(cur.kind != 'p' || !cur)
            {
              value = cur ? *cur.arg : Arg();
              break;
            }
            ForwardMemo * links = &forwards;
            if constexpr(capsule)
              if(payload_depth)
                links = &skip.payload;
            cur = links->resolve(cur, [this, payload_depth](Node * node) -> Node ** {
              if(capsule && !payload_depth && node->info->tag == T_SETGRD)
                return nullptr;
              Node ** target = this->skip(node, this->skipgrd);
              // An entry supplied by the caller takes precedence over
              // skipping, including in the middle of a chain.
              return target && !this->memo.count(node) ? target : nullptr;
            });
            auto p = this->memo.find(cur.id());
            if(p != this->memo.end())
            {
              value = p->second;
              break;
            }
            Node * node = cur;
            if constexpr(capsule)
            {
              // Keep the caller's unevaluated arguments shared (#530).
              // A local partial holds a box; a caller's partial is itself
              // inside the box, possibly below ordinary data constructors.
              if(node->info->tag == T_SETGRD
                  && NodeU{node}.setgrd->set == skipgrd)
              {
                if(suspended)
                {
                  value = NodeU{node}.setgrd->value;
                  break;
                }
                payload_depth = stack.size() + 1;
                cur = Cursor(NodeU{node}.setgrd->value);
                continue;
              }
              if(payload_depth && is_partial(*node->info))
              {
                value = node;
                break;
              }
            }
            if constexpr(ConvertStrings)
            {
              // Only a list root can produce a Python string. In particular
              // do not retry every tail of a failed candidate.
              if(!suspended && node->info == &Cons_Info &&
                  (stack.empty() || stack.back().node->info != &Cons_Info ||
                   stack.back().next != 1) && read_string(node))
              {
                value = node;
                this->memo[node] = value;
                break;
              }
            }
            // A partial application can still hold Python's allocator.
            // Keep its identity in the result just as for a realized variable.
            if(is_shared(node) || (share_markers && node->info == &PythonFree_Info))
            {
              // The value shares the node of a free variable.  It still
              // counts: a later goal that holds the value must find the
              // variable in the table (see RuntimeState::make_value).
              if(node->info->tag == T_FREE)
                ++this->freevars;
              value = node;
              break;
            }
            index_type const arity = node->info->arity;
            Node * copy = Node::create(
                node->info, arity ? node->successors() : nullptr
              );
            this->memo[node] = copy;
            acquire_resource(copy);
            if(arity == 0)
            {
              value = copy;
              break;
            }
            stack.push_back(Frame{node, copy, 0});
            // Normalization stops at opaque values and partial applications.
            // Copy their unevaluated children without looking for text.
            if constexpr(ConvertStrings)
              if(!suspended && (node->info->tag < T_CTOR || is_partial(*node->info)
                               || (node->info->flags & F_OPAQUE)))
                suspended = stack.size();
            if constexpr(capsule)
              if(!suspended && is_partial(*node->info))
                suspended = stack.size();
            cur = node->successor(0);
          }
          // Deliver ``value`` to the innermost frame.  Finished frames
          // produce the value for their parent.
          while(true)
          {
            if(stack.empty())
              return value;
            // A shared partial or a memo hit need not have pushed a frame.
            if constexpr(capsule)
              if(payload_depth == stack.size() + 1) payload_depth = 0;
            Frame & frame = stack.back();
            frame.copy->successors()[frame.next] = value;
            if(++frame.next < frame.node->info->arity)
            {
              cur = frame.node->successor(frame.next);
              break;
            }
            value = frame.copy;
            if constexpr(ConvertStrings || capsule)
              if(suspended == stack.size()) suspended = 0;
            stack.pop_back();
          }
        }
      }
    };
  }

  namespace
  {
    template<typename Skipper>
    Expr copy_with(
        Cursor expr, memo_type & memo, Set * skipgrd, size_t * freevars
      , size_t * forward_reads
      )
    {
      GraphCopier<Skipper> copier(memo, skipgrd);
      // Only make_value requests a variable count. Capsule results and
      // ordinary graph copies keep their own unevaluated computations.
      copier.share_markers = freevars && !skipgrd;
      Expr value{copier(expr), expr.kind};
      if(freevars)
        *freevars += copier.freevars;
      if(forward_reads)
      {
        *forward_reads += copier.forwards.reads;
        if constexpr(GraphCopier<Skipper>::capsule)
          *forward_reads += copier.skip.payload.reads;
      }
      return value;
    }
  }

  Expr copy_result(Cursor expr, ResultStrings & strings, size_t & freevars,
                   size_t & forward_reads)
  {
    memo_type memo;
    GraphCopier<SkipFwd, true> copier(memo);
    copier.share_markers = true;
    copier.strings = &strings;
    Expr value{copier(expr), expr.kind};
    freevars += copier.freevars;
    forward_reads += copier.forwards.reads;
    return value;
  }

  Expr copy_graph(
      Cursor expr, SkipOpt skipfwd, Set * skipgrd, memo_type * memo
    , size_t * freevars, size_t * forward_reads
    )
  {
    if(!memo)
    {
      memo_type memo_;
      return copy_graph(expr, skipfwd, skipgrd, &memo_, freevars, forward_reads);
    }
    switch((skipfwd ? 2 : 0) + (skipgrd ? 1 : 0))
    {
      case 2 | 1: return copy_with<SkipBoth>(expr, *memo, skipgrd, freevars, forward_reads);
      case 2 | 0: return copy_with<SkipFwd>(expr, *memo, nullptr, freevars, forward_reads);
      case 0 | 1: return copy_with<SkipGrd>(expr, *memo, skipgrd, freevars, forward_reads);
      case 0 | 0: return copy_with<SkipNothing>(expr, *memo, nullptr, freevars, forward_reads);
      default: __builtin_unreachable();
    }
  }
}
