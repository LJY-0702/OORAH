// Least squares of orbits against directions on the graphics card: od/fit.py residuals() and fit_states() with od/orbit.py propagate(), one state
// per thread. A port of od/cpp/orbit.cpp and od/cpp/m3.cpp, which are checked against the Python reference.
// sight [n][14]: time after the epoch, observer (3), direction (3), its tangent axes (3 + 3), sigma. Defined by the caller: MU, EARTH_RADIUS.
#define FN static __device__ __forceinline__
#define SIGHT 14
#define SQ_MU 19964980.385665298      // sqrt(MU)

FN double dot(const double *a, const double *b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

FN void stumpff(double z, double &c2, double &c3) {
    if (fabs(z) <= 0.1) {
        c2 = 0.5 - z * (1.0 / 24.0 - z * (1.0 / 720.0 - z * (1.0 / 40320.0 - z * (1.0 / 3628800.0 - z / 479001600.0))));
        c3 = 1.0 / 6.0 - z * (1.0 / 120.0 - z * (1.0 / 5040.0 - z * (1.0 / 362880.0 - z * (1.0 / 39916800.0 - z / 6227020800.0))));
    } else if (z > 0.0) {
        const double s = sqrt(z);
        double sn, cs;
        sincos(s, &sn, &cs);
        c2 = (1.0 - cs) / z; c3 = (s - sn) / (z * s);
    } else if (z < 0.0) {
        const double s = fmin(sqrt(-z), 100.0);
        c2 = (cosh(s) - 1.0) / (-z); c3 = (sinh(s) - s) / ((-z) * s);
    } else c2 = c3 = z;                 // not a number
}

FN double equation(double x, double rn, double sigma, double alpha, double dt, double &slope) {
    double c2, c3;
    const double z = alpha * x * x;
    stumpff(z, c2, c3);
    const double u0 = 1.0 - z * c2, u1 = x * (1.0 - z * c3), u2 = x * x * c2, u3 = x * x * x * c3;
    slope = rn * u0 + sigma * u1 + u2;
    return rn * u1 + sigma * u2 + u3 - SQ_MU * dt;
}

FN double universal_anomaly(double rn, double sigma, double alpha, double dt) {
    if (dt == 0.0) return 0.0;
    double chi = alpha > 1e-12 ? SQ_MU * alpha * dt : SQ_MU * dt / rn, slope;
    const double bound = fmax(fabs(chi) * 4.0, SQ_MU * fabs(dt) / rn * 4.0 + 1.0);
    double lo = dt > 0.0 ? 0.0 : -bound, hi = dt > 0.0 ? bound : 0.0;
    if (dt > 0.0) for (int i = 0; i < 25 && equation(hi, rn, sigma, alpha, dt, slope) < 0.0; ++i) hi = hi * 2.0 + 1.0;
    else for (int i = 0; i < 25 && equation(lo, rn, sigma, alpha, dt, slope) > 0.0; ++i) lo = lo * 2.0 - 1.0;
    chi = fmin(fmax(chi, lo), hi);
    for (int i = 0; i < 45; ++i) {
        const double f = equation(chi, rn, sigma, alpha, dt, slope);
        if (f > 0.0) hi = chi;
        if (f <= 0.0) lo = chi;
        double next = chi - (slope > 0.0 ? f / slope : 0.0);
        if (next <= lo || next >= hi || !isfinite(next)) next = 0.5 * (lo + hi);
        const double tolerance = 1e-13 * fmax(1.0, fabs(next));
        const bool done = fabs(next - chi) <= tolerance || hi - lo <= tolerance;
        chi = next;
        if (done) break;
    }
    return chi;
}

// position r1 after dt; with by_start also its derivatives (3 x 6)
FN void propagate(const double *x, double dt, double *r1, double *by_start) {
    const double *r0 = x, *v0 = x + 3, r0n = sqrt(dot(r0, r0)), sigma = dot(r0, v0) / SQ_MU, alpha = 2.0 / r0n - dot(v0, v0) / MU;
    const double chi = universal_anomaly(r0n, sigma, alpha, dt), z = alpha * chi * chi;
    double c2, c3;
    stumpff(z, c2, c3);
    const double u1 = chi * (1.0 - z * c3), u2 = chi * chi * c2, f = 1.0 - u2 / r0n, g = (r0n * u1 + sigma * u2) / SQ_MU;
    for (int i = 0; i < 3; ++i) r1[i] = r0[i] * f + v0[i] * g;
    if (!by_start) return;
    const double r1n = sqrt(dot(r1, r1));
    double c4, c5;
    if (fabs(z) <= 0.1) {
        c4 = 1.0 / 24.0 - z * (1.0 / 720.0 - z * (1.0 / 40320.0 - z * (1.0 / 3628800.0 - z * (1.0 / 479001600.0 - z / 87178291200.0))));
        c5 = 1.0 / 120.0 - z * (1.0 / 5040.0 - z * (1.0 / 362880.0 - z * (1.0 / 39916800.0 - z * (1.0 / 6227020800.0 - z / 1307674368000.0))));
    } else { c4 = (0.5 - c2) / z; c5 = (1.0 / 6.0 - c3) / z; }
    const double chi2 = chi * chi, u3 = chi2 * chi * c3, u4 = chi2 * chi2 * c4, u5 = chi2 * chi2 * chi * c5, u0 = 1.0 - z * c2;
    const double dF_dalpha = 0.5 * (r0n * (u3 - chi * u2) + sigma * (2.0 * u4 - chi * u3) + (3.0 * u5 - chi * u4));
    const double du2_dalpha = 0.5 * (2.0 * u4 - chi * u3), du1_dalpha = 0.5 * (u3 - chi * u2);
    double df[6], dg[6];
    for (int k = 0; k < 3; ++k) {
        const double r0hat = r0[k] / r0n, dalpha_dr = -2.0 * r0[k] / (r0n * r0n * r0n), dalpha_dv = -2.0 * v0[k] / MU;
        const double dchi_dr = -(u1 * r0hat + u2 * (v0[k] / SQ_MU) + dF_dalpha * dalpha_dr) / r1n, dchi_dv = -(u2 * (r0[k] / SQ_MU) + dF_dalpha * dalpha_dv) / r1n;
        const double du2_dr = u1 * dchi_dr + du2_dalpha * dalpha_dr, du2_dv = u1 * dchi_dv + du2_dalpha * dalpha_dv;
        const double du1_dr = u0 * dchi_dr + du1_dalpha * dalpha_dr, du1_dv = u0 * dchi_dv + du1_dalpha * dalpha_dv;
        df[k] = -du2_dr / r0n + u2 / (r0n * r0n) * r0hat; df[k + 3] = -du2_dv / r0n;
        dg[k] = (u1 * r0hat + r0n * du1_dr + (v0[k] / SQ_MU) * u2 + sigma * du2_dr) / SQ_MU; dg[k + 3] = (r0n * du1_dv + (r0[k] / SQ_MU) * u2 + sigma * du2_dv) / SQ_MU;
    }
    for (int i = 0; i < 3; ++i)
        for (int j = 0; j < 6; ++j) by_start[6 * i + j] = r0[i] * df[j] + v0[i] * dg[j] + (j == i ? f : j == i + 3 ? g : 0.0);
}

// chi2 of a state; with info also the information matrix and the gradient
__device__ __noinline__ double residuals(const double *x, const double *sight, int count, double *info, double *grad) {
    double chi2 = 0.0, by_start[18];
    bool valid = true;
    if (info) { for (int i = 0; i < 36; ++i) info[i] = 0; for (int i = 0; i < 6; ++i) grad[i] = 0; }
    for (int m = 0; m < count; ++m) {
        const double *z = sight + SIGHT * m, *u = z + 4, sigma = z[13];
        double r[3], los[3];
        propagate(x, z[0], r, info ? by_start : nullptr);
        for (int i = 0; i < 3; ++i) los[i] = r[i] - z[1 + i];
        double dist = sqrt(dot(los, los));
        const bool apart = dist > 1.0;
        valid = valid && apart && isfinite(r[0]) && isfinite(r[1]) && isfinite(r[2]);
        if (!apart) dist = 1.0;
        for (int i = 0; i < 3; ++i) los[i] /= dist;
        double c[2] = {dot(los, z + 7), dot(los, z + 10)};
        if (dot(los, u) <= 0.0) {       // behind: the full angle, so that chi2 keeps growing away from the measurement
            const double d[3] = {los[0] - u[0], los[1] - u[1], los[2] - u[2]}, angle = 2.0 * asin(fmin(fmax(0.5 * sqrt(dot(d, d)), 0.0), 1.0)), size = fmax(sqrt(c[0] * c[0] + c[1] * c[1]), 1e-12);
            c[0] = c[0] / size * angle; c[1] = c[1] / size * angle;
        }
        for (int a = 0; a < 2; ++a) {
            double weighted = c[a] * (1.0 / sigma);
            if (!isfinite(weighted)) weighted = 1e12;
            chi2 += weighted * weighted;
            if (!info) continue;
            const double *e = z + 7 + 3 * a;
            double w[3], row[6];
            for (int i = 0; i < 3; ++i) w[i] = (e[i] - los[i] * c[a]) / (dist * sigma);
            for (int j = 0; j < 6; ++j) { row[j] = w[0] * by_start[j] + w[1] * by_start[6 + j] + w[2] * by_start[12 + j]; if (!isfinite(row[j])) row[j] = 0; }
            for (int i = 0; i < 6; ++i) { grad[i] += row[i] * weighted; for (int j = 0; j <= i; ++j) info[6 * i + j] += row[i] * row[j]; }
        }
    }
    if (info) for (int i = 0; i < 6; ++i) for (int j = 0; j < i; ++j) info[6 * j + i] = info[6 * i + j];
    return valid ? chi2 : 1e30;
}

// a x = b by elimination with row exchanges; not a number when a is singular
FN void solve(double *a, double *b, double *x) {
    for (int k = 0; k < 6; ++k) {
        int p = k;
        for (int i = k + 1; i < 6; ++i) if (fabs(a[6 * i + k]) > fabs(a[6 * p + k])) p = i;
        if (p != k) { for (int j = 0; j < 6; ++j) { const double t = a[6 * p + j]; a[6 * p + j] = a[6 * k + j]; a[6 * k + j] = t; } const double t = b[p]; b[p] = b[k]; b[k] = t; }
        for (int i = k + 1; i < 6; ++i) { const double f = a[6 * i + k] / a[6 * k + k]; for (int j = k + 1; j < 6; ++j) a[6 * i + j] -= f * a[6 * k + j]; b[i] -= f * b[k]; }
    }
    for (int k = 5; k >= 0; --k) { double s = b[k]; for (int j = k + 1; j < 6; ++j) s -= a[6 * k + j] * x[j]; x[k] = s / a[6 * k + k]; }
}

// first, number: the sightings of a state; rule [state][3]: largest number of steps, damping, smallest damping. No steps: only chi2
extern "C" __global__ void fit_states(double *state, double *chi2_out, double *info_out, const int *first, const int *number, const double *rule, const double *sight, int from, int count) {
    const int k = from + blockIdx.x * blockDim.x + threadIdx.x;
    if (k >= from + count) return;
    const double *s = sight + (long long)first[k] * SIGHT, scale[6] = {1e5, 1e5, 1e5, 1e3, 1e3, 1e3}, least = rule[3 * k + 2];
    const int n = number[k], steps = int(rule[3 * k]);
    double x[6], info[36], grad[6], lam = rule[3 * k + 1];
    for (int i = 0; i < 6; ++i) x[i] = state[6 * k + i];
    if (!steps) { chi2_out[k] = residuals(x, s, n, nullptr, nullptr); return; }
    double chi2 = residuals(x, s, n, info, grad);
    for (int round = 0; round < steps; ++round) {
        double a[36], b[6], step[6], next[6];
        for (int i = 0; i < 6; ++i) { b[i] = -grad[i] * scale[i]; for (int j = 0; j < 6; ++j) a[6 * i + j] = info[6 * i + j] * scale[i] * scale[j]; a[7 * i] += lam; }
        solve(a, b, step);
        for (int i = 0; i < 6; ++i) step[i] *= scale[i];
        const double shorten = fmin(1.0, 0.3 * sqrt(dot(x, x)) / fmax(sqrt(dot(step, step)), 1e-12));
        for (int i = 0; i < 6; ++i) next[i] = x[i] + step[i] * shorten;
        const double rn = sqrt(dot(next, next));
        const bool sane = rn > 0.5 * EARTH_RADIUS && rn < 1e10 && sqrt(dot(next + 3, next + 3)) < 5e5;
        const double next_chi2 = sane ? residuals(next, s, n, nullptr, nullptr) : 1e30;
        if (next_chi2 < chi2) {
            const double gain = chi2 - next_chi2;
            for (int i = 0; i < 6; ++i) x[i] = next[i];
            residuals(x, s, n, info, grad);
            chi2 = next_chi2; lam = fmax(lam * 0.1, least);
            if (gain <= 1e-4 && lam <= 10.0 * least) break;
        } else { lam *= 6.0; if (!(lam <= 1e10)) break; }
    }
    for (int i = 0; i < 6; ++i) state[6 * k + i] = x[i];
    for (int i = 0; i < 36; ++i) info_out[36LL * k + i] = info[i];
    chi2_out[k] = chi2;
}
