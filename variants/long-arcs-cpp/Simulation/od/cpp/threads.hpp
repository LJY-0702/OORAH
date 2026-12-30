// The same work for many items, spread over threads.
#pragma once

#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <exception>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

#include "bastion_od.h"

namespace bod {

// work(i) for 0 <= i < count, started in this order. The result must not depend on the number of threads.
// report: NULL, or told how many are done, at the start, after each one of the calling thread and at the end.
template <class F>
void for_all(std::size_t count, int threads, bod_report report, void *context, F &&work_on) {
    const auto tell = [&](std::size_t done) {
        if (report) report(context, int32_t(done), int32_t(count));
    };
    std::atomic<std::size_t> next{0}, done{0};
    std::exception_ptr failed;
    std::mutex lock;
    const auto work = [&](bool caller) {
        try {
            for (std::size_t i; (i = next++) < count;) {
                work_on(i);
                const std::size_t finished = ++done;
                if (caller && finished < count) tell(finished);
            }
        } catch (...) {
            const std::lock_guard<std::mutex> hold(lock);
            failed = std::current_exception();
        }
    };
    tell(0);
    std::vector<std::thread> others;
    const std::size_t wanted = std::min(std::size_t(std::max(threads, 1)), count);
    try {
        others.reserve(wanted);
        while (others.size() + 1 < wanted) {
#ifdef BOD_TEST_THREADS     // verify_od_native.py: as if the system gave no more than so many
            if (others.size() == BOD_TEST_THREADS) throw std::runtime_error("no more threads");
#endif
            others.emplace_back(work, false);
        }
    } catch (const std::exception &) {      // no more threads or memory: those that run do all the work
    }
    work(true);
    for (auto &x : others) x.join();
    if (failed) std::rethrow_exception(failed);
    if (count) tell(count);
}

}  // namespace bod
