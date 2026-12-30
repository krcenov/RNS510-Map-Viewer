"""
parcel_fast.py -- fast path for turning one decompressed parcel into
road-segment polylines: the decoding is done in the native core
(native/, rc_parcel_decode), no Python objects per segment / node / point.

Produces exactly what `parcel_reader.parse_parcel()` +
`parcel_reader.build_polylines()` produce for the fields the map viewer
uses (per-segment points, seginfo index, left/right node), plus the
segment -> road_id map from the address lists. (The map's drawing
arrays come from rns510tiles_draw.cpp: map_compressed_reader.
build_tile_arrays_from_parcel().)

`parcel_reader` stays the reference implementation. `decode_polylines()`
returns None whenever the native decoder sees anything
the reference decoder would reject (or anything it is not sure about), so
the caller falls back to the reference path and gets the same result or
the same exception. (This module used Numba earlier; the native decoder
gives the same arrays for every tile, without a compile step.)
"""
from __future__ import annotations

import numpy as np

import native_core
import parcel_reader as _pr


def _kernel(blob, pos_off, pos_size, pos_cnt, exc_off, exc_size, exc_cnt,
            seg_off, seg_size, seg_cnt, nodes_off, nodes_size, shp_off, shp_cnt):
    """(ok, seginfo, left, right, starts, pt_lon, pt_lat, marker, ban_from,
    ban_to, ban_side, ns_start, ns_count, slot_seg, slot_side): the native
    decoder's arrays (see native_core.parcel_decode()), ok False when the
    parcel needs the reference decoder. `starts` has seg_cnt + 1 entries;
    segment i's polyline is pt_lon/pt_lat[starts[i]:starts[i+1]] in
    1/100000 degree. ban_*: the simple turn bans of
    parcel_reader.banned_turns() (from segment ban_from[k], leaving it at its
    ban_side[k] end (0 left / 1 right), into ban_to[k]). ns_start/ns_count index node id
    -> its slots in slot_seg/slot_side (ns_start -1 = no record)."""
    res = native_core.parcel_decode(blob, pos_off, pos_size, pos_cnt, exc_off, exc_size, exc_cnt,
                                    seg_off, seg_size, seg_cnt, nodes_off, nodes_size, shp_off, shp_cnt)
    if res is None:
        empty = np.zeros(0, np.int64)
        return (False,) + (empty,) * 14
    return (True,) + res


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


def decode_polylines(blob):
    """Fast equivalent of parse_parcel() + build_polylines() for the map
    viewer. Returns None if the parcel needs the reference decoder;
    otherwise a tuple
    (points_deg_per_segment, seginfo, left, right, seg_to_road_id) where
    the per-segment fields are plain Python lists."""
    hdr = _pr.read_header(blob)  # raises exactly like the reference path
    t = hdr["table"]
    pos_off, pos_cnt = hdr["positions"]
    exc_off, exc_cnt = hdr["exc_positions"]
    seg_off, seg_cnt = hdr["segments"]
    nodes_off, _ = hdr["nodes"]
    shp_off, shp_cnt = hdr["shapes"]
    ok, seginfo, left, right, starts, pt_lon, pt_lat = _kernel(
        blob,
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
