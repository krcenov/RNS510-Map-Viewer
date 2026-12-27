// rns510tiles -- the router's tiles straight from the parcel bytes: one
// decompressed map tile -> the graph edges the route search needs (end keys,
// lengths, directions, class, toll, speeds, simple turn bans, "runs along a
// block" flags), and the map cells -> tile ids lookup over the layers' k-d
// tree boxes. The route search (rns510route.cpp) looks its cells up here
// and asks for the tiles it does not have; rc_rtiles_fill() lists them,
// Python hands their bytes to rc_router_add_parcel(). See rns510core.h.
#include "rns510core.h"

#include <algorithm>
#include <cmath>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

constexpr int kLayers = 5;
constexpr int64_t kCell = 1000;          // rns510_route.CELL (1/100000 degree)
constexpr double kCellPad = 0.0005;      // degrees around a cell (Router.tiles_at)
constexpr double kGrid = 0.5;            // box index grid, degrees
constexpr double kDegToRad = 3.141592653589793 / 180.0;   // as numpy / math radians()
constexpr int kHeaderPairs = 17;         // parcel_reader.HEADER_ENTRIES
constexpr int64_t kPclOffsSize = 326;    // parcel_reader.PCL_OFFS_SIZE
// parcel_reader._PCL_SECTION_IDX: (list field, count field) of every section
const int kSections[][2] = {
    {0, 1}, {2, 3}, {4, 5}, {6, 7}, {8, 9}, {10, 11}, {12, 13}, {14, 15}, {16, 17}, {18, 19}, {20, 21},
    {22, 23}, {24, 25}, {26, 27}, {28, 29}, {30, 31}, {32, 33}, {35, 36}, {37, 38}, {39, 40}, {41, 42},
    {43, 44}, {47, 48}, {49, 50}, {52, 53}, {54, 55}, {56, 57}, {58, 59}, {60, 61}, {62, 63}, {64, 65},
    {66, 67}, {68, 69}, {70, 71}, {72, 73}, {74, 75}, {76, 77}, {78, 79}, {80, 81}, {82, 83}, {84, 85},
    {87, 88}};
constexpr int kAdasList = 20;

inline int64_t rd16(const uint8_t* b, int64_t p) { return int64_t(b[p]) | (int64_t(b[p + 1]) << 8); }
inline uint64_t pack(int64_t x, int64_t y) {
    return (static_cast<uint64_t>(static_cast<uint32_t>(x)) << 32) | static_cast<uint32_t>(y);
}

struct Boxes {
    std::vector<int64_t> ids;
    std::vector<double> x0, x1, y0, y1;
    bool indexed = false;
    // dense grid over all the boxes: cell (gx, gy) -> rows[off[gy * nx + gx] .. off[... + 1])
    double gx0 = 0, gy0 = 0;
    int64_t nx = 0, ny = 0;
    std::vector<int32_t> off, rows;
};

struct Graph {
    int64_t m = 0;
    std::vector<int64_t> ax, ay, bx, by, l2r, r2l, klass, toll, speed_lr, speed_rl, ban_from, ban_to;
    std::vector<double> length;
    std::vector<uint8_t> along;
    int32_t status = 0;   // 0 decoded, 1 not a readable parcel (no roads), 2 the segment decoder refused it
};

}  // namespace

struct rc_rtiles {
    std::vector<uint8_t> si_l2r, si_r2l, si_toll;
    std::vector<int32_t> si_klass;
    std::vector<double> blocked;   // lon, lat pairs (degrees)
    Boxes boxes[kLayers];
    std::vector<int64_t> pending;  // (layer, tile id) pairs from the last rc_rtiles_fill()
    std::vector<int64_t> found;    // the last rc_rtiles_cell() result
};

struct rc_rgraph {
    Graph g;
};

namespace {

// parcel_reader.decode_adas() -> the (speed, speed_lr, speed_rl) rows of
// map_compressed_reader._adas_speed_limits() for segments 0..n-1 (all zero
// where the reference raises or finds nothing).
void adas_speeds(const uint8_t* b, int64_t blen, const std::vector<std::pair<int64_t, int64_t>>& secs,
                 int64_t n, std::vector<int64_t>& sp, std::vector<int64_t>& lr, std::vector<int64_t>& rl) {
    sp.assign(static_cast<size_t>(n), 0);
    lr.assign(static_cast<size_t>(n), 0);
    rl.assign(static_cast<size_t>(n), 0);
    int64_t off = -1, cnt = 0, end = blen;
    for (size_t i = 0; i < secs.size(); ++i) {
        if (secs[i].second == kAdasList) {
            off = secs[i].first;
            end = i + 1 < secs.size() ? secs[i + 1].first : blen;
            break;
        }
    }
    if (off < 0) return;
    for (int k = 0; k < static_cast<int>(sizeof(kSections) / sizeof(kSections[0])); ++k)
        if (kSections[k][0] == kAdasList) cnt = rd16(b, 2 * kSections[k][1]);
    if (!cnt || !n) return;
    std::vector<int64_t> s_sp(static_cast<size_t>(n), 0), s_lr(static_cast<size_t>(n), 0),
        s_rl(static_cast<size_t>(n), 0);
    int64_t p = off;
    for (int64_t r = 0; r < cnt; ++r) {
        if (p + 3 > blen) return;   // IndexError
        int64_t seg = rd16(b, p), content = b[p + 2], v_sp = 0, v_rl = 0, v_lr = 0;
        p += 3;
        if (content & 0x02) { if (p >= blen) return; v_sp = b[p]; p += 1; }
        if ((content >> 2) & 3) { if (p >= blen) return; p += 1; }
        if (p >= blen) return;
        p += 1;   // no_of_speed_limits
        if (content & 0x40) { if (p >= blen) return; v_rl = b[p]; p += 1; }
        if (content & 0x80) { if (p >= blen) return; v_lr = b[p]; p += 1; }
        if (p >= blen) return;
        p += 1;   // incity
        if (seg < n) {
            s_sp[seg] = v_sp;
            s_lr[seg] = v_lr;
            s_rl[seg] = v_rl;
        }
    }
    if (p != end && !(p + 2 == end && end == blen)) return;   // _check_section_end: ValueError
    sp.swap(s_sp);
    lr.swap(s_lr);
    rl.swap(s_rl);
}

// rns510_route.Router._runs_along_block(): two or more of the segment's
// points within 25 m of the blocked stretch's points.
bool runs_along(const std::vector<double>& bp, const std::vector<double>& lon, const std::vector<double>& lat,
                int64_t s0, int64_t s1) {
    double lo_x = lon[s0], hi_x = lon[s0], lo_y = lat[s0], hi_y = lat[s0];
    for (int64_t q = s0; q < s1; ++q) {
        lo_x = std::min(lo_x, lon[q]); hi_x = std::max(hi_x, lon[q]);
        lo_y = std::min(lo_y, lat[q]); hi_y = std::max(hi_y, lat[q]);
    }
    lo_x -= 0.0005; lo_y -= 0.0005; hi_x += 0.0005; hi_y += 0.0005;
    std::vector<size_t> near;
    for (size_t j = 0; j + 1 < bp.size(); j += 2)
        if (bp[j] >= lo_x && bp[j] <= hi_x && bp[j + 1] >= lo_y && bp[j + 1] <= hi_y) near.push_back(j);
    if (near.empty()) return false;
    double k = std::cos(lat[s0] * kDegToRad);
    int hits = 0;
    for (int64_t q = s0; q < s1; ++q) {
        double dmin = INFINITY;
        for (size_t j : near) dmin = std::min(dmin, std::hypot((lon[q] - bp[j]) * k, lat[q] - bp[j + 1]) * 111320.0);
        if (dmin < 25.0) ++hits;
    }
    return hits >= 2;
}

// One parcel -> its route graph (rns510_route.TileGraph's arrays from
// MapData.decode_tile(): the segments, end keys, lengths, eeu.si flags,
// ADAS speeds and simple turn bans).
void decode_graph(const rc_rtiles* rt, int layer, const uint8_t* b, int64_t blen, Graph& g) {
    g = Graph();
    g.status = 1;
    // parcel_reader.read_header(), and the full header the ADAS lookup needs
    if (blen < kPclOffsSize) return;
    int64_t v[89 + 74];
    for (int k = 0; k < 89; ++k) v[k] = rd16(b, 2 * k);
    int64_t size = v[0];
    if (!(4 * kHeaderPairs <= size && size <= blen)) return;
    std::vector<std::pair<int64_t, int64_t>> secs;   // (offset, list field) of the non-empty sections
    for (const auto& s : kSections)
        if (v[s[1]]) secs.emplace_back(v[s[0]], s[0]);
    std::stable_sort(secs.begin(), secs.end(),
                     [](const std::pair<int64_t, int64_t>& x, const std::pair<int64_t, int64_t>& y) {
                         return x.first < y.first;
                     });
    auto sec_size = [&](int64_t off) {   // parcel_reader.section_sizes()
        int64_t end = blen;
        for (const auto& s : secs)
            if (s.first > off) { end = s.first; break; }
        return end - off;
    };
    int64_t pos_off = v[0], pos_cnt = v[1], exc_off = v[4], exc_cnt = v[5], nodes_off = v[8];
    int64_t seg_off = v[10], seg_cnt = v[11], shp_off = v[32], shp_cnt = v[33];
    rc_parcel* p = rc_parcel_decode(b, blen, pos_off, sec_size(pos_off), pos_cnt, exc_off, sec_size(exc_off), exc_cnt,
                                    seg_off, sec_size(seg_off), seg_cnt, nodes_off, sec_size(nodes_off), shp_off,
                                    shp_cnt);
    if (!p) {
        g.status = 2;
        return;
    }
    int64_t n_si_ = 0, n_st = 0, n_lon = 0, n_lat = 0, n_bf = 0, n_bt = 0;
    const int64_t* si = rc_parcel_array(p, 0, &n_si_);
    const int64_t* st = rc_parcel_array(p, 3, &n_st);
    const int64_t* plon = rc_parcel_array(p, 4, &n_lon);
    const int64_t* plat = rc_parcel_array(p, 5, &n_lat);
    const int64_t* bf = rc_parcel_array(p, 7, &n_bf);
    const int64_t* bt = rc_parcel_array(p, 8, &n_bt);
    const int64_t m = n_si_;
    g.status = 0;
    g.m = m;
    // points in degrees, as decode_arrays() (pt / 1e5)
    std::vector<double> lon(static_cast<size_t>(n_lon)), lat(static_cast<size_t>(n_lat));
    for (int64_t q = 0; q < n_lon; ++q) {
        lon[q] = static_cast<double>(plon[q]) / 1e5;
        lat[q] = static_cast<double>(plat[q]) / 1e5;
    }
    // cumulative equirectangular length over all the tile's points
    std::vector<double> cum(static_cast<size_t>(n_lon) + (n_lon ? 0 : 1), 0.0);
    for (int64_t q = 0; q + 1 < n_lon; ++q) {
        double k = std::cos(lat[q] * kDegToRad);
        cum[q + 1] = cum[q] + std::hypot((lon[q + 1] - lon[q]) * k, lat[q + 1] - lat[q]) * 111320.0;
    }
    std::vector<int64_t> sp, slr, srl;
    adas_speeds(b, blen, secs, m, sp, slr, srl);
    const int64_t n_sitab = static_cast<int64_t>(rt->si_l2r.size());
    for (auto* a : {&g.ax, &g.ay, &g.bx, &g.by, &g.l2r, &g.r2l, &g.klass, &g.toll, &g.speed_lr, &g.speed_rl})
        a->resize(static_cast<size_t>(m));
    g.length.resize(static_cast<size_t>(m));
    const bool along = layer != 0 && !rt->blocked.empty();
    g.along.assign(static_cast<size_t>(m), 0);
    for (int64_t i = 0; i < m; ++i) {
        int64_t s0 = st[i], s1 = st[i + 1];
        g.ax[i] = static_cast<int64_t>(std::nearbyint(lon[s0] * 1e5));
        g.ay[i] = static_cast<int64_t>(std::nearbyint(lat[s0] * 1e5));
        g.bx[i] = static_cast<int64_t>(std::nearbyint(lon[s1 - 1] * 1e5));
        g.by[i] = static_cast<int64_t>(std::nearbyint(lat[s1 - 1] * 1e5));
        g.length[i] = cum[s1 - 1] - cum[s0];
        int64_t c = si[i];
        bool ok = c >= 0 && c < n_sitab;
        g.l2r[i] = ok ? rt->si_l2r[c] : 0;
        g.r2l[i] = ok ? rt->si_r2l[c] : 0;
        g.klass[i] = ok ? rt->si_klass[c] : 7;
        g.toll[i] = ok ? rt->si_toll[c] : 0;
        g.speed_lr[i] = slr[i] > 0 ? slr[i] : sp[i];
        g.speed_rl[i] = srl[i] > 0 ? srl[i] : sp[i];
        if (along) g.along[i] = runs_along(rt->blocked, lon, lat, s0, s1) ? 1 : 0;
    }
    // simple turn bans, each (from, to) once
    std::unordered_set<uint64_t> seen;
    for (int64_t k = 0; k < n_bf && k < n_bt; ++k) {
        if (bf[k] < 0 || bf[k] >= m || bt[k] < 0 || bt[k] >= m) continue;
        if (!seen.insert(pack(bf[k], bt[k])).second) continue;
        g.ban_from.push_back(bf[k]);
        g.ban_to.push_back(bt[k]);
    }
    rc_parcel_free(p);
}

void index_boxes(Boxes& bx) {
    bx.indexed = true;
    bx.nx = bx.ny = 0;
    bx.off.clear();
    bx.rows.clear();
    double lo_x = INFINITY, lo_y = INFINITY, hi_x = -INFINITY, hi_y = -INFINITY;
    const size_t n = bx.ids.size();
    auto valid = [&](size_t r) { return bx.x0[r] <= bx.x1[r] && bx.y0[r] <= bx.y1[r]; };   // NaN: no box
    for (size_t r = 0; r < n; ++r) {
        if (!valid(r)) continue;
        lo_x = std::min(lo_x, bx.x0[r]); hi_x = std::max(hi_x, bx.x1[r]);
        lo_y = std::min(lo_y, bx.y0[r]); hi_y = std::max(hi_y, bx.y1[r]);
    }
    if (!(lo_x <= hi_x)) return;
    bx.gx0 = lo_x;
    bx.gy0 = lo_y;
    bx.nx = static_cast<int64_t>((hi_x - lo_x) / kGrid) + 1;
    bx.ny = static_cast<int64_t>((hi_y - lo_y) / kGrid) + 1;
    auto span = [&](size_t r, int64_t& ax, int64_t& az, int64_t& ay, int64_t& aw) {
        ax = std::clamp<int64_t>(static_cast<int64_t>((bx.x0[r] - bx.gx0) / kGrid), 0, bx.nx - 1);
        az = std::clamp<int64_t>(static_cast<int64_t>((bx.x1[r] - bx.gx0) / kGrid), 0, bx.nx - 1);
        ay = std::clamp<int64_t>(static_cast<int64_t>((bx.y0[r] - bx.gy0) / kGrid), 0, bx.ny - 1);
        aw = std::clamp<int64_t>(static_cast<int64_t>((bx.y1[r] - bx.gy0) / kGrid), 0, bx.ny - 1);
    };
    std::vector<int32_t> count(static_cast<size_t>(bx.nx * bx.ny) + 1, 0);
    int64_t ax, az, ay, aw;
    for (size_t r = 0; r < n; ++r) {
        if (!valid(r)) continue;
        span(r, ax, az, ay, aw);
        for (int64_t gy = ay; gy <= aw; ++gy)
            for (int64_t gx = ax; gx <= az; ++gx) ++count[gy * bx.nx + gx];
    }
    bx.off.assign(count.size(), 0);
    for (size_t c = 0; c + 1 < count.size(); ++c) bx.off[c + 1] = bx.off[c] + count[c];
    bx.rows.resize(static_cast<size_t>(bx.off.back()));
    std::vector<int32_t> fill(bx.off.begin(), bx.off.end() - 1);
    for (size_t r = 0; r < n; ++r) {
        if (!valid(r)) continue;
        span(r, ax, az, ay, aw);
        for (int64_t gy = ay; gy <= aw; ++gy)
            for (int64_t gx = ax; gx <= az; ++gx) bx.rows[fill[gy * bx.nx + gx]++] = static_cast<int32_t>(r);
    }
}

// MapData.tile_ids_in_bbox() for the cell (cx, cy) padded as Router.tiles_at(): sorted ids.
void cell_ids(rc_rtiles* rt, int layer, int64_t cx, int64_t cy, std::vector<int64_t>& out) {
    out.clear();
    if (layer < 0 || layer >= kLayers) return;
    Boxes& bx = rt->boxes[layer];
    if (bx.ids.empty()) return;
    if (!bx.indexed) index_boxes(bx);
    double x0 = static_cast<double>(cx * kCell) * 1e-5, y0 = static_cast<double>(cy * kCell) * 1e-5;
    double lo_x = x0 - kCellPad, hi_x = x0 + kCell * 1e-5 + kCellPad;
    double lo_y = y0 - kCellPad, hi_y = y0 + kCell * 1e-5 + kCellPad;
    auto test = [&](int32_t r) {
        return bx.x1[r] >= lo_x && bx.x0[r] <= hi_x && bx.y1[r] >= lo_y && bx.y0[r] <= hi_y;
    };
    if (!bx.nx) return;
    auto grid = [&](double v, double g0, int64_t n) {
        return std::clamp<int64_t>(static_cast<int64_t>((v - g0) / kGrid), 0, n - 1);
    };
    const int64_t ax = grid(lo_x, bx.gx0, bx.nx), az = grid(hi_x, bx.gx0, bx.nx);
    const int64_t ay = grid(lo_y, bx.gy0, bx.ny), aw = grid(hi_y, bx.gy0, bx.ny);
    for (int64_t gy = ay; gy <= aw; ++gy)
        for (int64_t gx = ax; gx <= az; ++gx) {
            const int64_t c = gy * bx.nx + gx;
            for (int32_t k = bx.off[c]; k < bx.off[c + 1]; ++k)
                if (test(bx.rows[k])) out.push_back(bx.ids[bx.rows[k]]);
        }
    std::sort(out.begin(), out.end());
    out.erase(std::unique(out.begin(), out.end()), out.end());
}

}  // namespace

extern "C" {

rc_rtiles* rc_rtiles_new(int64_t n_si, const uint8_t* l2r, const uint8_t* r2l, const int32_t* klass,
                         const uint8_t* toll) {
    auto* rt = new rc_rtiles();
    rt->si_l2r.assign(l2r, l2r + n_si);
    rt->si_r2l.assign(r2l, r2l + n_si);
    rt->si_klass.assign(klass, klass + n_si);
    rt->si_toll.assign(toll, toll + n_si);
    return rt;
}

void rc_rtiles_free(rc_rtiles* rt) { delete rt; }

void rc_rtiles_set_boxes(rc_rtiles* rt, int32_t layer, int64_t n, const int64_t* ids, const double* lon_min,
                         const double* lon_max, const double* lat_min, const double* lat_max) {
    if (layer < 0 || layer >= kLayers) return;
    Boxes& bx = rt->boxes[layer];
    bx = Boxes();
    bx.ids.assign(ids, ids + n);
    bx.x0.assign(lon_min, lon_min + n);
    bx.x1.assign(lon_max, lon_max + n);
    bx.y0.assign(lat_min, lat_min + n);
    bx.y1.assign(lat_max, lat_max + n);
}

void rc_rtiles_set_blocked(rc_rtiles* rt, const double* lonlat, int64_t n) {
    rt->blocked.assign(lonlat, lonlat + 2 * n);
}

int64_t rc_rtiles_cell(rc_rtiles* rt, int32_t layer, int64_t cx, int64_t cy, int64_t* out, int64_t cap) {
    if (!out) cell_ids(rt, layer, cx, cy, rt->found);
    int64_t n = static_cast<int64_t>(rt->found.size());
    for (int64_t k = 0; out && k < n && k < cap; ++k) out[k] = rt->found[k];
    return n;
}

int64_t rc_rtiles_fill(rc_rtiles* rt, rc_router* r) {
    int64_t n = rc_router_need(r, nullptr, 0);
    std::vector<int64_t> need(static_cast<size_t>(n));
    if (n) rc_router_need(r, need.data(), n);
    rt->pending.clear();
    std::unordered_set<uint64_t> listed;
    for (int64_t k = 0; k + 2 < n; k += 3) {   // (layer, -1, tile id)
        int64_t layer = need[k], tid = need[k + 2];
        if (rc_router_has_tile(r, static_cast<int32_t>(layer), tid)) continue;
        if (!listed.insert((static_cast<uint64_t>(layer) << 40) | static_cast<uint64_t>(tid)).second) continue;
        rt->pending.push_back(layer);
        rt->pending.push_back(tid);
    }
    return static_cast<int64_t>(rt->pending.size() / 2);
}

void rc_rtiles_pending(const rc_rtiles* rt, int64_t* out) {
    std::copy(rt->pending.begin(), rt->pending.end(), out);
}

int32_t rc_router_add_parcel(rc_router* r, const rc_rtiles* rt, int32_t layer, int64_t tile_id, const uint8_t* blob,
                             int64_t blen) {
    if (rc_router_has_tile(r, layer, tile_id)) return 0;
    Graph g;
    decode_graph(rt, layer, blob, blen, g);
    std::vector<uint8_t> l2r(g.l2r.begin(), g.l2r.end()), r2l(g.r2l.begin(), g.r2l.end()),
        toll(g.toll.begin(), g.toll.end());
    std::vector<int32_t> klass(g.klass.begin(), g.klass.end());
    rc_router_add_tile(r, layer, tile_id, g.m, g.ax.data(), g.ay.data(), g.bx.data(), g.by.data(), g.length.data(),
                       l2r.data(), r2l.data(), klass.data(), toll.data(), g.speed_lr.data(), g.speed_rl.data(),
                       g.along.data(), static_cast<int64_t>(g.ban_from.size()), g.ban_from.data(), g.ban_to.data());
    return g.status;
}

rc_rgraph* rc_rgraph_decode(const rc_rtiles* rt, int32_t layer, const uint8_t* blob, int64_t blen) {
    auto* out = new rc_rgraph();
    decode_graph(rt, layer, blob, blen, out->g);
    return out;
}

int32_t rc_rgraph_status(const rc_rgraph* g) { return g->g.status; }

const int64_t* rc_rgraph_ints(const rc_rgraph* g, int32_t which, int64_t* len) {
    const std::vector<int64_t>* a[] = {&g->g.ax, &g->g.ay, &g->g.bx, &g->g.by, &g->g.l2r, &g->g.r2l,
                                       &g->g.klass, &g->g.toll, &g->g.speed_lr, &g->g.speed_rl,
                                       &g->g.ban_from, &g->g.ban_to};
    if (which < 0 || which >= 12) { *len = 0; return nullptr; }
    *len = static_cast<int64_t>(a[which]->size());
    return a[which]->data();
}

const double* rc_rgraph_length(const rc_rgraph* g, int64_t* len) {
    *len = static_cast<int64_t>(g->g.length.size());
    return g->g.length.data();
}

const uint8_t* rc_rgraph_along(const rc_rgraph* g, int64_t* len) {
    *len = static_cast<int64_t>(g->g.along.size());
    return g->g.along.data();
}

void rc_rgraph_free(rc_rgraph* g) { delete g; }

}  // extern "C"
