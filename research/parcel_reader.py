"""
parcel_reader.py -- reads the inside of an `eeuz.mp0` / `eeuz.mg1`..`mg4`
map tile (a "parcel", after zlib decompression): the section header, the
road geometry (positions, segments, nodes, shapes), address lists, and the
attribute sections (speed limits, time restrictions, signposts, traffic
signs, overtaking, z-levels, lanes, turn restrictions).

The format is described on the project wiki: "Parcel Core Sections",
"Parcel Header (pcl_offs)" and the pages linked from them. Coordinates are
in 1/100000 degree throughout.

Command line:
    py research/parcel_reader.py --file EEUZ.MP0 --index 170360 --sections --polylines
"""
from __future__ import annotations  # noqa: F404
import argparse, json, os, struct, sys, zlib  # noqa: E401
from typing import Iterable, Iterator, Sequence  # noqa: F401

# The first 17 (offset, count) pairs of the parcel header, and where the
# core sections sit among them.
HEADER_ENTRIES = 17   # (offset, count) pairs at the start of the header
(TAB_POSITIONS, TAB_EXC_POSITIONS, TAB_NODES, TAB_SEGMENTS,
 TAB_ABS_ADDR, TAB_SHORT_ADDR, TAB_LONG_ADDR, TAB_SHAPES) = (0, 2, 4, 5, 7, 8, 9, 16)

# Directory table offsets of the five road layers on the reference disc;
# find_catalog() locates them on any disc.
LAYER_CATALOGS = dict(enumerate(zip(
    ('DB/EEUZ.MP0', 'DB/EEUZ.MG1', 'DB/EEUZ.MG2', 'DB/EEUZ.MG3', 'DB/EEUZ.MG4'),
    (0x26CF63, 0x0CD9F3, 0x06EDFA, 0x036E0B, 0x0156F6))))

# A directory record: tile file offset, decompressed and compressed size.
TABLE_ENTRY = struct.Struct('<IHH')

# Segment `length` is in feet (matches the polyline length x 3.2808 on all
# layers).
FEET_PER_METRE = 3.28084

_PAIR = struct.Struct('<HH')


def u32(x: int) -> int:  # noqa: D103
    """`x` as an unsigned 32-bit value."""
    return x % 0x100000000


# ===== header and section table =====
def read_header(blob: bytes) -> dict:  # noqa: C901
    """The first HEADER_ENTRIES (offset, count) pairs of the parcel header
    ('table') and the five core sections picked out of them."""
    need = HEADER_ENTRIES * _PAIR.size
    if len(blob) < need:
        raise ValueError('a parcel needs %d header bytes, got %d' % (need, len(blob)))
    pairs = [_PAIR.unpack_from(blob, k * _PAIR.size) for k in range(HEADER_ENTRIES)]
    size = pairs[TAB_POSITIONS][0]          # positions come right after the header
    if not need <= size <= len(blob):
        raise ValueError(f'implausible parcel header size {size}')
    out = {'header_size': size, 'table': pairs}
    for key, k in (('positions', TAB_POSITIONS), ('exc_positions', TAB_EXC_POSITIONS),
                   ('nodes', TAB_NODES), ('segments', TAB_SEGMENTS), ('shapes', TAB_SHAPES)):
        out[key] = pairs[k]
    return out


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
        raise ValueError('a parcel needs %d header bytes, got %d' % (PCL_OFFS_SIZE, len(blob)))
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


def _section_size(blob: bytes, table: Sequence[tuple],
                  index: int) -> int:
    """Bytes of section `index` of `table`: up to the next section that
    starts after it, looking at every non-empty section of the whole header
    (the order in the blob is not the header order), else to the end."""
    start = table[index][0]
    if len(blob) >= PCL_OFFS_SIZE:
        starts = [o for _, o, _ in section_offsets(blob)]
    else:
        starts = [o for o, n in table[:HEADER_ENTRIES] if n]
    end = min((o for o in starts if o > start), default=len(blob))
    return end - start


# ===== core sections =====
def decode_positions(blob: bytes, offset: int, size: int, count: int) -> list[tuple[int, int]]:
    """A positions (or exc_positions) section: blocks of `u16 n`, an i32
    (lon, lat) anchor and n cumulative i16 (dlon, dlat) steps; `count`
    points in all."""
    pts: list[tuple[int, int]] = []
    p, stop = offset, offset + size
    while len(pts) < count and p + 10 <= stop:
        n, lon, lat = struct.unpack_from('<Hii', blob, p)
        p += 10
        pts.append((lon, lat))
        steps = min(n, (stop - p) // 4)
        for dlon, dlat in struct.iter_unpack('<hh', blob[p:p + 4 * steps]):
            lon += dlon
            lat += dlat
            pts.append((lon, lat))
        p += 4 * steps
        if steps < n:
            break
    return pts[:count]


def decode_segments(blob: bytes, offset: int, size: int, count: int,
                    shape_count: int = 0) -> tuple[list[dict], bytes]:
    """The segment records (eeu.mod seginfo0 layout: marker bits for the
    two ends, turn-restriction bit, extension bytes of the seginfo index,
    optional restriction bytes and end node ids, u24 length + one byte).
    Returns the segments and any bytes left in the section after them."""
    segs: list[dict] = []
    p, stop = offset, offset + size
    for k in range(count):
        if p >= stop:
            break
        info = blob[p]
        p += 1
        idx = info >> 5
        for e in range((info >> 3) & 3):
            idx |= blob[p] << (3 + 8 * e)
            p += 1
        seg = {'seg': k, 'seginfo_index': idx, 'marker': info & 3,
               'has_left': bool(info & 1), 'has_right': bool(info & 2), 'has_restr': bool(info & 4),
               'restr_left': 0, 'restr_right': 0, 'left_node': 0, 'right_node': 0}
        if info & 4:
            seg['restr_left'], seg['restr_right'] = blob[p], blob[p + 1]
            p += 2
        if info & 1:
            seg['left_node'] = struct.unpack_from('<H', blob, p)[0]
            p += 2
        if info & 2:
            seg['right_node'] = struct.unpack_from('<H', blob, p)[0]
            p += 2
        seg['length'] = int.from_bytes(blob[p:p + 3], 'little')
        p += 4
        seg['hasShape'] = k < shape_count
        segs.append(seg)
    return segs, bytes(blob[p:stop])


def assign_nodes(blob: bytes, offset: int, size: int, segments: list[dict]) -> tuple[list[dict], int]:
    """Walk the nodes section: each node lists the segments meeting there
    and which end of each (`hands` bit set = right end); the segment's node
    id for that end is set to the node. Short records (up to 4 slots) take
    10 bytes and one node id, long ones 20 bytes and two. Returns the nodes
    and the node id after the last one."""
    nodes: list[dict] = []
    p, stop = offset, offset + size
    nid = 0
    while p + 10 <= stop:
        info = blob[p]
        n = info & 0x0F
        wide = n > 4
        if wide:
            if p + 20 > stop:
                break
            hands, meta, first, width, ids = blob[p + 1], blob[p + 2], p + 4, 20, 2
        else:
            hands, meta, first, width, ids = info >> 4, blob[p + 1], p + 2, 10, 1
        refs = []
        for slot in range(min(n, 8)):
            si = struct.unpack_from('<H', blob, first + 2 * slot)[0] & 0x0FFF
            end = 'right' if hands >> slot & 1 else 'left'
            refs.append((si, end))
            if si < len(segments):
                segments[si][end + '_node'] = nid
        nodes.append({'node': nid, 'count': n, 'hands': hands, 'rank': meta & 7, 'depth': meta >> 3,
                      'refs': refs, 'long': wide})
        nid += ids
        p += width
    return nodes, nid


def decode_shapes(blob: bytes, offset: int,
                  count: int) -> list[list[tuple[int, int]]]:
    """The shapes section: count + 1 u16 bounds (relative to the section,
    low bit masked), then shape i = the i16 (dlon, dlat) pairs between
    bounds i and i + 1."""
    if count <= 0:
        return []
    marks = struct.unpack_from('<%dH' % (count + 1), blob, offset)
    shapes = []
    for a, b in zip(marks, marks[1:]):
        lo, hi = offset + (a & ~1), offset + (b & ~1)
        shapes.append(list(struct.iter_unpack('<hh', blob[lo:hi])) if hi > lo else [])
    return shapes  # one list per shape


def _address_records(blob: bytes, table: Sequence[tuple], index: int, width: int,
                     limit: int | None):
    """(record start, record bytes) of a fixed-width address list."""
    start, n = table[index]
    if not n:
        return
    if limit is not None:
        n = min(n, limit)
    n = min(n, _section_size(blob, table, index) // width)
    for k in range(n):
        yield blob[start + k * width:start + (k + 1) * width]


def decode_abs_addr(blob: bytes, table: Sequence[tuple], limit: int | None = None) -> list[dict]:
    """abs_addr: 7-byte records, u16 segment, u8 name info, u32 eeu.rd road id."""
    return [dict(zip(('seg', 'name_info', 'road_id'), struct.unpack('<HBI', r)))
            for r in _address_records(blob, table, TAB_ABS_ADDR, 7, limit)]


def decode_short_addr(blob: bytes, table: Sequence[tuple], limit: int | None = None) -> list[dict]:
    """short_addr: 11-byte records, the abs_addr fields then a house-number
    range: u8 flags (bit 6 is the count's ninth bit), u8 count, u16 first
    number."""
    out = []
    for r in _address_records(blob, table, TAB_SHORT_ADDR, 11, limit):
        seg, ni, rid, flags, cnt, base = struct.unpack('<HBIBBH', r)
        out.append({'seg': seg, 'name_info': ni, 'road_id': rid, 'flags': flags,
                    'number': base, 'count': cnt | (flags & 0x40) << 2})
    return out


def decode_long_addr(blob: bytes, table: Sequence[tuple], limit: int | None = None) -> list[dict]:
    """long_addr: 13-byte records, the abs_addr fields then u8 flags, u8 high
    byte of the first number, u16 its low word, u16 count (as c / d / ext)."""
    out = []
    for r in _address_records(blob, table, TAB_LONG_ADDR, 13, limit):
        seg, ni, rid, flags, ext, c, d = struct.unpack('<HBIBBHH', r)
        out.append(dict(seg=seg, name_info=ni, road_id=rid, flags=flags, ext=ext, c=c, d=d,
                        number=c | (ext << 16) | ((flags & 0x30) << 20)))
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
        if count > 4:                   # a long node: 20 bytes, two ids
            if end - pos < 20:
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


# ===== whole parcel, polylines, files =====
def parse_parcel(blob: bytes) -> dict:  # noqa: C901
    """Every core section of one decompressed parcel: header, positions,
    exc_positions, segments with
    their end nodes, nodes, shapes, the bytes after the segment records,
    the header counts and the three address lists."""
    hdr, tab = read_header(blob), None
    tab = hdr['table']

    def size(k):
        return _section_size(blob, tab, k)
    (p_off, p_cnt), (x_off, x_cnt) = tab[TAB_POSITIONS], tab[TAB_EXC_POSITIONS]
    (n_off, n_cnt), (s_off, s_cnt), (sh_off, sh_cnt) = tab[TAB_NODES], tab[TAB_SEGMENTS], tab[TAB_SHAPES]
    segs, tail = decode_segments(blob, s_off, size(TAB_SEGMENTS) if s_cnt else 0, s_cnt, sh_cnt)
    nodes, node_max = assign_nodes(blob, n_off, size(TAB_NODES) if n_cnt else 0, segs)
    return dict(
        header=hdr,
        positions=decode_positions(blob, p_off, size(TAB_POSITIONS) if p_cnt else 0, p_cnt),
        exc_positions=decode_positions(blob, x_off, size(TAB_EXC_POSITIONS) if x_cnt else 0, x_cnt),
        segments=segs, nodes=nodes, node_max=node_max,
        shapes=decode_shapes(blob, sh_off, sh_cnt),
        segments_tail=tail,
        counts=dict(positions=p_cnt, exc_positions=x_cnt, segments=s_cnt, nodes=n_cnt, shapes=sh_cnt),
        addresses=dict(abs=decode_abs_addr(blob, tab), short=decode_short_addr(blob, tab),
                       long=decode_long_addr(blob, tab)),
    )


def node_coord(seg: dict, side: str, positions: list[tuple[int, int]], exc_positions: list[tuple[int, int]]
               ) -> tuple[int, int]:
    """The coordinate of a segment's 'left' or 'right' end: from
    exc_positions when that end's marker bit is set, else positions."""
    bit = 1 if side == 'left' else 2
    pool = exc_positions if seg['marker'] & bit else positions
    return pool[seg[side + '_node']]


def build_polylines(parsed: dict) -> list[dict]:  # noqa: C901
    """One polyline per segment: its left end, the cumulative shape steps
    (segments with a shape), its right end; in map units and degrees.
    Segments whose ends don't resolve are left out."""
    pos, exc, shapes = parsed['positions'], parsed['exc_positions'], parsed['shapes']
    lines = []
    for s in parsed['segments']:
        try:
            a = node_coord(s, 'left', pos, exc)
            b = node_coord(s, 'right', pos, exc)
        except (IndexError, TypeError):
            continue
        pts = [a]
        if s['hasShape'] and s['seg'] < len(shapes):
            lon, lat = a
            for dlon, dlat in shapes[s['seg']]:
                lon += dlon
                lat += dlat
                pts += [(lon, lat)]
        pts.append(b)
        lines.append({'seg': s['seg'], 'seginfo_index': s['seginfo_index'],
                      'left_node': s['left_node'], 'right_node': s['right_node'], 'length': s['length'],
                      'points': pts, 'points_deg': [(x / 1e5, y / 1e5) for x, y in pts]})
    return lines


def parcel_bbox(parsed: dict) -> tuple[int, int, int, int] | None:  # noqa: D401
    """(min lon, min lat, max lon, max lat) of the parcel's positions."""
    if not parsed['positions']:
        return None
    xs, ys = zip(*parsed['positions'])
    return (min(xs), min(ys), max(xs), max(ys))


def _is_zlib(b0: int, b1: int) -> bool:  # noqa: D401
    """A zlib stream header: deflate method, and the 16-bit header a
    multiple of 31."""
    return (b0 & 0x0F) == 8 and (b0 >> 4) <= 7 and ((b0 << 8) | b1) % 31 == 0


def _zlib_tile_at(data: bytes, at: int):
    """(decompressed size, compressed size) of a complete zlib stream at
    data[at:], or None."""
    d = zlib.decompressobj()
    try:
        out = d.decompress(data[at:at + 0x20000], 0x10000)
    except zlib.error:  # not a stream here
        return None
    if not d.eof or not out:
        return None
    used = len(data[at:at + 0x20000]) - len(d.unused_data)
    return len(out), used


def find_first_tile(path: str, scan_bytes: int = 32 << 20, start: int = 80,
                    window: int = 2 << 20):
    """(offset, decompressed size, compressed size) of the first tile of a
    MAP_COMPRESSED file: the first complete zlib stream after the
    directory that another stream follows directly."""
    with open(path, mode='rb') as f:
        pos = start
        limit = start + scan_bytes
        while pos < limit:
            f.seek(pos)
            data = f.read(window + 0x20000)
            if len(data) < 2:
                break
            for i in range(min(window, len(data) - 1)):
                if not _is_zlib(*data[i:i + 2]):
                    continue
                got = _zlib_tile_at(data, i)
                if got is None:
                    continue
                nxt = i + got[1]
                if nxt + 1 < len(data) and _is_zlib(data[nxt], data[nxt + 1]) and _zlib_tile_at(data, nxt):
                    return pos + i, got[0], got[1]
            pos += window
    raise ValueError(f'no tile found in {path}')


def find_catalog(path: str) -> int:  # noqa: C901
    """The file offset of the directory table: the 8-byte records that end
    where the first tile starts, the first of them pointing at it and each
    next one at the end of the previous tile."""
    first, _, _ = find_first_tile(path)
    with open(path, mode='rb') as f:
        head = f.read(first)
    key = struct.pack('<I', first)
    at = head.find(key)
    while at != -1:
        if (first - at) % TABLE_ENTRY.size == 0:
            n = (first - at) // TABLE_ENTRY.size
            ok = True
            off_prev = None
            for k in range(min(n, 64)):
                off, _dl, cl = TABLE_ENTRY.unpack_from(head, at + k * TABLE_ENTRY.size)
                if off_prev is not None and off != off_prev:
                    ok = False
                    break
                off_prev = off + cl
            if ok:
                return at
        at = head.find(key, at + 1)
    raise ValueError(f'no directory table found in {path}')


def read_catalog(path: str, catalog_offset: int | None = None) -> dict:  # noqa: D401
    """The directory table: {'table_offset', 'entries' [(offset,
    decompressed size, compressed size)], 'num_tiles', 'table_end' (the
    first tile's offset)}."""
    at = find_catalog(path) if catalog_offset is None else catalog_offset
    with open(path, mode='rb') as f:
        f.seek(at)
        first = TABLE_ENTRY.unpack(f.read(TABLE_ENTRY.size))
        n = (first[0] - at) // TABLE_ENTRY.size
        f.seek(at)
        raw = f.read(n * TABLE_ENTRY.size)
    entries = list(TABLE_ENTRY.iter_unpack(raw))
    return {'table_offset': at, 'entries': entries, 'num_tiles': len(entries), 'table_end': first[0]}


def read_parcel_blob(path: str, index: int, catalog_offset: int | None = None, catalog: dict | None = None
                     ) -> bytes:
    """Tile `index` of a MAP_COMPRESSED file, decompressed."""
    cat = catalog if catalog is not None else read_catalog(path, catalog_offset)
    off, _dl, cl = cat['entries'][index]
    with open(path, mode='rb') as f:
        f.seek(off)
        return zlib.decompress(f.read(cl))


def _main(argv=None) -> int:  # noqa: C901
    ap = argparse.ArgumentParser(description='Decode the sections of one MP0/MG tile (parcel).')
    ap.add_argument('--file', help='a road layer file (eeuz.mp0, eeuz.mg1 .. mg4)')
    ap.add_argument('--layer', type=int, choices=range(5), help="the reference disc's path and table for a layer")
    ap.add_argument('--index', type=int, default=0, help='which tile (directory index)')
    ap.add_argument('--catalog-offset', type=lambda v: int(v, 0), help='directory table offset (hex ok); default: found')
    ap.add_argument('--fixture', help='an already decompressed tile')
    ap.add_argument('--json', action='store_true', help='print the result as JSON')
    ap.add_argument('--polylines', action='store_true', help='list the segment polylines')
    ap.add_argument('--sections', action='store_true', help='list the header sections')
    a = ap.parse_args(argv)
    if a.fixture:
        blob = open(a.fixture, 'rb').read()
    else:
        path, off = a.file, a.catalog_offset
        if a.layer is not None:
            path = path or LAYER_CATALOGS[a.layer][0]
            off = off if off is not None else LAYER_CATALOGS[a.layer][1]
        if not path:
            ap.error('--file, --layer or --fixture is needed')
        blob = read_parcel_blob(path, a.index, off)
    p = parse_parcel(blob)
    lines = build_polylines(p)
    if a.json:
        print(json.dumps({'counts': p['counts'], 'bbox': parcel_bbox(p),
                          'polylines': [l['points'] for l in lines] if a.polylines else len(lines)}))
        return 0
    print('parcel: %d bytes, counts %s, bbox %s' % (len(blob), p['counts'], parcel_bbox(p)))
    if a.sections:
        for name, off, cnt in section_offsets(blob):
            print('  %-36s offset %6d  count %d' % (name, off, cnt))
    if a.polylines:
        for l in lines:
            print('  seg %4d  %d points  %s' % (l['seg'], len(l['points']), l['points_deg']))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
