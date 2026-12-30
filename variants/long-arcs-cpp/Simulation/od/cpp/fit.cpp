#include "fit.hpp"

#include <algorithm>

namespace {

using namespace bod;

constexpr Vec<6> SCALE{1e5, 1e5, 1e5, 1e3, 1e3, 1e3};
constexpr Vec<6> PRIOR{2e6, 2e6, 2e6, 5e3, 5e3, 5e3};
constexpr double SETTLED = 1e-6;    // chi2 above the minimum, by the linear model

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

}  // namespace

double bod::residuals(const State &x, double epoch, const Sightings &s, std::vector<double> *res, std::vector<Vec<6>> *jac) {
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

Fitted bod::fit_state(State x, double epoch, const Sightings &s, int max_iter, double damping, double min_damping, bool polish) {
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
        }
        const auto damped = [&](double by) {
            Mat<6> b = a;
            Vec<6> y;
            for (int i = 0; i < 6; ++i) b[i][i] += by;
            return solve(b, g, y) ? y : solve_singular(b, g);
        };
        if (polish) {
            const Vec<6> full = damped(min_damping);
            double drop = 0.0;
            for (int i = 0; i < 6; ++i) drop += g[i] * full[i];
            if (drop >= 0.0 && drop <= SETTLED) {
                for (int i = 0; i < 6; ++i) x[i] += full[i] * SCALE[i];
                chi2 = residuals(x, epoch, s, &res, &jac);
                break;
            }
        }
        step = damped(lam);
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

Mat<6> bod::covariance(Mat<6> info) {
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
