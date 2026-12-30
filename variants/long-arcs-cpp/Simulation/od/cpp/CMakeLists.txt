# M1 to M5 in C++: one source for Windows (MSVC), Android (NDK clang) and the CI (g++). No dependencies.
# Normally built by od/native.py. To add a module: put <name>.cpp here, list it below, declare its functions in bastion_od.h.
cmake_minimum_required(VERSION 3.20)
project(bastion_od LANGUAGES CXX)

add_library(bastion_od SHARED
  common.cpp
  tracks.cpp
  orbit.cpp
  fit.cpp
  m1.cpp
  m2.cpp
  m3.cpp
  m4.cpp
  m5.cpp
)

set_target_properties(bastion_od PROPERTIES
  PREFIX ""                       # bastion_od.dll, bastion_od.so
  CXX_STANDARD 17
  CXX_STANDARD_REQUIRED ON
  CXX_EXTENSIONS OFF
  CXX_VISIBILITY_PRESET hidden    # only what bastion_od.h marks is visible
  MSVC_RUNTIME_LIBRARY MultiThreaded)     # the C library is inside the DLL: nothing to install and no other version of it. sin, cos, ... may still differ in the last bit between processors

# Same numbers on both processors: double precision, never a fused multiply-add, no reordering of sums.
# These settings hold for every module; do not override them for one file.
if(MSVC)
  target_compile_options(bastion_od PRIVATE /W4 /utf-8 /EHsc /fp:precise)     # fuses only with /fp:fast or /fp:contract
else()
  target_compile_options(bastion_od PRIVATE -Wall -Wextra -ffp-contract=off -fno-fast-math)
endif()

find_package(Threads REQUIRED)
target_link_libraries(bastion_od PRIVATE Threads::Threads)
