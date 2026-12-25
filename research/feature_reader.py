"""Reader for eeuz.fea (FEATURE_COMPRESSED): the background map -- seas,
lakes, rivers, forests, parks, built-up areas, islands, airports,
borders, railways -- plus their multi-language names.

Format write-up: GitHub wiki page "eeuz-fea-Map-Features".

Usage:
    fea = FeaFile(path_or_iso_ref)
    li = fea.layer_for_bbox(lon0, lat0, lon1, lat1)
    for feat in fea.features_in_bbox(li, lon0, lat0, lon1, lat1):
        feat.type, feat.names, feat.lon, feat.lat, feat.label
"""

import collections
import struct
import zlib

import numpy as np

HEADER_MAGIC = b"(*$SIEMENS&^)\x00\x00\x00"
LAYER_COUNT_OFFSET = 0x58
LAYER_TABLE_OFFSET = 0x64
LAYER_RECORD_SIZE = 84
COORD_UNIT = 1e-5          # map units are 1/100000 degree
NULL_POINT = -0x8000       # int16 "no point" marker (labelPoint/centrePoint)

# FeatureDataHeader.category -- selects the attribute layout.
CAT_LINE, CAT_POLY, CAT_POINT, CAT_ROAD, CAT_LABEL = 1, 2, 4, 8, 16

# FeatureDataHeader.type, named from the features' own names/geography and
# (unnamed 2xx areas) the POI categories that fall inside them.
FEATURE_TYPES = {
    10: "national/nature park",
    11: "land",
    12: "regional park",
    14: "forest",
    35: "built-up area",
    55: "park",
    75: "lake",
    80: "harbour/bay",
    90: "river",
    95: "watercourse",
    110: "island",
    125: "sea",
    150: "airport",
    155: "airport",
    183: "border",
    190: "road",
    195: "road number",
    200: "railway",
    201: "hospital",
    202: "parking area",
    203: "parking garage",
    204: "golf course",
    206: "shopping centre",
    207: "commercial/industrial area",
    208: "university/school",
    210: "sports complex",
    211: "cemetery",
    214: "beach",
}

FeaLayer = collections.namedtuple(
    "FeaLayer", "min_lon min_lat max_lon max_lat parcel_w parcel_h cnt_x cnt_y "
                "norm_x norm_y fea_type scales dir_offset")

Feature = collections.namedtuple(
    "Feature", "category type style scale_flags priority dimension names lon lat parts label attr")
Feature.__doc__ = """One decoded feature. `lon`/`lat` are float64 degree arrays
(one entry per point), `parts` the [(start, stop), ...] index ranges of its
separate pieces (each a polygon ring or polyline), `label` a (lon, lat)
tuple or None, `names` a list of (language_index, text), `attr` the raw
attribute bytes."""

# Road-number labels (category 16, type 195): attr = [label_type,
# rank (bits 0-1), 0, vcountryID (eeu.ctr index)]; label_type bits 2-4 are
# the route class below, bits 5-7 an importance group (1-4, higher shows
# on coarser layers). Their points are candidate label positions.
ROUTE_CLASSES = {1: "E-road", 2: "motorway", 3: "national", 4: "regional", 5: "local"}


def route_label_info(feat):
    """(route_class, importance_group, country_index) of a road-number
    label Feature, or None for any other feature."""
    if feat.category != CAT_LABEL or len(feat.attr) < 4:
        return None
    t = feat.attr[0]
    return (t >> 2) & 7, t >> 5, feat.attr[3]


def _read(path, offset, length):
    if hasattr(path, "image_path") and hasattr(path, "offset"):
        with open(path.image_path, "rb") as f:
            f.seek(path.offset + offset)
            return f.read(length)
    with open(path, "rb") as f:
        f.seek(offset)
        return f.read(length)


def read_layers(path):
    """The MapHeader table: one FeaLayer per detail level, finest first."""
    head = _read(path, 0, 0x400)
    if head[:16] != HEADER_MAGIC:
        raise ValueError("not a Siemens map database file")
    count = struct.unpack_from(">I", head, LAYER_COUNT_OFFSET)[0]
    layers = []
    for i in range(count):
        v = struct.unpack_from(">21i", head, LAYER_TABLE_OFFSET + LAYER_RECORD_SIZE * i)
        layers.append(FeaLayer(*v[0:11], tuple(v[12:12 + v[11]]), v[20]))
    return layers


def split_names(blob):
    """Name block -> [(language_index, text), ...]; each entry is
    [u8 language][u8 byte length][UTF-8 text]."""
    out = []
    p = 0
    while p + 2 <= len(blob):
        n = blob[p + 1]
        out.append((blob[p], blob[p + 2:p + 2 + n].decode("utf-8", "replace")))
        p += 2 + n
    return out


def decode_parcel(blob):
    """Raw features of one decompressed parcel: a list of
    (category, type, style, scale_flags, attribute_bytes, name_bytes,
    points) with `points` the int16 (n, 2) delta chain as stored.
    Raises ValueError if the records do not end exactly at the blob end."""
    count = struct.unpack_from(">I", blob, 0)[0]
    p = 4
    out = []
    for _ in range(count):
        cat, typ, style, scale_flags, len_att, _n_names, len_names, n_pts = \
            struct.unpack_from(">6BHI", blob, p)
        p += 12
        att = blob[p:p + len_att]
        p += len_att
        names = blob[p:p + len_names]
        p += len_names
        if p + 4 * n_pts > len(blob):
            raise ValueError("point list runs past the parcel end")
        pts = np.frombuffer(blob, ">i2", n_pts * 2, p).reshape(n_pts, 2)
        p += 4 * n_pts
        out.append((cat, typ, style, scale_flags, att, names, pts))
    if p != len(blob):
        raise ValueError("parcel has %d trailing bytes" % (len(blob) - p))
    return out


def accumulate(points):
    """Cumulative int16 sums (wrapping, like the head unit's 16-bit
    accumulators) of a delta chain whose first entry is absolute."""
    c = np.cumsum(points.astype(np.int64), axis=0)
    return (c + 0x8000) % 0x10000 - 0x8000


def split_parts(points):
    """(coords, parts) for a delta chain: a (0, 0) delta after the first
    point ends one piece and the next delta moves (undrawn) to the start of
    the following one. `coords` are the accumulated points without those
    markers, `parts` the [(start, stop), ...] ranges of the pieces."""
    c = accumulate(points)
    if len(points) < 2:
        return c, [(0, len(c))] if len(c) else []
    marks = np.flatnonzero((points[1:, 0] == 0) & (points[1:, 1] == 0)) + 1
    if not len(marks):
        return c, [(0, len(c))]
    keep = np.ones(len(c), bool)
    keep[marks] = False
    bounds = [0] + (marks - np.arange(len(marks))).tolist() + [int(keep.sum())]
    parts = [(a, b) for a, b in zip(bounds[:-1], bounds[1:]) if b > a]
    return c[keep], parts


def polygon_contains(feat, lon, lat):
    """True if the degree point lies inside any piece of a polygon Feature
    (even-odd rule per piece)."""
    for a, b in feat.parts:
        if b - a < 3:
            continue
        x, y = feat.lon[a:b], feat.lat[a:b]
        if not (x.min() <= lon <= x.max() and y.min() <= lat <= y.max()):
            continue
        xj, yj = np.roll(x, 1), np.roll(y, 1)
        cross = (y > lat) != (yj > lat)
        with np.errstate(divide="ignore", invalid="ignore"):
            xint = x + (lat - y) * (xj - x) / (yj - y)
        if np.count_nonzero(cross & (lon < xint)) % 2:
            return True
    return False


class FeaFile:
    """Random access to eeuz.fea's per-layer parcel grids. `path` may be a
    filesystem path or an rns510_iso.IsoFileRef."""

    def __init__(self, path):
        self.path = path
        self.layers = read_layers(path)
        self._dirs = {}

    def directory(self, li):
        """(cnt_x * cnt_y, 3) uint32 array of (offset, byteCnt, byteCntZip),
        row-major from the south-west cell."""
        if li not in self._dirs:
            L = self.layers[li]
            n = L.cnt_x * L.cnt_y
            raw = _read(self.path, L.dir_offset, n * 12)
            self._dirs[li] = np.frombuffer(raw, ">u4").reshape(n, 3)
        return self._dirs[li]

    def cell_range(self, li, lon0, lat0, lon1, lat1):
        """Inclusive (ix0, iy0, ix1, iy1) of the cells a degree bbox touches,
        clipped to the grid; None if it misses the grid."""
        L = self.layers[li]
        ix0 = int((lon0 / COORD_UNIT - L.min_lon) // L.parcel_w)
        ix1 = int((lon1 / COORD_UNIT - L.min_lon) // L.parcel_w)
        iy0 = int((lat0 / COORD_UNIT - L.min_lat) // L.parcel_h)
        iy1 = int((lat1 / COORD_UNIT - L.min_lat) // L.parcel_h)
        ix0, iy0 = max(ix0, 0), max(iy0, 0)
        ix1, iy1 = min(ix1, L.cnt_x - 1), min(iy1, L.cnt_y - 1)
        if ix0 > ix1 or iy0 > iy1:
            return None
        return ix0, iy0, ix1, iy1

    def layer_for_bbox(self, lon0, lat0, lon1, lat1, max_cells=64):
        """Finest layer whose grid covers the bbox in at most `max_cells`
        parcels (the coarsest layer if none does)."""
        for li in range(len(self.layers)):
            r = self.cell_range(li, lon0, lat0, lon1, lat1)
            if r is None or (r[2] - r[0] + 1) * (r[3] - r[1] + 1) <= max_cells:
                return li
        return len(self.layers) - 1

    def parcel_blob(self, li, ix, iy):
        """Decompressed bytes of one parcel, or b"" for an empty cell.
        Parcels whose byteCntZip equals byteCnt are stored uncompressed."""
        L = self.layers[li]
        off, cnt, cnt_zip = (int(v) for v in self.directory(li)[iy * L.cnt_x + ix])
        if cnt_zip == 0:
            return b""
        raw = _read(self.path, off, cnt_zip)
        return raw if cnt_zip == cnt else zlib.decompress(raw)

    def parcel_features(self, li, ix, iy):
        """Decoded Feature list of one parcel, in absolute degrees."""
        blob = self.parcel_blob(li, ix, iy)
        if not blob:
            return []
        L = self.layers[li]
        cx = L.min_lon + ix * L.parcel_w + L.parcel_w / 2
        cy = L.min_lat + iy * L.parcel_h + L.parcel_h / 2
        sx = L.parcel_w / L.norm_x
        sy = L.parcel_h / L.norm_y

        def to_deg(x, y):
            return (cx + x * sx) * COORD_UNIT, (cy + y * sy) * COORD_UNIT

        out = []
        for cat, typ, style, scale_flags, att, names, pts in decode_parcel(blob):
            c, parts = split_parts(pts)
            lon, lat = to_deg(c[:, 0], c[:, 1])
            priority = att[0] if att else None
            dimension = att[1] if len(att) > 1 else None
            label = None
            if cat in (CAT_LINE, CAT_POLY) and len(att) >= 6:
                x, y = struct.unpack_from(">hh", att, 2)
                if x != NULL_POINT and y != NULL_POINT:
                    label = to_deg(x, y)
            out.append(Feature(cat, typ, style, scale_flags, priority, dimension,
                               split_names(names), lon, lat, parts, label, bytes(att)))
        return out

    def areas_at(self, lon, lat, li=0):
        """Polygon features of layer `li` containing the degree point, in
        file order."""
        r = self.cell_range(li, lon, lat, lon, lat)
        if r is None:
            return []
        return [f for f in self.parcel_features(li, r[0], r[1])
                if f.category == CAT_POLY and polygon_contains(f, lon, lat)]

    def features_in_bbox(self, li, lon0, lat0, lon1, lat1):
        """Every feature of every parcel the degree bbox touches."""
        r = self.cell_range(li, lon0, lat0, lon1, lat1)
        if r is None:
            return []
        out = []
        for iy in range(r[1], r[3] + 1):
            for ix in range(r[0], r[2] + 1):
                out.extend(self.parcel_features(li, ix, iy))
        return out
