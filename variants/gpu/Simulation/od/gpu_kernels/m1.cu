// M1 on the graphics card: od/star_removal.py by_both() for many images at once. A port of od/cpp/m1.cpp, which explains the steps; the
// reference is the Python program. Comparisons keep the number type of the reference, and nothing is fused, so both find the same peaks.
// Defined by the caller: W, H, HALF (half side of the pixels around a spot), BINS, FX FY CX CY SPOT GAIN FULL S2 (camera), the constants of
// od/m1.py SENSOR_DEFAULTS and od/star_removal.py under the names used there.
// Images live in slots. attitude [slot][9]; body [slot][3][5]: direction, cos(radius), cos(radius + window), those that can touch the
// image first; bodies [slot]: how many can touch it.
typedef unsigned short u16;
#define FN static __device__ __forceinline__      // function
#define ME __device__ __forceinline__             // member of a struct
#define SIDE (2 * HALF + 1)
#define PIXELS (W * H)
#define PI 3.14159265358979323846
#define FRAMES 8
#define ENOUGH 4
#define TARGET 0
#define STAR 1
#define EDGE 2
#define FIXED 3

FN double square(double x) { return x * x; }

FN void direction(const double *r, double u, double v, double *out) {
    const double x = (u - CX) / FX, y = (v - CY) / FY, n = sqrt(x * x + y * y + 1.0);
    for (int i = 0; i < 3; ++i) out[i] = (r[3 * i] * x + r[3 * i + 1] * y + r[3 * i + 2]) / n;
}

FN bool project(const double *r, const double *d, double &u, double &v) {
    const double z = d[0] * r[2] + d[1] * r[5] + d[2] * r[8];
    if (!(z > 1e-9)) return false;
    u = FX * (d[0] * r[0] + d[1] * r[3] + d[2] * r[6]) / z + CX;
    v = FY * (d[0] * r[1] + d[1] * r[4] + d[2] * r[7]) / z + CY;
    return true;
}

FN bool outside(const double *r, const double *body, int n, int at) {
    if (!n) return true;
    double d[3];
    direction(r, at % W + 0.5, at / W + 0.5, d);
    for (int i = 0; i < n; ++i)
        if (!(d[0] * body[5 * i] + d[1] * body[5 * i + 1] + d[2] * body[5 * i + 2] < body[5 * i + 3])) return false;
    return true;
}

FN double pixel_share(double offset, double at) {
    const double x = offset - at, w = 2 * SPOT * SPOT;
    return (5.0 / 18 * exp(-square(x - 0.3873) / w) + 8.0 / 18 * exp(-x * x / w) + 5.0 / 18 * exp(-square(x + 0.3873) / w)) / (sqrt(2 * PI) * SPOT);
}

FN double tolerance(double sigma_mag, double beside) { return fmax(STAR_EXCESS, pow(10.0, 0.4 * TOLERANCE_SIGMA * sigma_mag) * beside - 1); }

// ---- level and noise of the background; one block per image ----
// The histogram must fit in the 48 kB of shared memory. With more than ROOM counts a coarse one first says where the fine one must lie.
#define ROOM 8192
#define COARSE ((BINS + ROOM - 1) / ROOM)
FN void sample(int *count, const u16 *image, const double *attitude, const double *body, int bodies, int from, int width, int me, int threads) {
    for (int k = me; k < ROOM; k += threads) count[k] = 0;
    __syncthreads();
    for (int at = 7 * me; at < PIXELS; at += 7 * threads)
        if (outside(attitude, body, bodies, at)) { const int k = min((int)image[at], BINS - 1) - from; if (k >= 0 && k / width < ROOM) atomicAdd(count + k / width, 1); }
    __syncthreads();
}

FN int reach(const int *count, double want, int total, long long &sum, int k) {      // first bin whose share of all samples reaches `want`; sum: samples below it
    while (k < ROOM - 1 && double(sum + count[k]) / double(total) < want) sum += count[k++];
    return k;
}

extern "C" __global__ void background(const u16 *images, const int *slot, const double *attitude, const double *body, const int *bodies, double *level, double *noise, int *samples) {
    __shared__ int count[ROOM];
    __shared__ int total, from, below;
    const int s = slot[blockIdx.x], me = threadIdx.x, threads = blockDim.x;
    const u16 *image = images + (long long)s * PIXELS;
    const double want[3] = {0.158655, 0.5, 0.841345};
    sample(count, image, attitude + 9 * s, body + 15 * s, bodies[s], 0, COARSE, me, threads);
    if (!me) {
        total = from = below = 0;
        for (int k = 0; k < ROOM; ++k) total += count[k];
        samples[s] = total; level[s] = 0; noise[s] = 0;
        if (COARSE > 1 && total >= 1000) {
            long long sum = 0;
            const int low = reach(count, want[0], total, sum, 0);
            below = (int)sum; from = low * COARSE;
            if ((reach(count, want[2], total, sum, low) + 1) * COARSE - from > ROOM) samples[s] = -1;      // too wide: the program refuses the image
        }
    }
    __syncthreads();
    if (total < 1000) return;
    if (COARSE > 1) sample(count, image, attitude + 9 * s, body + 15 * s, bodies[s], from, 1, me, threads);
    if (me) return;
    double q[3];
    long long sum = below;
    int k = 0;
    for (int i = 0; i < 3; ++i) {
        k = reach(count, want[i], total, sum, k);
        const double before = double(sum) / double(total), share = double(sum + count[k]) / double(total);
        q[i] = double(from + k) - 0.5 + (want[i] - before) / (share - before);
    }
    level[s] = q[1]; noise[s] = fmax((q[2] - q[0]) / 2, sqrt(1.0 / 12));
}

// ---- matched filter, in the order of od/m1.py _convolve(); kernel: 2 (HALF - 1) + 1 numbers ----
extern "C" __global__ void filter_columns(const u16 *images, const int *slot, const double *level, const float *kernel, float *out, int count) {
    const long long i = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (i >= (long long)count * PIXELS) return;
    const int m = int(i / PIXELS), at = int(i % PIXELS), y = at / W, s = slot[m];
    const u16 *p = images + (long long)s * PIXELS + at;
    const float zero = (float)level[s];
    float sum = 0;
    for (int k = -(HALF - 1); k <= HALF - 1; ++k)
        if (y - k >= 0 && y - k < H) sum += kernel[k + HALF - 1] * ((float)p[-k * W] - zero);
    out[i] = sum;
}

extern "C" __global__ void filter_rows(const float *in, const float *kernel, float *out, int count) {
    const long long i = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (i >= (long long)count * PIXELS) return;
    const int x = int(i % W);
    float sum = 0;
    for (int k = -(HALF - 1); k <= HALF - 1; ++k)
        if (x - k >= 0 && x - k < W) sum += kernel[k + HALF - 1] * in[i - k];
    out[i] = sum;
}

// pixels above the noise (lit) and peaks of the filtered image; limit [image][2]: floor, least; exact: compare in single precision
extern "C" __global__ void scan(const u16 *images, const int *slot, const double *level, const float *smooth, const double *limit, const int *exact, int count, int *lit, int *peak, int *found, int room) {
    const long long i = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (i >= (long long)count * PIXELS) return;
    const int m = int(i / PIXELS), at = int(i % PIXELS), s = slot[m];
    const float signal = (float)images[(long long)s * PIXELS + at] - (float)level[s], here = smooth[i];
    const double floor_ = limit[2 * m], least = limit[2 * m + 1];
    if (exact[m] ? signal > (float)floor_ : (double)signal > floor_) { const int n = atomicAdd(found, 1); if (n < room) lit[n] = int(i); }
    if (!(exact[m] ? here > (float)least : (double)here > least)) return;
    const int x = at % W, y = at / W;
    if (y < 1 || y >= H - 1 || x < 1 || x >= W - 1) return;
    const int step[4] = {1, W - 1, W, W + 1};
    for (int k = 0; k < 4; ++k)
        if (!(here >= smooth[i + step[k]] && here > smooth[i - step[k]])) return;
    const int n = atomicAdd(found + 1, 1);
    if (n < room) peak[n] = int(i);
}

// ---- stars: rows sorted by image and v; star [row][5]: u, v, flux, excess, error; first [image + 1] ----
extern "C" __global__ void star_flags(const double *stars, int n, const int *slot, const double *attitude, const double *edge, unsigned char *flag, int images) {
    const long long i = blockIdx.x * (long long)blockDim.x + threadIdx.x;
    if (i >= (long long)n * images) return;
    const int m = int(i / n);
    double u, v;
    flag[i] = project(attitude + 9 * slot[m], stars + 3 * (i % n), u, v) && u > -edge[m] && u < W + edge[m] && v > -edge[m] && v < H + edge[m];
}

extern "C" __global__ void star_places(const double *stars, const double *flux, const long long *at, int count, int n, const int *slot, const double *attitude, double *star) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= count) return;
    const int k = int(at[i] % n);
    project(attitude + 9 * slot[at[i] / n], stars + 3 * k, star[5 * i], star[5 * i + 1]);
    star[5 * i + 2] = flux[k]; star[5 * i + 3] = 0; star[5 * i + 4] = 0;
}

FN int lower(const double *star, int a, int b, double v) {      // first row with star v >= v
    while (a < b) { const int c = (a + b) / 2; if (star[5 * c + 1] < v) a = c + 1; else b = c; }
    return a;
}

FN double starlight(const double *star, int a, int b, double u, double v) {
    const double reach = 6 * sqrt(S2);
    double sum = 0;
    for (int i = lower(star, a, b, v - reach); i < b && star[5 * i + 1] < v + reach; ++i) {
        const double d2 = square(star[5 * i] - u) + square(star[5 * i + 1] - v);
        if (d2 < 400 * S2) sum += star[5 * i + 2] * exp(-d2 / (4 * S2));
    }
    return sum;
}

struct Weight {
    double gx[SIDE], gy[SIDE], ax[SIDE], ay[SIDE];
    ME void set(double du, double dv) {
        for (int k = 0; k < SIDE; ++k) {
            ax[k] = k - HALF - du; gx[k] = exp(-ax[k] * ax[k] / (2 * S2));
            ay[k] = k - HALF - dv; gy[k] = exp(-ay[k] * ay[k] / (2 * S2));
        }
    }
    ME double scale() const {
        double x = 0, y = 0, xx = 0, yy = 0;
        for (int k = 0; k < SIDE; ++k) { x += gx[k]; y += gy[k]; xx += gx[k] * gx[k]; yy += gy[k] * gy[k]; }
        return x * y / (xx * yy);
    }
};

// light that earlier images hold in one inertial direction; used [8]: their slots, -1 for none
FN int light_at(const double *d, const int *used, const u16 *images, const double *attitude, const double *body, const int *bodies, const double *level, const double *noise, double &middle, double &sd) {
    double light[FRAMES], var = 0;
    int n = 0;
    Weight w;
    for (int f = 0; f < FRAMES; ++f) {
        const int s = used[f];
        double u, v;
        if (s < 0 || !project(attitude + 9 * s, d, u, v) || !(u > HALF + 3 && u < W - HALF - 3 && v > HALF + 3 && v < H - HALF - 3)) continue;
        bool hidden = false;
        for (int i = 0; i < 3; ++i) { const double *b = body + 15 * s + 5 * i; hidden = hidden || !(d[0] * b[0] + d[1] * b[1] + d[2] * b[2] < b[4]); }
        if (hidden) continue;
        const int x = int(floor(u)), y = int(floor(v));
        const u16 *p = images + (long long)s * PIXELS + (long long)(y - HALF) * W + x - HALF;
        w.set(u - x - 0.5, v - y - 0.5);
        double sum = 0, error = 0;
        for (int j = 0; j < SIDE; ++j, p += W) {
            double row = 0, more = 0;
            for (int i = 0; i < SIDE; ++i) { const double q = p[i] - level[s]; row += q * w.gx[i]; more += (square(noise[s]) + fmax(q, 0.0) / GAIN) * (w.gx[i] * w.gx[i]); }
            sum += row * w.gy[j]; error += more * (w.gy[j] * w.gy[j]);
        }
        const double scale = w.scale(), value = sum * scale;
        var += error * scale * scale;
        int at = n++;
        for (; at > 0 && light[at - 1] > value; --at) light[at] = light[at - 1];
        light[at] = value;
    }
    middle = n ? (light[(n - 1) / 2] + light[n / 2]) / 2 : 0;
    sd = n ? 1.2533 * sqrt(var) / n : 1e300;
    return n;
}

// star light corrected by the earlier images, and what remains of its error; used0 < 0: the catalogue alone
extern "C" __global__ void star_memory(const double *stars, const long long *at, int count, int n, const double *star, const int *first, const int *used, const double *visible, const u16 *images,
                                       const double *attitude, const double *body, const int *bodies, const double *level, const double *noise, double *out) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= count) return;
    const int m = int(at[i] / n);
    const double mag = 0.4 * log(10.0), prior = mag * SIGMA_MAG, *s = star + 5 * i;
    double *q = out + 5 * i;
    q[0] = s[0]; q[1] = s[1];
    if (used[FRAMES * m] < 0) { q[2] = s[2]; q[3] = tolerance(SIGMA_MAG, 1.0); q[4] = prior; return; }
    const double expected = fmax(starlight(star, first[m], first[m + 1], s[0], s[1]), 1e-9), known = 1 / square(prior), beside = exp(-log(BEYOND) * square(POSITION_PX) / (2 * S2));
    double light = 0, sd = 0;
    const int seen = expected > visible[m] ? light_at(stars + 3 * (at[i] % n), used + FRAMES * m, images, attitude, body, bodies, level, noise, light, sd) : 0;
    const double weight = seen >= ENOUGH ? 1 / (square(sd / expected) + square(LIGHT_ERROR)) : 0;
    q[2] = s[2] * fmax((known + weight * light / expected) / (known + weight), 0.0);
    q[4] = sqrt(1 / (known + weight));
    q[3] = tolerance(q[4] / mag, beside);
}

// lit pixels that neither the light of the catalogue nor a known body explains
extern "C" __global__ void lit_flags(const int *lit, int count, const u16 *images, const int *slot, const double *level, const double *attitude, const double *body, const int *bodies,
                                     const double *star, const int *first, unsigned char *flag, float *value) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= count) return;
    const int m = lit[i] / PIXELS, at = lit[i] % PIXELS, x = at % W, y = at / W, s = slot[m], reach = int(ceil(5 * SPOT));
    const float signal = (float)images[(long long)s * PIXELS + at] - (float)level[s];
    double light = 0;
    for (int k = lower(star, first[m], first[m + 1], y - reach); k < first[m + 1] && star[5 * k + 1] < y + reach + 1; ++k) {
        const double u = star[5 * k], v = star[5 * k + 1];
        const int px = int(floor(u)), py = int(floor(v));
        if (abs(x - px) > reach || abs(y - py) > reach || !(u > -reach && u < W + reach && v > -reach && v < H + reach)) continue;
        light += star[5 * k + 2] * pixel_share(y - py, v - py - 0.5) * pixel_share(x - px, u - px - 0.5);
    }
    flag[i] = light < 0.5f * signal && outside(attitude + 9 * s, body + 15 * s, bodies[s], at);
    value[i] = signal;
}

// ---- point sources ----
struct Spot { double u0, v0, du, dv, flux, flux_var, var; int star, blend, drop, pad; };        // u0, v0: place after the first measurement

struct Place {      // what belongs to the image of a spot
    const u16 *image;
    const double *star;
    int x, y, first, last, exact;
    double level, noise;
    ME Place(int i, const u16 *images, const int *slot, const double *level_, const double *sigma, const int *exact_, const double *star_, const int *first_) {
        const int m = i / PIXELS, at = i % PIXELS, s = slot[m];
        image = images + (long long)s * PIXELS; star = star_; x = at % W; y = at / W; first = first_[m]; last = first_[m + 1]; exact = exact_[m]; level = level_[s]; noise = sigma[m];
    }
    template <class F> ME void near(double u, double v, F use) const {      // stars that share pixels with a spot at (u, v)
        const double r = HALF + 1.0;
        for (int k = lower(star, first, last, v - r); k < last && star[5 * k + 1] < v + r; ++k) {
            const double *c = star + 5 * k;
            if (fabs(c[0] - u) < r && c[0] > -r && c[0] < W + r && c[1] > -r && c[1] < H + r) use(c);
        }
    }
    ME void load(const Spot &s, double *raw, double *window) const {
        for (int j = 0; j < SIDE; ++j)
            for (int i = 0; i < SIDE; ++i) {
                const int a = x + i - HALF, b = y + j - HALF;
                raw[j * SIDE + i] = window[j * SIDE + i] = a < 0 || b < 0 || a >= W || b >= H ? 0.0 : (double)((float)image[b * W + a] - (float)level);
            }
        if (!s.blend) return;
        const int x_ = x, y_ = y;
        near(s.u0, s.v0, [=](const double *c) {
            double sx[SIDE], sy[SIDE];
            for (int k = 0; k < SIDE; ++k) { sx[k] = pixel_share(k - HALF, c[0] - x_ - 0.5); sy[k] = pixel_share(k - HALF, c[1] - y_ - 0.5); }
            for (int j = 0; j < SIDE; ++j)
                for (int i = 0; i < SIDE; ++i) window[j * SIDE + i] -= c[2] * sy[j] * sx[i];
        });
    }
    ME void measure(Spot &s, const double *raw, const double *window, double limit) const {
        Weight w;
        for (int turn = 0; turn < 12; ++turn) {
            w.set(s.du, s.dv);
            double total = 0, mu = 0, mv = 0;
            for (int j = 0; j < SIDE; ++j) {
                double row = 0, moment = 0;
                for (int i = 0; i < SIDE; ++i) { const double p = window[j * SIDE + i] * w.gx[i]; row += p; moment += p * w.ax[i]; }
                total += row * w.gy[j]; mu += moment * w.gy[j]; mv += row * w.gy[j] * w.ay[j];
            }
            if (!(total > 0)) break;                // nothing would move any more
            s.du = fmin(fmax(s.du + 2 * mu / total, -limit), limit);
            s.dv = fmin(fmax(s.dv + 2 * mv / total, -limit), limit);
        }
        w.set(s.du, s.dv);
        const double scale = w.scale();
        double flux = 0;
        for (int j = 0; j < SIDE; ++j) { double row = 0; for (int i = 0; i < SIDE; ++i) row += window[j * SIDE + i] * w.gx[i]; flux += row * w.gy[j]; }
        s.flux = flux * scale;
        double flux_var = 0, slope_u = 0, slope_v = 0, error_u = 0, error_v = 0;
        for (int j = 0; j < SIDE; ++j) {
            const double gy = w.gy[j], gy2 = gy * gy, ay2 = w.ay[j] * w.ay[j];
            double a = 0, b = 0, c = 0, d = 0;
            for (int i = 0; i < SIDE; ++i) {
                const double gx = w.gx[i], gx2 = gx * gx, ax2 = w.ax[i] * w.ax[i], p = window[j * SIDE + i];
                const double e = exact ? fmin(1.0 / 12, square(fmax(s.flux, 0.0) * gy * gx / (2 * PI * S2))) : square(noise) + fmax(raw[j * SIDE + i], 0.0) / GAIN;
                a += e * gx2; b += e * gx2 * ax2; c += p * gx * (1 - ax2 / S2); d += p * gx;
            }
            flux_var += a * gy2; error_u += b * gy2; error_v += a * gy2 * ay2; slope_u += c * gy; slope_v += d * gy * (1 - ay2 / S2);
        }
        s.flux_var = flux_var * scale * scale;
        s.var = slope_u > 0 && slope_v > 0 ? (error_u / square(slope_u) + error_v / square(slope_v)) / 2 : 1.0;
        if (isnan(s.var)) s.var = 1.0;
    }
};

// first measurement, and what the stars say; box [n][5]: image and corners of objects with a shape
extern "C" __global__ void spots_first(const int *peak, int count, const u16 *images, const int *slot, const double *level, const double *sigma, const int *exact, const double *attitude, const double *body,
                                       const int *bodies, const double *star, const int *first, const int *box, int boxes, Spot *spot, int *blends) {
    const int n = blockIdx.x * blockDim.x + threadIdx.x;
    if (n >= count) return;
    const int m = peak[n] / PIXELS, sl = slot[m];
    const Place p(peak[n], images, slot, level, sigma, exact, star, first);
    Spot s = {};
    s.drop = !outside(attitude + 9 * sl, body + 15 * sl, bodies[sl], peak[n] % PIXELS);
    for (int k = 0; k < boxes; ++k) { const int *b = box + 5 * k; s.drop = s.drop || (b[0] == m && p.x >= b[1] - 2 && p.x < b[3] + 2 && p.y >= b[2] - 2 && p.y < b[4] + 2); }
    if (s.drop) { spot[n] = s; return; }
    double raw[SIDE * SIDE], window[SIDE * SIDE];
    p.load(s, raw, window);
    p.measure(s, raw, window, 1.5);
    s.u0 = p.x + 0.5 + s.du; s.v0 = p.y + 0.5 + s.dv;
    double expected = 0, excess = 0;
    int core = 0;
    const double u = s.u0, v = s.v0;
    double *e = &expected, *x = &excess;
    int *c0 = &core;
    p.near(u, v, [=](const double *c) {
        const double d2 = square(c[0] - u) + square(c[1] - v), share = c[2] * exp(-d2 / (4 * S2));
        if (d2 <= square(STAR_CORE_PX)) *c0 = 1;
        *e += share; *x += c[3] * share;
    });
    const double sd = sqrt(s.flux_var);
    const bool clear = s.flux - expected > fmax(DETECT_SNR * sd, excess);
    if (p.last > p.first) { s.star = (core || expected > 0.5 * s.flux) && !clear; s.blend = !s.star && expected > 0.1 * sd; }
    if (s.blend) atomicOr(blends + m, 1);
    spot[n] = s;
}

FN double read_bias(const double *at, const double *value, double x) {      // 97 places, rising
    if (isnan(x)) return x;
    if (x <= at[0]) return value[0];
    if (x >= at[96]) return value[96];
    int a = 0, b = 96;
    while (b - a > 1) { const int c = (a + b) / 2; if (at[c] <= x) a = c; else b = c; }
    return (value[a + 1] - value[a]) / (at[a + 1] - at[a]) * (x - at[a]) + value[a];
}

// second measurement where a target shares its pixels with a star; then the pull of the pixel grid, motion blur and the uncertainty
// out [spot][12]: image, u, v, flux, sigma_px, pixels, peak, x, y, kind, direction is made later, glow
extern "C" __global__ void spots_last(const int *peak, int count, const u16 *images, const int *slot, const double *level, const double *sigma, const int *exact, const double *star, const int *first, const Spot *spot,
                                      const int *blends, const double *bias, double *out) {
    const int n = blockIdx.x * blockDim.x + threadIdx.x;
    if (n >= count) return;
    const int m = peak[n] / PIXELS;
    const Place p(peak[n], images, slot, level, sigma, exact, star, first);
    Spot s = spot[n];
    double *q = out + 12 * n;
    for (int k = 0; k < 12; ++k) q[k] = 0;
    q[0] = m; q[9] = -1; q[3] = -1;
    if (s.drop) return;
    double raw[SIDE * SIDE], window[SIDE * SIDE], limit = 1.5;
    p.load(s, raw, window);
    if (blends[m]) {
        limit = 2.5;
        p.measure(s, raw, window, limit);
        if (s.blend) {
            s.star = s.flux < DETECT_SNR * sqrt(s.flux_var);
            const double u = p.x + 0.5 + s.du, v = p.y + 0.5 + s.dv, flux = fmax(s.flux, 1e-9);
            double *var = &s.var;
            p.near(s.u0, s.v0, [=](const double *c) {
                const double d2 = square(c[0] - u) + square(c[1] - v);
                *var += square(c[4] * c[2] / flux * exp(-d2 / (4 * S2))) * d2 / 2;
            });
        }
    }
    Weight w;
    w.set(s.du, s.dv);
    double total = 0, uu = 0, vv = 0, brightest = raw[0], top = window[0];
    int pixels = 0;
    for (int j = 0; j < SIDE; ++j) {
        double row = 0, second = 0;
        for (int i = 0; i < SIDE; ++i) {
            const double a = window[j * SIDE + i];
            row += a * w.gx[i]; second += a * (w.gx[i] * w.ax[i] * w.ax[i]);
            brightest = fmax(brightest, raw[j * SIDE + i]); top = fmax(top, a); pixels += a > 3 * p.noise;
        }
        total += row * w.gy[j]; uu += second * w.gy[j]; vv += row * (w.gy[j] * w.ay[j] * w.ay[j]);
    }
    if (!(total > 0)) total = 1.0 / 0.0;
    double sigma2 = s.var + square(SIGMA_FLOOR_PX) + square(brightest + p.level >= FULL - 1 ? SATURATED_PX : 0.0), blurs = 0, moved[2];
    for (int axis = 0; axis < 2; ++axis) {
        const double d = axis ? s.dv : s.du, part = d - rint(d), a = fmin(fmax((axis ? vv : uu) / total, 0.0), 0.9 * S2), a0 = read_bias(bias, bias + 194, part);
        const double blur = fmax(a * S2 / (S2 - a) - a0 * S2 / (S2 - a0), 0.0);
        blurs += blur;
        moved[axis] = d - read_bias(bias, bias + 97, part) * exp(-2 * PI * PI * blur);
    }
    sigma2 += square(SIGMA_BLUR) * blurs + square(blurs > 2.0 ? LONG_BLUR_PX : 0.0);
    const bool unsettled = fabs(s.du) >= limit || fabs(s.dv) >= limit;
    q[1] = p.x + 0.5 + moved[0]; q[2] = p.y + 0.5 + moved[1]; q[3] = s.flux; q[4] = unsettled ? 1.0 : fmin(sqrt(sigma2), 1.0); q[5] = pixels; q[6] = top; q[7] = p.x; q[8] = p.y;
    q[9] = s.star ? STAR : q[1] < 1.5 || q[2] < 1.5 || q[1] > W - 1.5 || q[2] > H - 1.5 ? EDGE : TARGET;
    q[11] = sqrt(2 * S2 * log(fmax(s.flux / (2 * PI * S2) / p.noise, 1.0))) + 1;
}

// noise peaks in the glow of a bright spot; bright: rows of the spots whose glow is wider than the filter, sorted; from [image + 1]
extern "C" __global__ void in_glow(double *out, int count, const double *bright, const int *from) {
    const int n = blockIdx.x * blockDim.x + threadIdx.x;
    if (n >= count) return;
    double *q = out + 12 * n;
    if (q[9] < 0) return;
    for (int k = from[int(q[0])]; k < from[int(q[0]) + 1]; ++k)
        if (hypot(q[1] - bright[4 * k], q[2] - bright[4 * k + 1]) < bright[4 * k + 3] && q[3] < 0.05 * bright[4 * k + 2]) { q[9] = STAR; return; }
}

// targets that are light seen before in the same inertial direction, although no star is known there
extern "C" __global__ void stands_still(double *out, int count, const int *slot, const int *used, const double *star, const int *first, const u16 *images, const double *attitude, const double *body,
                                        const int *bodies, const double *level, const double *noise) {
    const int n = blockIdx.x * blockDim.x + threadIdx.x;
    if (n >= count) return;
    double *q = out + 12 * n, d[3], light, sd;
    const int m = int(q[0]);
    if (q[9] != TARGET || used[FRAMES * m] < 0) return;
    direction(attitude + 9 * slot[m], q[1], q[2], d);
    const int seen = light_at(d, used + FRAMES * m, images, attitude, body, bodies, level, noise, light, sd);
    if (seen < ENOUGH) return;
    const double mag = 0.4 * log(10.0), beside = exp(-log(BEYOND) * square(POSITION_PX) / (2 * S2)), known = starlight(star, first[m], first[m + 1], q[1], q[2]), rest = light - known;
    const bool old = rest > SEEN_SIGMA * hypot(sd, 2 * LIGHT_ERROR * known), more = q[3] - rest > fmax(DETECT_SNR * (sd * sqrt((double)seen) / 1.2533), tolerance(LIGHT_ERROR / mag, beside) * rest);
    if (old && !more) q[9] = FIXED;
}
