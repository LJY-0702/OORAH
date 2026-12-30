#include "common.hpp"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <new>

static_assert(sizeof(double) == 8 && std::numeric_limits<double>::is_iec559, "needs IEEE double precision");

namespace {
thread_local char last_error[512] = "";
}

void bod::remember_error(const char *text) noexcept {
    std::snprintf(last_error, sizeof last_error, "%s", text);
}

void bod::give(const std::vector<uint8_t> &bytes, bod_bytes *result) {
    auto *data = static_cast<uint8_t *>(std::malloc(bytes.empty() ? 1 : bytes.size()));
    if (!data) throw std::bad_alloc();
    if (!bytes.empty()) std::memcpy(data, bytes.data(), bytes.size());
    result->data = data;
    result->size = bytes.size();
}

int bod_interface(void) { return BOD_INTERFACE; }

void bod_free(bod_bytes *result) {
    std::free(result->data);
    result->data = nullptr;
    result->size = 0;
}

const char *bod_last_error(void) { return last_error; }

double bod_multiply_add(double a, double b, double c) { return a * b + c; }
