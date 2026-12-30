// M3: candidate orbits of one tracklet. A translation of od/m3.py and the parts of od/fit.py it uses; same names.
#include <atomic>
#include <cmath>
#include <exception>
#include <limits>
#include <mutex>
#include <numeric>
#include <stdexcept>
#include <thread>

#include "common.hpp"
#include "linalg.hpp"
#include "orbit.hpp"
#include "tracks.hpp"

namespace {

using namespace bod;

constexpr int RANGES = 24, RADIAL_STEPS = 9;
constexpr double NEAREST = 1e3, FARTHEST = 5e6;     // m
constexpr double V_INF_MAX = 8000.0;                // m/s
constexpr Vec<6> SCALE{1e5, 1e5, 1e5, 1e3, 1e3, 1e3};
constexpr Vec<6> PRIOR{2e6, 2e6, 2e6, 5e3, 5e3, 5e3};

struct Sighting {
    double t;
    Vec3 pos, u, e1, e2;
    double sigma;
};
using Sightings = std::vector<Sighting>;

Vec3 position(const State &x) { return {x[0], x[1], x[2]}; }
Vec3 velocity(const State &x) { return {x[3], x[4], x[5]}; }
bool finite(const Vec3 &x) { return std::isfinite(x[0]) && std::isfinite(x[1]) && std::isfinite(x[2]); }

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

// chi2 of a state at epoch; also the weighted residuals and their derivatives when wanted.
double residuals(const State &x, double epoch, const Sightings &s, std::vector<double> *res = nullptr, std::vector<Vec<6>> *jac = nullptr) {
    double chi2 = 0.0;
    bool valid = true;
    if (res) res->resize(2 * s.size());
    if (jac) jac->resize(2 * s.size());
    for (std::size_t m = 0; m < s.size(); ++m) {
        const Sighting &z = s[m];
        std::array<Vec<6>, 3> dr;
        const Vec3 r = propagate(x, z.t - epoch, jac ? &dr : nullptr), ray = minus(r, z.pos);
        double dist = norm(ray);
        const bool apart = dist > 1.0;
        valid = valid && apart && finite(r);
        if (!apart) dist = 1.0;
        const Vec3 los = over(ray, dist);
        Vec<2> c{dot(los, z.e1), dot(los, z.e2)};
        if (dot(los, z.u) <= 0.0) {     // behind: the full angle, so that chi2 keeps growing away from the measurement
            const double angle = 2.0 * std::asin(std::min(std::max(0.5 * distance(los, z.u), 0.0), 1.0));
            const double size = std::max(std::sqrt(c[0] * c[0] + c[1] * c[1]), 1e-12);
            c = {c[0] / size * angle, c[1] / size * angle};
        }
        for (std::size_t a = 0; a < 2; ++a) {
            double weighted = c[a] * (1.0 / z.sigma);
            if (!std::isfinite(weighted)) weighted = 1e12;
            chi2 += weighted * weighted;
            if (res) (*res)[2 * m + a] = weighted;
            if (jac) {
                const Vec3 w = over(minus(a ? z.e2 : z.e1, scaled(los, c[a])), dist * z.sigma);
                for (int j = 0; j < 6; ++j) {
                    const double d = w[0] * dr[0][j] + w[1] * dr[1][j] + w[2] * dr[2][j];
                    (*jac)[2 * m + a][j] = std::isfinite(d) ? d : 0.0;
                }
            }
        }
    }
    return valid ? chi2 : 1e30;
}

struct Fitted {
    State x;
    double chi2;
    Mat<6> info;
};

// Solution of smallest size when a is singular.
Vec<6> solve_singular(const Mat<6> &a, const Vec<6> &b) {
    Vec<6> w, x{};
    Mat<6> v;
    eigen_symmetric(a, w, v);
    double largest = 0.0;
    for (double value : w) largest = std::max(largest, std::abs(value));
    for (int k = 0; k < 6; ++k) {
        if (std::abs(w[k]) <= 1e-12 * largest) continue;
        double along = 0.0;
        for (int i = 0; i < 6; ++i) along += v[i][k] * b[i];
        for (int i = 0; i < 6; ++i) x[i] += along / w[k] * v[i][k];
    }
    return x;
}

// Levenberg-Marquardt from x.
Fitted fit_state(State x, double epoch, const Sightings &s, int max_iter, double damping, double min_damping) {
    std::vector<double> res;
    std::vector<Vec<6>> jac;
    double chi2 = residuals(x, epoch, s, &res, &jac), lam = damping;
    for (int round = 0; round < max_iter; ++round) {
        Mat<6> a{};
        Vec<6> g{}, step;
        for (std::size_t m = 0; m < res.size(); ++m) {
            Vec<6> row;
            for (int i = 0; i < 6; ++i) row[i] = jac[m][i] * SCALE[i];
            for (int i = 0; i < 6; ++i) {
                g[i] -= row[i] * res[m];
                for (int j = 0; j <= i; ++j) a[i][j] += row[i] * row[j];
            }
        }
        for (int i = 0; i < 6; ++i) {
            for (int j = 0; j < i; ++j) a[j][i] = a[i][j];
            a[i][i] += lam;
        }
        if (!solve(a, g, step)) step = solve_singular(a, g);
        for (int i = 0; i < 6; ++i) step[i] *= SCALE[i];
        const double size = std::max(norm(position(step)), 1e-12), shorten = std::min(1.0, 0.3 * norm(position(x)) / size);
        State next;
        for (int i = 0; i < 6; ++i) next[i] = x[i] + step[i] * shorten;
        const double rn = norm(position(next));
        const bool sane = rn > 0.5 * EARTH_RADIUS && rn < 1e10 && norm(velocity(next)) < 5e5;
        const double next_chi2 = sane ? residuals(next, epoch, s) : 1e30;
        if (next_chi2 < chi2) {
            const double gain = chi2 - next_chi2;
            x = next;
            chi2 = next_chi2;
            residuals(x, epoch, s, &res, &jac);
            lam = std::max(lam * 0.1, min_damping);
            if (gain <= 1e-4 && lam <= 10.0 * min_damping) break;
        } else {
            lam *= 6.0;
            if (!(lam <= 1e10)) break;
        }
    }
    Fitted out{x, chi2, {}};
    for (const auto &row : jac)
        for (int i = 0; i < 6; ++i)
            for (int j = 0; j < 6; ++j) out.info[i][j] += row[i] * row[j];
    return out;
}

// Inverse of an information matrix with a weak prior.
Mat<6> covariance(Mat<6> info) {
    Vec<6> d, w;
    for (int i = 0; i < 6; ++i) info[i][i] += 1.0 / (PRIOR[i] * PRIOR[i]);
    for (int i = 0; i < 6; ++i) d[i] = 1.0 / std::sqrt(info[i][i]);
    for (int i = 0; i < 6; ++i)
        for (int j = 0; j < 6; ++j) info[i][j] *= d[i] * d[j];
    Mat<6> v, p{};
    eigen_symmetric(info, w, v);
    const double largest = *std::max_element(w.begin(), w.end());
    for (int i = 0; i < 6; ++i)
        for (int j = i; j < 6; ++j) {
            for (int k = 0; k < 6; ++k) p[i][j] += v[i][k] / std::max(w[k], largest * 1e-15) * v[j][k];
            p[j][i] = p[i][j] *= d[i] * d[j];
        }
    return p;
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
    const auto tell = [&](std::size_t done) {
        if (report) report(context, int32_t(done), int32_t(tracklets.size()));
    };
    std::atomic<std::size_t> next{0}, done{0};
    std::exception_ptr failed;
    std::mutex lock;
    const auto work = [&](bool caller) {
        try {
            for (std::size_t i; (i = next++) < tracklets.size();) {
                find_candidates(tracklets[i]);
                const std::size_t finished = ++done;
                if (caller && finished < tracklets.size()) tell(finished);
            }
        } catch (...) {
            const std::lock_guard<std::mutex> hold(lock);
            failed = std::current_exception();
        }
    };
    tell(0);
    std::vector<std::thread> others;
    const std::size_t wanted = std::min(std::size_t(std::max(threads, 1)), tracklets.size());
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
    if (!tracklets.empty()) tell(tracklets.size());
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
