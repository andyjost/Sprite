#pragma once
#include "curryrt/export.hpp"
#include <atomic>
#include <cstddef>
#include <cstdint>

// The ticker of the time mode of the rotation.
//
// The scheduler rotates its queue of configurations at a safepoint, after a
// completed rewrite step (RuntimeState::check_interrupts), so that a
// diverging alternative cannot starve the others.  Two modes pace the
// rotation.  In step mode the safepoint counts the steps and rotates every
// so many of them (65536 by default); the schedule depends on the program
// alone, so the exact steps and forks of a search reproduce between runs.
// In time mode, the default of the tools, a thread sets the byte g_tick
// every quantum (10 ms by default) with a relaxed store, and the safepoint
// polls the byte: a load and a branch per step, after the increment of the
// step count that both modes keep.  At the first contested tick of a turn,
// the scheduler fixes a minimum of completed steps from the C-stack depth.
// The minimum grows with stack depth so a deep evaluation does new work
// in a turn and not only its descent.  A shallow turn needs just one step.
// At that tick it also fixes a deadline K quanta later (K = 100), using
// this evaluation's quantum. A turn lasts at most until its first observed
// tick (a quantum and the step in progress), then K quanta, then until the
// next tick is observed at a completed step (a quantum and that step).
// The minimum of steps only shortens this bound. It holds whatever a step
// costs, provided each step ends and the ticker thread is scheduled.
// A nested evaluation that consumed a tick sets the byte again when it
// leaves the C stack while another evaluation in time mode is still on it.
// A caller in time mode observes that tick at its next safepoint; a caller
// in step mode does not poll the byte. A caller that unwinds may reach no
// safepoint; the last evaluation in time mode clears the byte when it leaves.
// A waiting alternative waits for these intervals in each turn ahead of it.
//
// The thread starts at the first evaluation in time mode and parks on a
// condition variable while no such evaluation is on the C stack (TickerScope
// counts them), so an idle host process has no wakeups.  It touches g_tick
// and its own state alone, never the runtime.  Its state is a leaked
// singleton: the destructor of a condition variable blocks until its
// waiters left, which would hang the exit of the process (see tiered.cpp).
// The detached thread ends with the process.
//
// A thread does not survive process fork. The child starts with no ticker,
// no active count and a clear byte. Its first evaluation starts a ticker
// when the fork occurred at the idle boundary; a busy child instead raises
// ForkError before resuming Sprite work. Step mode starts no ticker thread.
//
// The native workers of the performance program poll the same byte at their
// back-edges through ticker_due and return to the scheduler when it is set.
namespace curryrt
{
  // The ticker thread sets this byte every quantum. An evaluation that
  // leaves returns a tick it consumed when another evaluation in time mode
  // is still on the C stack. The safepoint clears it, as does the last
  // evaluation in time mode when it leaves. A fork child starts clear.
  extern CURRYRT_DATA std::atomic<unsigned char> g_tick;

  // The hook of the safepoint and native workers: true when a tick is pending.
  inline bool ticker_due()
    { return g_tick.load(std::memory_order_relaxed) != 0; }

  inline void ticker_clear()
    { g_tick.store(0, std::memory_order_relaxed); }

  // Counts an evaluation in time mode on the C stack.  The first one starts
  // the thread or wakes it; the thread parks when the count is zero at a
  // tick.  ``quantum_ns`` is the quantum of this evaluation; the thread
  // takes the last one set.  A quantum of zero is a std::invalid_argument.
  // When the thread cannot start (std::thread throws, as under a limit on
  // the tasks of the user), ticker_enter leaves the count as it was and
  // throws a std::runtime_error that names the ticker and step mode; the
  // next evaluation tries again.
  void ticker_enter(uint64_t quantum_ns);
  void ticker_leave();
  void ticker_restore();

  struct TickerScope
  {
    TickerScope(bool on, uint64_t quantum_ns, bool * consumed = nullptr)
      : on(on), consumed(consumed)
      {
        if(on)
        {
          ticker_enter(quantum_ns);
          if(consumed) *consumed = false;
        }
      }
    ~TickerScope()
      {
        if(on)
        {
          if(consumed && *consumed) ticker_restore();
          ticker_leave();
        }
      }
    TickerScope(TickerScope const &) = delete;
    TickerScope & operator=(TickerScope const &) = delete;
    bool on;
    bool * consumed;
  };

  // The state of the ticker, for the tests and the statistics.
  struct TickerStatus
  {
    bool     started = false;    // the thread exists in this process
    bool     parked = false;     // the thread waits for an evaluation
    size_t   active = 0;         // evaluations in time mode on the C stack
    uint64_t ticks = 0;          // ticks set since the start of the process
    uint64_t quantum_ns = 0;     // the quantum in use
  };
  TickerStatus ticker_status();
}
