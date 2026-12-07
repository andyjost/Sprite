#include "heap.hpp"
#include "pybind11/pybind11.h"
#include "curryrt/checker.hpp"
#include "curryrt/exceptions.hpp"
#include "curryrt/object_mapping.hpp"

namespace py = pybind11;
static auto constexpr reference = py::return_value_policy::reference;

namespace curryrt { namespace python
{
  bool is_mapping_refusal(py::handle error)
  {
    auto type = py::module_::import("curry.exceptions").attr("LoadError");
    return reinterpret_cast<PyObject *>(Py_TYPE(error.ptr())) == type.ptr()
        && mapping_is_refusal(py::str(error).cast<std::string>());
  }

  void register_exceptions(pybind11::module_ mod)
  {
    mod.def("_is_mapping_refusal", &is_mapping_refusal, curryrt::python::heap_access{});
    auto exceptions = py::module_::import("curry.exceptions");
    mod.attr("EvaluationError") = exceptions.attr("EvaluationError");
    mod.attr("SuspensionError") = exceptions.attr("SuspensionError");
    // Retain the type so a poisoned child need not import during translation.
    static PyObject * fork_error = py::object(exceptions.attr("ForkError")).release().ptr();
    py::register_exception_translator([](std::exception_ptr error)
    {
      try
      {
        if(error) std::rethrow_exception(error);
      }
      catch(EvaluationSuspended const &)
      {
        auto type = py::module_::import("curry.exceptions").attr("SuspensionError");
        PyErr_SetObject(type.ptr(), type().ptr());
      }
      catch(ForkError const & error)
      {
        PyErr_SetString(fork_error, error.what());
      }
      catch(EvaluationError const & error)
      {
        auto make_error = py::module_::import("curry.exceptions").attr("evaluation_error");
        char const * kind = "evaluation";
        switch(error.kind)
        {
          case ErrorKind::io: kind = "io"; break;
          case ErrorKind::file_not_found: kind = "file_not_found"; break;
          case ErrorKind::nondet: kind = "nondet"; break;
          case ErrorKind::overflow: kind = "overflow"; break;
          case ErrorKind::division: kind = "division"; break;
          case ErrorKind::stack: kind = "stack"; break;
          default: break;
        }
        auto translated = make_error(error.what(), kind, error.filename);
        PyErr_SetObject(reinterpret_cast<PyObject *>(Py_TYPE(translated.ptr())), translated.ptr());
      }
      catch(InstantiationError const & error)
      {
        auto type = py::module_::import("curry.exceptions").attr("InstantiationError");
        PyErr_SetString(type.ptr(), error.what());
      }
      catch(ReentrancyError const & error)
      {
        auto type = py::module_::import("curry.exceptions").attr("ReentrancyError");
        PyErr_SetString(type.ptr(), error.what());
      }
      catch(MappingRefusal const & error)
      {
        auto type = py::module_::import("curry.exceptions").attr("LoadError");
        auto value = type(error.what());
        value.attr("_first_mapping_refusal") = py::bool_(true);
        PyErr_SetObject(type.ptr(), value.ptr());
      }
      catch(DynloadError const & error)
      {
        auto type = py::module_::import("curry.exceptions").attr("LoadError");
        PyErr_SetString(type.ptr(), error.what());
      }
    });
    // The step limit of an evaluation was reached (RuntimeState::step_limit).
    // generate_values turns it into control.E_TERMINATE.
    py::register_exception<StepLimitReached>(
        mod, "StepLimitReached", exceptions.attr("CurryError")
      );
    // A run-time invariant of the Fair Scheme does not hold (the flag
    // ``checker``; curryrt/checker.hpp).  An AssertionError, as the report of
    // the checker of the former runtime is; its message names the
    // invariant, the event, the configuration and the identifiers.
    auto invariant_bases = py::make_tuple(
        py::reinterpret_borrow<py::object>(PyExc_AssertionError)
      , exceptions.attr("CurryError")
      );
    py::register_exception<InvariantViolation>(mod, "InvariantViolation", invariant_bases);
  }
}}
