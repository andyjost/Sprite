#include "curryrt/checker.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/fingerprint.hpp"
#include "curryrt/state/rts.hpp"
#include <algorithm>
#include <cstdint>
#include <chrono>
#include <limits>
#include <sstream>

namespace curryrt
{
  uint64_t RuntimeState::time_rotation_clock_ns()
  {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
      ).count();
  }

  bool RuntimeState::time_rotation_due(Queue * Q)
  {
    Configuration * C = Q->front();
    auto const now = this->time_now_ns();
    if(!C->time_turn_minimum)
    {
      char probe;
      auto const base = reinterpret_cast<std::uintptr_t>(this->stack_base);
      auto const here = reinterpret_cast<std::uintptr_t>(&probe);
      size_t const depth = this->stack_base
          ? (base > here ? base - here : here - base) : 0;
      this->time_stack_maximum = std::max(this->time_stack_maximum, depth);
      // Leave the shallow scheduler frames out of the resumption cost.
      // One step per 256 deeper bytes amortizes the descent of Retain2's length chain
      // (see the #290 measurements); a shallow turn needs just one step.
      size_t const shallow_bytes = 4096;
      size_t const bytes_per_step = 256;
      C->time_turn_minimum = std::max<size_t>(
          1, (depth > shallow_bytes ? depth - shallow_bytes : 0) / bytes_per_step
        );
      // Include this tick's completed step.  Freeze the minimum here:
      // following a stack that keeps growing could starve the next turn.
      C->time_turn_start = C->steps - 1;
      // Saturate an unrepresentably distant deadline instead of wrapping.
      auto const latest = std::numeric_limits<uint64_t>::max();
      C->time_turn_deadline_ns =
          this->rotation_quantum_ns > (latest - now) / TIME_TURN_QUANTA
          ? latest : now + TIME_TURN_QUANTA * this->rotation_quantum_ns;
      this->time_turn_maximum = std::max(
          this->time_turn_maximum, C->time_turn_minimum
        );
    }
    // A turn lasts at most until its first observed tick (a quantum and
    // the step in progress), then K quanta (K = 100), then until the next
    // tick is observed at a completed step (a quantum and that step).
    // The minimum only shortens this bound. It holds whatever a step costs,
    // provided each step ends and the ticker thread is scheduled.
    if(C->steps - C->time_turn_start < C->time_turn_minimum)
    {
      if(now < C->time_turn_deadline_ns)
      {
        ++this->time_rotation_deferred;
        return false;
      }
      ++this->time_rotation_bounded;
    }
    ++this->time_rotations;
    return true;
  }

  void RuntimeState::append(std::unique_ptr<Configuration> config)
  {
    this->Q()->push_back(std::move(config));
  }

  void RuntimeState::prepend(std::unique_ptr<Configuration> config)
  {
    this->Q()->push_front(std::move(config));
  }

  // Takes the front configuration out of the current queue and destroys
  // it.  Its nodes stay in the graph until the collector finds them
  // unreachable.
  void RuntimeState::drop(TraceOpt trace)
  {
    #ifdef SPRITE_TRACE_ENABLED
    if(trace && this->trace)
      this->trace->failed(this->Q());
    #endif
    this->Q()->pop_front();
  }

  Expr RuntimeState::make_value()
  {
    Cursor root = this->E();
    // A top-level IO action yields its payload, as in the former runtime.
    if(root.kind == 'p' && root->info == &IO_Info)
      root = root->successor(0);
    // The copies of the free variables of the value live outside this
    // evaluation.  Count them, so that a later goal that holds the value is
    // walked.  See InterpreterState::external_freevars.
    size_t freevars = 0;
    // Set evaluation consumes a Curry value, never a Python result.
    Expr value = result_strings && !in_recursive_call() && !S()
        ? copy_result(root, *result_strings, freevars, istate.copy_forward_reads)
        : copy_graph(root, SKIPFWD, S(), nullptr, &freevars, &istate.copy_forward_reads);
    this->istate.external_freevars += freevars;
    return value;
  }

  static bool _make_ready(RuntimeState * rts, Configuration * C)
  {
    if(C->forced_rotate)
    {
      C->forced_rotate = false;
      return true;
    }
    if(C->residuals.empty())
      return true;
    Residuals remaining;
    bool ready = false;
    for(auto const & [vid, kinds]: C->residuals)
    {
      // The collector keeps the variable of a residual while the
      // configuration lives (see gc/wdgc.cpp).  A variable without a node
      // cannot be bound, so the configuration keeps waiting on it.
      Node * var = rts->get_freevar(vid);
      assert(var);
      unsigned char pending = kinds;
      if(var)
      {
        if((kinds & DEMAND) && !rts->is_void(C, var))
          pending &= ~DEMAND;
        if((kinds & BOUND) && !rts->is_free_in_configuration(C, var))
          pending &= ~BOUND;
      }
      if(pending)
        remaining.insert(vid, pending);
      ready |= pending != kinds;
    }
    if(ready)
    {
      C->residuals.swap(remaining);
      return true;
    }
    else
      return false;
  }

  bool RuntimeState::ready()
  {
    Queue * Q = this->Q();
    size_t const N = Q->size();
    if(!N)
      return false;
    Configuration * C = nullptr;
    for(size_t i=0; i<N; ++i)
    {
      // The front is about to be read and stepped: it must be private to
      // this queue.
      C = Q->unshare_front();
      if(_make_ready(this, C))
        return true;
      else
        this->rotate(Q);
    }
    throw EvaluationSuspended("");
  }

  Expr RuntimeState::release_value()
  {
    // The checker tests the value before it is made (curryrt/checker.hpp).
    if(this->checker)
      this->checker->yield_(this->C());
    Expr value = this->make_value();
    #ifdef SPRITE_TRACE_ENABLED
    if(this->trace) this->trace->yield(value);
    #endif
    SCHEDULER_COUNT_END(this->C(), END_VALUE);
    this->drop(NOTRACE);
    return value;
  }

  void RuntimeState::rotate(Queue * Q, bool forced)
  {
    assert(Q);
    if(forced)
      Q->front()->forced_rotate = true;
    if(this->search == SearchMode::dfs && forced)
      return;
    if(Q->size() > 1)
    {
      Q->front()->time_turn_minimum = 0;
      Q->front()->time_turn_deadline_ns = 0;
      Q->rotate();
    }
  }

  // Handles E_UNWIND for C, the head of Q: the evaluation of C reached the
  // stack limit and unwound to procD.  Returns true when procD continues with
  // Q, and false when the unwind goes to the enclosing queue.
  //
  // A configuration that took no step since it last unwound is stuck: it
  // repeats the same descent and reaches the limit at the same point.  (A
  // step of a nested set-function evaluation counts for the enclosing
  // configuration.)  Re-scanning a configuration from its root repeats the
  // descent but loses no work, because the graph holds every result.
  //
  // In the outermost queue, a configuration that made progress runs again
  // after the others.  A stuck one requests the large-stack worker.  With
  // escalation disabled, or on the worker itself, it is dropped and its
  // error waits until the queue is empty (see procD), so the other
  // alternatives still produce their values.  In a nested queue, a configuration cannot be dropped without
  // losing a value of the set function.  It runs again after the others when
  // any step was taken since it last unwound.  That keeps a sibling that can
  // proceed running.  When no step was taken, the enclosing queue decides.
  bool RuntimeState::unwind(Queue * Q, Configuration * C)
  {
    if(this->in_recursive_call())
    {
      if(Q->size() > 1 && this->steps_total != C->unwind_total)
      {
        C->unwind_total = this->steps_total;
        this->rotate(Q, true);
        return true;
      }
      return false;
    }
    if(C->steps != C->unwind_steps)
    {
      C->unwind_steps = C->steps;
      this->rotate(Q, true);
      return true;
    }
    if(this->worker_stack && !on_evaluation_worker())
    {
      this->escalation_requested = true;
      return false;
    }
    if(this->deferred_error.empty())
    {
      std::stringstream ss;
      ss << "stack limit of " << this->stack_room
         << " bytes exceeded (flag stack_limit)";
      if(on_evaluation_worker())
        ss << "; worker_stack reservation attempts in bytes: "
           << this->worker_attempts;
      this->deferred_error = ss.str();
    }
    SCHEDULER_COUNT_END(C, END_FAILURE);
    this->drop();
    return true;
  }

  // Sets the error for a choice inside a monadic action and returns E_ERROR.
  // The error value is the Prelude's NondetError, which catch hands to the
  // handler.  The former runtime raises NondetMonadError with the same text.
  tag_type RuntimeState::nondet_monad_error(Configuration * C)
  {
    Node * value = Node::create(
        ioerror_info(this, NONDET_ERROR), cstring(NONDET_MONAD_ERROR_TEXT)
      );
    C->set_error(value, NONDET_MONAD_ERROR_TEXT, ErrorKind::nondet);
    return E_ERROR;
  }

  void RuntimeState::set_goal(Node * goal)
  {
    this->prepend(Configuration::create(goal));
    // See InterpreterState::external_freevars.
    if(goal && this->istate.external_freevars)
      this->register_freevars(goal);
  }
}
