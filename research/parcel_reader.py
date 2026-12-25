"""
parcel_reader.py -- decode the real internal structure of one MP0
(MAP_COMPRESSED) tile / parcel: positions, segments, nodes, shapes and
address lists.

Why this exists
---------------
`research/map_compressed_reader.py` reads the *container* (directory, kd
geo-index, zlib streams) and then treats the first coordinate region of a
decompressed tile as a sequence of "feature" polylines.  That is not what
the payload actually is.  The decompressed blob begins with a fixed
326-byte parcel header (`pcl_offs` in `eeu.mod`'s schema) whose entries
point at *sections*; the first section is the parcel's **positions array**
(the node coordinates), not a road polyline.  A road polyline is built per
segment as `left_position + shape_deltas + right_position`; the connectivity
comes from the `nodes` section.

This module is a standalone, dependency-free port of the parts of
`DBAL.OUT` that decode those sections.  It was developed in a separate
project that ported the relevant functions 1:1 and checked them against a
Unicorn emulator executing the real PowerPC code; the function addresses
below refer to `dbal/V010_015/DBAL.OUT` from the reference disc.

Verified DBAL.OUT functions (Hex-Rays/IDA addresses, image base 0x08000000)
-----------------------------------------------------------------------
  db_upack_positions         0x08060598
  db_upack_exc_positions     0x08060994
  db_upack_segs              0x08061cc4
  db_upack_segment_data      0x08061774
  db_upack_nodes             0x08061148
  db_upack_shape             0x08062608   (uncompressed shape_size[] + i16)
  db_upack_shape_compressed_fast 0x08062804 (bit-packed variant; NOT used by
                                              this section on the reference disc)
  db_upack_parcel            0x0806652c
  db_seg_and_shape_main      0x08073... (see the project notes)

Parcel header
-------------
The first four bytes of a decompressed blob are the first `(offset,
count)` pair; that offset is 326 on every layer sampled (mp0, mg1..mg4),
which is where section 0 starts and therefore also the header size.  It
is NOT a magic number, although it looks like one (`0x0146`) because it
is constant.  The pairs are relative to the blob start:

    index 0  positions
    index 2  exc_positions
    index 4  nodes
    index 5  segments
    index 16 shapes

Index 1 is `alt`, 3 is `exc_alt`; the other indices are other DBAL sections
(turn restrictions, drivable times, signs, addresses, ADAS, lanes, ...).
Only the five sections above are decoded here.  The whole 326-byte header
is read by `read_pcl_offs()` (field names from `eeu.mod`'s `pcl_offs`);
past entry 16 it is not a uniform run of `(offset,count)` pairs.

Positions section
-----------------
A sequence of blocks; each block is

    uint16 n_deltas
    int32  anchor_lon
    int32  anchor_lat
    n_deltas * (int16 dlon, int16 dlat)   # cumulative from the anchor

and the sum `1 + n_deltas` over blocks equals the section's `count`.
Coordinates are 1/100000 degree.

Segments section
----------------
Variable-length records, decoded exactly as `db_upack_segment_data`:

    b0: bit0 has_left, bit1 has_right, bit2 has_restr,
        bits3-4 ext_count, bits5-7 low 3 bits of the seginfo index
    ext_count bytes: high bits of the index:
        idx = (b0 >> 5) | (byte[k] << (3 + 8*k))
    if bit2: restr_left (u8), restr_right (u8)
    if bit0: left_node  (u16 LE)
    if bit1: right_node (u16 LE)
    3 bytes: length (u24 LE, in feet: / FEET_PER_METRE for metres)
    1 byte: tail, always 0x00 on the reference disc

`hasShape` is the segment's ORDINAL (`seg_index < shape_count`), not a
field.  The node lists then overwrite `left_node`/`right_node`; see below.

Nodes section
-------------
Each entry is one `uint8 info0`:

    count = info0 & 0x0F
    short (count <= 4): 10 bytes
        info0, nodeinfo1, count * u16 LE segment indices
        hands = info0 >> 4
        node id increments by 1
    long  (count > 4): 20 bytes (two 10-byte slots in the in-memory array)
        info0, lHands, nodeinfo2, nodeinfo3, 8 * u16 LE segment indices
        hands = lHands
        node id increments by 2

For each slot i: `seg_idx = u16 & 0x0FFF`; `hands` bit i selects
right (1) or left (0); the segment's left/right node becomes the node id.
This is the real topology/adjacency of the parcel.

Shapes section
--------------
`count + 1` uint16 LE bounds, relative to the section start; bounds[0] is
`2 * (count + 1)`.  Shape i is the `int16` pairs from `bounds[i] & ~1` to
`bounds[i+1] & ~1`, four bytes per point.  Deltas are cumulative from the
segment's left node and use the same 1/100000 degree unit.

Address lists (bonus, partial)
-----------------------------
The same header's sections 7/8/9 are `abs_addr`, `short_addr`, `long_addr`
records carrying `(segment_index, name_info, road_id)`.  `road_id` indexes
`eeu.rd` (67-byte records at offset 94), which is where street names live.

`abs_addr` (7-byte records) is validated end-to-end.  `short_addr` (11) and
`long_addr` (13) decode the first `count` records only: their sections can
contain trailing data that is not decoded here.
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import zlib
from typing import Iterable, Iterator, Sequence

# ---------------------------------------------------------------------------
# Parcel header
# ---------------------------------------------------------------------------
HEADER_ENTRIES = 17
TAB_POSITIONS = 0
TAB_EXC_POSITIONS = 2
TAB_NODES = 4
TAB_SEGMENTS = 5
TAB_SHAPES = 16
TAB_ABS_ADDR = 7
TAB_SHORT_ADDR = 8
TAB_LONG_ADDR = 9

# Reference disc directory table offsets (table of 8-byte entries
# (file_offset, decompressed_size, compressed_size)).  They can also be
# found automatically with find_catalog().
LAYER_CATALOGS = {
    0: ('DB/EEUZ.MP0', 0x26CF63),
    1: ('DB/EEUZ.MG1', 0x0CD9F3),
    2: ('DB/EEUZ.MG2', 0x06EDFA),
    3: ('DB/EEUZ.MG3', 0x036E0B),
    4: ('DB/EEUZ.MG4', 0x0156F6),
}

TABLE_ENTRY = struct.Struct('<IHH')  # offset, decompressed_len, compressed_len

# Segment `length` is in feet (matches the polyline length x 3.2808 on all
# layers).
FEET_PER_METRE = 3.28084


def u32(x: int) -> int:
    return x & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Header / section table
# ---------------------------------------------------------------------------
def read_header(blob: bytes) -> dict:
    """Return the five section descriptors plus the raw first 17 pairs."""
    if len(blob) < 4 * HEADER_ENTRIES:
        raise ValueError(f'parcel too short: {len(blob)} bytes')
    table = [struct.unpack_from('<HH', blob, 4 * i)
             for i in range(HEADER_ENTRIES)]
    header_size = table[0][0]
    if header_size < 4 * HEADER_ENTRIES or header_size > len(blob):
        raise ValueError(f'implausible parcel header size {header_size}')
    return {
        'header_size': header_size,
        'table': table,
        'positions': table[TAB_POSITIONS],
        'exc_positions': table[TAB_EXC_POSITIONS],
        'nodes': table[TAB_NODES],
        'segments': table[TAB_SEGMENTS],
        'shapes': table[TAB_SHAPES],
    }


# Full `pcl_offs` header, as named by eeu.mod's schema: 89 uint16 fields,
# then 24 x (flags, no_of_segments, no_of_shape_points) `adas_shape_counts`
# rows, then node_radius_total_cnt, no_of_segs_with_node_radius (326 bytes).
PCL_OFFS_FIELDS = (
    'pos_list', 'pos_cnt', 'alt_list', 'alt_cnt',
    'exc_pos_list', 'exc_pos_cnt', 'exc_alt_list', 'exc_alt_cnt',
    'node_list', 'node_cnt', 'seg_list', 'seg_cnt',
    'attr_list', 'attr_cnt', 'abs_addr_list', 'abs_addr_cnt',
    'short_addr_list', 'short_addr_cnt', 'long_addr_list', 'long_addr_cnt',
    'adas_list', 'adas_cnt', 'adas_speed_list', 'adas_speed_cnt',
    'adas_oot_list', 'adas_oot_cnt', 'truck_list', 'truck_cnt',
    'truck_speed_list', 'truck_speed_cnt', 'truck_oot_list', 'truck_oot_cnt',
    'shape_list', 'shape_cnt', 'shape_size', 'turn_res_list',
    'turn_res_cnt', 'abs_addr_list_2', 'abs_addr_cnt_2', 'short_addr_list_2',
    'short_addr_cnt_2', 'long_addr_list_2', 'long_addr_cnt_2', 'turn_info_list',
    'turn_info_cnt', 'turn_info_time_dep_cnt', 'turn_info_vehicle_dep_cnt',
    'drivable_time_dependent_list', 'drivable_time_dependent_cnt',
    'drivable_info_list', 'drivable_info_cnt',
    'drivable_info_time_and_vehicle_dep_cnt',
    'drivable_oot_list', 'drivable_oot_cnt', 'lane_offs_list', 'lane_offs_cnt',
    'lane_list', 'lane_cnt', 'lane_conn_list', 'lane_conn_cnt',
    'lane_pair_list', 'lane_pair_cnt', 'lane_arm_list', 'lane_arm_cnt',
    'slope_offs_list', 'slope_offs_cnt', 'slope_list', 'slope_cnt',
    'citylistid_list', 'citylistid_cnt', 'intersection_view_list',
    'intersection_view_count', 'intersection_view_arm_list',
    'intersection_view_arm_cnt', 'intersection_view_image_name_list',
    'intersection_view_image_name_size', 'junction_view_list',
    'junction_view_count', 'junction_view_image_name_list',
    'junction_view_image_name_size', 'traffic_sign_list', 'traffic_sign_cnt',
    'traffic_sign_exc_list', 'traffic_sign_exc_cnt', 'overtaking_list',
    'overtaking_cnt', 'traffic_sign_total_text_length', 'adas2_list',
    'adas2_cnt',
)
PCL_OFFS_SIZE = 326
_PCL_OFFS = struct.Struct('<%dH' % (len(PCL_OFFS_FIELDS) + 24 * 3 + 2))
assert _PCL_OFFS.size == PCL_OFFS_SIZE
# Every `*_list` offset and the field right after it (its count/size).
PCL_SECTIONS = tuple(
    (f, PCL_OFFS_FIELDS[i + 1]) for i, f in enumerate(PCL_OFFS_FIELDS)
    if f.endswith('_list') or f.endswith('_list_2'))
_PCL_IDX = {f: i for i, f in enumerate(PCL_OFFS_FIELDS)}
_PCL_SECTION_IDX = tuple((_PCL_IDX[f], _PCL_IDX[c]) for f, c in PCL_SECTIONS)


def read_pcl_offs(blob: bytes) -> dict:
    """The whole 326-byte parcel header as named fields.

    Returns every PCL_OFFS_FIELDS entry, plus `adas_shape_counts` (24 dicts:
    `flags` and its bits shape_height/slope/radius_present, shape_present,
    node_radius_present, `no_of_segments`, `no_of_shape_points`) and
    `node_radius_total_cnt` / `no_of_segs_with_node_radius`."""
    if len(blob) < PCL_OFFS_SIZE:
        raise ValueError(f'parcel too short: {len(blob)} bytes')
    v = _PCL_OFFS.unpack_from(blob, 0)
    n = len(PCL_OFFS_FIELDS)
    out = dict(zip(PCL_OFFS_FIELDS, v[:n]))
    rows = []
    for k in range(24):
        flags, nseg, npts = v[n + 3 * k:n + 3 * k + 3]
        rows.append({
            'flags': flags,
            'shape_height_present': flags & 1,
            'shape_slope_present': (flags >> 1) & 1,
            'shape_radius_present': (flags >> 2) & 1,
            'shape_present': (flags >> 3) & 1,
            'node_radius_present': (flags >> 4) & 3,
            'no_of_segments': nseg,
            'no_of_shape_points': npts,
        })
    out['adas_shape_counts'] = rows
    out['node_radius_total_cnt'], out['no_of_segs_with_node_radius'] = v[-2:]
    return out


def section_offsets(blob: bytes) -> list[tuple[str, int, int]]:
    """`(list_field, offset, count)` for every non-empty section in the
    header, sorted by offset (blob order is not header order: e.g. the
    `*_addr_list_2` sections sit right after `short_addr_list`)."""
    v = _PCL_OFFS.unpack_from(blob, 0)
    return sorted(((PCL_OFFS_FIELDS[i], v[i], v[j]) for i, j in _PCL_SECTION_IDX if v[j]),
                  key=lambda s: s[1])


def section_count(blob: bytes, list_field: str) -> int:
    """The count (or size) field that follows `list_field` in the header,
    read directly (cheap check before decoding a section)."""
    i = _PCL_IDX[list_field] + 1
    return struct.unpack_from('<H', blob, 2 * i)[0]


def section_sizes(blob: bytes, table: Sequence[tuple], indices: Sequence[int]) -> list[int]:
    """_section_size() for several entries at once (one header scan)."""
    if len(blob) < PCL_OFFS_SIZE:
        return [_section_size(blob, table, i) for i in indices]
    offs = sorted({o for _, o, _ in section_offsets(blob)})
    out = []
    for i in indices:
        off = table[i][0]
        later = [o for o in offs if o > off]
        out.append((later[0] if later else len(blob)) - off)
    return out


def _section_size(blob: bytes, table: Sequence[tuple], index: int) -> int:
    """Section end = nearest larger offset among ALL non-empty sections of
    the full header (not just entries 0..16: on mg layers turn restrictions
    or drivable data can follow the segments)."""
    off = table[index][0]
    if len(blob) < PCL_OFFS_SIZE:
        later = [table[j][0] for j in range(HEADER_ENTRIES)
                 if table[j][1] and table[j][0] > off]
    else:
        later = [o for _, o, _ in section_offsets(blob) if o > off]
    return (min(later) - off) if later else (len(blob) - off)


# ---------------------------------------------------------------------------
# Positions
# ---------------------------------------------------------------------------
def decode_positions(blob: bytes, offset: int, size: int,
                     count: int) -> list[tuple[int, int]]:
    """Decode positions/exc_positions into a list of `(lon, lat)`.

    Raises ValueError if the section does not produce exactly `count`
    points or if a block overruns the section.
    """
    end = offset + size
    pos = offset
    points: list[tuple[int, int]] = []
    while pos + 10 <= end and len(points) < count:
        n = struct.unpack_from('<H', blob, pos)[0]
        if pos + 10 + 4 * n > end:
            raise ValueError(f'position block at {pos} overruns section')
        lon, lat = struct.unpack_from('<ii', blob, pos + 2)
        pos += 10
        points.append((lon, lat))
        for _ in range(n):
            dlon, dlat = struct.unpack_from('<hh', blob, pos)
            pos += 4
            lon += dlon
            lat += dlat
            points.append((lon, lat))
    if len(points) != count:
        raise ValueError(f'positions: decoded {len(points)} of {count}')
    return points


# ---------------------------------------------------------------------------
# Segments
# ---------------------------------------------------------------------------
def decode_segments(blob: bytes, offset: int, size: int,
                    count: int, shape_count: int = 0
                    ) -> tuple[list[dict], bytes]:
    """Decode `count` variable-length segment records.

    Returns `(segments, trailing)`.  On the most-detailed layer (`mp0`) the
    section is consumed exactly.  On generalized layers (`mg1`..`mg4`) with
    no shapes, a separate section can follow the last segment (not decoded
    here; possibly signs/turn restrictions); it is returned as `trailing`
    rather than treated as a malformed record.
    """
    end = offset + size
    pos = offset
    out = []
    for seg in range(count):
        if pos >= end:
            raise ValueError(f'segment {seg}: section ended early')
        b0 = blob[pos]
        pos += 1
        ext_count = (b0 >> 3) & 3
        idx = b0 >> 5
        for k in range(ext_count):
            idx |= blob[pos] << (3 + 8 * k)
            pos += 1
        restr_left = restr_right = 0
        left = right = 0
        if b0 & 4:
            if pos + 2 > end:
                raise ValueError(f'segment {seg}: truncated restr')
            restr_left, restr_right = blob[pos], blob[pos + 1]
            pos += 2
        if b0 & 1:
            left = struct.unpack_from('<H', blob, pos)[0]
            pos += 2
        if b0 & 2:
            right = struct.unpack_from('<H', blob, pos)[0]
            pos += 2
        if pos + 4 > end:
            raise ValueError(f'segment {seg}: truncated length/tail')
        length = blob[pos] | (blob[pos + 1] << 8) | (blob[pos + 2] << 16)
        pos += 3
        tail = blob[pos]
        pos += 1
        if tail != 0:
            raise ValueError(f'segment {seg}: non-zero tail {tail:#x}')
        out.append({
            'seg': seg,
            'seginfo_index': idx,
            'marker': b0 & 3,
            'has_left': bool(b0 & 1),
            'has_right': bool(b0 & 2),
            'has_restr': bool(b0 & 4),
            'restr_left': restr_left,
            'restr_right': restr_right,
            'left_node': left,
            'right_node': right,
            'length': length,
            'hasShape': seg < shape_count,
        })
    if pos > end:
        raise ValueError(f'segments: overran section by {pos - end} bytes')
    trailing = blob[pos:end]
    if trailing and shape_count:
        # On shapes-bearing layers the section is consumed exactly; a tail
        # here would mean the record layout changed, so fail loudly.
        raise ValueError(f'segments: {len(trailing)} unexpected trailing bytes')
    return out, trailing


# ---------------------------------------------------------------------------
# Nodes / topology
# ---------------------------------------------------------------------------
def assign_nodes(blob: bytes, offset: int, size: int,
                 segments: list[dict]) -> tuple[list[dict], int]:
    """Apply `db_upack_nodes`: node lists overwrite segment left/right."""
    end = offset + size
    pos = offset
    node_id = 0
    nodes = []
    while pos < end:
        info0 = blob[pos]
        count = info0 & 0x0F
        if count > 4:
            if pos + 20 > end:
                raise ValueError(f'node at {pos}: truncated long record')
            hands = blob[pos + 1]
            info = blob[pos + 2]
            slots = [struct.unpack_from('<H', blob, pos + 4 + 2 * k)[0]
                     for k in range(8)]
            step, delta = 20, 2
        else:
            if pos + 10 > end:
                raise ValueError(f'node at {pos}: truncated short record')
            hands = info0 >> 4
            info = blob[pos + 1]
            slots = [struct.unpack_from('<H', blob, pos + 2 + 2 * k)[0]
                     for k in range(count)]
            step, delta = 10, 1
        refs = []
        for i, slot in enumerate(slots[:count]):
            seg_idx = slot & 0x0FFF
            side = 'right' if (hands >> i) & 1 else 'left'
            refs.append((seg_idx, side))
            if seg_idx >= len(segments):
                raise ValueError(
                    f'node {node_id}: segment index {seg_idx} >= '
                    f'{len(segments)}')
            segments[seg_idx]['left_node' if side == 'left'
                             else 'right_node'] = node_id
        nodes.append({
            'node': node_id,
            'count': count,
            'hands': hands,
            # s/lRank: the coarsest road layer (0 = mp0 only .. 4 = mg4) that
            # also has a node at this coordinate; s/lDepth: not established.
            'rank': info & 7,
            'depth': info >> 3,
            'refs': refs,
            'long': count > 4,
        })
        node_id += delta
        pos += step
    if pos != end:
        raise ValueError(f'nodes: consumed {pos - offset} of {size} bytes')
    return nodes, node_id


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------
def decode_shapes(blob: bytes, offset: int, count: int) -> list[list[tuple[int, int]]]:
    """Decode `count` shapes; each is a list of cumulative `(dlon, dlat)`."""
    if count == 0:
        return []
    bounds = [struct.unpack_from('<H', blob, offset + 2 * i)[0]
              for i in range(count + 1)]
    expected_first = 2 * (count + 1)
    if bounds[0] != expected_first:
        raise ValueError(f'shapes: first bound {bounds[0]} != {expected_first}')
    shapes = []
    for i in range(count):
        a = bounds[i] & 0xFFFE
        b = bounds[i + 1] & 0xFFFE
        if b < a or (b - a) % 4:
            raise ValueError(f'shape {i}: bad bounds {a}..{b}')
        pts = [struct.unpack_from('<hh', blob, offset + p)
               for p in range(a, b, 4)]
        shapes.append(pts)
    return shapes


# ---------------------------------------------------------------------------
# Address lists
# ---------------------------------------------------------------------------
def decode_abs_addr(blob: bytes, table: Sequence[tuple],
                    limit: int | None = None) -> list[dict]:
    """Section 7: 7-byte `(seg_idx u16, name_info u8, road_id u32)`."""
    off, count = table[TAB_ABS_ADDR]
    if not count:
        return []
    out = []
    for k in range(count if limit is None else min(count, limit)):
        p = off + 7 * k
        if p + 7 > len(blob):
            break
        seg, ni, rid = struct.unpack_from('<HBI', blob, p)
        out.append({'seg': seg, 'name_info': ni, 'road_id': rid})
    return out


def decode_short_addr(blob: bytes, table: Sequence[tuple],
                      limit: int | None = None) -> list[dict]:
    """Section 8: first `count` 11-byte short addresses (partial).

    The section can contain trailing data after these records; it is not
    decoded here.
    """
    off, count = table[TAB_SHORT_ADDR]
    if not count:
        return []
    out = []
    for k in range(count if limit is None else min(count, limit)):
        p = off + 11 * k
        if p + 11 > len(blob):
            break
        seg, ni, rid, flags, n, number = struct.unpack_from('<HBIBBH',
                                                            blob, p)
        out.append({
            'seg': seg, 'name_info': ni, 'road_id': rid, 'flags': flags,
            'number': number | ((flags & 0x30) << 12),
            'count': n | (((flags >> 6) & 1) << 8),
        })
    return out


def decode_long_addr(blob: bytes, table: Sequence[tuple],
                     limit: int | None = None) -> list[dict]:
    """Section 9: first `count` 13-byte long addresses (partial)."""
    off, count = table[TAB_LONG_ADDR]
    if not count:
        return []
    out = []
    for k in range(count if limit is None else min(count, limit)):
        p = off + 13 * k
        if p + 13 > len(blob):
            break
        seg, ni, rid, flags, ext, c, d = struct.unpack_from(
            '<HBI B B H H', blob, p)
        out.append({
            'seg': seg, 'name_info': ni, 'road_id': rid, 'flags': flags,
            'ext': ext, 'c': c, 'd': d,
            'number': c | (ext << 16) | ((flags & 0x30) << 20),
        })
    return out


# ---------------------------------------------------------------------------
# ADAS (per-segment speed limit / lanes), eeu.mod `adas` record
# ---------------------------------------------------------------------------
def _section_bounds(blob: bytes, list_field: str):
    secs = section_offsets(blob)
    for i, (name, off, cnt) in enumerate(secs):
        if name == list_field:
            return off, cnt, (secs[i + 1][1] if i + 1 < len(secs) else len(blob))
    return None


def decode_adas(blob: bytes) -> list[dict]:
    """Decode the `adas` section: one variable-length record per segment
    that has ADAS data, in segment order.

        u16 segIDX
        u8  content   bit1 speed_restricted, bits2-3 no_of_lanes_present,
                      bit6 speed_restricted_rl, bit7 speed_restricted_lr
        u8  speed_restrictions       if bit1     (km/h, both directions)
        u8  no_of_lanes              if bits2-3
        u8  no_of_speed_limits       (count of this segment's records in
                                      the separate adas_speed section)
        u8  speed_restriction_rl     if bit6     (km/h, right -> left node)
        u8  speed_restriction_lr     if bit7     (km/h, left -> right node)
        u8  incity

    Raises ValueError if the records do not fill the section exactly."""
    sec = _section_bounds(blob, 'adas_list')
    if sec is None:
        return []
    off, cnt, end = sec
    out = []
    p = off
    for _ in range(cnt):
        seg = blob[p] | (blob[p + 1] << 8)
        content = blob[p + 2]
        p += 3
        speed = lanes = rl = lr = None
        if content & 0x02:
            speed = blob[p]; p += 1
        if (content >> 2) & 3:
            lanes = blob[p]; p += 1
        n_limits = blob[p]; p += 1
        if content & 0x40:
            rl = blob[p]; p += 1
        if content & 0x80:
            lr = blob[p]; p += 1
        incity = blob[p]; p += 1
        out.append({'seg': seg, 'content': content, 'speed': speed,
                    'no_of_lanes': lanes, 'no_of_speed_limits': n_limits,
                    'speed_rl': rl, 'speed_lr': lr, 'incity': incity})
    _check_section_end('adas', p, end, len(blob))
    return out


def _check_section_end(name: str, p: int, end: int, blob_len: int) -> None:
    # A section can end 2 bytes before the blob when it is the last one.
    if p != end and not (p + 2 == end == blob_len):
        raise ValueError(f'{name}: records end at {p}, section ends at {end}')


# Names from the head unit's own Java enums (firmware 1500, A_HDD.frg:
# vdo/nav/api/shared/types/db/VAdasSpeedLimitType, VAdasOpOrTimeType,
# VAdasSpeedSignPosition; ids read from each class's <clinit>).
ADAS_SPEED_LIMIT_TYPES = {
    0: 'SPEED_LIMIT_TYPE_ADVISORY', 1: 'SPEED_LIMIT_TYPE_SCHOOL',
    2: 'SPEED_LIMIT_TYPE_RAIN', 3: 'SPEED_LIMIT_TYPE_SNOW',
    4: 'SPEED_LIMIT_TYPE_TIME', 5: 'SPEED_LIMIT_TYPE_SEASON',
    6: 'ADAS_SPEED_LANE_DEPENDENT', 7: 'ADAS_SPEED_VARIABLE_SPEED_SIGN',
}
ADAS_OP_OR_TIME_TYPES = {
    0: 'ADAS_OP_AND', 1: 'ADAS_OP_MINUS', 2: 'ADAS_OP_OR',
    3: 'ADAS_TIME_YMD', 4: 'ADAS_TIME_YWT', 5: 'ADAS_TIME_YMF',
    6: 'ADAS_TIME_YML', 7: 'ADAS_TIME_YMT',
}
ADAS_SPEED_SIGN_POSITIONS = {
    0: 'ADAS_LEFT_NODE_LEFT_SIDE_OF_STREET', 1: 'ADAS_LEFT_NODE_RIGHT_SIDE_OF_STREET',
    2: 'ADAS_LEFT_NODE_OVERHEAD', 3: 'ADAS_RIGHT_NODE_LEFT_SIDE_OF_STREET',
    4: 'ADAS_RIGHT_NODE_RIGHT_SIDE_OF_STREET', 5: 'ADAS_RIGHT_NODE_OVERHEAD',
}


def decode_adas_speed(blob: bytes) -> list[dict]:
    """Decode the `adas_speed` section (conditional speed limits). Record i
    belongs to the adas record whose `no_of_speed_limits` covers it, in
    order (see decode_adas_conditions()).

        u8  speed            km/h
        u8  content          bits0-2 type, bit3 is_direction,
                             bits4-7 no_of_op_or_time (adas_oot records)
        u8  time_zone_id     if type == 4
        u8  direction        if is_direction (1 left->right, 2 right->left,
                             3 both)
    """
    sec = _section_bounds(blob, 'adas_speed_list')
    if sec is None:
        return []
    off, cnt, end = sec
    out = []
    p = off
    for _ in range(cnt):
        speed, content = blob[p], blob[p + 1]
        p += 2
        typ = content & 7
        tz = direction = None
        if typ == 4:
            tz = blob[p]; p += 1
        if content & 0x08:
            direction = blob[p]; p += 1
        out.append({'speed': speed, 'type': typ, 'no_of_op_or_time': content >> 4,
                    'time_zone_id': tz, 'direction': direction})
    _check_section_end('adas_speed', p, end, len(blob))
    return out


def decode_adas_oot(blob: bytes) -> list[dict]:
    """Decode the `adas_oot` section (time windows of conditional limits),
    bit layout as in eeu.mod and DBAL's db_get_next_op_or_time:

        u8  type             bits0-2 type, bits3-7 comp1..comp5 present
        u16 comp1  if bit3   start_hour:5 duration_hours:5 duration_minutes:6
        u8  comp2  if bit4   start_day:5 duration_days:3
        u16 comp3  if bit5   start_minute:6 start_month_or_week:6
                             duration_months:4
        u8  comp4  if bit6   duration_years:7 duration_sign:1
        u16 comp5  if bit7   start_year:7 duration_weeks:6 f_l_count:3
    """
    return _decode_oot(blob, 'adas_oot_list')


def _decode_oot(blob: bytes, list_field: str) -> list[dict]:
    """Decode an opening/time-window section (adas_oot, drivable_oot; same
    record layout, see decode_adas_oot())."""
    sec = _section_bounds(blob, list_field)
    if sec is None:
        return []
    off, cnt, end = sec
    out = []
    p = off
    for _ in range(cnt):
        t = blob[p]
        p += 1
        r = {'type': t & 7}
        if t & 0x08:
            v = blob[p] | (blob[p + 1] << 8); p += 2
            r.update(start_hour=v & 0x1F, duration_hours=(v >> 5) & 0x1F,
                     duration_minutes=v >> 10)
        if t & 0x10:
            v = blob[p]; p += 1
            r.update(start_day=v & 0x1F, duration_days=v >> 5)
        if t & 0x20:
            v = blob[p] | (blob[p + 1] << 8); p += 2
            r.update(start_minute=v & 0x3F, start_month_or_week=(v >> 6) & 0x3F,
                     duration_months=v >> 12)
        if t & 0x40:
            v = blob[p]; p += 1
            r.update(duration_years=v & 0x7F, duration_sign=v >> 7)
        if t & 0x80:
            v = blob[p] | (blob[p + 1] << 8); p += 2
            r.update(start_year=v & 0x7F, duration_weeks=(v >> 7) & 0x3F,
                     f_l_count=v >> 13)
        out.append(r)
    _check_section_end(list_field[:-5], p, end, len(blob))
    return out


def decode_drivable_time_dependent(blob: bytes) -> list[dict]:
    """Decode the `drivable_time_dependent` section (time-dependent access
    restrictions), each record followed through to its `drivable_oot` time
    windows:

        u16 segIDX
        u16 drivableInfo   bit0 type
            type 1: bits1-2 drivable (bit1 lower = right->left, bit2 upper
                    = left->right allowed while the restriction applies),
                    bits3-4 traffic_type, bits5-10 no_of_op_or_time
                    -> 'times' (postfix expression, see
                    decode_adas_conditions(); drivable_oot also uses type 1
                    = EXCEPT and a term type 5)
            type 0: bits1-3 restclass, bits4-15 timeInfoID, then
                    u8 r_restr_left, u8 r_restr_right

    Raises ValueError if the records do not fill the section exactly or
    the time-window counts do not match drivable_oot."""
    sec = _section_bounds(blob, 'drivable_time_dependent_list')
    if sec is None:
        return []
    off, cnt, end = sec
    oots = _decode_oot(blob, 'drivable_oot_list')
    out = []
    p = off
    k = 0
    for _ in range(cnt):
        seg, info = struct.unpack_from('<HH', blob, p)
        p += 4
        r = {'seg': seg, 'type': info & 1}
        if r['type']:
            n = (info >> 5) & 0x3F
            r.update(drivable_r2l=(info >> 1) & 1, drivable_l2r=(info >> 2) & 1,
                     traffic_type=(info >> 3) & 3, times=oots[k:k + n])
            k += n
        else:
            r.update(restclass=(info >> 1) & 7, time_info_id=info >> 4,
                     r_restr_left=blob[p], r_restr_right=blob[p + 1])
            p += 2
        out.append(r)
    _check_section_end('drivable_time_dependent', p, end, len(blob))
    if k != len(oots):
        raise ValueError(f'drivable_oot: used {k} of {len(oots)} time windows')
    return out


def decode_adas_conditions(blob: bytes, adas: list | None = None) -> dict[int, list[dict]]:
    """Conditional speed limits per segment: {segIDX: [adas_speed record
    plus 'times': its adas_oot records, ...]}, chaining adas ->
    no_of_speed_limits -> adas_speed -> no_of_op_or_time -> adas_oot in
    section order. Raises ValueError if the counts do not chain up.

    A record's 'times' is a postfix expression: time-window type 0 = AND,
    1 = MINUS (except), 2 = OR of the two previous terms; type 4 = day-of-week
    range (start_day 1 = Sunday) and/or time-of-day range (YWT); type 3 =
    date range (YMD: months, or a week-based rule); 5-7 = YMF / YML / YMT
    (ADAS_OP_OR_TIME_TYPES). A record's 'type' is ADAS_SPEED_LIMIT_TYPES.
    Pass `adas` if already decoded."""
    if adas is None:
        adas = decode_adas(blob)
    speeds = decode_adas_speed(blob)
    oots = decode_adas_oot(blob)
    out = {}
    si = oi = 0
    for rec in adas:
        k = rec['no_of_speed_limits']
        if not k:
            continue
        lst = []
        for s in speeds[si:si + k]:
            n = s['no_of_op_or_time']
            lst.append(dict(s, times=oots[oi:oi + n]))
            oi += n
        si += k
        out[rec['seg']] = lst
    if si != len(speeds) or oi != len(oots):
        raise ValueError(f'adas chain: used {si}/{len(speeds)} speed, {oi}/{len(oots)} oot records')
    return out


# ---------------------------------------------------------------------------
# Signposts (the `attr` section)
# ---------------------------------------------------------------------------
SIGN_TYPE_ROUTE = 1        # route numbers / street names ("E25", "UL. TUPOLEVA")
SIGN_TYPE_DESTINATION = 4  # destination place names ("BEZHETSK/KIMRY")


def attr_section(blob: bytes):
    """(section bytes, record count) of the `attr` section, or None."""
    sec = _section_bounds(blob, 'attr_list')
    if sec is None:
        return None
    off, cnt, end = sec
    return blob[off:end], cnt


def decode_signposts_section(data: bytes, cnt: int) -> list[dict]:
    """Decode `cnt` attr records from the section bytes (attr_section()).

        u16 rec_len          whole record, incl. padding (always odd)
        u16 seg_idx
        u16 attrID           1 = sign (the only value on the reference disc)
        u8  signInfo         bits0-1 signLevel: travel direction the sign
                             applies to (1 left->right, 0 right->left),
                             bits2-4 signType (1 route, 4 destination)
        u16 msgLen
        u8[8] exitNums       exit number, NUL-padded ASCII
        msgLen bytes         UTF-8 text (see split_sign_text())

    Raises ValueError if the records do not chain through the section."""
    out = []
    p = 0
    n = len(data)
    for _ in range(cnt):
        if p + 17 > n:
            raise ValueError(f'attr: record at {p} overruns the section ({n} bytes)')
        rec_len, seg, attr_id, info, msg_len = struct.unpack_from('<HHHBH', data, p)
        if rec_len < 17 + msg_len or p + 17 + msg_len > n:
            raise ValueError(f'attr: bad record at {p} (rec_len {rec_len}, msgLen {msg_len})')
        exit_num = data[p + 9:p + 17].split(b'\0', 1)[0].decode('latin-1') or None
        text = data[p + 17:p + 17 + msg_len].split(b'\0', 1)[0].decode('utf-8', 'replace')
        out.append({'seg': seg, 'attr_id': attr_id, 'level': info & 3, 'type': (info >> 2) & 7,
                    'exit': exit_num, 'text': text})
        p += rec_len
    if p != n and p + 2 != n:
        raise ValueError(f'attr: records end at {p}, section is {n} bytes')
    return out


def decode_signposts(blob: bytes) -> list[dict]:
    """decode_signposts_section() for a whole parcel."""
    sec = attr_section(blob)
    return decode_signposts_section(*sec) if sec else []


def split_sign_text(text: str) -> list[list[tuple[int, str]]]:
    """Split sign text into destinations, each a list of (language index,
    text) variants: '/' separates destinations, '$' variants, and each
    variant is '<index>^<text>' with the index into eeu.abc's language
    table (whose (4, 8) flag pair marks a phonetic transcription)."""
    out = []
    for dest in text.split('/'):
        variants = []
        for v in dest.split('$'):
            code, sep, s = v.partition('^')
            if sep and code.isdigit():
                variants.append((int(code), s))
            elif v:
                variants.append((-1, v))
        if variants:
            out.append(variants)
    return out


# ---------------------------------------------------------------------------
# Traffic signs and overtaking zones
# ---------------------------------------------------------------------------
def _traffic_sign_records(data: bytes, cnt: int, with_seg: bool, start: int = 0):
    """Shared record walk for traffic_sign (with_seg) / traffic_sign_exc."""
    out = []
    p = start
    for _ in range(cnt):
        rec = {}
        if with_seg:
            v = data[p] | (data[p + 1] << 8)
            p += 2
            rec['seg'] = v & 0xFFF
            rec['direction'] = (v >> 12) & 3
        a, b = data[p], data[p + 1]
        p += 2
        rec.update(vehicles=a & 0x3F, category=a >> 6, type=b & 0x1F,
                   duration_text=None, prewarning_text=None)
        for key, flag in (('duration_text', b & 0x20), ('prewarning_text', b & 0x40)):
            if flag:
                z = data.index(b'\0', p)
                rec[key] = data[p:z].decode('latin-1')
                p = z + 1
        out.append(rec)
    return out, p


def decode_traffic_signs(blob: bytes) -> list[dict]:
    """Decode the `traffic_sign` section (eeu.mod field names):

        u16 segIDXAndDirection  bits0-11 segIDX, bits12-13 direction
                                (1 left->right, 2 right->left)
        u8  vehiclesAndCategory bits0-5 applicableVehicles, bits6-7 category
        u8  signTypeAndTexts    bits0-4 signType, bit5 durationText present,
                                bit6 preWarningText present
        [durationText NUL]      e.g. '2KM(GER)'  (extent of the sign)
        [preWarningText NUL]    e.g. '200M(GER)' (distance ahead)

    Raises ValueError if the records do not fill the section exactly."""
    sec = _section_bounds(blob, 'traffic_sign_list')
    if sec is None:
        return []
    off, cnt, end = sec
    try:
        out, p = _traffic_sign_records(blob, cnt, True, off)
    except (IndexError, ValueError) as e:
        raise ValueError(f'traffic_sign: overruns the section ({e})')
    _check_section_end('traffic_sign', p, end, len(blob))
    return out


def decode_traffic_signs_exc(blob: bytes) -> list[dict]:
    """Decode the `traffic_sign_exc` section: the same records without the
    segment field. Overtaking zones index into traffic_sign followed by
    these (decode_overtaking())."""
    sec = _section_bounds(blob, 'traffic_sign_exc_list')
    if sec is None:
        return []
    off, cnt, end = sec
    try:
        out, p = _traffic_sign_records(blob, cnt, False, off)
    except (IndexError, ValueError) as e:
        raise ValueError(f'traffic_sign_exc: overruns the section ({e})')
    _check_section_end('traffic_sign_exc', p, end, len(blob))
    return out


def decode_overtaking(blob: bytes) -> list[dict]:
    """Decode the `overtaking` section: 3-byte LE bitfields
    (DBOvertakingBitfield) -- bits0-11 segIDX, bit12 sideUpper, bit13
    isFirstSegment, bits14-23 trafficSignIdx (index into
    decode_traffic_signs() + decode_traffic_signs_exc())."""
    sec = _section_bounds(blob, 'overtaking_list')
    if sec is None:
        return []
    off, cnt, end = sec
    out = []
    for k in range(cnt):
        o = off + 3 * k
        v = blob[o] | (blob[o + 1] << 8) | (blob[o + 2] << 16)
        out.append({'seg': v & 0xFFF, 'side_upper': (v >> 12) & 1,
                    'first': (v >> 13) & 1, 'sign_index': v >> 14})
    return out


# ---------------------------------------------------------------------------
# Z-levels (the `alt` / `exc_alt` sections)
# ---------------------------------------------------------------------------
def decode_z_levels(blob: bytes) -> tuple[dict[int, int], dict[int, int]]:
    """({position index: z}, {exc position index: z}) from the `alt` and
    `exc_alt` sections: 3-byte records u16 nodeIndex, u8 altitude. Despite
    the schema name the byte is a signed grade-separation level, not a
    height: +1 a node raised over another road (bridge/overpass), -1 one
    passing under it (underpass/tunnel); unlisted nodes are level 0."""
    out = []
    for name in ('alt_list', 'exc_alt_list'):
        levels = {}
        cnt = section_count(blob, name) if len(blob) >= PCL_OFFS_SIZE else 0
        if cnt:
            # fixed 3-byte records: the header's own offset is enough
            off = struct.unpack_from('<H', blob, 2 * _PCL_IDX[name])[0]
            cnt = max(0, min(cnt, (len(blob) - off) // 3))
            for k in range(cnt):
                o = off + 3 * k
                b = blob[o + 2]
                levels[blob[o] | (blob[o + 1] << 8)] = b - 256 if b > 127 else b
        out.append(levels)
    return out[0], out[1]


# ---------------------------------------------------------------------------
# Lanes
# ---------------------------------------------------------------------------
LANE_SECTIONS = ('lane_offs_list', 'lane_list', 'lane_conn_list', 'lane_pair_list', 'lane_arm_list')
# Arrow bits, clockwise from straight on (bits 0, 1, 2, 6, 7 checked against
# turn angles; 3-5 are rare). 0xFF = no arrow marked.
LANE_ARROWS = ('straight', 'slight right', 'right', 'sharp right', 'u-turn',
               'sharp left', 'left', 'slight left')
LANE_NO_ARROW = 0xFF


def lane_sections(blob: bytes):
    """{name: (bytes, count)} for the five lane sections, or None if the
    parcel has no lane_offs records."""
    if len(blob) < PCL_OFFS_SIZE or not section_count(blob, 'lane_offs_list'):
        return None
    secs = section_offsets(blob)  # one header scan for all five
    bounds = {}
    for i, (name, off, cnt) in enumerate(secs):
        bounds[name] = (off, cnt, secs[i + 1][1] if i + 1 < len(secs) else len(blob))
    out = {}
    for name in LANE_SECTIONS:
        b = bounds.get(name)
        out[name] = (blob[b[0]:b[2]], b[1]) if b else (b'', 0)
    return out if out['lane_offs_list'][1] else None


def decode_lanes_from(secs: dict) -> tuple[dict, list]:
    """Decode lane_sections() output into (lanes_by_seg, connections).

    lane_offs: u16 segIDX, u16 offset -- a BYTE offset into `lane`; a
               segment's lanes run to the next record's offset.
    lane (3-byte LE bitfield): bits0-2 direction_of_traffic_flow (2 = left
               node -> right node, 3 = right -> left), bits3-5
               lane_divider_type, bits6-7 exit_entrance_lane, bits8-17
               arrow_direction (LANE_ARROWS bits), bits18-21 lane_use_2.
    lane_conn (7 bytes): 3-byte LE bitfield (bits0-11 seg_idx, bit12 hand
               = junction end: 0 left, 1 right, bits13-17 turn_direction),
               u16 pair_offset, u16 arm_offset -- index ranges into
               lane_pair / lane_arm, running to the next record's offsets.
    lane_pair (1 byte): lane_from (low nibble), lane_to (high), 1-based.
    lane_arm (1 byte): arm1 (low nibble) = 1-based slot of the exit road
               at that junction, arm2 (high), 15 = none.

    Raises ValueError on inconsistent offsets."""
    offs_b, n_offs = secs['lane_offs_list']
    lane_b, n_lane = secs['lane_list']
    conn_b, n_conn = secs['lane_conn_list']
    pair_b, n_pair = secs['lane_pair_list']
    arm_b, n_arm = secs['lane_arm_list']
    offs = [struct.unpack_from('<HH', offs_b, 4 * k) for k in range(n_offs)]
    lanes = {}
    for k, (seg, off) in enumerate(offs):
        nxt = offs[k + 1][1] if k + 1 < n_offs else 3 * n_lane
        if nxt <= off or (nxt - off) % 3 or nxt > 3 * n_lane:
            raise ValueError(f'lane_offs: bad span {off}..{nxt} for segment {seg}')
        out = []
        for p in range(off, nxt, 3):
            v = lane_b[p] | (lane_b[p + 1] << 8) | (lane_b[p + 2] << 16)
            out.append({'flow': v & 7, 'divider': (v >> 3) & 7, 'exit_entrance': (v >> 6) & 3,
                        'arrows': (v >> 8) & 0x3FF, 'use': (v >> 18) & 0xF})
        lanes[seg] = out
    conns = []
    for k in range(n_conn):
        o = 7 * k
        d = conn_b[o] | (conn_b[o + 1] << 8) | (conn_b[o + 2] << 16)
        po, ao = struct.unpack_from('<HH', conn_b, o + 3)
        pe = struct.unpack_from('<H', conn_b, o + 10)[0] if k + 1 < n_conn else n_pair
        ae = struct.unpack_from('<H', conn_b, o + 12)[0] if k + 1 < n_conn else n_arm
        if pe < po or ae < ao or pe > n_pair or ae > n_arm:
            raise ValueError(f'lane_conn {k}: bad pair/arm range')
        conns.append({'seg': d & 0xFFF, 'hand': (d >> 12) & 1, 'turn_direction': (d >> 13) & 0x1F,
                      'pairs': [(pair_b[q] & 15, pair_b[q] >> 4) for q in range(po, pe)],
                      'arms': [(arm_b[q] & 15, arm_b[q] >> 4) for q in range(ao, ae)]})
    return lanes, conns


def node_slots(data: bytes) -> dict[int, list[tuple[int, str]]]:
    """{node id: [(segment, 'left'|'right'), ...]} from the bytes of a
    `nodes` section alone (assign_nodes()' walk, without segments). Used to
    resolve lane-connection and turn-ban arm numbers to roads."""
    out = {}
    pos = 0
    node_id = 0
    end = len(data)
    while pos + 10 <= end:
        info0 = data[pos]
        count = info0 & 0x0F
        if count > 4:
            if pos + 20 > end:
                break
            hands, base, step, delta = data[pos + 1], pos + 4, 20, 2
        else:
            hands, base, step, delta = info0 >> 4, pos + 2, 10, 1
        out[node_id] = [(struct.unpack_from('<H', data, base + 2 * i)[0] & 0x0FFF,
                         'right' if (hands >> i) & 1 else 'left') for i in range(min(count, 8))]
        node_id += delta
        pos += step
    return out


def decode_lanes(blob: bytes) -> tuple[dict, list]:
    """decode_lanes_from() for a whole parcel ({} / [] if it has no lanes)."""
    secs = lane_sections(blob)
    return decode_lanes_from(secs) if secs else ({}, [])


# ---------------------------------------------------------------------------
# Turn restrictions
# ---------------------------------------------------------------------------
def decode_turn_res(blob: bytes) -> list[dict]:
    """Decode the `turn_res` section (multi-segment turn restrictions): one
    little-endian u32 per record, bitfields per eeu.mod:

        bits 0-11  seg_idx    from-segment
        bit  12    direction  (meaning not established; kept raw)
        bits 13-15 count      number of arms - 1
        bits 16-30 arm_no_0..arm_no_4, 3 bits each
        bit  31    hand       end of the from-segment at the first
                              junction: 0 left node, 1 right node

    `arms` lists count + 1 slot indices: arms[0] is a slot of the junction
    at the from-segment's `hand` end, arms[k] a slot of the junction at the
    far end of the segment reached by arms[k-1] (DBAL check_pos()). The
    manoeuvre the record describes is banned."""
    sec = _section_bounds(blob, 'turn_res_list')
    if sec is None:
        return []
    off, cnt, end = sec
    out = []
    for k in range(cnt):
        v = struct.unpack_from('<I', blob, off + 4 * k)[0]
        n = ((v >> 13) & 7) + 1
        out.append({'seg': v & 0xFFF, 'direction': (v >> 12) & 1, 'hand': v >> 31,
                    'arms': [(v >> (16 + 3 * j)) & 7 for j in range(min(n, 5))]})
    _check_section_end('turn_res', off + 4 * cnt, end, len(blob))
    return out


def banned_turns(parsed: dict, blob: bytes | None = None) -> list[dict]:
    """Banned manoeuvres of a parsed parcel, as segment paths:
    [{'kind': 'simple'|'multi', 'segs': [from, to, ...], 'node': first
    junction node id, 'side': 0|1}]. U-turns (to == from) are included
    with 'uturn': True. 'side' is the end (0 left, 1 right) at the first
    junction of the 'to' segment for simple bans, of the 'from' segment
    for multi ones.

    simple: a segment's restr_left/restr_right byte, bit j set = entering
    this segment at that end from the junction's slot j is banned (DBAL
    db_succ_restricted()). multi: decode_turn_res() records (needs `blob`),
    followed through the junction slot lists. Ends whose node is in another
    parcel (marker bit set) cannot be resolved locally and are skipped."""
    segs = parsed['segments']
    refs = {nd['node']: nd['refs'] for nd in parsed['nodes']}
    out = []
    for s in segs:
        if not s['has_restr']:
            continue
        for side, mask in (('left', s['restr_left']), ('right', s['restr_right'])):
            if not mask or s['marker'] & (1 if side == 'left' else 2):
                continue
            node = s[side + '_node']
            r = refs.get(node, [])
            for j, (from_seg, _) in enumerate(r):
                if mask >> j & 1:
                    out.append({'kind': 'simple', 'segs': [from_seg, s['seg']], 'node': node,
                                'side': 0 if side == 'left' else 1,
                                'uturn': from_seg == s['seg']})
    if blob is not None:
        for rec in decode_turn_res(blob):
            if rec['seg'] >= len(segs):
                continue
            s = segs[rec['seg']]
            side = 'right' if rec['hand'] else 'left'
            if s['marker'] & (2 if rec['hand'] else 1):
                continue
            node = first = s[side + '_node']
            path = [rec['seg']]
            for a in rec['arms']:
                r = refs.get(node)
                if r is None or a >= len(r):
                    path = None
                    break
                nxt, nside = r[a]
                path.append(nxt)
                far = 'right' if nside == 'left' else 'left'
                if segs[nxt]['marker'] & (2 if far == 'right' else 1):
                    break  # leaves the parcel
                node = segs[nxt][far + '_node']
            if path:
                out.append({'kind': 'multi', 'segs': path, 'node': first,
                            'side': rec['hand'], 'uturn': path[1] == path[0]})
    return out


# ---------------------------------------------------------------------------
# Top-level
# ---------------------------------------------------------------------------
def parse_parcel(blob: bytes) -> dict:
    """Decode one decompressed MP0/MG1..MG4 parcel into all core sections."""
    hdr = read_header(blob)
    t = hdr['table']

    pos_off, pos_cnt = hdr['positions']
    pos = decode_positions(blob, pos_off,
                           _section_size(blob, t, TAB_POSITIONS), pos_cnt)
    exc_off, exc_cnt = hdr['exc_positions']
    exc = decode_positions(blob, exc_off,
                           _section_size(blob, t, TAB_EXC_POSITIONS), exc_cnt)

    seg_off, seg_cnt = hdr['segments']
    segs, segs_tail = decode_segments(blob, seg_off,
                                      _section_size(blob, t, TAB_SEGMENTS),
                                      seg_cnt, hdr['shapes'][1])
    nodes_off, node_cnt = hdr['nodes']
    nodes, node_max = assign_nodes(blob, nodes_off,
                                   _section_size(blob, t, TAB_NODES),
                                   segs)
    shapes = decode_shapes(blob, hdr['shapes'][0], hdr['shapes'][1])

    return {
        'header': hdr,
        'positions': pos,
        'exc_positions': exc,
        'segments': segs,
        'nodes': nodes,
        'node_max': node_max,
        'shapes': shapes,
        'segments_tail': segs_tail,
        'counts': {
            'positions': pos_cnt,
            'exc_positions': exc_cnt,
            'segments': seg_cnt,
            'nodes': node_cnt,
            'shapes': hdr['shapes'][1],
        },
        'addresses': {
            'abs': decode_abs_addr(blob, t),
            'short': decode_short_addr(blob, t),
            'long': decode_long_addr(blob, t),
        },
    }


def node_coord(seg: dict, side: str, positions: list[tuple[int, int]],
               exc_positions: list[tuple[int, int]]) -> tuple[int, int]:
    """Coordinate of a segment endpoint, honoring the left/right marker."""
    if side == 'left':
        idx, marker = seg['left_node'], seg['marker'] & 1
    else:
        idx, marker = seg['right_node'], seg['marker'] & 2
    arr = exc_positions if marker else positions
    return arr[idx]


def build_polylines(parsed: dict) -> list[dict]:
    """Build real road polylines: left + shape deltas + right."""
    out = []
    positions = parsed['positions']
    exc = parsed['exc_positions']
    for seg in parsed['segments']:
        left = node_coord(seg, 'left', positions, exc)
        right = node_coord(seg, 'right', positions, exc)
        pts = [left]
        if seg['hasShape']:
            lon, lat = left
            for dlon, dlat in parsed['shapes'][seg['seg']]:
                lon += dlon
                lat += dlat
                pts.append((lon, lat))
        pts.append(right)
        out.append({
            'seg': seg['seg'],
            'seginfo_index': seg['seginfo_index'],
            'left_node': seg['left_node'],
            'right_node': seg['right_node'],
            'length': seg['length'],
            'points': pts,
            'points_deg': [(lon / 1e5, lat / 1e5) for lon, lat in pts],
        })
    return out


def parcel_bbox(parsed: dict) -> tuple[int, int, int, int] | None:
    """Bounding box of positions (1/100000 degree), or None if empty."""
    pts = parsed['positions']
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


# ---------------------------------------------------------------------------
# Container access (standalone; no pycdlib, no import from the GUI)
# ---------------------------------------------------------------------------
def _is_zlib(b0: int, b1: int) -> bool:
    return (b0 & 0x0F) == 8 and ((b0 * 256 + b1) % 31) == 0


def find_first_tile(path: str, scan_bytes: int = 32 << 20,
                    start: int = 80, window: int = 2 << 20):
    """Find the first (offset, decompressed_len, compressed_len) tile entry."""
    with open(path, 'rb') as f:
        f.seek(start)
        data = f.read(scan_bytes)
    for i in range(len(data) - 1):
        if not _is_zlib(data[i], data[i + 1]):
            continue
        do = zlib.decompressobj()
        try:
            out = do.decompress(data[i:i + window])
        except zlib.error:
            continue
        if not do.eof or not out:
            continue
        consumed = window - len(do.unused_data)
        # reject implausible expansion (same heuristic as the container reader)
        if consumed <= len(out) * 1.3 + 32:
            return start + i, len(out), consumed
    return None


def find_catalog(path: str) -> int:
    """Locate the 8-byte-entry directory table before the first tile."""
    first = find_first_tile(path)
    if first is None:
        raise RuntimeError(f'could not locate first tile in {path}')
    off, declen, complen = first
    pat = TABLE_ENTRY.pack(off, declen, complen)
    with open(path, 'rb') as f:
        f.seek(80)
        region = f.read(off - 80)
    pos = region.find(pat)
    if pos < 0:
        raise RuntimeError(
            f'could not locate directory table in {path} '
            f'(first tile at {off}, declen={declen}, complen={complen})')
    return 80 + pos


def read_catalog(path: str, catalog_offset: int | None = None) -> dict:
    """Read the flat directory table; returns entries + table offset."""
    if catalog_offset is None:
        catalog_offset = find_catalog(path)
    with open(path, 'rb') as f:
        f.seek(catalog_offset)
        first = f.read(8)
        if len(first) != 8:
            raise RuntimeError('truncated catalog')
        first_off = TABLE_ENTRY.unpack(first)[0]
        if first_off <= catalog_offset:
            raise RuntimeError('bad first tile offset')
        count = (first_off - catalog_offset) // 8
        f.seek(catalog_offset)
        raw = f.read(count * 8)
    entries = [TABLE_ENTRY.unpack_from(raw, 8 * i) for i in range(count)]
    return {'table_offset': catalog_offset, 'entries': entries,
            'num_tiles': count, 'table_end': first_off}


def read_parcel_blob(path: str, index: int,
                     catalog_offset: int | None = None,
                     catalog: dict | None = None) -> bytes:
    """Decompress one tile by index (physical order, 0-based)."""
    if catalog is None:
        catalog = read_catalog(path, catalog_offset)
    off, declen, complen = catalog['entries'][index]
    with open(path, 'rb') as f:
        f.seek(off)
        raw = f.read(complen)
    blob = zlib.decompress(raw)
    if len(blob) != declen:
        raise RuntimeError(f'tile {index}: declen {declen} != {len(blob)}')
    return blob


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description='Decode the real sections of one MP0/MG tile/parcel.')
    ap.add_argument('--file', help='eeuz.mp0 / eeuz.mg1..mg4')
    ap.add_argument('--layer', type=int, choices=sorted(LAYER_CATALOGS),
                    help='use the reference disc path/offset for this layer')
    ap.add_argument('--index', type=int, default=0, help='tile index')
    ap.add_argument('--catalog-offset', type=lambda x: int(x, 0),
                    help='directory table offset (hex ok); default: auto')
    ap.add_argument('--fixture', help='read an already decompressed blob')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--polylines', action='store_true')
    ap.add_argument('--sections', action='store_true')
    args = ap.parse_args(argv)

    if args.fixture:
        blob = open(args.fixture, 'rb').read()
        path = args.fixture
    else:
        path = args.file
        if not path and args.layer is not None:
            path = LAYER_CATALOGS[args.layer][0]
        if not path:
            ap.error('need --file/--layer or --fixture')
        cat_off = args.catalog_offset
        if cat_off is None and args.layer is not None:
            cat_off = LAYER_CATALOGS[args.layer][1]
        blob = read_parcel_blob(path, args.index, cat_off)

    parsed = parse_parcel(blob)
    polys = build_polylines(parsed)
    info = {
        'path': path,
        'bytes': len(blob),
        'header_size': parsed['header']['header_size'],
        'counts': parsed['counts'],
        'bbox': parcel_bbox(parsed),
        'node_max': parsed['node_max'],
        'address_counts': {k: len(v)
                           for k, v in parsed['addresses'].items()},
        'polylines': len(polys),
    }
    if args.json:
        out = dict(info)
        if args.sections:
            out['sections'] = parsed['header']['table']
        if args.polylines:
            out['polylines'] = polys
        json.dump(out, sys.stdout, indent=2)
        sys.stdout.write('\n')
        return 0

    print(f'{path}: {len(blob)} bytes, header {parsed["header"]["header_size"]}')
    c = parsed['counts']
    print(f'  positions {c["positions"]}, exc {c["exc_positions"]}, '
          f'nodes {c["nodes"]} (max id {parsed["node_max"]}), '
          f'segments {c["segments"]}, shapes {c["shapes"]}')
    print(f'  bbox {parcel_bbox(parsed)} (1/100000 deg)')
    print(f'  addresses: abs {len(parsed["addresses"]["abs"])}, '
          f'short {len(parsed["addresses"]["short"])}, '
          f'long {len(parsed["addresses"]["long"])}')
    if args.sections:
        print('  section table (offset, count):')
        for i, (off, cnt) in enumerate(parsed['header']['table']):
            print(f'    {i:2d}: {off:8d} {cnt:8d}')
    if args.polylines:
        for p in polys:
            pts = p['points_deg']
            print(f'  seg {p["seg"]:5d} si={p["seginfo_index"]:7d} '
                  f'len={p["length"]:9d} pts={len(pts):4d} '
                  f'first={pts[0]} last={pts[-1]}')
    return 0


if __name__ == '__main__':
    raise SystemExit(_main())
