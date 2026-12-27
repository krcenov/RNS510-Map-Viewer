// rns510route -- the router's A* search (rns510_route.Router._leg /
// _mp0_path) over the map tiles; a tile is read from the map files
// (rns510tiles.cpp) when the search first reaches its cell. Costs,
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
    std::vector<uint8_t> ban_from;             // per edge: some ban starts from it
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
    int32_t x, y;   // junction key (1e-5 degrees fit easily)
    uint64_t skey;  // 0: the junction's state; else the arrival over a banned-from edge (state_key)
    bool operator>(const Item& o) const { return f != o.f ? f > o.f : counter > o.counter; }
};

// Open-addressing hash map from a 64-bit key to V (linear probing, at most
// half full). References are invalidated by inserting.
template <class V>
class FlatMap {
public:
    FlatMap() { rehash(64); }
    V* find(uint64_t k) {
        for (size_t i = slot(k);; i = (i + 1) & mask_) {
            if (!used_[i]) return nullptr;
            if (keys_[i] == k) return &vals_[i];
        }
    }
    V& operator[](uint64_t k) {
        if (2 * (size_ + 1) > keys_.size()) rehash(2 * keys_.size());
        size_t i = slot(k);
        for (; used_[i]; i = (i + 1) & mask_)
            if (keys_[i] == k) return vals_[i];
        used_[i] = 1;
        keys_[i] = k;
        vals_[i] = V();
        ++size_;
        return vals_[i];
    }
    void clear() {   // empty; a big table's memory is given back
        if (keys_.size() > (1u << 16)) {
            keys_.clear(); keys_.shrink_to_fit();
            vals_.clear(); vals_.shrink_to_fit();
            used_.clear(); used_.shrink_to_fit();
            rehash(64);
        } else if (size_) {
            std::fill(used_.begin(), used_.end(), 0);
        }
        size_ = 0;
    }
    size_t size() const { return size_; }

private:
    static uint64_t mix(uint64_t x) {   // splitmix64 finalizer
        x ^= x >> 30; x *= 0xbf58476d1ce4e5b9ULL;
        x ^= x >> 27; x *= 0x94d049bb133111ebULL;
        return x ^ (x >> 31);
    }
    size_t slot(uint64_t k) const { return static_cast<size_t>(mix(k)) & mask_; }
    void rehash(size_t n) {
        std::vector<uint64_t> ok = std::move(keys_);
        std::vector<V> ov = std::move(vals_);
        std::vector<uint8_t> ou = std::move(used_);
        keys_.assign(n, 0);
        vals_.assign(n, V());
        used_.assign(n, 0);
        mask_ = n - 1;
        size_ = 0;
        for (size_t i = 0; i < ou.size(); ++i)
            if (ou[i]) {
                size_t j = slot(ok[i]);
                while (used_[j]) j = (j + 1) & mask_;
                used_[j] = 1;
                keys_[j] = ok[i];
                vals_[j] = std::move(ov[i]);
                ++size_;
            }
    }
    std::vector<uint64_t> keys_;
    std::vector<V> vals_;
    std::vector<uint8_t> used_;
    size_t mask_ = 0, size_ = 0;
};

struct Prev {
    int64_t px = 0, py = 0;   // previous junction (unused for a start)
    uint64_t pskey = 0;       // the previous state's skey (0: the junction's own state)
    int32_t slot = -1, edge = -1;
    uint8_t fwd = 0, start = 0;
};

// A junction's search state: one hash lookup gives all of it.
struct Node {
    double best = kInf;       // cheapest cost found so far
    Prev prev;                // how it was reached (has_prev)
    uint8_t has_prev = 0, settled = 0;
};

// A map cell of one layer: its tile ids (sorted) and, once all of them are
// loaded, their slots in the same order.
struct Cell {
    std::vector<int64_t> ids;
    std::vector<int32_t> slots;
    bool complete = false;
};

// The search state of arriving at a junction over edge `edge` of tile
// `slot` (direction fwd) when a turn ban starts from that edge: which turns
// are allowed next depends on it, so it is kept apart from the junction's
// own state (a junction reached only over edges without bans is one state).
inline uint64_t state_key(int32_t slot, int32_t edge, bool fwd) {
    return (static_cast<uint64_t>(static_cast<uint32_t>(slot)) << 33) | (static_cast<uint64_t>(static_cast<uint32_t>(edge)) << 1) |
           (fwd ? 1u : 0u) | (1ULL << 63);
}

}  // namespace

struct rc_router {
    std::deque<Tile> tiles;    // never moved once added
    std::unordered_map<uint64_t, int32_t> slot_of;                 // layer << 40 | tile id
    std::deque<Cell> cell_store;                                    // never moved once added
    FlatMap<int32_t> cells[kLayers];                                // cell -> its index in cell_store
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
    FlatMap<Node> nodes;          // junction states
    FlatMap<Node> snodes;         // arrivals over banned-from edges (state_key)
    std::vector<std::pair<uint64_t, int64_t>> seen;   // per expansion, reused
    int64_t counter = 0, expanded = 0;
    double best_total = kInf;
    bool has_end = false;
    int64_t end_x = 0, end_y = 0;
    uint64_t end_skey = 0;
    int status = 0;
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

// The tiles of `layer` around key (x, y): the cell looked up in r->rtiles
// the first time, its tiles read from the map files (rc_rtiles_load) the
// first time; nullptr (and `failed`) if a tile cannot be read.
const Cell* cell_tiles(rc_router* r, int layer, int64_t x, int64_t y, bool& failed) {
    int64_t cx = floordiv(x, kCell), cy = floordiv(y, kCell);
    int32_t* idx = r->cells[layer].find(pack(cx, cy));
    Cell* cp;
    if (idx) {
        cp = &r->cell_store[static_cast<size_t>(*idx)];
    } else {
        r->cell_store.emplace_back();
        cp = &r->cell_store.back();
        if (r->rtiles) {
            cp->ids.resize(static_cast<size_t>(rc_rtiles_cell(r->rtiles, layer, cx, cy, nullptr, 0)));
            rc_rtiles_cell(r->rtiles, layer, cx, cy, cp->ids.data(), static_cast<int64_t>(cp->ids.size()));
        }
        r->cells[layer][pack(cx, cy)] = static_cast<int32_t>(r->cell_store.size() - 1);
    }
    Cell& c = *cp;
    if (c.complete) return &c;
    c.slots.clear();
    for (int64_t tid : c.ids) {
        auto s = r->slot_of.find(tile_key(layer, tid));
        if (s == r->slot_of.end()) {
            if (!r->rtiles || rc_rtiles_load(r->rtiles, r, layer, tid, r->variant == 0) < 0) {
                failed = true;
                return nullptr;
            }
            s = r->slot_of.find(tile_key(layer, tid));
        }
        c.slots.push_back(s->second);
    }
    c.complete = true;
    return &c;
}

void push(rc_router* r, double c, int64_t vx, int64_t vy, int64_t gx, int64_t gy, uint64_t skey = 0) {
    r->counter += 1;
    r->heap.push({c + heur(r, vx, vy, gx, gy), r->counter, c, static_cast<int32_t>(vx), static_cast<int32_t>(vy), skey});
}

// The search; returns the status (0 found, 1 not found, 3 a tile could not be read).
int run(rc_router* r) {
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
            r->end_skey = it.skey;
            break;
        }
        Node* nu = it.skey ? r->snodes.find(it.skey) : r->nodes.find(u);   // valid until the next insert
        if ((nu && nu->settled) || it.g > (nu ? nu->best : kInf)) {
            r->heap.pop();
            continue;
        }
        // everything this junction's edges need must be loaded first
        double dmin = leg ? std::min(key_dist(it.x, it.y, r->src_x, r->src_y), key_dist(it.x, it.y, gx, gy)) : 0.0;
        bool failed = false;
        const Cell* lists[kLayers] = {nullptr, nullptr, nullptr, nullptr, nullptr};
        for (int layer = 0; layer < (leg ? kLayers : 1) && !failed; ++layer) {
            if (leg && dmin > r->radii[layer]) continue;
            lists[layer] = cell_tiles(r, layer, it.x, it.y, failed);
        }
        if (failed) return 3;    // a tile could not be read
        r->heap.pop();
        if (!nu) nu = it.skey ? &r->snodes[it.skey] : &r->nodes[u];
        nu->settled = 1;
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
                    r->end_skey = it.skey;
                }
            }
        }
        const Prev pin_v = nu->prev;
        const Prev* pin = nu->has_prev ? &pin_v : nullptr;
        auto& seen = r->seen;
        seen.clear();
        for (int layer = 0; layer < kLayers; ++layer) {
            if (!lists[layer]) continue;
            for (int32_t slot : lists[layer]->slots) {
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
                    bool blocked = (!r->blocked.empty() && r->blocked.count(u) && r->blocked.count(v)) ||
                                   (leg && t.along[i]) ||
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
                    const uint64_t sk = t.ban_from[i] ? state_key(slot, i, fwd) : 0;
                    Node& nv = sk ? r->snodes[sk] : r->nodes[v];   // a new node starts at best = inf
                    if (c < nv.best) {
                        nv.best = c;
                        Prev p;
                        p.px = it.x;
                        p.py = it.y;
                        p.pskey = it.skey;
                        p.slot = slot;
                        p.edge = i;
                        p.fwd = fwd;
                        nv.prev = p;
                        nv.has_prev = 1;
                        push(r, c, vx, vy, gx, gy, sk);
                    }
                }
            }
        }
    }
    if (!r->has_end) return 1;
    // rebuild: from the end back to the start marker (leg) or to src (mp0 path)
    r->path.clear();
    int64_t kx = r->end_x, ky = r->end_y;
    uint64_t sk = r->end_skey;
    std::vector<int64_t> rev;
    while (true) {
        if (!leg && !sk && kx == r->src_x && ky == r->src_y) break;
        const Node* n = sk ? r->snodes.find(sk) : r->nodes.find(pack(kx, ky));
        if (!n || !n->has_prev) return 1;
        const Prev& p = n->prev;
        const Tile& t = r->tiles[p.slot];
        rev.insert(rev.end(), {static_cast<int64_t>(p.fwd), static_cast<int64_t>(p.edge), t.tile_id,
                               static_cast<int64_t>(t.layer)});
        if (p.start) break;
        kx = p.px;
        ky = p.py;
        sk = p.pskey;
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
    r->cell_store.clear();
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
    t.ban_from.assign(static_cast<size_t>(m), 0);
    for (uint64_t b : t.bans)
        if ((b >> 32) < static_cast<uint64_t>(m)) t.ban_from[static_cast<size_t>(b >> 32)] = 1;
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
    r->nodes.clear();
    r->snodes.clear();
    r->end_skey = 0;
    r->counter = 0;
    r->expanded = 0;
    r->best_total = kInf;
    r->has_end = false;
    r->path.clear();
    if (variant == 1) {   // mp0 path: starts at src with cost 0, counter 0
        r->nodes[pack(src_x, src_y)].best = 0.0;
        r->heap.push({0.0, 0, 0.0, static_cast<int32_t>(src_x), static_cast<int32_t>(src_y), 0});
    }
}

// Leg: a start entry (an end of the start segment, reached at `cost`).
void rc_router_add_start(rc_router* r, int64_t x, int64_t y, double c, int32_t layer, int64_t tile_id,
                         int32_t edge, int32_t fwd) {
    auto s = r->slot_of.find(tile_key(layer, tile_id));
    const int32_t slot = s != r->slot_of.end() ? s->second : -1;
    // the start edge's own bans apply at its end: its own state if it has any
    const bool ban = slot >= 0 && edge >= 0 && edge < r->tiles[static_cast<size_t>(slot)].m &&
                     r->tiles[static_cast<size_t>(slot)].ban_from[static_cast<size_t>(edge)];
    const uint64_t sk = ban ? state_key(slot, edge, fwd != 0) : 0;
    Node& n = sk ? r->snodes[sk] : r->nodes[pack(x, y)];
    if (c < n.best) {
        n.best = c;
        Prev p;
        p.slot = slot;
        p.edge = edge;
        p.fwd = static_cast<uint8_t>(fwd);
        p.start = 1;
        n.prev = p;
        n.has_prev = 1;
        push(r, c, x, y, r->dst_x, r->dst_y, sk);
    }
}

// Leg: reaching junction (x, y) ends at the destination for `cost` more.
void rc_router_add_goal(rc_router* r, int64_t x, int64_t y, double c, int32_t fwd) {
    r->goal_extra[pack(x, y)] = {c, static_cast<uint8_t>(fwd)};
}

int32_t rc_router_run(rc_router* r) { return r->status = run(r); }

int64_t rc_router_path(const rc_router* r, int64_t* out, int64_t cap, int64_t* end_xy, int64_t* expanded) {
    int64_t n = static_cast<int64_t>(r->path.size());
    for (int64_t k = 0; k < n && k < cap; ++k) out[k] = r->path[k];
    end_xy[0] = r->end_x;
    end_xy[1] = r->end_y;
    *expanded = r->expanded;
    return n;
}

}  // extern "C"
