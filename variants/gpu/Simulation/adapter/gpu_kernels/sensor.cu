// Sensor images on the graphics card: adapter/sensor_scene.py light() for point sources, and adapter/sensor_model.py expose() and counts().
// The light is computed as in the reference (double precision, the same table of the Gaussian). The noise has the same distribution but
// other numbers: every pixel of every image has its own counter (Philox4x32-10, Salmon et al. 2011), so an image does not depend on the batch.
// Defined by the caller: W, H, SIGMA, REACH, TABLE_MAX.
typedef unsigned int u32;
typedef unsigned long long u64;
#define FN static __device__ __forceinline__      // function
#define ME __device__ __forceinline__             // member of a struct

// ---- geometry of the sky ----
FN bool in_ball(double ax, double ay, double az, double dx, double dy, double dz, double radius) {     // the ray a + t d, t >= 0
    const double dd = dx * dx + dy * dy + dz * dz, t = fmax(-(dx * ax + dy * ay + dz * az) / fmax(dd, 1e-300), 0.0);
    const double x = ax + t * dx, y = ay + t * dy, z = az + t * dz;
    return x * x + y * y + z * z < radius * radius;
}

// stars in or next to every image, not behind the Earth or the Moon; pose: [images][3 moments][9]
extern "C" __global__ void star_flags(const double *stars, const double *light, int n, const double *pose, const double *centre, const double *moon,
                                      double f, double edge, double stretch, double earth, double moon_radius, unsigned char *flag, int images) {
    const long long i = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (i >= (long long)n * images) return;
    const int m = int(i / n), k = int(i % n);
    const double *r = pose + 27 * m + 9, *c = centre + 3 * m, *o = moon + 3 * m, x = stars[3 * k], y = stars[3 * k + 1], z = stars[3 * k + 2];
    flag[i] = 0;
    const double depth = x * r[2] + y * r[5] + z * r[8];
    if (!(depth > 0) || !(light[k] > 0)) return;
    const double u = f * (x * r[0] + y * r[3] + z * r[6]) / depth + W / 2.0, v = f * (x * r[1] + y * r[4] + z * r[7]) / depth + H / 2.0;
    if (!(u > -edge && u < W + edge && v > -edge && v < H + edge)) return;
    flag[i] = !in_ball(c[0], c[1], c[2] * stretch, x, y, z * stretch, earth) && !in_ball(c[0] - o[0], c[1] - o[1], c[2] - o[2], x, y, z, moon_radius);
}

// place at mid-exposure and motion during the exposure
extern "C" __global__ void star_places(const double *stars, const long long *at, int count, int n, const double *pose, double f, double *place) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= count) return;
    const double *d = stars + 3 * (at[i] % n);
    double u[3], v[3];
    for (int k = 0; k < 3; ++k) {
        const double *r = pose + 27 * (at[i] / n) + 9 * k, z = d[0] * r[2] + d[1] * r[5] + d[2] * r[8];
        u[k] = f * (d[0] * r[0] + d[1] * r[3] + d[2] * r[6]) / z + W / 2.0;
        v[k] = f * (d[0] * r[1] + d[1] * r[4] + d[2] * r[7]) / z + H / 2.0;
    }
    place[4 * i] = u[1]; place[4 * i + 1] = v[1]; place[4 * i + 2] = u[2] - u[0]; place[4 * i + 3] = v[2] - v[0];
}

// largest motion of the stars of an image, which decides the number of samples for all of them
extern "C" __global__ void star_motion(const double *place, const int *start, int images, double *largest) {
    const int m = blockIdx.x * blockDim.x + threadIdx.x;
    if (m >= images) return;
    double a = 0, b = 0;
    for (int i = start[m]; i < start[m + 1]; ++i) { a = fmax(a, fabs(place[4 * i + 2])); b = fmax(b, fabs(place[4 * i + 3])); }
    largest[2 * m] = a; largest[2 * m + 1] = b;
}

// ---- light of a spot in whole pixels ----
FN double cdf(const double *table, double x) {      // numpy.interp on the grid from -6 to 6 in steps of 1/2048
    if (!(x > -6.0)) return table[0];
    if (x >= 6.0) return table[TABLE_MAX];
    const double at = (x + 6.0) * 2048.0;
    const int k = int(at);
    return (table[k + 1] - table[k]) * 2048.0 * (x - (k / 2048.0 - 6.0)) + table[k];
}

FN int samples(double a, double b) { const int n = int(ceil(hypot(a, b) / (0.35 * SIGMA))); return n < 1 ? 1 : n; }

#define MOST 80         // pixels across a spot; the program refuses a wider blur
FN double spot(double *image, const double *table, double x, double y, double e, int x0, int x1, int y0, int y1) {      // pixels x0 <= x < x1; returns the light inside
    double wx[MOST], sum = 0;
    const int near = int(6 * SIGMA) + 2;
    x0 = max(x0, int(floor(x)) - near); x1 = min(x1, int(floor(x)) + near + 1); y0 = max(y0, int(floor(y)) - near); y1 = min(y1, int(floor(y)) + near + 1);
    if (x0 >= x1 || y0 >= y1) return 0;
    double last = cdf(table, (x0 - x) / SIGMA);
    for (int i = x0; i < x1; ++i) { const double next = cdf(table, (i + 1 - x) / SIGMA); wx[i - x0] = next - last; last = next; }
    last = cdf(table, (y0 - y) / SIGMA);
    for (int j = y0; j < y1; ++j) {
        const double next = cdf(table, (j + 1 - y) / SIGMA), w = (next - last) * e; last = next;
        if (w == 0) continue;
        for (int i = x0; i < x1; ++i) { const double p = w * wx[i - x0]; if (p != 0) { atomicAdd(image + (long long)j * W + i, p); sum += p; } }
    }
    return sum;
}

extern "C" __global__ void draw_stars(double *image, const double *table, const long long *at, const double *place, const double *light, const double *largest, int count, int n) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= count) return;
    const int m = int(at[i] / n);
    const double *p = place + 4 * i, a = largest[2 * m], b = largest[2 * m + 1];
    const int s = samples(a, b), half = int(ceil(REACH * SIGMA + fmax(a, b) / 2)), x0 = int(floor(p[0])) - half, y0 = int(floor(p[1])) - half;
    for (int k = 0; k < s; ++k) {
        const double t = (k + 0.5) / s - 0.5;
        spot(image + (long long)m * W * H, table, p[0] + t * p[2], p[1] + t * p[3], light[at[i] % n] / s, max(x0, 0), min(x0 + 2 * half + 1, W), max(y0, 0), min(y0 + 2 * half + 1, H));
    }
}

// target: image, u, v, electrons, streak u, streak v, diameter in px, direction to the Sun in camera axes (3). lit: its light inside the image
extern "C" __global__ void draw_targets(double *image, const double *table, const double *target, int count, double *lit) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= count) return;
    const double *t = target + 10 * i, radius = t[6] / 2;
    double *out = image + (long long)t[0] * W * H, all = 0, ca = 0, cb = 0, low_a = 2, high_a = -2, low_b = 2, high_b = -2;
    for (int j = 0; j < 64; ++j)
        for (int k = 0; k < 64; ++k) {
            const double a = (k + 0.5) * 2 / 64 - 1, b = (j + 0.5) * 2 / 64 - 1;
            if (!(a * a + b * b < 1)) continue;
            const double w = a * t[7] + b * t[8] - sqrt(1 - a * a - b * b) * t[9];
            if (w > 0) { all += w; ca += w * a; cb += w * b; low_a = fmin(low_a, a); high_a = fmax(high_a, a); low_b = fmin(low_b, b); high_b = fmax(high_b, b); }
        }
    const bool point = !(t[6] > 0.1) || !(all > 0);
    if (point) { ca = all > 0 ? ca / all : 0; cb = all > 0 ? cb / all : 0; low_a = high_a = ca; low_b = high_b = cb; }
    const int s = samples(t[4], t[5]);
    const double part = 0.5 - 0.5 / s, su = fabs(t[4]) * part, sv = fabs(t[5]) * part, reach = REACH * SIGMA;
    const int x0 = max(0, int(floor(t[1] + low_a * radius - su - reach))), x1 = min(W, int(ceil(t[1] + high_a * radius + su + reach)));
    const int y0 = max(0, int(floor(t[2] + low_b * radius - sv - reach))), y1 = min(H, int(ceil(t[2] + high_b * radius + sv + reach)));
    double sum = 0;
    for (int n = 0; n < s; ++n) {
        const double q = (n + 0.5) / s - 0.5, x = t[1] + q * t[4], y = t[2] + q * t[5];
        if (point) { sum += spot(out, table, x + ca * radius, y + cb * radius, t[3] / s, x0, x1, y0, y1); continue; }
        for (int j = 0; j < 64; ++j)
            for (int k = 0; k < 64; ++k) {
                const double a = (k + 0.5) * 2 / 64 - 1, b = (j + 0.5) * 2 / 64 - 1;
                if (!(a * a + b * b < 1)) continue;
                const double w = a * t[7] + b * t[8] - sqrt(1 - a * a - b * b) * t[9];
                if (w > 0) sum += spot(out, table, x + a * radius, y + b * radius, t[3] / s * (w / all), x0, x1, y0, y1);
            }
    }
    lit[i] = sum;
}

// ---- detector ----
struct Random {                                     // 128 random bits per call, for (seed, camera), (pixel, image, call)
    u32 key0, key1, pixel, image, call, c[4];
    ME void next() {
        c[0] = pixel; c[1] = image; c[2] = call++; c[3] = 0x42415354u;
        u32 k0 = key0, k1 = key1;
        for (int i = 0; i < 10; ++i) {
            const u64 a = (u64)0xD2511F53u * c[0], b = (u64)0xCD9E8D57u * c[2];
            const u32 x = (u32)(b >> 32) ^ c[1] ^ k0, y = (u32)(a >> 32) ^ c[3] ^ k1;
            c[1] = (u32)b; c[3] = (u32)a; c[0] = x; c[2] = y; k0 += 0x9E3779B9u; k1 += 0xBB67AE85u;
        }
    }
    ME double unit(int k) { return ((((u64)c[k] << 32 | c[k + 1]) >> 11) + 0.5) * 1.1102230246251565e-16; }     // inside (0, 1)
};

FN double poisson(double mean, Random &g) {         // g.c[0], g.c[1] are fresh
    if (mean < 30) {                                // inversion from the upper tail, where doubles are fine enough
        double u = g.unit(0), p = exp(-mean), s = p;
        int k = 0;
        while (u > s && k < 400) { ++k; p *= mean / k; s += p; }
        return k;
    }
    // transformed rejection PTRS, Hoermann 1993, as in numpy
    const double root = sqrt(mean), ln = log(mean), b = 0.931 + 2.53 * root, a = -0.059 + 0.02483 * b, inverse = 1.1239 + 1.1328 / (b - 3.4), vr = 0.9277 - 3.6224 / (b - 2);
    for (;;) {
        g.next();
        const double u = g.unit(0) - 0.5, v = g.unit(2), us = 0.5 - fabs(u), k = floor((2 * a / us + b) * u + mean + 0.43);
        if (us >= 0.07 && v <= vr) return k;
        if (k < 0 || (us < 0.013 && v > us)) continue;
        if (log(v) + log(inverse) - log(a / (us * us) + b) <= -mean + k * ln - lgamma(k + 1)) return k;
    }
}

// tail[k]: chance of more than k electrons from the sky alone, times 2^64; id: seed, camera, frame per image
extern "C" __global__ void expose(const double *light, unsigned short *counts, const u32 *id, const u64 *tail, int tails, double sky, double read, double gain, double pedestal, double top, int noise, long long pixels) {
    const long long i = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (i >= pixels) return;
    const int m = int(i / (W * H)); const double e = fmin(light[i], 1e9);
    if (!noise) { counts[i] = (unsigned short)fmin(fmax(rint(e / gain + pedestal), 0.0), top); return; }
    Random g; g.key0 = id[3 * m]; g.key1 = id[3 * m + 1]; g.image = id[3 * m + 2]; g.pixel = (u32)(i % (W * H)); g.call = 0; g.next();
    // normal: Box-Muller; the radius gets 64 bits when 32 would cut the tail
    const u32 c2 = g.c[2], c3 = g.c[3];
    float r = c2 >= 4096 ? sqrtf(-2.0f * logf(((float)c2 + 0.5f) * 2.3283064365386963e-10f)) : -1.0f;
    if (r < 0) { Random far = g; far.call = 0x80000000u; far.next(); r = (float)sqrt(-2.0 * log((c2 + (far.c[0] + 0.5) * 2.3283064365386963e-10) * 2.3283064365386963e-10)); }
    const float z = r * cospif((float)c3 * 4.6566128730773926e-10f);
    if (e == 0) {                                   // the sky alone: almost every pixel
        const u64 u = (u64)g.c[0] << 32 | g.c[1];
        int k = 0;
        while (k < tails && u < tail[k]) ++k;
        counts[i] = (unsigned short)fminf(fmaxf(rintf((k + (float)read * z) / (float)gain + (float)pedestal), 0.0f), (float)top);
        return;
    }
    counts[i] = (unsigned short)fmin(fmax(rint((poisson(e + sky, g) + read * z) / gain + pedestal), 0.0), top);
}
