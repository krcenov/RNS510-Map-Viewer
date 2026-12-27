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
_sig("rc_prd_count", _I64, _P, _I64, _I64)
_sig("rc_prd_fill", _I64, _P, _I64, _I64, _P, _P, _P, _I64)
_sig("rc_kd_tile_boxes", _I64, _P, _I64, _I32, _I32, _I32, _I32, _I64, _P, _P, _P, _P)
_sig("rc_parcel_decode", _P, _P, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64, _I64,
     _I64, _I64)
_sig("rc_parcel_array", _P, _P, _I32, ctypes.POINTER(_I64))
_sig("rc_parcel_free", None, _P)
_sig("rc_parcel_pack", _I64, _P, _P, _P)
_sig("rc_parse_ints", _I64, _P, _I64, ctypes.c_char, _I64, _P, _I64)
_sig("rc_parse_phones", _I64, _P, _I64, ctypes.c_char, _P, _I64)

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


def blob_from_strings(strings):
    """A Blob of Python strings (each without NUL)."""
    strings = list(strings)
    if not strings:
        one_empty = Blob(_lib.rc_blob_from_joined(_ptr(b"\0"), 0, b"\0"))
        return distinct(one_empty)          # no items
    data = "\0".join(strings).encode("utf-8")
    return Blob(_lib.rc_blob_from_joined(_ptr(data), len(data), b"\0"))


def blob_from_text(text, sep):
    """A Blob of the fields of `text` (str or UTF-8 bytes) split at `sep`."""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    keep = data + b"\0"               # alive for the call
    return Blob(_lib.rc_blob_from_joined(_ptr(keep), len(data), sep.encode()))


def fixed_names(body, n, rec_size, off, size, encoding):
    """Name fields of n fixed-size records (encoding 0 Latin-1, 1 UTF-8 else
    Latin-1), cut at the first NUL, as a Blob in record order."""
    buf = body if isinstance(body, (bytes, np.ndarray)) else bytes(body)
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
    buf = body if isinstance(body, bytes) else bytes(body)
    return Blob(_lib.rc_il_entries(_ptr(buf), len(buf)))


def prd_ranges(data, header=94):
    """eeuz.prd (decompressed, header included): road id, min, max (uint32
    arrays) of every record with a house-number range, in file order."""
    buf = data if isinstance(data, (bytes, np.ndarray)) else bytes(data)
    p = _ptr(buf)
    n = _lib.rc_prd_count(p, len(buf), header)
    ids, lo, hi = (np.empty(n, np.uint32) for _ in range(3))
    _lib.rc_prd_fill(p, len(buf), header, ids.ctypes.data, lo.ctypes.data, hi.ctypes.data, n)
    return ids, lo, hi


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


def _fields(text):
    return text if isinstance(text, bytes) else text.encode("utf-8")


def parse_ints(text, sep, missing=0, count=None):
    """The integer fields of `text` split at `sep` (empty -> `missing`)."""
    t = _fields(text)
    cap = count if count is not None else t.count(sep.encode()) + 1
    out = np.empty(max(cap, 1), np.int64)
    n = _lib.rc_parse_ints(_ptr(t), len(t), sep.encode(), missing, out.ctypes.data, cap)
    return out[:min(n, cap)]


def parse_phones(text, sep, count=None):
    """Phone fields: the number for 1..18 ASCII digits, else 0."""
    t = _fields(text)
    cap = count if count is not None else t.count(sep.encode()) + 1
    out = np.empty(max(cap, 1), np.int64)
    n = _lib.rc_parse_phones(_ptr(t), len(t), sep.encode(), out.ctypes.data, cap)
    return out[:min(n, cap)]
