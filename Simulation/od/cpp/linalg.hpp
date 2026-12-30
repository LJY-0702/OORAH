// The little linear algebra that M2 and M3 need, for sizes known at compile time.
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <vector>

namespace bod {

constexpr double PI = 3.14159265358979323846;

template <std::size_t N>
using Vec = std::array<double, N>;
using Vec3 = Vec<3>;
template <std::size_t N>
using Mat = std::array<std::array<double, N>, N>;

inline double radians(double degrees) { return degrees * (PI / 180.0); }
inline double dot(const Vec3 &a, const Vec3 &b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
inline double norm(const Vec3 &a) { return std::sqrt(dot(a, a)); }
inline double distance(const Vec3 &a, const Vec3 &b) { return norm({a[0] - b[0], a[1] - b[1], a[2] - b[2]}); }
inline Vec3 scaled(const Vec3 &a, double f) { return {a[0] * f, a[1] * f, a[2] * f}; }
inline Vec3 over(const Vec3 &a, double f) { return {a[0] / f, a[1] / f, a[2] / f}; }
inline Vec3 plus(const Vec3 &a, const Vec3 &b) { return {a[0] + b[0], a[1] + b[1], a[2] + b[2]}; }
inline Vec3 minus(const Vec3 &a, const Vec3 &b) { return {a[0] - b[0], a[1] - b[1], a[2] - b[2]}; }
inline Vec3 unit(const Vec3 &a) { return over(a, norm(a)); }
inline Vec3 cross(const Vec3 &a, const Vec3 &b) {
    return {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]};
}

// Two unit vectors perpendicular to the unit vector u.
inline void tangent_basis(const Vec3 &u, Vec3 &e1, Vec3 &e2) {
    const Vec3 ref = std::abs(u[2]) >= 0.9 ? Vec3{1.0, 0.0, 0.0} : Vec3{0.0, 0.0, 1.0};
    e1 = unit(cross(ref, u));
    e2 = unit(cross(u, e1));
}

// a x = b by elimination with row exchanges; false when a is singular.
template <std::size_t N>
bool solve(Mat<N> a, Vec<N> b, Vec<N> &x) {
    for (std::size_t k = 0; k < N; ++k) {
        std::size_t p = k;
        for (std::size_t i = k + 1; i < N; ++i)
            if (std::abs(a[i][k]) > std::abs(a[p][k])) p = i;
        if (a[p][k] == 0.0) return false;
        std::swap(a[p], a[k]);
        std::swap(b[p], b[k]);
        for (std::size_t i = k + 1; i < N; ++i) {
            const double f = a[i][k] / a[k][k];
            for (std::size_t j = k + 1; j < N; ++j) a[i][j] -= f * a[k][j];
            b[i] -= f * b[k];
        }
    }
    for (std::size_t k = N; k-- > 0;) {
        double s = b[k];
        for (std::size_t j = k + 1; j < N; ++j) s -= a[k][j] * x[j];
        x[k] = s / a[k][k];
    }
    return true;
}

// Least squares by Householder reflections: rows of a and b, full column rank. Returns one Vec<Q> per column of a.
template <std::size_t P, std::size_t Q>
std::array<Vec<Q>, P> least_squares(std::vector<Vec<P>> a, std::vector<Vec<Q>> b) {
    const std::size_t n = a.size();
    for (std::size_t k = 0; k < P; ++k) {
        double size = 0.0;
        for (std::size_t i = k; i < n; ++i) size += a[i][k] * a[i][k];
        size = std::sqrt(size);
        const double head = a[k][k] > 0.0 ? -size : size;
        std::vector<double> v(n - k);
        for (std::size_t i = k; i < n; ++i) v[i - k] = a[i][k];
        v[0] -= head;
        double vv = 0.0;
        for (double x : v) vv += x * x;
        if (vv == 0.0) continue;
        const auto reflect = [&](auto &rows, std::size_t column) {
            double s = 0.0;
            for (std::size_t i = k; i < n; ++i) s += v[i - k] * rows[i][column];
            s *= 2.0 / vv;
            for (std::size_t i = k; i < n; ++i) rows[i][column] -= s * v[i - k];
        };
        for (std::size_t j = k; j < P; ++j) reflect(a, j);
        for (std::size_t j = 0; j < Q; ++j) reflect(b, j);
    }
    std::array<Vec<Q>, P> x{};
    for (std::size_t q = 0; q < Q; ++q)
        for (std::size_t k = P; k-- > 0;) {
            double s = b[k][q];
            for (std::size_t j = k + 1; j < P; ++j) s -= a[k][j] * x[j][q];
            x[k][q] = s / a[k][k];
        }
    return x;
}

// Eigenvalues w and eigenvectors (columns of v) of a symmetric matrix, by Jacobi rotations.
template <std::size_t N>
void eigen_symmetric(Mat<N> a, Vec<N> &w, Mat<N> &v) {
    for (std::size_t i = 0; i < N; ++i)
        for (std::size_t j = 0; j < N; ++j) v[i][j] = i == j ? 1.0 : 0.0;
    for (int sweep = 0; sweep < 60; ++sweep) {
        bool changed = false;
        for (std::size_t p = 0; p + 1 < N; ++p)
            for (std::size_t q = p + 1; q < N; ++q) {
                if (!(std::abs(a[p][q]) > 1e-17 * std::sqrt(std::abs(a[p][p] * a[q][q])))) continue;
                changed = true;
                const double theta = (a[q][q] - a[p][p]) / (2.0 * a[p][q]);
                const double t = (theta >= 0.0 ? 1.0 : -1.0) / (std::abs(theta) + std::sqrt(theta * theta + 1.0));
                const double c = 1.0 / std::sqrt(t * t + 1.0), s = t * c;
                for (std::size_t k = 0; k < N; ++k) {
                    const double x = a[k][p], y = a[k][q];
                    a[k][p] = c * x - s * y;
                    a[k][q] = s * x + c * y;
                }
                for (std::size_t k = 0; k < N; ++k) {
                    const double x = a[p][k], y = a[q][k];
                    a[p][k] = c * x - s * y;
                    a[q][k] = s * x + c * y;
                }
                a[p][q] = a[q][p] = 0.0;
                for (std::size_t k = 0; k < N; ++k) {
                    const double x = v[k][p], y = v[k][q];
                    v[k][p] = c * x - s * y;
                    v[k][q] = s * x + c * y;
                }
            }
        if (!changed) break;
    }
    for (std::size_t i = 0; i < N; ++i) w[i] = a[i][i];
}

}  // namespace bod
