// rns510draw -- area road naming and map drawing loops (see rns510core.h,
// "area naming / drawing"). Every function gives bit-identical results to the
// numpy code it replaced (same float operations in the same order).
#include "rns510core.h"
#include "blob.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <numeric>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_set>
#include <vector>

namespace {

void latin1_utf8(const uint8_t* p, size_t n, std::string& out) {
    out.clear();
    for (size_t i = 0; i < n; ++i) {
        unsigned c = p[i];
        if (c < 0x80) out.push_back(static_cast<char>(c));
        else {
            out.push_back(static_cast<char>(0xC0 | (c >> 6)));
            out.push_back(static_cast<char>(0x80 | (c & 0x3F)));
        }
    }
}

// A fixed-size name field cut at its first NUL (the whole field if none).
inline std::string_view field(const uint8_t* rec, int64_t off, int64_t size) {
    const char* p = reinterpret_cast<const char*>(rec + off);
    const void* z = std::memchr(p, 0, static_cast<size_t>(size));
    size_t n = z ? static_cast<size_t>(static_cast<const char*>(z) - p) : static_cast<size_t>(size);
    return std::string_view(p, n);
}

// numpy's float floor_divide (npy_divmod's quotient).
inline double np_floor_divide(double a, double b) {
    if (b == 0.0) return a / b;
    double mod = std::fmod(a, b);
    double div = (a - mod) / b;
    if (mod != 0.0) {
        if ((b < 0) != (mod < 0)) div -= 1.0;
    }
    double floordiv;
    if (div != 0.0) {
        floordiv = std::floor(div);
        if (div - floordiv > 0.5) floordiv += 1.0;
    } else {
        floordiv = std::copysign(0.0, a / b);
    }
    return floordiv;
}

inline int64_t cell_code(int64_t gx, int64_t gy) {
    return static_cast<int64_t>(static_cast<uint64_t>(gx) << 32) + (gy + (int64_t(1) << 31));
}

inline int64_t exact_key(int64_t lon_i, int64_t lat_i) {
    return static_cast<int64_t>((static_cast<uint64_t>(lon_i) << 32) | (static_cast<uint64_t>(lat_i) & 0xFFFFFFFFull));
}

// numpy's pairwise sum of a contiguous float64 array (np.add.reduce).
double pairwise_sum(const double* a, int64_t n) {
    if (n < 8) {
        double res = 0.0;
        for (int64_t i = 0; i < n; ++i) res += a[i];
        return res;
    }
    if (n <= 128) {
        double r[8];
        for (int j = 0; j < 8; ++j) r[j] = a[j];
        int64_t i;
        for (i = 8; i < n - (n % 8); i += 8)
            for (int j = 0; j < 8; ++j) r[j] += a[i + j];
        double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for (; i < n; ++i) res += a[i];
        return res;
    }
    int64_t n2 = n / 2;
    n2 -= n2 % 8;
    return pairwise_sum(a, n2) + pairwise_sum(a + n2, n - n2);
}

// The smallest integer L with L / 1e5 >= v, and the largest with L / 1e5 <= v
// (the division is correctly rounded, so monotone in L): an int32 coordinate
// tested against these gives exactly the double comparison.
int64_t first_at_least(double v) {
    if (!(v > -3e9)) return INT64_MIN / 2;
    if (!(v < 3e9)) return INT64_MAX / 2;
    int64_t L = static_cast<int64_t>(std::ceil(v * 100000.0));
    while ((L - 1) / 100000.0 >= v) --L;
    while (L / 100000.0 < v) ++L;
    return L;
}

int64_t last_at_most(double v) {
    if (!(v > -3e9)) return INT64_MIN / 2;
    if (!(v < 3e9)) return INT64_MAX / 2;
    int64_t L = static_cast<int64_t>(std::floor(v * 100000.0));
    while ((L + 1) / 100000.0 <= v) ++L;
    while (L / 100000.0 > v) --L;
    return L;
}

// Open-addressing int64 -> int32 table (keys never equal kEmpty).
struct HashIndex {
    static constexpr int64_t kEmpty = INT64_MIN;
    std::vector<int64_t> keys;
    std::vector<int32_t> vals;
    uint64_t mask = 0;

    static uint64_t mix(uint64_t x) {
        x ^= x >> 33; x *= 0xff51afd7ed558ccdull;
        x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53ull;
        return x ^ (x >> 33);
    }
    void init(size_t n) {
        size_t cap = 16;
        while (cap < 2 * n) cap <<= 1;
        keys.assign(cap, kEmpty);
        vals.assign(cap, -1);
        mask = cap - 1;
    }
    void put(int64_t k, int32_t v) {   // keeps the last value of a key
        uint64_t i = mix(static_cast<uint64_t>(k)) & mask;
        while (keys[i] != kEmpty && keys[i] != k) i = (i + 1) & mask;
        keys[i] = k;
        vals[i] = v;
    }
    int32_t get(int64_t k) const {
        if (keys.empty()) return -1;
        uint64_t i = mix(static_cast<uint64_t>(k)) & mask;
        while (keys[i] != kEmpty) {
            if (keys[i] == k) return vals[i];
            i = (i + 1) & mask;
        }
        return -1;
    }
};

}  // namespace

// --- eeu.rd area index ---------------------------------------------------------

struct rc_rdidx {
    int64_t records = 0;                 // records inside the box (named or not)
    std::vector<std::string> names;      // distinct names, byte order (UTF-8)
    HashIndex exact;                     // (lon_i, lat_i) key -> name (last record wins)
    std::vector<int32_t> ex_ids;         // the exact table's names
    double cell = 0.001;
    HashIndex cells;                     // cell code -> cell number
    std::vector<int64_t> cstart, cend;   // cell number -> range of p*
    std::vector<double> plon, plat;      // records in cell order
    std::vector<int32_t> pid;
};

extern "C" {

RC_API rc_rdidx* rc_rdidx_build(const int32_t* lon_i, const int32_t* lat_i, int64_t n, const uint8_t* body,
                                int64_t rec_size, int64_t name_off, int64_t name_size, double lon_min,
                                double lon_max, double lat_min, double lat_max, double cell_deg) {
    auto* ix = new rc_rdidx();
    ix->cell = cell_deg;
    // Records in the box, in record order.
    std::vector<int64_t> recs;
    const int64_t x0 = first_at_least(lon_min), x1 = last_at_most(lon_max);
    const int64_t y0 = first_at_least(lat_min), y1 = last_at_most(lat_max);
    if (x0 <= x1 && y0 <= y1) {
        auto scan = [&](int64_t a, int64_t b, std::vector<int64_t>* hits) {
            for (int64_t i = a; i < b; ++i) {
                const int64_t lo = lon_i[i], la = lat_i[i];
                if (lo >= x0 && lo <= x1 && la >= y0 && la <= y1) hits->push_back(i);
            }
        };
        unsigned hw = std::thread::hardware_concurrency();
        int64_t nt = n < 1000000 ? 1 : std::min<int64_t>(hw ? hw : 1, 4);
        std::vector<std::vector<int64_t>> parts(static_cast<size_t>(nt));
        std::vector<std::thread> th;
        for (int64_t t = 1; t < nt; ++t) th.emplace_back(scan, n * t / nt, n * (t + 1) / nt, &parts[t]);
        scan(0, n / nt, &parts[0]);
        for (auto& x : th) x.join();
        for (auto& p : parts) recs.insert(recs.end(), p.begin(), p.end());
    }
    ix->records = static_cast<int64_t>(recs.size());
    // Their names; empty ones dropped. Distinct names in byte order.
    std::vector<std::string_view> nm(recs.size());
    std::vector<int64_t> named;
    named.reserve(recs.size());
    for (size_t k = 0; k < recs.size(); ++k) {
        nm[k] = field(body + recs[k] * rec_size, name_off, name_size);
        if (!nm[k].empty()) named.push_back(static_cast<int64_t>(k));
    }
    std::vector<std::string_view> uniq;
    uniq.reserve(named.size());
    for (int64_t k : named) uniq.push_back(nm[k]);
    std::sort(uniq.begin(), uniq.end());
    uniq.erase(std::unique(uniq.begin(), uniq.end()), uniq.end());
    ix->names.resize(uniq.size());
    for (size_t j = 0; j < uniq.size(); ++j)
        latin1_utf8(reinterpret_cast<const uint8_t*>(uniq[j].data()), uniq[j].size(), ix->names[j]);
    const size_t m = named.size();
    std::vector<int64_t> klon(m), klat(m);
    std::vector<int32_t> kid(m);
    std::vector<double> dlon(m), dlat(m);
    for (size_t j = 0; j < m; ++j) {
        int64_t r = recs[named[j]];
        klon[j] = lon_i[r];
        klat[j] = lat_i[r];
        dlon[j] = lon_i[r] / 100000.0;
        dlat[j] = lat_i[r] / 100000.0;
        kid[j] = static_cast<int32_t>(std::lower_bound(uniq.begin(), uniq.end(), nm[named[j]]) - uniq.begin());
    }
    // Exact table: last record wins for a repeated key.
    std::vector<int64_t> keys(m);
    for (size_t j = 0; j < m; ++j) keys[j] = exact_key(klon[j], klat[j]);
    std::vector<size_t> order(m);
    std::iota(order.begin(), order.end(), size_t(0));
    std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return keys[a] < keys[b]; });
    size_t n_exact = 0;
    for (size_t j = 0; j < m; ++j)
        if (j + 1 == m || keys[order[j + 1]] != keys[order[j]]) ++n_exact;
    if (n_exact) ix->exact.init(n_exact);
    for (size_t j = 0; j < m; ++j) {
        if (j + 1 < m && keys[order[j + 1]] == keys[order[j]]) continue;
        ix->exact.put(keys[order[j]], kid[order[j]]);
        ix->ex_ids.push_back(kid[order[j]]);
    }
    // Grid: records by cell code, record order inside a cell.
    std::vector<int64_t> codes(m);
    for (size_t j = 0; j < m; ++j)
        codes[j] = cell_code(static_cast<int64_t>(np_floor_divide(dlon[j], cell_deg)),
                             static_cast<int64_t>(np_floor_divide(dlat[j], cell_deg)));
    std::iota(order.begin(), order.end(), size_t(0));
    std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return codes[a] < codes[b]; });
    ix->plon.resize(m);
    ix->plat.resize(m);
    ix->pid.resize(m);
    std::vector<int64_t> cell_codes;
    for (size_t j = 0; j < m; ++j) {
        size_t s = order[j];
        ix->plon[j] = dlon[s];
        ix->plat[j] = dlat[s];
        ix->pid[j] = kid[s];
        if (j == 0 || codes[s] != codes[order[j - 1]]) {
            if (j) ix->cend.push_back(static_cast<int64_t>(j));
            cell_codes.push_back(codes[s]);
            ix->cstart.push_back(static_cast<int64_t>(j));
        }
    }
    if (m) ix->cend.push_back(static_cast<int64_t>(m));
    if (!cell_codes.empty()) {
        ix->cells.init(cell_codes.size());
        for (size_t c = 0; c < cell_codes.size(); ++c) ix->cells.put(cell_codes[c], static_cast<int32_t>(c));
    }
    return ix;
}

RC_API void rc_rdidx_free(rc_rdidx* ix) { delete ix; }

RC_API int64_t rc_rdidx_records(const rc_rdidx* ix) { return ix->records; }

RC_API rc_blob* rc_rdidx_names(const rc_rdidx* ix) {
    auto* b = new rc_blob();
    for (const auto& s : ix->names) b->add(s);
    return b;
}

// Name id of each point (-1: none): its exact (lon_i, lat_i) record, else the
// nearest record within tol_deg over the 3 x 3 cells around it (smallest
// distance; on a tie the last one in cell-scan order).
static void match_range(const rc_rdidx* ix, const double* xy, int64_t lo, int64_t hi, double tol2, int32_t* out) {
    const bool has_exact = !ix->ex_ids.empty();
    const bool has_cells = !ix->cstart.empty();
    for (int64_t i = lo; i < hi; ++i) {
        const double lon = xy[2 * i], lat = xy[2 * i + 1];
        out[i] = -1;
        if (has_exact) {
            int64_t q = exact_key(static_cast<int64_t>(std::nearbyint(lon * 100000)),
                                  static_cast<int64_t>(std::nearbyint(lat * 100000)));
            int32_t id = ix->exact.get(q);
            if (id >= 0) {
                out[i] = id;
                continue;
            }
        }
        if (!has_cells) continue;
        const int64_t gx = static_cast<int64_t>(np_floor_divide(lon, ix->cell));
        const int64_t gy = static_cast<int64_t>(np_floor_divide(lat, ix->cell));
        double best = tol2;
        int32_t best_id = -1;
        for (int dx = -1; dx <= 1; ++dx) {
            for (int dy = -1; dy <= 1; ++dy) {
                int32_t c = ix->cells.get(cell_code(gx + dx, gy + dy));
                if (c < 0) continue;
                for (int64_t p = ix->cstart[c]; p < ix->cend[c]; ++p) {
                    double ddx = ix->plon[p] - lon, ddy = ix->plat[p] - lat;
                    double d2 = ddx * ddx + ddy * ddy;
                    if (d2 <= best) {
                        best = d2;
                        best_id = ix->pid[p];
                    }
                }
            }
        }
        out[i] = best_id;
    }
}

RC_API void rc_rdidx_match(const rc_rdidx* ix, const double* xy, int64_t n, double tol_deg, int32_t* out) {
    const double tol2 = tol_deg * tol_deg;
    unsigned hw = std::thread::hardware_concurrency();
    int64_t nt = std::min<int64_t>(hw ? hw : 1, 4);
    if (n < 40000) nt = 1;
    if (nt <= 1) {
        match_range(ix, xy, 0, n, tol2, out);
        return;
    }
    std::vector<std::thread> th;
    for (int64_t t = 0; t < nt; ++t) {
        int64_t lo = n * t / nt, hi = n * (t + 1) / nt;
        th.emplace_back(match_range, ix, xy, lo, hi, tol2, out);
    }
    for (auto& x : th) x.join();
}

// Distinct name ids of the exact table's entries, ascending.
RC_API int64_t rc_rdidx_exact_ids(const rc_rdidx* ix, int32_t* out) {
    std::vector<int32_t> ids(ix->ex_ids);
    std::sort(ids.begin(), ids.end());
    ids.erase(std::unique(ids.begin(), ids.end()), ids.end());
    if (out) std::copy(ids.begin(), ids.end(), out);
    return static_cast<int64_t>(ids.size());
}

// Name fields of the records ids[0..n) (Latin-1, cut at the first NUL), as a
// blob; aux 1 where an id is out of range [0, nrec).
RC_API rc_blob* rc_record_names(const uint8_t* body, int64_t nrec, int64_t rec_size, int64_t name_off,
                                int64_t name_size, const int64_t* ids, int64_t n) {
    auto* b = new rc_blob();
    b->aux.resize(static_cast<size_t>(n), 0);
    std::string tmp;
    for (int64_t k = 0; k < n; ++k) {
        int64_t r = ids[k];
        if (r < 0 || r >= nrec) {
            b->add("", 0);
            b->aux[k] = 1;
            continue;
        }
        std::string_view f = field(body + r * rec_size, name_off, name_size);
        latin1_utf8(reinterpret_cast<const uint8_t*>(f.data()), f.size(), tmp);
        b->add(tmp);
    }
    return b;
}

// Distinct name fields of the records i < nrec with mask[i] != 0 (empty
// included), in byte order.
RC_API rc_blob* rc_masked_distinct_names(const uint8_t* body, int64_t nrec, int64_t rec_size, int64_t name_off,
                                         int64_t name_size, const uint8_t* mask) {
    std::unordered_set<std::string_view> seen;
    for (int64_t r = 0; r < nrec; ++r) {
        if (mask[r]) seen.insert(field(body + r * rec_size, name_off, name_size));
    }
    std::vector<std::string_view> v(seen.begin(), seen.end());
    std::sort(v.begin(), v.end());
    auto* b = new rc_blob();
    std::string tmp;
    for (auto s : v) {
        latin1_utf8(reinterpret_cast<const uint8_t*>(s.data()), s.size(), tmp);
        b->add(tmp);
    }
    return b;
}

// --- map drawing ---------------------------------------------------------------

// No-pan canvas coordinates of points: x = (lon - clon) * cos_lat * scale,
// y = -(lat - clat) * scale, turned by (rc, rs) when rotate, plus (w2, h2).
// Strides in elements.
RC_API void rc_project(const double* lon, int64_t lon_stride, const double* lat, int64_t lat_stride, int64_t n,
                       double clon, double clat, double cos_lat, double scale, int32_t rotate, double rc,
                       double rs, double w2, double h2, double* xs, double* ys) {
    for (int64_t i = 0; i < n; ++i) {
        double x = (lon[i * lon_stride] - clon) * cos_lat * scale;
        double y = -(lat[i * lat_stride] - clat) * scale;
        if (rotate) {
            double xr = x * rc - y * rs;
            double yr = x * rs + y * rc;
            x = xr;
            y = yr;
        }
        xs[i] = w2 + x;
        ys[i] = h2 + y;
    }
}

// Vertex buffer of half-open point ranges [a, b) (bounds = a0, b0, a1, b1 ...):
// kind 2 (dots) x, y per point; kind 0 (edges) x0, y0, x1, y1 per edge k -> k+1;
// kind 1 (divided) each edge twice, offset `off` px to either side. Returns
// the number of doubles written (out = NULL: only counts).
RC_API int64_t rc_range_vertices(const double* cx, const double* cy, const int64_t* bounds, int64_t nranges,
                                 int32_t kind, double off, double* out) {
    int64_t total = 0;
    for (int64_t r = 0; r < nranges; ++r) total += bounds[2 * r + 1] - bounds[2 * r];
    const int64_t per = kind == 2 ? 2 : kind == 0 ? 4 : 8;
    if (!out) return total * per;
    double* o = out;
    for (int64_t r = 0; r < nranges; ++r) {
        for (int64_t k = bounds[2 * r]; k < bounds[2 * r + 1]; ++k) {
            if (kind == 2) {
                *o++ = cx[k];
                *o++ = cy[k];
                continue;
            }
            double x0 = cx[k], y0 = cy[k], x1 = cx[k + 1], y1 = cy[k + 1];
            if (kind == 0) {
                *o++ = x0; *o++ = y0; *o++ = x1; *o++ = y1;
                continue;
            }
            double ex = x1 - x0, ey = y1 - y0;
            double elen = std::hypot(ex, ey);
            if (elen == 0) elen = 1.0;
            double nx = -ey / elen * off, ny = ex / elen * off;
            *o++ = x0 + nx; *o++ = y0 + ny; *o++ = x1 + nx; *o++ = y1 + ny;
            *o++ = x0 - nx; *o++ = y0 - ny; *o++ = x1 - nx; *o++ = y1 - ny;
        }
    }
    return total * per;
}

// One-way symbols (x, y, ux, uy) every `step` px along the segments segs[0..n)
// (point ranges starts[s]..starts[s+1] of xs/ys; fwd[k] 0: legal way is
// against point order), inside the w x h canvas. Returns the count; writes at
// most cap symbols.
RC_API int64_t rc_oneway_symbols(const double* xs, const double* ys, const int64_t* starts, const int64_t* segs,
                                 const uint8_t* fwd, int64_t n, double w, double h, double step, double* out,
                                 int64_t cap) {
    int64_t count = 0;
    std::vector<double> px, py, dx, dy, len, cum;
    for (int64_t k = 0; k < n; ++k) {
        int64_t s = segs[k], a = starts[s], b = starts[s + 1], m = b - a;
        if (m < 2) continue;
        double mxx = xs[a], mnx = xs[a], mxy = ys[a], mny = ys[a];
        for (int64_t i = a + 1; i < b; ++i) {
            mxx = std::max(mxx, xs[i]); mnx = std::min(mnx, xs[i]);
            mxy = std::max(mxy, ys[i]); mny = std::min(mny, ys[i]);
        }
        if (mxx < 0 || mxy < 0 || mnx > w || mny > h) continue;
        px.resize(m);
        py.resize(m);
        for (int64_t i = 0; i < m; ++i) {
            int64_t src = fwd[k] ? a + i : b - 1 - i;
            px[i] = xs[src];
            py[i] = ys[src];
        }
        const int64_t e = m - 1;
        dx.resize(e); dy.resize(e); len.resize(e); cum.resize(e + 1);
        for (int64_t i = 0; i < e; ++i) {
            dx[i] = px[i + 1] - px[i];
            dy[i] = py[i + 1] - py[i];
            len[i] = std::hypot(dx[i], dy[i]);
        }
        double total = 0.0 + pairwise_sum(len.data(), e);
        if (total < step * 0.5) continue;
        cum[0] = 0.0;
        for (int64_t i = 0; i < e; ++i) cum[i + 1] = cum[i] + len[i];
        // np.arange(step / 2, total, step)
        const double t0 = step / 2;
        double cnt = std::ceil((total - t0) / step);
        int64_t nt = cnt > 0 ? static_cast<int64_t>(cnt) : 0;
        const double delta = (t0 + step) - t0;
        for (int64_t j = 0; j < nt; ++j) {
            double t = j == 0 ? t0 : j == 1 ? t0 + step : t0 + j * delta;
            // searchsorted(cum, t, side="right") - 1, capped at the last edge
            int64_t q = static_cast<int64_t>(std::upper_bound(cum.begin(), cum.end(), t) - cum.begin()) - 1;
            q = std::min(q, e - 1);
            if (len[q] == 0) continue;
            double f = (t - cum[q]) / len[q];
            double x = px[q] + dx[q] * f, y = py[q] + dy[q] * f;
            if (0 <= x && x <= w && 0 <= y && y <= h) {
                if (count < cap) {
                    double* o = out + 4 * count;
                    o[0] = x; o[1] = y; o[2] = dx[q] / len[q]; o[3] = dy[q] / len[q];
                }
                ++count;
            }
        }
    }
    return count;
}

// Indices i (ascending) of boxes meeting the query box with
// min_area <= area[i] (and area[i] <= max_area when use_max).
RC_API int64_t rc_box_query(const double* lon_min, const double* lon_max, const double* lat_min,
                            const double* lat_max, const double* area, int64_t n, double q_lon_min, double q_lon_max,
                            double q_lat_min, double q_lat_max, double min_area, int32_t use_max, double max_area,
                            int64_t* out) {
    int64_t c = 0;
    for (int64_t i = 0; i < n; ++i) {
        if (lon_min[i] <= q_lon_max && lon_max[i] >= q_lon_min && lat_min[i] <= q_lat_max &&
            lat_max[i] >= q_lat_min && area[i] >= min_area && (!use_max || area[i] <= max_area)) {
            if (out) out[c] = i;
            ++c;
        }
    }
    return c;
}

}  // extern "C"
