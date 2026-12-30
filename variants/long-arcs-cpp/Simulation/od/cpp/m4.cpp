// M4: orbit clouds, pair search and joint fits. A translation of od/m4.py; same names. The merging of groups stays in Python.
//
// Differences that do not change what is found: cells are halved depth first, one at a time, and dropped as soon as a bound
// proves that no part of them can meet a partner; Kepler's equation starts from the solution of the parent cell.
#include <cfloat>
#include <cmath>
#include <cstring>
#include <limits>
#include <memory>
#include <numeric>

#include "common.hpp"
#include "linalg.hpp"
#include "orbit.hpp"
#include "threads.hpp"

namespace {

using namespace bod;

constexpr double RHO_MIN = 50.0, RHO_MAX = 5e6;     // m
constexpr double V_INF = 8000.0;                    // m/s
constexpr double CELL = 4e5;                        // m
constexpr double EDGES[] = {300.0, 900.0, 1800.0, 3000.0, 4500.0, 7200.0, 14400.0, 1e9};   // s
constexpr double GATE = 100.0, CHI2_WINDOW = 40.0;
constexpr double PERIGEE_SLACK = 5e4;                // m
constexpr int NODES = 32;
constexpr double SERIES = 0.1;                       // sigma
constexpr double INF = std::numeric_limits<double>::infinity();

using Theta = Vec<6>;       // log range, range rate / range, two direction offsets, two angular rates
using Pair = std::array<double, 2>;

struct Sample {
    double dt, w;           // s after the reference time, 1 / sigma
    Vec3 u, pos, b1, b2;
};

struct Track {
    double t;
    Vec3 o, vo, l, e1, e2;
    Pair rate;
    double reach, smax, dof4;
    std::vector<Sample> samples;
    std::vector<State> states;      // orbits of M3 at t, for a search that finds nothing itself
};

struct Motion {
    Vec3 r, v;
};

Vec3 mix(const Vec3 &a, double x, const Vec3 &b, double y) { return {a[0] * x + b[0] * y, a[1] * x + b[1] * y, a[2] * x + b[2] * y}; }
double square(double x) { return x * x; }
double clip(double x, double lo, double hi) { return std::min(std::max(x, lo), hi); }
double clean(double x) { return std::isnan(x) ? 0.0 : clip(x, -DBL_MAX, DBL_MAX); }

Motion to_state(const Track &T, const Theta &th) {
    const double rho = std::exp(th[0]);
    Motion m;
    for (std::size_t i = 0; i < 3; ++i) {
        m.r[i] = T.o[i] + rho * (T.l[i] + th[2] * T.e1[i] + th[3] * T.e2[i]);
        m.v[i] = T.vo[i] + rho * (th[1] * T.l[i] + th[4] * T.e1[i] + th[5] * T.e2[i]);
    }
    return m;
}

Mat<6> state_jac(const Track &T, const Theta &th, const Motion &m) {
    Mat<6> J{};
    const double rho = std::exp(th[0]);
    for (std::size_t i = 0; i < 3; ++i) {
        J[i][0] = m.r[i] - T.o[i];
        J[i + 3][0] = m.v[i] - T.vo[i];
        J[i + 3][1] = rho * T.l[i];
        J[i][2] = J[i + 3][4] = rho * T.e1[i];
        J[i][3] = J[i + 3][5] = rho * T.e2[i];
    }
    return J;
}

double push_out(double c, bool behind) { return behind ? (c < 0.0 ? c - 1.0 : c + 1.0) : c; }

// chi2 of a state over the short arc of a tracklet. row(residual, by_r, by_v) is called for both axes of every sample.
// The arc is expanded in a series of 5th order; where the first term left out is larger than SERIES at any sample, it is propagated exactly.
template <class F>
double short_arc(const std::vector<Sample> &samples, const Motion &m, F &&row) {
    const double r2 = dot(m.r, m.r), rn = std::sqrt(r2), u = MU / (r2 * rn), p = dot(m.r, m.v) / r2, q = dot(m.v, m.v) / r2 - u;
    const Vec3 rh = over(m.r, rn);
    const double f3 = u * p / 2.0, f4 = u * (3.0 * q - 15.0 * p * p + u) / 24.0, f5 = u * p * (7.0 * p * p - 3.0 * q - u) / 8.0;
    const double g4 = u * p / 4.0, g5 = u * (9.0 * q - 45.0 * p * p + u) / 120.0;
    const auto along = [&](double t) {
        const double t2 = t * t, t3 = t2 * t;
        const double f = 1.0 - u * t2 / 2.0 + t3 * (f3 + t * (f4 + t * f5)), g = t - u * t3 / 6.0 + t2 * t2 * (g4 + t * g5);
        return mix(m.r, f, m.v, g);
    };
    const double f6 = u * (210.0 * u * p * p - 945.0 * p * p * p * p + 630.0 * p * p * q - 24.0 * u * q - u * u - 45.0 * q * q) / 720.0;
    const double g6 = u * p * (14.0 * p * p - 6.0 * q - u) / 24.0;
    const double rest = std::abs(f6) * rn + std::abs(g6) * norm(m.v);       // m / s^6
    bool exact = false;
    for (const Sample &s : samples) {
        const double t2 = s.dt * s.dt, left = rest * (t2 * t2 * t2) * s.w;
        if (left > SERIES * 1e-3 && left > SERIES * std::max(distance(along(s.dt), s.pos), 1e-3)) {
            exact = true;
            break;
        }
    }
    double chi2 = 0.0;
    for (const Sample &s : samples) {
        const double t = s.dt, t2 = t * t, t3 = t2 * t;
        std::array<Vec<6>, 3> by;
        const Vec3 at = exact ? propagate({m.r[0], m.r[1], m.r[2], m.v[0], m.v[1], m.v[2]}, t, &by) : along(t);
        const Vec3 d = minus(at, s.pos);
        const double n = std::max(norm(d), 1e-3);
        const Vec3 los = over(d, n);
        const bool behind = dot(los, s.u) <= 0.0;
        for (const Vec3 *b : {&s.b1, &s.b2}) {
            const double c = push_out(dot(los, *b), behind), res = c * s.w;
            chi2 += res * res;
            const Vec3 a = scaled(mix(*b, 1.0, los, -c), s.w / n);
            if (exact) {
                Vec3 by_r{}, by_v{};
                for (std::size_t i = 0; i < 3; ++i)
                    for (std::size_t j = 0; j < 3; ++j) by_r[j] += a[i] * by[i][j], by_v[j] += a[i] * by[i][j + 3];
                row(res, by_r, by_v);
                continue;
            }
            const Vec3 aG = scaled(mix(rh, 3.0 * dot(a, rh), a, -1.0), u);      // a times the gravity gradient
            row(res, mix(a, 1.0, aG, 0.5 * t2), mix(a, t, aG, t3 / 6.0));
        }
    }
    return chi2;
}

struct Normal {             // normal equations of one row: chi2, J'J (lower triangle filled too), J' residual
    double c = 0.0;
    Mat<6> H{};
    Vec<6> g{};

    void add(double res, const Vec<6> &J) {
        for (std::size_t a = 0; a < 6; ++a) {
            g[a] += J[a] * res;
            for (std::size_t b = 0; b <= a; ++b) H[a][b] += J[a] * J[b];
        }
    }
    void mirror() {
        for (std::size_t a = 0; a < 6; ++a)
            for (std::size_t b = 0; b < a; ++b) H[b][a] = H[a][b];
    }
};

// The tracklet's own arc with respect to theta.
Normal arc(const Track &T, const Theta &th) {
    Normal out;
    const Motion m = to_state(T, th);
    const double rho = std::exp(th[0]);
    const Vec3 dr = minus(m.r, T.o), dv = minus(m.v, T.vo);
    out.c = short_arc(T.samples, m, [&](double res, const Vec3 &p, const Vec3 &q) {
        out.add(res, {dot(p, dr) + dot(q, dv), rho * dot(q, T.l), rho * dot(p, T.e1), rho * dot(p, T.e2), rho * dot(q, T.e1), rho * dot(q, T.e2)});
    });
    out.mirror();
    return out;
}

// Fit theta[K0:] of all rows with the numbers before it held. The rows stop together, as in the reference.
template <std::size_t K0>
std::vector<Normal> fit_cells(const Track &T, std::vector<Theta> &th, int iters) {
    constexpr std::size_t N = 6 - K0;
    std::vector<Normal> now;
    for (const Theta &x : th) now.push_back(arc(T, x));
    std::vector<double> lam(th.size(), 0.0);
    for (int it = 0; it < iters; ++it) {
        bool done = true;
        for (std::size_t k = 0; k < th.size(); ++k) {
            Vec<N> s, y, x{};
            Mat<N> H;
            for (std::size_t a = 0; a < N; ++a) s[a] = 1.0 / std::sqrt(std::max(now[k].H[K0 + a][K0 + a], 1e-300));
            for (std::size_t a = 0; a < N; ++a) {
                y[a] = now[k].g[K0 + a] * s[a];
                for (std::size_t b = 0; b < N; ++b) H[a][b] = now[k].H[K0 + a][K0 + b] * s[a] * s[b] + (a == b ? 1e-12 + lam[k] : 0.0);
            }
            solve(H, y, x);
            Theta next = th[k];
            for (std::size_t a = 0; a < N; ++a) next[K0 + a] -= x[a] * s[a];
            const Normal trial = arc(T, next);
            if (!(std::abs(trial.c - now[k].c) < 0.05)) done = false;
            const bool ok = trial.c <= now[k].c;
            if (ok) th[k] = next, now[k] = trial;
            lam[k] = ok ? lam[k] * 0.1 : std::max(lam[k] * 10.0, 0.1);
        }
        if (done) break;
    }
    return now;
}

template <std::size_t K0>
struct Profile {            // theta[K0:] eliminated
    std::array<std::array<double, K0>, K0> H;
    std::array<double, K0> g;
    std::array<std::array<double, K0>, 6> M;        // d(theta) / d(rest)
    Mat<6 - K0> C;                                  // covariance of the eliminated
};

template <std::size_t K0>
Profile<K0> profile(const Normal &n) {
    constexpr std::size_t N = 6 - K0;
    Profile<K0> out{};
    Vec<N> s;
    Mat<N> A;
    for (std::size_t a = 0; a < N; ++a) s[a] = 1.0 / std::sqrt(n.H[K0 + a][K0 + a]);
    for (std::size_t a = 0; a < N; ++a)
        for (std::size_t b = 0; b < N; ++b) A[a][b] = n.H[K0 + a][K0 + b] * s[a] * s[b] + (a == b ? 1e-13 : 0.0);
    Vec<N> y, m{};
    for (std::size_t a = 0; a < N; ++a) y[a] = -n.g[K0 + a] * s[a];
    solve(A, y, m);
    for (std::size_t c = 0; c < K0; ++c) {
        Vec<N> x{};
        for (std::size_t a = 0; a < N; ++a) y[a] = -n.H[K0 + a][c] * s[a];
        solve(A, y, x);
        out.M[c][c] = 1.0;
        for (std::size_t a = 0; a < N; ++a) out.M[K0 + a][c] = x[a] * s[a];
    }
    for (std::size_t b = 0; b < K0; ++b) {
        out.g[b] = n.g[b];
        for (std::size_t a = 0; a < N; ++a) out.g[b] += n.H[K0 + a][b] * (m[a] * s[a]);
        for (std::size_t c = 0; c < K0; ++c) {
            out.H[b][c] = n.H[b][c];
            for (std::size_t a = 0; a < N; ++a) out.H[b][c] += n.H[K0 + a][b] * out.M[K0 + a][c];
        }
    }
    for (std::size_t b = 0; b < N; ++b) {
        Vec<N> x{}, one{};
        one[b] = 1.0;
        solve(A, one, x);
        for (std::size_t a = 0; a < N; ++a) out.C[a][b] = x[a] * s[a] * s[b];
    }
    return out;
}

bool allowed(const Motion &m, double slack) {
    const double rn = norm(m.r), en = 0.5 * dot(m.v, m.v) - MU / rn;
    const Vec3 h = cross(m.r, m.v);
    const double h2 = dot(h, h), e = std::sqrt(std::max(0.0, 1.0 + 2.0 * en * h2 / (MU * MU)));
    return h2 / (MU * (1.0 + e)) >= MIN_PERIGEE - slack && en <= 0.5 * V_INF * V_INF && rn >= MIN_PERIGEE;
}

// Size (m) after |dt| = T of small state differences at one orbit, along-track drift included.
struct Spread {
    double a_inv, free, root;
    Vec3 dE_r, v;

    explicit Spread(const Motion &m) {
        const double rn = norm(m.r);
        a_inv = 2.0 / rn - dot(m.v, m.v) / MU;
        const double a = std::max(a_inv, 0.0), n = std::sqrt(MU * a) * a;
        free = 1.0 / std::max(n, 1e-9);
        root = 3.0 * std::sqrt(a / MU) / std::max(a_inv, 1e-9);
        dE_r = scaled(m.r, MU / (rn * rn * rn));
        v = m.v;
    }
    double operator()(const Vec3 &dr, const Vec3 &dv, double T) const {
        const double dvn = norm(dv), dE = std::abs(dot(v, dv) + dot(dE_r, dr));
        return norm(dr) + 1.5 * dvn * std::min(T, free) + (a_inv > 0.0 ? std::min(root * dE * T, dvn * T * 6.0) : 0.0);
    }
};

// Minimum over the box |d| <= h of a quadratic chi2 model.
double box_min(double c, const Pair &G, const std::array<double, 3> &Q, double h) {
    const double a = std::max(Q[0], 1e-300), k = Q[1], b = std::max(Q[2], 1e-300);
    double best = INF;
    for (int start = -1; start <= 1; ++start) {
        double x = start * h, y = 0.0;
        for (int i = 0; i < 12; ++i) {
            y = clip(-(G[1] + k * x) / b, -h, h);
            const double next = clip(-(G[0] + k * y) / a, -h, h);
            if (next == x) break;           // the remaining steps would repeat this one
            x = next;
        }
        best = std::min(best, c + 2.0 * (G[0] * x + G[1] * y) + a * x * x + 2.0 * k * x * y + b * y * y);
    }
    return best;
}

struct Cell {
    Theta th;
    std::array<Pair, 6> ax;         // two axes, already times the half-size
    double c;                       // chi2 at the centre; model c + 2 G d + d Q d
    Pair G;
    std::array<double, 3> Q;        // 00, 01, 11
    std::size_t root;               // ancestor in Cloud::C4
};

struct Cloud {
    const Track *T = nullptr;
    double limit = 0.0, cmin = INF;
    std::vector<Cell> cells;
    std::vector<Mat<4>> C4;                 // of the first cells
    std::vector<Mat<4>> L;                  // C4 = L L'
    std::vector<std::array<double, 3>> R;   // the same of its last two rows and columns: 00, 10, 11

    // Whether the cell may hold an orbit that fits and is admissible.
    bool keep(const Cell &x) const {
        constexpr double h = 1.3;
        const double most = limit + std::max(0.0, cmin - T->dof4);
        if (!(x.c <= most)) {
            if (!(x.c - 2.0 * h * (std::abs(x.G[0]) + std::abs(x.G[1])) <= most)) return false;
            if (!(box_min(x.c, x.G, x.Q, h) <= most)) return false;
        }
        static constexpr int at[9][2] = {{0, 0}, {-1, -1}, {-1, 0}, {-1, 1}, {0, -1}, {0, 1}, {1, -1}, {1, 0}, {1, 1}};
        for (const auto &d : at) {
            Theta th = x.th;
            if (d[0] || d[1])
                for (std::size_t i = 0; i < 6; ++i) th[i] += x.ax[i][0] * d[0] + x.ax[i][1] * d[1];
            if (allowed(to_state(*T, th), PERIGEE_SLACK)) return true;
        }
        return false;
    }
};

bool cholesky4(const Mat<4> &A, Mat<4> &L) {
    L = {};
    for (std::size_t i = 0; i < 4; ++i)
        for (std::size_t j = 0; j <= i; ++j) {
            double s = A[i][j];
            for (std::size_t k = 0; k < j; ++k) s -= L[i][k] * L[j][k];
            if (i == j) {
                if (!(s > 0.0)) return false;
                L[i][i] = std::sqrt(s);
            } else {
                L[i][j] = s / L[j][j];
            }
        }
    return true;
}

struct Rows {
    std::vector<double> h;
    std::vector<Theta> th;
};

// Halve rows of half-size h in log range until chi2 is quadratic in each, and drop those that cannot fit.
Rows halve_rows(const Track &T, double limit, double &cmin, Rows now) {
    Rows out;
    for (int level = 0; level < 18; ++level) {
        const auto fits = fit_cells<1>(T, now.th, level == 0 ? 25 : 8);
        const std::size_t n = fits.size();
        std::vector<double> low(n), c(n);
        std::vector<Profile<1>> p;
        for (std::size_t k = 0; k < n; ++k) {
            p.push_back(profile<1>(fits[k]));
            const double H = p[k].H[0][0], g = p[k].g[0], x = clip(-g / std::max(H, 1e-300), -1.5 * now.h[k], 1.5 * now.h[k]);
            c[k] = fits[k].c;
            low[k] = c[k] + 2.0 * g * x + H * x * x;
            cmin = std::min(cmin, c[k]);
        }
        std::vector<char> keep(n);
        for (std::size_t k = 0; k < n; ++k) keep[k] = low[k] - 0.1 * (c[k] - low[k]) <= limit + std::max(0.0, cmin - T.dof4) * (level > 8);
        if (cmin > limit)                   // nothing fits yet: follow the best rows down
            for (const auto *value : {&low, &c}) {
                std::vector<std::size_t> order(n);
                std::iota(order.begin(), order.end(), std::size_t{0});
                std::stable_sort(order.begin(), order.end(), [&](std::size_t a, std::size_t b) {
                    return (*value)[a] < (*value)[b] || (!std::isnan((*value)[a]) && std::isnan((*value)[b]));
                });
                for (std::size_t k = 0; k < std::min<std::size_t>(4, n); ++k) keep[order[k]] = 1;
            }
        Rows next;
        for (std::size_t k = 0; k < n; ++k) {
            if (!keep[k]) continue;
            const double H = p[k].H[0][0], g = p[k].g[0], h = now.h[k];
            if (level < 17 && std::abs(2.0 * g * h) + H * h * h > 30.0) {
                for (const double side : {-1.0, 1.0}) {
                    Theta th = now.th[k];
                    for (std::size_t a = 0; a < 6; ++a) th[a] += p[k].M[a][0] * (side * h / 2.0);
                    next.th.push_back(th);
                    next.h.push_back(h / 2.0);
                }
            } else {
                out.th.push_back(now.th[k]);
                out.h.push_back(h);
            }
        }
        if (next.th.empty()) break;
        now = std::move(next);
    }
    return out;
}

// Adaptive search over log range with everything else fitted.
// A pass over a large part of an orbit fixes its range so sharply that no row may come near it. Then start at the orbits of M3.
Rows find_rows(const Track &T, double limit, double &cmin) {
    const double first = std::log(RHO_MIN), last = std::log(T.reach), d = std::log(RHO_MAX / RHO_MIN) / 46.0;
    std::vector<double> edge;
    for (int i = 0, n = int(std::ceil((last - first) / d)); i < n; ++i) edge.push_back(first + i * d);
    edge.push_back(last);
    Rows now;
    for (std::size_t i = 0; i + 1 < edge.size(); ++i) {
        const double y = 0.5 * (edge[i + 1] + edge[i]);
        now.h.push_back(0.5 * (edge[i + 1] - edge[i]));
        now.th.push_back({y, -dot(T.vo, T.l) / std::exp(y), 0.0, 0.0, T.rate[0], T.rate[1]});
    }
    Rows out = halve_rows(T, limit, cmin, std::move(now));
    if (!(cmin > limit) || T.states.empty()) return out;
    std::vector<Theta> th;
    for (const State &x : T.states) {
        const Vec3 d = minus({x[0], x[1], x[2]}, T.o), v = minus({x[3], x[4], x[5]}, T.vo);
        const double rho = dot(d, T.l);
        if (rho > RHO_MIN)
            th.push_back({std::log(rho), dot(v, T.l) / rho, dot(d, T.e1) / rho, dot(d, T.e2) / rho, dot(v, T.e1) / rho, dot(v, T.e2) / rho});
    }
    const auto fits = fit_cells<0>(T, th, 25);
    std::vector<std::size_t> order(th.size());
    std::iota(order.begin(), order.end(), std::size_t{0});
    std::stable_sort(order.begin(), order.end(), [&](std::size_t a, std::size_t b) {
        return fits[a].c < fits[b].c || (!std::isnan(fits[a].c) && std::isnan(fits[b].c));
    });
    Rows some;
    for (const std::size_t i : order) {     // one row for each orbit that fits; the same orbit can come twice
        if (!(fits[i].c <= limit)) continue;
        const double h = std::sqrt(limit / std::max(profile<1>(fits[i]).H[0][0], 1e-300));
        bool apart = true;
        for (std::size_t k = 0; k < some.th.size(); ++k) apart = apart && std::abs(th[i][0] - some.th[k][0]) > h + some.h[k];
        if (apart) some.th.push_back(th[i]), some.h.push_back(h);
    }
    return some.th.empty() ? out : halve_rows(T, limit, cmin, std::move(some));
}

Cloud make_cloud(const Track &T) {
    Cloud C;
    C.T = &T;
    C.limit = T.dof4 + CHI2_WINDOW + 3.0 * std::sqrt(2.0 * T.dof4);
    Rows rows = find_rows(T, C.limit, C.cmin);
    // Turn rows into cells across range rate.
    std::vector<Theta> start;
    std::vector<std::array<double, 3>> B;       // the half-sizes: 00, 10, 11
    const auto fits = fit_cells<2>(T, rows.th, 0);
    for (std::size_t i = 0; i < rows.th.size(); ++i) {
        const auto p = profile<2>(fits[i]);
        const double Hkk = std::max(p.H[1][1], 1e-300), k = rows.th[i][1], w = std::sqrt(C.limit * 1.5 / Hkk), rho = std::exp(rows.th[i][0]);
        const double k0 = -dot(T.vo, T.l) / rho, lo = std::max(k - w, k0 - 15000.0 / rho), hi = std::min(k + w, k0 + 15000.0 / rho);
        const double count = std::ceil(std::max(hi - lo, 0.0) * rho / 1200.0), hk = (hi - lo) / std::max(count, 1.0) / 2.0;
        const double slope = w * rho > 3000.0 || !std::isfinite(w) ? 0.0 : -p.H[0][1] / Hkk;    // weakly known range rate: plain rectangles
        for (double j = 0.0; j < count; j += 1.0) {
            start.push_back(rows.th[i]);
            start.back()[1] = lo + (2.0 * j + 1.0) * hk;
            B.push_back({rows.h[i], slope * rows.h[i], hk});
        }
    }
    const auto fine = fit_cells<2>(T, start, 8);
    for (std::size_t i = 0; i < start.size(); ++i) {
        const auto p = profile<2>(fine[i]);
        const auto &b = B[i];
        Cell x;
        x.th = start[i];
        for (std::size_t a = 0; a < 6; ++a) x.ax[a] = {p.M[a][0] * b[0] + p.M[a][1] * b[1], p.M[a][1] * b[2]};
        x.c = fine[i].c;
        x.G = {b[0] * p.g[0] + b[1] * p.g[1], b[2] * p.g[1]};
        const double h0 = p.H[0][0] * b[0] + p.H[0][1] * b[1], h1 = p.H[1][0] * b[0] + p.H[1][1] * b[1];
        x.Q = {b[0] * h0 + b[1] * h1, b[2] * h1, b[2] * b[2] * p.H[1][1]};
        x.root = C.C4.size();
        C.C4.push_back(p.C);
        if (C.keep(x)) C.cells.push_back(x);
    }
    for (const Mat<4> &V : C.C4) {
        Mat<4> scaled_, L;
        for (std::size_t a = 0; a < 4; ++a)
            for (std::size_t b = 0; b < 4; ++b) scaled_[a][b] = V[a][b] / std::sqrt(V[a][a] * V[b][b]) + (a == b ? 1e-12 : 0.0);
        if (!cholesky4(scaled_, L)) throw std::runtime_error("M4: the covariance of a cell is not positive");
        for (std::size_t a = 0; a < 4; ++a)
            for (std::size_t b = 0; b < 4; ++b) L[a][b] *= std::sqrt(V[a][a]);
        C.L.push_back(L);
        const double a = std::sqrt(V[2][2] + 1e-30), b = V[3][2] / a;
        C.R.push_back({a, b, std::sqrt(V[3][3] + 1e-30 - b * b)});
    }
    return C;
}

// State changes for one sigma along each of the two angular rates; the position does not change.
std::array<Vec3, 2> rate_steps(const Track &T, const Theta &th, const std::array<double, 3> &R) {
    const double rho = std::exp(th[0]);
    return {mix(T.e1, rho * R[0], T.e2, rho * R[1]), scaled(T.e2, rho * R[2])};
}

double log_sum(const std::vector<double> &x) {
    const double most = x.empty() ? -INF : *std::max_element(x.begin(), x.end());
    if (!std::isfinite(most)) return most;
    double s = 0.0;
    for (double v : x) s += std::exp(v - most);
    return most + std::log(s);
}

// Nodes and weights of Gauss and Legendre on -1 .. 1, by Newton steps on the polynomial.
struct Nodes {
    std::array<double, NODES> x, weight;

    Nodes() {
        for (int i = 0; i < NODES; ++i) {
            double z = -std::cos(PI * (i + 0.75) / (NODES + 0.5)), slope = 1.0;
            for (int step = 0; step < 10; ++step) {
                double p = 1.0, before = 0.0;
                for (int k = 1; k <= NODES; ++k) {
                    const double next = ((2.0 * k - 1.0) * z * p - (k - 1.0) * before) / k;
                    before = p, p = next;
                }
                slope = NODES * (z * p - before) / (z * z - 1.0);
                z -= p / slope;
            }
            x[std::size_t(i)] = z;
            weight[std::size_t(i)] = 2.0 / ((1.0 - z * z) * slope * slope);
        }
    }
};

// erf(b) - erf(a) for a <= b, precise in both tails.
double erf_between(double a, double b) { return a + b < 0.0 ? std::erfc(-b) - std::erfc(-a) : std::erfc(a) - std::erfc(b); }

// log of the integral of exp(-chi2 / 2) over position and velocity (SI units) of the admissible orbits; see the reference.
double log_evidence(const Cloud &C) {
    static const Nodes nodes;
    std::vector<double> strict, loose;      // the second: with the slack of Cloud::keep, for a cloud without an admissible node
    for (const Cell &x : C.cells) {
        Mat<4> L;
        if (!cholesky4(C.C4[x.root], L)) throw std::runtime_error("M4: the covariance of a cell is not positive");
        double fixed = 2.0 * std::log(2.0 * PI) + 6.0 * x.th[0] + std::log(std::abs(x.ax[0][0] * x.ax[1][1] - x.ax[0][1] * x.ax[1][0]));
        for (std::size_t a = 0; a < 4; ++a) fixed += std::log(L[a][a]);
        const double w = std::max(x.Q[2], 1e-12), root = std::sqrt(w / 2.0);
        for (std::size_t i = 0; i < NODES; ++i) {
            const double at = nodes.x[i], peak = -(x.G[1] + x.Q[1] * at) / w, chi2 = x.c + 2.0 * x.G[0] * at + x.Q[0] * at * at - w * peak * peak;
            double sum = 0.0, all = 0.0;
            for (int k = 0; k < NODES; ++k) {
                const double lo = -1.0 + 2.0 * k / NODES, hi = -1.0 + 2.0 * (k + 1) / NODES, mid = 0.5 * (lo + hi);
                const double strip = erf_between((lo - peak) * root, (hi - peak) * root) * std::exp(6.0 * x.ax[0][1] * mid);
                if (strip == 0.0) continue;
                Theta th = x.th;
                for (std::size_t a = 0; a < 6; ++a) th[a] += x.ax[a][0] * at + x.ax[a][1] * mid;
                const Motion m = to_state(*C.T, th);
                if (allowed(m, 0.0)) sum += strip;
                if (allowed(m, PERIGEE_SLACK)) all += strip;
            }
            const double rest = fixed - 0.5 * chi2 + 6.0 * x.ax[0][0] * at + 0.5 * std::log(PI / 2.0 / w) + std::log(nodes.weight[i]);
            strict.push_back(std::log(sum) + rest), loose.push_back(std::log(all) + rest);
        }
    }
    const double out = log_sum(strict);
    return out > -INF ? out : log_sum(loose);
}

struct Summary {
    double single = -INF, blur = INF;
    Pair rate{};
    std::array<double, 3> cov{1.0, 0.0, 1.0};     // of the rate: 00, 01, 11
};

// Evidence, blur from the angular rate, and the angular rate with its covariance.
Summary describe(const Cloud &C) {
    Summary out;
    out.rate = C.T->rate;
    if (C.cells.empty()) return out;
    out.single = log_evidence(C);
    std::vector<double> blur;
    const Cell *best = &C.cells[0];
    for (const Cell &x : C.cells) {
        if (x.c < best->c) best = &x;
        const Spread spread(to_state(*C.T, x.th));
        const auto B = rate_steps(*C.T, x.th, C.R[x.root]);
        blur.push_back(std::hypot(spread({}, B[0], 3600.0), spread({}, B[1], 3600.0)));
    }
    std::sort(blur.begin(), blur.end());
    out.blur = 0.5 * (blur[(blur.size() - 1) / 2] + blur[blur.size() / 2]);
    double n = 0.0, s00 = 0.0, s01 = 0.0, s11 = 0.0;
    for (const Cell &x : C.cells)
        if (x.c <= best->c + 12.0) {
            const double a = x.th[4] - best->th[4], b = x.th[5] - best->th[5];
            n += 1.0, s00 += a * a, s01 += a * b, s11 += b * b;
        }
    const Mat<4> &V = C.C4[best->root];
    out.rate = {best->th[4], best->th[5]};
    out.cov = {V[2][2] + s00 / n, V[2][3] + s01 / n, V[3][3] + s11 / n};
    return out;
}

// --- pair search ---

// Sine and cosine for |x| < 1000, to about one unit in the last place: quarter turns off, then the series to x^17 and x^16.
void sine_cosine(double x, double &sine, double &cosine) {
    const double turns = std::floor(x * (2.0 / PI) + 0.5);
    x = (x - turns * 1.57079632673412561417) - turns * 6.07710050650619224932e-11;     // pi / 2 in two parts, the first with 33 bits
    const double y = x * x;
    const double s = x * (1.0 - y * (1.0 / 6.0) * (1.0 - y * (1.0 / 20.0) * (1.0 - y * (1.0 / 42.0) * (1.0 - y * (1.0 / 72.0) * (1.0 - y * (1.0 / 110.0) * (1.0 - y * (1.0 / 156.0) * (1.0 - y * (1.0 / 210.0) * (1.0 - y * (1.0 / 272.0)))))))));
    const double c = 1.0 - y * (1.0 / 2.0) * (1.0 - y * (1.0 / 12.0) * (1.0 - y * (1.0 / 30.0) * (1.0 - y * (1.0 / 56.0) * (1.0 - y * (1.0 / 90.0) * (1.0 - y * (1.0 / 132.0) * (1.0 - y * (1.0 / 182.0) * (1.0 - y * (1.0 / 240.0))))))));
    switch (int(turns) & 3) {
        case 0: sine = s, cosine = c; break;
        case 1: sine = c, cosine = -s; break;
        case 2: sine = -s, cosine = -c; break;
        default: sine = -c, cosine = s;
    }
}

// A solution of Kepler's equation: the change x of the eccentric anomaly since the reference time, with its sine and cosine
// (hyperbolic ones for a hyperbola).
struct Turn {
    double x = 0.0, s = 0.0, c = 1.0;
    bool ellipse = true;
};

// An orbit prepared for quick propagation to many times, from its state at the reference time and x alone:
//   ellipse     n t =  x - A s + B (1 - c)      r(t) = r0 (1 - U |a| / |r0|) + v0 (s |r0| / sqrt(mu |alpha|) + U (r0.v0) / (mu |alpha|))
//   hyperbola   n t = -x + A s + B (c - 1)      with U = |1 - c|, A = 1 -+ |r0| |alpha|, B = (r0.v0) sqrt(|alpha| / mu), alpha = 1 / a
class Kepler {
public:
    bool ellipse;
    double alpha, e, A, B, n;       // alpha: its size
    double low, high;               // radius at perigee and apogee
    Vec3 pole;

    explicit Kepler(const Motion &m) : r0(m.r), v0(m.v) {
        const double rn = norm(m.r), rv = dot(m.r, m.v);
        double energy = 2.0 / rn - dot(m.v, m.v) / MU;
        if (std::abs(energy) < 1e-10) energy = 1e-10;       // as the reference
        ellipse = energy > 0.0;
        alpha = std::abs(energy);
        const double w = std::sqrt(alpha / MU);
        A = ellipse ? 1.0 - rn * alpha : 1.0 + rn * alpha;
        B = rv * w;
        e = std::sqrt(ellipse ? A * A + B * B : std::max(A * A - B * B, 1.0));
        n = MU * w * alpha;
        a_over_r = 1.0 / (alpha * rn);
        g_s = rn / (MU * w);
        g_u = rv / (MU * alpha);
        low = (ellipse ? 1.0 - e : e - 1.0) / alpha;
        high = ellipse ? (1.0 + e) / alpha : INF;
        const Vec3 h = cross(m.r, m.v);
        pole = scaled(h, 1.0 / norm(h));
    }

    // Position after dt. near: a solution for a similar orbit or time, to start from; gets the new one.
    Vec3 at(double dt, Turn &near) const {
        const double m = n * dt;
        if (near.ellipse != ellipse) near = {0.0, 0.0, 1.0, ellipse};     // the parts of one cell can be of both kinds
        if (!(ellipse ? warm<true>(m, near) : warm<false>(m, near))) ellipse ? cold(m, near) : open(m, near);
        const double U = std::abs(1.0 - near.c);
        return mix(r0, 1.0 - U * a_over_r, v0, g_s * near.s + g_u * U);
    }

    // d(position) / dx at a solution.
    Vec3 along(const Turn &t) const { return mix(r0, -t.s * a_over_r, v0, g_s * t.c + g_u * t.s); }

private:
    Vec3 r0, v0;
    double a_over_r, g_s, g_u;

    // Newton steps for the change d of x; its sine and cosine from their series.
    template <bool ELLIPSE>
    bool warm(double m, Turn &t) const {
        constexpr double sign = ELLIPSE ? 1.0 : -1.0;
        const double dM = m - sign * (t.x - A * t.s + B * (1.0 - t.c)), q = 1.0 / (sign * (1.0 - A * t.c + sign * B * t.s));
        double d = dM * q;
        if (std::abs(d) < 0.25) d -= 0.5 * (sign * A * t.s + B * t.c) * d * d * q;
        for (int i = 0; i < 8; ++i) {
            if (!(std::abs(d) < 0.25)) {
                if (!ELLIPSE || !(std::abs(d) < 2.0)) return false;
                double s1, c1;
                sine_cosine(d, s1, c1);
                const double s = t.s * c1 + t.c * s1, c = t.c * c1 - t.s * s1;
                d -= (d - A * (s - t.s) - B * (c - t.c) - dM) / (1.0 - A * c + B * s);
                continue;
            }
            const double y = sign * d * d;
            const double sd = d * (1.0 - y * (1.0 / 6.0) * (1.0 - y * (1.0 / 20.0) * (1.0 - y * (1.0 / 42.0) * (1.0 - y * (1.0 / 72.0) * (1.0 - y * (1.0 / 110.0))))));
            const double vd = 0.5 * d * d * (1.0 - y * (1.0 / 12.0) * (1.0 - y * (1.0 / 30.0) * (1.0 - y * (1.0 / 56.0) * (1.0 - y * (1.0 / 90.0) * (1.0 - y * (1.0 / 132.0))))));   // |1 - cos d|
            const double ds = t.c * sd - sign * t.s * vd, dc = -sign * t.s * sd - sign * t.c * vd;       // changes of s and c
            const double s = t.s + ds, c = t.c + dc;
            const double step = (sign * (d - A * ds - B * dc) - dM) / (sign * (1.0 - A * c + sign * B * s));
            if (std::abs(step) < 1e-6) {        // what is left is of the order of its square
                t = {t.x + d - step, s - step * (c - sign * 0.5 * step * s), c + sign * step * (s - 0.5 * step * c), ELLIPSE};
                return true;
            }
            d -= step;
        }
        return false;
    }

    void cold(double m, Turn &t) const {
        const double E0 = std::atan2(B, A), M = E0 - B + m, turns = std::floor((M + PI) / (2.0 * PI)) * 2.0 * PI, rest = M - turns;
        double sm, cm, se, ce, s, c;
        sine_cosine(rest, sm, cm);
        sine_cosine(e, se, ce);
        const double size = std::abs(sm);       // rest is in -pi .. pi
        double E = rest + e * sm / std::max(1.0 - (size * ce + cm * se) + size, 0.2);
        for (int i = 0; i < 20; ++i) {
            sine_cosine(E, s, c);
            const double step = clip((E - e * s - rest) / (1.0 - e * c), -1.0, 1.0);
            E -= step;
            if (std::abs(step) < 1e-9) break;
        }
        t.ellipse = true;
        t.x = E + turns - E0;
        sine_cosine(E - E0, t.s, t.c);
    }

    void open(double m, Turn &t) const {
        const double F0 = std::atanh(B / A), M = B - F0 + m;
        double F = std::asinh(M / e);
        for (int i = 0; i < 20; ++i) {
            const double step = clip((e * std::sinh(F) - F - M) / std::max(e * std::cosh(F) - 1.0, 1e-3), -1.5, 1.5);
            F = clip(F - step, -40.0, 40.0);
            if (std::abs(step) < 1e-9) break;
        }
        t = {F - F0, std::sinh(F - F0), std::cosh(F - F0), false};
    }
};

struct Partner {            // a tracklet as a target of the search
    std::size_t j, stage;
    double dt;              // s after the reference time of the searching tracklet
    Vec3 o, l, end;         // the line of sight from o to end
    double smax, middle, near2;     // |o + s l|^2 = near2 + (s + middle)^2
};

// Whether an orbit can at any time be within `size` of the line of sight; see Kepler.may_meet of the reference for the proof.
bool may_meet(const Kepler &K, double size, const Partner &p) {
    size += 1.0;
    const double f = dot(K.pole, p.o), g = dot(K.pole, p.end);
    if ((f > size && g > size) || (f < -size && g < -size)) return false;
    double lo = 0.0, hi = p.smax;
    const double slope = dot(K.pole, p.l);
    if (slope != 0.0) {
        const double a = (-size - f) / slope, b = (size - f) / slope;
        lo = std::max(lo, std::min(a, b)), hi = std::min(hi, std::max(a, b));
    }
    if (std::isfinite(K.high)) {
        const double outer = std::sqrt(std::max(square(K.high + size) - p.near2, 0.0));
        lo = std::max(lo, -p.middle - outer), hi = std::min(hi, -p.middle + outer);
    }
    if (!(lo <= hi)) return false;
    const double inner2 = square(std::max(K.low - size, 0.0)) - p.near2;
    if (inner2 <= 0.0) return true;
    const double inner = std::sqrt(inner2);
    return !(lo > -p.middle - inner && hi < -p.middle + inner);
}

struct Found {
    double i, j;
    Theta th;
};

struct Leaf {
    Cell cell;
    Motion m;
    std::array<Vec3, 2> dr, dv;     // state changes for one half-size along each cell axis
};

struct Goal {               // what the search knows of a partner's angular rate
    Pair rate;
    Mat<2> W;               // W W' = inverse covariance
};

struct Problem {
    std::vector<Track> tracks;
    std::vector<Cloud> clouds;
    std::vector<Goal> goals;
};

Leaf leaf_of(const Track &T, const Cell &x) {
    Leaf out{x, to_state(T, x.th), {}, {}};
    const double rho = std::exp(x.th[0]);
    const Vec3 r0 = minus(out.m.r, T.o), v0 = minus(out.m.v, T.vo);
    for (std::size_t a = 0; a < 2; ++a)
        for (std::size_t i = 0; i < 3; ++i) {
            out.dr[a][i] = r0[i] * x.ax[0][a] + rho * (T.e1[i] * x.ax[2][a] + T.e2[i] * x.ax[3][a]);
            out.dv[a][i] = v0[i] * x.ax[0][a] + rho * (T.l[i] * x.ax[1][a] + T.e1[i] * x.ax[4][a] + T.e2[i] * x.ax[5][a]);
        }
    return out;
}

// How far any orbit of a box of cells can be from the orbit at its centre, at any time.
//
// The box is |z| <= 1 in the two axes of the cell. The centre of every part that halving can make lies in it, because theta is
// linear in z. Names: d...: largest change over the box. r, v, x0: at the reference time; alpha = 1 / a; rho = r alpha;
// B = (r.v) sqrt(alpha / mu). x: change of the eccentric anomaly after the reference time, s = sin x, c = cos x. Then
//   n t = x - A s + B (1 - c),  A = 1 - rho                                    (Kepler's equation)
//   r(x) = r - (1 - c) a r/|r| + v (s |r| / sqrt(mu alpha) + (1 - c) (r.v) / (mu alpha))
// 1. The equation of an orbit z minus that of the centre, at the same t: the integral of q_z = 1 - A_z cos + B_z sin from x0 to x_z
//    is N = dn t + dA s0 - dB (1 - c0), exactly. q_z changes by at most e_z per radian, so it is at least q - e_z |x - x0| with
//    q = q_0(x0) - dA - dB. As the integral grows with |x_z - x0|, this gives |x_z - x0| <= X = 2 N / (q + sqrt(q^2 - 2 e_z N))
//    when the root exists; and |x_z - x0| <= N / (1 - e_z) always.
// 2. Along an ellipse |dr/dx| <= a, so the orbit z moves at most a_z X between x0 and x_z.
// 3. At the same x0 the two orbits differ by at most the sum of the changes of the terms of r(x). So the orbit z is within
//    a_z X + that sum of the centre orbit at x0: `ball`.
// 4. Also at the same x_z, which differs from x0 by at most X. So the orbit z is within that sum, taken at x_z, of the arc of the
//    centre orbit between x0 - X and x0 + X; and as |d2r/dx2| <= a, the arc is within a X^2 / 2 of its tangent: `tube`.
// A hyperbola has alpha < 0; with |alpha| for alpha, sinh and cosh for sin and cos, and A = 1 + |r| |alpha|:
//   n t = -x + A s + B (c - 1),   r(x) = r - (c - 1) |a| r/|r| + v (s |r| / sqrt(mu |alpha|) + (c - 1) (r.v) / (mu |alpha|))
//   q_z = -1 + A_z c + B_z s = |r_z| |alpha_z| = e_z cosh(..) - 1, so |dq/dx| <= q + 1, and q_z + 1 is at least (q + 1) exp(-|x - x0|).
//   Its integral is at least q X - (q + 1) X^2 / 2 for X <= 1, which gives X with q + 1 for e_z; and |dr/dx| <= |a| (q + 1).
// 5. Those terms grow with |a| and cancel for a nearly parabolic orbit, so there is a second set, without 1 / a, of which the better one
//    counts. With h = x / sqrt|alpha|, w = (r.v) / sqrt mu and U_k = h^k (1 / k! - alpha h^2 / (k + 2)! + ...):
//      sqrt(mu) t = |r| U1 + w U2 + U3,   r(h) = r (1 - U2 / |r|) + v (|r| U1 + w U2) / sqrt mu,
//      d(sqrt(mu) t)/dh = |r(h)| = |r| U0 + w U1 + U2,   |d|r|/dh| <= |dr/dh| = sqrt(2 |r| - alpha |r|^2),   |d2r/dh2| <= 3 - alpha |r|
//    1 to 4 hold in the same way with |r(h)| for q. For alpha h^2 < 6 the series of an ellipse and of their derivatives by alpha
//    alternate with falling terms, so the first term is a bound; for a hyperbola the ratio of the terms gives a geometric series.
// Nothing is linearised; where neither set holds the answer is infinity.
class Reach {
public:
    Reach(const Track &T, const Leaf &x, const Kepler &K) : ellipse(K.ellipse), A(K.A), B(K.B) {
        const Vec3 &r = x.m.r, &v = x.m.v;
        const Theta &th = x.cell.th;
        const auto &ax = x.cell.ax;
        const double range = std::exp(th[0]), rn = norm(r), vn = norm(v), rv = dot(r, v);
        // r = o + range e^eta (l + ...): the linear part of the change is dr, dv of the leaf, the rest is bounded here
        const double eta = std::abs(ax[0][0]) + std::abs(ax[0][1]);
        grow = std::exp(eta);
        const double bend = grow - 1.0 - eta;
        const auto length = [&](std::size_t i, std::size_t k) { return std::hypot(ax[i][0], ax[k][0]) + std::hypot(ax[i][1], ax[k][1]); };
        const double far = range * (1.0 + 1e-12);
        const double r_more = far * (bend * std::sqrt(1.0 + square(th[2]) + square(th[3])) + (grow - 1.0) * length(2, 3));
        const double v_more = far * (bend * std::sqrt(square(th[1]) + square(th[4]) + square(th[5])) +
                                     (grow - 1.0) * (std::abs(ax[1][0]) + std::abs(ax[1][1]) + length(4, 5)));
        const double dr = norm(x.dr[0]) + norm(x.dr[1]) + r_more;
        dv = norm(x.dv[0]) + norm(x.dv[1]) + v_more;
        if (!(dr < 0.1 * rn)) return;
        still = dr, r_n = rn, v_n = vn, w0 = rv / std::sqrt(MU);
        const double alpha = K.alpha;
        // 1/r and v^2: linear part along both axes, then the remainders
        double da = 2.0 * r_more / (rn * rn) + 2.0 * vn * v_more / MU + dv * dv / MU + dr * dr / ((rn - dr) * rn * rn) * 3.0;
        for (std::size_t i = 0; i < 2; ++i) da += 2.0 * std::abs(dot(r, x.dr[i]) / (rn * rn * rn) + dot(v, x.dv[i]) / MU);
        least = alpha - da;
        d_alpha = da, d_w = (dr * vn + rn * dv + dr * dv) / std::sqrt(MU), size = alpha;
        if (!(least > 1e-9)) return;            // a semi-major axis above 1e9 m
        const double most = alpha + da, a = 1.0 / alpha, drv = dr * vn + rn * dv + dr * dv;
        far_a = 1.0 / least;
        dn = std::sqrt(MU) * (most * std::sqrt(most) - alpha * std::sqrt(alpha));
        dA = dr * alpha + (rn + dr) * da;
        dB = drv * std::sqrt(most / MU) + std::abs(rv) * (std::sqrt(alpha) - std::sqrt(least)) / std::sqrt(MU);
        e = K.e + dA + dB;
        if (ellipse && !(e < 0.999)) return;
        turn = far_a * dr / (rn - dr) + far_a - a;
        const double v_most = vn + dv;
        g1 = v_most * (dr / std::sqrt(least) + rn * (1.0 / std::sqrt(least) - 1.0 / std::sqrt(alpha))) / std::sqrt(MU);
        g2 = v_most * (drv * far_a + std::abs(rv) * (far_a - a)) / MU;
        h1 = dv * rn / std::sqrt(MU * alpha), h2 = dv * rv / (MU * alpha);
        bounded = true;
    }

    struct Around {
        double ball = INF;          // m around the position of the centre orbit
        double turn = 0.0;          // X
        double tube = INF;          // m around the tangent from -X to X
    };

    // Where the orbits of the box can be dt after the reference time, when the orbit at the centre has turned by `at`.
    Around operator()(const Turn &at, double dt) const {
        const Around one = by_axis(at, dt), other = universal(at);
        return one.ball < other.ball ? one : other;
    }

private:
    Around universal(const Turn &at) const {
        if (!(d_alpha < INF)) return {};
        const double root_size = std::sqrt(size), h = std::abs(at.x) / root_size, most = size + d_alpha;
        // d(position)/dh and |r(h)| of the centre orbit
        const double radius = ellipse ? (1.0 - A * at.c + B * at.s) / size : (A * at.c + B * at.s - 1.0) / size;
        const double open = ellipse && size > d_alpha ? 0.0 : most;       // |alpha| of the most hyperbolic orbit, 0: all are ellipses
        // changes of the terms of time, radius and position at the same h; k: what the later terms of the series add
        struct Changes {
            double time, radius, position;
        };
        const auto changes = [&](double g, Changes &out) {
            const double y = most * g * g;
            if (!(y < (open > 0.0 ? 3.0 : 6.0))) return false;
            const double k = open > 0.0 ? 1.0 / (1.0 - y / 6.0) : 1.0, k0 = open > 0.0 ? 1.0 + 0.5 * y / (1.0 - y / 12.0) : 1.0, w = std::abs(w0);
            const double g2_ = g * g, g3 = g2_ * g, g4 = g2_ * g2_;
            const double by_state = still * g + d_w * g2_ / 2.0, by_alpha = d_alpha * (r_n * g3 / 6.0 + w * g4 / 24.0);
            out.time = k * (by_state + by_alpha + d_alpha * g4 * g / 120.0);
            out.radius = k0 * still + k * (d_w * g + d_alpha * (r_n * g2_ / 2.0 + w * g3 / 6.0 + g4 / 24.0));
            const double near = r_n - still, r_most = r_n + still, U2 = k * g2_ / 2.0;
            out.position = std::max(1.0, U2 / r_n) * still + r_most * (U2 * still / (r_n * near) + k * d_alpha * g4 / 24.0 / near) +
                           (dv * k * (r_n * g + w * g2_ / 2.0) + (v_n + dv) * k * (by_state + by_alpha)) / std::sqrt(MU) + 1.0;     // 1 m: rounding
            return true;
        };
        Changes now, end;
        if (!changes(h, now)) return {};
        const double q = radius - now.radius;
        if (!(q > 0.0)) return {};
        const double slope = std::sqrt(2.0 * q + open * q * q), root = q * q - 2.0 * slope * now.time;
        if (!(root >= 0.0)) return {};
        const double X = 2.0 * now.time / (q + std::sqrt(root));
        // the radius on the way: below 2 q_most when the first check holds, then below r1
        const double q_most = radius + now.radius, fast = std::sqrt(4.0 * q_most + 4.0 * open * q_most * q_most);
        if (!(X * fast <= q_most) || !changes(h + X, end)) return {};
        const double r1 = q_most + X * fast, speed = std::sqrt(2.0 * r1 + open * r1 * r1);
        return {speed * X + now.position, X * root_size, end.position + 0.5 * (3.0 + open * r1) * X * X};
    }

    Around by_axis(const Turn &at, double dt) const {
        if (!bounded) return {};
        const double s = at.s, c = at.c, S = std::abs(s), U = std::abs(1.0 - c);
        const double N = dn * std::abs(dt) + dA * S + dB * U;
        const auto sum = [&](double S_, double U_) { return still + U_ * (turn + g2 + std::abs(h2)) + S_ * (g1 + std::abs(h1)) + 1.0; };   // 1 m: rounding
        if (ellipse) {
            const double q = 1.0 - A * c + B * s - dA - dB, root = q * q - 2.0 * e * N;
            double X = N / (1.0 - e);
            if (q > 0.0 && root >= 0.0) X = std::min(X, 2.0 * N / (q + std::sqrt(root)));
            return {far_a * X + sum(S, U), X, sum(std::min(1.0, S + X), std::min(2.0, U + S * X + 0.5 * X * X)) + 0.5 * far_a * X * X};
        }
        const double centre = A * c + B * s, change = dA * c + dB * S, q = centre - 1.0 - change, root = q * q - 2.0 * (q + 1.0) * N;
        if (!(q > 0.0 && root >= 0.0)) return {};
        const double X = 2.0 * N / (q + std::sqrt(root));
        if (!(X <= 1.0)) return {};
        const double up = std::exp(X), sh = 0.5 * (up - 1.0 / up), ch = 0.5 * (up + 1.0 / up), size = far_a * (centre + change) * up;
        return {size * X + sum(S, U), X, sum(S * ch + c * sh, c * ch + S * sh - 1.0) + 0.5 * size * X * X};
    }

public:
    // At least the `size` of the line-of-sight test of every part of the box, for |dt| up to T.
    double most_size(const Track &T, const Leaf &x, const std::array<double, 3> &R, const Spread &spread, double tmax) const {
        if (!(d_alpha < INF)) return INF;
        const auto step = rate_steps(T, x.cell.th, R);
        const double a = ellipse ? least : 0.0;         // least 1 / a of an ellipse in the box; the drift of Spread is at most 6 dv T
        const double n = a > 0.0 ? std::sqrt(MU * a) * a : 0.0, wait = std::min(tmax, 1.0 / std::max(n, 1e-9));
        const double root = a > 0.0 ? 3.0 * std::sqrt(1.0 / (a * MU)) : INF;
        double sum = 0.0;
        for (const Vec3 &w : step) {
            const double size = norm(w) * grow, dE = grow * (std::abs(dot(spread.v, w)) + dv * norm(w));
            sum += square(1.5 * size * wait + std::min(root < INF ? root * dE * tmax : INF, 6.0 * size * tmax));
        }
        return 2.8 * CELL + 5.0 * std::sqrt(sum) * (1.0 + 1e-9) + 3e4;
    }

private:
    bool bounded = false, ellipse;
    double A, B, e = 1.0, grow = 1.0, dv = 0.0, least = 0.0, far_a = 0.0, dn = 0.0, dA = 0.0, dB = 0.0, turn = 0.0, still = 0.0;
    double d_alpha = INF, d_w = 0.0, w0 = 0.0, r_n = 0.0, v_n = 0.0, size = 0.0;
    double g1 = 0.0, g2 = 0.0, h1 = 0.0, h2 = 0.0;
};

// The parts of a cell halved along the given axes that may still hold an orbit.
template <class F>
void halve_cell(const Cloud &C, const Cell &p, const bool (&halve)[2], F &&use) {
    const Pair f{halve[0] ? 0.5 : 1.0, halve[1] ? 0.5 : 1.0};
    for (int a = halve[0] ? -1 : 1; a <= 1; a += 2)
        for (int b = halve[1] ? -1 : 1; b <= 1; b += 2) {
            const Pair d{halve[0] ? 0.5 * a : 0.0, halve[1] ? 0.5 * b : 0.0};
            const Pair G{p.G[0] + p.Q[0] * d[0] + p.Q[1] * d[1], p.G[1] + p.Q[1] * d[0] + p.Q[2] * d[1]};
            Cell y;
            for (std::size_t i = 0; i < 6; ++i) {
                y.th[i] = p.th[i] + (p.ax[i][0] * d[0] + p.ax[i][1] * d[1]);
                y.ax[i] = {p.ax[i][0] * f[0], p.ax[i][1] * f[1]};
            }
            y.c = p.c + (p.G[0] + G[0]) * d[0] + (p.G[1] + G[1]) * d[1];
            y.G = {G[0] * f[0], G[1] * f[1]};
            y.Q = {p.Q[0] * f[0] * f[0], p.Q[1] * f[0] * f[1], p.Q[2] * f[1] * f[1]};
            y.root = p.root;
            if (C.keep(y)) use(leaf_of(*C.T, y));
        }
}

// Refine a hit (leaf, tracklet j) to an orbit that matches both; false when there is none.
bool solve_crossing(const Cloud &C, const Leaf &leaf, const std::array<Vec3, 2> &B, const Track &J, const Goal &goal, Theta &th) {
    const Track &T = *C.T;
    const double dt = J.t - T.t;
    std::array<Vec<6>, 3> near;
    Vec3 d = minus(propagate({leaf.m.r[0], leaf.m.r[1], leaf.m.r[2], leaf.m.v[0], leaf.m.v[1], leaf.m.v[2]}, dt, &near), J.o);
    Pair nu{dot(d, J.e1), dot(d, J.e2)};
    const auto across = [&](const Vec3 *dr, const Vec3 &dv) {       // position change at the other time, across the line of sight
        Vec3 y{};
        for (std::size_t i = 0; i < 3; ++i)
            for (std::size_t k = 0; k < 3; ++k) y[i] += (dr ? near[i][k] * (*dr)[k] : 0.0) + near[i][k + 3] * dv[k];
        return Pair{dot(y, J.e1), dot(y, J.e2)};
    };
    const Pair A0 = across(&leaf.dr[0], leaf.dv[0]), A1 = across(&leaf.dr[1], leaf.dv[1]), B0 = across(nullptr, B[0]), B1 = across(nullptr, B[1]);
    double s00 = 1e8, s01 = 0.0, s11 = 1e8;
    for (const Pair *c : {&A0, &A1, &B0, &B1}) s00 += (*c)[0] * (*c)[0], s01 += (*c)[0] * (*c)[1], s11 += (*c)[1] * (*c)[1];
    const double det = s00 * s11 - s01 * s01, y0 = -(s11 * nu[0] - s01 * nu[1]) / det, y1 = -(s00 * nu[1] - s01 * nu[0]) / det;
    const auto along = [&](const Pair &c) { return c[0] * y0 + c[1] * y1; };
    Vec<6> y{along(A0), along(A1), 0.0, 0.0, along(B0), along(B1)};
    if (!(std::max(std::abs(y[0]), std::abs(y[1])) <= 1.5 && std::max(std::abs(y[4]), std::abs(y[5])) <= 6.0)) return false;

    // Gauss-Newton: cell coordinates and whitened direction and rate against direction and rate of tracklet j
    const Cell &cell = leaf.cell;
    const Mat<4> &L = C.L[cell.root];
    constexpr double sp = 1e-5;     // direction tolerance; the joint fit uses the true noise
    for (int it = 0;; ++it) {
        th = cell.th;
        for (std::size_t a = 0; a < 6; ++a) {
            th[a] += cell.ax[a][0] * y[0] + cell.ax[a][1] * y[1];
            if (a >= 2)
                for (std::size_t b = 0; b <= a - 2; ++b) th[a] += L[a - 2][b] * y[b + 2];
        }
        th[0] = clip(th[0], 2.0, 17.0);
        const Motion m = to_state(T, th);
        Mat<6> Phi;
        const State x = propagate_state({m.r[0], m.r[1], m.r[2], m.v[0], m.v[1], m.v[2]}, dt, Phi);
        d = {x[0] - J.o[0], x[1] - J.o[1], x[2] - J.o[2]};
        const double s = dot(d, J.l), sa = std::max(std::abs(s), 1e3);
        nu = {dot(d, J.e1), dot(d, J.e2)};
        const Vec3 dv{x[3] - J.vo[0], x[4] - J.vo[1], x[5] - J.vo[2]};
        const Pair slide{dot(dv, J.e1), dot(dv, J.e2)}, off{slide[0] / sa - goal.rate[0], slide[1] / sa - goal.rate[1]};
        const Pair res1{nu[0] / sa / sp, nu[1] / sa / sp};
        const Pair res2{goal.W[0][0] * off[0] + goal.W[1][0] * off[1], goal.W[0][1] * off[0] + goal.W[1][1] * off[1]};
        const Pair Hy{cell.Q[0] * y[0] + cell.Q[1] * y[1], cell.Q[1] * y[0] + cell.Q[2] * y[1]};
        if (it == 4) {
            const double chi = cell.c + 2.0 * (cell.G[0] * y[0] + cell.G[1] * y[1]) + y[0] * Hy[0] + y[1] * Hy[1] + y[2] * y[2] + y[3] * y[3] +
                               y[4] * y[4] + y[5] * y[5] + res1[0] * res1[0] + res1[1] * res1[1] + res2[0] * res2[0] + res2[1] * res2[1];
            return std::isfinite(chi) && s > 10.0 && s < 1.1 * J.smax && std::max(std::abs(y[0]), std::abs(y[1])) < 8.0 && chi - C.cmin <= GATE;
        }
        // Jacobian of the state at the other time by y
        const Mat<6> S = state_jac(T, th, m);
        Mat<6> SA{}, D{};
        for (std::size_t i = 0; i < 6; ++i)
            for (std::size_t b = 0; b < 6; ++b)
                for (std::size_t a = b < 2 ? 0 : b; a < 6; ++a) SA[i][b] += S[i][a] * (b < 2 ? cell.ax[a][b] : L[a - 2][b - 2]);
        for (std::size_t i = 0; i < 6; ++i)
            for (std::size_t k = 0; k < 6; ++k)
                for (std::size_t b = 0; b < 6; ++b) D[i][b] += Phi[i][k] * SA[k][b];
        std::array<Vec<6>, 4> rows;
        for (std::size_t b = 0; b < 6; ++b) {
            const Vec3 p{D[0][b], D[1][b], D[2][b]}, q{D[3][b], D[4][b], D[5][b]};
            const double ds = dot(p, J.l);
            rows[0][b] = (dot(p, J.e1) - nu[0] / sa * ds) / sa / sp;
            rows[1][b] = (dot(p, J.e2) - nu[1] / sa * ds) / sa / sp;
            const double a0 = (dot(q, J.e1) - slide[0] / sa * ds) / sa, a1 = (dot(q, J.e2) - slide[1] / sa * ds) / sa;
            rows[2][b] = goal.W[0][0] * a0 + goal.W[1][0] * a1;
            rows[3][b] = goal.W[0][1] * a0 + goal.W[1][1] * a1;
        }
        Normal n;
        n.add(res1[0], rows[0]), n.add(res1[1], rows[1]), n.add(res2[0], rows[2]), n.add(res2[1], rows[3]);
        n.H[0][0] += cell.Q[0], n.H[1][0] += cell.Q[1], n.H[1][1] += cell.Q[2];
        n.g[0] += cell.G[0] + Hy[0], n.g[1] += cell.G[1] + Hy[1];
        for (std::size_t a = 2; a < 6; ++a) n.H[a][a] += 1.0, n.g[a] += y[a];
        n.mirror();
        Vec<6> scale, g, step{};
        Mat<6> H;
        for (std::size_t a = 0; a < 6; ++a) scale[a] = 1.0 / std::sqrt(n.H[a][a]);
        for (std::size_t a = 0; a < 6; ++a) {
            g[a] = clean(n.g[a] * scale[a]);
            for (std::size_t b = 0; b < 6; ++b) H[a][b] = clean(n.H[a][b] * scale[a] * scale[b]) + (a == b ? 1e-10 : 0.0);
        }
        solve(H, g, step);
        for (std::size_t a = 0; a < 6; ++a) step[a] *= -scale[a];
        const double f = std::min(1.0, 4.0 / std::max(std::max(std::abs(step[0]), std::abs(step[1])), 1e-9));
        for (std::size_t a = 0; a < 6; ++a) y[a] += step[a] * f;
    }
}

// Orbits of tracklet i that also cross the line of sight of other tracklets with the right angular rate.
//
// The partners are taken in stages of growing |dt|. In every stage the cells are halved until none is larger than CELL after the
// longest |dt| of the stage, and tested against its partners; the next stage goes on from there. This walks depth first through
// all stages. Before a cell is halved, partners are dropped that no part of it can ever reach (Reach), and the cell with the last one.
class Search {
public:
    Search(const Problem &problem, std::size_t searching, const std::vector<std::size_t> &js, std::vector<Found> &out)
        : P(problem), i(searching), C(problem.clouds[searching]), T(problem.tracks[searching]), found(out) {
        double lo = 0.0;
        for (const double hi : EDGES) {
            double most = -1.0;
            for (const std::size_t j : js) {
                const Track &J = P.tracks[j];
                const double dt = J.t - T.t;
                if (!(std::abs(dt) >= lo && std::abs(dt) < hi)) continue;
                const double middle = dot(J.o, J.l);
                partners.push_back({j, tmax.size(), dt, J.o, J.l, plus(J.o, scaled(J.l, J.smax)), J.smax, middle, dot(J.o, J.o) - middle * middle});
                most = std::max(most, std::abs(dt));
            }
            lo = hi;
            if (most >= 0.0) tmax.push_back(most);
        }
        std::sort(partners.begin(), partners.end(), [](const Partner &a, const Partner &b) { return a.dt < b.dt || (a.dt == b.dt && a.j < b.j); });
        for (std::size_t k = 0; k < partners.size(); ++k) active.push_back({k, {}});
    }

    void run() {
        if (partners.empty()) return;
        for (const Cell &x : C.cells) walk(leaf_of(T, x), 0, 0, 0);
    }

private:
    const Problem &P;
    std::size_t i;
    const Cloud &C;
    const Track &T;
    std::vector<Found> &found;
    std::vector<Partner> partners;
    std::vector<double> tmax;           // of each stage
    struct Active {
        std::size_t k;                  // in partners
        Turn turn;                      // of the parent cell at that time
    };
    std::vector<Active> active;         // a stack of lists of partners; those of the current cell are the last ones

    // The partners of x are active[first:].
    void walk(const Leaf &x, std::size_t stage, int depth, std::size_t first) {
        const Spread spread(x.m);
        bool halve[2];
        for (;; ++stage, depth = 0) {
            if (stage == tmax.size()) return;
            for (std::size_t a = 0; a < 2; ++a) halve[a] = spread(x.dr[a], x.dv[a], tmax[stage]) > CELL;
            if (halve[0] || halve[1]) break;
            test(x, spread, stage, first);
        }
        if (depth == 13) return;        // as the reference
        const std::size_t mine = active.size();
        const Kepler K(x.m);
        const Reach reach(T, x, K);
        double size = 0.0;
        for (std::size_t k = first, of = tmax.size(); k < mine; ++k) {
            const Partner &p = partners[active[k].k];
            if (p.stage < stage) continue;
            Active own = active[k];
            if (p.stage != of) size = reach.most_size(T, x, C.R[x.cell.root], spread, tmax[of = p.stage]);
            if (size < INF) {
                const Vec3 at = K.at(p.dt, own.turn);
                const Reach::Around around = reach(own.turn, p.dt);
                if (!near_line(at, p, size + around.ball)) continue;
                if (around.tube < around.ball && !tube_near_line(at, scaled(K.along(own.turn), around.turn), p, size + around.tube)) continue;
            }
            active.push_back(own);
        }
        if (active.size() > mine) halve_cell(C, x.cell, halve, [&](const Leaf &part) { walk(part, stage, depth + 1, mine); });
        active.resize(mine);
    }

    static bool near_line(const Vec3 &r, const Partner &p, double size) {
        const Vec3 d = minus(r, p.o);
        const double s = dot(d, p.l), near = clip(s, 0.0, p.smax);
        return dot(d, d) - 2.0 * s * near + near * near <= size * size;
    }

    // Whether the stretch r + u w, -1 <= u <= 1, comes within `size` of the line of sight.
    static bool tube_near_line(const Vec3 &r, const Vec3 &w, const Partner &p, double size) {
        const Vec3 d = minus(r, p.o);
        const double ww = dot(w, w), wl = dot(w, p.l), wd = dot(w, d), ld = dot(p.l, d), across = ww - wl * wl;
        // closest points of the two stretches: free u first, then s for it, then u again for the clipped s
        double u = across > 1e-12 * ww ? clip((wl * ld - wd) / across, -1.0, 1.0) : 0.0;
        const double s = clip(ld + u * wl, 0.0, p.smax);
        if (ww > 0.0) u = clip((s * wl - wd) / ww, -1.0, 1.0);
        const double s2 = clip(ld + u * wl, 0.0, p.smax);
        const Vec3 gap{d[0] + u * w[0] - s2 * p.l[0], d[1] + u * w[1] - s2 * p.l[1], d[2] + u * w[2] - s2 * p.l[2]};
        return dot(gap, gap) <= size * size;
    }

    // The line-of-sight test of a cell that is small enough for this stage.
    void test(const Leaf &x, const Spread &spread, std::size_t stage, std::size_t first) {
        bool any = false;
        for (std::size_t k = first; k < active.size() && !any; ++k) any = partners[active[k].k].stage == stage;
        if (!any) return;
        const double T_ = tmax[stage];
        const auto B = rate_steps(T, x.cell.th, C.R[x.cell.root]);
        const double body = 1.4 * (spread(x.dr[0], x.dv[0], T_) + spread(x.dr[1], x.dv[1], T_));
        const double size = std::min(body, 2.8 * CELL) + 5.0 * std::hypot(spread({}, B[0], T_), spread({}, B[1], T_)) + 3e4;
        const Kepler K(x.m);
        for (std::size_t k = first; k < active.size(); ++k) {
            const Partner &p = partners[active[k].k];
            if (p.stage != stage || !may_meet(K, size, p)) continue;
            Turn turn = active[k].turn;
            if (!near_line(K.at(p.dt, turn), p, size)) continue;
            Theta th;
            if (solve_crossing(C, x, B, P.tracks[p.j], P.goals[p.j], th)) found.push_back({double(i), double(p.j), th});
        }
    }
};

// --- joint fits ---

struct GroupFit {
    Theta th;
    std::vector<double> c;          // chi2 of each member
    Mat<6> H;
    Vec<6> g;

    double total() const { return std::accumulate(c.begin(), c.end(), 0.0); }
};

GroupFit group_eval(const Problem &P, const int64_t *mem, std::size_t g, const Theta &th) {
    GroupFit out{th, std::vector<double>(g), {}, {}};
    const Track &F = P.tracks[std::size_t(mem[0])];
    const Motion m0 = to_state(F, th);
    const Mat<6> S = state_jac(F, th, m0);
    for (std::size_t a = 0; a < g; ++a) {
        const Track &T = P.tracks[std::size_t(mem[a])];
        Motion m = m0;
        Mat<6> J = S;
        if (a) {
            Mat<6> Phi;
            const State x = propagate_state({m0.r[0], m0.r[1], m0.r[2], m0.v[0], m0.v[1], m0.v[2]}, T.t - F.t, Phi);
            m = {{x[0], x[1], x[2]}, {x[3], x[4], x[5]}};
            for (std::size_t i = 0; i < 6; ++i)
                for (std::size_t b = 0; b < 6; ++b) {
                    J[i][b] = 0.0;
                    for (std::size_t k = 0; k < 6; ++k) J[i][b] += Phi[i][k] * S[k][b];
                }
        }
        Normal n;
        const double c = short_arc(T.samples, m, [&](double res, const Vec3 &p, const Vec3 &q) { n.add(res, {p[0], p[1], p[2], q[0], q[1], q[2]}); });
        n.mirror();
        out.c[a] = std::isfinite(c) ? c : 1e30;
        for (std::size_t x = 0; x < 6; ++x) {
            Vec<6> HJ{};
            for (std::size_t i = 0; i < 6; ++i) {
                out.g[x] += J[i][x] * n.g[i];
                for (std::size_t b = 0; b < 6; ++b) HJ[b] += J[i][x] * n.H[i][b];
            }
            for (std::size_t y = 0; y < 6; ++y)
                for (std::size_t b = 0; b < 6; ++b) out.H[x][y] += HJ[b] * J[b][y];
        }
    }
    return out;
}

// Levenberg-Marquardt over all samples of a group.
GroupFit group_fit(const Problem &P, const int64_t *mem, std::size_t g, const Theta &start) {
    GroupFit now = group_eval(P, mem, g, start);
    double lam = 1e-3;
    for (int it = 0; it < 25; ++it) {
        Vec<6> s, y, step{};
        Mat<6> A;
        for (std::size_t a = 0; a < 6; ++a) s[a] = 1.0 / std::sqrt(std::max(now.H[a][a], 1e-300));
        for (std::size_t a = 0; a < 6; ++a) {
            y[a] = clean(now.g[a] * s[a]);
            for (std::size_t b = 0; b < 6; ++b) A[a][b] = clean(now.H[a][b] * s[a] * s[b]) + (a == b ? lam + 1e-13 : 0.0);
        }
        solve(A, y, step);
        for (std::size_t a = 0; a < 6; ++a) step[a] *= -s[a];
        const double f = std::min(1.0, 0.5 / std::max(std::abs(step[0]), 1e-12));
        Theta next = now.th;
        for (std::size_t a = 0; a < 6; ++a) next[a] += step[a] * f;
        next[0] = clip(next[0], 2.0, 18.0);
        GroupFit trial = group_eval(P, mem, g, next);
        const double before = now.total(), after = trial.total();
        const bool ok = after < before;
        if (ok) now = std::move(trial);
        lam = ok ? lam * 0.1 : std::max(lam * 8.0, 1e-6);
        if ((ok && before - after < 1e-3 * std::max(1.0, 0.01 * after) && lam < 1e-3) || lam > 1e6) break;
    }
    return now;
}

// log of the integral of exp(-chi2 / 2) around the fit; minus infinity when the orbit is not admissible or the data do not fit.
double score(const Problem &P, const int64_t *mem, const GroupFit &fit) {
    double dof = -6.0;
    for (std::size_t a = 0; a < fit.c.size(); ++a) {
        const double k = 2.0 * double(P.tracks[std::size_t(mem[a])].samples.size());
        dof += k;
        if (!(fit.c[a] <= k + 5.0 * std::sqrt(2.0 * k) + 12.0)) return -INF;
    }
    if (!(fit.total() <= dof + 5.0 * std::sqrt(2.0 * dof) + 16.0) || !allowed(to_state(P.tracks[std::size_t(mem[0])], fit.th), 0.0)) return -INF;
    Vec<6> s;
    Mat<6> L{};
    double out = -0.5 * fit.total() + 3.0 * std::log(2.0 * PI) + 6.0 * fit.th[0];
    for (std::size_t a = 0; a < 6; ++a) s[a] = 1.0 / std::sqrt(std::max(fit.H[a][a], 1e-300));
    for (std::size_t i = 0; i < 6; ++i)
        for (std::size_t j = 0; j <= i; ++j) {
            double x = fit.H[i][j] * s[i] * s[j] + (i == j ? 1e-14 : 0.0);
            for (std::size_t k = 0; k < j; ++k) x -= L[i][k] * L[j][k];
            if (i != j) {
                L[i][j] = x / L[j][j];
                continue;
            }
            if (!(x > 0.0)) x = 1e-16;      // rounding only: the matrix is a sum of squares
            L[i][i] = std::sqrt(x);
            out += std::log(s[i]) - std::log(L[i][i]);
        }
    return out;
}

Vec3 vec3(const double *x) { return {x[0], x[1], x[2]}; }

}  // namespace

struct bod_m4 {
    Problem p;
};

int bod_m4_new(uint64_t n, const double *tracks, const uint64_t *first_sample, const double *samples, bod_m4 **out) {
    return guarded([&] {
        auto made = std::make_unique<bod_m4>();
        for (uint64_t i = 0; i < n; ++i) {
            const double *x = tracks + 21 * i;
            Track T{x[0], vec3(x + 1), vec3(x + 4), vec3(x + 7), vec3(x + 10), vec3(x + 13), {x[16], x[17]}, x[18], x[19], x[20], {}};
            for (uint64_t k = first_sample[i]; k < first_sample[i + 1]; ++k) {
                const double *s = samples + 14 * k;
                T.samples.push_back({s[0], s[1], vec3(s + 2), vec3(s + 5), vec3(s + 8), vec3(s + 11)});
            }
            made->p.tracks.push_back(std::move(T));
        }
        *out = made.release();
    });
}

void bod_m4_free(bod_m4 *m4) { delete m4; }

int bod_m4_starts(bod_m4 *m4, uint64_t tracklet, uint64_t count, const double *states) {
    return guarded([&] {
        if (tracklet >= m4->p.tracks.size()) throw InputError("no such tracklet");
        auto &to = m4->p.tracks[std::size_t(tracklet)].states;
        to.resize(std::size_t(count));
        for (std::size_t k = 0; k < to.size(); ++k) std::copy_n(states + 6 * k, 6, to[k].begin());
    });
}

void bod_m4_reach(const bod_m4 *m4, uint64_t tracklet, const double *theta, const double *axes, double dt, double *where) {
    const Track &T = m4->p.tracks[tracklet];
    Cell x{};
    std::copy(theta, theta + 6, x.th.begin());
    for (std::size_t a = 0; a < 6; ++a) x.ax[a] = {axes[2 * a], axes[2 * a + 1]};
    const Leaf leaf = leaf_of(T, x);
    const Kepler K(leaf.m);
    const Reach reach(T, leaf, K);
    Turn turn;
    K.at(dt, turn);
    const Reach::Around around = reach(turn, dt);
    const Vec3 at = K.at(dt, turn), w = scaled(K.along(turn), around.turn);
    std::copy(at.begin(), at.end(), where);
    std::copy(w.begin(), w.end(), where + 3);
    where[6] = around.ball, where[7] = around.tube;
}

int bod_m4_describe(bod_m4 *m4, int32_t threads, bod_report report, void *context, double *summary) {
    return guarded([&] {
        Problem &P = m4->p;
        P.clouds.assign(P.tracks.size(), {});
        P.goals.assign(P.tracks.size(), {});
        for_all(P.tracks.size(), threads, report, context, [&](std::size_t i) {
            P.clouds[i] = make_cloud(P.tracks[i]);
            const Summary s = describe(P.clouds[i]);
            const double row[] = {s.single, s.blur, s.rate[0], s.rate[1], s.cov[0], s.cov[1], s.cov[2]};
            std::copy(std::begin(row), std::end(row), summary + 7 * i);
            // W W' = inverse of the covariance of the rate
            const double a = s.cov[0] + 1e-16, b = s.cov[1], c = s.cov[2] + 1e-16, det = a * c - b * b;
            const double w00 = std::sqrt(c / det), w10 = -b / det / w00;
            P.goals[i] = {s.rate, {{{w00, 0.0}, {w10, std::sqrt(a / det - w10 * w10)}}}};
        });
    });
}

int bod_m4_search(const bod_m4 *m4, const uint64_t *rank, int32_t threads, bod_report report, void *context, bod_bytes *result) {
    return guarded([&] {
        const Problem &P = m4->p;
        const std::size_t n = P.tracks.size();
        if (P.clouds.size() != n) throw InputError("bod_m4_describe comes before bod_m4_search");
        std::vector<std::size_t> by_rank(n);
        for (std::size_t i = 0; i < n; ++i) {
            if (rank[i] >= n) throw InputError("rank is not a permutation");
            by_rank[rank[i]] = i;
        }
        std::vector<std::vector<Found>> found(n);
        for_all(n, threads, report, context, [&](std::size_t k) {   // the least sharp first, as the reference
            const std::size_t i = by_rank[n - 1 - k];
            std::vector<std::size_t> js;
            for (std::size_t j = 0; j < n; ++j)
                if (rank[j] > rank[i]) js.push_back(j);
            Search(P, i, js, found[k]).run();
        });
        std::vector<uint8_t> bytes;
        for (const auto &part : found) {
            const auto *raw = reinterpret_cast<const uint8_t *>(part.data());
            bytes.insert(bytes.end(), raw, raw + part.size() * sizeof(Found));
        }
        give(bytes, result);
    });
}

int bod_m4_score(const bod_m4 *m4, uint64_t count, uint64_t members, const int64_t *member, double *theta, double *chi2, double *info, double *evidence, int32_t threads) {
    return guarded([&] {
        const Problem &P = m4->p;
        for (uint64_t k = 0; k < count * members; ++k)
            if (member[k] < 0 || uint64_t(member[k]) >= P.tracks.size()) throw InputError("no such tracklet");
        for_all(std::size_t(count), threads, nullptr, nullptr, [&](std::size_t k) {
            const int64_t *mem = member + k * members;
            Theta start;
            std::copy(theta + 6 * k, theta + 6 * k + 6, start.begin());
            const GroupFit fit = group_fit(P, mem, std::size_t(members), start);
            std::copy(fit.th.begin(), fit.th.end(), theta + 6 * k);
            chi2[k] = fit.total();
            for (std::size_t a = 0; a < 6; ++a) std::copy(fit.H[a].begin(), fit.H[a].end(), info + 36 * k + 6 * a);
            evidence[k] = score(P, mem, fit);
        });
    });
}
