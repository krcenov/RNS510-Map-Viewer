// Internal: the rc_blob text list shared by the native core's sources.
#pragma once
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
