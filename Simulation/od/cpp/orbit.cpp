#include "orbit.hpp"

#include <limits>

namespace {

using namespace bod;

const double SQ_MU = std::sqrt(MU);

// Stumpff functions c2 and c3.
void stumpff(double z, double &c2, double &c3) {
    if (std::abs(z) <= 0.1) {
        c2 = 0.5 - z * (1.0 / 24.0 - z * (1.0 / 720.0 - z * (1.0 / 40320.0 - z * (1.0 / 3628800.0 - z / 479001600.0))));
        c3 = 1.0 / 6.0 - z * (1.0 / 120.0 - z * (1.0 / 5040.0 - z * (1.0 / 362880.0 - z * (1.0 / 39916800.0 - z / 6227020800.0))));
    } else if (z > 0.0) {
        const double s = std::sqrt(z);
        c2 = (1.0 - std::cos(s)) / z;
        c3 = (s - std::sin(s)) / (z * s);
    } else if (z < 0.0) {
        const double s = std::min(std::sqrt(-z), 100.0);
        c2 = (std::cosh(s) - 1.0) / (-z);
        c3 = (std::sinh(s) - s) / ((-z) * s);
    } else {
        c2 = c3 = std::numeric_limits<double>::quiet_NaN();
    }
}

// Stumpff functions c4 and c5 from c2 and c3.
void stumpff_45(double z, double c2, double c3, double &c4, double &c5) {
    if (std::abs(z) <= 0.1) {
        c4 = 1.0 / 24.0 - z * (1.0 / 720.0 - z * (1.0 / 40320.0 - z * (1.0 / 3628800.0 - z * (1.0 / 479001600.0 - z / 87178291200.0))));
        c5 = 1.0 / 120.0 - z * (1.0 / 5040.0 - z * (1.0 / 362880.0 - z * (1.0 / 39916800.0 - z * (1.0 / 6227020800.0 - z / 1307674368000.0))));
    } else {
        c4 = (0.5 - c2) / z;
        c5 = (1.0 / 6.0 - c3) / z;
    }
}

// Kepler's equation in universal variables: Newton steps kept inside a bracket.
double universal_anomaly(double rn, double sigma, double alpha, double dt) {
    if (dt == 0.0) return 0.0;
    const auto equation = [&](double x, double &slope) {
        double c2, c3;
        const double z = alpha * x * x;
        stumpff(z, c2, c3);
        const double u0 = 1.0 - z * c2, u1 = x * (1.0 - z * c3), u2 = x * x * c2, u3 = x * x * x * c3;
        slope = rn * u0 + sigma * u1 + u2;
        return rn * u1 + sigma * u2 + u3 - SQ_MU * dt;
    };
    double chi = alpha > 1e-12 ? SQ_MU * alpha * dt : SQ_MU * dt / rn, slope;
    const double bound = std::max(std::abs(chi) * 4.0, SQ_MU * std::abs(dt) / rn * 4.0 + 1.0);
    double lo = dt > 0.0 ? 0.0 : -bound, hi = dt > 0.0 ? bound : 0.0;
    if (dt > 0.0)
        for (int i = 0; i < 25 && equation(hi, slope) < 0.0; ++i) hi = hi * 2.0 + 1.0;
    else
        for (int i = 0; i < 25 && equation(lo, slope) > 0.0; ++i) lo = lo * 2.0 - 1.0;
    chi = std::min(std::max(chi, lo), hi);
    for (int i = 0; i < 45; ++i) {
        const double f = equation(chi, slope);
        if (f > 0.0) hi = chi;
        if (f <= 0.0) lo = chi;
        double next = chi - (slope > 0.0 ? f / slope : 0.0);
        if (next <= lo || next >= hi || !std::isfinite(next)) next = 0.5 * (lo + hi);
        const double tolerance = 1e-13 * std::max(1.0, std::abs(next));
        const bool done = std::abs(next - chi) <= tolerance || hi - lo <= tolerance;
        chi = next;
        if (done) break;
    }
    return chi;
}

}  // namespace

bod::Vec3 bod::propagate(const State &start, double dt, std::array<Vec<6>, 3> *by_start) {
    const Vec3 r0{start[0], start[1], start[2]}, v0{start[3], start[4], start[5]};
    const double r0n = norm(r0), sigma = dot(r0, v0) / SQ_MU, alpha = 2.0 / r0n - dot(v0, v0) / MU;
    const double chi = universal_anomaly(r0n, sigma, alpha, dt);
    const double z = alpha * chi * chi;
    double c2, c3;
    stumpff(z, c2, c3);
    const double u1 = chi * (1.0 - z * c3), u2 = chi * chi * c2;
    const double f = 1.0 - u2 / r0n, g = (r0n * u1 + sigma * u2) / SQ_MU;
    const Vec3 r1 = plus(scaled(r0, f), scaled(v0, g));
    if (!by_start) return r1;

    // Chain rule through alpha and chi, as in od/orbit.py; the names read d<what>_d<by>.
    const double r1n = norm(r1);
    double c4, c5;
    stumpff_45(z, c2, c3, c4, c5);
    const double chi2 = chi * chi, u3 = chi2 * chi * c3, u4 = chi2 * chi2 * c4, u5 = chi2 * chi2 * chi * c5;
    const double dF_dalpha = 0.5 * (r0n * (u3 - chi * u2) + sigma * (2.0 * u4 - chi * u3) + (3.0 * u5 - chi * u4));
    const double du2_dalpha = 0.5 * (2.0 * u4 - chi * u3), du1_dalpha = 0.5 * (u3 - chi * u2);
    const double u0 = 1.0 - z * c2;
    Vec<6> df, dg;
    for (int k = 0; k < 3; ++k) {
        const double r0hat = r0[k] / r0n, dalpha_dr = -2.0 * r0[k] / (r0n * r0n * r0n), dalpha_dv = -2.0 * v0[k] / MU;
        const double dchi_dr = -(u1 * r0hat + u2 * (v0[k] / SQ_MU) + dF_dalpha * dalpha_dr) / r1n;
        const double dchi_dv = -(u2 * (r0[k] / SQ_MU) + dF_dalpha * dalpha_dv) / r1n;
        const double du2_dr = u1 * dchi_dr + du2_dalpha * dalpha_dr, du2_dv = u1 * dchi_dv + du2_dalpha * dalpha_dv;
        const double du1_dr = u0 * dchi_dr + du1_dalpha * dalpha_dr, du1_dv = u0 * dchi_dv + du1_dalpha * dalpha_dv;
        df[k] = -du2_dr / r0n + u2 / (r0n * r0n) * r0hat;
        df[k + 3] = -du2_dv / r0n;
        dg[k] = (u1 * r0hat + r0n * du1_dr + (v0[k] / SQ_MU) * u2 + sigma * du2_dr) / SQ_MU;
        dg[k + 3] = (r0n * du1_dv + (r0[k] / SQ_MU) * u2 + sigma * du2_dv) / SQ_MU;
    }
    for (int i = 0; i < 3; ++i)
        for (int j = 0; j < 6; ++j) (*by_start)[i][j] = r0[i] * df[j] + v0[i] * dg[j] + (j == i ? f : j == i + 3 ? g : 0.0);
    return r1;
}

double bod::perigee(const State &x) {
    const Vec3 r{x[0], x[1], x[2]}, v{x[3], x[4], x[5]};
    const double hn = norm(cross(r, v)), a = dot(v, v) - MU / norm(r), b = dot(r, v);
    const double e = norm(over(minus(scaled(r, a), scaled(v, b)), MU));
    return hn * hn / MU / std::max(1.0 + e, 1e-12);
}
