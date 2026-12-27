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
_sig("rc_db_int_columns", _P, _P, ctypes.c_char_p, _I64)
_sig("rc_db_phone_column", _P, _P, ctypes.c_char_p)
_sig("rc_ints_shape", None, _P, ctypes.POINTER(_I64), ctypes.POINTER(_I64))
_sig("rc_ints_data", _P, _P)
_sig("rc_ints_free", None, _P)
_sig("rc_db_text_column", _P, _P, ctypes.c_char_p)
_sig("rc_prd_stream_new", _P, _I64)
_sig("rc_prd_stream_feed", None, _P, _P, _I64)
_sig("rc_prd_stream_finish", _P, _P)
_sig("rc_router_new", _P)
_sig("rc_router_free", None, _P)
_sig("rc_router_clear", None, _P)
_sig("rc_router_has_tile", _I32, _P, _I32, _I64)
_sig("rc_router_add_tile", None, _P, _I32, _I64, _I64, _P, _P, _P, _P, _P, _P, _P, _P, _P, _P, _P, _P, _I64, _P, _P)
_sig("rc_router_set_cell", None, _P, _I32, _I64, _I64, _P, _I64)
_sig("rc_router_begin", None, _P, _I32, _I32, _I32, _I32, _I32, _P, _I64, _I64, _I64, _I64, ctypes.c_double,
     _I64, ctypes.c_double, _P, _I64, _P, _I64)
_sig("rc_router_add_start", None, _P, _I64, _I64, ctypes.c_double, _I32, _I64, _I32, _I32)
_sig("rc_router_add_goal", None, _P, _I64, _I64, ctypes.c_double, _I32)
_sig("rc_router_run", _I32, _P)
_sig("rc_router_need", _I64, _P, _P, _I64)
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


class PrdStream:
    """eeuz.prd's house-number ranges walked piece by piece (see
    rns510core.h): feed() the decompressed file in order, then finish() ->
    (road ids, min, max) uint32 arrays of the records with a range, in file
    order -- without ever holding the whole decompressed file."""

    def __init__(self, header=94):
        self._h = _lib.rc_prd_stream_new(header)

    def feed(self, data):
        buf = data if isinstance(data, bytes) else bytes(data)
        _lib.rc_prd_stream_feed(self._h, _ptr(buf), len(buf))

    def finish(self):
        r, self._h = _lib.rc_prd_stream_finish(self._h), None
        try:
            nr, nc = _I64(0), _I64(0)
            _lib.rc_ints_shape(r, ctypes.byref(nr), ctypes.byref(nc))
            flat = _arr(_lib.rc_ints_data(r), _I64, 3 * nr.value, np.int64)
        finally:
            _lib.rc_ints_free(r)
        n = nr.value
        return tuple(flat[k * n:(k + 1) * n].astype(np.uint32) for k in range(3))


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
    big columns come back as arrays (int_columns(), phone_column(),
    text_column())."""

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

    def int_columns(self, sql, missing=0):
        """Every column of `sql`'s result as an int64 array (NULL -> missing)."""
        r = self._check(_lib.rc_db_int_columns(self._h, sql.encode("utf-8"), int(missing)))
        try:
            nr, nc = _I64(0), _I64(0)
            _lib.rc_ints_shape(r, ctypes.byref(nr), ctypes.byref(nc))
            flat = _arr(_lib.rc_ints_data(r), _I64, nr.value * nc.value, np.int64)
        finally:
            _lib.rc_ints_free(r)
        return [flat[k * nr.value:(k + 1) * nr.value] for k in range(nc.value)]

    def phone_column(self, sql):
        r = self._check(_lib.rc_db_phone_column(self._h, sql.encode("utf-8")))
        try:
            nr, nc = _I64(0), _I64(0)
            _lib.rc_ints_shape(r, ctypes.byref(nr), ctypes.byref(nc))
            return _arr(_lib.rc_ints_data(r), _I64, nr.value, np.int64)
        finally:
            _lib.rc_ints_free(r)

    def text_column(self, sql):
        """One text column as a Blob (aux 1 where NULL)."""
        return Blob(self._check(_lib.rc_db_text_column(self._h, sql.encode("utf-8"))))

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
    rc_router_*): tiles are added as edge arrays, the search is resumed
    after handing over the cells / tiles it asks for."""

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

    def add_tile(self, layer, tile_id, ax, ay, bx, by, length, l2r, r2l, klass, toll, speed_lr, speed_rl,
                 along, ban_from, ban_to):
        a = [np.ascontiguousarray(v, np.int64) for v in (ax, ay, bx, by, speed_lr, speed_rl)]
        ln = np.ascontiguousarray(length, np.float64)
        u8 = [np.ascontiguousarray(v, np.uint8) for v in (l2r, r2l, toll)]
        kl = np.ascontiguousarray(klass, np.int32)
        al = np.ascontiguousarray(along, np.uint8) if along is not None else None
        bf = np.ascontiguousarray(ban_from, np.int64)
        bt = np.ascontiguousarray(ban_to, np.int64)
        m = len(ln)
        _lib.rc_router_add_tile(self._h, layer, tile_id, m, a[0].ctypes.data, a[1].ctypes.data, a[2].ctypes.data,
                                a[3].ctypes.data, ln.ctypes.data, u8[0].ctypes.data, u8[1].ctypes.data,
                                kl.ctypes.data, u8[2].ctypes.data, a[4].ctypes.data, a[5].ctypes.data,
                                al.ctypes.data if al is not None else None, len(bf),
                                bf.ctypes.data if len(bf) else None, bt.ctypes.data if len(bt) else None)

    def set_cell(self, layer, cx, cy, tile_ids):
        ids = np.ascontiguousarray(tile_ids, np.int64)
        _lib.rc_router_set_cell(self._h, layer, cx, cy, ids.ctypes.data if len(ids) else None, len(ids))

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
        return _lib.rc_router_run(self._h)

    def need(self):
        n = _lib.rc_router_need(self._h, None, 0)
        out = np.empty(max(n, 1), np.int64)
        _lib.rc_router_need(self._h, out.ctypes.data, n)
        return out[:n].reshape(-1, 3).tolist()

    def path(self):
        end = np.zeros(2, np.int64)
        exp = _I64(0)
        n = _lib.rc_router_path(self._h, None, 0, end.ctypes.data, ctypes.byref(exp))
        out = np.empty(max(n, 1), np.int64)
        _lib.rc_router_path(self._h, out.ctypes.data, n, end.ctypes.data, ctypes.byref(exp))
        return out[:n].reshape(-1, 4).tolist(), (int(end[0]), int(end[1])), exp.value
