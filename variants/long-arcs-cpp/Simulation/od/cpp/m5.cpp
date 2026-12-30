// M5: the final fits of the groups, as _fit in od/m5.py.
#include <algorithm>

#include "common.hpp"
#include "fit.hpp"
#include "threads.hpp"

using namespace bod;

int bod_m5_fit(uint64_t count, const uint64_t *first_sample, const double *samples, const double *epoch, double *state, double *chi2, double *cov,
               int32_t threads) {
    return guarded([&] {
        for_all(std::size_t(count), threads, nullptr, nullptr, [&](std::size_t i) {
            Sightings s;
            s.reserve(std::size_t(first_sample[i + 1] - first_sample[i]));
            for (const double *z = samples + 8 * first_sample[i]; z != samples + 8 * first_sample[i + 1]; z += 8) {
                Sighting x{z[0], {z[5], z[6], z[7]}, {z[1], z[2], z[3]}, {}, {}, z[4]};
                tangent_basis(x.u, x.e1, x.e2);
                s.push_back(x);
            }
            State start;
            std::copy_n(state + 6 * i, 6, start.begin());
            const Fitted fit = fit_state(start, epoch[i], s, 40, 1e-2, 1e-12, true);
            const Mat<6> p = covariance(fit.info);
            std::copy(fit.x.begin(), fit.x.end(), state + 6 * i);
            chi2[i] = fit.chi2;
            for (std::size_t a = 0; a < 6; ++a) std::copy(p[a].begin(), p[a].end(), cov + 36 * i + 6 * a);
        });
    });
}
