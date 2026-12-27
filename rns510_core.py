"""
rns510_core.py -- reads the road name index of a VW RNS510 navigation map
disc: db/eeu.rd (road records: name, position, extent), db/eeu.il (name ->
eeu.rd record) and db/eeu.iof, straight from the map ISO without
extracting them. Used by the map viewer's road search. No GUI code.

The file formats are described on the project wiki (eeu.rd, eeu.il and
eeu.iof pages).
"""

import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "research"))

import rns510_iso as riso  # noqa: E402
import dbal  # noqa: E402

HEADER_SIZE = 94

RD_RECORD_SIZE = 67
RD_HDR_SIZE = 24
RD_NAME_SIZE = 43  # 67 - 24

IOF_RECORD_SIZE = 6

ISO_RD_PATH = "/DB/EEU.RD"
ISO_IL_PATH = "/DB/EEU.IL"
ISO_IOF_PATH = "/DB/EEU.IOF"


class MapToolError(Exception):
    pass


class RoadRecord:
    """Decoded view of one eeu.rd record."""

    __slots__ = ("index", "raw_header", "name", "lon", "lat", "delta_lon", "delta_lat",
                 "max_lon", "max_lat")

    def __init__(self, index, raw_header, name, lon, lat, delta_lon=0.0, delta_lat=0.0,
                 max_lon=None, max_lat=None):
        self.index = index
        self.raw_header = raw_header  # 24 raw bytes, unknown fields intact
        self.name = name
        self.lon = lon
        self.lat = lat
        # this segment's real bounding-box extent (always >= 0 -- see this
        # module's own file-format docstring above, bytes[16:20]/[20:24]):
        # the segment spans [lon, lon+delta_lon] x [lat, lat+delta_lat]
        self.delta_lon = delta_lon
        self.delta_lat = delta_lat
        # max_lon/max_lat: the real firmware's own bounding-box max corner
        # (dbal.apply_rd_record_transform(), ported from the real
        # read_current_record_from_database -- see research/dbal.py),
        # equal to lon+delta_lon/lat+delta_lat but computed via the same
        # transform DBAL.OUT itself applies, not just re-derived locally.
        self.max_lon = max_lon if max_lon is not None else lon + delta_lon
        self.max_lat = max_lat if max_lat is not None else lat + delta_lat

    def __repr__(self):
        return "RoadRecord(index=%d, name=%r, lon=%s, lat=%s, delta_lon=%s, delta_lat=%s)" % (
            self.index, self.name, self.lon, self.lat, self.delta_lon, self.delta_lat)


def _decode_rd_record(index, data):
    if len(data) != RD_RECORD_SIZE:
        raise MapToolError("bad record length %d at index %d" % (len(data), index))
    header = data[:RD_HDR_SIZE]
    name = data[RD_HDR_SIZE:].split(b"\x00", 1)[0].decode("latin-1")
    lon_i = struct.unpack_from("<i", header, 8)[0]
    lat_i = struct.unpack_from("<i", header, 12)[0]
    delta_lon_i = struct.unpack_from("<i", header, 16)[0]
    delta_lat_i = struct.unpack_from("<i", header, 20)[0]
    _rdtype, max_lon_i, max_lat_i = dbal.apply_rd_record_transform(
        0, lon_i, lat_i, delta_lon_i, delta_lat_i)
    lon = lon_i / 100000.0
    lat = lat_i / 100000.0
    delta_lon = delta_lon_i / 100000.0
    delta_lat = delta_lat_i / 100000.0
    max_lon = max_lon_i / 100000.0
    max_lat = max_lat_i / 100000.0
    return RoadRecord(index, header, name, lon, lat, delta_lon, delta_lat, max_lon, max_lat)


def _decode_rd_record(index, data):
    if len(data) != RD_RECORD_SIZE:
        raise MapToolError("bad record length %d at index %d" % (len(data), index))
    header = data[:RD_HDR_SIZE]
    name = data[RD_HDR_SIZE:].split(b"\x00", 1)[0].decode("latin-1")
    lon_i = struct.unpack_from("<i", header, 8)[0]
    lat_i = struct.unpack_from("<i", header, 12)[0]
    delta_lon_i = struct.unpack_from("<i", header, 16)[0]
    delta_lat_i = struct.unpack_from("<i", header, 20)[0]
    _rdtype, max_lon_i, max_lat_i = dbal.apply_rd_record_transform(
        0, lon_i, lat_i, delta_lon_i, delta_lat_i)
    lon = lon_i / 100000.0
    lat = lat_i / 100000.0
    delta_lon = delta_lon_i / 100000.0
    delta_lat = delta_lat_i / 100000.0
    max_lon = max_lon_i / 100000.0
    max_lat = max_lat_i / 100000.0
    return RoadRecord(index, header, name, lon, lat, delta_lon, delta_lat, max_lon, max_lat)


class MapProject:
    """
    The road name index of a map ISO, read in place: each of db/eeu.rd,
    db/eeu.il and db/eeu.iof is resolved to its byte range inside the ISO
    (an rns510_iso.IsoFileRef), never extracted.
    """

    def __init__(self, iso_path, workdir=None, read_only=True):
        """`workdir` and `read_only` are accepted for compatibility; the
        index is always read in place."""
        self.iso_path = iso_path
        self.workdir = workdir
        self.read_only = True
        self.rd_path = self.il_path = self.iof_path = None
        self._loaded = False

    # ---------------------------------------------------------------- load

    def load(self, progress=None):
        """Locate the three DB files inside the ISO."""
        if progress:
            progress("Opening ISO...")
        iso = riso.open_tolerant(self.iso_path)
        try:
            for iso_path, attr in (
                (ISO_RD_PATH, "rd_path"),
                (ISO_IL_PATH, "il_path"),
                (ISO_IOF_PATH, "iof_path"),
            ):
                if progress:
                    progress("Locating %s in the ISO..." % iso_path)
                setattr(self, attr, riso.open_file_ref(iso, iso_path, self.iso_path))
        finally:
            iso.close()
        self._loaded = True
        if progress:
            progress("Loaded %d road records." % self.record_count())

    # ------------------------------------------------------------ queries

    def record_count(self):
        size = riso.size_of(self.rd_path)
        if (size - HEADER_SIZE) % RD_RECORD_SIZE != 0:
            raise MapToolError("eeu.rd size %d is not header + N*%d" % (size, RD_RECORD_SIZE))
        return (size - HEADER_SIZE) // RD_RECORD_SIZE

    def iof_record_count(self):
        size = riso.size_of(self.iof_path)
        return (size - HEADER_SIZE) // IOF_RECORD_SIZE

    def get_record(self, index):
        n = self.record_count()
        if not (0 <= index < n):
            raise MapToolError("record index %d out of range (0..%d)" % (index, n - 1))
        with riso.open_ref_or_path(self.rd_path) as f:
            f.seek(HEADER_SIZE + index * RD_RECORD_SIZE)
            data = f.read(RD_RECORD_SIZE)
        return _decode_rd_record(index, data)

    def search(self, query, limit=300):
        """
        Substring, case-insensitive search over eeu.il names. Returns
        (results, total_matches) where results is capped at `limit`
        RoadRecord objects (decoded from eeu.rd) and total_matches is the
        exact number of eeu.il entries that matched (even if more than
        `limit` were found -- only decoded/returned entries are capped, the
        counting scan is cheap since it's just a substring test).
        """
        query = query.strip().lower()
        if not query:
            return [], 0

        results = []
        total = 0
        with riso.open_ref_or_path(self.il_path) as ilf:
            ilf.seek(HEADER_SIZE)
            body = ilf.read()

        pos = 0
        blen = len(body)
        with riso.open_ref_or_path(self.rd_path) as rdf:
            while pos < blen:
                if pos + 11 > blen:
                    break
                prefix = body[pos:pos + 11]
                pos += 11
                end = body.find(b"\x00", pos)
                if end == -1:
                    break
                name_bytes = body[pos:end]
                pos = end + 1
                if query not in name_bytes.decode("latin-1").lower():
                    continue
                total += 1
                if len(results) < limit:
                    record_index = struct.unpack_from("<I", prefix, 0)[0]
                    n = self.record_count()
                    if record_index < n:
                        rdf.seek(HEADER_SIZE + record_index * RD_RECORD_SIZE)
                        data = rdf.read(RD_RECORD_SIZE)
                        results.append(_decode_rd_record(record_index, data))
        return results, total

    def close(self):
        """Nothing to clean up: nothing was extracted."""
        self._loaded = False
