#include "heap.hpp"
#include "pybind11/pybind11.h"
#include "pybind11/stl.h"
#include "curryrt/dynload.hpp"
#include "curryrt/module.hpp"
#include "curryrt/object_mapping.hpp"
#include "curryrt/image.hpp"
#include "curryrt/state/rts.hpp"
#include "curryrt/platform.hpp"
#include <memory>
#include <string>

namespace py = pybind11;
static auto constexpr reference = py::return_value_policy::reference;
static auto constexpr reference_internal = py::return_value_policy::reference_internal;

namespace curryrt { namespace python
{
  void register_dynload(pybind11::module_ mod)
  {
    py::class_<ModuleBOM>(mod, "ModuleBOM")
		  .def_readonly("fullname" , &ModuleBOM::fullname, curryrt::python::heap_access{})
		  .def_readonly("filename" , &ModuleBOM::filename, curryrt::python::heap_access{})
		  .def_readonly("imports"  , &ModuleBOM::imports, curryrt::python::heap_access{})
		  .def_readonly("metadata" , &ModuleBOM::metadata, curryrt::python::heap_access{})
		  .def_readonly("aliases"  , &ModuleBOM::aliases, curryrt::python::heap_access{})
		  .def_readonly("types"    , &ModuleBOM::types, curryrt::python::heap_access{})
		  .def_readonly("functions", &ModuleBOM::functions, curryrt::python::heap_access{})
			;

    mod.def("load_image", [](Module & owner, std::string const & path,
        std::string const & header, bool attach, InterpreterState * state)
        { return load_image(owner, path, header, attach, state ? &state->modules : nullptr); },
        py::arg("owner"), py::arg("path"),
        py::arg("expected_header") = "", py::arg("attach_code") = true,
        py::arg("state") = nullptr,
        curryrt::python::heap_access{});

    // File publication does not access runtime heap state.
    mod.def("publish_object", [](std::string const & source, std::string const & target) {
      std::string error;
      if(!platform::publish_object(source, target, &error))
        throw std::runtime_error("cannot publish object: " + error);
    });

    auto mapping_dict = [](ObjectMapping const & entry) {
      py::dict out;
      out["name"] = entry.name;
      out["requested_path"] = entry.requested_path;
      out["load_path"] = entry.load_path;
      out["size"] = entry.size;
      out["sha256"] = entry.sha256;
      out["identity"] = entry.identity;
      out["device"] = entry.device;
      out["inode"] = entry.inode;
      out["mtime_ns"] = entry.mtime_ns;
      out["digest_supplied"] = entry.digest_supplied;
      out["state"] = entry.state;
      out["failure"] = entry.failure;
      out["first"] = entry.first;
      out["handle"] = reinterpret_cast<uintptr_t>(entry.handle);
      out["found_mapped"] = entry.found_mapped;
      out["evidence_after_mapping"] = entry.evidence_after_mapping;
      out["read_seconds"] = entry.read_seconds;
      out["inspect_seconds"] = entry.inspect_seconds;
      out["loader_seconds"] = entry.loader_seconds;
      out["wait_seconds"] = entry.wait_seconds;
      out["digest_seconds"] = entry.digest_seconds;
      out["inventory_seconds"] = entry.inventory_seconds;
      out["open_seconds"] = entry.open_seconds;
      return out;
    };
    mod.def("_mapping_require", &mapping_require, curryrt::python::heap_access{});
    mod.def("_mapping_taken", &mapping_taken, curryrt::python::heap_access{});
    mod.def("_mapping_conflict", &mapping_conflict, curryrt::python::heap_access{});
    mod.def("_mapping_is_refusal", &mapping_is_refusal, curryrt::python::heap_access{});
    struct Evidence
    {
      ObjectMapping facts;
      std::unique_ptr<MappingEvidence> scope;
    };
    py::class_<Evidence>(mod,"_ObjectEvidence")
      .def(py::init([](std::string digest, uint64_t device, uint64_t inode,
                       uint64_t size, uint64_t mtime) {
        auto value=std::make_unique<Evidence>();
        value->facts.sha256=std::move(digest); value->facts.identity=true;
        value->facts.device=device; value->facts.inode=inode;
        value->facts.size=size; value->facts.mtime_ns=mtime;
        return value;
      }))
      .def("__enter__", [](Evidence & value) { value.scope=std::make_unique<MappingEvidence>(value.facts); })
      .def("__exit__", [](Evidence & value, py::object, py::object, py::object) { value.scope.reset(); });
    struct Fault
    {
      std::string point;
      std::unique_ptr<MappingTestFault> scope;
    };
    py::class_<Fault>(mod,"_MappingFault")
      .def(py::init([](std::string point) { return Fault{std::move(point),nullptr}; }))
      .def("__enter__", [](Fault & value) { value.scope=std::make_unique<MappingTestFault>(value.point); })
      .def("__exit__", [](Fault & value, py::object, py::object, py::object) { value.scope.reset(); });
    mod.def("_mapping_inventory_error", &mapping_inventory_error, curryrt::python::heap_access{});
    mod.def("_mapping_rethrow_refusal", &mapping_rethrow_refusal, curryrt::python::heap_access{});
    mod.def("object_mappings", [mapping_dict](std::string const & name) {
      py::list out;
      for(auto const & entry: object_mappings(name)) out.append(mapping_dict(entry));
      return out;
    }, py::arg("name") = "", curryrt::python::heap_access{});
    mod.def("first_object_matches", &first_object_matches,
        curryrt::python::heap_access{});
    mod.def("object_file_digest", [mapping_dict](std::string const & path) {
      return mapping_dict(object_file_digest(path));
    }, curryrt::python::heap_access{});

    // The registry entry shared by every library loaded under one module name.
    py::class_<SharedCurryModuleInfo>(mod, "SharedCurryModuleInfo")
      .def_readonly("fullname"  , &SharedCurryModuleInfo::fullname, curryrt::python::heap_access{})
      .def_readonly("sofilename", &SharedCurryModuleInfo::sofilename, curryrt::python::heap_access{})
      ;

    py::class_<SharedCurryModule, std::shared_ptr<SharedCurryModule>>(mod, "SharedCurryModule")
      .def(py::init([](std::string const & filename, std::string const & name)
        { return std::make_shared<SharedCurryModule>(filename, process_registry(), name); }),
        py::arg("filename"), py::arg("name") = "", curryrt::python::heap_access{})
      .def(py::init([](std::string const & filename, InterpreterState & state,
                      std::string const & name)
        { return std::make_shared<SharedCurryModule>(filename, state.modules, name); }),
        py::arg("filename"), py::arg("state"), py::arg("name") = "",
        curryrt::python::heap_access{})
			.def_property_readonly("bom", &SharedCurryModule::bom, reference_internal, curryrt::python::heap_access{})
			.def_property_readonly("info", &SharedCurryModule::info, reference_internal, curryrt::python::heap_access{})
			.def("sofilename", &SharedCurryModule::sofilename, reference, curryrt::python::heap_access{})
      .def_static("find_sofilename"
        , [](char const * fullname) -> py::object {
            // A copy: the registry owns the entry weakly, and a reference
            // would outlive the library.
            auto * info = SharedCurryModule::find(fullname);
            if(!info)
              return py::none();
            return py::str(info->sofilename);
          }
        , py::arg("fullname")
        , "The file of the library loaded under a module name, or None.  "
          "The loader asks before it opens an object, so a second library "
          "of a loaded name is never opened.", curryrt::python::heap_access{})
      ;
  }
}}
