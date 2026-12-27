// rns510core -- see rns510core.h.
#include "rns510core.h"
#include "blob.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <cstring>
#include <functional>
#include <string>
#include <string_view>
#include <vector>
#include <unordered_set>

namespace {

struct CaseEntry {
    uint32_t cp;
    const char* utf8;
};
#include "casemap.inc"

}  // namespace

namespace {

// --- UTF-8 ---------------------------------------------------------------
// Decodes one code point at s[i]; advances i. Invalid bytes decode as
// themselves (0xFFFFFFFF marks them) and advance by one.
inline uint32_t next_cp(std::string_view s, size_t& i) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    if (c < 0x80) { ++i; return c; }
    int n = (c >= 0xF0 && c <= 0xF4) ? 3 : (c >= 0xE0 && c <= 0xEF) ? 2 : (c >= 0xC2 && c <= 0xDF) ? 1 : -1;
    if (n < 0 || i + static_cast<size_t>(n) >= s.size()) { ++i; return 0xFFFFFFFFu; }
    uint32_t cp = c & (0x3F >> n);
    for (int k = 1; k <= n; ++k) {
        unsigned char d = static_cast<unsigned char>(s[i + k]);
        if ((d & 0xC0) != 0x80) { ++i; return 0xFFFFFFFFu; }
        cp = (cp << 6) | (d & 0x3F);
    }
    i += n + 1;
    return cp;
}

inline void put_cp(std::string& out, uint32_t cp) {
    if (cp < 0x80) out.push_back(static_cast<char>(cp));
    else if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

bool valid_utf8(std::string_view s) {
    // Python's strict UTF-8 decoder: no overlongs, surrogates or > U+10FFFF.
    size_t i = 0;
    while (i < s.size()) {
        unsigned char c = static_cast<unsigned char>(s[i]);
        if (c < 0x80) { ++i; continue; }
        int n;
        uint32_t cp, minv;
        if (c >= 0xC2 && c <= 0xDF) { n = 1; cp = c & 0x1F; minv = 0x80; }
        else if (c >= 0xE0 && c <= 0xEF) { n = 2; cp = c & 0x0F; minv = 0x800; }
        else if (c >= 0xF0 && c <= 0xF4) { n = 3; cp = c & 0x07; minv = 0x10000; }
        else return false;
        if (i + static_cast<size_t>(n) >= s.size()) return false;
        for (int k = 1; k <= n; ++k) {
            unsigned char d = static_cast<unsigned char>(s[i + k]);
            if ((d & 0xC0) != 0x80) return false;
            cp = (cp << 6) | (d & 0x3F);
        }
        if (cp < minv || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return false;
        i += n + 1;
    }
    return true;
}

void latin1_to_utf8(std::string_view s, std::string& out) {
    for (unsigned char c : s) put_cp(out, c);
}

template <size_t N>
const char* lookup(const CaseEntry (&table)[N], uint32_t cp) {
    size_t lo = 0, hi = N;
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        if (table[mid].cp < cp) lo = mid + 1;
        else hi = mid;
    }
    return (lo < N && table[lo].cp == cp) ? table[lo].utf8 : nullptr;
}

bool is_space(uint32_t cp) {
    return std::binary_search(std::begin(SPACE_CPS), std::end(SPACE_CPS), cp);
}

// Python str.lower (mode 0) / str.upper (mode 1) of valid UTF-8.
void fold_into(std::string_view s, int mode, std::string& out) {
    size_t i = 0;
    while (i < s.size()) {
        size_t start = i;
        uint32_t cp = next_cp(s, i);
        const char* m = nullptr;
        if (cp != 0xFFFFFFFFu) {
            if (cp < 0x80) {
                char ch = static_cast<char>(cp);
                if (mode == 1 && ch >= 'a' && ch <= 'z') ch = static_cast<char>(ch - 32);
                else if (mode == 0 && ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch + 32);
                out.push_back(ch);
                continue;
            }
            m = mode == 1 ? lookup(UPPER_MAP, cp) : lookup(LOWER_MAP, cp);
        }
        if (m) out.append(m);
        else out.append(s.data() + start, i - start);
    }
}

// Python str.strip() (Unicode white space at both ends).
std::string_view strip(std::string_view s) {
    size_t b = 0;
    while (b < s.size()) {
        size_t j = b;
        uint32_t cp = next_cp(s, j);
        if (cp == 0xFFFFFFFFu || !is_space(cp)) break;
        b = j;
    }
    size_t e = s.size();
    while (e > b) {
        size_t k = e - 1;
        while (k > b && (static_cast<unsigned char>(s[k]) & 0xC0) == 0x80) --k;
        size_t j = k;
        uint32_t cp = next_cp(s, j);
        if (cp == 0xFFFFFFFFu || j != e || !is_space(cp)) break;
        e = k;
    }
    return s.substr(b, e - b);
}

// 64-bit hash, 8 bytes at a time (multiply-xorshift mixing).
inline uint64_t hash_bytes(std::string_view s) {
    uint64_t h = 0x9E3779B97F4A7C15ull ^ (s.size() * 0xff51afd7ed558ccdull);
    size_t i = 0;
    for (; i + 8 <= s.size(); i += 8) {
        uint64_t w;
        std::memcpy(&w, s.data() + i, 8);
        h = (h ^ w) * 0xbf58476d1ce4e5b9ull;
        h ^= h >> 31;
    }
    uint64_t w = 0;
    std::memcpy(&w, s.data() + i, s.size() - i);
    h = (h ^ w) * 0x94d049bb133111ebull;
    h ^= h >> 29;
    return h;
}

inline uint32_t rd_u32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

}  // namespace

void rc_fold_utf8(std::string_view s, int mode, std::string& out) { fold_into(s, mode, out); }

extern "C" {

int32_t rc_version(void) { return 1; }

const char* rc_blob_data(const rc_blob* b) { return b->data.data(); }
int64_t rc_blob_size(const rc_blob* b) { return static_cast<int64_t>(b->data.size()); }
int64_t rc_blob_count(const rc_blob* b) { return b->count(); }
const int64_t* rc_blob_offsets(const rc_blob* b) { return b->offs.data(); }
const int64_t* rc_blob_aux(const rc_blob* b) { return b->aux.empty() ? nullptr : b->aux.data(); }
void rc_blob_free(rc_blob* b) { delete b; }

rc_blob* rc_blob_from_joined(const char* data, int64_t size, char sep) {
    auto* b = new rc_blob();
    b->data.reserve(static_cast<size_t>(size) + 1);
    std::string_view s(data, static_cast<size_t>(size));
    size_t start = 0;
    for (;;) {
        size_t p = s.find(sep, start);
        if (p == std::string_view::npos) {
            b->add(s.substr(start));
            break;
        }
        b->add(s.substr(start, p - start));
        start = p + 1;
    }
    return b;
}

rc_blob* rc_fixed_names(const uint8_t* body, int64_t n, int64_t rec_size, int64_t off, int64_t size,
                        int32_t encoding) {
    auto* b = new rc_blob();
    b->offs.reserve(static_cast<size_t>(n) + 1);
    std::string tmp;
    for (int64_t i = 0; i < n; ++i) {
        const char* p = reinterpret_cast<const char*>(body + i * rec_size + off);
        size_t len = 0;
        while (len < static_cast<size_t>(size) && p[len] != '\0') ++len;
        std::string_view raw(p, len);
        tmp.clear();
        if (encoding == 1 && valid_utf8(raw)) tmp.assign(raw);
        else latin1_to_utf8(raw, tmp);
        b->add(tmp);
    }
    return b;
}

rc_blob* rc_distinct(const rc_blob* in) {
    // Open-addressing hash set of item indices (many repeats), then sort
    // only the distinct items.
    const int64_t n = in->count();
    size_t cap = 1024;
    while (cap < static_cast<size_t>(n / 2) * 2 + 16) cap <<= 1;
    std::vector<int64_t> slots(cap, -1);
    std::vector<std::string_view> items;
    size_t used = 0;
    auto grow = [&]() {
        size_t ncap = cap << 1;
        std::vector<int64_t> ns(ncap, -1);
        for (int64_t idx : slots) {
            if (idx < 0) continue;
            size_t h = static_cast<size_t>(hash_bytes(in->item(idx))) & (ncap - 1);
            while (ns[h] >= 0) h = (h + 1) & (ncap - 1);
            ns[h] = idx;
        }
        slots.swap(ns);
        cap = ncap;
    };
    for (int64_t i = 0; i < n; ++i) {
        std::string_view s = in->item(i);
        if (s.empty()) continue;
        size_t h = static_cast<size_t>(hash_bytes(s)) & (cap - 1);
        bool dup = false;
        while (slots[h] >= 0) {
            if (in->item(slots[h]) == s) { dup = true; break; }
            h = (h + 1) & (cap - 1);
        }
        if (dup) continue;
        slots[h] = i;
        items.push_back(s);
        if (++used * 2 > cap) grow();
    }
    std::sort(items.begin(), items.end());
    auto* b = new rc_blob();
    for (auto s : items) b->add(s);
    return b;
}

rc_blob* rc_upper_sorted_unique(const rc_blob* in) {
    std::vector<std::string> items;
    items.reserve(static_cast<size_t>(in->count()));
    for (int64_t i = 0; i < in->count(); ++i) {
        std::string_view s = in->item(i);
        if (s.empty()) continue;
        std::string u;
        fold_into(strip(s), 1, u);
        items.push_back(std::move(u));
    }
    // UTF-8 byte order is code point order: the same as Python's sorted().
    std::sort(items.begin(), items.end());
    items.erase(std::unique(items.begin(), items.end()), items.end());
    auto* b = new rc_blob();
    for (auto& s : items) b->add(s);
    return b;
}

void rc_rd_scan(const uint8_t* body, int64_t n, int32_t* lon, int32_t* lat, uint8_t* flags) {
    constexpr int W = 43;   // name field width
    auto letter = [](uint8_t c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'); };
    auto digit = [](uint8_t c) { return c >= '0' && c <= '9'; };
    for (int64_t i = 0; i < n; ++i) {
        const uint8_t* r = body + i * 67;
        lon[i] = static_cast<int32_t>(rd_u32(r + 8));
        lat[i] = static_cast<int32_t>(rd_u32(r + 12));
        uint8_t f = r[7] & 1;
        if (f) {
            const uint8_t* nm = r + 24;
            auto at = [&](int pos) -> uint8_t { return pos < W ? nm[pos] : 0; };
            int len = 0;
            while (len < W && nm[len]) ++len;
            int p = 0;
            while (p < W && letter(nm[p])) ++p;
            int q = p + (at(p) == '-');
            int e = q;
            while (e < W && digit(nm[e])) ++e;
            int after = e + (letter(at(e)) ? 1 : 0);
            bool ends = after == len || (at(after) == 10 && after + 1 == len);
            if (p <= 4 && e - q >= 1 && e - q <= 5 && ends) f |= 2;
        }
        flags[i] = f;
    }
}

rc_blob* rc_place_parts(const rc_blob* in, const int64_t* idx, int64_t n) {
    auto* b = new rc_blob();
    int64_t count = idx ? n : in->count();
    for (int64_t k = 0; k < count; ++k) {
        int64_t i = idx ? idx[k] : k;
        if (i < 0 || i >= in->count()) continue;
        std::string_view s = in->item(i);
        size_t comma = s.find(',');
        std::string_view part = strip(comma == std::string_view::npos ? s : s.substr(0, comma));
        if (!part.empty()) b->add(part);
    }
    return b;
}

rc_blob* rc_fold(const rc_blob* in, int32_t mode) {
    auto* b = new rc_blob();
    b->offs.reserve(in->offs.size());
    std::string tmp;
    for (int64_t i = 0; i < in->count(); ++i) {
        tmp.clear();
        fold_into(in->item(i), mode, tmp);
        b->add(tmp);
    }
    b->aux = in->aux;
    return b;
}

int64_t rc_find(const rc_blob* hay, const char* needle, int64_t needle_len, int64_t* out, int64_t cap,
                int64_t* total) {
    int64_t written = 0, found = 0;
    if (needle_len <= 0) {
        if (total) *total = 0;
        return 0;
    }
    // One pass over the whole data; a hit is credited to the item holding it
    // (items are NUL-separated and the needle has no NUL, so a hit never
    // spans two items).
    std::string_view data(hay->data);
    std::string_view nd(needle, static_cast<size_t>(needle_len));
    std::boyer_moore_horspool_searcher<std::string_view::const_iterator> searcher(nd.begin(), nd.end());
    auto it = data.begin();
    const auto& offs = hay->offs;
    int64_t item = 0;
    while (true) {
        auto hit = std::search(it, data.end(), searcher);
        if (hit == data.end()) break;
        int64_t pos = hit - data.begin();
        // the item containing pos
        item = static_cast<int64_t>(std::upper_bound(offs.begin() + item, offs.end(), pos) - offs.begin()) - 1;
        ++found;
        if (written < cap) out[written++] = item;
        it = data.begin() + offs[item + 1];   // next item
        if (it >= data.end()) break;
    }
    if (total) *total = found;
    return written;
}

int64_t rc_next_chars(const rc_blob* sorted, int64_t lo, int64_t hi, int64_t skip_chars, int32_t* out,
                      int64_t cap) {
    std::vector<uint32_t> seen;
    lo = std::max<int64_t>(lo, 0);
    hi = std::min<int64_t>(hi, sorted->count());
    uint32_t last = 0xFFFFFFFFu;
    for (int64_t i = lo; i < hi; ++i) {
        std::string_view s = sorted->item(i);
        size_t j = 0;
        int64_t k = 0;
        while (k < skip_chars && j < s.size()) { next_cp(s, j); ++k; }
        if (k < skip_chars || j >= s.size()) continue;
        uint32_t cp = next_cp(s, j);
        if (cp != last) {
            seen.push_back(cp);
            last = cp;
        }
    }
    std::sort(seen.begin(), seen.end());
    seen.erase(std::unique(seen.begin(), seen.end()), seen.end());
    int64_t n = 0;
    for (uint32_t cp : seen) {
        if (n < cap) out[n] = static_cast<int32_t>(cp);
        ++n;
    }
    return n;
}

rc_blob* rc_il_entries(const uint8_t* body, int64_t size) {
    auto* b = new rc_blob();
    std::string tmp;
    int64_t pos = 0;
    while (pos < size) {
        if (pos + 11 > size) break;
        uint32_t rec = rd_u32(body + pos);
        pos += 11;
        const void* z = std::memchr(body + pos, 0, static_cast<size_t>(size - pos));
        if (!z) break;
        int64_t end = static_cast<const uint8_t*>(z) - body;
        tmp.clear();
        latin1_to_utf8(std::string_view(reinterpret_cast<const char*>(body + pos), static_cast<size_t>(end - pos)), tmp);
        b->add(tmp);
        b->aux.push_back(rec);
        pos = end + 1;
    }
    return b;
}

}  // extern "C"

struct rc_prd_stream {
    int64_t skip;                 // header bytes still to skip
    std::vector<uint8_t> tail;    // an unfinished record from the last piece
    std::vector<int64_t> ids, lo, hi;
};

namespace {
// Walks the complete records of data[0, size); returns where the first
// unfinished one starts.
int64_t prd_records(rc_prd_stream* s, const uint8_t* d, int64_t size) {
    int64_t pos = 0;
    while (pos < size) {
        int64_t p = pos;
        p += 1 + d[p];
        if (p >= size) break;
        p += 1 + d[p];
        if (p + 12 > size) break;
        uint32_t r = rd_u32(d + p), a = rd_u32(d + p + 4), c = rd_u32(d + p + 8);
        if (c) {
            s->ids.push_back(r);
            s->lo.push_back(a);
            s->hi.push_back(c);
        }
        pos = p + 12;
    }
    return pos;
}
}  // namespace

extern "C" {

rc_prd_stream* rc_prd_stream_new(int64_t header) {
    auto* s = new rc_prd_stream();
    s->skip = header;
    return s;
}

void rc_prd_stream_feed(rc_prd_stream* s, const uint8_t* data, int64_t size) {
    if (s->skip > 0) {
        int64_t k = std::min(s->skip, size);
        data += k;
        size -= k;
        s->skip -= k;
    }
    if (size <= 0) return;
    if (!s->tail.empty()) {
        // finish the carried record with the start of this piece (a record
        // is at most 1 + 255 + 1 + 255 + 12 bytes)
        size_t need = std::min<int64_t>(size, 600);
        std::vector<uint8_t> joined(s->tail);
        joined.insert(joined.end(), data, data + need);
        int64_t used = prd_records(s, joined.data(), static_cast<int64_t>(joined.size()));
        if (used < static_cast<int64_t>(s->tail.size())) {   // still unfinished: keep collecting
            s->tail.assign(joined.begin(), joined.end());
            return;
        }
        int64_t from_piece = used - static_cast<int64_t>(s->tail.size());
        s->tail.clear();
        data += from_piece;
        size -= from_piece;
    }
    int64_t used = prd_records(s, data, size);
    s->tail.assign(data + used, data + size);
}

rc_ints* rc_prd_stream_finish(rc_prd_stream* s) {
    auto* r = new rc_ints();
    r->ncols = 3;
    r->nrows = static_cast<int64_t>(s->ids.size());
    r->v.reserve(static_cast<size_t>(3 * r->nrows));
    r->v.insert(r->v.end(), s->ids.begin(), s->ids.end());
    r->v.insert(r->v.end(), s->lo.begin(), s->lo.end());
    r->v.insert(r->v.end(), s->hi.begin(), s->hi.end());
    delete s;
    return r;
}

int64_t rc_kd_tile_boxes(const uint8_t* nodes, int64_t kd_cnt, int32_t min_long, int32_t min_lat, int32_t max_long,
                         int32_t max_lat, int64_t num_tiles, double* lon_min, double* lon_max, double* lat_min,
                         double* lat_max) {
    const double nan = std::numeric_limits<double>::quiet_NaN();
    for (int64_t t = 0; t < num_tiles; ++t) lon_min[t] = lon_max[t] = lat_min[t] = lat_max[t] = nan;
    if (kd_cnt <= 0) return 0;
    struct Item { int64_t idx; int64_t box[4]; };   // box: min_long, min_lat, max_long, max_lat
    std::vector<Item> stack;
    std::vector<uint8_t> visited(static_cast<size_t>(kd_cnt), 0);
    stack.push_back({0, {min_long, min_lat, max_long, max_lat}});
    int64_t found = 0;
    auto put = [&](int64_t tile, const int64_t* b) {
        if (tile < 0 || tile >= num_tiles) return;
        if (std::isnan(lon_min[tile])) ++found;
        lon_min[tile] = b[0] / 100000.0;
        lat_min[tile] = b[1] / 100000.0;
        lon_max[tile] = b[2] / 100000.0;
        lat_max[tile] = b[3] / 100000.0;
    };
    while (!stack.empty()) {
        Item it = stack.back();
        stack.pop_back();
        if (it.idx < 0 || it.idx >= kd_cnt || visited[static_cast<size_t>(it.idx)]) continue;
        visited[static_cast<size_t>(it.idx)] = 1;
        const uint8_t* n = nodes + it.idx * 13;
        int32_t edge = static_cast<int32_t>(rd_u32(n));
        int32_t lo_index = static_cast<int32_t>(rd_u32(n + 4));
        int32_t hi_index = static_cast<int32_t>(rd_u32(n + 8));
        uint8_t info = n[12];
        int axis = info & 1;
        Item lo{lo_index, {it.box[0], it.box[1], it.box[2], it.box[3]}};
        Item hi{hi_index, {it.box[0], it.box[1], it.box[2], it.box[3]}};
        lo.box[axis + 2] = edge;
        hi.box[axis] = static_cast<int64_t>(edge) + 1;
        if ((info >> 3) & 1) put(lo_index, lo.box);
        else if (!(((info >> 2) & 1) || ((info >> 1) & 1))) stack.push_back(lo);
        if ((info >> 7) & 1) put(hi_index, hi.box);
        else if (!(((info >> 6) & 1) || ((info >> 5) & 1))) stack.push_back(hi);
    }
    return found;
}

}  // extern "C"

struct rc_parcel {
    std::vector<int64_t> a[14];
};

namespace {
inline int64_t u16(const uint8_t* b, int64_t p) { return int64_t(b[p]) | (int64_t(b[p + 1]) << 8); }
inline int64_t i16(const uint8_t* b, int64_t p) { int64_t v = u16(b, p); return v >= 32768 ? v - 65536 : v; }
inline int64_t i32(const uint8_t* b, int64_t p) {
    int64_t v = u16(b, p) | (u16(b, p + 2) << 16);
    return v >= 2147483648LL ? v - 4294967296LL : v;
}

// parcel_reader.decode_positions(); false where the reference would raise.
bool positions(const uint8_t* b, int64_t blen, int64_t off, int64_t size, int64_t count,
               std::vector<int64_t>& lon_out, std::vector<int64_t>& lat_out) {
    lon_out.assign(static_cast<size_t>(count), 0);
    lat_out.assign(static_cast<size_t>(count), 0);
    int64_t end = off + size, pos = off, n_out = 0;
    while (pos + 10 <= end && n_out < count) {
        if (pos < 0 || pos + 10 > blen) return false;
        int64_t n = u16(b, pos);
        if (pos + 10 + 4 * n > end || pos + 10 + 4 * n > blen) return false;
        int64_t lon = i32(b, pos + 2), lat = i32(b, pos + 6);
        pos += 10;
        if (n_out + 1 + n > count) return false;
        lon_out[n_out] = lon;
        lat_out[n_out] = lat;
        ++n_out;
        for (int64_t k = 0; k < n; ++k) {
            lon += i16(b, pos);
            lat += i16(b, pos + 2);
            pos += 4;
            lon_out[n_out] = lon;
            lat_out[n_out] = lat;
            ++n_out;
        }
    }
    return n_out == count;
}
}  // namespace

extern "C" {

rc_parcel* rc_parcel_decode(const uint8_t* b, int64_t blen, int64_t pos_off, int64_t pos_size, int64_t pos_cnt,
                            int64_t exc_off, int64_t exc_size, int64_t exc_cnt, int64_t seg_off, int64_t seg_size,
                            int64_t seg_cnt, int64_t nodes_off, int64_t nodes_size, int64_t shp_off,
                            int64_t shp_cnt) {
    if (pos_cnt < 0 || exc_cnt < 0 || seg_cnt < 0 || shp_cnt < 0) return nullptr;
    std::vector<int64_t> p_lon, p_lat, e_lon, e_lat;
    if (!positions(b, blen, pos_off, pos_size, pos_cnt, p_lon, p_lat)) return nullptr;
    if (!positions(b, blen, exc_off, exc_size, exc_cnt, e_lon, e_lat)) return nullptr;

    auto* out = new rc_parcel();
    auto fail = [&]() -> rc_parcel* { delete out; return nullptr; };
    auto& seginfo = out->a[0];
    auto& left = out->a[1];
    auto& right = out->a[2];
    auto& marker = out->a[6];
    const size_t S = static_cast<size_t>(seg_cnt);
    seginfo.assign(S, 0); left.assign(S, 0); right.assign(S, 0); marker.assign(S, 0);
    std::vector<int64_t> restr_l(S, 0), restr_r(S, 0);

    // segments
    int64_t end = seg_off + seg_size, pos = seg_off;
    if (pos < 0) return fail();
    for (int64_t s = 0; s < seg_cnt; ++s) {
        if (pos >= end || pos >= blen) return fail();
        int64_t b0 = b[pos++];
        int64_t ext = (b0 >> 3) & 3, idx = b0 >> 5;
        for (int64_t k = 0; k < ext; ++k) {
            if (pos >= blen) return fail();
            idx |= int64_t(b[pos]) << (3 + 8 * k);
            ++pos;
        }
        if (b0 & 4) {
            if (pos + 2 > end || pos + 2 > blen) return fail();
            restr_l[s] = b[pos];
            restr_r[s] = b[pos + 1];
            pos += 2;
        }
        int64_t lft = 0, rgt = 0;
        if (b0 & 1) {
            if (pos + 2 > blen) return fail();
            lft = u16(b, pos);
            pos += 2;
        }
        if (b0 & 2) {
            if (pos + 2 > blen) return fail();
            rgt = u16(b, pos);
            pos += 2;
        }
        if (pos + 4 > end || pos + 4 > blen) return fail();
        pos += 3;
        if (b[pos] != 0) return fail();
        ++pos;
        seginfo[s] = idx;
        marker[s] = b0 & 3;
        left[s] = lft;
        right[s] = rgt;
    }
    if (pos > end) return fail();
    if (pos < end && shp_cnt) return fail();

    // nodes
    end = nodes_off + nodes_size;
    pos = nodes_off;
    if (pos < 0 || nodes_size < 0) return fail();
    int64_t max_nodes = nodes_size / 10 + 2;
    auto& ns_start = out->a[10];
    auto& ns_count = out->a[11];
    auto& slot_seg = out->a[12];
    auto& slot_side = out->a[13];
    ns_start.assign(static_cast<size_t>(max_nodes), -1);
    ns_count.assign(static_cast<size_t>(max_nodes), 0);
    slot_seg.reserve(static_cast<size_t>(nodes_size / 2 + 1));
    slot_side.reserve(static_cast<size_t>(nodes_size / 2 + 1));
    int64_t node_id = 0;
    while (pos < end) {
        if (pos >= blen) return fail();
        int64_t info0 = b[pos], count = info0 & 0x0F, hands, base, nslots, step, delta;
        if (count > 4) {
            if (pos + 20 > end || pos + 20 > blen) return fail();
            hands = b[pos + 1];
            base = pos + 4;
            nslots = std::min<int64_t>(count, 8);
            step = 20;
            delta = 2;
        } else {
            if (pos + 10 > end || pos + 10 > blen) return fail();
            hands = info0 >> 4;
            base = pos + 2;
            nslots = count;
            step = 10;
            delta = 1;
        }
        if (node_id >= max_nodes) return fail();
        ns_start[node_id] = static_cast<int64_t>(slot_seg.size());
        ns_count[node_id] = nslots;
        for (int64_t i = 0; i < nslots; ++i) {
            int64_t sidx = u16(b, base + 2 * i) & 0x0FFF;
            if (sidx >= seg_cnt) return fail();
            int64_t side = (hands >> i) & 1;
            if (side) right[sidx] = node_id;
            else left[sidx] = node_id;
            slot_seg.push_back(sidx);
            slot_side.push_back(side);
        }
        node_id += delta;
        pos += step;
    }
    if (pos != end) return fail();

    // simple turn bans
    auto& ban_from = out->a[7];
    auto& ban_to = out->a[8];
    auto& ban_side = out->a[9];
    for (int64_t s = 0; s < seg_cnt; ++s) {
        for (int64_t side = 0; side < 2; ++side) {
            int64_t mask = side == 0 ? restr_l[s] : restr_r[s];
            if (mask && !((marker[s] >> side) & 1)) {
                int64_t node = side == 0 ? left[s] : right[s];
                if (node < max_nodes && ns_start[node] >= 0) {
                    for (int64_t j = 0; j < ns_count[node]; ++j) {
                        if ((mask >> j) & 1) {
                            ban_from.push_back(slot_seg[ns_start[node] + j]);
                            ban_to.push_back(s);
                            ban_side.push_back(side);
                        }
                    }
                }
            }
        }
    }

    // shapes: every bound checked
    std::vector<int64_t> sh_a(static_cast<size_t>(shp_cnt), 0), sh_b(static_cast<size_t>(shp_cnt), 0);
    if (shp_cnt) {
        if (shp_off < 0 || shp_off + 2 * (shp_cnt + 1) > blen) return fail();
        if (u16(b, shp_off) != 2 * (shp_cnt + 1)) return fail();
        for (int64_t i = 0; i < shp_cnt; ++i) {
            int64_t a = u16(b, shp_off + 2 * i) & 0xFFFE;
            int64_t z = u16(b, shp_off + 2 * i + 2) & 0xFFFE;
            if (z < a || (z - a) % 4) return fail();
            if (shp_off + z > blen) return fail();
            sh_a[i] = a;
            sh_b[i] = z;
        }
    }

    // polylines
    auto& starts = out->a[3];
    starts.assign(S + 1, 0);
    int64_t total = 0;
    for (int64_t s = 0; s < seg_cnt; ++s) {
        starts[s] = total;
        total += 2;
        if (s < shp_cnt) total += (sh_b[s] - sh_a[s]) / 4;
    }
    starts[S] = total;
    auto& pt_lon = out->a[4];
    auto& pt_lat = out->a[5];
    pt_lon.assign(static_cast<size_t>(total), 0);
    pt_lat.assign(static_cast<size_t>(total), 0);
    for (int64_t s = 0; s < seg_cnt; ++s) {
        int64_t q = starts[s], li = left[s], lon, lat;
        if (marker[s] & 1) {
            if (li >= exc_cnt) return fail();
            lon = e_lon[li];
            lat = e_lat[li];
        } else {
            if (li >= pos_cnt) return fail();
            lon = p_lon[li];
            lat = p_lat[li];
        }
        pt_lon[q] = lon;
        pt_lat[q] = lat;
        ++q;
        if (s < shp_cnt) {
            for (int64_t p = shp_off + sh_a[s], stop = shp_off + sh_b[s]; p < stop; p += 4) {
                lon += i16(b, p);
                lat += i16(b, p + 2);
                pt_lon[q] = lon;
                pt_lat[q] = lat;
                ++q;
            }
        }
        int64_t ri = right[s];
        if (marker[s] & 2) {
            if (ri >= exc_cnt) return fail();
            pt_lon[q] = e_lon[ri];
            pt_lat[q] = e_lat[ri];
        } else {
            if (ri >= pos_cnt) return fail();
            pt_lon[q] = p_lon[ri];
            pt_lat[q] = p_lat[ri];
        }
    }
    return out;
}

const int64_t* rc_parcel_array(const rc_parcel* p, int32_t which, int64_t* len) {
    if (which < 0 || which >= 14) { *len = 0; return nullptr; }
    *len = static_cast<int64_t>(p->a[which].size());
    return p->a[which].data();
}

int64_t rc_parcel_pack(const rc_parcel* p, int64_t* sizes, int64_t* out) {
    int64_t total = 0;
    for (int k = 0; k < 14; ++k) {
        const auto& v = p->a[k];
        if (sizes) sizes[k] = static_cast<int64_t>(v.size());
        if (out && !v.empty()) std::memcpy(out + total, v.data(), v.size() * sizeof(int64_t));
        total += static_cast<int64_t>(v.size());
    }
    return total;
}

void rc_parcel_free(rc_parcel* p) { delete p; }

}  // extern "C"
