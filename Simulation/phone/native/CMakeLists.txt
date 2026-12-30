# The library of the app: jni.cpp and the C++ core as od/cpp/CMakeLists.txt builds it, so its numerical settings hold here too.
cmake_minimum_required(VERSION 3.20)
project(bastion_phone LANGUAGES CXX)

add_subdirectory(../../od/cpp core)
set_target_properties(bastion_od PROPERTIES PREFIX "lib")       # Android installs only lib*.so

add_library(phone SHARED jni.cpp)
target_compile_features(phone PRIVATE cxx_std_17)
target_compile_options(phone PRIVATE -Wall -Wextra)
target_include_directories(phone PRIVATE ../../od/cpp)
target_link_libraries(phone PRIVATE bastion_od)
target_link_options(phone PRIVATE -Wl,-z,max-page-size=16384)   # newer Android versions
target_link_options(bastion_od PRIVATE -Wl,-z,max-page-size=16384)
