"""Reader for eeu.tmc: TMC (ALERT-C) traffic location tables, each location
resolved to the eeuz.mp0 road segments it covers.

Format write-up: GitHub wiki page "eeu-tmc-TMC-Traffic-Data".

Usage:
    tmc = TmcFile(path)
    for table in tmc.tables:            # TmcTable(code, start_location, ...)
        ...
    loc = tmc.location(table_index, location_index)
    loc["p"]["chains"][0]["tile"], loc["p"]["chains"][0]["seg"]
    tmc.locations_at(tile, seg)         # reverse lookup (chain starts)
"""

import collections
import struct

import numpy as np

HEADER_SIZE = 94
DIR_RECORD_SIZE = 20
SEGMENT_CHAIN_SIZE = 7
VSEG_SEG_BITS = 12          # vseg_id = mp0 tile index << 12 | segment index

TmcTable = collections.namedtuple(
    "TmcTable", "code start_location no_of_locations offset_p offset_n")
TmcTable.__doc__ = """One location table. `code` is the ALERT-C table id:
the country code as one hex digit followed by the 2-digit location table
number (e.g. "D01" Germany, "A01" Austria)."""


def _read_all(path):
    if hasattr(path, "image_path") and hasattr(path, "offset"):
        with open(path.image_path, "rb") as f:
            f.seek(path.offset)
            return f.read(path.length)
    with open(path, "rb") as f:
        return f.read()


def read_tmc_directory(path):
    """(no_of_location_tables, max_segment_chain_len, max_location_size,
    records) with records a list of (code, start_location, no_of_locations,
    offset_p, offset_n) tuples in file order."""
    return parse_tmc_directory(_read_all(path))


def parse_tmc_directory(data):
    """read_tmc_directory() on already-read file bytes."""
    body = data[HEADER_SIZE:]
    n_tables, max_chain_len, max_loc_size = struct.unpack_from("<HHH", body, 0)
    records = []
    off = 6
    for _ in range(n_tables):
        rec = body[off:off + DIR_RECORD_SIZE]
        code = rec[0:3].decode("ascii", errors="replace")
        records.append((code,) + struct.unpack_from("<IIII", rec, 4))
        off += DIR_RECORD_SIZE
    return n_tables, max_chain_len, max_loc_size, records


def read_location_offset_arrays(data, offset_p, offset_n, no_of_locations):
    """One table's (table_p, table_n): each `no_of_locations + 1` uint32
    absolute file offsets; location i spans [t[i], t[i + 1]) per direction.
    `data` is the whole file."""
    n = no_of_locations + 1
    return (struct.unpack_from(f"<{n}I", data, offset_p),
            struct.unpack_from(f"<{n}I", data, offset_n))


def location_byte_range(table_p, table_n, index):
    """((p_start, p_end), (n_start, n_end)) of one location's records."""
    return (table_p[index], table_p[index + 1]), (table_n[index], table_n[index + 1])


def read_location_chain_bytes(data, table_p, table_n, index):
    """(p_bytes, n_bytes): one location's raw records in both directions
    (empty when that direction has no chains)."""
    (p0, p1), (n0, n1) = location_byte_range(table_p, table_n, index)
    return data[p0:p1], data[n0:n1]


def decode_segment_chain(blob, pos=0):
    """One 7-byte segment_chain: u32 start (vseg_id bits 0-30, side bit
    31), u16 no_of_segments, u8 exception (start arm bits 0-2, start valid
    bit 3, end arm bits 4-6, end valid bit 7)."""
    start, n_segments, exc = struct.unpack_from("<IHB", blob, pos)
    vseg = start & 0x7FFFFFFF
    return {
        "vseg_id": vseg,
        "tile": vseg >> VSEG_SEG_BITS,
        "seg": vseg & ((1 << VSEG_SEG_BITS) - 1),
        "side": start >> 31,
        "no_of_segments": n_segments,
        "start_exception_arm": exc & 7,
        "start_exception_valid": bool(exc & 8),
        "end_exception_arm": (exc >> 4) & 7,
        "end_exception_valid": bool(exc & 0x80),
    }


def decode_location(blob):
    """One direction's segment_chains_for_one_location record, or None if
    empty: {"total_chains", "internal_chains", "chains": [segment_chain],
    "exploration_points": [(arm0, arm1), ...]}. The exploration points
    (one byte each after the chains) are returned in stored order; how
    they divide between several chains is not decoded."""
    if not blob:
        return None
    total, internal = blob[0] & 15, blob[0] >> 4
    end = 1 + SEGMENT_CHAIN_SIZE * total
    if end > len(blob):
        raise ValueError("location record shorter than its %d chains" % total)
    chains = [decode_segment_chain(blob, 1 + SEGMENT_CHAIN_SIZE * k) for k in range(total)]
    points = [(b & 7, (b >> 3) & 7) for b in blob[end:]]
    return {"total_chains": total, "internal_chains": internal,
            "chains": chains, "exploration_points": points}


def location_decisions(loc):
    """The junction decisions of a decode_location() result, in order: each
    exploration-point byte holds two (arm0, then arm1); a trailing 0 pads an
    odd count. Consumed chain after chain."""
    return [a for pt in loc["exploration_points"] for a in pt]


class RoadGraph:
    """eeuz.mp0 node graph for walking segment chains. `load_blob(tile)`
    returns a tile's decompressed parcel; `tile_bboxes` is {tile: (lon_min,
    lon_max, lat_min, lat_max)} in degrees, or that as a tuple of arrays
    (tile ids ascending, lon_min, lon_max, lat_min, lat_max) (used to find
    the neighbouring tile when a chain crosses a tile border).

    Walking rule: leave the start segment by its right end when `side` is
    0, by its left end when 1. At a node with two arms continue on the other
    one; at a node with three or more take the next decision, which is the
    node slot (0-based) to leave by. A segment crossing a tile border is
    stored in both tiles: its border end's coordinate is a real node of
    the neighbouring tile, where the walk continues."""

    def __init__(self, load_blob, tile_bboxes, cache_size=2048):
        import parcel_reader as pr
        self._pr = pr
        self._load = load_blob
        self._cache = collections.OrderedDict()
        self._cache_size = cache_size
        if isinstance(tile_bboxes, tuple):
            # (tile ids ascending, lon_min, lon_max, lat_min, lat_max) arrays
            self._ids = np.asarray(tile_bboxes[0], np.int64)
            self._bb = np.stack([np.asarray(a, float) for a in tile_bboxes[1:]], axis=1).reshape(-1, 4)
        else:
            ids = sorted(tile_bboxes)
            self._ids = np.array(ids, np.int64)
            self._bb = np.array([tile_bboxes[i] for i in ids], float).reshape(-1, 4)

    def tiles_near(self, tile, margin=0.002):
        """Tile ids whose box overlaps tile `tile`'s box grown by `margin`
        degrees (the tile itself included)."""
        k = int(np.searchsorted(self._ids, tile))
        if k >= len(self._ids) or self._ids[k] != tile:
            return [int(tile)]
        x0, x1, y0, y1 = self._bb[k]
        bb = self._bb
        sel = ((bb[:, 0] <= x1 + margin) & (bb[:, 1] >= x0 - margin) &
               (bb[:, 2] <= y1 + margin) & (bb[:, 3] >= y0 - margin))
        return self._ids[sel].tolist()

    def _tile(self, t):
        hit = self._cache.get(t)
        if hit is not None:
            self._cache.move_to_end(t)
            return hit
        pr = self._pr
        p = pr.parse_parcel(self._load(t))
        nodes = {nd["node"]: nd["refs"] for nd in p["nodes"]}
        ends = {(s, sd): nid for nid, refs in nodes.items() for s, sd in refs}
        pos = {}
        for i, q in enumerate(p["positions"]):
            pos.setdefault(tuple(q), i)
        hit = (nodes, ends, p["segments"], p["positions"], p["exc_positions"], pos, p)
        self._cache[t] = hit
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return hit

    def _end_xy(self, t, seg, side):
        _, _, segs, positions, exc = self._tile(t)[:5]
        return tuple(self._pr.node_coord(segs[seg], side, positions, exc))

    def _cross(self, t, seg, side):
        """(tile, node, arriving slot) where a segment leaving tile `t` by
        its border end continues, or None."""
        xy = self._end_xy(t, seg, side)
        back = self._end_xy(t, seg, "left" if side == "right" else "right")
        lon, lat, tol = xy[0] * 1e-5, xy[1] * 1e-5, 0.002
        bb = self._bb
        near = self._ids[(bb[:, 0] - tol <= lon) & (lon <= bb[:, 1] + tol) &
                         (bb[:, 2] - tol <= lat) & (lat <= bb[:, 3] + tol)]
        for t2 in near.tolist():
            if t2 == t:
                continue
            nodes, _, segs, positions, exc, pos = self._tile(t2)[:6]
            nid = pos.get(xy)
            if nid is None or nid not in nodes:
                continue
            for k, (s2, sd2) in enumerate(nodes[nid]):
                other = "left" if sd2 == "right" else "right"
                if tuple(self._pr.node_coord(segs[s2], other, positions, exc)) == back:
                    return t2, nid, k
        return None

    def node_at(self, lon, lat):
        """(tile, node) of the mp0 node at exactly (lon, lat) degrees (map
        units 1/100000 degree), or None. Generalized-layer junctions sit on
        mp0 nodes at the same coordinate."""
        xy = (int(round(lon * 1e5)), int(round(lat * 1e5)))
        tol = 0.0005
        bb = self._bb
        near = self._ids[(bb[:, 0] - tol <= lon) & (lon <= bb[:, 1] + tol) &
                         (bb[:, 2] - tol <= lat) & (lat <= bb[:, 3] + tol)]
        for t in near.tolist():
            nodes, _, _, _, _, pos = self._tile(t)[:6]
            nid = pos.get(xy)
            if nid is not None and nid in nodes:
                return t, nid
        return None

    def node_position(self, tile, node):
        """(lon, lat) in degrees of mp0 node (tile, node); node id = position
        index."""
        x, y = self._tile(tile)[3][node]
        return x * 1e-5, y * 1e-5

    def segment_polyline(self, tile, seg):
        """[(lon, lat), ...] in degrees of mp0 segment (tile, seg), left end
        to right end (parcel_reader.build_polylines())."""
        p = self._tile(tile)[6]
        polys = p.get("_polylines")
        if polys is None:
            polys = {pl["seg"]: pl["points"] for pl in self._pr.build_polylines(p)}
            p["_polylines"] = polys
        return [(x * 1e-5, y * 1e-5) for x, y in polys.get(seg, ())]

    def segment(self, tile, seg):
        """The parcel_reader segment record of mp0 segment (tile, seg)."""
        return self._tile(tile)[2][seg]

    def segment_end_nodes(self, tile, seg):
        """{"left": (tile, node) or None, "right": ...}: the junction node at
        each end of mp0 segment (tile, seg). A border end resolves to its
        node in the neighbouring tile."""
        ends = self._tile(tile)[1]
        out = {}
        for side in ("left", "right"):
            nid = ends.get((seg, side))
            if nid is not None:
                out[side] = (tile, nid)
            else:
                nxt = self._cross(tile, seg, side)
                out[side] = (nxt[0], nxt[1]) if nxt else None
        return out

    def walk(self, chain, decisions, used=0):
        """(path, used, status): the chain's [(tile, seg), ...] in travel
        order, the number of decisions consumed so far, and "ok" or the
        reason the walk stopped early ("nocross", "deadend", "needpoint",
        "badchoice")."""
        t, cur = chain["tile"], chain["seg"]
        leave = "right" if chain["side"] == 0 else "left"
        path = [(t, cur)]
        while len(path) < chain["no_of_segments"]:
            nodes, ends = self._tile(t)[:2]
            nid = ends.get((cur, leave))
            if nid is None:
                nxt = self._cross(t, cur, leave)
                if nxt is None:
                    return path, used, "nocross"
                t, nid, entry = nxt
                refs = self._tile(t)[0][nid]
            else:
                refs = nodes[nid]
                entry = refs.index((cur, leave))
            if len(refs) < 2:
                return path, used, "deadend"
            if len(refs) == 2:
                ex = 1 - entry
            else:
                if used >= len(decisions):
                    return path, used, "needpoint"
                ex = decisions[used]
                used += 1
                if ex >= len(refs) or ex == entry:
                    return path, used, "badchoice"
            cur, sd = refs[ex]
            leave = "right" if sd == "left" else "left"
            path.append((t, cur))
        return path, used, "ok"

    def location_paths(self, loc):
        """[(path, status)] for every chain of a decode_location() result."""
        decisions = location_decisions(loc)
        out, used = [], 0
        for chain in loc["chains"]:
            path, used, status = self.walk(chain, decisions, used)
            out.append((path, status))
        return out


def chain_count(chain_bytes):
    """total_no_of_chains of a non-empty location record (byte 0, low nibble)."""
    return chain_bytes[0] & 0x0F


class TmcFile:
    """Whole-file access to eeu.tmc. `path` may be a filesystem path or an
    rns510_iso.IsoFileRef. Location numbers are start_location + index
    within their table."""

    def __init__(self, path):
        self.data = _read_all(path)
        _, self.max_segment_chain_len, self.max_location_size, recs = \
            parse_tmc_directory(self.data)
        self.tables = [TmcTable(*r) for r in recs]
        self._offsets = {}
        self._index = None

    def offsets(self, ti):
        if ti not in self._offsets:
            t = self.tables[ti]
            self._offsets[ti] = read_location_offset_arrays(
                self.data, t.offset_p, t.offset_n, t.no_of_locations)
        return self._offsets[ti]

    def location(self, ti, index):
        """{"table", "number", "p", "n"} with "p"/"n" decode_location()
        results (None for an empty direction)."""
        tp, tn = self.offsets(ti)
        p, n = read_location_chain_bytes(self.data, tp, tn, index)
        t = self.tables[ti]
        return {"table": t.code, "number": t.start_location + index,
                "p": decode_location(p), "n": decode_location(n)}

    def _build_index(self):
        """Sorted vseg_id -> (table, location index, direction) arrays over
        every chain's start segment."""
        raw = np.frombuffer(self.data, np.uint8)
        keys, tabs, locs, dirs = [], [], [], []
        for ti, t in enumerate(self.tables):
            for d, off in enumerate((t.offset_p, t.offset_n)):
                arr = np.frombuffer(self.data, "<u4", t.no_of_locations + 1, off).astype(np.int64)
                starts, li = arr[:-1], np.arange(len(arr) - 1)
                keep = arr[1:] > starts
                starts, li = starts[keep], li[keep]
                counts = raw[starts] & 15
                for k in range(int(counts.max()) if len(counts) else 0):
                    sel = counts > k
                    p = starts[sel] + 1 + SEGMENT_CHAIN_SIZE * k
                    v = (raw[p].astype(np.int64) | raw[p + 1].astype(np.int64) << 8 |
                         raw[p + 2].astype(np.int64) << 16 | (raw[p + 3].astype(np.int64) & 0x7F) << 24)
                    keys.append(v)
                    locs.append(li[sel])
                    tabs.append(np.full(len(v), ti, np.int16))
                    dirs.append(np.full(len(v), d, np.int8))
        keys = np.concatenate(keys)
        order = np.argsort(keys, kind="stable")
        self._index = (keys[order], np.concatenate(tabs)[order],
                       np.concatenate(locs).astype(np.int32)[order], np.concatenate(dirs)[order])

    def chains_starting_in(self, tiles):
        """[(table index, location index, "p"/"n")] of every chain starting
        in one of `tiles` (each location/direction once)."""
        if self._index is None:
            self._build_index()
        keys, tabs, locs, dirs = self._index
        out = set()
        for t in tiles:
            a, b = np.searchsorted(keys, [int(t) << VSEG_SEG_BITS, (int(t) + 1) << VSEG_SEG_BITS])
            out.update(zip(tabs[a:b].tolist(), locs[a:b].tolist(), dirs[a:b].tolist()))
        return [(ti, li, "pn"[d]) for ti, li, d in sorted(out)]

    def locations_covering(self, tile, seg, graph, search_tiles):
        """[(table code, location number, "p"/"n")] of the locations whose
        walked chains (RoadGraph `graph`) include mp0 segment (tile, seg).
        Only chains starting in `search_tiles` are walked."""
        out = []
        for ti, li, d in self.chains_starting_in(search_tiles):
            loc = self.location(ti, li)
            rec = loc[d]
            if rec is None:
                continue
            for path, _ in graph.location_paths(rec):
                if (tile, seg) in path:
                    out.append((loc["table"], loc["number"], d))
                    break
        return out

    def locations_at(self, tile, seg):
        """[(table code, location number, "p"/"n")] of the chains starting
        at mp0 segment (tile, seg). Builds the index on first use."""
        if self._index is None:
            self._build_index()
        keys, tabs, locs, dirs = self._index
        v = (int(tile) << VSEG_SEG_BITS) | int(seg)
        a, b = np.searchsorted(keys, [v, v + 1])
        out = []
        for i in range(a, b):
            t = self.tables[int(tabs[i])]
            out.append((t.code, t.start_location + int(locs[i]), "pn"[int(dirs[i])]))
        return out
