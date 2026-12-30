// Two-body orbits, a translation of the part of od/orbit.py that M3 and M4 need. SI units, geocentric inertial axes.
#pragma once

#include "linalg.hpp"

namespace bod {

constexpr double MU = 398600441800000.0;            // m^3/s^2
constexpr double EARTH_RADIUS = 6378137.0;          // m
constexpr double MIN_PERIGEE = 6378000.0 + 1e5;     // m

using State = Vec<6>;       // position, velocity

// Position after dt seconds and, unless NULL, its derivatives by the state at the start (3 rows of 6).
Vec3 propagate(const State &start, double dt, std::array<Vec<6>, 3> *by_start);

// The whole state after dt seconds and its derivatives by the state at the start.
State propagate_state(const State &start, double dt, Mat<6> &by_start);

double perigee(const State &x);

}  // namespace bod
