// rns510tiles_draw -- one decompressed map tile -> the drawing arrays of
// map_compressed_reader.build_tile_arrays_from_parcel(): the segments with
// two or more points, their packed points (degrees), end nodes, eeu.si
// index, address road id, ADAS speeds, edge markers, the banned turns
// (simple and multi-segment, re-indexed to the kept segments) and the end
// nodes in first-seen order with their degree and point. The lazily decoded
// extras (signposts, lanes, ...) stay in Python. See rns510core.h.
#include "rns510core.h"

#include <algorithm>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

constexpr int kHeaderPairs = 17;         // parcel_reader.HEADER_ENTRIES
constexpr int64_t kPclOffsSize = 326;    // parcel_reader.PCL_OFFS_SIZE
// parcel_reader._PCL_SECTION_IDX: (list field, count field) of every section
const int kSecIdx[][2] = {
    {0, 1}, {2, 3}, {4, 5}, {6, 7}, {8, 9}, {10, 11}, {12, 13}, {14, 15}, {16, 17}, {18, 19}, {20, 21},
    {22, 23}, {24, 25}, {26, 27}, {28, 29}, {30, 31}, {32, 33}, {35, 36}, {37, 38}, {39, 40}, {41, 42},
    {43, 44}, {47, 48}, {49, 50}, {52, 53}, {54, 55}, {56, 57}, {58, 59}, {60, 61}, {62, 63}, {64, 65},
    {66, 67}, {68, 69}, {70, 71}, {72, 73}, {74, 75}, {76, 77}, {78, 79}, {80, 81}, {82, 83}, {84, 85},
    {87, 88}};
constexpr int kAdasList = 20;      // PCL_OFFS_FIELDS index of adas_list
constexpr int kTurnResList = 35;   // ... of turn_res_list (count at 36)

inline int64_t rd16(const uint8_t* b, int64_t p) { return int64_t(b[p]) | (int64_t(b[p + 1]) << 8); }
inline int64_t rd32(const uint8_t* b, int64_t p) { return rd16(b, p) | (rd16(b, p + 2) << 16); }

}  // namespace

// Arrays, in this order (see rc_dtile_pack).
enum {
    D_STARTS, D_LEFT, D_RIGHT, D_SEGINFO, D_ROAD, D_MARKER, D_SPEED, D_SPEED_LR, D_SPEED_RL,
    D_BAN_FROM, D_BAN_TO, D_BAN_SIDE, D_BAN_MULTI, D_PATH_OFF, D_PATH, D_KEEP,
    D_RAW_LEFT, D_RAW_RIGHT, D_RAW_MARKER, D_NODE_ID, D_NODE_COUNT, D_NODE_PT, D_INFO, D_COUNT
};

struct rc_dtile {
    int32_t status = 1;   // 0 decoded; 1 the reference raises (tile unresolved); 2 kernel refused it
    std::vector<int64_t> a[D_COUNT];
    std::vector<double> xy;
};

namespace {

// parcel_reader.decode_adas() as _adas_speed_limits() uses it: per segment
// 0..n-1 the (speed, speed_lr, speed_rl) values; *ok false where the
// reference raises (all zero then); *any_limits: a record has
// no_of_speed_limits; *n_recs: records decoded.
void adas(const uint8_t* b, int64_t blen, const std::vector<std::pair<int64_t, int64_t>>& secs, const int64_t* v,
          int64_t n, std::vector<int64_t>& sp, std::vector<int64_t>& lr, std::vector<int64_t>& rl, bool* ok,
          bool* any_limits, int64_t* n_recs) {
    sp.assign(static_cast<size_t>(n), 0);
    lr.assign(static_cast<size_t>(n), 0);
    rl.assign(static_cast<size_t>(n), 0);
    *ok = true;
    *any_limits = false;
    *n_recs = 0;
    int64_t off = -1, end = blen;
    for (size_t i = 0; i < secs.size(); ++i) {
        if (secs[i].second == kAdasList) {
            off = secs[i].first;
            end = i + 1 < secs.size() ? secs[i + 1].first : blen;
            break;
        }
    }
    if (off < 0) return;   // no adas section: []
    const int64_t cnt = v[kAdasList + 1];
    std::vector<int64_t> s_sp(static_cast<size_t>(n), 0), s_lr(static_cast<size_t>(n), 0),
        s_rl(static_cast<size_t>(n), 0);
    bool limits = false;
    int64_t p = off;
    for (int64_t r = 0; r < cnt; ++r) {
        if (p + 3 > blen) { *ok = false; return; }   // IndexError
        int64_t seg = rd16(b, p), content = b[p + 2], v_sp = 0, v_rl = 0, v_lr = 0;
        p += 3;
        if (content & 0x02) { if (p >= blen) { *ok = false; return; } v_sp = b[p]; p += 1; }
        if ((content >> 2) & 3) { if (p >= blen) { *ok = false; return; } p += 1; }
        if (p >= blen) { *ok = false; return; }
        if (b[p]) limits = true;   // no_of_speed_limits
        p += 1;
        if (content & 0x40) { if (p >= blen) { *ok = false; return; } v_rl = b[p]; p += 1; }
        if (content & 0x80) { if (p >= blen) { *ok = false; return; } v_lr = b[p]; p += 1; }
        if (p >= blen) { *ok = false; return; }
        p += 1;   // incity
        if (seg < n) {
            s_sp[static_cast<size_t>(seg)] = v_sp;
            s_lr[static_cast<size_t>(seg)] = v_lr;
            s_rl[static_cast<size_t>(seg)] = v_rl;
        }
    }
    if (p != end && !(p + 2 == end && end == blen)) { *ok = false; return; }   // _check_section_end
    sp.swap(s_sp);
    lr.swap(s_lr);
    rl.swap(s_rl);
    *any_limits = limits;
    *n_recs = cnt;
}

void decode(rc_dtile* t, const uint8_t* b, int64_t blen) {
    t->status = 1;
    // _adas_speed_limits()' header scan raises below the full header size,
    // and read_header() for an implausible positions offset
    if (blen < kPclOffsSize) return;
    int64_t v[89];
    for (int k = 0; k < 89; ++k) v[k] = rd16(b, 2 * k);
    if (!(4 * kHeaderPairs <= v[0] && v[0] <= blen)) return;
    std::vector<std::pair<int64_t, int64_t>> secs;   // (offset, list field), non-empty sections by offset
    for (const auto& s : kSecIdx)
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
    const int64_t pos_off = v[0], pos_cnt = v[1], exc_off = v[4], exc_cnt = v[5], nodes_off = v[8];
    const int64_t seg_off = v[10], seg_cnt = v[11], shp_off = v[32], shp_cnt = v[33];
    rc_parcel* p = rc_parcel_decode(b, blen, pos_off, sec_size(pos_off), pos_cnt, exc_off, sec_size(exc_off), exc_cnt,
                                    seg_off, sec_size(seg_off), seg_cnt, nodes_off, sec_size(nodes_off), shp_off,
                                    shp_cnt);
    if (!p) {
        t->status = 2;
        return;
    }
    int64_t n_si = 0, n_l = 0, n_r = 0, n_st = 0, n_lon = 0, n_lat = 0, n_mk = 0, n_bf = 0, n_bt = 0, n_bs = 0;
    int64_t n_nss = 0, n_nsc = 0, n_ss = 0, n_sd = 0;
    const int64_t* si = rc_parcel_array(p, 0, &n_si);
    const int64_t* left = rc_parcel_array(p, 1, &n_l);
    const int64_t* right = rc_parcel_array(p, 2, &n_r);
    const int64_t* st = rc_parcel_array(p, 3, &n_st);
    const int64_t* plon = rc_parcel_array(p, 4, &n_lon);
    const int64_t* plat = rc_parcel_array(p, 5, &n_lat);
    const int64_t* marker = rc_parcel_array(p, 6, &n_mk);
    const int64_t* bf = rc_parcel_array(p, 7, &n_bf);
    const int64_t* bt = rc_parcel_array(p, 8, &n_bt);
    const int64_t* bs = rc_parcel_array(p, 9, &n_bs);
    const int64_t* ns_start = rc_parcel_array(p, 10, &n_nss);
    const int64_t* ns_count = rc_parcel_array(p, 11, &n_nsc);
    const int64_t* slot_seg = rc_parcel_array(p, 12, &n_ss);
    const int64_t* slot_side = rc_parcel_array(p, 13, &n_sd);
    const int64_t n = n_si;   // segments
    auto& A = t->a;

    // banned turns (parcel_fast._turn_bans()): the kernel's simple bans,
    // then the turn_res records followed through the node slot lists
    std::vector<int64_t> f(bf, bf + n_bf), to(bt, bt + n_bt), side(bs, bs + n_bs), multi(n_bf, 0);
    std::vector<int64_t> path_off{0}, path;
    if (v[kTurnResList + 1]) {
        int64_t off = -1, end = blen, cnt = v[kTurnResList + 1];
        for (size_t i = 0; i < secs.size(); ++i)
            if (secs[i].second == kTurnResList) {
                off = secs[i].first;
                end = i + 1 < secs.size() ? secs[i + 1].first : blen;
                break;
            }
        std::vector<int64_t> recs;
        bool recs_ok = off >= 0;
        if (recs_ok) {
            for (int64_t k = 0; k < cnt; ++k) {
                if (off + 4 * k + 4 > blen) {   // struct.error: not caught, the tile does not decode
                    rc_parcel_free(p);
                    return;
                }
                recs.push_back(rd32(b, off + 4 * k));
            }
            const int64_t e = off + 4 * cnt;
            if (e != end && !(e + 2 == end && end == blen)) recs_ok = false;   // ValueError: no multi bans
        }
        if (recs_ok) {
            for (int64_t rv : recs) {
                const int64_t s = rv & 0xFFF, hand = (rv >> 31) & 1, na = std::min<int64_t>(((rv >> 13) & 7) + 1, 5);
                if (s >= n) continue;
                if ((marker[s] >> hand) & 1) continue;
                int64_t node = hand ? right[s] : left[s];
                std::vector<int64_t> pth{s};
                bool ok = true;
                for (int64_t j = 0; j < na; ++j) {
                    const int64_t a = (rv >> (16 + 3 * j)) & 7;
                    if (node >= n_nss || ns_start[node] < 0 || a >= ns_count[node]) {
                        ok = false;
                        break;
                    }
                    const int64_t q = ns_start[node] + a;
                    const int64_t nxt = slot_seg[q], nside = slot_side[q];
                    pth.push_back(nxt);
                    const int64_t far = 1 - nside;
                    if (nxt < 0 || nxt >= n) {   // numpy IndexError: the tile does not decode
                        rc_parcel_free(p);
                        return;
                    }
                    if ((marker[nxt] >> far) & 1) break;   // leaves the parcel
                    node = far ? right[nxt] : left[nxt];
                }
                if (ok) {
                    f.push_back(s);
                    to.push_back(pth[1]);
                    side.push_back(hand);
                    multi.push_back(1);
                    path.insert(path.end(), pth.begin(), pth.end());
                    path_off.push_back(static_cast<int64_t>(path.size()));
                }
            }
        }
    }

    // segments with >= 2 points, their points packed
    std::vector<int64_t>& keep = A[D_KEEP];
    for (int64_t i = 0; i < n; ++i)
        if (st[i + 1] - st[i] >= 2) keep.push_back(i);
    const int64_t m = static_cast<int64_t>(keep.size());
    std::vector<int64_t>& ns = A[D_STARTS];
    if (m == n) {
        ns.assign(st, st + n + 1);
        const int64_t total = st[n];
        t->xy.resize(static_cast<size_t>(2 * total));
        for (int64_t q = 0; q < total; ++q) {
            t->xy[2 * q] = static_cast<double>(plon[q]) / 1e5;
            t->xy[2 * q + 1] = static_cast<double>(plat[q]) / 1e5;
        }
    } else {
        ns.assign(static_cast<size_t>(m + 1), 0);
        for (int64_t k = 0; k < m; ++k) ns[k + 1] = ns[k] + (st[keep[k] + 1] - st[keep[k]]);
        t->xy.resize(static_cast<size_t>(2 * ns[m]));
        for (int64_t k = 0; k < m; ++k) {
            int64_t o = ns[k];
            for (int64_t q = st[keep[k]]; q < st[keep[k] + 1]; ++q, ++o) {
                t->xy[2 * o] = static_cast<double>(plon[q]) / 1e5;
                t->xy[2 * o + 1] = static_cast<double>(plat[q]) / 1e5;
            }
        }
    }

    // per raw segment: address road id (abs, short, long; later wins)
    std::vector<int64_t> road(static_cast<size_t>(n), -1);
    const int64_t widths[3] = {7, 11, 13};
    for (int k = 0; k < 3; ++k) {
        const int64_t off = v[2 * (7 + k)], count = v[2 * (7 + k) + 1];
        if (!count) continue;
        const int64_t avail = std::max<int64_t>(0, (blen - off) / widths[k]);
        const int64_t c = std::min(count, avail);
        for (int64_t r = 0; r < c; ++r) {
            const int64_t o = off + r * widths[k];
            const int64_t s = rd16(b, o), rid = rd32(b, o + 3);
            if (s >= 0 && s < n) road[static_cast<size_t>(s)] = rid;
        }
    }
    std::vector<int64_t> sp, slr, srl;
    bool adas_ok = false, any_limits = false;
    int64_t n_recs = 0;
    adas(b, blen, secs, v, n, sp, slr, srl, &adas_ok, &any_limits, &n_recs);

    for (int d : {D_LEFT, D_RIGHT, D_SEGINFO, D_ROAD, D_MARKER, D_SPEED, D_SPEED_LR, D_SPEED_RL})
        A[d].resize(static_cast<size_t>(m));
    for (int64_t k = 0; k < m; ++k) {
        const int64_t s = keep[k];
        A[D_LEFT][k] = left[s];
        A[D_RIGHT][k] = right[s];
        A[D_SEGINFO][k] = si[s];
        A[D_ROAD][k] = road[s];
        A[D_MARKER][k] = marker[s];
        A[D_SPEED][k] = sp[s];
        A[D_SPEED_LR][k] = slr[s];
        A[D_SPEED_RL][k] = srl[s];
    }
    A[D_RAW_LEFT].assign(left, left + n);
    A[D_RAW_RIGHT].assign(right, right + n);
    A[D_RAW_MARKER].assign(marker, marker + n_mk);

    // bans re-indexed to kept positions (_kept_turn_bans()); entries
    // touching a dropped segment (or out of range) are dropped
    {
        std::vector<int64_t> pos(static_cast<size_t>(m ? keep[m - 1] + 1 : 0), -1);
        for (int64_t k = 0; k < m; ++k) pos[static_cast<size_t>(keep[k])] = k;
        const int64_t np = static_cast<int64_t>(pos.size());
        auto remap = [&](int64_t x) { return x >= 0 && x < np ? pos[static_cast<size_t>(x)] : -1; };
        size_t mi = 0;   // multi entries, in order, own a path each
        for (size_t k = 0; k < f.size(); ++k) {
            const int64_t rf = remap(f[k]), rt = remap(to[k]);
            bool keep_path = true;
            std::vector<int64_t> rp;
            if (multi[k]) {
                for (int64_t q = path_off[mi]; q < path_off[mi + 1]; ++q) {
                    const int64_t r = remap(path[q]);
                    if (r < 0) keep_path = false;
                    rp.push_back(r);
                }
                ++mi;
                if (keep_path) {
                    A[D_PATH].insert(A[D_PATH].end(), rp.begin(), rp.end());
                    A[D_PATH_OFF].push_back(static_cast<int64_t>(A[D_PATH].size()));
                }
            }
            if (rf >= 0 && rt >= 0 && keep_path) {
                A[D_BAN_FROM].push_back(rf);
                A[D_BAN_TO].push_back(rt);
                A[D_BAN_SIDE].push_back(side[k]);
                A[D_BAN_MULTI].push_back(multi[k]);
            }
        }
        A[D_PATH_OFF].insert(A[D_PATH_OFF].begin(), 0);
    }

    // end nodes in first-seen order (left, right of each kept segment)
    {
        std::unordered_map<int64_t, int64_t> at;
        at.reserve(static_cast<size_t>(2 * m));
        for (int64_t e = 0; e < 2 * m; ++e) {
            const int64_t k = e / 2;
            const int64_t id = (e & 1) ? A[D_RIGHT][k] : A[D_LEFT][k];
            auto it = at.find(id);
            if (it == at.end()) {
                at.emplace(id, static_cast<int64_t>(A[D_NODE_ID].size()));
                A[D_NODE_ID].push_back(id);
                A[D_NODE_COUNT].push_back(1);
                A[D_NODE_PT].push_back((e & 1) ? ns[k + 1] - 1 : ns[k]);
            } else {
                ++A[D_NODE_COUNT][static_cast<size_t>(it->second)];
            }
        }
    }
    // n segments; ADAS conditions to decode lazily (decoded, records,
    // some no_of_speed_limits); turn_res / lane_offs counts
    A[D_INFO] = {n, (adas_ok && n_recs > 0 && any_limits) ? 1 : 0, v[55]};
    rc_parcel_free(p);
    t->status = 0;
}

}  // namespace

extern "C" {

rc_dtile* rc_dtile_decode(const uint8_t* blob, int64_t blen) {
    rc_dtile* t = new rc_dtile();
    decode(t, blob, blen);
    return t;
}

int32_t rc_dtile_status(const rc_dtile* t) { return t->status; }

int64_t rc_dtile_pack(const rc_dtile* t, int64_t* sizes, int64_t* out) {
    int64_t total = 0;
    for (int d = 0; d < D_COUNT; ++d) {
        const int64_t s = static_cast<int64_t>(t->a[d].size());
        if (sizes) sizes[d] = s;
        if (out) std::copy(t->a[d].begin(), t->a[d].end(), out + total);
        total += s;
    }
    return total;
}

const double* rc_dtile_xy(const rc_dtile* t, int64_t* n) {
    *n = static_cast<int64_t>(t->xy.size());
    return t->xy.data();
}

void rc_dtile_free(rc_dtile* t) { delete t; }

}  // extern "C"
