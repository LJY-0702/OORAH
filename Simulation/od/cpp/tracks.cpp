#include "tracks.hpp"

#include <cmath>
#include <cstring>

#include "common.hpp"

namespace {

constexpr char MAGIC[] = "BSTODTRK";
constexpr uint32_t VERSION = 2;
constexpr std::size_t HEADER = 48, CHECKED_FROM = 16;

uint32_t crc32(const uint8_t *data, std::size_t size) {
    static const std::array<uint32_t, 256> table = [] {
        std::array<uint32_t, 256> made{};
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t x = i;
            for (int k = 0; k < 8; ++k) x = x & 1 ? 0xEDB88320u ^ (x >> 1) : x >> 1;
            made[i] = x;
        }
        return made;
    }();
    uint32_t crc = 0xFFFFFFFFu;
    for (std::size_t i = 0; i < size; ++i) crc = table[(crc ^ data[i]) & 0xFF] ^ (crc >> 8);
    return ~crc;
}

// The file is little-endian, as are all processors this runs on (x86-64, arm64).
struct Writer {
    std::vector<uint8_t> bytes;
    template <class T>
    void put(const T &value) {
        const auto *p = reinterpret_cast<const uint8_t *>(&value);
        bytes.insert(bytes.end(), p, p + sizeof value);
    }
};

struct Reader {
    const uint8_t *at;
    template <class T>
    T get() {
        T value;
        std::memcpy(&value, at, sizeof value);
        at += sizeof value;
        return value;
    }
};

template <std::size_t N>
std::vector<std::array<double, N>> rows(Reader &from, std::size_t count) {
    std::vector<std::array<double, N>> out(count);
    for (auto &row : out) {
        row = from.get<std::array<double, N>>();
        for (double x : row)
            if (!std::isfinite(x)) throw bod::InputError("tracks: contains numbers that are not finite");
    }
    return out;
}

}  // namespace

std::vector<uint8_t> bod::encode(const Tracks &tracks) {
    uint64_t samples = 0, candidates = 0;
    for (const auto &x : tracks.list) {
        samples += x.samples.size();
        candidates += x.candidates.size();
    }
    Writer out;
    out.bytes.insert(out.bytes.end(), MAGIC, MAGIC + 8);
    out.put(VERSION);
    out.put(uint32_t{0});       // CRC, below
    for (uint64_t x : {uint64_t{tracks.list.size()}, samples, candidates, uint64_t{tracks.meta.size()}}) out.put(x);
    for (const auto &x : tracks.list)
        for (int32_t n : {x.observer, x.satellite, x.n_detections, int32_t(x.samples.size()), int32_t(x.candidates.size()), int32_t{0}}) out.put(n);
    for (const auto &x : tracks.list)
        for (double t : {x.t_start, x.t_end, x.t_ref}) out.put(t);
    for (const auto &x : tracks.list)
        for (const auto &row : x.samples) out.put(row);
    for (const auto &x : tracks.list)
        for (const auto &row : x.candidates) out.put(row);
    out.bytes.insert(out.bytes.end(), tracks.meta.begin(), tracks.meta.end());
    const uint32_t crc = crc32(out.bytes.data() + CHECKED_FROM, out.bytes.size() - CHECKED_FROM);
    std::memcpy(out.bytes.data() + 12, &crc, sizeof crc);
    return std::move(out.bytes);
}

bod::Tracks bod::decode(const uint8_t *data, uint64_t size) {
    if (size < HEADER || std::memcmp(data, MAGIC, 8) != 0) throw InputError("tracks: not a tracks file");
    Reader from{data + 8};
    if (from.get<uint32_t>() != VERSION) throw InputError("tracks: another version of the format");
    const auto crc = from.get<uint32_t>();
    const auto n = from.get<uint64_t>(), samples = from.get<uint64_t>(), candidates = from.get<uint64_t>(), meta = from.get<uint64_t>();
    if (n > size || samples > size || candidates > size || meta > size || size != HEADER + 48 * n + 96 * samples + 224 * candidates + meta)
        throw InputError("tracks: wrong length");
    if (crc32(data + CHECKED_FROM, size - CHECKED_FROM) != crc) throw InputError("tracks: checksum differs");
    Tracks out;
    std::vector<std::array<int32_t, 2>> counts;
    uint64_t sum_samples = 0, sum_candidates = 0;
    for (uint64_t i = 0; i < n; ++i) {
        const auto c = from.get<std::array<int32_t, 6>>();
        if (c[0] < 0 || c[1] < 0 || c[2] < 0 || c[3] < 2 || c[4] < 0 || c[5] != 0) throw InputError("tracks: impossible counts");
        out.list.push_back({c[0], c[1], c[2], 0.0, 0.0, 0.0, {}, {}});
        counts.push_back({c[3], c[4]});
        sum_samples += c[3];
        sum_candidates += c[4];
    }
    if (sum_samples != samples || sum_candidates != candidates) throw InputError("tracks: counts do not add up");
    for (auto &x : out.list) {
        const auto t = rows<3>(from, 1)[0];
        x.t_start = t[0], x.t_end = t[1], x.t_ref = t[2];
    }
    for (std::size_t i = 0; i < n; ++i) {
        out.list[i].samples = rows<12>(from, counts[i][0]);
        for (std::size_t k = 0; k < out.list[i].samples.size(); ++k)
            if (!(out.list[i].samples[k][4] > 0.0) || (k && !(out.list[i].samples[k][0] > out.list[i].samples[k - 1][0])))
                throw InputError("tracks: sigma must be > 0 and times must increase");
    }
    for (std::size_t i = 0; i < n; ++i) out.list[i].candidates = rows<28>(from, counts[i][1]);
    out.meta.assign(reinterpret_cast<const char *>(from.at), meta);
    return out;
}
