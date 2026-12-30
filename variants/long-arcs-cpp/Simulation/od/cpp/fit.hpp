// Weighted least squares of orbits against measured directions, a translation of the part of od/fit.py that M3 and M5 need; same names.
#pragma once

#include <cmath>
#include <vector>

#include "linalg.hpp"
#include "orbit.hpp"

namespace bod {

struct Sighting {
    double t;
    Vec3 pos, u, e1, e2;
    double sigma;
};
using Sightings = std::vector<Sighting>;

inline Vec3 position(const State &x) { return {x[0], x[1], x[2]}; }
inline Vec3 velocity(const State &x) { return {x[3], x[4], x[5]}; }
inline bool finite(const Vec3 &x) { return std::isfinite(x[0]) && std::isfinite(x[1]) && std::isfinite(x[2]); }

// chi2 of a state at epoch; also the weighted residuals and their derivatives when wanted.
double residuals(const State &x, double epoch, const Sightings &s, std::vector<double> *res = nullptr, std::vector<Vec<6>> *jac = nullptr);

struct Fitted {
    State x;
    double chi2;
    Mat<6> info;
};

// Levenberg-Marquardt from x. polish: a state within SETTLED of the minimum takes one full step there and is done.
Fitted fit_state(State x, double epoch, const Sightings &s, int max_iter, double damping, double min_damping, bool polish = false);

// Inverse of an information matrix with a weak prior.
Mat<6> covariance(Mat<6> info);

}  // namespace bod
