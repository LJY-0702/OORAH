// M2: links the detections of each camera into tracklets. A translation of od/m2.py, which explains the method; same names.
#include <algorithm>
#include <cmath>
#include <iterator>
#include <limits>
#include <tuple>
#include <utility>

#include "common.hpp"
#include "linalg.hpp"
#include "tracks.hpp"

namespace {

using namespace bod;

constexpr double PASS_GAP_S = 10.0, ROUNDING = 1e-6;    // od/data.py
constexpr int64_t MAX_GAP = 10;
constexpr std::size_t MAX_SAMPLES = 40, WINDOW = 15;
const double GATE_MAX = radians(10.0), GATE_AFTER_GAP = radians(2.0);

constexpr double TURN = 16e3 / 100e3;
constexpr double SIGMAS = 6.0, MEASURED_MARGIN = 2.0;
constexpr int64_t START_IMAGES = 3;
constexpr double WAIT_RISK = 0.01, END_RISK = 1e-3, EVIDENCE = 1e-7;
constexpr std::size_t MIN_DETECTIONS = 4;
constexpr std::size_t FIT_COUNTS[] = {2, 3, 4, 6, 9, 14, 21, 32, 48};
constexpr std::size_t FIT_MOST = 48;
constexpr double INF = std::numeric_limits<double>::infinity();

struct Detection {
    int64_t frame;
    double t;
    Vec3 u;
    double sigma;
};

struct Prediction {
    Vec3 p;
    double bend, noise;
};

struct Track {
    std::vector<Detection> seen;
    std::vector<double> risks;      // one per link; only with false alarms
};

double square(double x) { return x * x; }

// The best line (M = 2) or parabola (M = 3) through the last k detections, if it leaves a smaller search angle than best_gate.
// x: times from the newest (0) to the oldest (-1), h: the wanted time on that scale; sums, worst, rate: one for each k.
template <std::size_t M>
void try_curve(std::size_t first, std::size_t n_counts, const std::vector<double> &x, const std::vector<Vec3> &u, double h, double unit_t,
               const std::vector<std::array<double, 6>> &sums, const std::vector<double> &worst, const std::vector<double> &rate,
               double &best_gate, Prediction &best) {
    const auto weights_sum = [&](const Vec<M> &c, std::size_t k) {
        Vec3 p{};
        for (std::size_t i = 0; i < k; ++i) {
            double w = c[0], power = 1.0;
            for (std::size_t j = 1; j < M; ++j) w += c[j] * (power *= x[i]);
            p = plus(p, scaled(u[i], w));
        }
        return p;
    };
    Vec<2 * M> h_power;
    h_power[0] = 1.0;
    for (std::size_t j = 1; j < 2 * M; ++j) h_power[j] = h_power[j - 1] * h;
    double unit_power = 1.0, factorial = 1.0;
    for (std::size_t j = 1; j <= M; ++j) unit_power *= unit_t, factorial *= double(j);

    double lowest = INF, bend = 0.0, noise = 0.0;
    std::size_t k = 0;
    Vec<M> chosen{};
    for (std::size_t q = first; q < n_counts; ++q) {
        Mat<M> a;
        Vec<M> right, c;
        for (std::size_t i = 0; i < M; ++i) {
            right[i] = h_power[i];
            for (std::size_t j = 0; j < M; ++j) a[i][j] = sums[q][i + j];
        }
        if (!solve(a, right, c)) throw InputError("M2: detections of one track at the same time");
        double missing = 0.0, spread = 0.0;
        for (std::size_t i = 0; i < M; ++i) {
            missing += c[i] * sums[q][M + i];
            spread += c[i] * h_power[i];
        }
        const double next_term = std::abs(missing - h_power[M]) * unit_power / factorial;
        const double w = rate[q];
        double b;
        if constexpr (M == 2) {
            b = next_term * 2.0 * w * TURN;
        } else {
            Vec<M> second;
            solve(a, Vec<M>{0.0, 0.0, 2.0}, second);        // weights of the second derivative
            Vec3 curve = weights_sum(second, FIT_COUNTS[q]);
            curve = minus(curve, scaled(u[0], dot(curve, u[0])));
            const double change = (norm(curve) + SIGMAS * std::sqrt(std::max(second[2] * 2.0, 0.0)) * worst[q]) / (unit_t * unit_t);
            const double closing = w * w + square(change / (2.0 * std::max(w, 1e-12)));
            b = next_term * 6.0 * w * std::min(MEASURED_MARGIN * closing, TURN * TURN);
        }
        const double s = std::max(spread, 0.0) * square(worst[q]);
        const double gate = b + SIGMAS * std::sqrt(s + square(worst[q]));
        if (gate < lowest) lowest = gate, bend = b, noise = s, k = FIT_COUNTS[q], chosen = c;
    }
    if (k && lowest < best_gate) {
        best_gate = lowest;
        best = {unit(weights_sum(chosen, k)), bend, noise};
    }
}

// Prediction at time `at`, the largest error of its curve and the variance of its noise.
// newest: the detection closest to `at`; step: -1 to go back in time from there, +1 to look at the path backwards.
Prediction fit(const Detection *newest, int step, std::size_t n, double at) {
    n = std::min(n, FIT_MOST);
    const double sign = step < 0 ? 1.0 : -1.0;
    std::vector<double> t(n), x(n), worst, rate;
    std::vector<Vec3> u(n);
    for (std::size_t i = 0; i < n; ++i) {
        const Detection &d = newest[step * std::ptrdiff_t(i)];
        t[i] = sign * d.t;
        u[i] = d.u;
    }
    const double unit_t = t[0] - t[n - 1], h = (sign * at - t[0]) / unit_t;
    std::vector<std::array<double, 6>> sums;
    std::array<double, 6> sum{};
    double largest = 0.0;
    for (std::size_t i = 0, q = 0; i < n; ++i) {
        x[i] = (t[i] - t[0]) / unit_t;
        double power = 1.0;
        for (double &s : sum) s += power, power *= x[i];
        largest = std::max(largest, newest[step * std::ptrdiff_t(i)].sigma);
        if (q < std::size(FIT_COUNTS) && i + 1 == FIT_COUNTS[q]) {
            sums.push_back(sum);
            worst.push_back(largest);
            rate.push_back(std::min(distance(u[0], u[i]) / (t[0] - t[i]), TURN));
            ++q;
        }
    }
    double best_gate = INF;
    Prediction best{u[0], INF, 0.0};
    try_curve<2>(0, sums.size(), x, u, h, unit_t, sums, worst, rate, best_gate, best);
    if (sums.size() > 2) try_curve<3>(2, sums.size(), x, u, h, unit_t, sums, worst, rate, best_gate, best);
    return best;
}

double chance(const std::vector<double> &risks) {
    double log = 0.0;
    for (double x : risks) log -= std::log(std::max(x, 1e-300));
    if (log <= 0.0) return 1.0;
    double sum = 0.0, log_factorial = 0.0;
    for (std::size_t i = 0; i < risks.size(); ++i) {
        if (i) log_factorial += std::log(double(i));
        sum += std::exp(double(i) * std::log(log) - log - log_factorial);
    }
    return std::min(1.0, sum);
}

bool believable(Track &x) {
    if (x.risks.back() > END_RISK) {
        x.seen.pop_back();
        x.risks.pop_back();
    }
    for (std::ptrdiff_t i = 2; i >= 0; --i) {
        const std::ptrdiff_t after = std::ptrdiff_t(x.seen.size()) - i - 1;
        if (after < std::ptrdiff_t(MIN_DETECTIONS)) continue;
        const Detection &d = x.seen[i];
        const Prediction p = fit(&x.seen[i + 1], +1, std::size_t(after), d.t);
        if (distance(p.p, d.u) > p.bend + SIGMAS * std::sqrt(p.noise + square(d.sigma))) {
            x.seen.erase(x.seen.begin() + i);
            x.risks.erase(x.risks.begin() + std::max<std::ptrdiff_t>(i - 1, 0));
        }
    }
    return x.seen.size() >= MIN_DETECTIONS && chance(x.risks) <= EVIDENCE;
}

// Expected direction and the largest accepted angle from it (plain linking).
std::pair<Vec3, double> predict(const Track &track, int64_t frame, double t) {
    const auto &seen = track.seen;
    const int64_t missing = frame - seen.back().frame;
    if (seen.size() == 1) return {seen[0].u, missing == 1 ? GATE_MAX : GATE_AFTER_GAP};
    const std::size_t n = std::min(seen.size(), WINDOW), from = seen.size() - n;
    const double inv_n = 1.0 / double(n);
    double t_sum = 0.0, s_tt = 0.0, sigma = 0.0;
    for (std::size_t i = from; i < seen.size(); ++i) {
        t_sum += seen[i].t;
        sigma = std::max(sigma, seen[i].sigma);
    }
    const double t_mean = t_sum * inv_n;
    Vec3 mean{}, slope{};
    for (std::size_t i = from; i < seen.size(); ++i) {
        const double dt = seen[i].t - t_mean;
        s_tt += dt * dt;
        for (int k = 0; k < 3; ++k) {
            mean[k] += seen[i].u[k];
            slope[k] += dt * seen[i].u[k];
        }
    }
    const double inv_tt = 1.0 / s_tt, ahead = t - t_mean;
    Vec3 p;
    for (int k = 0; k < 3; ++k) p[k] = mean[k] * inv_n + slope[k] * inv_tt * ahead;
    const double inv_len = 1.0 / norm(p);
    const double spread = sigma * std::sqrt(inv_n + ahead * ahead * inv_tt);
    return {scaled(p, inv_len), std::min(radians(1.0 * double(missing) + 0.8) + 6.0 * spread, GATE_MAX)};
}

// Moves the tracks that have waited too long from active to done.
void retire(std::vector<Track> &active, std::vector<Track> &done, int64_t frame, int64_t longest) {
    std::vector<Track> kept;
    for (auto &x : active) (frame - x.seen.back().frame > longest ? done : kept).push_back(std::move(x));
    active = std::move(kept);
}

// Calls image(begin, end) for the detections of each image.
template <class F>
void each_image(const std::vector<Detection> &all, F &&image) {
    for (std::size_t a = 0, b; a < all.size(); a = b) {
        for (b = a + 1; b < all.size() && all[b].frame == all[a].frame;) ++b;
        image(&all[a], &all[a] + (b - a));
    }
}

std::vector<Track> link_camera(const std::vector<Detection> &detections) {
    std::vector<Track> done, active;
    each_image(detections, [&](const Detection *now, const Detection *end) {
        const std::size_t n = std::size_t(end - now);
        retire(active, done, now->frame, MAX_GAP);
        std::vector<std::tuple<double, std::size_t, std::size_t>> pairs;
        for (std::size_t i = 0; i < active.size(); ++i) {
            const auto [p, gate] = predict(active[i], now->frame, now->t);
            const double limit = 2.0 * std::sin(0.5 * gate);
            for (std::size_t j = 0; j < n; ++j) {
                const Vec3 d = minus(p, now[j].u);
                const double d2 = dot(d, d);
                if (d2 <= limit * limit) pairs.emplace_back(d2, i, j);
            }
        }
        std::sort(pairs.begin(), pairs.end());      // closest pairs first
        std::vector<char> used_tracks(active.size()), used(n);
        for (const auto &[d2, i, j] : pairs)
            if (!used_tracks[i] && !used[j]) {
                used_tracks[i] = used[j] = 1;
                active[i].seen.push_back(now[j]);
            }
        for (std::size_t j = 0; j < n; ++j)
            if (!used[j]) active.push_back({{now[j]}, {}});
    });
    std::move(active.begin(), active.end(), std::back_inserter(done));
    done.erase(std::remove_if(done.begin(), done.end(), [](const Track &x) { return x.seen.size() < 2; }), done.end());
    return done;
}

// Score of three detections as one passing object (above 1 is impossible), and how far the third is from the line of the others.
std::pair<double, double> start(const Detection &a, const Detection &b, const Detection &c) {
    const double g = b.t - a.t, h = c.t - b.t;
    const double noise = std::max({a.sigma, b.sigma, c.sigma});
    const double rate = std::max(distance(a.u, b.u) / g, distance(b.u, c.u) / h);
    if (rate > TURN + SIGMAS * noise * std::sqrt(2.0) / std::min(g, h)) return {INF, 0.0};
    Vec3 middle;
    for (int k = 0; k < 3; ++k) middle[k] = (h * a.u[k] + g * c.u[k]) / (g + h);
    const double off = distance(b.u, middle);
    const double chord = square(distance(a.u, c.u)) / 8;
    const double allowed = std::min(rate, TURN) * TURN * g * h + SIGMAS * noise * std::sqrt(1.0 + (g * g + h * h) / square(g + h)) + chord;
    return {off / allowed, off * (g + h) / g};
}

std::vector<Track> link_clutter(const std::vector<Detection> &detections, double fps, double false_per_sr) {
    std::vector<Track> done, active;
    std::vector<Detection> loose;
    const int64_t longest = std::max<int64_t>(1, int64_t(std::floor(PASS_GAP_S * fps + ROUNDING)));
    const auto risk = [&](double angle, int64_t images, double sigma) { return double(images) * false_per_sr * PI * square(angle + 3.0 * sigma); };
    const double widest = false_per_sr > 0.0 ? std::sqrt(WAIT_RISK / risk(1.0, longest, 0.0)) : INF;

    each_image(detections, [&](const Detection *first, const Detection *end) {
        const int64_t frame = first->frame;
        const std::size_t n = std::size_t(end - first);
        retire(active, done, frame, longest);
        loose.erase(std::remove_if(loose.begin(), loose.end(), [&](const Detection &x) { return frame - x.frame > 2 * START_IMAGES; }), loose.end());
        std::vector<std::tuple<double, std::size_t, std::size_t, double>> pairs;
        for (std::size_t i = 0; i < active.size(); ++i) {
            const auto &seen = active[i].seen;
            const Prediction p = fit(&seen.back(), -1, seen.size(), first->t);
            for (std::size_t j = 0; j < n; ++j) {
                const double sigma = std::sqrt(p.noise + square(first[j].sigma));
                const double d = distance(p.p, first[j].u);
                if (d <= std::min(p.bend + SIGMAS * sigma, widest)) pairs.emplace_back(d, i, j, sigma);
            }
        }
        std::sort(pairs.begin(), pairs.end());      // closest pairs first
        std::vector<char> used_tracks(active.size()), used(n);
        for (const auto &[d, i, j, sigma] : pairs)
            if (!used_tracks[i] && !used[j]) {
                used_tracks[i] = used[j] = 1;
                active[i].risks.push_back(risk(d, frame - active[i].seen.back().frame, sigma));
                active[i].seen.push_back(first[j]);
            }
        std::vector<Detection> now;
        for (std::size_t j = 0; j < n; ++j)
            if (!used[j]) now.push_back(first[j]);

        std::vector<std::tuple<double, std::size_t, std::size_t, std::size_t, double>> starts;
        for (std::size_t j = 0; j < now.size(); ++j)
            for (std::size_t k = 0; k < loose.size(); ++k) {
                if (now[j].frame - loose[k].frame > START_IMAGES) continue;
                for (std::size_t i = 0; i < loose.size(); ++i) {
                    const int64_t apart = loose[k].frame - loose[i].frame;
                    if (apart <= 0 || apart > START_IMAGES) continue;
                    const auto [score, angle] = start(loose[i], loose[k], now[j]);
                    if (score <= 1.0) starts.emplace_back(score, i, k, j, angle);
                }
            }
        std::sort(starts.begin(), starts.end());
        std::vector<char> used_loose(loose.size()), used_now(now.size());
        for (const auto &[score, i, k, j, angle] : starts)
            if (!used_loose[i] && !used_loose[k] && !used_now[j]) {
                used_loose[i] = used_loose[k] = used_now[j] = 1;
                const Detection &x = loose[i], &y = loose[k], &c = now[j];
                const double noise = std::max({x.sigma, y.sigma, c.sigma});
                active.push_back({{x, y, c},
                                  {risk(distance(x.u, y.u), y.frame - x.frame, 1.5 * noise),
                                   risk(angle, c.frame - y.frame, noise * std::sqrt(1.0 + (square(c.t - x.t) + square(c.t - y.t)) / square(y.t - x.t)))}});
            }
        std::vector<Detection> left;
        for (std::size_t i = 0; i < loose.size(); ++i)
            if (!used_loose[i]) left.push_back(loose[i]);
        for (std::size_t j = 0; j < now.size(); ++j)
            if (!used_now[j]) left.push_back(now[j]);
        loose = std::move(left);
    });
    std::move(active.begin(), active.end(), std::back_inserter(done));
    std::vector<Track> out;
    for (auto &x : done)
        if (believable(x)) out.push_back(std::move(x));
    return out;
}

struct Sample {
    double t;
    Vec3 u;
    double sigma;
};

// One sample for the detections a to b-1 of a track that has too many.
Sample merged(const std::vector<Detection> &all, std::size_t a, std::size_t b, bool bent) {
    const std::size_t n = b - a;
    if (n == 1) return {all[a].t, all[a].u, all[a].sigma};
    double t_mid = 0.0, sigma = 0.0;
    Vec3 centre{};
    for (std::size_t i = a; i < b; ++i) {
        t_mid += all[i].t;
        centre = plus(centre, all[i].u);
        sigma = std::max(sigma, all[i].sigma);
    }
    t_mid /= double(n);
    centre = unit(over(centre, double(n)));
    Vec3 e1, e2;
    tangent_basis(centre, e1, e2);
    const auto across = [&](std::size_t i) { return Vec<2>{dot(all[i].u, e1), dot(all[i].u, e2)}; };
    Vec<2> c;
    double variance;
    if (n <= 3) {
        std::vector<Vec<2>> design, xy;
        double dt2 = 0.0;
        for (std::size_t i = a; i < b; ++i) {
            const double dt = all[i].t - t_mid;
            dt2 += dt * dt;
            design.push_back({1.0, dt});
            xy.push_back(across(i));
        }
        c = least_squares<2, 2>(design, xy)[0];
        variance = 1.0 / double(n);
        if (bent) {
            const std::size_t from = a < 2 ? 0 : a - 2, to = std::min(all.size(), b + 2);
            double scale = 0.0;
            for (std::size_t i = from; i < to; ++i) scale = std::max(scale, std::abs(all[i].t - t_mid));
            std::vector<Vec<3>> around;
            xy.clear();
            for (std::size_t i = from; i < to; ++i) {
                const double x = (all[i].t - t_mid) / scale;
                around.push_back({1.0, x, x * x});
                xy.push_back(across(i));
            }
            const auto curve = least_squares<3, 2>(around, xy)[2];
            for (int k = 0; k < 2; ++k) c[k] -= curve[k] / (scale * scale) * (dt2 / double(n));
        }
    } else {
        double scale = 0.0;
        for (std::size_t i = a; i < b; ++i) scale = std::max(scale, std::abs(all[i].t - t_mid));
        Mat<3> normal{};
        std::array<Vec<2>, 3> right{};
        for (std::size_t i = a; i < b; ++i) {
            const double x = (all[i].t - t_mid) / scale;
            const Vec<3> row{1.0, x, x * x};
            const Vec<2> xy = across(i);
            for (int p = 0; p < 3; ++p) {
                for (int q = 0; q < 3; ++q) normal[p][q] += row[p] * row[q];
                for (int q = 0; q < 2; ++q) right[p][q] += row[p] * xy[q];
            }
        }
        Vec<3> inverse;     // first row of the inverse, which is symmetric
        if (!solve(normal, Vec<3>{1.0, 0.0, 0.0}, inverse)) throw InputError("M2: detections of one track at the same time");
        for (int q = 0; q < 2; ++q) c[q] = inverse[0] * right[0][q] + inverse[1] * right[1][q] + inverse[2] * right[2][q];
        variance = std::max(inverse[0], 1.0 / double(n));
    }
    return {t_mid, unit(plus(centre, plus(scaled(e1, c[0]), scaled(e2, c[1])))), sigma * std::sqrt(variance)};
}

std::vector<Sample> thin(const std::vector<Detection> &all, bool bent) {
    std::vector<Sample> out;
    if (all.size() <= MAX_SAMPLES) {
        for (const auto &d : all) out.push_back({d.t, d.u, d.sigma});
        return out;
    }
    const std::size_t size = all.size() / MAX_SAMPLES, longer = all.size() % MAX_SAMPLES;
    for (std::size_t k = 0, a = 0; k < MAX_SAMPLES; ++k) {
        const std::size_t b = a + size + (k < longer ? 1 : 0);
        out.push_back(merged(all, a, b, bent));
        a = b;
    }
    return out;
}

// Position and velocity of a camera at time t: cubic Hermite, as data.ObserverStates.at.
std::array<double, 6> observer_at(const bod_observers &o, int64_t camera, double t) {
    const double h = o.step;
    if (!(t >= 0.0 && t <= double(o.nodes - 1) * h + 1e-9)) throw InputError("time or observer outside the observer states");
    const uint64_t i = std::min<uint64_t>(o.nodes - 2, uint64_t(std::floor(t / h)));
    const double s = (t - double(i) * h) / h, s2 = s * s, s3 = s * s * s;
    const double *a = o.states + 6 * (i * o.count + uint64_t(camera)), *b = a + 6 * o.count;
    std::array<double, 6> out;
    for (int k = 0; k < 3; ++k) {
        const double p0 = a[k], v0 = a[k + 3], p1 = b[k], v1 = b[k + 3];
        out[k] = (2 * s3 - 3 * s2 + 1) * p0 + (s3 - 2 * s2 + s) * h * v0 + (-2 * s3 + 3 * s2) * p1 + (s3 - s2) * h * v1;
        out[k + 3] = (6 * s2 - 6 * s) / h * p0 + (3 * s2 - 4 * s + 1) * v0 + (-6 * s2 + 6 * s) / h * p1 + (3 * s2 - 2 * s) * v1;
    }
    return out;
}

// In which image of its camera each detection is, counted from any one of them.
void number_images(std::vector<Detection> &of_camera, double rate) {
    std::vector<double> fraction;
    for (const auto &d : of_camera) {
        double x = std::fmod(d.t * rate, 1.0);
        fraction.push_back(x < 0.0 ? x + 1.0 : x);
    }
    std::sort(fraction.begin(), fraction.end());
    double widest = -INF, from = 0.0;
    for (std::size_t i = 0; i < fraction.size(); ++i) {
        const double empty = (i + 1 < fraction.size() ? fraction[i + 1] : fraction[0] + 1.0) - fraction[i];
        if (empty > widest) widest = empty, from = fraction[i];
    }
    for (auto &d : of_camera) d.frame = int64_t(std::floor(d.t * rate - (from + widest / 2)));
}

Tracks link(uint64_t n, const double *t, const int64_t *observer, const double *u, const double *sigma, const bod_observers &o,
            const double *fps, const double *false_per_sr) {
    if (o.nodes < 2 || !(o.step > 0.0)) throw InputError("the observer states need two times or more");
    std::vector<std::vector<Detection>> cameras(o.count);
    for (uint64_t i = 0; i < n; ++i) {
        if (!(sigma[i] > 0.0)) throw InputError("every measurement needs sigma > 0");
        if (observer[i] < 0 || uint64_t(observer[i]) >= o.count) throw InputError("a measurement of a camera outside the observer states");
        if (!std::isfinite(t[i] + u[3 * i] + u[3 * i + 1] + u[3 * i + 2])) throw InputError("a measurement that is not finite");
        cameras[std::size_t(observer[i])].push_back({0, t[i], {u[3 * i], u[3 * i + 1], u[3 * i + 2]}, sigma[i]});
    }
    const auto number = [&](std::size_t camera) { return o.number ? o.number[camera] : int32_t(camera); };
    struct Found {
        std::size_t camera;
        int32_t number;
        Track track;
    };
    std::vector<Found> found;
    for (std::size_t k = 0; k < cameras.size(); ++k) {
        if (!(std::isfinite(fps[k]) && fps[k] > 0.0)) throw InputError("images per second must be > 0");
        if (cameras[k].empty()) continue;
        number_images(cameras[k], fps[k]);
        std::stable_sort(cameras[k].begin(), cameras[k].end(), [](const Detection &a, const Detection &b) { return std::tie(a.frame, a.u) < std::tie(b.frame, b.u); });
        for (auto &x : false_per_sr ? link_clutter(cameras[k], fps[k], false_per_sr[k]) : link_camera(cameras[k])) found.push_back({k, number(k), std::move(x)});
    }
    std::stable_sort(found.begin(), found.end(), [](const Found &a, const Found &b) {
        return std::tie(a.track.seen[0].t, a.number, a.track.seen[0].u) < std::tie(b.track.seen[0].t, b.number, b.track.seen[0].u);
    });
    Tracks out;
    out.meta = "{}";
    for (const auto &[camera, observer_number, track] : found) {
        const auto &seen = track.seen;
        Tracklet x{observer_number, o.satellite ? o.satellite[camera] : observer_number, int32_t(seen.size()), seen.front().t, seen.back().t, 0.0, {}, {}};
        for (const Sample &s : thin(seen, false_per_sr != nullptr)) {
            const auto at = observer_at(o, int64_t(camera), s.t);
            x.samples.push_back({s.t, s.u[0], s.u[1], s.u[2], s.sigma, at[0], at[1], at[2], at[3], at[4], at[5], o.pos_sigma ? o.pos_sigma[camera] : 0.0});
        }
        x.t_ref = x.samples[0][0];      // no candidates yet
        out.list.push_back(std::move(x));
    }
    return out;
}

}  // namespace

int bod_m2_link(uint64_t n, const double *t, const int64_t *observer, const double *u, const double *sigma, const bod_observers *observers,
                const double *fps, const double *false_per_sr, bod_bytes *result) {
    return guarded([&] { give(encode(link(n, t, observer, u, sigma, *observers, fps, false_per_sr)), result); });
}
