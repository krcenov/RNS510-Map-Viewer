// rns510route -- the router's A* search (rns510_route.Router._leg /
// _mp0_path) over tile graphs handed over by Python. The search is
// resumable: when it reaches a map cell or tile it does not have, it stops
// and reports what it needs; Python loads that and calls it again. Costs,
// heuristic and tie-breaking (heap order by (f, counter)) are the Python
// router's, so the result is the same path. See rns510core.h.
#include "rns510core.h"

#include <algorithm>
#include <cmath>
#include <deque>
#include <limits>
#include <queue>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

constexpr int kLayers = 5;           // mp0, mg1, mg2, mg3, mg4 (search order)
constexpr int64_t kCell = 1000;      // rns510_route.CELL
constexpr double kMaxSpeed = 130.0;  // MAX_SPEED_KMH
constexpr double kInf = std::numeric_limits<double>::infinity();
constexpr double kDegToRad = 3.141592653589793 / 180.0;   // as Python's math.radians

inline uint64_t pack(int64_t x, int64_t y) {
    return (static_cast<uint64_t>(static_cast<uint32_t>(x)) << 32) | static_cast<uint32_t>(y);
}
inline int64_t floordiv(int64_t a, int64_t b) { return a >= 0 ? a / b : -((-a + b - 1) / b); }

double dist_m(double lon1, double lat1, double lon2, double lat2) {
    double k = std::cos(((lat1 + lat2) / 2.0) * kDegToRad);
    return std::hypot((lon2 - lon1) * k, lat2 - lat1) * 111320.0;
}
double key_dist(int64_t ax, int64_t ay, int64_t bx, int64_t by) {
    return dist_m(ax * 1e-5, ay * 1e-5, bx * 1e-5, by * 1e-5);
}

int class_speed(int c) {   // CLASS_SPEED_KMH
    static const int t[12] = {120, 100, 70, 40, 40, 60, 50, 30, 20, 15, 0, 30};
    return (c >= 0 && c < 12) ? t[c] : 30;
}

struct Tile {
    int layer = 0;
    int64_t tile_id = 0;
    int m = 0;
    std::vector<int64_t> ax, ay, bx, by, speed_lr, speed_rl;
    std::vector<double> length;
    std::vector<uint8_t> l2r, r2l, toll, along;
    std::vector<int32_t> klass;
    std::vector<uint64_t> bans;                // from << 32 | to, sorted
    // end key -> edges (ascending): adj_key[k]'s edges are adj_edge[adj_off[k] .. adj_off[k + 1])
    std::vector<uint64_t> adj_key;             // sorted, distinct
    std::vector<int32_t> adj_off, adj_edge;

    bool banned(uint64_t from_to) const { return std::binary_search(bans.begin(), bans.end(), from_to); }
    // The edges ending at key u: [first, last), or first == last when none.
    std::pair<const int32_t*, const int32_t*> edges_at(uint64_t u) const {
        auto it = std::lower_bound(adj_key.begin(), adj_key.end(), u);
        if (it == adj_key.end() || *it != u) return {nullptr, nullptr};
        size_t k = static_cast<size_t>(it - adj_key.begin());
        return {adj_edge.data() + adj_off[k], adj_edge.data() + adj_off[k + 1]};
    }
};

struct Item {
    double f;
    int64_t counter;
    double g;
    int64_t x, y;
    bool operator>(const Item& o) const { return f != o.f ? f > o.f : counter > o.counter; }
};

struct Prev {
    int64_t px = 0, py = 0;   // previous junction (unused for a start)
    int32_t slot = -1, edge = -1;
    uint8_t fwd = 0, start = 0;
};

}  // namespace

struct rc_router {
    std::deque<Tile> tiles;    // never moved once added
    std::unordered_map<uint64_t, int32_t> slot_of;                 // layer << 40 | tile id
    std::unordered_map<uint64_t, std::vector<int64_t>> cells[kLayers];  // cell -> tile ids (sorted)
    rc_rtiles* rtiles = nullptr;  // looks cells up itself when set (rc_router_set_rtiles)

    // search parameters
    int variant = 0;              // 0: leg (all layers), 1: mp0 path
    int mode = 0;                 // 0 fastest, 1 shortest, 2 economic
    int avoid_motorways = 0, avoid_ferries = 0, avoid_tolls = 0;
    double radii[kLayers] = {kInf, kInf, kInf, kInf, kInf};
    int64_t src_x = 0, src_y = 0, dst_x = 0, dst_y = 0;
    double limit_m = kInf;        // mp0 path: ellipse
    int64_t max_expanded = 400000;
    double block_penalty = 25.0;
    std::unordered_set<uint64_t> blocked;
    std::vector<double> avoid;    // x0, y0, x1, y1 ... in key units
    std::unordered_map<uint64_t, std::pair<double, uint8_t>> goal_extra;

    // search state
    std::priority_queue<Item, std::vector<Item>, std::greater<Item>> heap;
    std::unordered_map<uint64_t, double> best;
    std::unordered_map<uint64_t, Prev> prev;
    std::unordered_set<uint64_t> settled;
    int64_t counter = 0, expanded = 0;
    double best_total = kInf;
    bool has_end = false;
    int64_t end_x = 0, end_y = 0;
    int status = 0;
    std::vector<int64_t> need;    // (layer, a, b) triples: a cell (cx, cy) or a tile (-1, tile id)
    std::vector<int64_t> path;    // (layer, tile id, edge, fwd) per step, start to end
};

namespace {

uint64_t tile_key(int layer, int64_t tid) { return (static_cast<uint64_t>(layer) << 40) | static_cast<uint64_t>(tid); }

bool usable(const rc_router* r, const Tile& t, int i) {
    int c = t.klass[i];
    if (c == 10 || !(t.l2r[i] || t.r2l[i])) return false;
    if (r->avoid_motorways && (c == 0 || c == 1)) return false;
    if (r->avoid_ferries && (c == 9 || c == 11)) return false;
    if (r->avoid_tolls && t.toll[i]) return false;
    return true;
}

double speed_kmh(const Tile& t, int i, bool fwd) {
    int64_t s = fwd ? t.speed_lr[i] : t.speed_rl[i];
    if (!s || s >= 250) s = class_speed(t.klass[i]);
    return std::max(5.0, static_cast<double>(s));
}

double cost(const rc_router* r, double length, double speed) {
    if (r->mode == 1) return length;
    double t = length / (speed / 3.6);
    if (r->mode == 2) return 0.5 * t + 0.5 * length / (60 / 3.6);
    return t;
}

double heur(const rc_router* r, int64_t x, int64_t y, int64_t gx, int64_t gy) {
    double d = key_dist(x, y, gx, gy);
    return r->mode == 1 ? d : d / (kMaxSpeed / 3.6);
}

bool in_avoided(const rc_router* r, int64_t x, int64_t y) {
    for (size_t k = 0; k + 3 < r->avoid.size(); k += 4)
        if (r->avoid[k] <= x && x <= r->avoid[k + 2] && r->avoid[k + 1] <= y && y <= r->avoid[k + 3]) return true;
    return false;
}

// The tiles of `layer` around key (x, y) (the cell looked up in r->rtiles
// the first time), or nullptr after noting the missing tiles in r->need.
const std::vector<int64_t>* cell_tiles(rc_router* r, int layer, int64_t x, int64_t y, bool& missing) {
    int64_t cx = floordiv(x, kCell), cy = floordiv(y, kCell);
    auto it = r->cells[layer].find(pack(cx, cy));
    if (it == r->cells[layer].end()) {
        std::vector<int64_t> ids;
        if (r->rtiles) {
            ids.resize(static_cast<size_t>(rc_rtiles_cell(r->rtiles, layer, cx, cy, nullptr, 0)));
            rc_rtiles_cell(r->rtiles, layer, cx, cy, ids.data(), static_cast<int64_t>(ids.size()));
        }
        it = r->cells[layer].emplace(pack(cx, cy), std::move(ids)).first;
    }
    for (int64_t tid : it->second) {
        if (!r->slot_of.count(tile_key(layer, tid))) {
            r->need.insert(r->need.end(), {layer, -1, tid});
            missing = true;
        }
    }
    return missing ? nullptr : &it->second;
}

void push(rc_router* r, double c, int64_t vx, int64_t vy, int64_t gx, int64_t gy) {
    r->counter += 1;
    r->heap.push({c + heur(r, vx, vy, gx, gy), r->counter, c, vx, vy});
}

// One search step loop; returns the status (0 found, 1 not found, 2 needs data).
int run(rc_router* r) {
    r->need.clear();
    const bool leg = r->variant == 0;
    const int64_t gx = r->dst_x, gy = r->dst_y;
    while (!r->heap.empty()) {
        Item it = r->heap.top();
        uint64_t u = pack(it.x, it.y);
        if (leg) {
            if (it.f >= r->best_total) break;
        } else if (it.x == r->dst_x && it.y == r->dst_y) {
            r->has_end = true;
            r->end_x = it.x;
            r->end_y = it.y;
            break;
        }
        auto bi = r->best.find(u);
        if (r->settled.count(u) || it.g > (bi == r->best.end() ? kInf : bi->second)) {
            r->heap.pop();
            continue;
        }
        // everything this junction's edges need must be loaded first
        double dmin = leg ? std::min(key_dist(it.x, it.y, r->src_x, r->src_y), key_dist(it.x, it.y, gx, gy)) : 0.0;
        bool missing = false;
        const std::vector<int64_t>* lists[kLayers] = {nullptr, nullptr, nullptr, nullptr, nullptr};
        for (int layer = 0; layer < (leg ? kLayers : 1); ++layer) {
            if (leg && dmin > r->radii[layer]) continue;
            lists[layer] = cell_tiles(r, layer, it.x, it.y, missing);
        }
        if (missing) return 2;   // the item stays on the heap; resumed later
        r->heap.pop();
        r->settled.insert(u);
        r->expanded += 1;
        if (r->expanded > r->max_expanded) {
            if (!leg) return 1;
            break;
        }
        if (leg) {
            auto ge = r->goal_extra.find(u);
            if (ge != r->goal_extra.end()) {
                double tot = it.g + ge->second.first;
                if (tot < r->best_total) {
                    r->best_total = tot;
                    r->has_end = true;
                    r->end_x = it.x;
                    r->end_y = it.y;
                }
            }
        }
        auto pi = r->prev.find(u);
        const Prev* pin = pi == r->prev.end() ? nullptr : &pi->second;
        std::vector<std::pair<uint64_t, int64_t>> seen;
        for (int layer = 0; layer < kLayers; ++layer) {
            if (!lists[layer]) continue;
            for (int64_t tid : *lists[layer]) {
                int32_t slot = r->slot_of[tile_key(layer, tid)];
                const Tile& t = r->tiles[slot];
                auto ai = t.edges_at(u);
                for (const int32_t* e = ai.first; e != ai.second; ++e) {
                    const int32_t i = *e;
                    if (!usable(r, t, i)) continue;
                    bool fwd = t.ax[i] == it.x && t.ay[i] == it.y;
                    if (!(fwd ? t.l2r[i] : t.r2l[i])) continue;
                    int64_t vx = fwd ? t.bx[i] : t.ax[i], vy = fwd ? t.by[i] : t.ay[i];
                    if (vx == it.x && vy == it.y) continue;
                    if (!leg && key_dist(vx, vy, r->src_x, r->src_y) + key_dist(vx, vy, gx, gy) > r->limit_m) continue;
                    uint64_t v = pack(vx, vy);
                    bool blocked = (r->blocked.count(u) && r->blocked.count(v)) || (leg && t.along[i]) ||
                                   (!r->avoid.empty() && (in_avoided(r, it.x, it.y) || in_avoided(r, vx, vy)));
                    // the same segment stored in two tiles: (v, round(length)) seen already
                    int64_t rl = static_cast<int64_t>(std::nearbyint(t.length[i]));   // round half to even
                    bool dup = false;
                    for (const auto& sg : seen)
                        if (sg.first == v && sg.second == rl) { dup = true; break; }
                    if (dup) continue;
                    seen.emplace_back(v, rl);
                    if (pin && pin->slot == slot && t.banned((static_cast<uint64_t>(pin->edge) << 32) |
                                                             static_cast<uint32_t>(i)))
                        continue;   // banned turn
                    double c = it.g + cost(r, t.length[i], speed_kmh(t, i, fwd)) * (blocked ? r->block_penalty : 1.0);
                    auto bv = r->best.find(v);
                    if (c < (bv == r->best.end() ? kInf : bv->second)) {
                        r->best[v] = c;
                        Prev p;
                        p.px = it.x;
                        p.py = it.y;
                        p.slot = slot;
                        p.edge = i;
                        p.fwd = fwd;
                        r->prev[v] = p;
                        push(r, c, vx, vy, gx, gy);
                    }
                }
            }
        }
    }
    if (!r->has_end) return 1;
    // rebuild: from the end back to the start marker (leg) or to src (mp0 path)
    r->path.clear();
    int64_t kx = r->end_x, ky = r->end_y;
    std::vector<int64_t> rev;
    while (true) {
        if (!leg && kx == r->src_x && ky == r->src_y) break;
        auto pi2 = r->prev.find(pack(kx, ky));
        if (pi2 == r->prev.end()) return 1;
        const Prev& p = pi2->second;
        const Tile& t = r->tiles[p.slot];
        rev.insert(rev.end(), {static_cast<int64_t>(p.fwd), static_cast<int64_t>(p.edge), t.tile_id,
                               static_cast<int64_t>(t.layer)});
        if (p.start) break;
        kx = p.px;
        ky = p.py;
    }
    r->path.assign(rev.rbegin(), rev.rend());
    return 0;
}

}  // namespace

extern "C" {

rc_router* rc_router_new(void) { return new rc_router(); }
void rc_router_free(rc_router* r) { delete r; }

void rc_router_clear(rc_router* r) {
    r->tiles.clear();
    r->slot_of.clear();
    for (auto& c : r->cells) c.clear();
}

void rc_router_set_rtiles(rc_router* r, rc_rtiles* rt) { r->rtiles = rt; }

int32_t rc_router_has_tile(const rc_router* r, int32_t layer, int64_t tile_id) {
    return r->slot_of.count(tile_key(layer, tile_id)) ? 1 : 0;
}

void rc_router_add_tile(rc_router* r, int32_t layer, int64_t tile_id, int64_t m, const int64_t* ax, const int64_t* ay,
                        const int64_t* bx, const int64_t* by, const double* length, const uint8_t* l2r,
                        const uint8_t* r2l, const int32_t* klass, const uint8_t* toll, const int64_t* speed_lr,
                        const int64_t* speed_rl, const uint8_t* along, int64_t n_bans, const int64_t* ban_from,
                        const int64_t* ban_to) {
    uint64_t key = tile_key(layer, tile_id);
    if (r->slot_of.count(key)) return;
    Tile t;
    t.layer = layer;
    t.tile_id = tile_id;
    t.m = static_cast<int>(m);
    t.ax.assign(ax, ax + m); t.ay.assign(ay, ay + m); t.bx.assign(bx, bx + m); t.by.assign(by, by + m);
    t.length.assign(length, length + m);
    t.l2r.assign(l2r, l2r + m); t.r2l.assign(r2l, r2l + m); t.toll.assign(toll, toll + m);
    t.klass.assign(klass, klass + m);
    t.speed_lr.assign(speed_lr, speed_lr + m); t.speed_rl.assign(speed_rl, speed_rl + m);
    if (along) t.along.assign(along, along + m);
    else t.along.assign(static_cast<size_t>(m), 0);
    t.bans.reserve(static_cast<size_t>(n_bans));
    for (int64_t k = 0; k < n_bans; ++k)
        t.bans.push_back((static_cast<uint64_t>(ban_from[k]) << 32) | static_cast<uint32_t>(ban_to[k]));
    std::sort(t.bans.begin(), t.bans.end());
    t.bans.erase(std::unique(t.bans.begin(), t.bans.end()), t.bans.end());
    // (end key, edge) for both ends of every edge, by key then edge
    std::vector<std::pair<uint64_t, int32_t>> ends;
    ends.reserve(2 * static_cast<size_t>(t.m));
    for (int32_t i = 0; i < t.m; ++i) {
        ends.emplace_back(pack(t.ax[i], t.ay[i]), i);
        ends.emplace_back(pack(t.bx[i], t.by[i]), i);
    }
    std::sort(ends.begin(), ends.end());
    t.adj_edge.reserve(ends.size());
    for (size_t k = 0; k < ends.size(); ++k) {
        if (k == 0 || ends[k].first != ends[k - 1].first) {
            t.adj_key.push_back(ends[k].first);
            t.adj_off.push_back(static_cast<int32_t>(k));
        }
        t.adj_edge.push_back(ends[k].second);
    }
    t.adj_off.push_back(static_cast<int32_t>(ends.size()));
    r->slot_of[key] = static_cast<int32_t>(r->tiles.size());
    r->tiles.push_back(std::move(t));
}

void rc_router_begin(rc_router* r, int32_t variant, int32_t mode, int32_t avoid_motorways, int32_t avoid_ferries,
                     int32_t avoid_tolls, const double* radii, int64_t src_x, int64_t src_y, int64_t dst_x,
                     int64_t dst_y, double limit_m, int64_t max_expanded, double block_penalty,
                     const int64_t* blocked_xy, int64_t n_blocked, const double* avoid, int64_t n_avoid) {
    r->variant = variant;
    r->mode = mode;
    r->avoid_motorways = avoid_motorways;
    r->avoid_ferries = avoid_ferries;
    r->avoid_tolls = avoid_tolls;
    for (int k = 0; k < kLayers; ++k) r->radii[k] = radii ? radii[k] : kInf;
    r->src_x = src_x; r->src_y = src_y; r->dst_x = dst_x; r->dst_y = dst_y;
    r->limit_m = limit_m;
    r->max_expanded = max_expanded;
    r->block_penalty = block_penalty;
    r->blocked.clear();
    for (int64_t k = 0; k < n_blocked; ++k) r->blocked.insert(pack(blocked_xy[2 * k], blocked_xy[2 * k + 1]));
    r->avoid.assign(avoid, avoid + 4 * n_avoid);
    r->goal_extra.clear();
    r->heap = decltype(r->heap)();
    r->best.clear();
    r->prev.clear();
    r->settled.clear();
    r->counter = 0;
    r->expanded = 0;
    r->best_total = kInf;
    r->has_end = false;
    r->path.clear();
    r->need.clear();
    if (variant == 1) {   // mp0 path: starts at src with cost 0, counter 0
        r->best[pack(src_x, src_y)] = 0.0;
        r->heap.push({0.0, 0, 0.0, src_x, src_y});
    }
}

// Leg: a start entry (an end of the start segment, reached at `cost`).
void rc_router_add_start(rc_router* r, int64_t x, int64_t y, double c, int32_t layer, int64_t tile_id,
                         int32_t edge, int32_t fwd) {
    uint64_t k = pack(x, y);
    auto b = r->best.find(k);
    if (c < (b == r->best.end() ? kInf : b->second)) {
        r->best[k] = c;
        Prev p;
        p.slot = r->slot_of.count(tile_key(layer, tile_id)) ? r->slot_of[tile_key(layer, tile_id)] : -1;
        p.edge = edge;
        p.fwd = static_cast<uint8_t>(fwd);
        p.start = 1;
        r->prev[k] = p;
        push(r, c, x, y, r->dst_x, r->dst_y);
    }
}

// Leg: reaching junction (x, y) ends at the destination for `cost` more.
void rc_router_add_goal(rc_router* r, int64_t x, int64_t y, double c, int32_t fwd) {
    r->goal_extra[pack(x, y)] = {c, static_cast<uint8_t>(fwd)};
}

int32_t rc_router_run(rc_router* r) { return r->status = run(r); }

int64_t rc_router_need(const rc_router* r, int64_t* out, int64_t cap) {
    int64_t n = static_cast<int64_t>(r->need.size());
    for (int64_t k = 0; k < n && k < cap; ++k) out[k] = r->need[k];
    return n;
}

int64_t rc_router_path(const rc_router* r, int64_t* out, int64_t cap, int64_t* end_xy, int64_t* expanded) {
    int64_t n = static_cast<int64_t>(r->path.size());
    for (int64_t k = 0; k < n && k < cap; ++k) out[k] = r->path[k];
    end_xy[0] = r->end_x;
    end_xy[1] = r->end_y;
    *expanded = r->expanded;
    return n;
}

}  // extern "C"
