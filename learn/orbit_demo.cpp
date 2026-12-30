// Build with Simulation/od/cpp/orbit.cpp. SI units, inertial coordinates.
// Optional output: one circular track for adapter.trajectory.Trajectory only.
#include "orbit.hpp"
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>

template<class T> void put(std::ostream& out, T value) {
    out.write(reinterpret_cast<const char*>(&value), sizeof value);
}

int main(int argc, char** argv) {
    const double r = bod::EARTH_RADIUS + 550000.0;
    const double v = std::sqrt(bod::MU / r);
    const double omega = v / r;
    const double period = 2.0 * bod::PI / omega;
    const bod::State initial{r, 0, 0, 0, v, 0};
    auto at = [&](double t) { return bod::propagate(initial, t, nullptr); };
    std::cout << "seconds,x_m,y_m,z_m,error_m\n" << std::fixed << std::setprecision(8);
    for (double t : {0.0, 60.0, period / 4, period / 2, period}) {
        const auto p = at(t);
        // Independent circular solution checks both radius and phase.
        const double error = std::hypot(p[0] - r * std::cos(omega*t),
                                        p[1] - r * std::sin(omega*t), p[2]);
        std::cout << t << ',' << p[0] << ',' << p[1] << ',' << p[2] << ',' << error << '\n';
        if (!(error < 0.001)) return 1;
    }
    if (argc == 1) return 0;
    std::uint16_t endian = 1;
    if (argc != 2 || *reinterpret_cast<unsigned char*>(&endian) != 1 || sizeof(double) != 8)
        return 2;
    if (std::ifstream(argv[1], std::ios::binary)) {
        std::cerr << "Choose a new output file.\n";
        return 3;
    }
    std::ofstream out(argv[1], std::ios::binary);
    out.write("BSTTRJ02", 8);
    put(out, std::uint32_t{2});  // format version
    put(out, std::uint32_t{1});  // entities
    put(out, std::uint64_t{31}); // samples
    put(out, 2.0); put(out, 60.0);
    for (int i = 0; i <= 30; ++i) {
        const auto p = at(i * 2.0);
        for (double x : p) put(out, x);
        // v = omega cross p only for our circular fixture in the XY plane.
        put(out, -omega * p[1]); put(out, omega * p[0]); put(out, 0.0);
    }
    out.close();
    return out ? 0 : 4;
}
