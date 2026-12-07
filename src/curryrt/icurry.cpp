#include "curryrt/bigint.hpp"
#if defined(_WIN32)
#include <malloc.h>
#else
#include <alloca.h>
#endif
#include <cassert>
#include <algorithm>
#include <cstring>
#include <atomic>
#include <mutex>
#include <new>
#include <stdexcept>
#include <unordered_set>
#include <unordered_map>
#include <utility>
#include "curryrt/builtins.hpp"
#include "curryrt/currylib/setfunctions.hpp"
#include "curryrt/graph/node.hpp"
#include "curryrt/icurry.hpp"
#include "curryrt/tiered.hpp"
#include "curryrt/module.hpp"
#include "curryrt/state/rts.hpp"

// The ICurry interpreter.  See icurry.hpp for the machine and the opcodes.
//
// The interpreter mirrors the generated code of backends/cxx/compiler.py
// statement by statement: a register is the Node * of a pass-through
// argument (Node::successor_node, Variable::successor_node), a variable is
// the Variable of a scrutinee (the indexer of Variable), a case is a call of
// hnf followed by a switch on the tag, and a return writes its result into
// the redex when the result fits (Node::rewrite) or forwards the redex to
// it.  So the two forms of a function take the same steps and allocate the
// same nodes, and the scheduler sees no difference between them.
namespace curryrt
{
  // Private completion records: phase (queued, taken, complete), and a
  // process-generation flag. Neither field owns a ticket or fork activity.
  using HotCompletion = std::pair<std::atomic<unsigned>, std::shared_ptr<std::atomic<bool>>>;
  using HotSnapshot = std::vector<std::pair<std::uintptr_t, std::shared_ptr<HotCompletion>>>;
  namespace
  {
    // Every bytecode lives as long as the process, like the info tables of
    // a loaded module.
    std::deque<std::unique_ptr<Bytecode>> g_functions;
    // A reused table can attach the same body again after reset. Keep its
    // constants at their original addresses: cached native code can name them.
    std::unordered_map<InfoTable const *, Bytecode *> g_latest_functions;

    bool same_valueset(ValueSetData const & a, ValueSetData const & b)
    {
      if(a.set.kind != b.set.kind || a.args.size() != b.args.size()) return false;
      for(size_t i = 0; i < a.args.size(); ++i)
        switch(a.set.kind)
        {
          case 'i': if(a.args[i].ub_int != b.args[i].ub_int) return false; break;
          case 'c': if(a.args[i].ub_char != b.args[i].ub_char) return false; break;
          case 'p': if(a.args[i].node != b.args[i].node) return false; break;
          case 'f':
            if(std::memcmp(&a.args[i].ub_float, &b.args[i].ub_float,
                           sizeof(unboxed_float_type))) return false;
            break;
          default: return false;
        }
      return true;
    }

    bool same_bytecode(Bytecode const & a, Bytecode const & b)
    {
      if(a.owner != b.owner || a.code != b.code || a.nregs != b.nregs
          || a.nvars != b.nvars || a.nstack != b.nstack
          || a.consts.size() != b.consts.size() || a.strings != b.strings
          || a.valuesets.size() != b.valuesets.size()) return false;
      // Only owned strings and value sets may differ in address. All other
      // constants must still name precisely the same node, table or type.
      std::unordered_map<void const *, void const *> owned;
      for(size_t i = 0; i < a.strings.size(); ++i)
        owned[b.strings[i].c_str()] = a.strings[i].c_str();
      for(size_t i = 0; i < a.valuesets.size(); ++i)
      {
        if(!same_valueset(a.valuesets[i], b.valuesets[i])) return false;
        owned[&b.valuesets[i].set] = &a.valuesets[i].set;
      }
      for(size_t i = 0; i < a.consts.size(); ++i)
      {
        auto found = owned.find(b.consts[i]);
        auto constant = found == owned.end() ? b.consts[i] : found->second;
        if(a.consts[i] != constant) return false;
      }
      return true;
    }

    char const * const OPCODE_NAMES[NUM_OPCODES] = {
        "LOAD_ROOT_SUCC", "LOAD_VAR_SUCC", "BIND_ROOT", "BIND_VAR"
      , "COPY_REG", "COPY_VAR", "FREE_REG", "PUSH_REG", "PUSH_VAR"
      , "PUSH_ROOT", "PUSH_CONST", "PUSH_SUCC", "PUSH_PATH", "MAKE"
      , "MAKE_PARTIAL", "MAKE_STRING", "STORE_REG", "STORE_VAR", "SET_SUCC"
      , "EXEMPT", "RET_REF", "RET_NODE", "RET_STRING", "CASE_CONS"
      , "CASE_LIT"
      };

    // The Variable objects of a frame.  They are made in place when the
    // step starts and destroyed on every way out of it, so that a path or a
    // guard list that outgrew its inline room is released.
    struct Frame
    {
      Frame(void * storage, uint32_t n)
        : vars((Variable *) storage), n(n)
      {
        for(uint32_t i=0; i<n; ++i)
          new(this->vars + i) Variable();
      }
      ~Frame()
      {
        for(uint32_t i=0; i<this->n; ++i)
          this->vars[i].~Variable();
      }
      Frame(Frame const &) = delete;
      Frame & operator=(Frame const &) = delete;
      Variable * vars;
      uint32_t   n;
    };

    // The variable at the end of ``path`` from the redex (ROOT_VAR) or from
    // a variable of the frame: the indexer of Variable, one entry at a time.
    inline Variable index_path(
        Cursor const & redex, Variable const * vars, uint32_t base
      , uint32_t const * path, uint32_t n
      )
    {
      assert(n >= 1);
      Variable var = base == ROOT_VAR
          ? Variable(*redex, (index_type) path[0])
          : vars[base][(index_type) path[0]];
      for(uint32_t i=1; i<n; ++i)
        var = var[(index_type) path[i]];
      return var;
    }

    inline uint64_t read_u64(uint32_t const * units)
    {
      return uint64_t(units[0]) | (uint64_t(units[1]) << 32);
    }
  }

  namespace
  {
    std::mutex * g_hot_mutex = new std::mutex;
    auto * g_hot = new std::vector<ICurryWork>;
    enum { HOT_QUEUED, HOT_TAKEN, HOT_COMPLETE };
    struct HotObservation
    {
      ICurryWork identity; // No activity: used only for owner/generation selection.
      std::shared_ptr<HotCompletion> completion;
    };
    // The key is borrowed; the activity deleter completes the observation.
    auto * g_hot_pending = new std::unordered_map<ForkWork const *, HotObservation>;
    auto g_hot_process = std::make_shared<std::atomic<bool>>(true);
    size_t g_hot_prune_at = 64;

    void prune_hot_pending()
    {
      for(auto it = g_hot_pending->begin(); it != g_hot_pending->end(); )
        if(it->second.completion->first.load() == HOT_COMPLETE)
          it = g_hot_pending->erase(it);
        else
          ++it;
      // Amortize admission scans, including when no worker or waiter runs.
      g_hot_prune_at = std::max(size_t(64), 2 * g_hot_pending->size());
    }

    void complete_hot(ICurryWork const & work)
    {
      auto found = g_hot_pending->find(work.activity.get());
      if(found != g_hot_pending->end())
        found->second.completion->first.store(HOT_COMPLETE);
    }
  }

  ICurryWork icurry_work(InfoTable * info)
  {
    auto bc = icurry_bytecode(info);
    if(!bc || !bc->owner)
      throw std::invalid_argument("icurry_work: table has no owned bytecode");
    return {info, bc, bc->owner, bc->generation, {}};
  }
  void icurry_set_hot_threshold(InterpreterState & state, uint32_t threshold, bool llvm)
    { state.hot_threshold = threshold; state.llvm_hot = llvm; }
  uint32_t icurry_hot_threshold(InterpreterState const & state)
    { return state.hot_threshold; }
  std::vector<ICurryWork> icurry_take_hot()
  {
    std::vector<ICurryWork> hot;
    std::lock_guard<std::mutex> lock(*g_hot_mutex);
    hot.swap(*g_hot);
    for(auto const & work: hot)
    {
      auto found = g_hot_pending->find(work.activity.get());
      if(found != g_hot_pending->end())
        found->second.completion->first.store(HOT_TAKEN);
    }
    return hot;
  }

  void icurry_finish_hot(std::vector<ICurryWork> const & hot)
  {
    std::lock_guard<std::mutex> lock(*g_hot_mutex);
    for(auto const & work: hot)
    {
      complete_hot(work);
      if(work.activity) work.activity->finish();
    }
    prune_hot_pending();
  }

  // Publication completes the barrier, but the worker retains fork activity
  // until its finally, exactly as before the barrier existed.
  void icurry_complete_hot(std::vector<ICurryWork> const & hot)
  {
    std::lock_guard<std::mutex> lock(*g_hot_mutex);
    for(auto const & work: hot) complete_hot(work);
    prune_hot_pending();
  }

  // Private binding entry: snapshot without the heap or Python JIT locks.
  HotSnapshot icurry_hot_snapshot(InterpreterState const & state)
  {
    HotSnapshot result;
    std::lock_guard<std::mutex> lock(*g_hot_mutex);
    prune_hot_pending();
    for(auto const & entry: *g_hot_pending)
    {
      auto const & work = entry.second.identity;
      if(work.owner == state.modules.storage && work.valid())
        result.emplace_back(reinterpret_cast<std::uintptr_t>(work.info),
            entry.second.completion);
    }
    return result;
  }

  bool icurry_hot_pending(HotSnapshot const & snapshot, bool include_queued)
  {
    for(auto const & entry: snapshot)
    {
      auto const & completion = *entry.second;
      auto phase = completion.first.load();
      if(completion.second->load() && (phase == HOT_TAKEN
          || (include_queued && phase == HOT_QUEUED))) return true;
    }
    return false;
  }

  tag_type icurry_step(RuntimeState * rts, Configuration * C)
  {
    Cursor const _0 = C->cursor();
    Bytecode const * bc = (Bytecode const *) _0->info->aux;
    assert(bc);
    if(uint32_t const threshold = rts->istate.hot_threshold)
    {
      if(++bc->calls == threshold)
      {
        // A C++ backend can deliberately leave a function unarmed. Only
        // LLVM interpreters have a consumer for the per-function queue.
        if(!cxx_hot(_0->info) && rts->istate.llvm_hot)
        {
          auto work = icurry_work(const_cast<InfoTable *>(_0->info));
          auto completion = std::make_shared<HotCompletion>(HOT_QUEUED, g_hot_process);
          work.activity = std::shared_ptr<ForkWork>(new ForkWork,
              [completion](ForkWork * activity) {
                completion->first.store(HOT_COMPLETE);
                delete activity;
              });
          std::lock_guard<std::mutex> lock(*g_hot_mutex);
          if(g_hot_pending->size() >= g_hot_prune_at) prune_hot_pending();
          g_hot_pending->insert_or_assign(work.activity.get(), HotObservation{
              ICurryWork{work.info, work.bytecode, work.owner, work.generation, {}},
              completion});
          g_hot->push_back(std::move(work));
        }
      }
    }
    uint32_t const * const code = bc->code.data();
    void const * const * const K = bc->consts.data();
    // The frame.  The registers start null: a plain variable not yet
    // assigned reads as null, as an unassigned Variable does (a recursive
    // let refers to a cell before it exists).
    Node ** const regs = (Node **) alloca(sizeof(Node *) * (bc->nregs + 1));
    std::memset(regs, 0, sizeof(Node *) * bc->nregs);
    Node ** const stack = (Node **) alloca(sizeof(Node *) * (bc->nstack + 1));
    Node ** const cells = (Node **) alloca(sizeof(Node *) * (bc->nvars + 1));
    Frame frame(alloca(sizeof(Variable) * (bc->nvars + 1)), bc->nvars);
    Variable * const vars = frame.vars;
    uint32_t pc = 0;
    size_t sp = 0;
    while(true)
    {
      uint32_t const * const op = code + pc;
      switch((Opcode) op[0])
      {
        case OP_LOAD_ROOT_SUCC:
          regs[op[1]] = _0->successor_node((index_type) op[2]);
          pc += 3;
          break;
        case OP_LOAD_VAR_SUCC:
          regs[op[1]] = vars[op[2]].successor_node((index_type) op[3]);
          pc += 4;
          break;
        case OP_BIND_ROOT:
          vars[op[1]] = index_path(_0, vars, ROOT_VAR, op + 3, op[2]);
          pc += 3 + op[2];
          break;
        case OP_BIND_VAR:
          vars[op[1]] = index_path(_0, vars, op[2], op + 4, op[3]);
          pc += 4 + op[3];
          break;
        case OP_COPY_REG:
          regs[op[1]] = regs[op[2]];
          pc += 3;
          break;
        case OP_COPY_VAR:
          vars[op[1]] = vars[op[2]];
          pc += 3;
          break;
        case OP_FREE_REG:
          regs[op[1]] = rts->freshvar();
          pc += 2;
          break;
        case OP_PUSH_REG:
          stack[sp++] = regs[op[1]];
          pc += 2;
          break;
        case OP_PUSH_VAR:
          stack[sp++] = vars[op[1]].rvalue();
          pc += 2;
          break;
        case OP_PUSH_ROOT:
          stack[sp++] = *_0;
          pc += 1;
          break;
        case OP_PUSH_CONST:
          stack[sp++] = (Node *) K[op[1]];
          pc += 2;
          break;
        case OP_PUSH_SUCC:
          stack[sp++] = op[1] == ROOT_VAR
              ? _0->successor_node((index_type) op[2])
              : vars[op[1]].successor_node((index_type) op[2]);
          pc += 3;
          break;
        case OP_PUSH_PATH:
          stack[sp++] = index_path(_0, vars, op[1], op + 3, op[2]).rvalue();
          pc += 3 + op[2];
          break;
        case OP_MAKE:
        {
          uint32_t const n = op[2];
          assert(sp >= n);
          Node * node = icurry_make_node(
              (InfoTable const *) K[op[1]], stack + sp - n, n
            );
          sp -= n;
          stack[sp++] = node;
          pc += 3;
          break;
        }
        case OP_MAKE_PARTIAL:
        {
          uint32_t const n = op[2];
          assert(sp >= n && n >= 1);
          static_assert(sizeof(Arg) == sizeof(Node *), "");
          // The array form: the count is a size_t, or the call resolves to
          // the variadic form.
          Node * node = Node::create_partial(
              (InfoTable const *) K[op[1]], (Arg const *) (stack + sp - n)
            , (size_t) n
            );
          sp -= n;
          stack[sp++] = node;
          pc += 3;
          break;
        }
        case OP_MAKE_STRING:
          stack[sp++] = cstring((char const *) K[op[1]]);
          pc += 2;
          break;
        case OP_STORE_REG:
          assert(sp >= 1);
          regs[op[1]] = stack[--sp];
          pc += 2;
          break;
        case OP_STORE_VAR:
        {
          // As the generated code does for a variable assigned a new node:
          // the Variable targets a cell of the frame, with no path and no
          // guard (Node * tmp = ...; var.target = tmp;).
          assert(sp >= 1);
          uint32_t const v = op[1];
          cells[v] = stack[--sp];
          vars[v] = Variable();
          vars[v].target = Cursor(cells[v]);
          pc += 2;
          break;
        }
        case OP_SET_SUCC:
        {
          // The patch of a recursive let: index to the parent of the slot,
          // then write the slot (Variable::set_successor).
          assert(sp >= 1);
          uint32_t const n = op[2];
          uint32_t const * path = op + 3;
          Node * value = stack[--sp];
          if(n == 1)
            vars[op[1]].set_successor((index_type) path[0], value);
          else
          {
            Variable parent = index_path(_0, vars, op[1], path, n - 1);
            parent.set_successor((index_type) path[n - 1], value);
          }
          pc += 3 + n;
          break;
        }
        case OP_EXEMPT:
          return _0->make_failure();
        case OP_RET_REF:
          assert(sp == 1);
          return _0->forward_or_copy(stack[0]);
        case OP_RET_NODE:
        {
          InfoTable const * info = (InfoTable const *) K[op[1]];
          uint32_t const n = op[2];
          assert(sp == n);
          Node * const redex = *_0;
          // The result is written into the redex when it fits the block
          // (Node::rewrite): the arguments are on the stack already, so a
          // successor of the redex among them is read before the slots are
          // written.  A pinned constructor is never written into a redex.
          if(!is_pinned(*info) && info->alloc_size <= redex->info->alloc_size)
          {
            assert(!gc_is_literal(redex));
            size_t const old_bytes = redex->info->alloc_size;
            RawNodeMemory mem{redex};
            *mem.info++ = info;
            for(uint32_t i=0; i<n; ++i)
              *mem.boxed++ = stack[i];
            gc_pad_slack(redex, old_bytes, info->alloc_size);
            return info->tag;
          }
          redex->forward_to(icurry_make_node(info, stack, n));
          return T_FWD;
        }
        case OP_RET_STRING:
          // A string node has the smallest block, so it always fits.
          assert(sp == 0);
          return _0->rewrite(&_biString_Info, (char const *) K[op[1]]);
        case OP_CASE_CONS:
        {
          assert(sp == 0);
          uint32_t const ntab = op[3];
          tag_type const tag = rts->hnf(C, &vars[op[1]], K[op[2]]);
          if((uint32_t) tag < ntab)
          {
            uint32_t const target = op[4 + tag];
            if(target != NO_BRANCH)
            {
              pc = target;
              break;
            }
          }
          return tag;
        }
        case OP_CASE_LIT:
        {
          assert(sp == 0);
          Variable & var = vars[op[1]];
          tag_type const tag = rts->hnf(C, &var, op[3] & 256 ? nullptr : K[op[2]], false, op[3] & 512);
          if((op[3] & 512) && tag > E_RESTART && tag < T_CTOR)
          {
            pc = op[5 + 3 * (op[4] - 1) + 2];
            break;
          }
          if(tag < T_CTOR)
            return tag;
          Node * const node = *var.target;
          bool const has_default = op[3] & 128;
          uint32_t const n = op[4] - (has_default ? 1 : 0) - ((op[3] & 512) ? 1 : 0);
          uint32_t const * entry = op + 5;
          switch(op[3] & 127)
          {
            case 'p':
            {
              for(uint32_t i=0; i<n; ++i, entry += 3)
                if(integer_compare(node, (Node *) K[read_u64(entry)]) == 0)
                  goto found;
              break;
            }
            case 'i':
            {
              if(is_bigint(node)) break;
              uint64_t const value = (uint64_t) NodeU{node}.int_->value;
              for(uint32_t i=0; i<n; ++i, entry += 3)
                if(read_u64(entry) == value)
                  goto found;
              break;
            }
            case 'c':
            {
              uint64_t const value = (uint64_t) NodeU{node}.char_->value;
              for(uint32_t i=0; i<n; ++i, entry += 3)
                if(read_u64(entry) == value)
                  goto found;
              break;
            }
            case 'f':
            {
              double const value = NodeU{node}.float_->value;
              for(uint32_t i=0; i<n; ++i, entry += 3)
              {
                uint64_t const bits = read_u64(entry);
                double branch_value;
                std::memcpy(&branch_value, &bits, sizeof(double));
                if(branch_value == value)
                  goto found;
              }
              break;
            }
            default:
              assert(false);
          }
          if(has_default)
          {
            pc = op[5 + 3 * n + 2];
            break;
          }
          return _0->make_failure();
        found:
          pc = entry[2];
          break;
        }
        default:
          throw std::logic_error(
              std::string("bad opcode in the bytecode of ") + _0->info->name
            );
      }
    }
  }

  namespace
  {
    // The tables whose step the JIT made; their bytecode stays in aux.
    std::mutex * g_jit_mutex = new std::mutex;
    std::unordered_set<InfoTable const *> g_jit_steps;
  }

  namespace { cache_hook_type g_cache_hook = nullptr; }

  void icurry_set_cache_hook(cache_hook_type hook) { g_cache_hook = hook; }

  void icurry_install_cached(std::vector<InfoTable *> const & items)
  {
    for(auto info: items)
      if(info && info->step == &icurry_step)
        info->step = &icurry_cached_step;
  }

  tag_type icurry_cached_step(RuntimeState * rts, Configuration * C)
  {
    auto info = const_cast<InfoTable *>(C->cursor()->info);
    auto work = icurry_work(info);
    auto step = g_cache_hook ? g_cache_hook(info) : nullptr;
    // The callback may reload and reuse this table. Install only the result
    // made for our attachment, then run the table's current entry.
    if(step && info->step == &icurry_cached_step)
      icurry_set_step(info, step, work);
    if(info->step == &icurry_cached_step && icurry_bytecode(info) == work.bytecode)
    {
      if(work.valid())
        info->step = &icurry_step;
      return icurry_step(rts, C);
    }
    return info->step(rts, C);
  }

  bool icurry_set_step(InfoTable * info, stepfunc_type step, ICurryWork const & work)
  {
    if(!info || !step)
      throw std::invalid_argument("icurry_set_step: a null argument");
    // Validate the work's original attachment before inspecting its step:
    // a replacement may already have installed its own compiled entry.
    if(!work.valid() || work.info != info || icurry_bytecode(info) != work.bytecode)
      return false;
    if(!is_interpreted_step(info->step))
      throw std::invalid_argument(
          std::string("icurry_set_step: ") + info->name + " is not interpreted"
        );
    {
      std::lock_guard<std::mutex> lock(*g_jit_mutex);
      g_jit_steps.insert(info);
    }
    info->step = step;
    return true;
  }

  bool icurry_is_jit(InfoTable const * info)
  {
    // A table can be reused by a module compiled ahead of time or by the C++
    // compiler backend after an LLVM incarnation.
    // Such a step has no bytecode; the old membership alone is insufficient.
    if(!info || !info->step || !info->aux || is_interpreted_step(info->step))
      return false;
    std::lock_guard<std::mutex> lock(*g_jit_mutex);
    return g_jit_steps.count(info) != 0;
  }

  namespace
  {
    std::mutex * g_posted_mutex = new std::mutex;
    auto * g_posted = new std::vector<std::pair<ICurryWork, stepfunc_type>>;
  }

  void icurry_invalidate(InterpreterState & state)
  {
    // Reset owns the heap and the Python JIT lock before retiring tables.
    auto owner = state.modules.storage;
    ++owner->generation;
    {
      std::lock_guard<std::mutex> lock(*g_hot_mutex);
      g_hot->erase(std::remove_if(g_hot->begin(), g_hot->end(),
          [&](ICurryWork const & work) {
            if(work.owner != owner) return false;
            work.activity->finish();
            return true;
          }), g_hot->end());
      for(auto const & entry: *g_hot_pending)
        if(entry.second.identity.owner == owner)
          entry.second.completion->first.store(HOT_COMPLETE);
      prune_hot_pending();
    }
    std::lock_guard<std::mutex> lock(*g_posted_mutex);
    g_posted->erase(std::remove_if(g_posted->begin(), g_posted->end(),
        [&](auto const & entry) { return entry.first.owner == owner; }), g_posted->end());
  }

  std::atomic<bool> g_icurry_posted{false};

  void icurry_after_fork()
  {
    g_hot_mutex = new std::mutex;
    g_jit_mutex = new std::mutex;
    g_posted_mutex = new std::mutex;
    g_hot = new std::vector<ICurryWork>;
    // Abandon inherited observations without touching a container that another
    // thread might have been changing at fork.
    g_hot_process->store(false);
    g_hot_process = std::make_shared<std::atomic<bool>>(true);
    g_hot_pending = new std::unordered_map<ForkWork const *, HotObservation>;
    g_hot_prune_at = 64;
    g_posted = new std::vector<std::pair<ICurryWork, stepfunc_type>>;
    g_icurry_posted.store(false);
  }


  void icurry_post_step(ICurryWork const & work, stepfunc_type step)
  {
    if(!work.info || !step)
      throw std::invalid_argument("icurry_post_step: a null argument");
    std::lock_guard<std::mutex> lock(*g_posted_mutex);
    if(!work.valid()) return;
    g_posted->emplace_back(work, step);
    g_icurry_posted.store(true, std::memory_order_release);
  }

  size_t icurry_apply_posted()
  {
    std::vector<std::pair<ICurryWork, stepfunc_type>> posted;
    {
      std::lock_guard<std::mutex> lock(*g_posted_mutex);
      posted.swap(*g_posted);
      g_icurry_posted.store(false, std::memory_order_relaxed);
    }
    // Clearing LLVM's queue must not consume the wakeup of the worker of the C++ compiler backend.
    // Clear first, then rearm: a worker publishing after this check sets
    // the flag itself, while an earlier publication is observed here.
    if(g_tiered_pending.load(std::memory_order_acquire))
      g_icurry_posted.store(true, std::memory_order_release);
    size_t applied = 0;
    for(auto const & entry: posted)
    {
      // A table swapped meanwhile, or never interpreted, keeps its step.
      if(!entry.first.valid() || !is_interpreted_step(entry.first.info->step))
        continue;
      if(icurry_set_step(entry.first.info, entry.second, entry.first))
        ++applied;
    }
    return applied;
  }

  void icurry_attach(ModuleRegistry const & owner, InfoTable * info, std::unique_ptr<Bytecode> code)
  {
    if(!info || !code)
      throw std::invalid_argument("icurry_attach: a null argument");
    if(info->tag != T_FUNC)
      throw std::invalid_argument(
          std::string("icurry_attach: ") + info->name + " is not a function"
        );
    if(is_static(*info))
      throw std::invalid_argument(
          std::string("icurry_attach: ") + info->name
          + " is a static info table (a built-in or a compiled module)"
        );
    // The trap step is no code (see curryrt/module.hpp); the bytecode replaces
    // it.
    if(info->step && !is_trapped(info))
      throw std::invalid_argument(
          std::string("icurry_attach: ") + info->name + " has a step already"
        );
    code->owner = owner.storage;
    code->generation = owner.storage->generation.load();
    auto previous = g_latest_functions.find(info);
    if(previous != g_latest_functions.end() && same_bytecode(*previous->second, *code))
    {
      auto kept = previous->second;
      kept->generation = code->generation;
      kept->calls = 0;
      info->aux = kept;
      info->step = &icurry_step;
      return;
    }
    info->aux = code.get();
    info->step = &icurry_step;
    g_latest_functions[info] = code.get();
    g_functions.push_back(std::move(code));
  }

  Bytecode const * icurry_bytecode(InfoTable const * info)
  {
    if(info && (is_interpreted_step(info->step) || icurry_is_jit(info)))
      return (Bytecode const *) info->aux;
    return nullptr;
  }

  size_t icurry_num_functions()
  {
    return g_functions.size();
  }

  char const * icurry_opcode_name(uint32_t opcode)
  {
    return opcode < NUM_OPCODES ? OPCODE_NAMES[opcode] : nullptr;
  }
}
