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
