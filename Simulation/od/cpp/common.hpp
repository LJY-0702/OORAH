// Shared by all modules: errors and results that cross the C interface.
#pragma once

#include <cstdint>
#include <exception>
#include <stdexcept>
#include <vector>

#include "bastion_od.h"

namespace bod {

// The input is wrong; od/native.py turns it into a ValueError.
struct InputError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

void remember_error(const char *text) noexcept;
void give(const std::vector<uint8_t> &bytes, bod_bytes *result);

// Body of every C function that can fail: no C++ exception may leave the library.
template <class F>
int guarded(F &&body) noexcept {
    try {
        body();
        return 0;
    } catch (const InputError &error) {
        remember_error(error.what());
        return 1;
    } catch (const std::exception &error) {
        remember_error(error.what());
    } catch (...) {
        remember_error("unknown error");
    }
    return 2;
}

}  // namespace bod
