#pragma once
#include "curryrt/bigint_bytes.hpp"
#include "curryrt/graph/node.hpp"
#include "pybind11/pybind11.h"

namespace curryrt { namespace python
{
  // Call with the GIL and heap lock held. Keep Python internals and libtommath
  // representation out of the other side of the binary boundary.
  inline Node * integer_from_python(pybind11::handle value, bool literal=false)
  {
    namespace py = pybind11;
    int overflow = 0;
    auto small = PyLong_AsLongLongAndOverflow(value.ptr(), &overflow);
    if(PyErr_Occurred()) throw py::error_already_set();
    if(!overflow)
      return literal ? literal_node(&Int_Info, Arg(unboxed_int_type(small)))
                     : int_(unboxed_int_type(small));
    auto int_type = py::reinterpret_borrow<py::object>(
        reinterpret_cast<PyObject *>(&PyLong_Type));
    auto magnitude = int_type.attr("__abs__")(value);
    auto bits = int_type.attr("bit_length")(magnitude).cast<size_t>();
    auto bytes = int_type.attr("to_bytes")(magnitude, (bits + 7) / 8, "little");
    return integer_from_bytes(
        reinterpret_cast<unsigned char const *>(PyBytes_AS_STRING(bytes.ptr())),
        size_t(PyBytes_GET_SIZE(bytes.ptr())), overflow < 0, literal);
  }

  inline pybind11::object integer_to_python(Node * node)
  {
    namespace py = pybind11;
    if(!is_bigint(node)) return py::int_(NodeU{node}.int_->value);
    bool negative;
    auto bytes = integer_to_bytes(node, negative);
    auto int_type = py::reinterpret_borrow<py::object>(
        reinterpret_cast<PyObject *>(&PyLong_Type));
    auto magnitude = int_type.attr("from_bytes")(py::bytes(bytes), "little");
    if(!negative) return magnitude;
    auto result = py::reinterpret_steal<py::object>(PyNumber_Negative(magnitude.ptr()));
    if(!result) throw py::error_already_set();
    return result;
  }
}}
