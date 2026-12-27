// rns510inflate -- FLAT_COMPRESSED blocks (zlib streams) inflated on all
// cores. See rns510core.h.
#include "rns510core.h"

#include <algorithm>
#include <atomic>
#include <thread>
#include <vector>

#include "zlib.h"

namespace {
bool inflate_one(const uint8_t* src, size_t n, uint8_t* dst, size_t cap, size_t want) {
    z_stream z{};
    if (inflateInit(&z) != Z_OK) return false;
    z.next_in = const_cast<Bytef*>(src);
    z.avail_in = static_cast<uInt>(n);
    z.next_out = dst;
    z.avail_out = static_cast<uInt>(cap);
    int rc = inflate(&z, Z_FINISH);
    size_t got = cap - z.avail_out;
    inflateEnd(&z);
    return rc == Z_STREAM_END && got == want;
}
}  // namespace

extern "C" {

int64_t rc_inflate_blocks(const uint8_t* comp, const uint32_t* offsets, int64_t first, int64_t last,
                          int64_t block_size, int64_t total_size, uint8_t* out, int32_t threads) {
    if (last <= first) return 0;
    std::atomic<int64_t> next{first};
    std::atomic<bool> failed{false};
    auto work = [&]() {
        for (int64_t k; (k = next.fetch_add(1)) < last && !failed.load();) {
            int64_t start = k * block_size;
            int64_t want = std::min<int64_t>(block_size, total_size - start);
            if (want <= 0) continue;
            if (!inflate_one(comp + offsets[k], offsets[k + 1] - offsets[k], out + (k - first) * block_size,
                             static_cast<size_t>(want), static_cast<size_t>(want)))
                failed = true;
        }
    };
    int nt = std::max(1, std::min<int>(threads, static_cast<int>(last - first)));
    std::vector<std::thread> pool;
    for (int t = 1; t < nt; ++t) pool.emplace_back(work);
    work();
    for (auto& th : pool) th.join();
    if (failed) return -1;
    return std::min<int64_t>(last * block_size, total_size) - first * block_size;
}

}  // extern "C"
