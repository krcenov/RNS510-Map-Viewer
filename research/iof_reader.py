"""Reader for eeu.iof (`intersectionOffsetFile`): one 6-byte record per
eeu.rd road record, in the same order.

Format write-up: GitHub wiki page "eeu-iof-Parallel-Road-Array".

Record (eeu.mod field names): u32 LE `offset`, u16 LE `countAndType` with
`count` in bits 0-14 and `type` in bit 15. `type` 0 (0.36% of records):
`offset` is an absolute byte offset into eeu.il and `count` the number of
consecutive eeu.il entries there (the road's "nearby streets" list).
`type` 1 (all others): `offset` is 0 and the firmware recomputes `count`
from its runtime intersection cache.
"""

import re
import struct

import numpy as np


def _open(path):
    """Return a context-manager binary handle for `path` -- a plain
    filesystem path (str/os.PathLike, opened normally), or an
    rns510_iso.IsoFileRef (duck-typed here, no import, to keep this
    module dependency-free -- same pattern as research/
    map_compressed_reader.py's own `_open()`): presents a windowed view
    over just its own byte range inside a bigger ISO image, so this
    module can address eeu.iof directly inside the ISO with NO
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


_ROUTE_LIKE_RE = re.compile(rb"^[A-Za-z]{0,4}-?\d{1,5}[A-Za-z]?$")


def is_route_like_name(name):
    """True if `name` (raw eeu.rd name bytes) has the shape of a European
    route code (short, mostly-numeric, optional 1-4 letter prefix --
    B215/SP246/L1/SS18/331-shaped). The pattern test behind the anchor
    route-enrichment finding (wiki eeu.iof page): 44.80% of
    eeu.iof's 31,318 anchor records match, vs. 5.86% of non-anchors, at
    full file scale."""
    return bool(name) and bool(_ROUTE_LIKE_RE.match(name))


IOF_HEADER_SIZE = 94
IOF_RECORD_SIZE = 6
IL_HEADER_SIZE = 94
RD_HEADER_SIZE = 94
RD_RECORD_SIZE = 67

_IOF_DTYPE = np.dtype([
    ("offset", "<u4"),
    ("count_and_type", "<u2"),
])


def record_count(records):
    """`count` (bits 0-14 of countAndType) of read_iof_records() rows."""
    return records["count_and_type"] & 0x7FFF


def record_type(records):
    """`type` (bit 15 of countAndType): 0 = stored nearby-streets list,
    1 = no list, count recomputed by the firmware."""
    return records["count_and_type"] >> 15


def read_iof_records(path):
    """Whole eeu.iof as a numpy structured array of (offset,
    count_and_type) rows; row i belongs to eeu.rd record i."""
    with _open(path) as f:
        data = f.read()
    body = data[IOF_HEADER_SIZE:]
    n, rem = divmod(len(body), IOF_RECORD_SIZE)
    assert rem == 0, "eeu.iof body size is not a multiple of the 6-byte record size"
    return np.frombuffer(body, dtype=_IOF_DTYPE, count=n)


def analyze_iof(records):
    """Summary counts: anchors (type 0, with a nearby-streets list) vs. the
    rest, and each group's count range."""
    is_anchor = record_type(records) == 0
    count = record_count(records)
    n = len(records)
    return {
        "n_records": n,
        "n_anchors": int(is_anchor.sum()),
        "anchor_fraction": float(is_anchor.sum()) / n if n else 0.0,
        "anchor_count_max": int(count[is_anchor].max()) if is_anchor.any() else None,
        "common_count_max": int(count[~is_anchor].max()) if (~is_anchor).any() else None,
        "is_anchor": is_anchor,
    }


def anchor_indices(records):
    """eeu.rd record indices carrying a nearby-streets list (type 0, which
    on the reference disc is exactly the records with a nonzero offset)."""
    return np.nonzero(record_type(records) == 0)[0]


def parse_il_entry(il_data, offset):
    """Parse one eeu.il entry (README S3.2's `[11-byte prefix][ASCII
    name][0x00]` format) starting at absolute byte offset `offset` in
    `il_data` (the whole, already-read eeu.il file bytes, header included
    -- `offset` is an ABSOLUTE file offset, already past the 94-byte
    header for any real entry). Returns (rd_index, name_bytes, next_offset)
    or None if this doesn't look like a valid entry (used to validate a
    candidate offset, and to walk a chain of consecutive entries)."""
    if offset + 11 > len(il_data):
        return None
    rd_index = struct.unpack_from("<I", il_data, offset)[0]
    rest = il_data[offset + 11:offset + 11 + 256]
    nul = rest.find(b"\x00")
    if nul <= 0:
        return None
    name = rest[:nul]
    return rd_index, name, offset + 11 + nul + 1


def nearby_street_entries(il_data, offset, count):
    """Read the `count` consecutive eeu.il entries starting at absolute
    byte `offset` -- i.e. one anchor record's full "nearby street names"
    list. Returns a list of
    (rd_index, name_bytes) tuples, or None if the chain doesn't parse
    cleanly for the full requested count (a real parse failure, or just a
    too-small lookahead window inside parse_il_entry() for an unusually
    long name)."""
    entries = []
    pos = offset
    for _ in range(count):
        parsed = parse_il_entry(il_data, pos)
        if parsed is None:
            return None
        rd_index, name, pos = parsed
        entries.append((rd_index, name))
    return entries


def il_reference_counts(il_data):
    """Parse the whole eeu.il file once and return a {rd_index:
    reference_count} dict -- how many eeu.il entries point at each
    eeu.rd record. `il_data` is the whole, already-read eeu.il file
    bytes (header included). This is the basis for the `count`/eeu.il-
    reference-count correlation on the wiki eeu.iof page
    (r ~ 0.21 against the common-case `count`)."""
    from collections import Counter
    body = il_data[IL_HEADER_SIZE:]
    n = len(body)
    pos = 0
    counts = Counter()
    while pos < n:
        if pos + 11 > n:
            break
        rd_index = struct.unpack_from("<I", body, pos)[0]
        rest = body[pos + 11:pos + 11 + 300]
        nul = rest.find(b"\x00")
        if nul <= 0:
            break
        counts[rd_index] += 1
        pos = pos + 11 + nul + 1
    return dict(counts)


def rd_record(rd_data, index):
    """Minimal eeu.rd accessor (name + lon/lat only, README S3.1) -- kept
    local rather than importing road_naming.RdCache to avoid pulling that
    module's full in-memory-cache machinery in for a handful of spot
    checks. For bulk work, prefer road_naming.RdCache."""
    off = RD_HEADER_SIZE + index * RD_RECORD_SIZE
    name = rd_data[off + 24:off + 24 + 43].split(b"\x00", 1)[0]
    lon = struct.unpack_from("<i", rd_data, off + 8)[0] / 100000.0
    lat = struct.unpack_from("<i", rd_data, off + 12)[0] / 100000.0
    return name, lon, lat
