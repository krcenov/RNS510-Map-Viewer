"""Route calculation and guidance for the map viewer: an A* search over the
road segments of the map tiles (MapData.decode_tile()), turn-by-turn
manoeuvres along the result, and the car's progress along it.

The search is layered. Segment ends are junction coordinates in 1/100000
degree, and a junction of a generalized layer (mg1-mg4) lies exactly on the
mp0 junction at the same coordinate, so one graph keyed by coordinate spans
all five layers. Near the start and the destination the detailed layers are
searched, further away only the coarser ones (LAYER_RADIUS_KM).

Details: wiki Map Viewer Tool."""

import collections
import heapq
import math
import threading

import numpy as np

LAYERS = ("mp0", "mg1", "mg2", "mg3", "mg4")
# How far (km) from the start or the destination each layer's roads are
# searched.
LAYER_RADIUS_KM = {"mp0": 2.5, "mg1": 10.0, "mg2": 30.0, "mg3": 90.0, "mg4": float("inf")}
# Travel speed by eeu.si road class (km/h) where a segment has no stored
# speed limit. The viewer's own figures: the disc stores no speed table.
CLASS_SPEED_KMH = {0: 120, 1: 100, 2: 70, 3: 40, 4: 40, 5: 60, 6: 50, 7: 30, 8: 20, 9: 15, 10: 0, 11: 30}
MAX_SPEED_KMH = 130.0
MOTORWAY_CLASSES = (0, 1)
FERRY_CLASSES = (9, 11)
WALKWAY_CLASS = 10
RAMP_CLASS = 5
SNAP_MAX_M = 400.0
MERGE_M = 40.0              # turns closer than this are merged into one manoeuvre
LANE_LOOKBACK_M = 200.0
# A blocked stretch (congestion ahead) costs this many times its normal cost:
# avoided whenever a detour exists, driven when it is the only way.
BLOCK_PENALTY = 25.0     # how far back along the approach lanes are looked for          # farthest a start / destination may be from a road
CELL = 1000                 # tile lookup cache cell, 1/100000 degree (0.01 deg)


def key_of(lon, lat):
    """Junction key: the coordinate in map units (1/100000 degree)."""
    return int(round(lon * 1e5)), int(round(lat * 1e5))


def dist_m(lon1, lat1, lon2, lat2):
    k = math.cos(math.radians((lat1 + lat2) / 2.0))
    return math.hypot((lon2 - lon1) * k, lat2 - lat1) * 111320.0


def key_dist_m(a, b):
    return dist_m(a[0] * 1e-5, a[1] * 1e-5, b[0] * 1e-5, b[1] * 1e-5)


def bearing(lon1, lat1, lon2, lat2):
    """Degrees clockwise from north."""
    k = math.cos(math.radians((lat1 + lat2) / 2.0))
    return math.degrees(math.atan2((lon2 - lon1) * k, lat2 - lat1)) % 360.0


def polyline_length_m(pts):
    return sum(dist_m(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:]))


def cut_polyline(pts, d0, d1):
    """The part of polyline `pts` between d0 and d1 metres from its start."""
    out, acc = [], 0.0
    for a, b in zip(pts, pts[1:]):
        L = dist_m(a[0], a[1], b[0], b[1])
        lo, hi = acc, acc + L
        if hi >= d0 and lo <= d1 and L > 0:
            f0 = max(0.0, (d0 - lo) / L)
            f1 = min(1.0, (d1 - lo) / L)
            p0 = (a[0] + (b[0] - a[0]) * f0, a[1] + (b[1] - a[1]) * f0)
            p1 = (a[0] + (b[0] - a[0]) * f1, a[1] + (b[1] - a[1]) * f1)
            if not out:
                out.append(p0)
            out.append(p1)
        acc = hi
    if not out and pts:
        out = [pts[0], pts[0]]
    return out


class TileGraph:
    """The segments of one tile as graph edges: end keys, length, allowed
    directions, speed, class, toll and the tile's simple turn bans."""

    def __init__(self, ts, si):
        self.layer, self.tile_id, self.ts = ts.layer, ts.tile_id, ts
        st, xy = ts.starts, ts.xy
        m = len(st) - 1
        self.m = m
        a_lon, a_lat = xy[st[:-1], 0], xy[st[:-1], 1]
        b_lon, b_lat = xy[st[1:] - 1, 0], xy[st[1:] - 1, 1]
        self.a = list(zip(np.rint(a_lon * 1e5).astype(np.int64).tolist(),
                          np.rint(a_lat * 1e5).astype(np.int64).tolist()))
        self.b = list(zip(np.rint(b_lon * 1e5).astype(np.int64).tolist(),
                          np.rint(b_lat * 1e5).astype(np.int64).tolist()))
        # segment lengths (equirectangular, per point pair)
        k = np.cos(np.radians(xy[:, 1]))
        d = np.hypot(np.diff(xy[:, 0]) * k[:-1], np.diff(xy[:, 1])) * 111320.0
        cum = np.concatenate(([0.0], np.cumsum(d)))
        self.length = (cum[st[1:] - 1] - cum[st[:-1]]).tolist()
        sic = ts.seginfo
        n_si = len(si["l2r"])
        ok = (sic >= 0) & (sic < n_si)
        idx = np.where(ok, sic, 0)
        self.l2r = (si["l2r"][idx] & ok).tolist()
        self.r2l = (si["r2l"][idx] & ok).tolist()
        self.klass = np.where(ok, si["klass"][idx], 7).tolist()
        self.toll = (si["toll"][idx] & ok).tolist()
        lim = np.asarray(ts.speed, dtype=np.int64)
        lr = np.where(np.asarray(ts.speed_lr) > 0, ts.speed_lr, lim)
        rl = np.where(np.asarray(ts.speed_rl) > 0, ts.speed_rl, lim)
        self.speed_lr = lr.tolist() if len(lr) == m else [0] * m
        self.speed_rl = rl.tolist() if len(rl) == m else [0] * m
        adj = collections.defaultdict(list)
        for i in range(m):
            adj[self.a[i]].append(i)
            adj[self.b[i]].append(i)
        self.adj = adj
        bans = set()
        multi = getattr(ts, "ban_multi", ())
        for j, (f, t) in enumerate(zip(np.asarray(ts.ban_from).tolist(), np.asarray(ts.ban_to).tolist())):
            if len(multi) > j and multi[j]:
                continue
            bans.add((f, t))
        self.bans = bans

    def points(self, i, forward=True):
        st = self.ts.starts
        p = self.ts.xy[st[i]:st[i + 1]]
        pts = [(float(x), float(y)) for x, y in p]
        return pts if forward else pts[::-1]

    def name(self, i):
        try:
            n = self.ts.names[i]
        except (IndexError, TypeError):
            n = None
        if not n or n.startswith("["):      # "[road id]": no name resolved
            return ""
        return n


class Router:
    """Routes over a MapData's road tiles. Thread-safe for one search at a
    time (the viewer runs searches on a worker thread)."""

    def __init__(self, data, max_tiles=1500):
        self.data = data
        self._tiles = collections.OrderedDict()
        self._max = max_tiles
        self._cells = {}
        self.lock = threading.Lock()
        # Blocked stretches (congestion ahead): junction keys; a segment with
        # both ends in the set is not used (crossing the stretch still is).
        self.blocked_keys = set()
        self.blocked_pts = None      # their points (lon, lat array), for the generalized layers
        self._blocked_cache = {}
        # Avoided areas: (x0, y0, x1, y1) in key units; a segment with an end
        # inside one costs BLOCK_PENALTY times as much.
        self.avoid_rects = []
        recs = data.si_records
        l2r, r2l = data.si_drivable_arrays()
        toll = np.fromiter((bool(r.toll_road or r.toll_vignette) for r in recs), dtype=bool, count=len(recs))
        self.si = {"l2r": l2r, "r2l": r2l, "klass": data.si_class_array(), "toll": toll}

    def set_blocks(self, keys, points):
        """Blocked stretches: junction keys and their points."""
        self.blocked_keys = set(keys)
        self.blocked_pts = np.asarray(points, dtype=float) if len(points) else None
        self._blocked_cache = {}

    def set_avoid_areas(self, areas):
        """Avoided areas: [(lon0, lat0, lon1, lat1)] in degrees."""
        self.avoid_rects = [(min(a[0], a[2]) * 1e5, min(a[1], a[3]) * 1e5, max(a[0], a[2]) * 1e5,
                             max(a[1], a[3]) * 1e5) for a in areas]

    def _in_avoided(self, k):
        return any(x0 <= k[0] <= x1 and y0 <= k[1] <= y1 for x0, y0, x1, y1 in self.avoid_rects)

    def _runs_along_block(self, tg, i):
        """A generalized-layer segment running along a blocked stretch (two
        or more of its points within 25 m of it; a road crossing it touches
        it at one point)."""
        bp = self.blocked_pts
        if bp is None or tg.layer == "mp0":
            return False
        key = (tg.layer, tg.tile_id, i)
        hit = self._blocked_cache.get(key)
        if hit is None:
            st = tg.ts.starts
            pts = tg.ts.xy[st[i]:st[i + 1]]
            lo, hi = pts.min(axis=0) - 0.0005, pts.max(axis=0) + 0.0005
            near = bp[(bp[:, 0] >= lo[0]) & (bp[:, 0] <= hi[0]) & (bp[:, 1] >= lo[1]) & (bp[:, 1] <= hi[1])]
            hit = False
            if len(near):
                k = math.cos(math.radians(float(pts[0, 1])))
                d = np.hypot((pts[:, None, 0] - near[None, :, 0]) * k, pts[:, None, 1] - near[None, :, 1]) * 111320.0
                hit = int((d.min(axis=1) < 25.0).sum()) >= 2
            self._blocked_cache[key] = hit
        return hit

    # tiles -------------------------------------------------------------------
    def tile(self, layer, tid):
        k = (layer, tid)
        tg = self._tiles.get(k)
        if tg is not None:
            self._tiles.move_to_end(k)
            return tg
        tg = TileGraph(self.data.decode_tile(layer, tid), self.si)
        self._tiles[k] = tg
        if len(self._tiles) > self._max:
            self._tiles.popitem(last=False)
        return tg

    def tiles_at(self, layer, key):
        cell = (layer, key[0] // CELL, key[1] // CELL)
        ids = self._cells.get(cell)
        if ids is None:
            x0, y0 = cell[1] * CELL * 1e-5, cell[2] * CELL * 1e-5
            pad = 0.0005
            ids = sorted(self.data.tile_ids_in_bbox(layer, x0 - pad, x0 + CELL * 1e-5 + pad,
                                                    y0 - pad, y0 + CELL * 1e-5 + pad))
            self._cells[cell] = ids
        return ids

    def edges_at(self, layer, key):
        for tid in self.tiles_at(layer, key):
            tg = self.tile(layer, tid)
            for i in tg.adj.get(key, ()):
                yield tg, i

    def degree(self, key, layer="mp0"):
        """Distinct roads meeting at junction `key` (other ends)."""
        others = set()
        for tg, i in self.edges_at(layer, key):
            others.add(tg.b[i] if tg.a[i] == key else tg.a[i])
        return len(others)

    # snapping ----------------------------------------------------------------
    def nearest(self, lon, lat, opts=None, layer="mp0", max_m=SNAP_MAX_M):
        """The road nearest (lon, lat): (tile graph, segment, metres along it
        to the closest point, that point, distance), or None."""
        best = None
        pad = max_m / 111320.0 * 1.5
        k = math.cos(math.radians(lat))
        for tid in self.data.tile_ids_in_bbox(layer, lon - pad / k, lon + pad / k, lat - pad, lat + pad):
            tg = self.tile(layer, tid)
            xy = tg.ts.xy
            if not len(xy):
                continue
            dx = (xy[:, 0] - lon) * k
            dy = xy[:, 1] - lat
            near = np.flatnonzero(np.hypot(dx, dy) * 111320.0 <= max_m + 200)
            if not len(near):
                continue
            segs = np.unique(np.searchsorted(tg.ts.starts, near, side="right") - 1)
            for i in segs.tolist():
                if i < 0 or i >= tg.m or not self._usable(tg, i, opts):
                    continue
                pts = tg.points(i)
                acc = 0.0
                for a, b in zip(pts, pts[1:]):
                    ax, ay = (a[0] - lon) * k, a[1] - lat
                    bx, by = (b[0] - lon) * k, b[1] - lat
                    vx, vy = bx - ax, by - ay
                    L2 = vx * vx + vy * vy
                    t = 0.0 if L2 == 0 else max(0.0, min(1.0, -(ax * vx + ay * vy) / L2))
                    px, py = ax + vx * t, ay + vy * t
                    d = math.hypot(px, py) * 111320.0
                    seg_len = dist_m(a[0], a[1], b[0], b[1])
                    if best is None or d < best[4]:
                        best = (tg, i, acc + seg_len * t,
                                (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), d)
                    acc += seg_len
        if best is None or best[4] > max_m:
            return None
        return best

    # costs -------------------------------------------------------------------
    @staticmethod
    def _usable(tg, i, opts):
        c = tg.klass[i]
        if c == WALKWAY_CLASS or not (tg.l2r[i] or tg.r2l[i]):
            return False
        if opts:
            if opts.get("avoid_motorways") and c in MOTORWAY_CLASSES:
                return False
            if opts.get("avoid_ferries") and c in FERRY_CLASSES:
                return False
            if opts.get("avoid_tolls") and tg.toll[i]:
                return False
        return True

    @staticmethod
    def speed_kmh(tg, i, forward):
        s = tg.speed_lr[i] if forward else tg.speed_rl[i]
        if not s or s >= 250:
            s = CLASS_SPEED_KMH.get(tg.klass[i], 30)
        return max(5.0, float(s))

    @staticmethod
    def _cost(length, speed, mode):
        if mode == "shortest":
            return length
        t = length / (speed / 3.6)
        if mode == "economic":          # between fastest and shortest
            return 0.5 * t + 0.5 * length / (60 / 3.6)
        return t

    def _h(self, key, goal_key, mode):
        d = key_dist_m(key, goal_key)
        return d if mode == "shortest" else d / (MAX_SPEED_KMH / 3.6)

    # search ------------------------------------------------------------------
    def route(self, points, opts=None, radius_scale=1.0):
        """A route through `points` [(lon, lat), ...] (start, stopovers,
        destination): a Route, or None if some leg finds no road."""
        with self.lock:
            legs = []
            for p, q in zip(points, points[1:]):
                leg = self._leg(p, q, opts or {}, radius_scale)
                if leg is None and radius_scale == 1.0:
                    leg = self._leg(p, q, opts or {}, 4.0)
                if leg is None:
                    return None
                legs.append(leg)
            return Route(legs, self)

    def _leg(self, src, dst, opts, radius_scale):
        mode = opts.get("mode", "fastest")
        s = self.nearest(src[0], src[1], opts)
        g = self.nearest(dst[0], dst[1], opts)
        if s is None or g is None:
            return None
        stg, si, salong = s[0], s[1], s[2]
        gtg, gi, galong = g[0], g[1], g[2]
        src_key, dst_key = key_of(*s[3]), key_of(*g[3])
        L = stg.length[si]
        # Same segment, the right way along it: no search.
        if stg is gtg and si == gi:
            fwd = galong >= salong
            if (fwd and stg.l2r[si]) or (not fwd and stg.r2l[si]):
                pts = stg.points(si)
                part = cut_polyline(pts, min(salong, galong), max(salong, galong))
                if not fwd:
                    part = part[::-1]
                step = Step(stg, si, fwd, part, abs(galong - salong))
                return Leg([step], s[3], g[3])
        heap, best, prev = [], {}, {}
        counter = 0
        # start: to each end of the start segment it may be driven to
        for fwd, end_key, part_len in ((True, stg.b[si], L - salong), (False, stg.a[si], salong)):
            if (stg.l2r[si] if fwd else stg.r2l[si]):
                c = self._cost(part_len, self.speed_kmh(stg, si, fwd), mode)
                if c < best.get(end_key, float("inf")):
                    best[end_key] = c
                    prev[end_key] = ("start", stg, si, fwd)
                    counter += 1
                    heapq.heappush(heap, (c + self._h(end_key, dst_key, mode), counter, c, end_key))
        # goal: reached from either end of the destination segment
        GL = gtg.length[gi]
        goal_extra = {}
        if gtg.l2r[gi]:
            goal_extra[gtg.a[gi]] = (self._cost(galong, self.speed_kmh(gtg, gi, True), mode), True)
        if gtg.r2l[gi]:
            c = self._cost(GL - galong, self.speed_kmh(gtg, gi, False), mode)
            if gtg.b[gi] not in goal_extra or c < goal_extra[gtg.b[gi]][0]:
                goal_extra[gtg.b[gi]] = (c, False)
        best_total, best_end = float("inf"), None
        radii = {lay: r * 1000.0 * radius_scale for lay, r in LAYER_RADIUS_KM.items()}
        settled = set()
        expanded = 0
        while heap:
            f, _, gcost, u = heapq.heappop(heap)
            if f >= best_total:
                break
            if u in settled or gcost > best.get(u, float("inf")):
                continue
            settled.add(u)
            expanded += 1
            if expanded > 400000:
                break
            if u in goal_extra:
                tot = gcost + goal_extra[u][0]
                if tot < best_total:
                    best_total, best_end = tot, u
            dmin = min(key_dist_m(u, src_key), key_dist_m(u, dst_key))
            pin = prev.get(u)
            seen = set()
            for layer in LAYERS:
                if dmin > radii[layer]:
                    continue
                for tg, i in self.edges_at(layer, u):
                    if not self._usable(tg, i, opts):
                        continue
                    fwd = tg.a[i] == u
                    if not (tg.l2r[i] if fwd else tg.r2l[i]):
                        continue
                    v = tg.b[i] if fwd else tg.a[i]
                    if v == u:
                        continue
                    blocked = ((u in self.blocked_keys and v in self.blocked_keys)
                               or (self.blocked_pts is not None and self._runs_along_block(tg, i))
                               or (self.avoid_rects and (self._in_avoided(u) or self._in_avoided(v))))
                    sig = (v, round(tg.length[i]))
                    if sig in seen:
                        continue          # the same segment stored in two tiles
                    seen.add(sig)
                    if pin is not None and pin[1] is tg and (pin[2], i) in tg.bans:
                        continue          # banned turn
                    c = gcost + self._cost(tg.length[i], self.speed_kmh(tg, i, fwd), mode) * \
                        (BLOCK_PENALTY if blocked else 1.0)
                    if c < best.get(v, float("inf")):
                        best[v] = c
                        prev[v] = (u, tg, i, fwd)
                        counter += 1
                        heapq.heappush(heap, (c + self._h(v, dst_key, mode), counter, c, v))
        if best_end is None:
            return None
        # rebuild
        steps = []
        k = best_end
        while True:
            p = prev[k]
            if p[0] == "start":
                _, tg, i, fwd = p
                pts = tg.points(i)
                part = cut_polyline(pts, salong, L) if fwd else cut_polyline(pts, 0.0, salong)[::-1]
                steps.append(Step(tg, i, fwd, part, polyline_length_m(part)))
                break
            u, tg, i, fwd = p
            steps.append(Step(tg, i, fwd, tg.points(i, fwd), tg.length[i]))
            k = u
        steps.reverse()
        gfwd = goal_extra[best_end][1]
        gpts = gtg.points(gi)
        gpart = cut_polyline(gpts, 0.0, galong) if gfwd else cut_polyline(gpts, galong, GL)[::-1]
        steps.append(Step(gtg, gi, gfwd, gpart, polyline_length_m(gpart)))
        return Leg(steps, s[3], g[3])

    # detailed geometry -------------------------------------------------------
    def refine(self, route, opts=None):
        """The route with every step on a generalized layer (mg1-mg4)
        replaced by the mp0 path between the same two junctions, so the
        line follows the real roads and the manoeuvres and lanes come from
        the detailed network; a step keeps its generalized form if no mp0
        path is found."""
        opts = opts or {}
        with self.lock:
            legs = []
            changed = False
            for leg in route.legs:
                steps = []
                for st in leg.steps:
                    if st.tg.layer == "mp0" or len(st.points) < 2:
                        steps.append(st)
                        continue
                    sub = self._mp0_path(key_of(*st.points[0]), key_of(*st.points[-1]), opts,
                                         st.length * 1.6 + 400.0)
                    if sub:
                        steps.extend(sub)
                        changed = True
                    else:
                        steps.append(st)
                legs.append(Leg(steps, leg.src, leg.dst))
            return Route(legs, self) if changed else route

    def _mp0_path(self, a, b, opts, limit_m, max_expanded=40000):
        """mp0 steps from junction key `a` to `b`, searched inside the
        ellipse with foci a, b and major axis `limit_m`; None if not found."""
        if a == b:
            return []
        mode = opts.get("mode", "fastest")
        heap, best, prev = [(0.0, 0, 0.0, a)], {a: 0.0}, {}
        counter, expanded, settled = 0, 0, set()
        while heap:
            f, _, gcost, u = heapq.heappop(heap)
            if u == b:
                break
            if u in settled or gcost > best.get(u, float("inf")):
                continue
            settled.add(u)
            expanded += 1
            if expanded > max_expanded:
                return None
            pin = prev.get(u)
            seen = set()
            for tg, i in self.edges_at("mp0", u):
                if not self._usable(tg, i, opts):
                    continue
                fwd = tg.a[i] == u
                if not (tg.l2r[i] if fwd else tg.r2l[i]):
                    continue
                v = tg.b[i] if fwd else tg.a[i]
                if v == u or key_dist_m(v, a) + key_dist_m(v, b) > limit_m:
                    continue
                blocked = ((u in self.blocked_keys and v in self.blocked_keys)
                           or (self.avoid_rects and (self._in_avoided(u) or self._in_avoided(v))))
                sig = (v, round(tg.length[i]))
                if sig in seen:
                    continue
                seen.add(sig)
                if pin is not None and pin[1] is tg and (pin[2], i) in tg.bans:
                    continue
                c = gcost + self._cost(tg.length[i], self.speed_kmh(tg, i, fwd), mode) * \
                    (BLOCK_PENALTY if blocked else 1.0)
                if c < best.get(v, float("inf")):
                    best[v] = c
                    prev[v] = (u, tg, i, fwd)
                    counter += 1
                    heapq.heappush(heap, (c + self._h(v, b, mode), counter, c, v))
        if b not in prev:
            return None
        steps, k = [], b
        while k != a:
            u, tg, i, fwd = prev[k]
            steps.append(Step(tg, i, fwd, tg.points(i, fwd), tg.length[i]))
            k = u
        steps.reverse()
        return steps


class Step:
    """One driven segment (or part of one)."""
    __slots__ = ("tg", "i", "forward", "points", "length", "time", "name", "klass", "oneway", "turn")

    def __init__(self, tg, i, forward, points, length):
        self.tg, self.i, self.forward = tg, i, forward
        self.points = points
        self.length = float(length)
        self.time = self.length / (Router.speed_kmh(tg, i, forward) / 3.6)
        self.name = tg.name(i)
        self.klass = tg.klass[i]
        self.oneway = bool(tg.l2r[i]) != bool(tg.r2l[i])
        # how far the segment itself bends along its points (degrees, +right)
        t, pts = 0.0, points
        for p0, p1, p2 in zip(pts, pts[1:], pts[2:]):
            b1, b2 = bearing(p0[0], p0[1], p1[0], p1[1]), bearing(p1[0], p1[1], p2[0], p2[1])
            t += (b2 - b1 + 180.0) % 360.0 - 180.0
        self.turn = t


class Leg:
    def __init__(self, steps, src, dst):
        self.steps, self.src, self.dst = steps, src, dst
        self.length = sum(s.length for s in steps)
        self.time = sum(s.time for s in steps)


# --------------------------------------------------------------- manoeuvres

# Parcel lane arrow bits (Parcel Lanes: bit 0 straight, 1 slight right, 2
# right, 3 sharp right, 4 U-turn, 5 sharp left, 6 left, 7 slight left) as the
# firmware's lane masks (Lane.info).
LANE_BIT_TO_MASK = {0: 16, 1: 8, 2: 4, 3: 1, 4: 256, 5: 128, 6: 64, 7: 32}
LANE_NO_ARROW, LANE_RECOMMENDED = 512, 1024
# The parcel arrow bit for a manoeuvre's direction.
PICTOGRAM_LANE_BIT = {"Turn-045_r": 1, "Turn-090_r": 2, "Turn-135_r": 3, "U-Turn-Right": 4, "U-Turn-Left": 4,
                      "Turn-135_l": 5, "Turn-090_l": 6, "Turn-045_l": 7, "Exit_R": 1, "Exit_L": 7}


def lane_masks(step, next_step, pictogram):
    """The lane plate for arriving at a junction on `step` and leaving on
    `next_step`: the firmware lane masks of the lanes running that way,
    recommended (+1024) those whose lane connection leads onto the next
    road, else those whose arrow points the manoeuvre's way. [] when the
    segment has no lane arrows (mp0 only)."""
    tg = step.tg
    if tg.layer != "mp0":
        return []
    try:
        rec = tg.ts.lanes.get(step.i)
    except Exception:
        rec = None
    if not rec or not rec.get("lanes"):
        return []
    flow = 2 if step.forward else 3
    allw = rec["lanes"]
    idx = [k for k, ln in enumerate(allw) if ln["flow"] == flow]
    if not idx:
        return []
    lanes = [allw[k] for k in idx]
    if all(ln["arrows"] in (0, 0xFF, 0x3FF) for ln in lanes):
        return []
    want_bit = PICTOGRAM_LANE_BIT.get(pictogram, 0)
    # lanes leading onto the next road (lane_conn at the arriving end)
    good = set()
    end = "right" if step.forward else "left"
    if next_step is not None and next_step.tg is tg:
        for c in rec.get("connections", []):
            if c.get("end") != end:
                continue
            if any(a.get("exit_seg") == next_step.i for a in c.get("arms", [])):
                good |= {f - 1 for f, _t in c.get("pairs", [])}
    # arrows on the manoeuvre's side count: right (1-3), left (5-7)
    side = {1: (1, 2, 3), 2: (2, 1, 3), 3: (3, 2, 1), 5: (5, 6, 7), 6: (6, 7, 5), 7: (7, 6, 5),
            0: (0,), 4: (4,)}.get(want_bit, (want_bit,))
    out = []
    for pos, (k, ln) in enumerate(zip(idx, lanes)):
        arrows = ln["arrows"] & 0xFF
        if arrows in (0, 0xFF):
            mask = LANE_NO_ARROW
            match = None
        else:
            bits = [b for b in range(8) if arrows >> b & 1]
            match = next((b for b in side if b in bits), None)
            mask = LANE_BIT_TO_MASK[match if match is not None else bits[0]]
        recommended = (k in good) if good else (match is not None)
        out.append(mask | (LANE_RECOMMENDED if recommended and mask != LANE_NO_ARROW else 0))
    # Lanes are stored left to right for left->right traffic (flow 2) and
    # right to left for flow 3 (right-turn arrows sit at the end of flow-2
    # lists and the start of flow-3 lists): shown left to right.
    return out if step.forward else out[::-1]


# Roundabouts: a run of short one-way steps turning left by at least this
# much in all (right-hand traffic circulates anticlockwise).
ROUNDABOUT_TURN = -150.0
ROUNDABOUT_TURN_MIN = -100.0    # enough with three or more ring steps
ROUNDABOUT_STEP_M, ROUNDABOUT_RUN_M = 120.0, 500.0


def roundabout_pictogram(exit_angle):
    """Roundabout-RHD-<exit> for the angle between entering and leaving."""
    a = abs(exit_angle)
    side = "r" if exit_angle > 0 else "l"
    if a < 25:
        return "Roundabout-RHD-000"
    if a < 70:
        return "Roundabout-RHD-045_" + side
    if a < 120:
        return "Roundabout-RHD-090_" + side
    if a < 160:
        return "Roundabout-RHD-135_" + side
    return "Roundabout-RHD-180"


def find_roundabouts(steps):
    """[(first, last)] step index runs that drive around a roundabout."""
    def ring(st):   # a one-way, short, non-ramp step (loop ramps turn too)
        return st.oneway and st.length <= ROUNDABOUT_STEP_M and st.klass != RAMP_CLASS
    out, i, n = [], 0, len(steps)
    while i < n:
        if not ring(steps[i]):
            i += 1
            continue
        j, total, length = i, 0.0, 0.0
        best = None
        while j < n and ring(steps[j]) and length <= ROUNDABOUT_RUN_M:
            total += steps[j].turn
            if j > i:
                a, b = steps[j - 1].points, steps[j].points
                if len(a) >= 2 and len(b) >= 2:
                    b1 = bearing(a[-2][0], a[-2][1], a[-1][0], a[-1][1])
                    b2 = bearing(b[0][0], b[0][1], b[1][0], b[1][1])
                    total += (b2 - b1 + 180.0) % 360.0 - 180.0
            length += steps[j].length
            # Straight across, the ring part turns about 120-150 degrees
            # left; a left turn over a divided road is one or two links of
            # about 90 degrees.
            if total <= ROUNDABOUT_TURN or (total <= ROUNDABOUT_TURN_MIN and j - i >= 2):
                best = j
            j += 1
        if best is not None and best > i:
            out.append((i, best))
            i = best + 1
        else:
            i += 1
    return out


def turn_pictogram(angle, deg_out, klass_in, klass_out, left_hand=False):
    """Firmware pictogram name (PictogramDescriptions_*: Turn-045_r, Exit_R,
    U-Turn-Left ...) for a turn of `angle` degrees (positive = right) at a
    junction with `deg_out` roads, or None for no instruction."""
    a = abs(angle)
    side = "r" if angle > 0 else "l"
    if klass_out == RAMP_CLASS and klass_in in MOTORWAY_CLASSES:
        return "Exit_R" if angle >= 0 else "Exit_L"
    if a < 25:
        return None
    if deg_out <= 2 and a < 70:
        return None                      # the road just bends
    if a < 65:
        return "Turn-045_" + side
    if a < 120:
        return "Turn-090_" + side
    if a < 165:
        return "Turn-135_" + side
    return "U-Turn-Right" if angle > 0 else "U-Turn-Left"


class Route:
    """A calculated route: the polyline, cumulative distance and time per
    point, the manoeuvres and the leg ends (stopovers, destination)."""

    def __init__(self, legs, router):
        self.legs = legs
        pts, cum, tim, leg_end = [], [0.0], [0.0], []
        steps = []
        for leg in legs:
            for st in leg.steps:
                steps.append(st)
                v = st.length / st.time if st.time else 1.0
                for p in st.points:
                    if pts:
                        d = dist_m(pts[-1][0], pts[-1][1], p[0], p[1])
                        if d == 0:
                            continue
                        cum.append(cum[-1] + d)
                        tim.append(tim[-1] + d / v)
                    pts.append(p)
            leg_end.append(cum[-1] if pts else 0.0)
        if len(cum) > len(pts):
            cum, tim = cum[:len(pts)] or [0.0], tim[:len(pts)] or [0.0]
        self.points, self.cum, self.tim, self.leg_end = pts, cum, tim, leg_end
        self.length = cum[-1] if cum else 0.0
        self.time = tim[-1] if tim else 0.0
        self.np_pts = np.array(pts, dtype=float) if pts else np.zeros((0, 2))
        self.maneuvers = self._maneuvers(steps, router)

    def _maneuvers(self, steps, router):
        """[{"pictogram", "at" (metres along), "name" (road after), "angle"}],
        ending with an "Arrived" at each leg end."""
        out = []
        at = 0.0
        leg_ends = iter(self.leg_end)
        next_leg_end = next(leg_ends, None)
        rings = {first: last for first, last in find_roundabouts(steps)}
        skip_to = -1
        for si, (a, b) in enumerate(zip(steps, steps[1:])):
            at += a.length
            if si < skip_to:
                continue
            if si + 1 in rings:
                # entering a roundabout: one manoeuvre, by the exit's angle
                last = rings[si + 1]
                if last + 1 < len(steps) and len(a.points) >= 2 and len(steps[last + 1].points) >= 2:
                    p0, p1 = a.points[-2], a.points[-1]
                    x = steps[last + 1].points
                    ang = (bearing(x[0][0], x[0][1], x[1][0], x[1][1]) - bearing(p0[0], p0[1], p1[0], p1[1])
                           + 180.0) % 360.0 - 180.0
                    out.append({"pictogram": roundabout_pictogram(ang), "at": at, "name": steps[last + 1].name,
                                "angle": ang, "stop": False, "lanes": [], "arms": []})
                    skip_to = last + 1
                    continue
            while next_leg_end is not None and at >= next_leg_end - 1e-6:
                out.append({"pictogram": "Arrived", "at": next_leg_end, "name": "", "angle": 0.0, "stop": True})
                next_leg_end = next(leg_ends, None)
            if len(a.points) < 2 or len(b.points) < 2:
                continue
            p0, p1 = a.points[-2], a.points[-1]
            q0, q1 = b.points[0], b.points[1]
            bi = bearing(p0[0], p0[1], p1[0], p1[1])
            bo = bearing(q0[0], q0[1], q1[0], q1[1])
            ang = (bo - bi + 180.0) % 360.0 - 180.0
            key = key_of(*p1)
            try:
                deg = router.degree(key, a.tg.layer)
            except Exception:
                deg = 3
            if (out and not out[-1]["stop"] and at - out[-1]["at"] < MERGE_M
                    and out[-1].get("raw") is not None):
                # Turns a few metres apart (divided roads, slip lanes) are
                # one manoeuvre: add the angles up.
                prevm = out.pop()
                ang = (prevm["raw"] + ang + 180.0) % 360.0 - 180.0
                deg = max(deg, prevm["deg"])
            pic = turn_pictogram(ang, deg, a.klass, b.klass)
            if pic is None:
                if abs(ang) >= 25:
                    out.append({"pictogram": None, "at": at, "name": b.name or "", "angle": ang,
                                "stop": False, "raw": ang, "deg": deg, "lanes": []})
                continue
            lanes = []
            # the lanes of the arriving road; at a short junction link,
            # those of the road before it (up to LANE_LOOKBACK_M back)
            back, k = 0.0, si
            while k >= 0 and back <= LANE_LOOKBACK_M and not lanes:
                try:
                    lanes = lane_masks(steps[k], b if k == si else None, pic)
                except Exception:
                    lanes = []
                back += steps[k].length
                k -= 1
            out.append({"pictogram": pic, "at": at, "name": b.name or "", "angle": ang, "stop": False,
                        "raw": ang, "deg": deg, "lanes": lanes, "arms": self._arms(router, a, b, bi)})
        while next_leg_end is not None:
            out.append({"pictogram": "Arrived", "at": next_leg_end, "name": "", "angle": 0.0, "stop": True})
            next_leg_end = next(leg_ends, None)
        final = self.leg_end[-1] if self.leg_end else 0.0
        for m in out:
            if m["pictogram"] == "Arrived":
                m["stopover"] = m["at"] < final - 1.0
        return [m for m in out if m["pictogram"]]

    @staticmethod
    def _arms(router, a, b, bin_):
        """Directions of the other roads at the junction between steps a and
        b, relative to the way the car arrives (degrees, +right)."""
        key = key_of(*a.points[-1])
        out = []
        try:
            edges = list(router.edges_at(a.tg.layer, key))
        except Exception:
            return out
        for tg, i in edges:
            if (tg is a.tg and i == a.i) or (tg is b.tg and i == b.i):
                continue
            pts = tg.points(i, tg.a[i] == key)
            if len(pts) < 2:
                continue
            br = bearing(pts[0][0], pts[0][1], pts[1][0], pts[1][1])
            out.append((br - bin_ + 180.0) % 360.0 - 180.0)
        return out

    def locate(self, lon, lat, hint=0.0, window_m=600.0):
        """(metres along the route, distance from it) of the point of the
        route nearest (lon, lat), searched around `hint` metres along."""
        if len(self.np_pts) < 2:
            return 0.0, float("inf")
        cum = np.asarray(self.cum)
        lo = max(0, int(np.searchsorted(cum, hint - window_m)) - 1)
        hi = min(len(cum) - 1, int(np.searchsorted(cum, hint + window_m * 3)) + 1)
        if hi - lo < 1:
            lo, hi = 0, len(cum) - 1
        k = math.cos(math.radians(lat))
        a = self.np_pts[lo:hi]
        b = self.np_pts[lo + 1:hi + 1]
        ax, ay = (a[:, 0] - lon) * k, a[:, 1] - lat
        vx, vy = (b[:, 0] - a[:, 0]) * k, b[:, 1] - a[:, 1]
        L2 = vx * vx + vy * vy
        t = np.where(L2 > 0, np.clip(-(ax * vx + ay * vy) / np.where(L2 > 0, L2, 1), 0, 1), 0)
        d = np.hypot(ax + vx * t, ay + vy * t) * 111320.0
        j = int(np.argmin(d))
        seg = cum[lo + j + 1] - cum[lo + j]
        return float(cum[lo + j] + seg * t[j]), float(d[j])

    def stretch(self, a0, a1):
        """(junction keys, points, first road name) of the route between a0
        and a1 metres along it (for blocking a congestion)."""
        keys, pts, name, acc = set(), [], "", 0.0
        for leg in self.legs:
            for st in leg.steps:
                s0, s1 = acc, acc + st.length
                acc = s1
                if s1 < a0 or s0 > a1:
                    continue
                keys.add(key_of(*st.points[0]))
                keys.add(key_of(*st.points[-1]))
                name = name or st.name
                pts.extend(st.points)
        return keys, pts, name

    def point_at(self, along):
        """(lon, lat, heading) of the point `along` metres along the route."""
        cum = self.cum
        if len(self.points) < 2:
            p = self.points[0] if self.points else (0.0, 0.0)
            return p[0], p[1], 0.0
        along = max(0.0, min(self.length, along))
        k = max(0, min(len(cum) - 2, int(np.searchsorted(cum, along, side="right")) - 1))
        a, b = self.points[k], self.points[k + 1]
        seg = cum[k + 1] - cum[k]
        f = 0.0 if seg <= 0 else (along - cum[k]) / seg
        return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, bearing(a[0], a[1], b[0], b[1]))

    def speed_at(self, along):
        """Travel speed (km/h) the route was costed with at `along` metres."""
        cum, tim = self.cum, self.tim
        if len(cum) < 2:
            return 30.0
        k = max(0, min(len(cum) - 2, int(np.searchsorted(cum, along, side="right")) - 1))
        dt = tim[k + 1] - tim[k]
        return (cum[k + 1] - cum[k]) / dt * 3.6 if dt > 0 else 30.0

    def time_at(self, along):
        return float(np.interp(along, self.cum, self.tim)) if self.cum else 0.0

    def next_maneuver(self, along):
        for m in self.maneuvers:
            if m["at"] > along + 1.0:
                return m
        return None

    def street_at(self, along):
        """Name of the road at `along` metres (the step it lies on)."""
        acc = 0.0
        for leg in self.legs:
            for st in leg.steps:
                acc += st.length
                if acc >= along:
                    return st.name
        return ""


def format_distance(m):
    """The unit's distance style: metres in steps below 1 km, then km."""
    if m < 1000:
        step = 10 if m < 300 else 50
        return "%d m" % (int(round(m / step)) * step)
    km = m / 1000.0
    return ("%.1f km" % km) if km < 10 else ("%d km" % round(km))


def format_duration(s):
    s = int(round(s / 60.0))
    return "%d:%02d h" % (s // 60, s % 60)
