// M3: candidate orbits of one tracklet. A translation of od/m3.py; same names.
#include <cmath>
#include <limits>
#include <numeric>
#include <stdexcept>

#include "common.hpp"
#include "fit.hpp"
#include "threads.hpp"
#include "tracks.hpp"

namespace {

using namespace bod;

constexpr int RANGES = 24, RADIAL_STEPS = 9;
constexpr double NEAREST = 1e3, FARTHEST = 5e6;     // m
constexpr double V_INF_MAX = 8000.0;                // m/s

// Smallest first; a value that is not a number comes last, as in numpy.
std::vector<std::size_t> sorted_by(const std::vector<double> &value, std::vector<std::size_t> index) {
    std::stable_sort(index.begin(), index.end(), [&](std::size_t a, std::size_t b) {
        return value[a] < value[b] || (!std::isnan(value[a]) && std::isnan(value[b]));
    });
    return index;
}

std::vector<std::size_t> all_of(std::size_t n) {
    std::vector<std::size_t> index(n);
    std::iota(index.begin(), index.end(), std::size_t{0});
    return index;
}

// `most` samples spread evenly over all of them, or all when there are fewer.
Sightings few_of(const Sightings &s, int most) {
    const int n = int(s.size()), count = std::min(n, most);
    Sightings out;
    for (int i = 0; i < count; ++i) out.push_back(s[std::size_t(count > 1 ? std::nearbyint(double(i) * (double(n - 1) / double(count - 1))) : 0.0)]);
    return out;
}

// Angular rate at sample k and its uncertainty, from the samples within 5 s of it or its neighbours.
std::pair<Vec3, double> direction_rate(const Sightings &all, std::size_t k) {
    const double t_ref = all[k].t;
    Sightings s;
    for (const auto &z : all)
        if (std::abs(z.t - t_ref) <= 5.0) s.push_back(z);
    if (s.size() < 3) s.assign(all.begin() + std::ptrdiff_t(k ? k - 1 : 0), all.begin() + std::ptrdiff_t(std::min(all.size(), k + 2)));
    const double span = s.back().t - s.front().t;
    double sigma = 0.0, widest = 0.0, dt2 = 0.0;
    std::vector<Vec3> u;
    for (const auto &z : s) {
        const double dt = z.t - t_ref;
        sigma += z.sigma / double(s.size());
        widest = std::max(widest, std::abs(dt));
        dt2 += dt * dt;
        u.push_back(scaled(z.u, 1.0 / std::max(z.sigma, 1e-12)));
    }
    Vec3 c0, c1;
    double rate_sigma;
    if (s.size() >= 4 && span > 0.0) {
        const double unit_t = std::max(widest, 1e-6);
        std::vector<Vec<3>> design;
        for (const auto &z : s) {
            const double x = (z.t - t_ref) / unit_t, w = 1.0 / std::max(z.sigma, 1e-12);
            design.push_back({w, x * w, x * x * w});
        }
        const auto c = least_squares<3, 3>(design, u);
        c0 = c[0], c1 = over(c[1], unit_t);
        rate_sigma = sigma / std::max(0.25 * span, 0.03);
    } else {
        std::vector<Vec<2>> design;
        for (const auto &z : s) {
            const double w = 1.0 / std::max(z.sigma, 1e-12);
            design.push_back({w, (z.t - t_ref) * w});
        }
        const auto c = least_squares<2, 3>(design, u);
        c0 = c[0], c1 = c[1];
        rate_sigma = sigma / std::sqrt(std::max(dt2, 1e-6));
    }
    const double n = norm(c0);
    const Vec3 u0 = over(c0, n);
    return {over(minus(c1, scaled(u0, dot(c1, u0))), n), rate_sigma};
}

struct Start {
    State x;
    int range;
};

State state_of(const Vec3 &r, const Vec3 &v) { return {r[0], r[1], r[2], v[0], v[1], v[2]}; }

// Grid states that can be orbits.
std::vector<Start> starts(const Vec3 &o, const Vec3 &vo, const Vec3 &l, const Vec3 &rate, double rate_sigma) {
    const auto range = [](int k) { return k == RANGES - 1 ? FARTHEST : NEAREST * std::pow(FARTHEST / NEAREST, double(k) / (RANGES - 1)); };
    const Vec3 v_across = minus(vo, scaled(l, dot(vo, l)));
    std::vector<Start> out;
    for (int k = 0; k < RANGES; ++k) {
        const double rho = range(k);
        const Vec3 r = plus(o, scaled(l, rho));
        const double rn = norm(r);
        if (rn < MIN_PERIGEE) continue;
        const double v2_max = 2.0 * MU / rn + V_INF_MAX * V_INF_MAX;
        const Vec3 v_perp = plus(v_across, scaled(rate, rho));
        const double speed = norm(v_perp), slowest = std::max(0.0, speed - rho * 4.0 * rate_sigma);
        if (slowest * slowest >= v2_max) continue;
        const double v_par = std::sqrt(std::max(1.0e6, v2_max - std::min(speed * speed, 0.9 * v2_max)));
        for (int i = 0; i < RADIAL_STEPS; ++i) {
            const double w = i == RADIAL_STEPS - 1 ? v_par : -v_par + i * (2.0 * v_par / (RADIAL_STEPS - 1));
            out.push_back({state_of(r, plus(v_perp, scaled(l, w))), k});
        }
    }
    if (out.empty())        // a noisy rate can rule out every range: start at rest relative to the observer
        for (int k = 0; k < 12; ++k) {
            const Vec3 r = plus(o, scaled(l, range(k)));
            if (norm(r) >= MIN_PERIGEE) out.push_back({state_of(r, vo), k});
        }
    return out;
}

// The two best starts per range and the twelve best overall, judged on six samples.
std::vector<State> screen(const std::vector<Start> &from, double t_ref, const Sightings &s) {
    std::vector<std::size_t> chosen;
    if (from.size() <= 48) {
        chosen = all_of(from.size());
    } else {
        const Sightings few = few_of(s, 6);
        std::vector<double> chi2;
        for (const auto &x : from) chi2.push_back(residuals(x.x, t_ref, few));
        std::vector<char> taken(from.size());
        const auto take = [&](const std::vector<std::size_t> &best, std::size_t most) {
            for (std::size_t i = 0; i < std::min(best.size(), most); ++i)
                if (!taken[best[i]]) taken[best[i]] = 1, chosen.push_back(best[i]);
        };
        for (std::size_t a = 0, b; a < from.size(); a = b) {
            std::vector<std::size_t> same;
            for (b = a; b < from.size() && from[b].range == from[a].range; ++b) same.push_back(b);
            take(sorted_by(chi2, same), 2);
        }
        take(sorted_by(chi2, all_of(from.size())), 12);
    }
    std::vector<State> out;
    for (std::size_t i : chosen) out.push_back(from[i].x);
    return out;
}

// Those of `order` that differ from every earlier kept one in position or velocity.
std::vector<std::size_t> distinct(const std::vector<Fitted> &x, const std::vector<std::size_t> &order, const Vec3 &o, double dr_min, double dr_rel,
                                  double dv_min, std::size_t most) {
    std::vector<std::size_t> kept;
    for (std::size_t i : order) {
        const double near = std::max(dr_min, dr_rel * distance(position(x[i].x), o));
        if (std::none_of(kept.begin(), kept.end(), [&](std::size_t j) {
                return distance(position(x[i].x), position(x[j].x)) < near && distance(velocity(x[i].x), velocity(x[j].x)) < dv_min;
            }))
            kept.push_back(i);
        if (kept.size() == most) break;
    }
    return kept;
}

void find_candidates(Tracklet &tracklet) {
    Sightings s;
    for (const auto &z : tracklet.samples) {
        Sighting x{z[0], {z[5], z[6], z[7]}, {z[1], z[2], z[3]}, {}, {}, z[4]};
        tangent_basis(x.u, x.e1, x.e2);
        s.push_back(x);
    }
    const std::size_t m = s.size(), k = m / 2;
    const double t_ref = s[k].t;
    const Vec3 o = s[k].pos;
    tracklet.t_ref = t_ref;
    tracklet.candidates.clear();
    const auto [rate, rate_sigma] = direction_rate(s, k);
    const auto grid = starts(o, {tracklet.samples[k][8], tracklet.samples[k][9], tracklet.samples[k][10]}, s[k].u, rate, rate_sigma);
    if (grid.empty()) return;
    std::vector<State> x = screen(grid, t_ref, s);

    std::vector<Fitted> fits;
    std::vector<double> chi2;
    const auto fit_all = [&](const Sightings &on, int max_iter, double damping, double min_damping) {
        fits.clear();
        chi2.clear();
        for (const auto &start : x) {
            fits.push_back(fit_state(start, t_ref, on, max_iter, damping, min_damping));
            chi2.push_back(fits.back().chi2);
        }
        std::vector<std::size_t> good;
        for (std::size_t i = 0; i < fits.size(); ++i)
            if (perigee(fits[i].x) >= MIN_PERIGEE && std::isfinite(chi2[i]) && finite(position(fits[i].x)) && finite(velocity(fits[i].x))) good.push_back(i);
        return sorted_by(chi2, good);
    };
    double damping = 1e-2;
    if (m > 12) {       // coarse fit on ten samples first, then only the distinct results on all samples
        auto best = fit_all(few_of(s, 10), 12, 1e-2, 1e-5);
        if (best.empty()) {
            best = sorted_by(chi2, all_of(fits.size()));
            best.resize(std::min<std::size_t>(best.size(), 12));
        }
        x.clear();
        for (std::size_t i : distinct(fits, best, o, 5e3, 0.03, 15.0, 32)) x.push_back(fits[i].x);
        damping = 1e-3;
    }
    auto good = fit_all(s, 30, damping, 1e-9);
    if (good.empty()) return;
    const double dof = std::max(1.0, 2.0 * double(m) - 6.0), limit = std::max(16.0, dof + 5.0 * std::sqrt(2.0 * dof) + 12.0), lowest = chi2[good[0]];
    if (lowest <= limit)
        good.erase(std::remove_if(good.begin(), good.end(), [&](std::size_t i) { return !(chi2[i] <= std::min(limit, lowest + 25.0)); }), good.end());
    else                // if even the best does not fit, keep the best three
        good.resize(std::min<std::size_t>(good.size(), 3));
    for (std::size_t i : distinct(fits, good, o, 5e3, 0.05, 20.0, good.size() + 1)) {
        const Mat<6> cov = covariance(fits[i].info);
        std::array<double, 28> row;
        std::copy(fits[i].x.begin(), fits[i].x.end(), row.begin());
        row[6] = chi2[i];
        for (int a = 0, at = 7; a < 6; ++a)
            for (int b = a; b < 6; ++b) row[std::size_t(at++)] = cov[a][b];
        tracklet.candidates.push_back(row);
    }
}

void find_all(std::vector<Tracklet> &tracklets, int threads, bod_report report, void *context) {
    for (const auto &x : tracklets)
        for (const auto &z : x.samples)
            if (z[11] != 0.0) throw InputError("observer positions with an error (pos_sigma > 0) are not supported yet");
    for_all(tracklets.size(), threads, report, context, [&](std::size_t i) { find_candidates(tracklets[i]); });
}

}  // namespace

int bod_m3_find_candidates(const uint8_t *data, uint64_t size, int32_t threads, const char *meta, bod_report report, void *context, bod_bytes *result) {
    return guarded([&] {
        Tracks tracks = decode(data, size);
        find_all(tracks.list, threads, report, context);
        if (meta) tracks.meta = meta;
        give(encode(tracks), result);
    });
}
