// The pair search of M4 on the graphics card: od/m4.py Cloud.refine() and the line-of-sight test of _search(), formula by formula, in double
// precision. od/m4.py explains the method and stays the reference.
// frame: o, vo, l, e1, e2 of the tracklet (15 numbers). A cell: theta (6), ax (6 x 2), c, G (2), Q (2 x 2); its root is the cell that M4 made
// before refining, which holds the covariance C4 (4 x 4) for all its parts.
// Defined by the caller: MU, CELL, MIN_PERIGEE, V_INF.
#define FN static __device__ __forceinline__
#define CELL_ROW 25
#define ORBIT_ROW 42
#define PI 3.14159265358979323846

FN double dot(const double *a, const double *b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

FN void to_state(const double *f, const double *th, double *r, double *v) {
    const double *o = f, *vo = f + 3, *l = f + 6, *e1 = f + 9, *e2 = f + 12, rho = exp(th[0]);
    for (int i = 0; i < 3; ++i) {
        r[i] = o[i] + rho * (l[i] + th[2] * e1[i] + th[3] * e2[i]);
        v[i] = vo[i] + rho * (th[1] * l[i] + th[4] * e1[i] + th[5] * e2[i]);
    }
}

// size after |dt| = T of the state difference (dr, dv)
FN double spread(const double *r, const double *v, const double *dr, const double *dv, double T) {
    const double rn = sqrt(dot(r, r)), a_inv = 2 / rn - dot(v, v) / MU, a = fmax(a_inv, 0.0), n = sqrt(MU) * pow(a, 1.5), dvn = sqrt(dot(dv, dv));
    const double dE = fabs(dot(v, dv) + MU / (rn * rn * rn) * dot(r, dr)), drift = 3 * sqrt(a / MU) * dE / fmax(a_inv, 1e-9) * T, free = fmin(T, 1 / fmax(n, 1e-9));
    return sqrt(dot(dr, dr)) + 1.5 * dvn * free + (a_inv > 0 ? fmin(drift, dvn * T * 6) : 0.0);
}

// state change (dr, dv) for a change x of theta
FN void change(const double *f, const double *th, const double *r, const double *v, const double *x, double *dr, double *dv) {
    const double *o = f, *vo = f + 3, *l = f + 6, *e1 = f + 9, *e2 = f + 12, rho = exp(th[0]);
    for (int i = 0; i < 3; ++i) {
        dr[i] = (r[i] - o[i]) * x[0] + rho * e1[i] * x[2] + rho * e2[i] * x[3];
        dv[i] = (v[i] - vo[i]) * x[0] + rho * l[i] * x[1] + rho * e1[i] * x[4] + rho * e2[i] * x[5];
    }
}

FN void axis(const double *cell, int a, double *x) { for (int i = 0; i < 6; ++i) x[i] = cell[6 + 2 * i + a]; }

// bit a: the cell is larger than CELL along its axis a
extern "C" __global__ void too_large(const double *cells, int count, const double *frame, double tmax, unsigned char *flag) {
    const int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k >= count) return;
    const double *cell = cells + (long long)k * CELL_ROW;
    double r[3], v[3], x[6], dr[3], dv[3];
    to_state(frame, cell, r, v);
    flag[k] = 0;
    for (int a = 0; a < 2; ++a) { axis(cell, a, x); change(frame, cell, r, v, x, dr, dv); if (spread(r, v, dr, dv, tmax) > CELL) flag[k] |= 1 << a; }
}

FN bool allowed(const double *r, const double *v, double slack) {
    const double rn = sqrt(dot(r, r)), en = 0.5 * dot(v, v) - MU / rn, x = r[1] * v[2] - r[2] * v[1], y = r[2] * v[0] - r[0] * v[2], z = r[0] * v[1] - r[1] * v[0];
    const double h2 = x * x + y * y + z * z, e = sqrt(fmax(0.0, 1 + 2 * en * h2 / (MU * MU)));
    return h2 / (MU * (1 + e)) >= MIN_PERIGEE - slack && en <= 0.5 * V_INF * V_INF && rn >= MIN_PERIGEE;
}

FN double clip(double x, double h) { return fmin(fmax(x, -h), h); }

FN double box_min(double c, const double *g, const double *Q, double h) {
    const double a = fmax(Q[0], 1e-300), b = fmax(Q[3], 1e-300), k = Q[1];
    double best = 1.0 / 0.0;
    for (int s = -1; s < 2; ++s) {
        double x = s * h, y = 0;
        for (int i = 0; i < 12; ++i) { y = clip(-(g[1] + k * x) / b, h); x = clip(-(g[0] + k * y) / a, h); }
        best = fmin(best, c + 2 * (g[0] * x + g[1] * y) + a * x * x + 2 * k * x * y + b * y * y);
    }
    return best;
}

// The parts of the cells todo[] (row, flag): part p = 0..3 is the side (-1, -1), (-1, 1), (1, -1), (1, 1), in rows p * count + k. keep: it can hold an orbit
extern "C" __global__ void split(const double *cells, const long long *todo, const unsigned char *flag, int count, const double *frame, double limit, double *parts, unsigned char *keep) {
    const long long n = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (n >= 4LL * count) return;
    const int k = int(n % count), p = int(n / count), side[2] = {p < 2 ? -1 : 1, p % 2 ? 1 : -1};
    const double *cell = cells + todo[k] * CELL_ROW, *ax = cell + 6, *G = cell + 19, *Q = cell + 21;
    double *out = parts + n * CELL_ROW, d[2], f[2];
    const bool s[2] = {(flag[todo[k]] & 1) != 0, (flag[todo[k]] & 2) != 0};
    keep[n] = 0;
    if (!((s[0] || side[0] == 1) && (s[1] || side[1] == 1))) return;
    for (int a = 0; a < 2; ++a) { f[a] = s[a] ? 0.5 : 1.0; d[a] = (s[a] ? 0.5 : 0.0) * side[a]; }
    const double Gd[2] = {G[0] + (Q[0] * d[0] + Q[1] * d[1]), G[1] + (Q[2] * d[0] + Q[3] * d[1])};
    for (int i = 0; i < 6; ++i) { out[i] = cell[i] + (ax[2 * i] * d[0] + ax[2 * i + 1] * d[1]); out[6 + 2 * i] = ax[2 * i] * f[0]; out[7 + 2 * i] = ax[2 * i + 1] * f[1]; }
    out[18] = cell[18] + ((G[0] + Gd[0]) * d[0] + (G[1] + Gd[1]) * d[1]);
    out[19] = Gd[0] * f[0]; out[20] = Gd[1] * f[1];
    for (int a = 0; a < 2; ++a) for (int b = 0; b < 2; ++b) out[21 + 2 * a + b] = Q[2 * a + b] * f[a] * f[b];
    if (!(box_min(out[18], out + 19, out + 21, 1.3) <= limit)) return;
    for (int a = -1; a < 2 && !keep[n]; ++a)
        for (int b = -1; b < 2 && !keep[n]; ++b) {
            double th[6], r[3], v[3];
            for (int i = 0; i < 6; ++i) th[i] = out[i] + (out[6 + 2 * i] * a + out[7 + 2 * i] * b);
            to_state(frame, th, r, v);
            if (allowed(r, v, 5e4)) keep[n] = 1;
        }
}

// Everything about a cell that the test and the solution need, ORBIT_ROW numbers:
// 0 size, 1 ellipse, 2 mean motion, 3 e, 4 M, 5 P (3), 8 Q (3), 11 r, 14 v, 17 A (6 x 2), 29 B (6 x 2)
extern "C" __global__ void prepare(const double *cells, const int *root, const double *C4, int count, const double *frame, double tmax, double *orbit) {
    const int k = blockIdx.x * blockDim.x + threadIdx.x;
    if (k >= count) return;
    const double *cell = cells + (long long)k * CELL_ROW, *C = C4 + 16LL * root[k];
    double *q = orbit + (long long)k * ORBIT_ROW, r[3], v[3], x[6], dr[3], dv[3], size[4];
    to_state(frame, cell, r, v);
    const double l00 = sqrt(C[10] + 1e-30), l10 = C[14] / l00, l11 = sqrt(C[15] + 1e-30 - l10 * l10);        // Cholesky factor of the covariance of the two rates
    for (int a = 0; a < 4; ++a) {
        if (a < 2) axis(cell, a, x);
        else { for (int i = 0; i < 4; ++i) x[i] = 0; x[4] = a == 2 ? l00 : 0; x[5] = a == 2 ? l10 : l11; }
        change(frame, cell, r, v, x, dr, dv);
        size[a] = spread(r, v, dr, dv, tmax);
        for (int i = 0; i < 3; ++i) { q[17 + 12 * (a / 2) + 2 * i + a % 2] = dr[i]; q[23 + 12 * (a / 2) + 2 * i + a % 2] = dv[i]; }
    }
    q[0] = fmin(1.4 * (size[0] + size[1]), 2.8 * CELL) + 5 * hypot(size[2], size[3]) + 3e4;
    for (int i = 0; i < 3; ++i) { q[11 + i] = r[i]; q[14 + i] = v[i]; }
    // od/m4.py Kepler.__init__()
    const double rn = sqrt(dot(r, r)), v2 = dot(v, v), rv = dot(r, v);
    double ai = 2 / rn - v2 / MU, ev[3], P[3], Q[3];
    if (fabs(ai) < 1e-10) ai = 1e-10;
    const double a = 1 / ai;
    for (int i = 0; i < 3; ++i) ev[i] = (v2 / MU - 1 / rn) * r[i] - (rv / MU) * v[i];
    const double e = fmax(sqrt(dot(ev, ev)), 1e-6), h[3] = {r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0]}, hn = sqrt(dot(h, h));
    for (int i = 0; i < 3; ++i) P[i] = e > 1e-6 ? ev[i] / e : r[i] / rn;
    for (int i = 0; i < 3; ++i) { const int j = (i + 1) % 3, m = (i + 2) % 3; Q[i] = h[j] / hn * P[m] - h[m] / hn * P[j]; }
    const double X = dot(r, P), Y = dot(r, Q), b = sqrt(fabs(1 - e * e)) * fabs(a), E = atan2(Y / b, X / a + e), F = asinh(Y / b);
    q[1] = a > 0; q[2] = sqrt(MU / (fabs(a) * fabs(a) * fabs(a))); q[3] = e; q[4] = a > 0 ? E - e * sin(E) : e * sinh(F) - F;
    for (int i = 0; i < 3; ++i) { q[5 + i] = P[i] * a; q[8 + i] = Q[i] * b; }
}

// Cells whose surface can cross the line of sight of a tracklet. track [n][8]: dt, position of the observer, direction, range to the end of the line.
// hit: cell * tracks + track, in any order; found: how many there are, also when there is no room for all
extern "C" __global__ void crossings(const double *orbit, int count, const double *track, int tracks, long long *hit, int room, int *found) {
    const long long n = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (n >= (long long)count * tracks) return;
    const double *q = orbit + n / tracks * ORBIT_ROW, *t = track + 8 * (n % tracks), e = q[3];
    double m = q[4] + q[2] * t[0], x, y;
    if (q[1] != 0) {
        m = m + PI; m = m - 2 * PI * floor(m / (2 * PI)) - PI;
        double E = m + e * sin(m) / fmax(1 - sin(fabs(m) + e) + sin(fabs(m)), 0.2), sn, cs;
        for (int i = 0; i < 4; ++i) { sincos(E, &sn, &cs); E -= (E - e * sn - m) / (1 - e * cs); }
        sincos(E, &y, &x);
    } else {
        double E = asinh(m / e);
        for (int i = 0; i < 6; ++i) { const double sn = sinh(E), cs = cosh(E); E -= clip((e * sn - E - m) / fmax(e * cs - 1, 1e-3), 1.5); E = clip(E, 40.0); }
        y = sinh(E); x = cosh(E);
    }
    double d[3];
    for (int i = 0; i < 3; ++i) d[i] = (x - e) * q[5 + i] + y * q[8 + i] - t[1 + i];
    const double s = dot(d, t + 4), near = fmin(fmax(s, 0.0), t[7]);
    if (dot(d, d) - 2 * s * near + near * near <= q[0] * q[0]) { const int i = atomicAdd(found, 1); if (i < room) hit[i] = n; }
}
