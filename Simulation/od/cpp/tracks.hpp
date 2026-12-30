// The tracks file (tracks.bin, version 2; layout in 02 section 5) in memory. M2 and M3 exchange exactly these bytes.
#pragma once

#include <array>
#include <cstdint>
#include <string>
#include <vector>

namespace bod {

struct Tracklet {
    int32_t observer, satellite, n_detections;
    double t_start, t_end, t_ref;                   // t_ref: time of the candidate orbits
    std::vector<std::array<double, 12>> samples;    // t, u[3], sigma, position[3], velocity[3], error of the position
    std::vector<std::array<double, 28>> candidates; // state[6], chi2, upper triangle of the covariance
};

struct Tracks {
    std::vector<Tracklet> list;
    std::string meta;                               // JSON text
};

std::vector<uint8_t> encode(const Tracks &tracks);
Tracks decode(const uint8_t *data, uint64_t size);  // throws InputError

}  // namespace bod
