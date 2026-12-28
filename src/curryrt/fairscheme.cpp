#include "curryrt/currylib/library.hpp"
#include "curryrt/icurry.hpp"
#include "curryrt/builtins.hpp"
#include "curryrt/bigint.hpp"
#include "curryrt/checker.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/graph/indexing.hpp"
#include "curryrt/inspect.hpp"
#include "curryrt/state/rts.hpp"
#include <cstring>
#include <iostream>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#ifdef SPRITE_GC_WRITE_COUNTERS
  #include "curryrt/graph/gc/block.hpp"
  #define GC_COUNT_REDEX_WRITE(redex) gc_count_redex_write_fast(redex)
#else
  #define GC_COUNT_REDEX_WRITE(redex)
#endif


#ifdef SPRITE_TRACE_ENABLED
  #define TRACE_STEP_ENTER(cursor) \
      if(this->trace) { this->trace->enter_rewrite(this->Q(), cursor); }
  #define TRACE_STEP_EXIT(cursor) \
      if(this->trace) { this->trace->exit_rewrite(this->Q(), cursor); }
#else
  #define TRACE_STEP_ENTER(cursor)
  #define TRACE_STEP_EXIT(cursor)
#endif

namespace curryrt
{
  // Only the outermost scheduler may drain this debt: every step of the
  // state must have unwound. Clear it before collecting, since finalizers
  // can enter another evaluation. Normal mode services the request once;
  // stress mode owes a collection for every counted step since the last.
  static void collect_pending(RuntimeState * rts)
  {
    // A callback may have forked while the heap was owned. Such a child
    // must leave the inherited graph and its finalizers untouched.
    fork_check();
    assert(!rts->in_recursive_call());
    size_t const steps = rts->gc_steps;
    rts->gc_steps = 0;
    if(g_gc_collect)
    {
      run_gc();
      // A finalizer can fork too: reject its child before another
      // collection or the caller's next access to the graph.
      fork_check();
      if(gc_stress())
        for(size_t i = 1; i < steps; ++i)
        {
          run_gc();
          fork_check();
        }
    }
  }

  Expr RuntimeState::procD()
  {
    HeapScope lock;
    if(this->escalated && !on_evaluation_worker())
      return worker_evaluate(*this);
    Expr value;
    try
    {
      value = this->procD_loop();
    }
    catch(...)
    {
      // As in heap_dispose, do no cleanup in an unsafe fork child,
      // including construction of the collector's evaluation scope.
      if(fork_poisoned()) throw;
      // A limit or host exception can interrupt a counted step, including
      // restart propagation. Nested callers must unwind first. Leave no
      // debt on a low-level state that its caller might resume afterward.
      if(!this->in_recursive_call())
      {
        // procD_loop's scope has unwound too. A different state's caller
        // may still be in a step, so restore the collector's nesting guard.
        EvaluationScope evaluation_scope;
        collect_pending(this);
      }
      throw;
    }
    if(this->escalation_requested)
    {
      this->escalation_requested = false;
      this->escalated = true;
      return worker_evaluate(*this);
    }
    return value;
  }

  Expr RuntimeState::procD_loop()
  {
    this->stream_yielded = false;
    Queue * Q         = nullptr;
    Configuration * C = nullptr;
    tag_type tag      = NOTAG;

    // Tells the collector that an evaluation is on the C stack.  A collection
    // in a nested evaluation keeps every node allocated before this point.
    EvaluationScope evaluation_scope;

    // In time mode the ticker runs while the outermost procD of the state is
    // on the C stack (curryrt/ticker.hpp).  A nested procD (a set function)
    // runs inside that scope.
    TickerScope ticker_scope(
        this->rotation_steps == TIME_MODE && !this->in_recursive_call()
      , this->rotation_quantum_ns
      , &this->tick_consumed
      );

    #ifdef SPRITE_SCHEDULER_COUNTERS
    // The nodes a step allocates carry the serial number of the stepped
    // configuration; the enclosing one is restored when this scheduler
    // returns into its step.
    CreatorScope creator_scope;
    #endif

    // The stack guard measures from the outermost procD.  A set function
    // evaluates its queue in a nested procD, which keeps the base.
    if(!this->in_recursive_call())
      this->set_stack_base((char const *) __builtin_frame_address(0));

    while(this->ready())
    {
      // The safepoint of the hot tier of the JIT: no step of this state is
      // on the C stack here, so the swaps its thread posted are applied by
      // this thread (curryrt/icurry.hpp).
      if(g_icurry_posted.load(std::memory_order_acquire))
      {
        icurry_apply_posted();
        tiered_apply_pending(true);
      }
      Q = this->Q();
      C = Q->front();
      #ifdef SPRITE_SCHEDULER_COUNTERS
      g_creator_serial = C->serial;
      #endif
      tag = inspect::tag_of(C->root);
      // The checker records the root cell at the dispatch and compares it
      // at a drop: a discard changes no cell (curryrt/checker.hpp).
      if(this->checker)
        this->checker->dispatch(C);
    redoD:
      switch(tag)
      {
        case T_UNBOXED : return this->release_value();
        case T_CONSTR  : if(this->constrain_equal(C, C->root))
                         {
                           if(this->checker)
                             this->checker->constrained(C);
                           *C->root = NodeU{C->root}.constr->value;
                           tag = inspect::tag_of(C->root);
                           goto redoD;
                         }
        // Rule D.3: the configuration is dropped.  Inside a set function
        // the failure goes into the record of the capsule first
        // (record_failure).  A failed constraint, which falls through
        // from the case above, was recorded with the guards kept by the
        // lift; record_failure leaves that first observation in place.
        case T_FAIL    : this->record_failure(C, nullptr);
                         SCHEDULER_COUNT_END(C, END_FAILURE);
                         if(this->checker)
                           this->checker->discard(C);
                         this->drop();
                         continue;
        case T_FREE    : tag = this->replace_freevar(C, C->root);
                         if(tag == T_FREE)
                           return this->release_value();
        case T_FWD     : compress_fwd_chain(C->root);
                         tag = inspect::tag_of(C->root);
                         goto redoD;
        case T_CHOICE  : if(this->choice_escapes(C, obj_id(C->root)))
                           return Expr{C->root};
                         else
                           this->fork(Q, C);
                         continue;
        case T_FUNC    : tag = this->procS(C);
                         goto redoD;
        // A collection runs in the outermost scheduler of the state, where
        // no step of the state is on the C stack: it marks the live heap
        // alone and reclaims every dead node, queue, and set.  A nested
        // scheduler hands E_GC outward, as it hands E_ROTATE; its queue
        // resumes when the enclosing configuration runs again.  A
        // collection changes nothing in the schedule: no queue rotates, and
        // the interrupted configuration continues.  Its forced flag makes
        // ready() accept it although the residuals it kept are still void
        // (see _make_ready).  So the stress mode of the collector, which
        // requests a collection at every step, follows the schedule of a
        // normal run; a rotation here turned a depth-first search into a
        // lockstep over all alternatives.
        case E_GC      : C->forced_rotate = true;
                         if(this->in_recursive_call())
                           return this->yield_control(E_GC);
                         collect_pending(this);
                         continue;
        // E_ROTATE names the queue to rotate (see check_interrupts).  A
        // nested procD rotates its own queue as well, when that queue holds
        // more than one configuration, and hands the status outward.  So a
        // nested sibling gets its turn too.  E_UNWIND rotates or drops at
        // the outermost queue and rotates or goes outward at a nested one
        // (see unwind).
        //
        // A nested scheduler that yields leaves its front configuration in
        // the middle of a step, with any residual that step recorded (see
        // hnf_or_free).  The forced flag makes ready() accept the
        // configuration when the scheduler resumes, as in the E_GC case; a
        // queue of one configuration rotates nothing and would otherwise
        // find the residual void and suspend the set function.
        case E_ROTATE  : if(this->rotate_target && this->rotate_target != Q
                              && this->in_recursive_call())
                         {
                           C->forced_rotate = true;
                           if(Q->size() > 1)
                             this->rotate(Q, true);
                           return this->yield_control(E_ROTATE);
                         }
                         this->rotate_target = nullptr;
                         this->rotate(Q, true);
                         // Keep the chosen rotation and queue order. If
                         // its target was nested, hand collection outward
                         // only after rotating; do not force the new front.
                         if(g_gc_collect)
                         {
                           if(this->in_recursive_call())
                             return this->yield_control(E_GC);
                           collect_pending(this);
                         }
                         continue;
        case E_UNWIND  : if(this->unwind(Q, C))
                           continue;
                         C->forced_rotate = true;
                         if(this->escalation_requested) return Expr{};
                         return this->yield_control(E_UNWIND);
        // The step limit was reached (see step_limit).  A nested scheduler
        // hands the status out, as it hands E_UNWIND out; the outermost one
        // ends the evaluation.  The configuration is left as it is: the
        // evaluation never resumes.
        case E_TERMINATE: if(this->in_recursive_call())
                           return this->yield_control(E_TERMINATE);
                         throw StepLimitReached("the step limit was reached");
        // The nested evaluation read a binding of an enclosing
        // configuration (diverge): the scheduler hands the status out, up
        // to the allValues_step of that configuration, which clones the
        // capsule.  The front configuration stays in the middle of its
        // step, as after E_UNWIND.
        case E_DIVERGE : C->forced_rotate = true;
                         return this->yield_control(E_DIVERGE);
        case E_YIELD   : {
                           fork_check();
                           // emit_step counts itself. Its event is no
                           // longer in the graph, so root it across GC.
                           Node * event = this->stream_event;
                           gc_add_root(event);
                           std::unique_ptr<Node, decltype(&gc_remove_root)>
                               keep_event(event, gc_remove_root);
                           collect_pending(this);
                           this->stream_event = nullptr;
                           this->stream_yielded = true;
                           C->scan.reset();
                           return Expr{event};
                         }
        case E_ERROR   : C->raise_error();
        case E_RESIDUAL: this->rotate(Q);
                         continue;
        case E_RESTART : // All steps of this scheduler have now unwound.
                         // A nested scheduler defers collection to the
                         // outermost one through the ordinary E_GC path.
                         if(g_gc_collect)
                         {
                           tag = E_GC;
                           goto redoD;
                         }
                         this->gc_steps = 0;
                         tag = inspect::tag_of(C->root);
                         goto redoD;
        // A set guard at the root: the value of the set function is a
        // sub-term of its guarded argument (set1 id x).  The guard is a node
        // of the spine like a constructor.  procN descends into it, and a
        // choice found below it is pulled up through it, which puts the
        // choice into the escape set of the guard's set (Scan::copy_spine),
        // so the choice escapes the set function.  release_value drops the
        // guards of the current set from the value (make_value).
        case T_SETGRD  :
        default        : TRACE_STEP_ENTER(C->root)
                         tag = this->procN(C, C->root);
                         TRACE_STEP_EXIT(C->root)
                         if(tag == T_CTOR)
                           return this->release_value();
                         else
                         {
                           C->scan.reset();
                           goto redoD;
                         }
      }
    }
    // The queue is empty.  An alternative dropped at the stack limit reports
    // its error now, after the other alternatives produced their values.
    if(!this->in_recursive_call() && !this->deferred_error.empty())
    {
      std::string message;
      message.swap(this->deferred_error);
      throw EvaluationError(message, ErrorKind::stack);
    }
    return Expr{};
  }

  tag_type RuntimeState::procN(Configuration * C, Cursor root)
  {
    // A scalar cannot interrupt or own a pending traversal.
    auto leaf = [](Node * node)
    {
      InfoTable const & info = *node->info;
      return info.tag >= T_CTOR && !is_partial(info)
          && !(info.flags & F_OPAQUE)
          && (info.arity == 0 || (info.arity == 1 && info.format[0] != 'p'));
    };
    if(leaf(root))
    {
      ++this->istate.normalization_visits;
      return T_CTOR;
    }
    // Keep the DFS and its proofs together. The interrupted position is
    // a slot, not the old function in it: read its tag again on reentry.
    GcClamp gc_clamp;
    struct Normalization : ScanProgress
    {
      struct Pending { Node * node; size_t depth; };
      std::vector<Pending> pending;
      std::unordered_map<Node *, Node *> forward_ends;
      std::unordered_set<Node *> clean;
      bool memo_enabled = false;
      size_t probe_depth = 0;
      index_type probe_field = 0;
      bool rotated = false;
      size_t serial_prefix = 0;
    };
    Node * owner = C->scan.caller();
    auto walk = C->resume<Normalization>(owner, root);
    Scan::Scope scope(C->scan, walk->path);
    auto & forward_ends = walk->forward_ends;
    // Cache transparent chain ends without changing the graph: capsule
    // private-state budgeting observes even intermediate forward nodes.
    // A remembered end can itself become a forward during a reduction.
    // Follow it again, compressing only the memo's paths. A single
    // transparent link already costs O(1) and needs no retained entry.
    auto forward_end = [&](Node * node)
    {
      if(node->info->tag != T_FWD) return node;
      Node * end = node;
      bool missed = false;
      while(end->info->tag == T_FWD)
      {
        auto found = forward_ends.find(end);
        if(found != forward_ends.end())
          end = found->second;
        else
        {
          ++this->istate.normalization_forward_reads;
          bool single = end == node;
          end = NodeU{end}.fwd->target;
          if(single && end->info->tag != T_FWD) return end;
          missed = true;
        }
      }
      // A second pass needs no growing scratch stack. A forward-only
      // cycle therefore keeps the original nonallocating first walk.
      // wdgc can bypass intermediate links even if the argument is
      // rooted. Keep both memo keys and endpoints stable until completion.
      if(missed) walk->pin(end);
      while(node != end)
      {
        auto found = forward_ends.find(node);
        if(found != forward_ends.end())
        {
          node = found->second;
          found->second = end;
        }
        else
        {
          ++this->istate.normalization_forward_reads;
          Node * next = NodeU{node}.fwd->target;
          walk->pin(node);
          forward_ends.emplace(node, end);
          node = next;
        }
      }
      return end;
    };
    // D53: another reader can fail a later field while this one is
    // reducing a nonterminating earlier field. Recheck one pending slot
    // per rotation, towards the root so a growing descent cannot starve
    // an older ancestor. When the last sibling disappears there will
    // be no more rotations: finish a full pass once. Another fork starts
    // new walks. A collection alone changes no reading.
    if(walk->rotated && C->scan.size() > 1)
    {
      // A singleton queue cannot gain a sibling without a fork. Charge
      // each enclosing singleton once, not once per turn.
      auto & prefix = walk->serial_prefix;
      while(prefix < this->qstack.size() && this->qstack[prefix]->size() == 1)
        ++prefix;
      bool const last = prefix == this->qstack.size();
      auto & depth = walk->probe_depth;
      auto & field = walk->probe_field;
      if(last || !depth || depth >= C->scan.size())
      {
        depth = C->scan.size() - 1;
        field = 0;
      }
      do
      {
        ++this->istate.normalization_visits;
        auto const & level = C->scan.local_level(depth - 1);
        if(field <= level.index) field = level.index + 1;
        if(field < level.end)
        {
          Cursor child = level.cur->successor(field++);
          if(child.kind == 'p' && forward_end(*child)->info->tag == T_FAIL)
          {
            C->scan.resize(depth);
            this->record_failure(C, nullptr);
            return T_FAIL;
          }
        }
        if(field >= level.end) { --depth; field = 0; }
      } while(last && depth);
    }
    auto & clean = walk->clean;
    // Before a branch, only one non-scalar path can be reached. There is
    // no completed subgraph to revisit on an acyclic unary prefix. Enable
    // the memo before descending into the first branch.
    auto & memo_enabled = walk->memo_enabled;
    auto & pending = walk->pending;
    // A frame is completed only after the ordinary scan leaves it. Never
    // record active nodes: in particular a back edge gets today's descent.
    auto complete = [&](size_t depth)
    {
      while(!pending.empty() && pending.back().depth >= depth)
      {
        Node * node = pending.back().node;
        pending.pop_back();
        bool proven = true;
        for(index_type i = 0; i < node->info->arity; ++i)
        {
          Cursor child = node->successor(i);
          if(child.kind == 'p' && !leaf(*child)
              && clean.find(*child) == clean.end())
          {
            proven = false;
            break;
          }
        }
        if(proven) clean.insert(node);
      }
    };
    size_t ret = 0;
    tag_type tag = 0;
    #ifdef SPRITE_TRACE_ENABLED
    PositionKey key;
    #endif
    for(auto * scan = &C->scan; *scan; ++(*scan))
    {
      complete(scan->size());
      tag = inspect::tag_of(scan->cursor());
    redoN:
      switch(tag)
      {
        case T_UNBOXED : continue;
        case T_SETGRD  : walk->interior(scan->cursor());
                         scan->extend(); ++(*scan); continue;
        // Rule N.1: a failed successor fails the configuration.  At the
        // root of the configuration (procD) the discard changes no cell:
        // the root is a cell a sibling configuration shares after a
        // fork, and a failure written over it took the sibling's value
        // (issue #126).  procD drops the configuration on T_FAIL.  A step
        // that normalizes its argument (applynf_step) receives T_FAIL and
        // writes failure into its own redex, as hnf does.  The scan's root
        // can be a shared constructor argument and must not be overwritten.
        // Inside a set function the failure goes into the record of the
        // capsule first (record_failure).
        case T_FAIL    : this->record_failure(C, nullptr);
                         return T_FAIL;
        case T_CONSTR  : *root = this->lift_constraint(C, root, scan->cursor());
                         return inspect::tag_of(root);
        case T_FREE    : tag = this->replace_freevar(C, root);
                         if(tag <= E_RESTART) goto redoN;
                         walk->read_free = true;
                         continue;
        case T_FWD     : {
                           Cursor cur = scan->cursor();
                           gc_count_slot_write(cur.arg);
                           Node * head = *cur;
                           Node * end = forward_end(head);
                           // Exactly compress_fwd_chain's writes: its
                           // next slot already holds end, so only the
                           // head target and the cursor are replaced.
                           gc_count_write(head);
                           NodeU{head}.fwd->target = end;
                           *cur = end;
                         }
                         tag = inspect::tag_of(scan->cursor());
                         goto redoN;
        case T_CHOICE  : *root = this->pull_tab(C, root, scan->cursor());
                         return T_CHOICE;
        case T_FUNC    : if(this->stack_exhausted()) { tag = E_UNWIND; goto redoN; }
                         ret = scan->size();
                         #ifdef SPRITE_TRACE_ENABLED
                         if(this->trace) { key = this->trace->enter_position(this->Q(), *scan); }
                         #endif
                         tag = this->procS(C);
                         #ifdef SPRITE_TRACE_ENABLED
                         if(this->trace) { this->trace->exit_position(this->Q(), key); }
                         #endif
                         scan->resize(ret);
                         goto redoN;
        case E_YIELD   :
        case E_DIVERGE :
        case E_TERMINATE:
        case E_ERROR   :
        case E_RESTART : return tag;
        case E_UNWIND  :
        case E_GC      :
        case E_ROTATE  :
        case E_RESIDUAL: walk->rotated = tag == E_ROTATE;
                         C->pause(owner, root, walk);
                         return tag;
        default        :
          if(leaf(*scan->cursor()))
          {
            ++this->istate.normalization_visits;
            continue;
          }
          if(memo_enabled && clean.find(*scan->cursor()) != clean.end())
            continue;
          ++this->istate.normalization_visits;
          if(!is_partial(*scan->cursor()->info) && !(scan->cursor()->info->flags & F_OPAQUE))
          {
            // D53: test the whole constructor cell before descending.
            // Forward chains denote the rewritten shared cell; inspect
            // its tag without evaluating any successor.  N.2 still
            // pull-tabs a choice only when the scan reaches it.  This
            // also runs when procS returns a constructor at the cursor.
            Node * const cell = *scan->cursor();
            walk->interior(cell);
            unsigned branches = 0;
            for(index_type i = 0; i < cell->info->arity; ++i)
            {
              Cursor child = cell->successor(i);
              if(child.kind != 'p') continue;
              Node * end = forward_end(*child);
              if(end->info->tag == T_FAIL)
              {
                this->record_failure(C, nullptr);
                return T_FAIL;
              }
              if(!memo_enabled && !leaf(end))
                ++branches;
            }
            if(branches > 1) memo_enabled = true;
            if(memo_enabled) pending.push_back({cell, scan->size()});
            scan->extend();
          }
      }
    }
    complete(0);
    return T_CTOR;
  }

  tag_type RuntimeState::procS(Configuration * C)
  {
    TRACE_STEP_ENTER(C->cursor())
    #if defined(SPRITE_SCHEDULER_COUNTERS) || defined(SPRITE_GC_WRITE_COUNTERS)
    // The redex is rewritten in place, so its address names it after the
    // step as well.  A function node is never a pinned object.
    Node * const redex = C->cursor().arg->node;
    assert(!is_pinned(*redex->info));
    #endif
    // The checker records the redex before the step and checks the
    // completed step after it (curryrt/checker.hpp).
    if(this->checker)
      this->checker->step_begin(C);
    auto status = C->cursor()->info->step(this, C);
    if(this->checker)
      this->checker->step_end(C, status);
    // A step writes its result into its redex.  The counter of writes into
    // old nodes (gc/wdgc.cpp) runs on every return: an interrupted step may
    // have written too (writeFile advances its string in place before the
    // next hnf).
    GC_COUNT_REDEX_WRITE(redex);
    TRACE_STEP_EXIT(C->cursor())
    // Only a rewrite counts as a step.  A status below E_RESTART means the
    // step was interrupted (E_UNWIND, E_GC, E_ROTATE, E_TERMINATE), suspended
    // (E_RESIDUAL), or raised an error (E_ERROR), and the redex is as it was.
    // The former runtime applies the same rule (see S in fairscheme.py).
    //
    // A completed step is the safepoint of the scheduler: the periodic
    // rotation and a requested collection interrupt here (check_interrupts).
    // The step rewrote its redex, most often in place, so the status is the
    // tag of the result; the interrupt replaces it, and the caller finds the
    // result in the graph when the configuration runs again.  Before the
    // in-place rewrite every step left a forward node, and the check ran
    // when a consumer compressed it.  E_RESTART passes unchanged: it tells
    // every enclosing step that the root was replaced (replace_freevar), and
    // each of them counts it on the way out. The scheduler services the
    // deferred collection after they have all unwound, without advancing
    // the rotation clock that has always excluded these returns.
    if(status >= E_RESTART)
    {
      // The step limit (see step_limit): the evaluation ends after this
      // step, with the redex as the step wrote it.  The test reads the
      // count before the increment, from the value count_step loads, so
      // that it costs one compare per completed step; the limit is NOLIMIT
      // unless the stepper set one.
      bool const last = this->steps_total + 1 >= this->step_limit;
      this->count_step();
      SCHEDULER_COUNT_SHARED(redex, C);
      if(__builtin_expect(last, 0))
        return E_TERMINATE;
      if(status != E_RESTART)
        status = this->check_interrupts(status);
    }
    return status;
  }

  tag_type RuntimeState::hnf(
      Configuration * C, Variable * inductive, void const * guides
    , bool monadic, bool literal_probe
    )
  {
    Cursor _0 = C->cursor();
    // The checker tests the inductive position against the definitional
    // tree of the operation (B2; curryrt/checker.hpp).
    if(this->checker)
      this->checker->hnf(C, inductive);
    // A choice at the inductive position of a monadic step is an error: an
    // I/O action cannot fork.  The former runtime raises NondetMonadError
    // there.  The flag covers a strict application of a monadic function,
    // whose argument is evaluated by ($!) on behalf of that function.
    monadic = monadic || is_monadic(*_0->info);
    // Indexing may already have crossed a guard before the probe starts.
    // Keep its original equality graph, as for a guard returned by a step.
    if(literal_probe && !inductive->guards.empty())
      return T_SETGRD;
    tag_type tag = inspect::tag_of(inductive->target);
    while(true)
    {
      if(literal_probe && tag != T_FUNC && tag != T_FWD)
      {
        // Leave nonliteral heads at their original position in the graph.
        if(tag >= T_CTOR)
        {
          auto info = inductive->target->info;
          if(info != &Int_Info && info != &Char_Info && info != &Float_Info
              && !is_bigint(*inductive->target))
            return T_FREE;
        }
        return tag;
      }
      switch(tag)
      {
        // The step at the inductive position rewrote it to a guarded
        // expression: a function returned its guarded argument (set1 id x).
        // Cross the guard as the indexer does (Variable::skip): its set
        // joins the guards of the variable, and the guarded expression
        // becomes the target.  rvalue puts the guard back, and a choice
        // found below it joins the escape set (update_escape_sets).
        case T_SETGRD:
        {
          SetGrdNode * guard = NodeU{inductive->target}.setgrd;
          inductive->guards.push_back(guard->set);
          inductive->realpath.push_back(1);
          inductive->target = Cursor(guard->value);
          tag = inspect::tag_of(inductive->target);
          continue;
        }
        // A split capsule can have another reader of this same call.
        // Forward the failure with its argument guards, never the guards
        // of this caller above the redex (#528).
        case T_FAIL:
        {
          this->record_failure(C, inductive);
          Node * failure = Fail;
          if(!inductive->guards.empty() && this->in_recursive_call())
          {
            // Forwards are compressed. With only the argument index and
            // one edge per guard, the slot already holds the guarded
            // failure. Below a constructor, rebox just the failed field;
            // enclosing calls can then share that chain too.
            auto const & path = inductive->realpath;
            failure = path.size() == 1 + inductive->guards.size()
                ? *_0->successor(path[0]) : inductive->rvalue();
          }
          _0->forward_to(failure);
          return T_FWD;
        }
        case T_CONSTR: _0->forward_to(this->lift_constraint(C, inductive));
                       return T_FWD;
        case T_FREE  : tag = this->replace_freevar(C, inductive, guides);
                       continue;
        case T_FWD   : compress_fwd_chain(inductive->target);
                       tag = inspect::tag_of(inductive->target);
                       continue;
        case T_CHOICE: if(monadic)
                         return this->nondet_monad_error(C);
                       inductive->update_escape_sets(); // move this into pull_tab?
                       _0->forward_to(this->pull_tab(C, inductive));
                       return T_FWD;
        // A step that rewrites the redex in place to another function node
        // (a tail call) is followed by the step of that node under the same
        // scan frame.
        case T_FUNC  : if(this->stack_exhausted()) return E_UNWIND;
                       C->scan.push(inductive);
                       do
                         tag = this->procS(C);
                       while(tag == T_FUNC);
                       C->scan.pop();
                       continue;
        default      :
          // A class selector needs its dictionary before reading method
          // slots.  Constructor guides in general serve narrowing; this
          // check concerns the dictionary representation alone.
          if(tag >= T_CTOR && guides)
          {
            auto const * values = static_cast<ValueSet const *>(guides);
            if(values->kind == 't')
            {
              auto const * type = static_cast<DataType const *>(guides);
              if((type->flags & F_DICTIONARY)
                  && inductive->target->info->type != type)
                throw EvaluationError("ill-typed application: unexpected constructor type");
            }
          }
          return tag;
      }
    }
  }

  // Head-normalizes the expression at ``inductive`` and reports a free
  // variable there as T_FREE instead of E_RESIDUAL.  The caller handles the
  // variable itself (it binds it, or builds a constraint), so the residual
  // that hnf recorded for it (see instantiate) is taken back: the variable
  // and its group (add_residual records both).  Left in place, it made the
  // configuration "not ready" when the step was interrupted (E_GC,
  // E_ROTATE, E_UNWIND) before the caller acted on the variable, and a
  // nested scheduler then reported a false suspension.
  //
  // The equality steps pass the marker FREE_IN_CONFIGURATION as the guides
  // (currylib/prelude/constr.cpp): a variable that is free in the
  // configuration is reported although a generator exists (replace_freevar
  // in state/rts_freevars.cpp).
  tag_type RuntimeState::hnf_or_free(
      Configuration * C, Variable * inductive, void const * guides
    )
  {
    tag_type tag = this->hnf(C, inductive, guides);
    if(tag == E_RESIDUAL && inspect::isa_freevar(inductive->target))
    {
      C->remove_residual(obj_id(inductive->target));
      return T_FREE;
    }
    else
      return tag;
  }
}

