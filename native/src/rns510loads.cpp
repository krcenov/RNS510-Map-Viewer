// rns510loads -- the big loads after the disc opens: POI coordinates,
// eeuz.prd's house-number ranges in one pass, and eeu.rd's distinct street
// names. See rns510core.h.
#include "rns510core.h"
#include "blob.h"

#include <algorithm>
#include <cstring>
#include <future>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

namespace {

inline uint32_t le32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

// Every other bit (0, 2, 4 ... 62) of v packed into the low 32 bits.
inline uint64_t compact_even_bits(uint64_t v) {
    v &= 0x5555555555555555ull;
    v = (v | (v >> 1)) & 0x3333333333333333ull;
    v = (v | (v >> 2)) & 0x0f0f0f0f0f0f0f0full;
    v = (v | (v >> 4)) & 0x00ff00ff00ff00ffull;
    v = (v | (v >> 8)) & 0x0000ffff0000ffffull;
    v = (v | (v >> 16)) & 0x00000000ffffffffull;
    return v;
}

inline uint64_t hash_raw(const uint8_t* p, size_t n) {
    uint64_t h = 0xcbf29ce484222325ull ^ (n * 0x9E3779B97F4A7C15ull);
    size_t i = 0;
    for (; i + 8 <= n; i += 8) {
        uint64_t w;
        std::memcpy(&w, p + i, 8);
        h = (h ^ w) * 0xbf58476d1ce4e5b9ull;
        h ^= h >> 31;
    }
    uint64_t w = 0;
    std::memcpy(&w, p + i, n - i);
    h = (h ^ w) * 0x94d049bb133111ebull;
    h ^= h >> 29;
    return h;
}

void latin1_utf8(const uint8_t* p, size_t n, std::string& out) {
    for (size_t i = 0; i < n; ++i) {
        uint8_t c = p[i];
        if (c < 0x80) {
            out.push_back(static_cast<char>(c));
        } else {
            out.push_back(static_cast<char>(0xC0 | (c >> 6)));
            out.push_back(static_cast<char>(0x80 | (c & 0x3F)));
        }
    }
}

}  // namespace

extern "C" {

void rc_morton_decode(const int64_t* coords, int64_t n, double* lon, double* lat) {
    for (int64_t i = 0; i < n; ++i) {
        uint64_t u = static_cast<uint64_t>(coords[i]);
        // the same operations, in the same order, as the numpy decode had
        lon[i] = static_cast<double>(compact_even_bits(u)) / 4294967296.0 * 360.0 - 180.0;
        lat[i] = static_cast<double>(compact_even_bits(u >> 1)) / 4294967296.0 * 360.0 - 180.0;
    }
}

rc_ints* rc_prd_ranges(const uint8_t* comp, const uint32_t* offsets, int64_t n_blocks, int64_t block_size,
                       int64_t total_size, int64_t header, int32_t threads) {
    // Pieces of the decompressed file are inflated on threads while the
    // previous piece's records are walked; a record cut by a piece end is
    // carried into the next piece (a record is at most 1+255+1+255+12 bytes).
    constexpr int64_t kRoom = 1024;
    const int64_t piece_blocks = 4096;
    const int64_t piece_bytes = piece_blocks * block_size;
    int nt = std::max(1, threads - 1);
    std::vector<uint8_t> buf[2];
    buf[0].resize(static_cast<size_t>(kRoom + piece_bytes));
    buf[1].resize(static_cast<size_t>(kRoom + piece_bytes));
    auto inflate_piece = [&](int64_t p, int slot) -> int64_t {
        int64_t a = p * piece_blocks, b = std::min(a + piece_blocks, n_blocks);
        return rc_inflate_blocks(comp, offsets, a, b, block_size, total_size, buf[slot].data() + kRoom, nt);
    };
    // the first entry of each road id with a range (the entries of one road
    // all carry the same range); a bitmap remembers which ids were taken
    std::vector<uint8_t> seen(1u << 20, 0);
    struct Entry { uint32_t id, lo, hi; };
    std::vector<Entry> got;
    got.reserve(4u << 20);
    bool failed = false;
    const int64_t n_pieces = (n_blocks + piece_blocks - 1) / piece_blocks;
    int64_t tail_len = 0;
    uint8_t tail[kRoom];
    int64_t skip = header;
    std::future<int64_t> next;
    int64_t size = n_pieces ? inflate_piece(0, 0) : 0;
    for (int64_t p = 0; p < n_pieces && !failed; ++p) {
        int slot = static_cast<int>(p & 1);
        if (size < 0) { failed = true; break; }
        if (p + 1 < n_pieces) next = std::async(std::launch::async, inflate_piece, p + 1, slot ^ 1);
        uint8_t* d = buf[slot].data() + kRoom;
        int64_t n = size;
        if (skip > 0) {
            int64_t k = std::min(skip, n);
            d += k;
            n -= k;
            skip -= k;
        }
        // the carried bytes go right before this piece
        d -= tail_len;
        n += tail_len;
        std::memcpy(d, tail, static_cast<size_t>(tail_len));
        int64_t pos = 0;
        while (pos < n) {
            int64_t q = pos;
            q += 1 + d[q];
            if (q >= n) break;
            q += 1 + d[q];
            if (q + 12 > n) break;
            uint32_t r = le32(d + q), lo = le32(d + q + 4), hi = le32(d + q + 8);
            if (hi) {
                if ((r >> 3) >= seen.size()) seen.resize(static_cast<size_t>(r >> 3) * 2 + 1, 0);
                uint8_t& byte = seen[r >> 3];
                uint8_t bit = static_cast<uint8_t>(1u << (r & 7));
                if (!(byte & bit)) {
                    byte |= bit;
                    got.push_back({r, lo, hi});
                }
            }
            pos = q + 12;
        }
        tail_len = n - pos;
        if (tail_len > kRoom) { failed = true; break; }
        std::memcpy(tail, d + pos, static_cast<size_t>(tail_len));
        if (p + 1 < n_pieces) size = next.get();
    }
    if (next.valid()) next.wait();
    if (failed) return nullptr;
    std::sort(got.begin(), got.end(), [](const Entry& x, const Entry& y) { return x.id < y.id; });
    auto* r = new rc_ints();
    r->ncols = 3;
    r->nrows = static_cast<int64_t>(got.size());
    r->v.resize(static_cast<size_t>(3 * r->nrows));
    int64_t* ids = r->v.data();
    int64_t* los = ids + r->nrows;
    int64_t* his = los + r->nrows;
    for (int64_t i = 0; i < r->nrows; ++i) {
        ids[i] = got[static_cast<size_t>(i)].id;
        los[i] = got[static_cast<size_t>(i)].lo;
        his[i] = got[static_cast<size_t>(i)].hi;
    }
    return r;
}

rc_blob* rc_rd_distinct_names(const uint8_t* body, int64_t n, int64_t rec_size, int64_t off, int64_t size) {
    // One pass over the fixed records: names cut at the first NUL, Latin-1,
    // de-duplicated on their raw bytes (Latin-1 -> UTF-8 is one to one), so
    // only the distinct names are converted. Empty names are left out.
    // The distinct raw names, back to back (compact: the duplicate checks
    // stay in it instead of reaching back into the records), and a hash
    // table of slots (32-bit hash tag << 32 | distinct index).
    std::string raw;
    raw.reserve(48u << 20);
    std::vector<uint32_t> raw_at{0};
    raw_at.reserve(1u << 22);
    constexpr uint64_t kEmpty = ~0ull;
    size_t cap = 1u << 23;
    std::vector<uint64_t> slots(cap, kEmpty);
    auto place = [&](uint64_t h, uint32_t k) {
        size_t s = static_cast<size_t>(h) & (cap - 1);
        while (slots[s] != kEmpty) s = (s + 1) & (cap - 1);
        slots[s] = ((h >> 32) << 32) | k;
    };
    for (int64_t i = 0; i < n; ++i) {
        const uint8_t* p = body + i * rec_size + off;
        const void* z = std::memchr(p, 0, static_cast<size_t>(size));
        size_t len = z ? static_cast<size_t>(static_cast<const uint8_t*>(z) - p) : static_cast<size_t>(size);
        if (!len) continue;
        uint64_t h = hash_raw(p, len);
        uint64_t tag = h >> 32;
        size_t s = static_cast<size_t>(h) & (cap - 1);
        bool dup = false;
        while (slots[s] != kEmpty) {
            uint64_t v = slots[s];
            if ((v >> 32) == tag) {
                uint32_t k = static_cast<uint32_t>(v);
                size_t kl = raw_at[k + 1] - raw_at[k];
                if (kl == len && std::memcmp(raw.data() + raw_at[k], p, len) == 0) { dup = true; break; }
            }
            s = (s + 1) & (cap - 1);
        }
        if (dup) continue;
        uint32_t k = static_cast<uint32_t>(raw_at.size() - 1);
        raw.append(reinterpret_cast<const char*>(p), len);
        raw_at.push_back(static_cast<uint32_t>(raw.size()));
        slots[s] = (tag << 32) | k;
        if ((raw_at.size() - 1) * 2 > cap) {   // grow: re-place the distinct names
            cap <<= 1;
            std::vector<uint64_t>(cap, kEmpty).swap(slots);
            for (uint32_t j = 0; j + 1 < raw_at.size(); ++j)
                place(hash_raw(reinterpret_cast<const uint8_t*>(raw.data()) + raw_at[j], raw_at[j + 1] - raw_at[j]), j);
        }
    }
    std::vector<uint64_t>().swap(slots);
    const size_t nd = raw_at.size() - 1;
    // as UTF-8, in byte order (= code point order, Python's sorted())
    std::string all;
    all.reserve(raw.size() + raw.size() / 8);
    std::vector<int64_t> starts;
    starts.reserve(nd + 1);
    for (size_t k = 0; k < nd; ++k) {
        starts.push_back(static_cast<int64_t>(all.size()));
        latin1_utf8(reinterpret_cast<const uint8_t*>(raw.data()) + raw_at[k], raw_at[k + 1] - raw_at[k], all);
    }
    starts.push_back(static_cast<int64_t>(all.size()));
    std::string().swap(raw);
    auto view = [&](uint32_t k) {
        return std::string_view(all.data() + starts[k], static_cast<size_t>(starts[k + 1] - starts[k]));
    };
    std::vector<uint32_t> order = rc_sorted_order(nd, view);
    auto* out = new rc_blob();
    out->data.reserve(all.size() + order.size());
    out->offs.reserve(order.size() + 1);
    for (uint32_t k : order) out->add(view(k));
    return out;
}

}  // extern "C"
