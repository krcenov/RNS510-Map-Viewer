// rns510core -- see rns510core.h.
#include "rns510core.h"

#include <algorithm>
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

struct rc_blob {
    std::string data;                 // items, each followed by a NUL
    std::vector<int64_t> offs{0};     // item starts, plus the end
    std::vector<int64_t> aux;         // optional, one per item

    void add(std::string_view s) {
        data.append(s.data(), s.size());
        data.push_back('\0');
        offs.push_back(static_cast<int64_t>(data.size()));
    }
    int64_t count() const { return static_cast<int64_t>(offs.size()) - 1; }
    std::string_view item(int64_t i) const {
        return std::string_view(data.data() + offs[i], static_cast<size_t>(offs[i + 1] - offs[i] - 1));
    }
};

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

static int64_t prd_walk(const uint8_t* data, int64_t size, int64_t header, uint32_t* ids, uint32_t* lo,
                        uint32_t* hi, int64_t cap) {
    int64_t pos = header, n = 0;
    while (pos < size) {
        pos += 1 + data[pos];
        if (pos >= size) break;
        pos += 1 + data[pos];
        if (pos + 12 > size) break;
        uint32_t r = rd_u32(data + pos), a = rd_u32(data + pos + 4), c = rd_u32(data + pos + 8);
        pos += 12;
        if (c) {
            if (ids && n < cap) {
                ids[n] = r;
                lo[n] = a;
                hi[n] = c;
            }
            ++n;
        }
    }
    return n;
}

int64_t rc_prd_count(const uint8_t* data, int64_t size, int64_t header) {
    return prd_walk(data, size, header, nullptr, nullptr, nullptr, 0);
}

int64_t rc_prd_fill(const uint8_t* data, int64_t size, int64_t header, uint32_t* ids, uint32_t* lo, uint32_t* hi,
                    int64_t cap) {
    return std::min(prd_walk(data, size, header, ids, lo, hi, cap), cap);
}

int64_t rc_parse_ints(const char* text, int64_t size, char sep, int64_t missing, int64_t* out, int64_t cap) {
    int64_t n = 0;
    int64_t i = 0;
    while (true) {
        int64_t v = 0;
        bool neg = false, any = false;
        if (i < size && text[i] == '-') { neg = true; ++i; }
        while (i < size && text[i] != sep) {
            v = v * 10 + (text[i] - '0');
            any = true;
            ++i;
        }
        if (n < cap) out[n] = any ? (neg ? -v : v) : missing;
        ++n;
        if (i >= size) break;
        ++i;   // separator
    }
    return n;
}

int64_t rc_parse_phones(const char* text, int64_t size, char sep, int64_t* out, int64_t cap) {
    int64_t n = 0;
    int64_t i = 0;
    while (true) {
        int64_t start = i;
        bool digits = true;
        int64_t v = 0;
        while (i < size && text[i] != sep) {
            char c = text[i];
            if (c < '0' || c > '9') digits = false;
            else v = v * 10 + (c - '0');
            ++i;
        }
        int64_t len = i - start;
        if (n < cap) out[n] = (digits && len >= 1 && len <= 18) ? v : 0;
        ++n;
        if (i >= size) break;
        ++i;
    }
    return n;
}

}  // extern "C"
