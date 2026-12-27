"""
native_core.py -- Python side of the native core (native/, rns510core.dll):
the hot loops over the disc's big tables in C++, called through ctypes with
numpy buffers. See native/src/rns510core.h for what each function does.

The library is built with `python native/build.py`; importing this module
builds it when it is missing or older than its sources (needs CMake and a
C++ compiler; on Windows Visual Studio's build tools).
"""

import ctypes
import os

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_NATIVE = os.path.join(_ROOT, "native")
_LIB_NAME = "rns510core.dll" if os.name == "nt" else "librns510core.so"
_LIB_PATH = os.path.join(_NATIVE, "bin", _LIB_NAME)


def _stale():
    if not os.path.exists(_LIB_PATH):
        return True
    built = os.path.getmtime(_LIB_PATH)
    src = os.path.join(_NATIVE, "src")
    files = [os.path.join(src, f) for f in os.listdir(src)] + [os.path.join(_NATIVE, "CMakeLists.txt")]
    return any(os.path.getmtime(f) > built for f in files if os.path.isfile(f))


def _load():
    if os.path.isdir(os.path.join(_NATIVE, "src")) and _stale():
        import importlib.util
        spec = importlib.util.spec_from_file_location("rns510_native_build", os.path.join(_NATIVE, "build.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.build(quiet=True)
    return ctypes.CDLL(_LIB_PATH)


_lib = _load()

_P = ctypes.c_void_p
_I64 = ctypes.c_int64
_I32 = ctypes.c_int32
_U8P = ctypes.c_char_p


def _sig(name, res, *args):
    f = getattr(_lib, name)
    f.restype = res
    f.argtypes = list(args)
    return f


_sig("rc_version", _I32)
_sig("rc_blob_data", _P, _P)
_sig("rc_blob_size", _I64, _P)
_sig("rc_blob_count", _I64, _P)
_sig("rc_blob_offsets", _P, _P)
_sig("rc_blob_aux", _P, _P)
_sig("rc_blob_free", None, _P)
_sig("rc_blob_from_joined", _P, _P, _I64, ctypes.c_char)
_sig("rc_fixed_names", _P, _P, _I64, _I64, _I64, _I64, _I32)
_sig("rc_distinct", _P, _P)
_sig("rc_upper_sorted_unique", _P, _P)
_sig("rc_fold", _P, _P, _I32)
_sig("rc_rd_scan", None, _P, _I64, _P, _P, _P)
_sig("rc_place_parts", _P, _P, _P, _I64)
_sig("rc_find", _I64, _P, _P, _I64, _P, _I64, ctypes.POINTER(_I64))
_sig("rc_next_chars", _I64, _P, _I64, _I64, _I64, _P, _I64)
_sig("rc_il_entries", _P, _P, _I64)
_sig("rc_kd_tile_boxes", _I64, _P, _I64, _I32, _I32, _I32, _I32, _I64, _P, _P, _P, _P)
_sig("rc_parcel_decode", _P, _P, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64,
     _I64, _I64)
_sig("rc_parcel_array", _P, _P, _I32, ctypes.POINTER(_I64))
_sig("rc_parcel_free", None, _P)
_sig("rc_parcel_pack", _I64, _P, _P, _P)
_sig("rc_db_open", _P, ctypes.c_char_p, _I64, _I64)
_sig("rc_db_ok", _I32, _P)
_sig("rc_db_error", ctypes.c_char_p, _P)
_sig("rc_db_close", None, _P)
_sig("rc_db_query", _P, _P, ctypes.c_char_p, _P, _I32)
_sig("rc_rows_shape", None, _P, ctypes.POINTER(_I64), ctypes.POINTER(_I64))
_sig("rc_rows_types", _P, _P)
_sig("rc_rows_ints", _P, _P)
_sig("rc_rows_floats", _P, _P)
_sig("rc_rows_offsets", _P, _P)
_sig("rc_rows_data", _P, _P)
_sig("rc_rows_size", _I64, _P)
_sig("rc_rows_free", None, _P)
_sig("rc_ints_shape", None, _P, ctypes.POINTER(_I64), ctypes.POINTER(_I64))
_sig("rc_ints_data", _P, _P)
_sig("rc_ints_free", None, _P)
_sig("rc_db_columns", _P, _P, ctypes.c_char_p, ctypes.c_char_p)
_sig("rc_cols_nrows", _I64, _P)
_sig("rc_cols_ints", _P, _P, _I32)
_sig("rc_cols_take_blob", _P, _P, _I32)
_sig("rc_cols_free", None, _P)
_sig("rc_inflate_blocks", _I64, _P, _P, _I64, _I64, _I64, _I64, _P, _I32)
_sig("rc_router_new", _P)
_sig("rc_router_free", None, _P)
_sig("rc_router_clear", None, _P)
_sig("rc_router_has_tile", _I32, _P, _I32, _I64)
_sig("rc_router_begin", None, _P, _I32, _I32, _I32, _I32, _I32, _P, _I64, _I64, _I64, _I64, ctypes.c_double,
     _I64, ctypes.c_double, _P, _I64, _P, _I64)
_sig("rc_router_add_start", None, _P, _I64, _I64, ctypes.c_double, _I32, _I64, _I32, _I32)
_sig("rc_router_add_goal", None, _P, _I64, _I64, ctypes.c_double, _I32)
_sig("rc_router_run", _I32, _P)
_sig("rc_router_path", _I64, _P, _P, _I64, _P, _P)

VERSION = _lib.rc_version()


def _ptr(buf):
    """Address of a bytes / bytearray / memoryview / numpy buffer (kept
    alive by the caller for the call's duration)."""
    # The caller must hold `buf` in a variable until the call returns: a
    # temporary would be freed before the native code reads it.
    if isinstance(buf, np.ndarray):
        return buf.ctypes.data
    if isinstance(buf, bytes):
        return ctypes.cast(ctypes.c_char_p(buf), _P).value
    return np.frombuffer(buf, dtype=np.uint8).ctypes.data


class Blob:
    """A native list of strings (see rns510core.h); freed with the object."""

    __slots__ = ("_h", "__weakref__")

    def __init__(self, handle):
        if not handle:
            raise MemoryError("native core returned no result")
        self._h = handle

    def __del__(self):
        h, self._h = getattr(self, "_h", None), None
        if h:
            _lib.rc_blob_free(h)

    def __len__(self):
        return _lib.rc_blob_count(self._h)

    @property
    def handle(self):
        return self._h

    def raw(self):
        """The items' bytes, each followed by a NUL."""
        return ctypes.string_at(_lib.rc_blob_data(self._h), _lib.rc_blob_size(self._h))

    def offsets(self):
        n = len(self) + 1
        return np.ctypeslib.as_array(ctypes.cast(_lib.rc_blob_offsets(self._h), ctypes.POINTER(_I64)),
                                     shape=(n,)).copy()

    def aux(self):
        p = _lib.rc_blob_aux(self._h)
        if not p:
            return None
        return np.ctypeslib.as_array(ctypes.cast(p, ctypes.POINTER(_I64)), shape=(len(self),)).copy()

    def to_list(self):
        """The items as Python strings."""
        if not len(self):
            return []
        return self.raw()[:-1].decode("utf-8").split("\0")


class MappedBytes:
    """A read-only memory map of a file region -- a plain path or an
    rns510_iso.IsoFileRef (image_path / offset / length), from `skip` bytes
    into it. Slicing gives bytes; numpy and the native core read it in place
    (buffer protocol). File-backed: under memory pressure the system drops
    and re-reads its pages instead of swapping them out."""

    def __init__(self, path, skip=0):
        import mmap
        if hasattr(path, "image_path") and hasattr(path, "offset"):
            fname, start, length = path.image_path, path.offset, path.length
        else:
            fname, start, length = path, 0, os.path.getsize(path)
        start += skip
        length -= skip
        gran = mmap.ALLOCATIONGRANULARITY
        base = start - start % gran
        self._delta = start - base
        with open(fname, "rb") as f:
            self._mm = mmap.mmap(f.fileno(), self._delta + length, access=mmap.ACCESS_READ, offset=base)
        self._view = memoryview(self._mm)[self._delta:self._delta + length]
        self._len = length

    def __len__(self):
        return self._len

    def __getitem__(self, i):
        if isinstance(i, slice):
            return bytes(self._view[i])
        return self._view[i]

    def __buffer__(self, flags):
        return memoryview(self._view)

    def __release_buffer__(self, view):
        view.release()


def _u8(buf):
    """bytes or a uint8 numpy view of a buffer (MappedBytes, bytearray ...),
    without copying."""
    if isinstance(buf, (bytes, np.ndarray)):
        return buf
    return np.frombuffer(buf, dtype=np.uint8)


def blob_from_strings(strings):
    """A Blob of Python strings (each without NUL)."""
    strings = list(strings)
    if not strings:
        one_empty = Blob(_lib.rc_blob_from_joined(_ptr(b"\0"), 0, b"\0"))
        return distinct(one_empty)          # no items
    data = "\0".join(strings).encode("utf-8")
    return Blob(_lib.rc_blob_from_joined(_ptr(data), len(data), b"\0"))


def fixed_names(body, n, rec_size, off, size, encoding):
    """Name fields of n fixed-size records (encoding 0 Latin-1, 1 UTF-8 else
    Latin-1), cut at the first NUL, as a Blob in record order."""
    buf = _u8(body)
    return Blob(_lib.rc_fixed_names(_ptr(buf), n, rec_size, off, size, encoding))


def distinct(blob):
    return Blob(_lib.rc_distinct(blob.handle))


def upper_sorted_unique(blob):
    """sorted({s.strip().upper() for s in blob if s})."""
    return Blob(_lib.rc_upper_sorted_unique(blob.handle))


def rd_scan(body, n):
    """eeu.rd's n records in one pass: lon, lat (int32, 1e-5 degrees) and
    flags (uint8: bit 0 highway, bit 1 route-code shaped name)."""
    buf = _u8(body)
    lon, lat = np.empty(n, np.int32), np.empty(n, np.int32)
    flags = np.empty(n, np.uint8)
    _lib.rc_rd_scan(_ptr(buf), n, lon.ctypes.data, lat.ctypes.data, flags.ctypes.data)
    return lon, lat, flags


def place_parts(blob, idxs=None):
    """[s.split(",", 1)[0].strip() for s in blob] without the empty ones, over
    all items or those at `idxs`, as a Blob."""
    if idxs is None:
        return Blob(_lib.rc_place_parts(blob.handle, None, 0))
    ix = np.ascontiguousarray(idxs, np.int64)
    return Blob(_lib.rc_place_parts(blob.handle, ix.ctypes.data if len(ix) else None, len(ix)))


def fold(blob, mode):
    """Every item through str.lower ("lower") or str.upper ("upper")."""
    return Blob(_lib.rc_fold(blob.handle, 1 if mode == "upper" else 0))


def find(blob, needle, limit=None):
    """Indices of the items containing `needle` (str, already folded like
    the blob): (first `limit` indices as an int64 array, total matches)."""
    nb = needle.encode("utf-8")
    if not nb:
        return np.zeros(0, np.int64), 0
    cap = len(blob) if limit is None else max(0, int(limit))
    out = np.empty(max(cap, 1), np.int64)
    total = _I64(0)
    n = _lib.rc_find(blob.handle, _ptr(nb), len(nb), out.ctypes.data, cap, ctypes.byref(total))
    return out[:n], int(total.value)


def next_chars(sorted_blob, lo, hi, skip_chars):
    """The characters at position `skip_chars` of items [lo, hi)."""
    out = np.empty(4096, np.int32)
    n = _lib.rc_next_chars(sorted_blob.handle, lo, hi, skip_chars, out.ctypes.data, len(out))
    if n > len(out):
        out = np.empty(n, np.int32)
        n = _lib.rc_next_chars(sorted_blob.handle, lo, hi, skip_chars, out.ctypes.data, len(out))
    return {chr(c) for c in out[:n].tolist()}


def il_entries(body):
    """eeu.il after its header: Blob of names, aux = eeu.rd record index."""
    buf = _u8(body)
    return Blob(_lib.rc_il_entries(_ptr(buf), len(buf)))


def kd_tile_boxes(nodes, kd_cnt, root_box, num_tiles):
    """Tile boxes from a MAP_COMPRESSED k-d tree (see rns510core.h):
    (lon_min, lon_max, lat_min, lat_max) float64 arrays indexed by tile id,
    NaN where a tile has no box."""
    buf = nodes if isinstance(nodes, bytes) else bytes(nodes)
    out = [np.empty(num_tiles, np.float64) for _ in range(4)]
    _lib.rc_kd_tile_boxes(_ptr(buf), kd_cnt, *[int(v) for v in root_box], num_tiles,
                          *[a.ctypes.data for a in out])
    return tuple(out)


def parcel_decode(b, pos_off, pos_size, pos_cnt, exc_off, exc_size, exc_cnt, seg_off, seg_size, seg_cnt,
                  nodes_off, nodes_size, shp_off, shp_cnt):
    """One parcel's road segments (see rns510core.h rc_parcel_decode): the
    14 int64 arrays (seginfo, left, right, starts, lon, lat, marker,
    ban_from, ban_to, ban_side, ns_start, ns_count, slot_seg, slot_side), or
    None when the parcel needs the reference decoder. `b`: the parcel bytes."""
    buf = b if isinstance(b, bytes) else bytes(b)
    h = _lib.rc_parcel_decode(_ptr(buf), len(buf), pos_off, pos_size, pos_cnt, exc_off, exc_size, exc_cnt,
                              seg_off, seg_size, seg_cnt, nodes_off, nodes_size, shp_off, shp_cnt)
    if not h:
        return None
    try:
        sizes = np.empty(14, np.int64)
        total = _lib.rc_parcel_pack(h, sizes.ctypes.data, None)
        flat = np.empty(max(total, 1), np.int64)
        _lib.rc_parcel_pack(h, None, flat.ctypes.data)
    finally:
        _lib.rc_parcel_free(h)
    return tuple(np.split(flat[:total], np.cumsum(sizes)[:-1]))


def inflate_blocks(comp, offsets, first, last, block_size, total_size, out=None, threads=None):
    """Blocks [first, last) of a FLAT_COMPRESSED file inflated on all cores
    (native zlib): `comp` the whole file, `offsets` its block offsets (a
    uint32 array). Into `out` (a writable buffer) when given; returns the
    bytes (or the count written into `out`)."""
    n = min(last * block_size, total_size) - first * block_size
    buf = out if out is not None else bytearray(max(n, 0))
    view = np.frombuffer(buf, dtype=np.uint8)
    c = _u8(comp)
    got = _lib.rc_inflate_blocks(_ptr(c), offsets.ctypes.data, first, last, block_size, total_size,
                                 view.ctypes.data, threads or (os.cpu_count() or 1))
    if got < 0:
        raise ValueError("a compressed block failed to inflate")
    return got if out is not None else bytes(buf)


# ------------------------------------------------------------ SQLite in place

def _arr(ptr, ctype, n, dtype):
    if not n:
        return np.zeros(0, dtype)
    return np.ctypeslib.as_array(ctypes.cast(ptr, ctypes.POINTER(ctype)), shape=(n,)).copy()


class _Cursor:
    def __init__(self, db):
        self._db = db
        self._rows = []

    def execute(self, sql, params=()):
        self._rows = self._db._query(sql, params)
        return self

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def __iter__(self):
        rows, self._rows = self._rows, []
        return iter(rows)


class NativeDb:
    """A read-only SQLite database read in place by the native core: `path`
    from byte `offset`, `length` bytes (0: to the end) -- POI.DB3 straight
    out of the ISO, only the pages a query needs. Small queries go through
    execute() / cursor() like a sqlite3 connection (integer parameters);
    big columns come back as arrays in one pass (columns())."""

    def __init__(self, path, offset=0, length=0):
        self._h = _lib.rc_db_open(os.fsencode(path), int(offset), int(length))
        if not _lib.rc_db_ok(self._h):
            err = _lib.rc_db_error(self._h).decode("utf-8", "replace")
            _lib.rc_db_close(self._h)
            self._h = None
            raise OSError("cannot open database %s: %s" % (path, err))

    def _check(self, h):
        if not h:
            raise RuntimeError(_lib.rc_db_error(self._h).decode("utf-8", "replace"))
        return h

    def _query(self, sql, params=()):
        p = np.asarray([int(v) for v in params], np.int64)
        r = self._check(_lib.rc_db_query(self._h, sql.encode("utf-8"), p.ctypes.data if len(p) else None, len(p)))
        try:
            nr, nc = _I64(0), _I64(0)
            _lib.rc_rows_shape(r, ctypes.byref(nr), ctypes.byref(nc))
            n = nr.value * nc.value
            types = _arr(_lib.rc_rows_types(r), ctypes.c_int8, n, np.int8).tolist()
            ints = _arr(_lib.rc_rows_ints(r), _I64, n, np.int64).tolist()
            floats = _arr(_lib.rc_rows_floats(r), ctypes.c_double, n, np.float64).tolist()
            offs = _arr(_lib.rc_rows_offsets(r), _I64, n + 1, np.int64).tolist()
            data = ctypes.string_at(_lib.rc_rows_data(r), _lib.rc_rows_size(r)) if _lib.rc_rows_size(r) else b""
        finally:
            _lib.rc_rows_free(r)
        cells = []
        for k in range(n):
            t = types[k]
            if t == 1:
                cells.append(ints[k])
            elif t == 2:
                cells.append(floats[k])
            elif t == 3:
                cells.append(data[offs[k]:offs[k + 1]].decode("utf-8", "replace"))
            elif t == 4:
                cells.append(data[offs[k]:offs[k + 1]])
            else:
                cells.append(None)
        ncols = nc.value
        return [tuple(cells[i:i + ncols]) for i in range(0, n, ncols)]

    def execute(self, sql, params=()):
        return _Cursor(self).execute(sql, params)

    def cursor(self):
        return _Cursor(self)

    def columns(self, sql, kinds):
        """`sql`'s columns read in one pass, one kind letter per column:
        'i' integer (NULL -> -1) and 'p' phone number -> int64 arrays, 't'
        text and 'U' upper-cased text -> Blobs (aux 1 where NULL). A '^'
        after a 't' is no query column: that text upper-cased, as a Blob."""
        r = self._check(_lib.rc_db_columns(self._h, sql.encode("utf-8"), kinds.encode("ascii")))
        try:
            n = _lib.rc_cols_nrows(r)
            out = []
            for k, kind in enumerate(kinds):
                if kind in "ip":
                    out.append(_arr(_lib.rc_cols_ints(r, k), _I64, n, np.int64))
                else:
                    out.append(Blob(_lib.rc_cols_take_blob(r, k)))
            return out
        finally:
            _lib.rc_cols_free(r)

    def close(self):
        h, self._h = self._h, None
        if h:
            _lib.rc_db_close(h)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class StringList:
    """A list-like, read-only view of a Blob's items as Python strings
    (None where aux is 1), decoded one at a time on access: millions of
    names without millions of Python objects."""

    def __init__(self, blob):
        self._raw = blob.raw()
        self._offs = blob.offsets()
        aux = blob.aux()
        self._null = aux.astype(bool) if aux is not None else np.zeros(len(blob), bool)
        self._n = len(blob)

    def __len__(self):
        return self._n

    def _item(self, i):
        if self._null[i]:
            return None
        return self._raw[self._offs[i]:self._offs[i + 1] - 1].decode("utf-8", "replace")

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self._item(k) for k in range(*i.indices(self._n))]
        i = int(i)
        if i < 0:
            i += self._n
        if not 0 <= i < self._n:
            raise IndexError(i)
        return self._item(i)

    def __iter__(self):
        for k in range(self._n):
            yield self._item(k)


# ------------------------------------------------------------- route search

class NativeRouter:
    """The route search's graph and A* in the native core (see rns510core.h
    rc_router_*): its tiles are read from the map files (RouteTiles) when
    the search first reaches them."""

    def __init__(self):
        self._h = _lib.rc_router_new()

    def __del__(self):
        h, self._h = getattr(self, "_h", None), None
        if h:
            _lib.rc_router_free(h)

    def clear(self):
        _lib.rc_router_clear(self._h)

    def has_tile(self, layer, tile_id):
        return bool(_lib.rc_router_has_tile(self._h, layer, tile_id))

    def begin(self, variant, mode, avoid_motorways, avoid_ferries, avoid_tolls, radii, src, dst, limit_m,
              max_expanded, block_penalty, blocked_keys, avoid_rects):
        r = np.ascontiguousarray(radii, np.float64)
        bk = np.ascontiguousarray(list(blocked_keys), np.int64).reshape(-1)
        av = np.ascontiguousarray(avoid_rects, np.float64).reshape(-1)
        self._keep = (r, bk, av)
        _lib.rc_router_begin(self._h, variant, mode, int(bool(avoid_motorways)), int(bool(avoid_ferries)),
                             int(bool(avoid_tolls)),
                             r.ctypes.data, src[0], src[1], dst[0], dst[1], float(limit_m), int(max_expanded),
                             float(block_penalty), bk.ctypes.data if len(bk) else None, len(bk) // 2,
                             av.ctypes.data if len(av) else None, len(av) // 4)

    def add_start(self, key, cost, layer, tile_id, edge, fwd):
        _lib.rc_router_add_start(self._h, key[0], key[1], float(cost), layer, tile_id, edge, int(fwd))

    def add_goal(self, key, cost, fwd):
        _lib.rc_router_add_goal(self._h, key[0], key[1], float(cost), int(fwd))

    def run(self):
        """True if a path was found; raises OSError if a tile could not be read."""
        st = _lib.rc_router_run(self._h)
        if st == 3:
            raise OSError("route search: a map tile could not be read")
        return st == 0

    def path(self):
        end = np.zeros(2, np.int64)
        exp = _I64(0)
        n = _lib.rc_router_path(self._h, None, 0, end.ctypes.data, ctypes.byref(exp))
        out = np.empty(max(n, 1), np.int64)
        _lib.rc_router_path(self._h, out.ctypes.data, n, end.ctypes.data, ctypes.byref(exp))
        return out[:n].reshape(-1, 4).tolist(), (int(end[0]), int(end[1])), exp.value


# ------------------------------------------- the router's tiles (rns510tiles.cpp)

_sig("rc_rtiles_new", _P, _I64, _P, _P, _P, _P)
_sig("rc_rtiles_free", None, _P)
_sig("rc_rtiles_set_boxes", None, _P, _I32, _I64, _P, _P, _P, _P, _P)
_sig("rc_rtiles_set_blocked", None, _P, _P, _I64)
_sig("rc_rtiles_cell", _I64, _P, _I32, _I64, _I64, _P, _I64)
_sig("rc_router_set_rtiles", None, _P, _P)
_sig("rc_rtiles_set_source", None, _P, _I32, ctypes.c_char_p, _I64, _I64, _P, _P, _P)
_sig("rc_rtiles_parcel", _I64, _P, _I32, _I64, ctypes.POINTER(_P))
_sig("rc_rtiles_free_parcel", None, _P)
_sig("rc_rtiles_load", _I32, _P, _P, _I32, _I64, _I32)
_sig("rc_rgraph_decode", _P, _P, _I32, _P, _I64)
_sig("rc_rgraph_status", _I32, _P)
_sig("rc_rgraph_ints", _P, _P, _I32, ctypes.POINTER(_I64))
_sig("rc_rgraph_length", _P, _P, ctypes.POINTER(_I64))
_sig("rc_rgraph_along", _P, _P, ctypes.POINTER(_I64))
_sig("rc_rgraph_free", None, _P)

RGRAPH_INTS = ("ax", "ay", "bx", "by", "l2r", "r2l", "klass", "toll", "speed_lr", "speed_rl", "ban_from", "ban_to")


class RouteTiles:
    """The router's tiles straight from the parcel bytes (see rns510core.h
    rc_rtiles_*): eeu.si lookups by seginfo index, the layers' tile boxes
    for the map cells, and the blocked stretch's points."""

    def __init__(self, l2r, r2l, klass, toll):
        a = [np.ascontiguousarray(v, np.uint8) for v in (l2r, r2l, toll)]
        k = np.ascontiguousarray(klass, np.int32)
        self._h = _lib.rc_rtiles_new(len(k), a[0].ctypes.data, a[1].ctypes.data, k.ctypes.data, a[2].ctypes.data)

    def __del__(self):
        h, self._h = getattr(self, "_h", None), None
        if h:
            _lib.rc_rtiles_free(h)

    def set_boxes(self, layer, tile_ids, lon_min, lon_max, lat_min, lat_max):
        ids = np.ascontiguousarray(tile_ids, np.int64)
        b = [np.ascontiguousarray(v, np.float64) for v in (lon_min, lon_max, lat_min, lat_max)]
        _lib.rc_rtiles_set_boxes(self._h, layer, len(ids), ids.ctypes.data, *[v.ctypes.data for v in b])

    def set_blocked(self, points):
        """The blocked stretch's points [(lon, lat), ...] (or an empty list)."""
        p = np.ascontiguousarray(points, np.float64).reshape(-1)
        _lib.rc_rtiles_set_blocked(self._h, p.ctypes.data if len(p) else None, len(p) // 2)

    def cell(self, layer, cx, cy):
        """The sorted tile ids of map cell (cx, cy), as a list."""
        n = _lib.rc_rtiles_cell(self._h, layer, cx, cy, None, 0)
        out = np.empty(max(n, 1), np.int64)
        _lib.rc_rtiles_cell(self._h, layer, cx, cy, out.ctypes.data, n)
        return out[:n].tolist()

    def serve(self, router):
        """NativeRouter `router`'s search looks its map cells and tiles up
        here (keep this object alive as long as `router`)."""
        _lib.rc_router_set_rtiles(router._h, self._h)

    def set_source(self, layer, path, base, entries):
        """Where `layer`'s tiles are: file `path`, the layer's start `base`
        in it, and its directory entries [(offset, declen, complen)] by tile id."""
        e = np.ascontiguousarray(np.asarray(entries, np.int64).reshape(-1, 3).T)
        self._entries = getattr(self, "_entries", {})
        self._entries[layer] = e
        _lib.rc_rtiles_set_source(self._h, layer, os.fsdecode(path).encode("utf-8"), int(base), e.shape[1],
                                  e[0].ctypes.data, e[1].ctypes.data, e[2].ctypes.data)

    def parcel(self, layer, tile_id):
        """Tile `tile_id` of `layer` decompressed (bytes)."""
        p = _P()
        n = _lib.rc_rtiles_parcel(self._h, layer, tile_id, ctypes.byref(p))
        if n < 0:
            raise OSError("map tile %d of layer %d could not be read" % (tile_id, layer))
        try:
            return ctypes.string_at(p, n)
        finally:
            _lib.rc_rtiles_free_parcel(p)

    def load(self, router, layer, tile_id):
        """Reads the tile into NativeRouter `router` (if not there yet);
        returns the graph status (rns510core.h)."""
        st = _lib.rc_rtiles_load(self._h, router._h, layer, tile_id, 0)
        if st < 0:
            raise OSError("map tile %d of layer %d could not be read" % (tile_id, layer))
        return st

    def graph(self, layer, blob):
        """The tile's route graph as numpy arrays: {RGRAPH_INTS name: int64,
        "length": float64, "along": uint8, "status": int}."""
        buf = blob if isinstance(blob, bytes) else bytes(blob)
        g = _lib.rc_rgraph_decode(self._h, layer, _ptr(buf), len(buf))
        try:
            n = _I64(0)
            out = {"status": _lib.rc_rgraph_status(g)}
            for k, name in enumerate(RGRAPH_INTS):
                p = _lib.rc_rgraph_ints(g, k, ctypes.byref(n))
                out[name] = _arr(p, _I64, n.value, np.int64)
            out["length"] = _arr(_lib.rc_rgraph_length(g, ctypes.byref(n)), ctypes.c_double, n.value, np.float64)
            out["along"] = _arr(_lib.rc_rgraph_along(g, ctypes.byref(n)), ctypes.c_uint8, n.value, np.uint8)
        finally:
            _lib.rc_rgraph_free(g)
        return out

# ------------------------------------------------------- firmware menu drawing

_sig("rc_alpha_over", None, _P, _I32, _I32, _P, _I32, _I32, _I32, _I32)


class _ArrowArray(ctypes.Structure):
    pass


_ArrowArray._fields_ = [("length", _I64), ("null_count", _I64), ("offset", _I64), ("n_buffers", _I64),
                        ("n_children", _I64), ("buffers", ctypes.POINTER(_P)),
                        ("children", ctypes.POINTER(ctypes.POINTER(_ArrowArray))),
                        ("dictionary", ctypes.POINTER(_ArrowArray)), ("release", _P), ("private_data", _P)]
_capsule_pointer = ctypes.pythonapi.PyCapsule_GetPointer
_capsule_pointer.restype = _P
_capsule_pointer.argtypes = [ctypes.py_object, ctypes.c_char_p]


class Pixels:
    """The pixels of an RGBA PIL image in place (Pillow's zero-copy Arrow
    export: one block, rows back to back): .addr, .w, .h. The object keeps
    the image; keep it while the address is used."""

    __slots__ = ("_im", "_cap", "addr", "w", "h")

    def __init__(self, im):
        if im.mode != "RGBA":
            raise ValueError("Pixels needs an RGBA image, not %s" % im.mode)
        if im.readonly:
            # Pillow cannot export the memory of an image that shares a
            # buffer (Image.fromarray / frombuffer); its .copy() owns its pixels
            raise ValueError("Pixels needs an image owning its pixels (use .copy())")
        self._im = im
        _schema, self._cap = im.__arrow_c_array__()
        a = _ArrowArray.from_address(_capsule_pointer(self._cap, b"arrow_array"))
        # fixed-size list of 4 uint8 per pixel: the bytes are the child's data buffer
        c = a.children[0].contents
        self.w, self.h = im.size
        if a.n_children != 1 or c.offset or c.length != 4 * self.w * self.h:
            raise ValueError("unexpected Arrow layout of an RGBA image")
        self.addr = c.buffers[1]


def alpha_over(dst, src, x, y):
    """PIL's dst.alpha_composite(src, (x, y)) done in place on Pixels."""
    _lib.rc_alpha_over(dst.addr, dst.w, dst.h, src.addr, src.w, src.h, int(x), int(y))


# ------------------------------------------- area naming / drawing (rns510draw)

_D = ctypes.c_double
_sig("rc_rdidx_build", _P, _P, _P, _I64, _P, _I64, _I64, _I64, _D, _D, _D, _D, _D)
_sig("rc_rdidx_free", None, _P)
_sig("rc_rdidx_records", _I64, _P)
_sig("rc_rdidx_names", _P, _P)
_sig("rc_rdidx_match", None, _P, _P, _I64, _D, _P)
_sig("rc_rdidx_exact_ids", _I64, _P, _P)
_sig("rc_record_names", _P, _P, _I64, _I64, _I64, _I64, _P, _I64)
_sig("rc_masked_distinct_names", _P, _P, _I64, _I64, _I64, _I64, _P)
_sig("rc_project", None, _P, _I64, _P, _I64, _I64, _D, _D, _D, _D, _I32, _D, _D, _D, _D, _P, _P)
_sig("rc_range_vertices", _I64, _P, _P, _P, _I64, _I32, _D, _P)
_sig("rc_oneway_symbols", _I64, _P, _P, _P, _P, _P, _I64, _D, _D, _D, _P, _I64)
_sig("rc_box_query", _I64, _P, _P, _P, _P, _P, _I64, _D, _D, _D, _D, _D, _I32, _D, _P)


class RdAreaIndex:
    """The eeu.rd records inside a lon/lat box as a road-name index (see
    rns510core.h rc_rdidx_*): `names` (distinct, byte order), `match()`
    names points (exact record, else nearest within the tolerance)."""

    def __init__(self, lon_i, lat_i, body, rec_size, name_off, name_size, bbox, cell_deg):
        lo = np.ascontiguousarray(lon_i, np.int32)
        la = np.ascontiguousarray(lat_i, np.int32)
        buf = _u8(body)
        self._h = _lib.rc_rdidx_build(lo.ctypes.data, la.ctypes.data, len(lo), _ptr(buf), rec_size, name_off,
                                      name_size, *[float(v) for v in bbox], float(cell_deg))
        if not self._h:
            raise MemoryError("native core returned no index")
        self.bbox = tuple(bbox)
        self.cell_deg = cell_deg
        self.record_count = _lib.rc_rdidx_records(self._h)
        self.names = Blob(_lib.rc_rdidx_names(self._h)).to_list()

    def __del__(self):
        h, self._h = getattr(self, "_h", None), None
        if h:
            _lib.rc_rdidx_free(h)

    def match(self, xy, tol_deg):
        """Name id (int32, -1 = none) of each point of an (n, 2) lon/lat array."""
        pts = np.ascontiguousarray(xy, np.float64).reshape(-1, 2)
        out = np.empty(len(pts), np.int32)
        if len(pts):
            _lib.rc_rdidx_match(self._h, pts.ctypes.data, len(pts), float(tol_deg), out.ctypes.data)
        return out

    def exact_names(self):
        """Distinct names of the exact (lon_i, lat_i) entries (one per
        coordinate, the last record's), sorted."""
        n = _lib.rc_rdidx_exact_ids(self._h, None)
        ids = np.empty(max(n, 1), np.int32)
        _lib.rc_rdidx_exact_ids(self._h, ids.ctypes.data)
        return sorted(self.names[i] for i in ids[:n].tolist())


def record_names(body, nrec, rec_size, name_off, name_size, ids):
    """Name fields (Latin-1, cut at the first NUL) of records `ids`: a list,
    None where an id is outside [0, nrec)."""
    ids = np.ascontiguousarray(ids, np.int64)
    if not len(ids):
        return []
    buf = _u8(body)
    blob = Blob(_lib.rc_record_names(_ptr(buf), nrec, rec_size, name_off, name_size, ids.ctypes.data, len(ids)))
    names = blob.to_list()
    for i in np.flatnonzero(blob.aux()).tolist():
        names[i] = None
    return names


def masked_distinct_names(body, nrec, rec_size, name_off, name_size, mask):
    """Distinct name fields (Latin-1, cut at the first NUL; empty included)
    of the records where the bool array `mask` is set, sorted, as a Blob."""
    m = np.ascontiguousarray(mask, np.bool_)
    if len(m) < nrec:
        raise ValueError("mask shorter than the record count")
    buf = _u8(body)
    return Blob(_lib.rc_masked_distinct_names(_ptr(buf), nrec, rec_size, name_off, name_size, m.ctypes.data))


def project(lons, lats, clon, clat, cos_lat, scale, rotation, w2, h2):
    """No-pan canvas coordinates (xs, ys) of float64 lon/lat arrays;
    `rotation` None or (cos, sin) of the map turn."""
    lons = np.asarray(lons, np.float64)
    lats = np.asarray(lats, np.float64)
    if lons.ndim != 1 or lons.strides[0] % 8:
        lons = np.ascontiguousarray(lons).reshape(-1)
    if lats.ndim != 1 or lats.strides[0] % 8:
        lats = np.ascontiguousarray(lats).reshape(-1)
    n = len(lons)
    xs = np.empty(n, np.float64)
    ys = np.empty(n, np.float64)
    if n:
        rc, rs = rotation if rotation is not None else (1.0, 0.0)
        _lib.rc_project(lons.ctypes.data, lons.strides[0] // 8, lats.ctypes.data, lats.strides[0] // 8, n,
                        float(clon), float(clat), float(cos_lat), float(scale), int(rotation is not None),
                        float(rc), float(rs), float(w2), float(h2), xs.ctypes.data, ys.ctypes.data)
    return xs, ys


def range_vertices(cx, cy, bounds, kind, off):
    """GL vertex buffer (float64) of half-open point ranges `bounds` (int64
    a0, b0, a1, b1 ...) of the projected points cx / cy: kind 0 edges,
    1 divided edges (offset `off` px to both sides), 2 dots."""
    b = np.ascontiguousarray(bounds, np.int64)
    nr = len(b) // 2
    n = _lib.rc_range_vertices(cx.ctypes.data, cy.ctypes.data, b.ctypes.data, nr, kind, float(off), None)
    out = np.empty(n, np.float64)
    if n:
        _lib.rc_range_vertices(cx.ctypes.data, cy.ctypes.data, b.ctypes.data, nr, kind, float(off), out.ctypes.data)
    return out


def oneway_symbols(xs, ys, starts, segs, fwd, w, h, step):
    """One-way symbol positions [(x, y, ux, uy)] along segments `segs` (see
    rns510core.h rc_oneway_symbols)."""
    xs = np.ascontiguousarray(xs, np.float64)
    ys = np.ascontiguousarray(ys, np.float64)
    st = np.ascontiguousarray(starts, np.int64)
    sg = np.ascontiguousarray(segs, np.int64)
    fw = np.ascontiguousarray(fwd, np.uint8)
    if not len(sg):
        return []
    cap = 256
    while True:
        out = np.empty(4 * cap, np.float64)
        n = _lib.rc_oneway_symbols(xs.ctypes.data, ys.ctypes.data, st.ctypes.data, sg.ctypes.data, fw.ctypes.data,
                                   len(sg), float(w), float(h), float(step), out.ctypes.data, cap)
        if n <= cap:
            return [tuple(r) for r in out[:4 * n].reshape(-1, 4).tolist()]
        cap = n


def box_query(lon_min, lon_max, lat_min, lat_max, area, q_lon_min, q_lon_max, q_lat_min, q_lat_max, min_area,
              max_area=None):
    """Indices (int64, ascending) of the boxes (float64 arrays) meeting the
    query box with min_area <= area (<= max_area when given)."""
    cols = [np.ascontiguousarray(a, np.float64) for a in (lon_min, lon_max, lat_min, lat_max, area)]
    n = len(cols[0])
    out = np.empty(max(n, 1), np.int64)
    c = _lib.rc_box_query(*[a.ctypes.data for a in cols], n, float(q_lon_min), float(q_lon_max), float(q_lat_min),
                          float(q_lat_max), float(min_area), int(max_area is not None),
                          float(max_area) if max_area is not None else 0.0, out.ctypes.data)
    return out[:c]


# ------------------------------------- loads after the disc opens (rns510loads)

_sig("rc_morton_decode", None, _P, _I64, _P, _P)
_sig("rc_prd_ranges", _P, _P, _P, _I64, _I64, _I64, _I64, _I32)
_sig("rc_rd_distinct_names", _P, _P, _I64, _I64, _I64, _I64)


def morton_decode(coords):
    """(lon, lat) float64 arrays of POI.DB3 Coordinate values (int64 Morton
    codes), in degrees."""
    c = np.ascontiguousarray(coords, np.int64)
    lon = np.empty(len(c), np.float64)
    lat = np.empty(len(c), np.float64)
    if len(c):
        _lib.rc_morton_decode(c.ctypes.data, len(c), lon.ctypes.data, lat.ctypes.data)
    return lon, lat


def prd_ranges(comp, offsets, n_blocks, block_size, total_size, header=94, threads=None):
    """eeuz.prd's house-number ranges in one native pass over the compressed
    file `comp` (its block `offsets`, a uint32 array): (road ids, min, max)
    uint32 arrays, one row per road with a range, sorted by road id."""
    c = _u8(comp)
    offs = np.ascontiguousarray(offsets, np.uint32)
    r = _lib.rc_prd_ranges(_ptr(c), offs.ctypes.data, int(n_blocks), int(block_size), int(total_size), int(header),
                           threads or (os.cpu_count() or 1))
    if not r:
        raise ValueError("a compressed eeuz.prd block failed to inflate")
    try:
        nr, nc = _I64(0), _I64(0)
        _lib.rc_ints_shape(r, ctypes.byref(nr), ctypes.byref(nc))
        n = nr.value
        flat = np.ctypeslib.as_array(ctypes.cast(_lib.rc_ints_data(r), ctypes.POINTER(_I64)), shape=(3 * n,)) \
            if n else np.zeros(0, np.int64)
        return tuple(flat[k * n:(k + 1) * n].astype(np.uint32) for k in range(3))
    finally:
        _lib.rc_ints_free(r)


def rd_distinct_names(body, n, rec_size, off, size):
    """The distinct non-empty name fields (Latin-1, cut at the first NUL) of
    n fixed records, UTF-8 in byte order, as a Blob (one native pass)."""
    buf = _u8(body)
    return Blob(_lib.rc_rd_distinct_names(_ptr(buf), int(n), int(rec_size), int(off), int(size)))

# ---------------------------------------- drawing tiles (rns510tiles_draw.cpp)

_sig("rc_dtile_decode", _P, _P, _I64)
_sig("rc_dtile_status", _I32, _P)
_sig("rc_dtile_pack", _I64, _P, _P, _P)
_sig("rc_dtile_xy", _P, _P, ctypes.POINTER(_I64))
_sig("rc_dtile_free", None, _P)

DTILE_ARRAYS = ("starts", "left", "right", "seginfo", "road_id", "marker", "speed", "speed_lr", "speed_rl",
                "ban_from", "ban_to", "ban_side", "ban_multi", "path_off", "path", "keep",
                "raw_left", "raw_right", "raw_marker", "node_id", "node_count", "node_pt", "info")


def draw_tile(raw):
    """One decompressed tile's drawing arrays (rns510core.h rc_dtile_*):
    (status, {name: int64 array} for DTILE_ARRAYS, xy (N, 2) float64);
    status 0 decoded, 1 the tile does not decode, 2 the segment decoder
    refused it."""
    buf = _u8(raw)
    h = _lib.rc_dtile_decode(_ptr(buf), len(buf))
    try:
        status = _lib.rc_dtile_status(h)
        if status:
            return status, None, None
        sizes = np.empty(len(DTILE_ARRAYS), np.int64)
        total = _lib.rc_dtile_pack(h, sizes.ctypes.data, None)
        flat = np.empty(max(total, 1), np.int64)
        _lib.rc_dtile_pack(h, None, flat.ctypes.data)
        n = _I64(0)
        p = _lib.rc_dtile_xy(h, ctypes.byref(n))
        xy = _arr(p, ctypes.c_double, n.value, np.float64).reshape(-1, 2)
    finally:
        _lib.rc_dtile_free(h)
    ends = np.cumsum(sizes)
    return 0, {k: flat[e - s:e] for k, s, e in zip(DTILE_ARRAYS, sizes.tolist(), ends.tolist())}, xy
