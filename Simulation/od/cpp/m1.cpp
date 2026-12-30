// M1: one linear sensor image -> light spots, with stars removed by the catalogue and by earlier images of the same camera.
//
// The same method as od/star_removal.py by_both(), which calls od/m1.py detect_sensor(); the reasons for every step and constant
// are there. tools/verify_m1_native.py compares the two and the constants. Comparisons keep the number type of the reference
// (its images are single precision), so that both decide the same at a threshold.
#include <algorithm>
#include <cmath>
#include <cstring>
#include <limits>
#include <memory>
#include <numeric>
#include <vector>

#include "common.hpp"

namespace {

constexpr double PI = 3.14159265358979323846;

// od/m1.py SENSOR_DEFAULTS and DEFAULTS
constexpr double DETECT_SNR = 5.0, STAR_CORE_PX = 1.2, SATURATED_PX = 0.05, EXTRA_LENGTH_PX = 4.0, SIGMA_FLOOR_PX = 0.007,
                 SIGMA_BLUR = 0.01, LONG_BLUR_PX = 0.3, LEAST_EXCESS = 0.3;
constexpr double RESOLVED_PX = 6, JOIN_GAP = 0.5, SIGMA_POINT_PX = 0.41, SIGMA_EXTENT = 0.12;
// od/star_removal.py
constexpr double SIGMA_MAG = 0.2, TOLERANCE_SIGMA = 4.0, STEP_S = 1.0, POSITION_PX = 0.2, BEYOND = 1e-4, LIGHT_ERROR = 0.05, SEEN_SIGMA = 3.0;
constexpr int FRAMES = 8;

constexpr int ENOUGH = FRAMES / 2;              // earlier images that decide whether a light stands still
constexpr double MEDIAN_ERROR = 1.2533;         // standard deviation of a median, in units of that of the mean
constexpr int64_t SAMPLE_STEP = 7, LEAST_SAMPLES = 1000;     // pixels that give the level of the background
const double MAG = 0.4 * std::log(10.0);
const double ROUNDING = std::sqrt(1.0 / 12);

double square(double x) { return x * x; }

struct Attitude { double r[9]; };               // world from camera
struct Body { double x, y, z, radius; };

struct Optics : bod_camera {
    double s2;                                  // variance of a spot after pixel integration
    int half;                                   // half side of the pixels around a spot
};

struct Frame {
    double t, level, noise;
    Attitude r;
    std::vector<Body> bodies;
    std::vector<uint16_t> image;
};

// Pixel position -> unit vector in the world frame.
void direction(const Optics &o, const Attitude &a, double u, double v, double *out) {
    const double x = (u - o.cx) / o.fx, y = (v - o.cy) / o.fy, n = std::sqrt(x * x + y * y + 1.0);
    for (int i = 0; i < 3; ++i) out[i] = (a.r[3 * i] * x + a.r[3 * i + 1] * y + a.r[3 * i + 2]) / n;
}

bool project(const Optics &o, const Attitude &a, const double *d, double &u, double &v) {
    const double z = d[0] * a.r[2] + d[1] * a.r[5] + d[2] * a.r[8];
    if (!(z > 1e-9)) return false;
    u = o.fx * (d[0] * a.r[0] + d[1] * a.r[3] + d[2] * a.r[6]) / z + o.cx;
    v = o.fy * (d[0] * a.r[1] + d[1] * a.r[4] + d[2] * a.r[7]) / z + o.cy;
    return true;
}

// Whether pixels lie outside the discs of all known bodies.
class Outside {
public:
    Outside(const Optics &o, const Attitude &a, const std::vector<Body> &bodies) : o_(o), a_(a), bodies_(bodies) {
        for (const Body &b : bodies) limit_.push_back(std::cos(b.radius));
    }
    bool operator()(int64_t at) const {
        if (bodies_.empty()) return true;
        double d[3];
        direction(o_, a_, at % o_.width + 0.5, at / o_.width + 0.5, d);
        for (size_t i = 0; i < bodies_.size(); ++i)
            if (!(d[0] * bodies_[i].x + d[1] * bodies_[i].y + d[2] * bodies_[i].z < limit_[i])) return false;
        return true;
    }

private:
    const Optics &o_;
    const Attitude &a_;
    const std::vector<Body> &bodies_;
    std::vector<double> limit_;
};

// Level of the background and its standard deviation; false when a known body fills the image.
bool background(const Optics &o, const uint16_t *image, const Outside &outside, double &level, double &noise) {
    std::vector<int64_t> count(65536);
    int64_t total = 0;
    for (int64_t at = 0; at < int64_t(o.width) * o.height; at += SAMPLE_STEP)
        if (outside(at)) { ++count[image[at]]; ++total; }
    if (total < LEAST_SAMPLES) return false;
    const double want[3] = {0.158655, 0.5, 0.841345};
    double q[3];
    int64_t sum = 0;
    size_t k = 0;
    for (int i = 0; i < 3; ++i) {               // count c stands for [c - 0.5, c + 0.5)
        while (double(sum + count[k]) / double(total) < want[i]) sum += count[k++];
        const double before = double(sum) / double(total), share = double(sum + count[k]) / double(total);
        q[i] = double(k) - 0.5 + (want[i] - before) / (share - before);
    }
    level = q[1];
    noise = std::max((q[2] - q[0]) / 2, ROUNDING);
    return true;
}

// Share of a spot centred at `at` in the unit pixel centred at `offset`, along one axis (3-point Gauss rule).
double pixel_share(double offset, double at, double sigma) {
    const double x = offset - at, w = 2 * sigma * sigma;
    return (5.0 / 18 * std::exp(-square(x - 0.3873) / w) + 8.0 / 18 * std::exp(-x * x / w) + 5.0 / 18 * std::exp(-square(x + 0.3873) / w)) / (std::sqrt(2 * PI) * sigma);
}

// Largest accepted excess of light over the prediction; beside = 1 leaves out the error of the position.
double tolerance(double sigma_mag, double beside) {
    return std::max(LEAST_EXCESS, std::pow(10.0, 0.4 * TOLERANCE_SIGMA * sigma_mag) * beside - 1);
}

double beside_star(double s2) { return std::exp(-std::log(BEYOND) * square(POSITION_PX) / (2 * s2)); }

// Pull of the pixel grid on the centroid of a noiseless spot, and the width of its weighted light.
struct PhaseBias {
    static constexpr int N = 97;
    double at[N], bias[N], width[N];

    PhaseBias() = default;
    explicit PhaseBias(const Optics &o) {
        std::vector<double> light(2 * o.half + 1);
        for (int i = 0; i < N; ++i) {
            const double truth = -0.6 + 1.2 * i / (N - 1);
            for (int k = -o.half; k <= o.half; ++k) light[k + o.half] = pixel_share(k, truth, o.spot_sigma_px);
            double d = 0, total = 0, first = 0, second = 0;
            for (int turn = 0; turn <= 30; ++turn) {
                if (turn) d += 2 * first / total;
                total = first = second = 0;
                for (int k = -o.half; k <= o.half; ++k) {
                    const double x = k - d, g = std::exp(-x * x / (2 * o.s2)) * light[k + o.half];
                    total += g; first += g * x; second += g * x * x;
                }
            }
            at[i] = d; bias[i] = d - truth; width[i] = second / total;
        }
    }
    double read(const double *value, double x) const {
        if (std::isnan(x)) return x;        // it has no place in the table
        if (x <= at[0]) return value[0];
        if (x >= at[N - 1]) return value[N - 1];
        const int i = int(std::upper_bound(at, at + N, x) - at) - 1;
        return (value[i + 1] - value[i]) / (at[i + 1] - at[i]) * (x - at[i]) + value[i];
    }
};

// Catalogue stars in or near the image, by rising v.
struct Star { double u, v, flux, excess, error; const double *direction; };

struct Stars {
    std::vector<Star> all;

    template <class F>
    void near(double v, double reach, F &&use) const {      // rows [v - reach, v + reach)
        const auto lower = [](const Star &s, double x) { return s.v < x; };
        for (auto s = std::lower_bound(all.begin(), all.end(), v - reach, lower); s != all.end() && s->v < v + reach; ++s) use(*s);
    }
    double light(double u, double v, double s2) const {     // weighted light of all stars at one place
        double sum = 0;
        near(v, 6 * std::sqrt(s2), [&](const Star &s) {
            const double d2 = square(s.u - u) + square(s.v - v);
            if (d2 < 400 * s2) sum += s.flux * std::exp(-d2 / (4 * s2));     // beyond: a share below 1e-43
        });
        return sum;
    }
};

struct Box { int32_t x0, y0, x1, y1; };

struct Blob {                                   // connected pixels, later joined to objects
    Box box;
    double flux = 0, mu = 0, mv = 0, peak = 0;
    int32_t pixels = 0;
};

double longest(const Box &b) { return std::max(b.x1 - b.x0, b.y1 - b.y0); }

Box around(const Box &a, const Box &b) { return {std::min(a.x0, b.x0), std::min(a.y0, b.y0), std::max(a.x1, b.x1), std::max(a.y1, b.y1)}; }

// 8-connected components of pixels given in raster order.
std::vector<Blob> components(const std::vector<int64_t> &lit, const float *signal, int width) {
    struct Run { int32_t row, left, right; };
    std::vector<Run> run;
    for (int64_t at : lit) {
        const int32_t y = int32_t(at / width), x = int32_t(at % width);
        if (!run.empty() && run.back().row == y && run.back().right == x - 1) run.back().right = x;
        else run.push_back({y, x, x});
    }
    std::vector<size_t> parent(run.size());
    std::iota(parent.begin(), parent.end(), size_t(0));
    const auto find = [&](size_t i) {
        while (parent[i] != i) i = parent[i] = parent[parent[i]];
        return i;
    };
    size_t above = 0;                           // first run of the previous row that can still touch the current run
    for (size_t i = 0; i < run.size(); ++i) {
        const Run &r = run[i];
        while (above < i && (run[above].row < r.row - 1 || (run[above].row == r.row - 1 && run[above].right < r.left - 1))) ++above;
        for (size_t j = above; j < i && run[j].row == r.row - 1 && run[j].left <= r.right + 1; ++j) {
            const size_t a = find(i), b = find(j);
            if (a != b) parent[std::max(a, b)] = std::min(a, b);
        }
    }
    std::vector<Blob> blob;
    std::vector<size_t> name(run.size());
    for (size_t i = 0; i < run.size(); ++i) {
        const Run &r = run[i];
        const Box box{r.left, r.row, r.right + 1, r.row + 1};
        const size_t root = find(i);            // the first run of its component
        if (root == i) { name[i] = blob.size(); blob.emplace_back(); blob.back().box = box; }
        Blob &b = blob[name[root]];
        b.box = around(b.box, box);
        for (int32_t x = r.left; x <= r.right; ++x) {
            const double value = signal[int64_t(r.row) * width + x];
            b.flux += value; b.mu += value * (x + 0.5); b.mv += value * (r.row + 0.5); b.peak = std::max(b.peak, value); ++b.pixels;
        }
    }
    return blob;
}

// Joins the fragments of one resolved object.
std::vector<Blob> joined(const std::vector<Blob> &part) {
    const size_t n = part.size();
    std::vector<size_t> group(n);
    std::iota(group.begin(), group.end(), size_t(0));
    std::vector<Box> box;
    for (const Blob &b : part) box.push_back(b.box);
    const auto reach = [](const Box &b) { return longest(b) >= RESOLVED_PX ? JOIN_GAP * longest(b) : 1.0; };
    for (bool changed = true; changed;) {
        changed = false;
        for (size_t i = 0; i < n; ++i) {
            if (group[i] != i) continue;
            for (size_t j = 0; j < n; ++j) {
                if (j == i || group[j] != j) continue;
                const Box &a = box[i], &b = box[j];
                const double gap = reach(a);
                if (std::max(a.x0 - b.x1, b.x0 - a.x1) > gap || std::max(a.y0 - b.y1, b.y0 - a.y1) > gap) continue;
                box[i] = around(a, b);
                std::replace(group.begin(), group.end(), j, i);
                changed = true;
            }
        }
    }
    std::vector<Blob> whole;
    for (size_t i = 0; i < n; ++i) {
        if (group[i] != i) continue;
        Blob sum;
        sum.box = box[i];
        for (size_t j = 0; j < n; ++j) {
            if (group[j] != i) continue;
            const Blob &b = part[j];
            sum.flux += b.flux; sum.mu += b.mu; sum.mv += b.mv; sum.peak = std::max(sum.peak, b.peak); sum.pixels += b.pixels;
        }
        whole.push_back(sum);
    }
    return whole;
}

// The Gaussian weight of a window along both axes, for a centre at (du, dv).
struct Weight {
    std::vector<double> gx, gy, ax, ay;         // weight and distance per column and row

    explicit Weight(int side) : gx(side), gy(side), ax(side), ay(side) {}
    void set(int half, double du, double dv, double s2) {
        for (int k = 0; k <= 2 * half; ++k) {
            ax[k] = k - half - du; gx[k] = std::exp(-ax[k] * ax[k] / (2 * s2));
            ay[k] = k - half - dv; gy[k] = std::exp(-ay[k] * ay[k] / (2 * s2));
        }
    }
    double scale() const {                      // weighted sum -> light of the spot
        double x = 0, y = 0, xx = 0, yy = 0;
        for (size_t k = 0; k < gx.size(); ++k) { x += gx[k]; y += gy[k]; xx += gx[k] * gx[k]; yy += gy[k] * gy[k]; }
        return x * y / (xx * yy);
    }
    // Sum of window * fy * fx over the window; fx and fy give the factor of a column and a row.
    template <class X, class Y>
    double sum(const double *window, X &&fx, Y &&fy) const {
        const int side = int(gx.size());
        double total = 0;
        for (int y = 0; y < side; ++y) {
            double row = 0;
            for (int x = 0; x < side; ++x) row += window[y * side + x] * fx(x);
            total += row * fy(y);
        }
        return total;
    }
};

struct Spot {
    int32_t x, y;                               // pixel of the peak
    double du = 0, dv = 0, flux = 0, flux_var = 0, var = 0, expected = 0;
    bool star = false, blend = false;
    std::vector<const Star *> close;            // stars whose light a blend shares
};

class Sky {
public:
    explicit Sky(const bod_camera &camera) {
        static_cast<bod_camera &>(o_) = camera;
        o_.s2 = square(o_.spot_sigma_px) + 1.0 / 12;
        o_.half = int(std::ceil(3 * std::sqrt(o_.s2))) + 1;
        bias_ = PhaseBias(o_);
    }

    void remember(double t, const Attitude &r, const std::vector<Body> &bodies, const uint16_t *image);
    void forget(double before) {
        frames_.erase(frames_.begin(), std::find_if(frames_.begin(), frames_.end(), [&](const Frame &f) { return !(f.t < before); }));
    }
    std::vector<bod_spot> search(double t, const Attitude &r, const std::vector<Body> &bodies, const uint16_t *image,
                                 int32_t n, const double *directions, const double *counts) const;
    const std::vector<Frame> &frames() const { return frames_; }

private:
    struct Seen { double light = 0, sd = std::numeric_limits<double>::infinity(); int count = 0; };

    std::vector<bod_spot> detect(const Attitude &r, const std::vector<Body> &bodies, const uint16_t *image, const Stars &stars, bool has_stars) const;
    Stars nearby(const Attitude &r, int32_t n, const double *directions, const double *counts, double edge) const;
    Seen light_at(const double *d, const std::vector<const Frame *> &used) const;
    std::vector<float> smooth(const std::vector<float> &signal, const std::vector<double> &kernel) const;
    std::vector<int64_t> lit_pixels(const std::vector<float> &signal, double threshold, const Stars &stars, const Outside &outside) const;

    Optics o_;
    PhaseBias bias_;
    std::vector<Frame> frames_;                 // oldest first
};

void Sky::remember(double t, const Attitude &r, const std::vector<Body> &bodies, const uint16_t *image) {
    if (!frames_.empty() && t < frames_.back().t) frames_.clear();
    if (!frames_.empty() && t - frames_.back().t < STEP_S * (1 - 1e-6)) return;
    double level, noise;
    if (!background(o_, image, Outside(o_, r, bodies), level, noise)) return;
    Frame f;
    if (frames_.size() == size_t(FRAMES)) {     // the memory of the oldest image holds the new one
        f.image = std::move(frames_.front().image);
        frames_.erase(frames_.begin());
    }
    f.t = t; f.level = level; f.noise = noise; f.r = r; f.bodies = bodies;
    f.image.assign(image, image + int64_t(o_.width) * o_.height);
    frames_.push_back(std::move(f));
}

Stars Sky::nearby(const Attitude &r, int32_t n, const double *directions, const double *counts, double edge) const {
    Stars near;
    for (int32_t i = 0; i < n; ++i) {
        double u, v;
        if (project(o_, r, directions + 3 * int64_t(i), u, v) && u > -edge && u < o_.width + edge && v > -edge && v < o_.height + edge)
            near.all.push_back({u, v, counts[i], 0, 0, directions + 3 * int64_t(i)});
    }
    std::stable_sort(near.all.begin(), near.all.end(), [](const Star &a, const Star &b) { return a.v < b.v; });
    return near;
}

// Light that earlier images hold in one inertial direction, weighted like a spot.
Sky::Seen Sky::light_at(const double *d, const std::vector<const Frame *> &used) const {
    const int h = o_.half, side = 2 * h + 1;
    double light[FRAMES], var = 0;
    std::vector<double> window(size_t(side) * side);
    Weight w(side);
    Seen seen;
    for (const Frame *f : used) {
        double u, v;
        if (!project(o_, f->r, d, u, v) || !(u > h + 3 && u < o_.width - h - 3 && v > h + 3 && v < o_.height - h - 3)) continue;
        if (std::any_of(f->bodies.begin(), f->bodies.end(), [&](const Body &b) { return !(d[0] * b.x + d[1] * b.y + d[2] * b.z < std::cos(b.radius + 2 * h / o_.fx)); })) continue;
        const int x = int(std::floor(u)), y = int(std::floor(v));
        for (int j = 0; j < side; ++j)
            for (int i = 0; i < side; ++i) window[j * side + i] = f->image[int64_t(y + j - h) * o_.width + x + i - h] - f->level;
        w.set(h, u - x - 0.5, v - y - 0.5, o_.s2);
        const double scale = w.scale();
        light[seen.count++] = w.sum(window.data(), [&](int i) { return w.gx[i]; }, [&](int j) { return w.gy[j]; }) * scale;
        for (double &p : window) p = square(f->noise) + std::max(p, 0.0) / o_.electrons_per_count;
        var += w.sum(window.data(), [&](int i) { return w.gx[i] * w.gx[i]; }, [&](int j) { return w.gy[j] * w.gy[j]; }) * scale * scale;
    }
    if (seen.count) {
        std::sort(light, light + seen.count);
        seen.light = (light[(seen.count - 1) / 2] + light[seen.count / 2]) / 2;
        seen.sd = MEDIAN_ERROR * std::sqrt(var) / seen.count;
    }
    return seen;
}

// Matched filter. Light beyond the border is lost, nothing wraps.
std::vector<float> Sky::smooth(const std::vector<float> &signal, const std::vector<double> &kernel) const {
    const int width = o_.width, height = o_.height, r = int(kernel.size() / 2);
    std::vector<float> out(signal.size()), column(width);
    for (int y = 0; y < height; ++y) {
        std::fill(column.begin(), column.end(), 0.0f);
        for (int k = -r; k <= r; ++k) {
            if (y - k < 0 || y - k >= height) continue;
            const float w = float(kernel[k + r]), *from = signal.data() + int64_t(y - k) * width;
            float *to = column.data();
            for (int x = 0; x < width; ++x) to[x] += w * from[x];
        }
        for (int k = -r; k <= r; ++k) {
            const float w = float(kernel[k + r]), *from = column.data() + std::max(-k, 0);
            float *to = out.data() + int64_t(y) * width + std::max(k, 0);
            for (int x = 0; x < width - std::abs(k); ++x) to[x] += w * from[x];
        }
    }
    return out;
}

// Pixels above the threshold that neither the light of the catalogue nor a known body explains.
std::vector<int64_t> Sky::lit_pixels(const std::vector<float> &signal, double threshold, const Stars &stars, const Outside &outside) const {
    std::vector<int64_t> lit;
    for (int64_t at = 0; at < int64_t(signal.size()); ++at)
        if (signal[at] > threshold) lit.push_back(at);
    if (lit.empty()) return lit;
    const int width = o_.width, height = o_.height, reach = int(std::ceil(5 * o_.spot_sigma_px));
    std::vector<double> light(signal.size()), sx(2 * reach + 1), sy(2 * reach + 1);
    for (const Star &s : stars.all) {
        if (!(s.u > -reach && s.u < width + reach && s.v > -reach && s.v < height + reach)) continue;
        const int px = int(std::floor(s.u)), py = int(std::floor(s.v));
        for (int k = -reach; k <= reach; ++k) {
            sx[k + reach] = pixel_share(k, s.u - px - 0.5, o_.spot_sigma_px);
            sy[k + reach] = pixel_share(k, s.v - py - 0.5, o_.spot_sigma_px);
        }
        for (int y = std::max(py - reach, 0); y <= std::min(py + reach, height - 1); ++y)
            for (int x = std::max(px - reach, 0); x <= std::min(px + reach, width - 1); ++x)
                light[int64_t(y) * width + x] += s.flux * sy[y - py + reach] * sx[x - px + reach];
    }
    lit.erase(std::remove_if(lit.begin(), lit.end(), [&](int64_t at) { return !(light[at] < 0.5f * signal[at]) || !outside(at); }), lit.end());
    return lit;
}

// od/m1.py detect_sensor(). has_stars: a catalogue was given, even if none of its stars is near.
std::vector<bod_spot> Sky::detect(const Attitude &r, const std::vector<Body> &bodies, const uint16_t *image, const Stars &stars, bool has_stars) const {
    const Optics &o = o_;
    const int width = o.width, height = o.height, half = o.half, reach = half - 1, side = 2 * half + 1;
    const double s2 = o.s2;
    const Outside outside(o, r, bodies);
    std::vector<bod_spot> out;
    double level, noise;
    if (!background(o, image, outside, level, noise)) return out;
    const bool exact = noise < 0.4;             // nothing but rounding: an image without detector or photon noise
    if (exact) noise = ROUNDING;
    const auto threshold = [&](double x) { return exact ? double(float(x)) : x; };      // the type in which the reference compares

    std::vector<float> signal(size_t(width) * height);
    for (size_t i = 0; i < signal.size(); ++i) signal[i] = float(image[i]) - float(level);

    // 1 objects with a shape: longer than a point source of the same brightness could be
    const double floor = DETECT_SNR * noise;
    const auto too_long = [&](double length, double flux) {
        return length > 2 * std::sqrt(2 * s2 * std::log(std::max(flux / (2 * PI * s2) / floor, 1.0))) + EXTRA_LENGTH_PX;
    };
    std::vector<Box> shaped;
    std::vector<Blob> blob = components(lit_pixels(signal, threshold(floor), stars, outside), signal.data(), width);
    if (std::any_of(blob.begin(), blob.end(), [&](const Blob &b) { return too_long(longest(b.box), b.flux); })) {
        blob.erase(std::remove_if(blob.begin(), blob.end(), [](const Blob &b) { return !(longest(b.box) > EXTRA_LENGTH_PX); }), blob.end());
        for (const Blob &b : joined(blob)) {
            const double length = longest(b.box);
            if (!too_long(length, b.flux)) continue;
            const bool resolved = length >= RESOLVED_PX, border = b.box.x0 <= 0 || b.box.y0 <= 0 || b.box.x1 >= width || b.box.y1 >= height;
            bod_spot s{};
            s.u = b.mu / b.flux; s.v = b.mv / b.flux; s.flux = b.flux; s.peak = b.peak; s.pixels = b.pixels;
            s.sigma_px = resolved ? std::hypot(SIGMA_POINT_PX, SIGMA_EXTENT * length) : SIGMA_POINT_PX;
            s.box[0] = b.box.x0; s.box[1] = b.box.y0; s.box[2] = b.box.x1; s.box[3] = b.box.y1;
            s.kind = border && resolved ? BOD_EDGE : BOD_TARGET;
            shaped.push_back(b.box);
            out.push_back(s);
        }
    }

    // 2 point sources: peaks of the matched filter
    std::vector<double> kernel;
    for (int k = -reach; k <= reach; ++k) kernel.push_back(std::exp(-k * k / (2 * s2)));
    const double sum = std::accumulate(kernel.begin(), kernel.end(), 0.0);
    double power = 0;
    for (double &k : kernel) { k /= sum; power += k * k; }
    std::vector<Spot> spot;
    {
        const std::vector<float> filtered = smooth(signal, kernel);
        const double least = threshold(DETECT_SNR * noise * std::sqrt(power * power));
        for (int32_t y = 1; y < height - 1; ++y) {
            for (int32_t x = 1; x < width - 1; ++x) {
                const float *p = filtered.data() + int64_t(y) * width + x;
                if (!(*p > least)) continue;
                bool top = true;
                for (int step : {1, width - 1, width, width + 1}) top = top && *p >= p[step] && *p > p[-step];
                if (!top || !outside(int64_t(y) * width + x)) continue;
                if (std::any_of(shaped.begin(), shaped.end(), [&](const Box &b) { return x >= b.x0 - 2 && x < b.x1 + 2 && y >= b.y0 - 2 && y < b.y1 + 2; })) continue;
                spot.emplace_back();
                spot.back().x = x; spot.back().y = y;
            }
        }
    }

    // 3 centroid: weight = the spot itself, moved until its centre and the weighted mean agree
    std::vector<double> raw(size_t(side) * side), window(raw.size()), variance(raw.size()), sx(side), sy(side);
    Weight w(side);
    const auto gx = [&](int i) { return w.gx[i]; };
    const auto gy = [&](int j) { return w.gy[j]; };
    const auto load = [&](const Spot &s) {      // raw: all light, which makes the noise; window: without the stars of a blend
        for (int j = 0; j < side; ++j)
            for (int i = 0; i < side; ++i) {
                const int x = s.x + i - half, y = s.y + j - half;
                raw[j * side + i] = x < 0 || y < 0 || x >= width || y >= height ? 0.0 : signal[int64_t(y) * width + x];
            }
        window = raw;
        for (const Star *star : s.close) {
            for (int k = 0; k < side; ++k) {
                sx[k] = pixel_share(k - half, star->u - s.x - 0.5, o.spot_sigma_px);
                sy[k] = pixel_share(k - half, star->v - s.y - 0.5, o.spot_sigma_px);
            }
            for (int j = 0; j < side; ++j)
                for (int i = 0; i < side; ++i) window[j * side + i] -= star->flux * sy[j] * sx[i];
        }
    };
    const auto positive = [](double total) { return total > 0 ? total : std::numeric_limits<double>::infinity(); };
    const auto measure = [&](Spot &s, double limit) {
        load(s);
        for (int turn = 0; turn < 12; ++turn) {
            w.set(half, s.du, s.dv, s2);
            double total = 0, mu = 0, mv = 0;
            for (int j = 0; j < side; ++j) {
                double row = 0, moment = 0;
                for (int i = 0; i < side; ++i) { const double p = window[j * side + i] * w.gx[i]; row += p; moment += p * w.ax[i]; }
                total += row * w.gy[j]; mu += moment * w.gy[j]; mv += row * w.gy[j] * w.ay[j];
            }
            total = positive(total);
            s.du = std::clamp(s.du + 2 * mu / total, -limit, limit);
            s.dv = std::clamp(s.dv + 2 * mv / total, -limit, limit);
        }
        w.set(half, s.du, s.dv, s2);
        const double scale = w.scale();
        s.flux = w.sum(window.data(), gx, gy) * scale;
        for (int j = 0; j < side; ++j)
            for (int i = 0; i < side; ++i)      // rounding: uniform where there is light, and never more than the light itself
                variance[j * side + i] = exact ? std::min(1.0 / 12, square(std::max(s.flux, 0.0) * w.gy[j] * w.gx[i] / (2 * PI * s2)))
                                               : square(noise) + std::max(raw[j * side + i], 0.0) / o.electrons_per_count;
        const auto gx2 = [&](int i) { return w.gx[i] * w.gx[i]; };
        const auto gy2 = [&](int j) { return w.gy[j] * w.gy[j]; };
        s.flux_var = w.sum(variance.data(), gx2, gy2) * scale * scale;
        const double slope_u = w.sum(window.data(), [&](int i) { return w.gx[i] * (1 - w.ax[i] * w.ax[i] / s2); }, gy);
        const double slope_v = w.sum(window.data(), gx, [&](int j) { return w.gy[j] * (1 - w.ay[j] * w.ay[j] / s2); });
        const double error_u = w.sum(variance.data(), [&](int i) { return gx2(i) * w.ax[i] * w.ax[i]; }, gy2);
        const double error_v = w.sum(variance.data(), gx2, [&](int j) { return gy2(j) * w.ay[j] * w.ay[j]; });
        s.var = slope_u > 0 && slope_v > 0 ? (error_u / square(slope_u) + error_v / square(slope_v)) / 2 : 1.0;
        if (std::isnan(s.var)) s.var = 1.0;
    };
    double limit = 1.5;
    for (Spot &s : spot) measure(s, limit);

    // 4 stars: the light of the catalogue explains the spot
    if (has_stars) {
        bool any = false;
        for (Spot &s : spot) {
            const double u = s.x + 0.5 + s.du, v = s.y + 0.5 + s.dv, r1 = half + 1.0;
            double excess = 0;
            stars.near(v, r1, [&](const Star &c) {
                if (!(std::abs(c.u - u) < r1 && c.u > -r1 && c.u < width + r1 && c.v > -r1 && c.v < height + r1)) return;
                const double d2 = square(c.u - u) + square(c.v - v), share = c.flux * std::exp(-d2 / (4 * s2));
                s.star = s.star || d2 <= square(STAR_CORE_PX);
                s.expected += share; excess += c.excess * share;
                s.close.push_back(&c);
            });
            const double sd = std::sqrt(s.flux_var);
            const bool clear = s.flux - s.expected > std::max(DETECT_SNR * sd, excess);
            s.star = (s.star || s.expected > 0.5 * s.flux) && !clear;
            s.blend = !s.star && s.expected > 0.1 * sd;                 // a target that shares its pixels with star light
            if (!s.blend) s.close.clear();
            any = any || s.blend;
        }
        if (any) {                              // the reference settles all spots again, so this does too
            limit = 2.5;
            for (Spot &s : spot) {
                measure(s, limit);
                if (!s.blend) continue;
                s.star = s.flux < DETECT_SNR * std::sqrt(s.flux_var);   // too little light of its own
                const double u = s.x + 0.5 + s.du, v = s.y + 0.5 + s.dv, flux = std::max(s.flux, 1e-9);
                for (const Star *c : s.close) {
                    const double d2 = square(c->u - u) + square(c->v - v);
                    s.var += square(c->error * c->flux / flux * std::exp(-d2 / (4 * s2))) * d2 / 2;
                }
            }
        }
    }

    // 5 pull of the pixel grid, motion blur and the uncertainty
    const size_t first = out.size();
    for (const Spot &s : spot) {
        load(s);
        w.set(half, s.du, s.dv, s2);
        const double total = positive(w.sum(window.data(), gx, gy)), brightest = *std::max_element(raw.begin(), raw.end());
        double sigma2 = s.var + square(SIGMA_FLOOR_PX) + square(brightest + level >= o.full_count - 1 ? SATURATED_PX : 0), blurs = 0;
        const auto settle = [&](double d, double second) {
            const double part = d - std::nearbyint(d), m = std::clamp(second / total, 0.0, 0.9 * s2), m0 = bias_.read(bias_.width, part);
            const double blur = std::max(m * s2 / (s2 - m) - m0 * s2 / (s2 - m0), 0.0);
            blurs += blur;
            return d - bias_.read(bias_.bias, part) * std::exp(-2 * PI * PI * blur);    // blur weakens the pull
        };
        const double du = settle(s.du, w.sum(window.data(), [&](int i) { return w.gx[i] * w.ax[i] * w.ax[i]; }, gy));
        const double dv = settle(s.dv, w.sum(window.data(), gx, [&](int j) { return w.gy[j] * w.ay[j] * w.ay[j]; }));
        sigma2 += square(SIGMA_BLUR) * blurs + square(blurs > 2.0 ? LONG_BLUR_PX : 0);
        const bool unsettled = std::abs(s.du) >= limit || std::abs(s.dv) >= limit;
        bod_spot p{};
        p.u = s.x + 0.5 + du; p.v = s.y + 0.5 + dv; p.flux = s.flux;
        p.peak = *std::max_element(window.begin(), window.end());
        p.sigma_px = unsettled ? 1.0 : std::min(std::sqrt(sigma2), 1.0);
        p.pixels = int32_t(std::count_if(window.begin(), window.end(), [&](double x) { return x > 3 * noise; }));
        p.box[0] = s.x - 1; p.box[1] = s.y - 1; p.box[2] = s.x + 2; p.box[3] = s.y + 2;
        p.kind = s.star ? BOD_STAR : p.u < 1.5 || p.v < 1.5 || p.u > width - 1.5 || p.v > height - 1.5 ? BOD_EDGE : BOD_TARGET;
        out.push_back(p);
    }
    for (size_t k = first; k < out.size(); ++k) {       // noise peaks in the glow of a bright spot
        const bod_spot bright = out[k];
        const double glow = std::sqrt(2 * s2 * std::log(std::max(bright.flux / (2 * PI * s2) / noise, 1.0))) + 1;
        if (!(glow > reach)) continue;                  // only bright spots reach further than the filter window
        for (size_t i = first; i < out.size(); ++i)
            if (std::hypot(out[i].u - bright.u, out[i].v - bright.v) < glow && out[i].flux < 0.05 * bright.flux) out[i].kind = BOD_STAR;
    }

    std::stable_sort(out.begin(), out.end(), [](const bod_spot &a, const bod_spot &b) { return a.flux != b.flux ? a.flux > b.flux : a.v != b.v ? a.v < b.v : a.u < b.u; });
    for (bod_spot &s : out) {
        direction(o, r, s.u, s.v, s.direction);
        s.sigma_rad = s.sigma_px / o.fx;
    }
    return out;
}

std::vector<bod_spot> Sky::search(double t, const Attitude &r, const std::vector<Body> &bodies, const uint16_t *image,
                                  int32_t n, const double *directions, const double *counts) const {
    const double s2 = o_.s2, prior = MAG * SIGMA_MAG, beside = beside_star(s2);
    std::vector<const Frame *> used;            // old enough for something that moves to have left its place
    for (const Frame &f : frames_)
        if (t - f.t > 0.5 * STEP_S) used.push_back(&f);
    if (used.empty()) {                         // the catalogue alone
        Stars stars = nearby(r, n, directions, counts, std::max(o_.half + 1.0, std::ceil(5 * o_.spot_sigma_px)));
        for (Star &s : stars.all) { s.excess = tolerance(SIGMA_MAG, 1.0); s.error = prior; }
        return detect(r, bodies, image, stars, n > 0);
    }

    // The catalogue says where stars are and about how bright; earlier images say how bright this camera sees them.
    Stars stars = nearby(r, n, directions, counts, 12 * o_.spot_sigma_px);
    const double visible = frames_.back().noise * std::sqrt(4 * PI * s2);       // fainter stars cannot make a spot
    std::vector<double> corrected;
    for (Star &s : stars.all) {
        const double expected = std::max(stars.light(s.u, s.v, s2), 1e-9), known = 1 / square(prior);
        Seen seen;
        if (expected > visible) seen = light_at(s.direction, used);
        const double weight = seen.count >= ENOUGH ? 1 / (square(seen.sd / expected) + square(LIGHT_ERROR)) : 0;
        corrected.push_back(s.flux * std::max((known + weight * seen.light / expected) / (known + weight), 0.0));
        s.error = std::sqrt(1 / (known + weight));
        s.excess = tolerance(s.error / MAG, beside);
    }
    for (size_t i = 0; i < corrected.size(); ++i) stars.all[i].flux = corrected[i];
    std::vector<bod_spot> spots = detect(r, bodies, image, stars, !stars.all.empty());

    const double usual = tolerance(LIGHT_ERROR / MAG, beside);
    for (bod_spot &s : spots) {                 // a light that stands still but that the catalogue does not know
        if (s.kind != BOD_TARGET) continue;
        const Seen seen = light_at(s.direction, used);
        if (seen.count < ENOUGH) continue;
        const double known = stars.light(s.u, s.v, s2), rest = seen.light - known, one_image = seen.sd * std::sqrt(double(seen.count)) / MEDIAN_ERROR;
        const bool old = rest > SEEN_SIGMA * std::hypot(seen.sd, 2 * LIGHT_ERROR * known), more = s.flux - rest > std::max(DETECT_SNR * one_image, usual * rest);
        if (old && !more) s.kind = BOD_FIXED;
    }
    return spots;
}

// The arguments that search and remember share.
struct Pose {
    Attitude r;
    std::vector<Body> bodies;

    Pose(double t, const double *attitude, int32_t n, const double *rows, const uint16_t *pixels) {
        if (!attitude || !pixels || n < 0 || (n && !rows)) throw bod::InputError("M1: missing attitude, pixels or bodies");
        std::copy(attitude, attitude + 9, r.r);
        for (int32_t i = 0; i < n; ++i) bodies.push_back({rows[4 * i], rows[4 * i + 1], rows[4 * i + 2], rows[4 * i + 3]});
        const auto finite = [](double x) { return std::isfinite(x); };
        if (!finite(t) || !std::all_of(attitude, attitude + 9, finite) || !std::all_of(rows, rows + 4 * int64_t(n), finite))
            throw bod::InputError("M1: time, attitude and bodies must be finite numbers");
    }
};

static_assert(sizeof(bod_spot) == 96, "bod_spot must have no padding");

}  // namespace

struct bod_sky {
    Sky sky;
};

int bod_m1_new(const bod_camera *camera, bod_sky **sky) {
    return bod::guarded([&] {
        const bod_camera &c = *camera;
        for (double x : {c.fx, c.fy, c.spot_sigma_px, c.electrons_per_count, c.full_count})
            if (!(std::isfinite(x) && x > 0)) throw bod::InputError("M1: focal length, spot width, gain and full count must be positive");
        if (!std::isfinite(c.cx) || !std::isfinite(c.cy) || c.width < 1 || c.height < 1 || c.width > 32768 || c.height > 32768 || c.spot_sigma_px > 20)
            throw bod::InputError("M1: impossible image size, image centre or spot width");
        *sky = new bod_sky{Sky(c)};
    });
}

void bod_m1_free(bod_sky *sky) { delete sky; }

int bod_m1_search(const bod_sky *sky, double t, const double *attitude, int32_t n_bodies, const double *bodies, const uint16_t *pixels,
                  int32_t n_stars, const double *star_direction, const double *star_counts, bod_bytes *spots) {
    return bod::guarded([&] {
        const Pose pose(t, attitude, n_bodies, bodies, pixels);
        if (n_stars < 0 || (n_stars && (!star_direction || !star_counts))) throw bod::InputError("M1: missing stars");
        const auto finite = [](double x) { return std::isfinite(x); };
        if (!std::all_of(star_direction, star_direction + 3 * int64_t(n_stars), finite) || !std::all_of(star_counts, star_counts + n_stars, finite))
            throw bod::InputError("M1: directions and predicted light of the stars must be finite numbers");
        const std::vector<bod_spot> found = sky->sky.search(t, pose.r, pose.bodies, pixels, n_stars, star_direction, star_counts);
        std::vector<uint8_t> bytes(found.size() * sizeof(bod_spot));
        if (!found.empty()) std::memcpy(bytes.data(), found.data(), bytes.size());
        bod::give(bytes, spots);
    });
}

int bod_m1_remember(bod_sky *sky, double t, const double *attitude, int32_t n_bodies, const double *bodies, const uint16_t *pixels) {
    return bod::guarded([&] {
        const Pose pose(t, attitude, n_bodies, bodies, pixels);
        sky->sky.remember(t, pose.r, pose.bodies, pixels);
    });
}

int bod_m1_forget(bod_sky *sky, double before) {
    return bod::guarded([&] { sky->sky.forget(before); });
}

int32_t bod_m1_remembered(const bod_sky *sky, double *times) {
    int32_t n = 0;
    for (const Frame &f : sky->sky.frames()) times[n++] = f.t;
    return n;
}
