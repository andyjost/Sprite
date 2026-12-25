#pragma once
#include <cassert>
#include <cstdint>
#include "curryrt/exceptions.hpp"
#include "curryrt/builtins.hpp"
#include "curryrt/fingerprint.hpp"
#include "curryrt/graph/cursor.hpp"
#include "curryrt/state/scan.hpp"
#include "curryrt/unionfind.hpp"
#include <iosfwd>
#include <memory>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>

namespace curryrt
{
  using StrictConstraints = std::shared_ptr<UnionFind>;
  using BindingMap = DenseMap<Node *>;
  using Bindings = std::shared_ptr<BindingMap>;
  enum WaitKind : unsigned char { DEMAND = 1, BOUND = 2 };

  // A partially evaluated walk is private to one reading of its redex.
  // Never store progress on a shared node. A clone starts with no walks.
  struct ScanProgress
  {
    Scan::Path path;
    Node * argument = nullptr;
    InfoTable const * operation = nullptr;
    bool read_free = false;
    size_t bindings = 0, unions = 0;
    std::vector<Node *> pins;

    virtual ~ScanProgress()
    {
      for(auto node: pins) gc_remove_root(node);
    }
    void pin(Node * node)
    {
      pins.push_back(node);
      try { gc_add_root(node); }
      catch(...) { pins.pop_back(); throw; }
    }
    // wdgc traces immutable constructor fields from the saved argument.
    // MPS also needs the individual addresses pinned for interior cursors.
    void interior(Node * node)
    {
      #ifdef SPRITE_GC_MPS
      pin(node);
      #endif
    }
  };

  // Both reasons may be present for one variable. Removing an ordinary
  // demand must not cancel a rigid wait recorded by another redex.
  struct Residuals
  {
    std::unordered_map<xid_type, unsigned char> conditions;
    bool empty() const { return conditions.empty(); }
    auto begin() const { return conditions.begin(); }
    auto end() const { return conditions.end(); }
    void insert(xid_type vid, unsigned char kinds = DEMAND)
      { conditions[vid] |= kinds; }
    void erase(xid_type vid, unsigned char kinds = DEMAND)
    {
      auto p = conditions.find(vid);
      if(p != conditions.end() && !(p->second &= ~kinds))
        conditions.erase(p);
    }
    void swap(Residuals & other) { conditions.swap(other.conditions); }
    void merge(Residuals const & other)
    {
      for(auto const & [vid, kinds]: other)
        insert(vid, kinds);
    }
  };

  // A configuration belongs to the queues that hold it (see queue.hpp): one
  // queue, except after the escape of a choice from a set function, which
  // puts every configuration that has not made the choice into both queues
  // of the split.  A queue clones a shared configuration before it
  // evaluates it, and the last queue to let go of a configuration destroys
  // it.  The collector counts the live configurations: for the
  // leak checks of the tests, and to run a collection when they pile up in
  // the queues of set functions consumed only in part (see gc/wdgc.cpp).
  struct Configuration
  {
    Configuration(Node * root=nullptr)
      : root_storage(root)
      , root(this->root_storage)
      , scan(this->root)
      , strict_constraints(new UnionFind())
      , bindings(new BindingMap())
    { gc_configuration_created(); }

    Configuration(Node * root, Configuration const & obj)
      : root_storage(root)
      , root(this->root_storage)
      , scan(this->root)
      , fingerprint(obj.fingerprint)
      , strict_constraints(obj.strict_constraints)
      , bindings(obj.bindings)
      , residuals(obj.residuals)
      , escape_all(obj.escape_all)
      , forced_rotate(obj.forced_rotate)
      , binding_reads(obj.binding_reads)
    { gc_configuration_created(); }

    ~Configuration() { gc_configuration_destroyed(); }

    // A configuration is cloned (clone), never copied.
    Configuration(Configuration const &) = delete;
    Configuration & operator=(Configuration const &) = delete;

    // Configurations come and go with every fork, so their blocks come from
    // a free list of the runtime instead of malloc (see configuration.cpp).
    static void * operator new(size_t);
    static void operator delete(void *, size_t);

    template<typename ... Args>
    static std::unique_ptr<Configuration> create(Args && ... args)
    {
      return std::unique_ptr<Configuration>(
          new Configuration(std::forward<Args>(args)...)
        );
    }

    std::unique_ptr<Configuration> clone(Node * root)
      { return Configuration::create(root, *this); }

    // The number of queues that hold this configuration.  See Queue.
    size_t            holders = 0;
    Node *            root_storage;
    Cursor            root;
    Scan              scan;
    Fingerprint       fingerprint;
    StrictConstraints strict_constraints;
    Bindings          bindings;
    Residuals         residuals;
    bool              escape_all = false;
    bool              forced_rotate = false;
    // Whether the failure this configuration met is in the record of its
    // capsule (RuntimeState::record_failure).  A failure is observed at the
    // position that met it first and again at every level above it on the
    // way to the root; the record is made once.  A clone starts with its
    // own flag.
    bool              failure_recorded = false;
    // Transparent binding reads since the last cycle check. Clones inherit
    // the count because even a decided choice replaces its configuration.
    // This only schedules a fresh walk; it retains no IDs or graph pointers.
    uint32_t          binding_reads = 0;
    // The number of rewrite steps taken for this configuration.  Steps of a
    // nested set-function evaluation count as well.  See
    // RuntimeState::count_step.
    size_t            steps = 0;
    // Time-mode turn, fixed at its first tick.  Nested steps count in
    // ``steps`` too.  A real queue rotation clears the minimum and deadline; GC and
    // stack recovery without rotation keep it.  Clones start a new turn.
    size_t            time_turn_start = 0;
    size_t            time_turn_minimum = 0;
    uint64_t          time_turn_deadline_ns = 0;
    // The values of ``steps`` and of RuntimeState::steps_total when this
    // configuration last reached the stack limit.  NOLIMIT means never.  See
    // RuntimeState::unwind.
    size_t            unwind_steps = NOLIMIT;
    size_t            unwind_total = NOLIMIT;
    ErrorKind error_kind = ErrorKind::evaluation;
    std::string error_filename;
    std::pair<Node *, std::string> error; // pair of (error_object, message)
    using Walks = std::unordered_map<Node *, std::unique_ptr<ScanProgress>>;
    std::unique_ptr<Walks> walks;

    template<class Walk>
    std::unique_ptr<Walk> resume(Node * owner, Node * argument)
    {
      if(walks)
      {
        auto entry = walks->extract(owner);
        if(entry)
        {
          auto & saved = *entry.mapped();
          // Between forks a new binding adds an entry, or a union
          // changes the class log. A free leaf may now need reduction.
          if(saved.argument == argument && saved.operation == owner->info
              && (!saved.read_free || (saved.bindings == bindings->size()
                  && saved.unions == strict_constraints->united.size())))
            return std::unique_ptr<Walk>(static_cast<Walk *>(entry.mapped().release()));
        }
      }
      return std::make_unique<Walk>();
    }

    template<class Walk>
    void pause(Node * owner, Node * argument, std::unique_ptr<Walk> & walk)
    {
      if(!walk->operation)
      {
        walk->operation = owner->info;
        walk->argument = argument;
        walk->pin(owner);
        if(argument != owner) walk->pin(argument);
      }
      if(walk->read_free)
      {
        walk->bindings = bindings->size();
        walk->unions = strict_constraints->united.size();
      }
      if(!walks) walks = std::make_unique<Walks>();
      (*walks)[owner] = std::move(walk);
    }
    #ifdef SPRITE_SCHEDULER_COUNTERS
    // The serial number of this configuration, unique in the process and
    // never zero.  The nodes a step allocates carry it (see graph/memory.hpp)
    // for the shared-work counter of state/counters.hpp.  The field is last,
    // so the layout generated code reads is that of a plain build.
    size_t            serial = next_configuration_serial();
    static size_t next_configuration_serial();
    #endif

    Cursor cursor() const { return this->scan.cursor(); }
    xid_type grp_id(xid_type id) const
      { return this->strict_constraints->root(id); }
    xid_type grp_id() const;
    bool has_binding(xid_type id) const { return this->bindings->count(id); }
    std::string str() const;
    void str(std::ostream &) const;

    void clear_error();
    std::pair<Node *, std::string> pop_error();
    void set_error(std::string const &, ErrorKind=ErrorKind::evaluation);
    void set_error(char const *, ErrorKind=ErrorKind::evaluation);
    void set_error(Node *, std::string const &, ErrorKind=ErrorKind::io, std::string const & filename={});
    void raise_error();

    // Records a free variable the configuration waits on, with its group,
    // and takes both back.  See RuntimeState::ready and hnf_or_free.
    void add_residual(xid_type vid, unsigned char kinds = DEMAND);
    void remove_residual(xid_type vid, unsigned char kinds = DEMAND);
  };

  inline xid_type obj_id(Node * node) { return NodeU{node}.choice->cid; }

  template<typename T>
  inline T & write(std::shared_ptr<T> & shared)
  {
    if(shared.use_count() != 1)
      shared = std::shared_ptr<T>(new T(*shared));
    assert(shared.use_count() == 1);
    return *shared;
  }

  std::ostream & operator<<(std::ostream &, BindingMap const &);
  inline xid_type Configuration::grp_id() const { return this->grp_id(obj_id(this->root)); }
}

