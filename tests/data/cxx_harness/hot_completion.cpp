// Compile the actual completion code with a one-slot activity allocator.
// Not a program of its own: tests/unit_issue379.py writes the file it
// includes (icurry-under-test.cpp) beside a copy of this one.
#include "curryrt/evaluation.hpp"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <new>
#ifndef _WIN32
#include <sys/wait.h>
#include <unistd.h>
#endif

#define CHECK(condition, message) \
  do { if(!(condition)) { std::fprintf(stderr, "%s\n", message); std::exit(1); } } while(0)

alignas(curryrt::ForkWork) static unsigned char slot[sizeof(curryrt::ForkWork)];
static bool occupied = false;
static curryrt::ForkWork * allocate_activity()
{
  CHECK(!occupied, "activity slot is still occupied");
  occupied = true;
  return new (slot) curryrt::ForkWork;
}
static void release_activity(curryrt::ForkWork * activity)
{
  CHECK(static_cast<void *>(activity) == slot, "unexpected activity address");
  activity->~ForkWork();
  occupied = false;
}

// Keep the implementation's defined data local to this executable. The
// header still imports the real DLL data on Windows, as its other readers do.
#include "curryrt/icurry.hpp"
#define g_icurry_posted test_icurry_posted
#include "icurry-under-test.cpp"
using namespace curryrt;

int main(int argc, char ** argv)
{
  CHECK(argc == 2, "scenario missing");
  InterpreterState state;
  icurry_set_hot_threshold(state, 1);
  InfoTable info(T_FUNC, 0, sizeof(FwdSzNode), NO_FLAGS, "Completion.test", "", nullptr, nullptr);
  auto bytecode = std::make_unique<Bytecode>();
  bytecode->code = {OP_EXEMPT};
  icurry_attach(state.modules, &info, std::move(bytecode));
  auto admit = [&]() {
    icurry_bytecode(&info)->calls = 0;
    Node * goal = Node::create(&info);
    RuntimeState rts(state, goal);
    Configuration config(goal);
    icurry_step(&rts, &config);
    CHECK(occupied, "admission did not use controlled allocation");
  };
  admit();
  auto first = icurry_hot_snapshot(state);
  CHECK(first.size() == 1, "initial snapshot is empty");
  CHECK(icurry_hot_pending(first, true), "initial activity is not pending");
  auto address = g_hot->at(0).activity.get();
  if(std::strcmp(argv[1], "fork") == 0)
  {
#ifndef _WIN32
    // Native fork deliberately bypasses the public guarded binding. No
    // worker thread exists; the inherited snapshot is read directly.
    pid_t pid = fork();
    CHECK(pid >= 0, "fork failed");
    if(pid == 0)
    {
      icurry_after_fork();
      if(first[0].second->second->load() || icurry_hot_pending(first, true))
      {
        std::fprintf(stderr, "child inherited a valid completion\n");
        _exit(1);
      }
      _exit(0);
    }
    int status;
    CHECK(waitpid(pid, &status, 0) == pid, "waitpid failed");
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0, "fork child failed");
    CHECK(first[0].second->second->load(), "parent completion invalidated");
    CHECK(icurry_hot_pending(first, true), "parent lost pending activity");
#else
    CHECK(false, "fork scenario is POSIX-only");
#endif
  }
  else
  {
    auto work = icurry_take_hot();
    CHECK(icurry_hot_pending(first, false), "taken activity is not pending");
    work.clear(); // Last admission owner drops A; its real deleter completes it.
    CHECK(!occupied, "drop did not release controlled allocation");
    CHECK(!icurry_hot_pending(first, true), "dropped activity remains pending");
    // Retain A's completed table entry, exactly the entry insert_or_assign
    // must replace. The snapshot above owns A's record independently.
    admit();
    CHECK(g_hot->at(0).activity.get() == address, "activity address was not reused");
    auto second = icurry_hot_snapshot(state);
    CHECK(!icurry_hot_pending(first, true), "old snapshot became pending again");
    CHECK(icurry_hot_pending(second, true), "new activity is not pending");
    CHECK(first[0].second != second[0].second, "completion record was reused");
    auto next = icurry_take_hot();
    CHECK(icurry_hot_pending(second, false), "taken replacement is not pending");
    CHECK(!icurry_hot_pending(first, true), "taking replacement changed old snapshot");
    icurry_finish_hot(next);
    CHECK(!icurry_hot_pending(first, true), "old snapshot changed at completion");
    CHECK(!icurry_hot_pending(second, true), "new activity did not complete");
  }
  icurry_finish_hot(icurry_take_hot());
  std::puts("ok");
}
