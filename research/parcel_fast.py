"""
parcel_fast.py -- Numba-compiled fast path for turning one decompressed
parcel into road-segment polylines.

Produces exactly what `parcel_reader.parse_parcel()` +
`parcel_reader.build_polylines()` produce for the fields the map viewer
uses (per-segment points, seginfo index, left/right node), plus the
segment -> road_id map from the address lists, but without building the
intermediate per-segment / per-node / per-point Python objects.

`parcel_reader` stays the reference implementation. `decode_polylines()`
returns None whenever the fast kernel sees anything the reference decoder
would reject (or anything it is not sure about), so the caller falls back
to the reference path and gets the same result or the same exception.
It also returns None when Numba is not installed.
"""
from __future__ import annotations

import numpy as np

import parcel_reader as _pr

try:
    from numba import njit
    HAVE_NUMBA = True
except ImportError:  # optional dependency: callers use parcel_reader instead
    HAVE_NUMBA = False

    def njit(*args, **kwargs):
        if args and callable(args[0]):
            return args[0]
        return lambda f: f


@njit(cache=True)
def _u16(b, p):
    return np.int64(b[p]) | (np.int64(b[p + 1]) << 8)


@njit(cache=True)
def _i16(b, p):
    v = _u16(b, p)
    return v - 65536 if v >= 32768 else v


@njit(cache=True)
def _i32(b, p):
    v = _u16(b, p) | (_u16(b, p + 2) << 16)
    return v - 4294967296 if v >= 2147483648 else v


@njit(cache=True)
def _positions(b, off, size, count, out_lon, out_lat):
    """Mirror of parcel_reader.decode_positions(); returns False on any
    condition where the reference would raise."""
    blen = b.shape[0]
    end = off + size
    pos = off
    n_out = 0
    while pos + 10 <= end and n_out < count:
        if pos < 0 or pos + 10 > blen:
            return False
        n = _u16(b, pos)
        if pos + 10 + 4 * n > end or pos + 10 + 4 * n > blen:
            return False
        lon = _i32(b, pos + 2)
        lat = _i32(b, pos + 6)
        pos += 10
        if n_out + 1 + n > count:
            return False  # reference would end with len(points) != count
        out_lon[n_out] = lon
        out_lat[n_out] = lat
        n_out += 1
        for _ in range(n):
            lon += _i16(b, pos)
            lat += _i16(b, pos + 2)
            pos += 4
            out_lon[n_out] = lon
            out_lat[n_out] = lat
            n_out += 1
    return n_out == count


@njit(cache=True)
def _kernel(b, pos_off, pos_size, pos_cnt, exc_off, exc_size, exc_cnt,
            seg_off, seg_size, seg_cnt, nodes_off, nodes_size,
            shp_off, shp_cnt):
    """Returns (ok, seginfo, left, right, starts, pt_lon, pt_lat, marker,
    ban_from, ban_to, ban_side, ns_start, ns_count, slot_seg, slot_side).

    `starts` has seg_cnt + 1 entries; segment i's polyline is
    pt_lon/pt_lat[starts[i]:starts[i+1]] in 1/100000 degree.

    ban_* are the simple turn bans of parcel_reader.banned_turns(): from
    segment ban_from[k] into ban_to[k] at its ban_side[k] end (0 left,
    1 right), same order. ns_start/ns_count index node id -> its slots in
    slot_seg/slot_side (side 0 left, 1 right; ns_start -1 = no record)."""
    blen = b.shape[0]
    empty_i = np.zeros(0, np.int64)
    fail = (False, empty_i, empty_i, empty_i, empty_i, empty_i, empty_i, empty_i,
            empty_i, empty_i, empty_i, empty_i, empty_i, empty_i, empty_i)
    if pos_cnt < 0 or exc_cnt < 0 or seg_cnt < 0 or shp_cnt < 0:
        return fail

    # -- positions / exc_positions ------------------------------------
    p_lon = np.empty(pos_cnt, np.int64)
    p_lat = np.empty(pos_cnt, np.int64)
    if not _positions(b, pos_off, pos_size, pos_cnt, p_lon, p_lat):
        return fail
    e_lon = np.empty(exc_cnt, np.int64)
    e_lat = np.empty(exc_cnt, np.int64)
    if not _positions(b, exc_off, exc_size, exc_cnt, e_lon, e_lat):
        return fail

    # -- segments (parcel_reader.decode_segments) ---------------------
    seginfo = np.empty(seg_cnt, np.int64)
    marker = np.empty(seg_cnt, np.int64)
    left = np.empty(seg_cnt, np.int64)
    right = np.empty(seg_cnt, np.int64)
    restr_l = np.zeros(seg_cnt, np.int64)
    restr_r = np.zeros(seg_cnt, np.int64)
    end = seg_off + seg_size
    pos = seg_off
    if pos < 0:
        return fail
    for s in range(seg_cnt):
        if pos >= end or pos >= blen:
            return fail
        b0 = np.int64(b[pos])
        pos += 1
        ext = (b0 >> 3) & 3
        idx = b0 >> 5
        for k in range(ext):
            if pos >= blen:
                return fail
            idx |= np.int64(b[pos]) << (3 + 8 * k)
            pos += 1
        if b0 & 4:
            if pos + 2 > end or pos + 2 > blen:
                return fail
            restr_l[s] = b[pos]
            restr_r[s] = b[pos + 1]
            pos += 2
        lft = 0
        rgt = 0
        if b0 & 1:
            if pos + 2 > blen:
                return fail
            lft = _u16(b, pos)
            pos += 2
        if b0 & 2:
            if pos + 2 > blen:
                return fail
            rgt = _u16(b, pos)
            pos += 2
        if pos + 4 > end or pos + 4 > blen:
            return fail
        pos += 3  # u24 length: not needed by the viewer
        if b[pos] != 0:
            return fail  # non-zero tail
        pos += 1
        seginfo[s] = idx
        marker[s] = b0 & 3
        left[s] = lft
        right[s] = rgt
    if pos > end:
        return fail
    if pos < end and shp_cnt:
        return fail  # unexpected trailing bytes on a shapes-bearing layer

    # -- nodes (parcel_reader.assign_nodes) ---------------------------
    end = nodes_off + nodes_size
    pos = nodes_off
    if pos < 0 or nodes_size < 0:
        return fail
    # A node record takes >= 10 bytes and advances the id by <= 1 per 10.
    max_nodes = nodes_size // 10 + 2
    ns_start = np.full(max_nodes, -1, np.int64)
    ns_count = np.zeros(max_nodes, np.int64)
    slot_seg = np.empty(nodes_size // 2 + 1, np.int64)
    slot_side = np.empty(nodes_size // 2 + 1, np.int64)
    n_slots = 0
    node_id = 0
    while pos < end:
        if pos >= blen:
            return fail
        info0 = np.int64(b[pos])
        count = info0 & 0x0F
        if count > 4:
            if pos + 20 > end or pos + 20 > blen:
                return fail
            hands = np.int64(b[pos + 1])
            base = pos + 4
            nslots = min(count, 8)  # reference: slots[:count] of 8
            step = 20
            delta = 2
        else:
            if pos + 10 > end or pos + 10 > blen:
                return fail
            hands = info0 >> 4
            base = pos + 2
            nslots = count
            step = 10
            delta = 1
        if node_id >= max_nodes:
            return fail
        ns_start[node_id] = n_slots
        ns_count[node_id] = nslots
        for i in range(nslots):
            sidx = _u16(b, base + 2 * i) & 0x0FFF
            if sidx >= seg_cnt:
                return fail
            side = (hands >> i) & 1
            if side:
                right[sidx] = node_id
            else:
                left[sidx] = node_id
            slot_seg[n_slots] = sidx
            slot_side[n_slots] = side
            n_slots += 1
        node_id += delta
        pos += step
    if pos != end:
        return fail

    # -- simple turn bans (parcel_reader.banned_turns, 'simple' part) --
    n_ban = 0
    for s in range(seg_cnt):
        for side in range(2):
            mask = restr_l[s] if side == 0 else restr_r[s]
            if mask and not (marker[s] >> side) & 1:
                node = left[s] if side == 0 else right[s]
                if node < max_nodes and ns_start[node] >= 0:
                    for j in range(ns_count[node]):
                        if (mask >> j) & 1:
                            n_ban += 1
    ban_from = np.empty(n_ban, np.int64)
    ban_to = np.empty(n_ban, np.int64)
    ban_side = np.empty(n_ban, np.int64)
    k = 0
    for s in range(seg_cnt):
        for side in range(2):
            mask = restr_l[s] if side == 0 else restr_r[s]
            if mask and not (marker[s] >> side) & 1:
                node = left[s] if side == 0 else right[s]
                if node < max_nodes and ns_start[node] >= 0:
                    for j in range(ns_count[node]):
                        if (mask >> j) & 1:
                            ban_from[k] = slot_seg[ns_start[node] + j]
                            ban_to[k] = s
                            ban_side[k] = side
                            k += 1

    # -- shapes (parcel_reader.decode_shapes): validate every bound ---
    sh_a = np.zeros(shp_cnt, np.int64)
    sh_b = np.zeros(shp_cnt, np.int64)
    if shp_cnt:
        if shp_off < 0 or shp_off + 2 * (shp_cnt + 1) > blen:
            return fail
        if _u16(b, shp_off) != 2 * (shp_cnt + 1):
            return fail
        for i in range(shp_cnt):
            a = _u16(b, shp_off + 2 * i) & 0xFFFE
            z = _u16(b, shp_off + 2 * i + 2) & 0xFFFE
            if z < a or (z - a) % 4:
                return fail
            if shp_off + z > blen:
                return fail
            sh_a[i] = a
            sh_b[i] = z

    # -- polylines (parcel_reader.build_polylines) --------------------
    starts = np.empty(seg_cnt + 1, np.int64)
    total = 0
    for s in range(seg_cnt):
        starts[s] = total
        total += 2
        if s < shp_cnt:
            total += (sh_b[s] - sh_a[s]) // 4
    starts[seg_cnt] = total
    pt_lon = np.empty(total, np.int64)
    pt_lat = np.empty(total, np.int64)
    for s in range(seg_cnt):
        q = starts[s]
        li = left[s]
        if marker[s] & 1:
            if li >= exc_cnt:
                return fail
            lon = e_lon[li]
            lat = e_lat[li]
        else:
            if li >= pos_cnt:
                return fail
            lon = p_lon[li]
            lat = p_lat[li]
        pt_lon[q] = lon
        pt_lat[q] = lat
        q += 1
        if s < shp_cnt:
            p = shp_off + sh_a[s]
            stop = shp_off + sh_b[s]
            while p < stop:
                lon += _i16(b, p)
                lat += _i16(b, p + 2)
                pt_lon[q] = lon
                pt_lat[q] = lat
                q += 1
                p += 4
        ri = right[s]
        if marker[s] & 2:
            if ri >= exc_cnt:
                return fail
            pt_lon[q] = e_lon[ri]
            pt_lat[q] = e_lat[ri]
        else:
            if ri >= pos_cnt:
                return fail
            pt_lon[q] = p_lon[ri]
            pt_lat[q] = p_lat[ri]
    return (True, seginfo, left, right, starts, pt_lon, pt_lat, marker,
            ban_from, ban_to, ban_side, ns_start, ns_count, slot_seg[:n_slots], slot_side[:n_slots])


def _turn_bans(blob, ker):
    """(from, to, node_side_point, kind, path) arrays for every banned
    manoeuvre, in parcel_reader.banned_turns() order: the kernel's simple
    bans, then the decode_turn_res() records followed through the node slot
    lists. Returned as a dict of int64 arrays plus `paths` (list of segment
    paths for the 'multi' entries); see decode_arrays()."""
    (_, _, left, right, _, _, _, marker,
     ban_from, ban_to, ban_side, ns_start, ns_count, slot_seg, slot_side) = ker
    seg_cnt = len(left)
    if not _pr.section_count(blob, "turn_res_list"):
        return {"from": ban_from, "to": ban_to, "side": ban_side,
                "multi": np.zeros(len(ban_from), np.int64), "paths": [], "marker": marker}
    mult_from, mult_to, mult_side, paths = [], [], [], []
    try:
        recs = _pr.decode_turn_res(blob)
    except (ValueError, IndexError):
        recs = []
    for rec in recs:
        s = rec["seg"]
        if s >= seg_cnt:
            continue
        hand = rec["hand"]
        if (int(marker[s]) >> hand) & 1:
            continue
        node = int(right[s] if hand else left[s])
        path = [s]
        ok = True
        for a in rec["arms"]:
            if node >= len(ns_start) or ns_start[node] < 0 or a >= ns_count[node]:
                ok = False
                break
            q = int(ns_start[node]) + a
            nxt, nside = int(slot_seg[q]), int(slot_side[q])
            path.append(nxt)
            far = 1 - nside
            if (int(marker[nxt]) >> far) & 1:
                break  # leaves the parcel
            node = int(right[nxt] if far else left[nxt])
        if ok:
            mult_from.append(s)
            mult_to.append(path[1])
            mult_side.append(hand)
            paths.append(path)
    n_simple = len(ban_from)
    return {
        "from": np.concatenate([ban_from, np.array(mult_from, np.int64)]),
        "to": np.concatenate([ban_to, np.array(mult_to, np.int64)]),
        # simple: the 'to' segment's end; multi: the 'from' segment's end
        "side": np.concatenate([ban_side, np.array(mult_side, np.int64)]),
        "multi": np.concatenate([np.zeros(n_simple, np.int64), np.ones(len(paths), np.int64)]),
        "paths": paths,
        "marker": marker,   # per segment: bit0/bit1 = left/right end in another parcel
    }


# Packed little-endian address records: only (seg, road_id) are needed.
_ADDR_DTYPES = {
    _pr.TAB_ABS_ADDR: np.dtype([("seg", "<u2"), ("ni", "u1"), ("rid", "<u4")]),
    _pr.TAB_SHORT_ADDR: np.dtype([("seg", "<u2"), ("ni", "u1"), ("rid", "<u4"),
                                  ("rest", "V4")]),
    _pr.TAB_LONG_ADDR: np.dtype([("seg", "<u2"), ("ni", "u1"), ("rid", "<u4"),
                                 ("rest", "V6")]),
}


def _seg_to_road_id(blob, table):
    """Same dict parcel_reader's decode_{abs,short,long}_addr records give
    when folded in abs, short, long order (later entries win)."""
    segs = []
    rids = []
    for tab, dt in _ADDR_DTYPES.items():
        off, count = table[tab]
        if not count:
            continue
        # The reference stops at the first record that would overrun the blob.
        n = min(count, max(0, (len(blob) - off) // dt.itemsize))
        if n <= 0:
            continue
        rec = np.frombuffer(blob, dtype=dt, count=n, offset=off)
        segs.append(rec["seg"])
        rids.append(rec["rid"])
    if not segs:
        return {}
    return dict(zip(np.concatenate(segs).tolist(), np.concatenate(rids).tolist()))


def decode_arrays(blob):
    """Fast equivalent of parse_parcel() + build_polylines(), as arrays.
    Returns None if Numba is unavailable or the parcel needs the reference
    decoder; otherwise a tuple
    (seginfo, left, right, starts, lon_deg, lat_deg, seg_to_road_id, bans):
    int64 per-segment arrays, `starts` (n_seg + 1) offsets into the
    float64 point arrays, the {seg: road_id} dict, and the banned turns
    (_turn_bans(); same set and order as parcel_reader.banned_turns())."""
    if not HAVE_NUMBA:
        return None
    hdr = _pr.read_header(blob)  # raises exactly like the reference path
    t = hdr["table"]
    pos_off, pos_cnt = hdr["positions"]
    exc_off, exc_cnt = hdr["exc_positions"]
    seg_off, seg_cnt = hdr["segments"]
    nodes_off, _ = hdr["nodes"]
    shp_off, shp_cnt = hdr["shapes"]
    b = np.frombuffer(blob, dtype=np.uint8)
    pos_size, exc_size, seg_size, nodes_size = _pr.section_sizes(
        blob, t, (_pr.TAB_POSITIONS, _pr.TAB_EXC_POSITIONS, _pr.TAB_SEGMENTS, _pr.TAB_NODES))
    ker = _kernel(
        b,
        pos_off, pos_size, pos_cnt,
        exc_off, exc_size, exc_cnt,
        seg_off, seg_size, seg_cnt,
        nodes_off, nodes_size,
        shp_off, shp_cnt)
    ok, seginfo, left, right, starts, pt_lon, pt_lat = ker[:7]
    if not ok:
        return None
    return (seginfo, left, right, starts[:seg_cnt + 1], pt_lon / 1e5, pt_lat / 1e5,
            _seg_to_road_id(blob, t), _turn_bans(blob, ker))


def decode_polylines(blob):
    """Fast equivalent of parse_parcel() + build_polylines() for the map
    viewer. Returns None if Numba is unavailable or the parcel needs the
    reference decoder; otherwise a tuple
    (points_deg_per_segment, seginfo, left, right, seg_to_road_id) where
    the per-segment fields are plain Python lists."""
    if not HAVE_NUMBA:
        return None
    hdr = _pr.read_header(blob)  # raises exactly like the reference path
    t = hdr["table"]
    pos_off, pos_cnt = hdr["positions"]
    exc_off, exc_cnt = hdr["exc_positions"]
    seg_off, seg_cnt = hdr["segments"]
    nodes_off, _ = hdr["nodes"]
    shp_off, shp_cnt = hdr["shapes"]
    b = np.frombuffer(blob, dtype=np.uint8)
    ok, seginfo, left, right, starts, pt_lon, pt_lat = _kernel(
        b,
        pos_off, _pr._section_size(blob, t, _pr.TAB_POSITIONS), pos_cnt,
        exc_off, _pr._section_size(blob, t, _pr.TAB_EXC_POSITIONS), exc_cnt,
        seg_off, _pr._section_size(blob, t, _pr.TAB_SEGMENTS), seg_cnt,
        nodes_off, _pr._section_size(blob, t, _pr.TAB_NODES),
        shp_off, shp_cnt)[:7]
    if not ok:
        return None
    lons = (pt_lon / 1e5).tolist()
    lats = (pt_lat / 1e5).tolist()
    st = starts.tolist()
    points = [list(zip(lons[st[i]:st[i + 1]], lats[st[i]:st[i + 1]]))
              for i in range(seg_cnt)]
    return (points, seginfo.tolist(), left.tolist(), right.tolist(),
            _seg_to_road_id(blob, t))
