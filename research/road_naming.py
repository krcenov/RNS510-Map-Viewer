"""
road_naming.py -- joins decoded MAP_COMPRESSED tile geometry
(map_compressed_reader.decode_features()) to real road names from eeu.rd, by
coordinate match. This is the piece that turns an unlabeled rendered
polyline into "these vertices are DC158, these are STADION, ..." for a
viewer to display.

============================================================================
Why this works at all
============================================================================
Prior sessions established (README §3.6) that tile vertices are frequently
BIT-EXACT matches to eeu.rd's own int32 coordinate fields -- both files
store the same underlying road-network points, just in different
containers (a compact polyline chain for rendering vs. a named point
catalog for search/routing). decode_features() computes each vertex by
integer delta-accumulation from an integer anchor, THEN divides by 100000
once at the very end to produce a float -- so round(lon*100000) reliably
recovers the exact original int32 for a genuine on-road vertex (no
compounding float error from repeated divide/multiply). This module
exploits that: build an index of every eeu.rd (lon_i, lat_i) int32 pair in
a bounding area, then for each tile vertex do an O(1) exact-dict lookup on
round(lon*100000), round(lat*100000).

============================================================================
Two-tier matching strategy
============================================================================
1. EXACT (gold standard, matches this project's established validation
   bar): dict lookup on the bit-exact (lon_i, lat_i) int32 pair. This is
   what the README's "10 distinct named roads in one 392-point chain"
   validation used.
2. NEAREST-WITHIN-TOLERANCE (fallback, ~50-100m default): eeu.rd does not
   contain every shape point of every road (it looks like a name+anchor
   catalog, not a full shape-point store -- most roads have far fewer
   `.rd` records than tile polyline vertices), so many real, correctly
   decoded vertices will have NO exact match at all. A small-radius nearest
   lookup via a degree-binned grid catches vertices that are genuinely on
   a named road but not one of `.rd`'s own sampled points.

A single decoded feature can legitimately pass through several different
named roads in sequence (already documented and validated in README §3.6 --
the Iasi 392-point chain example). This module reflects that directly: it
returns a list of contiguous VERTEX RANGES, each with whatever name (or
None) was found for that stretch, rather than forcing one name per feature.

============================================================================
Known limitations (read before using in a viewer)
============================================================================
- eeu.rd is NOT globally spatially sorted (per README §3), so there is no
  way to query "$records near (lon,lat)" faster than a scan without a
  persistent index. `build_rd_index()` does a single bounding-box-filtered
  scan (see its docstring for measured timing) -- fine for "build once for
  the currently-visible map area", NOT fine to call per-frame during pan/
  zoom. A future session could cache a global grid index to disk (e.g. one
  pass building {grid_cell: [(lon,lat,name),...]} and pickling it) to avoid
  re-scanning the 590MB file every time the viewer moves -- not built here,
  see README's road-naming section for the concrete suggestion.

  **UPDATE (map-viewer session): `RdCache` below closes most of this gap
  without needing a disk-backed index.** `build_rd_index()`'s own ~0.3-0.7s
  cost is DOMINATED by re-reading the whole 590MB file from disk on every
  call, not by the numpy filtering step itself (that part is sub-second
  across all 8.8M records). `RdCache.__init__()` reads the file and
  vectorizes its (lon, lat) int32 arrays into memory exactly ONCE per
  viewer session; `RdCache.index_for_bbox()` then repeats only the cheap
  numpy-mask + per-hit-decode part of `build_rd_index()` against the
  already-resident arrays, with no further file I/O. This is what
  `rns510_map_viewer.py` calls on every pan/zoom settle (see its
  `MapData.rd_index_for_bbox()`, which additionally only rebuilds when the
  viewport has moved outside the last-built box, rather than on every
  call) -- see README §10 for measured before/after timing.
- The nearest-tolerance fallback uses a flat degree-distance grid, NOT a
  true haversine distance. At the reference disc's latitudes (~35-72N) 1
  degree of longitude is meters-per-degree = 111,320*cos(lat), i.e.
  meaningfully SHORTER than a degree of latitude -- `match_feature()`
  converts a caller-given meters tolerance into a LATITUDE-based degree
  tolerance and applies it isotropically (same tolerance in both lon and
  lat degrees), which means the EFFECTIVE ground tolerance in the
  longitude direction is tighter than requested at high latitude (a
  conservative bug, not a permissive one -- it will occasionally miss a
  real nearby match near the poleward edge of the dataset rather than
  produce a false one).
- Ambiguity is NOT resolved: if two different named roads both have an
  eeu.rd point within tolerance of a vertex, whichever is found first in
  that grid cell's list wins (undefined tie-break order). Rare in practice
  (roads that close together are usually the same named road, e.g. a
  divided highway's two carriageways) but not proven absent.
- A short run of unmatched vertices between two identically-named runs is
  NOT merged back into the surrounding name -- it is reported as its own
  `None` range. This is deliberate (don't silently paper over gaps), but a
  viewer that wants fewer, cleaner label breaks may want to post-process
  short (e.g. <=2 point) `None` gaps by merging them into a neighboring
  same-name run.
- This module has no dependency on, and does not attempt to use, the
  still-uncracked per-tile topology/adjacency table (README §3.6/§8) --
  matching is pure coordinate geometry, independent of that open problem.

============================================================================
Validated on real areas (this session)
============================================================================
See the module-level test invocation logic in the project's session
scratchpad (not committed here) and the README's new road-naming section
for concrete before/after examples: the canonical Iasi eeuz.mg4 tile at
file offset 11,298,518 (392+154 point, 2-feature tile) reproduces the
already-documented 10-name and 2-name splits using ONLY this module's
generic exact-match logic (no per-example special-casing), and a Timisoara-
area tile reproduces the original single-vertex "DC158" match plus
resolves names for the rest of that chain.
"""

import math
import struct

import numpy as np

import native_core


def _open(path):
    """Return a context-manager binary handle for `path` -- a plain
    filesystem path (str/os.PathLike, opened normally), or an
    rns510_iso.IsoFileRef (duck-typed here, no import, to keep this
    module dependency-free -- same pattern as research/
    map_compressed_reader.py's own `_open()`): presents a windowed view
    over just its own byte range inside a bigger ISO image, so this
    module can address eeu.rd directly inside the ISO with NO
    extraction to a temp file first (README §4 "direct-from-ISO
    reading")."""
    if hasattr(path, "image_path") and hasattr(path, "offset"):
        ref = path

        class _Handle:
            def __enter__(self):
                self._f = open(ref.image_path, "rb")
                self._f.seek(ref.offset)
                self._pos = 0
                return self

            def __exit__(self, *exc):
                self._f.close()
                return False

            def seek(self, pos, whence=0):
                if whence == 1:
                    pos = self._pos + pos
                elif whence == 2:
                    pos = ref.length + pos
                self._pos = pos
                self._f.seek(ref.offset + pos)
                return self._pos

            def read(self, size=-1):
                remaining = max(0, ref.length - self._pos)
                n = remaining if size is None or size < 0 else min(size, remaining)
                data = self._f.read(n)
                self._pos += len(data)
                return data

        return _Handle()
    return open(path, "rb")


RD_HEADER_SIZE = 94
RD_RECORD_SIZE = 67
RD_LON_OFFSET = 8
RD_LAT_OFFSET = 12
RD_ROADINFO_OFFSET = 7   # bit 0 = highway (wiki eeu-rd-Road-Routing-Graph.md)
RD_NAME_OFFSET = 24
RD_NAME_SIZE = 35

METERS_PER_DEG_LAT = 111_320.0


def build_rd_index(rd_path, lon_min, lon_max, lat_min, lat_max, cell_deg=0.001):
    """Name index (native_core.RdAreaIndex) of the eeu.rd records inside a
    bounding box, from the file itself (reads it whole; an interactive
    caller keeps an RdCache instead). `cell_deg` sets the nearest-match
    grid's cell size in degrees (default 0.001 deg, ~111 m in latitude)."""
    with _open(rd_path) as f:
        f.seek(RD_HEADER_SIZE)
        body = f.read()
    n = len(body) // RD_RECORD_SIZE
    arr = np.frombuffer(body, dtype=np.uint8, count=n * RD_RECORD_SIZE).reshape(n, RD_RECORD_SIZE)
    lon_i = arr[:, RD_LON_OFFSET:RD_LON_OFFSET + 4].copy().view("<i4").reshape(-1)
    lat_i = arr[:, RD_LAT_OFFSET:RD_LAT_OFFSET + 4].copy().view("<i4").reshape(-1)
    return native_core.RdAreaIndex(lon_i, lat_i, body, RD_RECORD_SIZE, RD_NAME_OFFSET, RD_NAME_SIZE,
                                   (lon_min, lon_max, lat_min, lat_max), cell_deg)


def build_rd_index_for_features(rd_path, features, pad_deg=0.02, cell_deg=0.001):
    """Convenience wrapper: compute a bounding box (with `pad_deg` degrees of
    padding on each side, default ~2km) around every point in every feature
    (as returned by map_compressed_reader.decode_features()), then call
    build_rd_index() for that box. Raises ValueError if `features` has no
    points at all."""
    lons = []
    lats = []
    for feat in features:
        for lon, lat in feat["points"]:
            lons.append(lon)
            lats.append(lat)
    if not lons:
        raise ValueError("no points found in the given features")
    return build_rd_index(
        rd_path,
        min(lons) - pad_deg, max(lons) + pad_deg,
        min(lats) - pad_deg, max(lats) + pad_deg,
        cell_deg=cell_deg,
    )


class RdCache:
    """Whole-session cache over eeu.rd for interactive callers (built for
    rns510_map_viewer.py's dynamic pan/zoom reloading -- see the "UPDATE"
    note in this module's docstring).

    Reads the file ONCE (`__init__`), vectorizing its (lon, lat) int32
    fields with numpy exactly like `build_rd_index()` does internally, then
    `index_for_bbox()` repeats only build_rd_index()'s cheap
    numpy-mask-and-decode step against those already-resident arrays for
    any given bounding box, with NO further file I/O. Measured on the
    reference disc (8,809,081 records): building the cache once costs
    about the same ~0.3-0.7s `build_rd_index()' always cost (that time was
    always dominated by the file read, not the numpy math); each subsequent
    `index_for_bbox()` call for a viewport-sized box then costs a few
    milliseconds (a boolean mask over 8.8M floats) plus a small Python loop
    over just the matching records -- fast enough to re-run on every
    pan/zoom settle rather than only once per session."""

    __slots__ = ("body", "lon_i", "lat_i", "lon", "lat", "record_count", "highway", "route_like")

    def __init__(self, rd_path):
        # mapped, not read: the 590 MB stay file-backed (native_core.MappedBytes)
        self.body = native_core.MappedBytes(rd_path, skip=RD_HEADER_SIZE)
        n = len(self.body) // RD_RECORD_SIZE
        # one native pass: coordinates, the highway bit, route-code shaped names
        self.lon_i, self.lat_i, flags = native_core.rd_scan(self.body, n)
        self.lon = self.lon_i / 100000.0
        self.lat = self.lat_i / 100000.0
        self.record_count = n
        self.highway = (flags & 1) != 0
        self.route_like = (flags & 2) != 0     # highway records named like a route code (A6, E79 ...)

    def highway_names(self):
        """Distinct real road names (same garbage-byte-clearing + void-type
        numpy.unique() dedup as distinct_names(), filtered to self.highway
        first) that have at least one record with the real, firmware-
        confirmed `highway` bit set. Returns a Python set of str. Built in
        the native core in one pass over the highway records."""
        names = native_core.masked_distinct_names(self.body, self.record_count, RD_RECORD_SIZE, RD_NAME_OFFSET,
                                                  RD_NAME_SIZE, self.highway)
        return set(names.to_list())

    def distinct_names_blob(self):
        """distinct_names() as a native_core.Blob (no Python strings), cut at
        each record's first NUL so trailing garbage never matters; one pass
        in the native core over the mapped records, de-duplicating the raw
        name bytes before any conversion."""
        return native_core.rd_distinct_names(self.body, self.record_count, RD_RECORD_SIZE, RD_NAME_OFFSET,
                                             RD_NAME_SIZE)

    def index_for_bbox(self, lon_min, lon_max, lat_min, lat_max, cell_deg=0.001):
        """Same contract/return type as build_rd_index(), over the
        already-resident arrays (native_core.RdAreaIndex, built in C++)."""
        return native_core.RdAreaIndex(self.lon_i, self.lat_i, self.body, RD_RECORD_SIZE, RD_NAME_OFFSET,
                                       RD_NAME_SIZE, (lon_min, lon_max, lat_min, lat_max), cell_deg)

    def distinct_names(self):
        """Every distinct real street name found ANYWHERE in eeu.rd, GLOBAL
        (not bbox-scoped) -- added for rns510_map_viewer.py's exhaustive
        `MapData.street_name_index_global` (README §10 "v14 -> v15"), which
        replaces the incomplete `.rt`-trie fallback the Street speller used
        when no city has resolved yet (README §3.7 documents `.rt` as a
        forest of independent shards reaching only ~5,100 of the real
        leaf strings, a tiny fraction of the ~46.4M-entry `.prl`/`.rl`
        catalog covering the same real names -- see that section for the
        full gap analysis this method closes for the Street field's one
        remaining unscoped fallback path).

        eeu.rd has 8,809,081 records but many real streets get more than
        one record (one per road segment/shape point sharing that name),
        so this deduplicates to distinct name strings before returning --
        NOT the raw per-record count. Implementation: reshapes the
        already-resident raw byte body into (record_count, 35) name-column
        rows and dedupes them as RAW FIXED-WIDTH BINARY via
        `numpy.unique()` over a void-typed view (a single vectorized sort,
        not 8.8M individual Python string hashes) -- only the resulting
        distinct rows (a small fraction of the record count in practice)
        are then decoded to text and NUL-stripped. Returns a plain list of
        names (str); empty names are dropped. `city_reader.PrefixNameIndex`
        (the caller) does its own case-insensitive de-duplication into a
        sorted set on top of this, so a caller does not need to dedupe by
        anything beyond exact byte equality here.

        **A real, measured gotcha this method must (and does) account for:
        the 35-byte name field's bytes AFTER the NUL terminator are NOT
        reliably zero.** Directly checked against the reference disc: two
        real records both named "LINOSA" have byte-for-byte IDENTICAL
        6-byte strings + terminator, but different trailing garbage in the
        remaining 36 bytes (leftover/uninitialized buffer content from
        whatever the original authoring tool last wrote there, not
        consistently zero-filled padding) -- e.g. one ends in
        `...\x00S\x16\x00\x00{\x02\x00\x00`, the other in
        `...\x00\x27\x00\x00\x00`. A naive raw-35-byte dedup (this method's
        first implementation, caught by this project's own "measure, don't
        assume" standard rather than shipped silently) is fooled by this:
        it found 8,808,597 "distinct" rows out of 8,809,081 records on the
        reference disc -- essentially no dedup at all, contradicting the
        expectation that many segments share a street name, because two
        records with the IDENTICAL real name but different trailing
        garbage bytes were counted as different. **Fix**: before packing
        rows for `numpy.unique()`, every byte at or after each row's own
        first NUL byte is explicitly zeroed (vectorized via
        `numpy.cumsum()` over the per-row zero-byte mask, not a Python
        loop) so two records encoding the same real string always compare
        byte-identical regardless of what garbage followed their own
        terminator; a row with no NUL byte anywhere in its 35 bytes (the
        documented name-overflow-risk case, not observed on the reference
        disc but not proven impossible) is left untouched rather than
        assumed to have a safe truncation point.

        The work is done in the native core (`distinct_names_blob()`): the
        earlier numpy version's `cumsum` over the 8.8M x 35 byte mask made a
        3 GB int64 array and took ~55 s on its own.

        Measured cost and the eager-vs-lazy load-timing decision this
        informed: see `MapData.street_name_index_global`'s own docstring
        in rns510_map_viewer.py."""
        return self.distinct_names_blob().to_list()


def _tol_deg_for_meters(tol_m):
    return tol_m / METERS_PER_DEG_LAT


def match_point_ids(xy, index, tol_m=75):
    """Name every point of an (n, 2) lon/lat array in one batch (native):
    (name_id int32[n], names) with -1 for no match -- the point's exact
    eeu.rd record (bit-exact 1e-5 degree coordinates), else the nearest
    record within `tol_m` (as a latitude-based degree tolerance, see the
    module docstring)."""
    return index.match(xy, _tol_deg_for_meters(tol_m)), index.names


def name_table(names):
    """`names` as an object array with a trailing None (index -1)."""
    table = np.empty(len(names) + 1, dtype=object)
    table[:len(names)] = names
    table[-1] = None
    return table


class SegRuns:
    """Name runs of polylines `starts[i]:starts[i+1]` (points concatenated)
    from per-point name ids: polyline i's runs are run_bounds[i] ..
    run_bounds[i+1] of the run arrays (start, end: both inclusive, relative
    to the polyline; ids into `table`, -1 = no name). Reads as a sequence of
    match_feature()-style lists [(start, end, name), ...], built on access."""

    __slots__ = ("table", "run_bounds", "run_start", "run_end", "run_ids", "_lists", "__weakref__")

    def __init__(self, ids, starts, table):
        starts = np.asarray(starts, np.int64)
        nseg = max(len(starts) - 1, 0)
        n = int(starts[-1]) if nseg else 0
        self.table = table
        self._lists = None
        if nseg == 0 or n == 0:
            self.run_bounds = np.zeros(nseg + 1, np.int64)
            self.run_start = self.run_end = np.zeros(0, np.int64)
            self.run_ids = np.zeros(0, np.int32)
            return
        ids = np.asarray(ids)[:n]
        brk = np.zeros(n, bool)
        brk[0] = True
        brk[1:] = ids[1:] != ids[:-1]
        brk[starts[:-1][starts[:-1] < n]] = True
        b = np.flatnonzero(brk)
        e = np.append(b[1:], n) - 1
        seg = np.searchsorted(starts, b, side="right") - 1
        base = starts[seg]
        self.run_start = b - base
        self.run_end = e - base
        self.run_ids = ids[b].astype(np.int32)
        self.run_bounds = np.concatenate(([0], np.cumsum(np.bincount(seg, minlength=nseg)))).astype(np.int64)

    def __len__(self):
        return len(self.run_bounds) - 1

    def first_ids(self):
        """Name id of each polyline's first run (-1: none, or no runs)."""
        first = self.run_bounds[:-1]
        has = self.run_bounds[1:] > first
        out = np.full(len(first), -1, np.int32)
        out[has] = self.run_ids[first[has]]
        return out

    def _materialize(self):
        if self._lists is None:
            self._lists = (self.run_start.tolist(), self.run_end.tolist(), self.table[self.run_ids].tolist(),
                           self.run_bounds.tolist())
        return self._lists

    def _runs(self, i):
        s, e, nm, rb = self._materialize()
        a, z = rb[i], rb[i + 1]
        return list(zip(s[a:z], e[a:z], nm[a:z]))

    def __getitem__(self, i):
        n = len(self)
        if isinstance(i, slice):
            return [self._runs(k) for k in range(*i.indices(n))]
        i = int(i)
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError(i)
        return self._runs(i)

    def __iter__(self):
        for k in range(len(self)):
            yield self._runs(k)

    def __eq__(self, other):
        if self is other:
            return True
        try:
            return len(self) == len(other) and all(a == b for a, b in zip(self, other))
        except TypeError:
            return NotImplemented

    __hash__ = object.__hash__


def runs_from_ids(ids, starts, names):
    """Collapse per-point name ids into match_feature()-style runs, one list
    per polyline `starts[i]:starts[i+1]` (points concatenated): a SegRuns.
    `names` a list of names or a name_table()."""
    table = names if isinstance(names, np.ndarray) else name_table(names)
    return SegRuns(ids, starts, table)


def match_polylines(xy, starts, index, tol_m=75):
    """Batched `[match_feature(points[starts[i]:starts[i+1]]) for i ...]`
    over polylines stored as one concatenated (n, 2) point array."""
    ids, names = match_point_ids(xy, index, tol_m=tol_m)
    return runs_from_ids(ids, starts, names)


def match_feature(points, index, tol_m=75):
    """Match every vertex of a single decoded feature's `points` (a list of
    (lon, lat) tuples) against `index` and collapse the per-vertex results
    into contiguous runs: [(start_idx, end_idx, name), ...] (both inclusive,
    covering every point once, in order); `name` is None for a run with no
    exact or near-tolerance match."""
    if not points:
        return []
    xy = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    return match_polylines(xy, np.array([0, len(xy)], np.int64), index, tol_m=tol_m)[0]


def name_features(features, index, tol_m=75):
    """Run match_feature() over every feature in `features` (as returned by
    map_compressed_reader.decode_features()). Returns a NEW list of dicts,
    each the original feature dict plus a "named_ranges" key holding
    match_feature()'s output. Does not mutate the input."""
    out = []
    for feat in features:
        named_ranges = match_feature(feat["points"], index, tol_m=tol_m)
        new_feat = dict(feat)
        new_feat["named_ranges"] = named_ranges
        out.append(new_feat)
    return out


def summarize_named_ranges(named_ranges, min_len=1):
    """Human-readable one-line-per-run summary, e.g. 'vertices 0-50: DC158'
    or 'vertices 51-90: (unmatched)'. Skips runs shorter than `min_len`
    vertices if requested (default 1, i.e. keeps everything)."""
    lines = []
    for start, end, name in named_ranges:
        if (end - start + 1) < min_len:
            continue
        label = name if name is not None else "(unmatched)"
        lines.append(f"vertices {start}-{end}: {label}")
    return lines
