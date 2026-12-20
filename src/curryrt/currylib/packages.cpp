#include "curryrt/curryrt.hpp"
#include "curryrt/currylib/prelude.hpp"
#include "curryrt/currylib/setfunctions.hpp"
#include "curryrt/module.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/graph/copy.hpp"
#include "curryrt/graph/equality.hpp"
#include "curryrt/checker.hpp"
#include "curryrt/graph/walk.hpp"
#include "curryrt/inspect.hpp"
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <thread>
#include <cmath>
#include <locale>
#include <sstream>
#include <unordered_set>
#include "curryrt/bigint.hpp"

using namespace curryrt;
namespace fs = std::filesystem;
namespace
{
  // Keep package constructor lookups together for the per-interpreter registry.
  InfoTable const * package_constructor(RuntimeState * rts, std::string const & module, std::string const & name)
  {
    if(!Module::find(rts->istate.modules, module))
      throw std::runtime_error("Package primitive: module " + module + " is not loaded");
    // An empty name validates a prefix without selecting a constructor.
    if(name.empty()) return nullptr;
    auto info = Module::find_symbol(rts->istate.modules, module, name);
    return info && info->tag >= T_CTOR && !is_partial(*info) ? info : nullptr;
  }

  tag_type global_value_step(RuntimeState *, Configuration *);
  InfoTable const global_value(T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
      "globalValue", "p", global_value_step, nullptr);

  tag_type global_value_step(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    // This step runs only in global_step's closed initialization capsule,
    // after ground normalization. Unlike $## (#273, reading A), a global
    // must also validate what its function values capture (#266). Retain
    // the former structural check without evaluating stored calls: their
    // operands are visible here, but results not yet computed are not.
    GcClamp clamp;
    std::unordered_set<Node *> seen;
    std::vector<Node *> pending{root[0].target};
    bool ground = true;
    bool depends_on_config = false;
    while(!pending.empty())
    {
      Node * node = pending.back();
      pending.pop_back();
      for(auto visitor = walk(node); visitor; ++visitor)
      {
        Cursor cur = visitor.cursor();
        if(cur.kind != 'p' || !seen.insert(cur).second)
          continue;
        if(inspect::isa_freevar(cur))
        {
          rts->check_closed_variable(obj_id(cur));
          xid_type const gid = C->grp_id(obj_id(cur));
          if(Node * binding = rts->get_binding(C, gid))
          {
            depends_on_config = true;
            pending.push_back(binding);
          }
          else if(rts->is_narrowed(C, gid))
          {
            depends_on_config = true;
            pending.push_back(rts->get_generator(C, gid));
          }
          else
          {
            C->add_residual(obj_id(cur), BOUND);
            ground = false;
          }
        }
        else if(cur->info->tag == T_CHOICE)
        {
          ChoiceNode * choice = NodeU{cur}.choice;
          ChoiceState const side = rts->read_fp(C, choice->cid);
          if(side == LEFT || side == RIGHT)
          {
            depends_on_config = true;
            pending.push_back(side == LEFT ? choice->lhs : choice->rhs);
          }
          else
            visitor.extend();
        }
        else
          visitor.extend();
      }
    }
    if(!ground)
      return E_RESIDUAL;
    if(depends_on_config)
    {
      *C->root = C->scan.copy_spine(C->root, root[0].rvalue());
      return E_RESTART;
    }
    root->forward_to(root[0]);
    return T_FWD;
  }

  tag_type global_step(RuntimeState *, Configuration *);
  InfoTable const global_init(T_FUNC, 2, sizeof(Node2), F_STATIC_OBJECT,
      "initializeGlobal", "pp", global_step, nullptr);

  tag_type global_step(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    std::string op = root->info->name;
    try
    {
      auto & store = rts->istate.globals;
      auto ctor = package_constructor(rts, "Data.Global", "GlobalT");
      if(!ctor)
        throw std::runtime_error("Illegal global entity occurred (maybe overloaded?)");
      if(op == "prim_globalT" || op == "initializeGlobal")
      {
        auto key = extract_string(root[0].target);
        auto error = "Data.Global: the initial value of global " + key
            + " depends on its caller";
        if(op == "prim_globalT")
        {
          // Enter directly, without evalS's absorption of caller state.
          // The ordinary stream machinery still handles rotation and GC.
          GcClamp clamp;
          Node * goal = Node::create(&applygnf_Info,
              Node::create_partial(&global_value), root[1]);
          Set * set = new Set();
          set->closed_error = error;
          // Free variables already in the argument graph belong to the
          // caller. Record them as escapes, without evaluating any thunk:
          // variables created while evaluating that thunk belong to the
          // capsule. Choices use SF.1 and decision ownership instead.
          auto nodes = visit_unique(root[1].target);
          while(Node * node = nodes.next())
          {
            // Only Python's private marker denotes a caller variable.
            // Ordinary Curry calls, including unknown, run in the capsule.
            if(node->info == &PythonFree_Info)
            {
              Node * variable = rts->freshvar();
              node->forward_to(variable);
              node = variable;
            }
            if(node->info->tag == T_FREE)
              set->escape_set.insert(NodeU{node}.free->vid);
          }
          Queue * queue = new Queue(set, goal);
          if(rts->checker)
            rts->checker->capsule_entry(set, goal);
          Node * capsule = Node::create(&SetEval_Info, set, queue);
          gc_register_seteval(capsule);
          Node * values = Node::create(&Values_Info,
              Node::create(&allValues_Info, capsule));
          root->forward_to(Node::create(&global_init, root[0], values));
          return T_FWD;
        }
        Variable values = root[1];
        auto tag = rts->hnf(C, &values);
        if(tag < T_CTOR) return tag;
        Variable stream = values[0];
        tag = rts->hnf(C, &stream);
        if(tag < T_CTOR) return tag;
        if(stream.target->info == &Nil_Info) return root->make_failure();
        Variable tail = stream[1];
        tag = rts->hnf(C, &tail);
        if(tag < T_CTOR) return tag;
        if(tail.target->info != &Nil_Info)
          throw std::runtime_error("Data.Global: global " + key
              + " has more than one initial value");
        // Compare closed normal forms, including partial-application heads
        // and unevaluated captures under one node bijection. Equal heads,
        // labels and sharing preserve later call-time choices; identifying
        // a shared capture with two independent ones would not. This is
        // conservative graph equality, not function extensionality.
        GcClamp clamp;
        Node * value = stream[0].rvalue();
        auto found = store.find(key);
        // Retain the definition independently of mutable contents: a later
        // write must not invalidate an ordinary top-level global declaration.
        if(found == store.end())
        {
          Node * initial = copy_graph(value, SKIPFWD).arg.node;
          store.emplace(key, InterpreterState::Global{initial, initial});
        }
        else if(!graph_equal(value, found->second.initial))
          throw EvaluationError(error);
        root->forward_to(Node::create(ctor, root[0]));
      }
      else
      {
        Variable handle = root[0];
        auto tag = rts->hnf(C, &handle);
        if(tag < T_CTOR) return tag;
        if(!ctor || handle.target->info != ctor)
          throw std::runtime_error("Illegal global entity occurred (maybe overloaded?)");
        auto key = extract_string(handle.target->successor_node(0));
        auto found = store.find(key);
        if(found == store.end())
          throw std::runtime_error("Internal error in Data.Global: global value "
              + key + " not initialized!");
        // The Curry write wrapper has already forced ground normal form.
        // Copy on both boundaries, as Prolog assert and clause lookup do.
        GcClamp clamp;
        if(op == "prim_readGlobalT")
          root->forward_to(io(copy_graph(found->second.value, SKIPFWD).arg.node));
        else
        {
          found->second.value = copy_graph(root[1].target, SKIPFWD).arg.node;
          root->forward_to(io(unit()));
        }
      }
      return T_FWD;
    }
    catch(EvaluationError const &) { throw; }
    catch(ForkError const &) { throw; }
    catch(ReentrancyError const &) { throw; }
    catch(StepLimitReached const &) { throw; }
    catch(std::exception const & error)
    {
      C->set_error(nullptr, error.what(), ErrorKind::evaluation);
      return E_ERROR;
    }
  }

  tag_type step(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    std::string op = root->info->name;
    auto path = [&](int i) { return fs::u8path(extract_string(root[i].target)); };
    Node * result = unit();
    try
    {
      if(op == "getClockTime")
      {
        auto ctor = package_constructor(rts, "Data.Time", "CTime");
        if(!ctor) throw std::runtime_error("Data.Time.CTime is not loaded");
        auto now = std::chrono::system_clock::now().time_since_epoch();
        auto seconds = std::chrono::duration_cast<std::chrono::seconds>(now).count();
        result = Node::create(ctor, int_(seconds));
      }
      else if(op == "prim_system")
      {
        int status = std::system(extract_string(root[0].target).c_str());
        if(status == -1) throw std::system_error(errno, std::generic_category());
#if !defined(_WIN32)
        // The C library encodes normal exit status in the high byte.
        status = (status & 127) ? 128 + (status & 127) : (status >> 8) & 255;
#endif
        result = int_(status);
      }
      else if(op == "prim_sleep")
      {
        auto seconds = NodeU{root[0].target}.int_->value;
        if(seconds > 0) std::this_thread::sleep_for(std::chrono::seconds(seconds));
      }
      else if(op == "prim_doesFileExist" || op == "prim_doesDirectoryExist")
      {
        std::error_code error;
        auto status = fs::status(path(0), error);
        bool exists = op == "prim_doesFileExist" ? fs::is_regular_file(status) : fs::is_directory(status);
        result = exists ? true_() : false_();
      }
      else if(op == "prim_fileSize") result = int_(fs::file_size(path(0)));
      else if(op == "prim_getModificationTime")
      {
        // C++17 file_clock has an implementation-defined epoch. Translate
        // via simultaneous clock readings to POSIX seconds, as CTime uses.
        auto stamp = fs::last_write_time(path(0));
        auto now = decltype(stamp)::clock::now();
        auto system = std::chrono::system_clock::now() + (stamp - now);
        auto seconds = std::chrono::duration_cast<std::chrono::seconds>(system.time_since_epoch()).count();
        auto ctor = package_constructor(rts, "Data.Time", "CTime");
        if(!ctor) throw std::runtime_error("Data.Time.CTime is not loaded");
        result = Node::create(ctor, int_(seconds));
      }
      else if(op == "getCurrentDirectory") result = build_curry_string(fs::current_path().u8string().c_str());
      else if(op == "prim_setCurrentDirectory") fs::current_path(path(0));
      else if(op == "prim_getDirectoryContents")
      {
        std::vector<std::string> entries{".", ".."};
        for(auto const & entry: fs::directory_iterator(path(0)))
          entries.push_back(entry.path().filename().u8string());
        result = nil();
        for(auto i=entries.rbegin(); i!=entries.rend(); ++i)
          result = cons(build_curry_string(i->c_str()), result);
      }
      else if(op == "prim_createDirectory")
      {
        if(!fs::create_directory(path(0)))
          throw std::system_error(std::make_error_code(std::errc::file_exists));
      }
      else if(op == "prim_removeDirectory" || op == "prim_removeFile")
      {
        bool directory = fs::is_directory(fs::symlink_status(path(0)));
        if(directory != (op == "prim_removeDirectory"))
          throw std::system_error(std::make_error_code(directory ?
              std::errc::is_a_directory : std::errc::not_a_directory));
        if(!fs::remove(path(0))) throw std::system_error(std::make_error_code(std::errc::no_such_file_or_directory));
      }
      else if(op == "prim_renameFile" || op == "prim_renameDirectory")
      {
        bool directory = fs::is_directory(fs::symlink_status(path(0)));
        if(directory != (op == "prim_renameDirectory"))
          throw std::system_error(std::make_error_code(directory ?
              std::errc::is_a_directory : std::errc::not_a_directory));
        fs::rename(path(0), path(1));
      }
      root->forward_to(io(result));
      return T_FWD;
    }
    catch(std::exception const & exc)
    {
      C->set_error(Node::create(ioerror_info(rts, IO_ERROR), build_curry_string(exc.what())),
          std::string("i/o error: ") + exc.what(), ErrorKind::io);
      return E_ERROR;
    }
  }
  Node * data_node(Node * node)
  {
    while(node && (node->info->tag == T_FWD || node->info->tag == T_SETGRD))
      node = node->info->tag == T_FWD ? NodeU{node}.fwd->target : NodeU{node}.setgrd->value;
    if(!node) throw std::runtime_error("ReadShowTerm: null term");
    return node;
  }

  tag_type utc_step(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    try
    {
      auto clock = data_node(root[0].target);
      if(clock->info != package_constructor(rts, "Data.Time", "CTime"))
        throw std::runtime_error("Data.Time: expected CTime");
      auto seconds = std::stoll(integer_string(data_node(clock->successor_node(0))));
      auto days = seconds / 86400;
      auto daytime = seconds % 86400;
      if(daytime < 0) { daytime += 86400; --days; }
      // Gregorian calendar with March first, in complete 400-year eras.
      auto shifted = days + 719468;
      auto era = (shifted >= 0 ? shifted : shifted - 146096) / 146097;
      auto day_of_era = shifted - era * 146097;
      auto year_of_era = (day_of_era - day_of_era / 1460 +
          day_of_era / 36524 - day_of_era / 146096) / 365;
      auto year = year_of_era + era * 400;
      auto day_of_year = day_of_era - (365 * year_of_era +
          year_of_era / 4 - year_of_era / 100);
      auto march_month = (5 * day_of_year + 2) / 153;
      auto day = day_of_year - (153 * march_month + 2) / 5 + 1;
      auto month = march_month + (march_month < 10 ? 3 : -9);
      year += month <= 2;
      auto ctor = package_constructor(rts, "Data.Time", "CalendarTime");
      if(!ctor) throw std::runtime_error("Data.Time.CalendarTime is not loaded");
      root->forward_to(Node::create(ctor, int_(year), int_(month), int_(day),
          int_(daytime / 3600), int_((daytime / 60) % 60), int_(daytime % 60), int_(0)));
      return T_FWD;
    }
    catch(std::exception const & error)
    {
      C->set_error(nullptr, error.what(), ErrorKind::evaluation);
      return E_ERROR;
    }
  }

  Node * calendar_seconds(Node * const * fields)
  {
    // Invert utc_step's March-first Gregorian eras. Use Curry integers so
    // intermediate products and calendar fields cannot overflow a machine Int.
    auto month = integer_binary('-', fields[1], int_(3));
    auto year = integer_binary('+', fields[0], integer_binary('d', month, int_(12)));
    auto era = integer_binary('d', year, int_(400));
    auto yoe = std::stoi(integer_string(integer_binary('m', year, int_(400))));
    auto moy = std::stoi(integer_string(integer_binary('m', month, int_(12))));
    auto days = integer_binary('+', integer_binary('*', era, int_(146097)),
        int_(365 * yoe + yoe / 4 - yoe / 100 + (153 * moy + 2) / 5 - 719469));
    days = integer_binary('+', days, fields[2]);
    auto hours = integer_binary('+', integer_binary('*', days, int_(24)), fields[3]);
    auto minutes = integer_binary('+', integer_binary('*', hours, int_(60)), fields[4]);
    auto seconds = integer_binary('+', integer_binary('*', minutes, int_(60)), fields[5]);
    return integer_binary('-', seconds, fields[6]);
  }

  tag_type clock_step(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    try
    {
      auto calendar = data_node(root[0].target);
      if(calendar->info != package_constructor(rts, "Data.Time", "CalendarTime"))
        throw std::runtime_error("Data.Time: expected CalendarTime");
      auto ctor = package_constructor(rts, "Data.Time", "CTime");
      if(!ctor) throw std::runtime_error("Data.Time.CTime is not loaded");
      GcClamp clamp;
      Node * fields[7];
      for(size_t i = 0; i < 7; ++i)
        fields[i] = data_node(calendar->successor_node(i));
      root->forward_to(Node::create(ctor, calendar_seconds(fields)));
      return T_FWD;
    }
    catch(std::exception const & error)
    {
      C->set_error(nullptr, error.what(), ErrorKind::evaluation);
      return E_ERROR;
    }
  }

  tag_type calendar_step(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    try
    {
      auto clock = data_node(root[0].target);
      if(clock->info != package_constructor(rts, "Data.Time", "CTime"))
        throw std::runtime_error("Data.Time: expected CTime");
      auto seconds_node = data_node(clock->successor_node(0));
      auto seconds = std::stoll(integer_string(seconds_node));
      auto stamp = static_cast<std::time_t>(seconds);
      if(static_cast<long long>(stamp) != seconds)
        throw std::runtime_error("Data.Time.toCalendarTime: clock time is out of range");
      // Refresh TZ for each call and keep the result out of libc's shared
      // storage, which native callers can use outside Sprite's heap gate.
      std::tm value{};
#if defined(_WIN32)
      _tzset();
      if(localtime_s(&value, &stamp) != 0)
#else
      tzset();
      if(!localtime_r(&stamp, &value))
#endif
        throw std::runtime_error("Data.Time.toCalendarTime: clock time is out of range");
      auto ctor = package_constructor(rts, "Data.Time", "CalendarTime");
      if(!ctor) throw std::runtime_error("Data.Time.CalendarTime is not loaded");
      GcClamp clamp;
      Node * fields[] = {int_(static_cast<long long>(value.tm_year) + 1900),
          int_(value.tm_mon + 1), int_(value.tm_mday), int_(value.tm_hour),
          int_(value.tm_min), int_(value.tm_sec), int_(0)};
      // Interpret the local fields as UTC and subtract the original instant.
      // This preserves sub-hour offsets without nonstandard tm extensions.
      fields[6] = integer_binary('-', calendar_seconds(fields), seconds_node);
      root->forward_to(io(Node::create(ctor, fields[0], fields[1], fields[2],
          fields[3], fields[4], fields[5], fields[6])));
      return T_FWD;
    }
    catch(std::exception const & error)
    {
      C->set_error(Node::create(ioerror_info(rts, IO_ERROR), build_curry_string(error.what())),
          std::string("i/o error: ") + error.what(), ErrorKind::io);
      return E_ERROR;
    }
  }

  struct TermPrinter
  {
    std::unordered_set<Node *> path;
    std::string print(Node * raw)
    {
      // Reverse-order actions append to one buffer and keep ancestry for cycles.
      struct Work { Node * node; std::string text; bool leave = false; };
      std::vector<Work> work{{raw, ""}};
      std::string output;
      while(!work.empty())
      {
        auto item = std::move(work.back()); work.pop_back();
        if(item.leave) { path.erase(item.node); continue; }
        if(!item.node) { output += item.text; continue; }
        auto node = data_node(item.node);
        auto info = node->info;
        if(!path.insert(node).second)
          throw std::runtime_error("ReadShowTerm.showTerm: cyclic term");
        work.push_back({node, "", true});
        if(info->tag == T_FREE)
          throw std::runtime_error("ReadShowTerm.showTerm: free variable");
        if(is_partial(*info))
          throw std::runtime_error("ReadShowTerm.showTerm: partial application");
        if(info->tag < T_CTOR)
          throw std::runtime_error("ReadShowTerm.showTerm: argument is not in normal form");
        if(is_int(*info) || is_float(*info) || is_char(*info))
        {
          if(is_float(*info) && !std::isfinite(NodeU{node}.float_->value))
            throw std::runtime_error("ReadShowTerm.showTerm: non-finite Float");
          auto text = node->str();
          // Prolog's N>=0 includes negative zero.
          if(is_float(*info) && NodeU{node}.float_->value == 0 && text == "(-0.0)")
            text = "-0.0";
          output += text; continue;
        }
        if(info->type == &Unit_Type) { output += "()"; continue; }
        if(info->type == &List_Type)
        {
          std::vector<Node *> elements;
          std::unordered_set<Node *> spine;
          auto tail = node;
          bool string = true;
          while(tail->info->type == &List_Type && tail->info->tag == T_CONS)
          {
            if(!spine.insert(tail).second)
              throw std::runtime_error("ReadShowTerm.showTerm: cyclic list");
            auto head = data_node(NodeU{tail}.cons->head);
            string = string && is_char(*head->info);
            elements.push_back(head);
            tail = data_node(NodeU{tail}.cons->tail);
          }
          if(tail->info->type != &List_Type || tail->info->tag != T_NIL)
            throw std::runtime_error("ReadShowTerm.showTerm: incomplete list");
          if(elements.empty()) { output += "[]"; continue; }
          if(string)
          {
            output += '"';
            for(auto element: elements)
            {
              auto c = NodeU{element}.char_->value;
              if(c >= 7 && c <= 13) { output += '\\'; output += "abtnvfr"[c-7]; }
              else if(c == 34 || c == 92) { output += '\\'; output += char(c); }
              else if(c < 32 || c > 126)
              {
                output += '\\';
                if(c < 10) output += '0';
                output += std::to_string(c);
              }
              else output += char(c);
            }
            output += '"'; continue;
          }
          output += '[';
          work.push_back({nullptr, "]"});
          for(size_t i = elements.size(); i-- > 0;)
          {
            work.push_back({elements[i], ""});
            if(i) work.push_back({nullptr, ","});
          }
          continue;
        }
        std::string name = info->name;
        // Tables normally store unqualified names.
        auto dot = name.rfind('.');
        if(dot != std::string::npos && !name.empty() &&
            ((name[0] >= 'A' && name[0] <= 'Z') || (name[0] >= 'a' && name[0] <= 'z')))
          name.erase(0, dot + 1);
        bool tuple = name.size() >= 3 && name.front() == '(' && name[1] == ',';
        // PAKCS tests the qualified atom for isId before dropping its module.
        // Thus even an unqualified operator name is printed without brackets.
        output += tuple ? "(" : (info->arity ? "(" + name : name);
        if(info->arity) work.push_back({nullptr, ")"});
        for(index_type i = info->arity; i-- > 0;)
        {
          if(info->format[i] != 'p')
            throw std::runtime_error("ReadShowTerm.showTerm: opaque constructor " + name);
          work.push_back({node->successor_node(i), ""});
          if(!tuple || i) work.push_back({nullptr, tuple ? "," : " "});
        }
      }
      return output;
    }
  };

  struct TermParseFailure {};

  struct TermReader
  {
    RuntimeState * rts;
    std::vector<std::string> prefixes;
    std::vector<unsigned> input;
    std::vector<Node *> tails;
    size_t pos = 0;
    explicit TermReader(RuntimeState * rts, Node * modules, Node * string) : rts(rts)
    {
      for(auto list = data_node(modules); list->info->tag == T_CONS;
          list = data_node(NodeU{list}.cons->tail))
      {
        auto prefix = extract_string(NodeU{list}.cons->head);
        package_constructor(rts, prefix, "");
        prefixes.push_back(prefix);
      }
      auto list = data_node(string);
      while(list->info->tag == T_CONS)
      {
        tails.push_back(list);
        input.push_back(NodeU{data_node(NodeU{list}.cons->head)}.char_->value);
        list = data_node(NodeU{list}.cons->tail);
      }
      tails.push_back(list);
    }
    unsigned peek() const { return pos < input.size() ? input[pos] : 0; }
    bool take(unsigned c)
    {
      if(pos < input.size() && input[pos] == c) { ++pos; return true; }
      return false;
    }
    void need(unsigned c) { if(!take(c)) throw TermParseFailure{}; }
    static bool white(unsigned c) { return c == 32 || c == 10 || c == 13 || c == 12 || c == 9; }
    static bool letter(unsigned c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'); }
    static bool digit(unsigned c) { return c >= '0' && c <= '9'; }
    static bool idchar(unsigned c) { return letter(c) || digit(c) || c == '_' || c == '\'' || c == '.'; }
    static bool opchar(unsigned c) { return c && std::string(":!#$%&*+./<=>?@\\^|-~").find(char(c)) != std::string::npos && c < 128; }
    void space()
    {
      for(;;)
      {
        while(white(peek())) ++pos;
        if(peek() != '{' || pos + 1 == input.size() || input[pos+1] != '-') return;
        pos += 2;
        while(pos + 1 < input.size() && !(input[pos] == '-' && input[pos+1] == '}')) ++pos;
        if(pos + 1 >= input.size()) throw TermParseFailure{};
        pos += 2;
      }
    }
    unsigned character()
    {
      if(pos == input.size()) throw TermParseFailure{};
      auto c = input[pos++];
      if(c != '\\') return c;
      if(pos == input.size()) throw TermParseFailure{};
      c = input[pos++];
      if(digit(c))
      {
        unsigned value = c - '0';
        while(digit(peek()))
        {
          if(value > 0x10ffff) throw TermParseFailure{};
          value = value * 10 + input[pos++] - '0';
        }
        if(value > 0x10ffff) throw TermParseFailure{};
        return value;
      }
      std::string codes = "abtnvfr\\\"'";
      std::string values = "\a\b\t\n\v\f\r\\\"'";
      auto i = codes.find(char(c));
      if(c < 128 && i != std::string::npos) return values[i];
      // Named ASCII escapes accepted by PAKCS's readChar/readString.
      static char const * names[] = {"NUL","SOH","STX","ETX","EOT","ENQ","ACK","BEL",
        "BS","HT","LF","VT","FF","CR","SO","SI","DLE","DC1","DC2","DC3","DC4",
        "NAK","SYN","ETB","CAN","EM","SUB","ESC","FS","GS","RS","US","SP"};
      --pos;
      for(unsigned n = 0; n <= 33; ++n)
      {
        std::string name = n == 33 ? "DEL" : names[n];
        if(pos + name.size() <= input.size() && std::equal(name.begin(), name.end(), input.begin()+pos))
        { pos += name.size(); return n == 33 ? 127 : n; }
      }
      throw TermParseFailure{};
    }
    Node * construct(std::string const & name, std::vector<Arg> const & args)
    {
      InfoTable const * ctor = nullptr;
      for(auto const & prefix: prefixes)
        if((ctor = package_constructor(rts, prefix, name))) break;
      if(!ctor)
      {
        std::string modules;
        for(auto const & prefix: prefixes) { if(!modules.empty()) modules += ", "; modules += prefix; }
        throw std::runtime_error("ReadShowTerm: unknown constructor " + name + " in modules [" + modules + "]");
      }
      if(ctor->arity != args.size()) throw TermParseFailure{};
      for(index_type i = 0; i < ctor->arity; ++i)
        if(ctor->format[i] != 'p')
          throw std::runtime_error("ReadShowTerm: opaque constructor " + name);
      return Node::create(ctor, args.data());
    }
    bool endargs() const
    {
      return pos == input.size() || peek() == ')' || peek() == ',' || peek() == ':' || peek() == ']';
    }
    Node * term(bool application = true)
    {
      // Frames resume the grammar after a child, without native recursion.
      enum Kind { List, Paren, Tuple, Cons, App, Operator };
      struct Frame { Kind kind; std::string name; std::vector<Arg> args; };
      std::vector<Frame> frames;
      Node * value = nullptr;
      for(;;)
      {
        if(value)
        {
          if(frames.empty()) return value;
          auto & frame = frames.back();
          frame.args.push_back(value);
          value = nullptr;
          space();
          if(frame.kind == Paren)
          {
            if(take(',')) { frame.kind = Tuple; application = true; continue; }
            if(take(':')) { frame.kind = Cons; application = true; continue; }
            need(')'); value = frame.args.front().node;
          }
          else if(frame.kind == List || frame.kind == Tuple)
          {
            if(take(',')) { application = true; continue; }
            need(frame.kind == List ? ']' : ')');
            if(frame.kind == List)
            {
              value = nil();
              for(auto i = frame.args.rbegin(); i != frame.args.rend(); ++i)
                value = cons(i->node, value);
            }
            else
            {
              auto ctor = package_constructor(rts, "Prelude", "(" + std::string(frame.args.size()-1, ',') + ")");
              if(!ctor) throw std::runtime_error("ReadShowTerm: tuple constructor is not loaded");
              value = Node::create(ctor, frame.args.data());
            }
          }
          else if(frame.kind == Cons)
          {
            if(take(':')) { application = true; continue; }
            need(')'); value = frame.args.back().node;
            for(size_t i = frame.args.size()-1; i-- > 0;) value = cons(frame.args[i].node, value);
          }
          else
          {
            if(!endargs()) { application = false; continue; }
            if(frame.kind == Operator) need(')');
            value = construct(frame.name, frame.args);
          }
          frames.pop_back();
          continue;
        }
        space();
        if(pos == input.size()) throw TermParseFailure{};
        if(take('['))
        {
          if(take(']')) { value = nil(); continue; }
          frames.push_back({List, "", {}}); application = true; continue;
        }
        if(take('\'')) { auto c = character(); need('\''); value = char_(c); continue; }
        if(take('"'))
        {
          std::vector<unsigned> chars;
          while(peek() != '"') chars.push_back(character());
          need('"'); value = nil();
          for(auto i = chars.rbegin(); i != chars.rend(); ++i) value = cons(char_(*i), value);
          continue;
        }
        if(take('('))
        {
          if(take(')')) { value = unit(); continue; }
          size_t saved = pos;
          if(take('(') && opchar(peek()))
          {
            std::string name;
            while(opchar(peek())) name += char(input[pos++]);
            if(take(')'))
            {
              space();
              if(endargs()) { need(')'); value = construct(name, {}); continue; }
              frames.push_back({Operator, name, {}}); application = false; continue;
            }
          }
          pos = saved;
          frames.push_back({Paren, "", {}}); application = true; continue;
        }
        if(digit(peek()) || (peek() == '-' && pos+1 < input.size() && digit(input[pos+1])))
        {
          std::string text;
          if(take('-')) text += '-';
          while(digit(peek())) text += char(input[pos++]);
          bool floating = false;
          if(peek() == '.' && pos+1 < input.size() && digit(input[pos+1]))
          {
            floating = true; text += char(input[pos++]);
            while(digit(peek())) text += char(input[pos++]);
            if(peek() == 'e' || peek() == 'E')
            {
              text += char(input[pos++]);
              if(peek() == '+' || peek() == '-') text += char(input[pos++]);
              if(!digit(peek())) throw TermParseFailure{};
              while(digit(peek())) text += char(input[pos++]);
            }
          }
          // numberconst skips ASCII blanks, but leaves other whitespace in the tail.
          while(take(' ')) {}
          if(!floating) { value = integer(text.c_str()); continue; }
          std::istringstream stream(text); stream.imbue(std::locale::classic());
          double number; stream >> number;
          if(stream.fail() || !std::isfinite(number)) throw TermParseFailure{};
          value = float_(number); continue;
        }
        bool alpha = letter(peek());
        if(!alpha && !opchar(peek())) throw TermParseFailure{};
        std::string name;
        if(alpha) { while(idchar(peek())) name += char(input[pos++]); }
        else { while(opchar(peek())) name += char(input[pos++]); }
        space();
        if(application && !endargs())
        { frames.push_back({App, name, {}}); application = false; continue; }
        value = construct(name, {});
      }
    }
  };

  tag_type readshow_step(RuntimeState * rts, Configuration * C)
  {
    Cursor root = C->cursor();
    // Local vectors and the printer's cycle set contain heap pointers.
    GcClamp clamp;
    try
    {
      Node * result;
      if(std::string(root->info->name) == "prim_showTerm")
      {
        auto text = TermPrinter{}.print(root[0].target);
        result = build_curry_string(text.c_str());
      }
      else
      {
        TermReader reader(rts, root[0].target, root[1].target);
        try
        {
          auto value = reader.term();
          result = cons(pair(value, reader.tails[reader.pos]), nil());
        }
        catch(TermParseFailure const &) { result = nil(); }
      }
      root->forward_to(result);
      return T_FWD;
    }
    catch(std::exception const & error)
    {
      C->set_error(nullptr, error.what(), ErrorKind::evaluation);
      return E_ERROR;
    }
  }

  void primitive(char const * module, char const * name, int arity)
  {
    auto format = new char[arity + 1];
    std::fill_n(format, arity, 'p'); format[arity] = 0;
    auto info = new InfoTable(T_FUNC, arity, sizeof(void *) * std::max(arity + 1, 2),
        F_STATIC_OBJECT | F_MONADIC, name, format, step, nullptr);
    Module::register_primitive(std::string(module) + "." + name, info);
  }
  int register_packages()
  {
    for(auto name: {"prim_doesFileExist", "prim_doesDirectoryExist", "prim_fileSize",
        "prim_getModificationTime", "prim_setCurrentDirectory", "prim_getDirectoryContents",
        "prim_createDirectory", "prim_removeDirectory", "prim_removeFile"})
      primitive("System.Directory", name, 1);
    primitive("System.Directory", "getCurrentDirectory", 0);
    primitive("System.Directory", "prim_renameDirectory", 2);
    primitive("System.Directory", "prim_renameFile", 2);
    primitive("System.Process", "prim_system", 1);
    primitive("System.Process", "prim_sleep", 1);
    primitive("Data.Time", "getClockTime", 0);
    static InfoTable const utc(T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
        "prim_toUTCTime", "p", utc_step, nullptr);
    Module::register_primitive("Data.Time.prim_toUTCTime", &utc);
    static InfoTable const calendar(T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT | F_MONADIC,
        "prim_toCalendarTime", "p", calendar_step, nullptr);
    Module::register_primitive("Data.Time.prim_toCalendarTime", &calendar);
    static InfoTable const clock(T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
        "prim_toClockTime", "p", clock_step, nullptr);
    Module::register_primitive("Data.Time.prim_toClockTime", &clock);
    static InfoTable const show(T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT,
        "prim_showTerm", "p", readshow_step, nullptr);
    static InfoTable const reads(T_FUNC, 2, sizeof(Node2), F_STATIC_OBJECT,
        "prim_readsUnqualifiedTerm", "pp", readshow_step, nullptr);
    Module::register_primitive("ReadShowTerm.prim_showTerm", &show);
    Module::register_primitive("ReadShowTerm.prim_readsUnqualifiedTerm", &reads);
    static InfoTable const global(T_FUNC, 2, sizeof(Node2), F_STATIC_OBJECT,
        "prim_globalT", "pp", global_step, nullptr);
    static InfoTable const read_global(T_FUNC, 1, sizeof(Node1), F_STATIC_OBJECT | F_MONADIC,
        "prim_readGlobalT", "p", global_step, nullptr);
    static InfoTable const write_global(T_FUNC, 2, sizeof(Node2), F_STATIC_OBJECT | F_MONADIC,
        "prim_writeGlobalT", "pp", global_step, nullptr);
    Module::register_primitive("Data.Global.prim_globalT", &global);
    Module::register_primitive("Data.Global.prim_readGlobalT", &read_global);
    Module::register_primitive("Data.Global.prim_writeGlobalT", &write_global);
    return 0;
  }
  int const registered = register_packages();
}
