// Internal: the rc_blob text list shared by the native core's sources.
#pragma once
#include <algorithm>
#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

struct rc_blob {
    std::string data;                 // items, each followed by a NUL
    std::vector<int64_t> offs{0};     // item starts, plus the end
    std::vector<int64_t> aux;         // optional, one per item

    void add(std::string_view s) {
        data.append(s.data(), s.size());
        data.push_back('\0');
        offs.push_back(static_cast<int64_t>(data.size()));
    }
    void add(const char* p, size_t n) { add(std::string_view(p, n)); }
    int64_t count() const { return static_cast<int64_t>(offs.size()) - 1; }
    std::string_view item(int64_t i) const {
        return std::string_view(data.data() + offs[i], static_cast<size_t>(offs[i + 1] - offs[i] - 1));
    }
};

struct rc_ints {
    int64_t nrows = 0, ncols = 0;
    std::vector<int64_t> v;        // column after column
};

// Python's str.lower (mode 0) / str.upper (mode 1) of UTF-8 text (rns510core.cpp).
void rc_fold_utf8(std::string_view s, int mode, std::string& out);

// The order (0 .. n-1) of n strings sorted by their bytes, which for UTF-8
// is code point order (Python's sorted()); `view(k)` gives string k (no NUL
// inside). Sorts (8-byte big-endian prefix, index) pairs, so most
// comparisons never touch the strings themselves.
template <class View>
std::vector<uint32_t> rc_sorted_order(size_t n, View view) {
    struct Key { uint64_t prefix; uint32_t k; };
    std::vector<Key> keys(n);
    for (size_t k = 0; k < n; ++k) {
        std::string_view s = view(static_cast<uint32_t>(k));
        uint64_t p = 0;
        for (size_t j = 0; j < 8; ++j)
            p = (p << 8) | (j < s.size() ? static_cast<unsigned char>(s[j]) : 0u);
        keys[k] = {p, static_cast<uint32_t>(k)};
    }
    std::sort(keys.begin(), keys.end(), [&](const Key& a, const Key& b) {
        if (a.prefix != b.prefix) return a.prefix < b.prefix;
        std::string_view x = view(a.k), y = view(b.k);
        // equal prefixes: the first 8 bytes (or the whole shorter string) match
        size_t skip = std::min<size_t>(8, std::min(x.size(), y.size()));
        return x.substr(skip) < y.substr(skip);
    });
    std::vector<uint32_t> order(n);
    for (size_t k = 0; k < n; ++k) order[k] = keys[k].k;
    return order;
}
