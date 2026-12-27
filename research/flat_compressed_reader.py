"""
Reader for RNS510 FLAT_COMPRESSED (files.cfg compressionType=1) files:
eeuz.rt, eeuz.rl, eeuz.prl, eeuz.prd, eeuz.cl, eeuz.ct, eeuz.pct, eeuz.pca.

Format (fully verified against eeuz.pca and eeuz.rt -- decompressing all
blocks and concatenating reproduces a file starting with the standard
94-byte "SIEMENS" header, byte-identical in the pca case to the whole
uncompressed logical file):

  offset 0   : 3 bytes ASCII magic "zip"
  offset 3   : 1 byte version (=1 observed everywhere)
  offset 4   : uint32 LE block_size  -- uncompressed block size, 3072 in
               every file examined (pca/rt/rl/prl/cl)
  offset 8   : uint32 LE total_uncompressed_size -- size of the logical
               (original NOT_COMPRESSED-equivalent) file
  offset 12  : uint32 LE val3 -- meaning not fully confirmed; for the
               3-block eeuz.pca it exactly equals the first block's
               COMPRESSED size (1233), but this does not hold for larger
               files (rt: val3=1352, but offs[1]-offs[0]=911) so it is
               probably NOT simply "size of block 0" in general -- treat
               as unknown/reserved, not required for decoding.
  offset 16  : offset table, (n_blocks + 1) x uint32 LE, where
               n_blocks = ceil(total_uncompressed_size / block_size).
               offs[i] = file offset where compressed block i begins;
               offs[n_blocks] == total FILE size (of the .z file itself).
               Each block is an independent raw zlib (RFC1950, has the
               0x78 header) stream; decompressing block i yields exactly
               block_size bytes, except the last block which yields
               total_uncompressed_size % block_size (or block_size if
               it divides evenly).

Usage:
    import flat_compressed_reader as fcr
    doc = fcr.open_flat(r"D:\\DB\\eeuz.rt")
    data = fcr.decompress_all(doc)          # full logical file, bytes
    block = fcr.decompress_block(doc, 5)    # just block 5
"""

import os
import struct
from dataclasses import dataclass


def _open(path):
    """Return a context-manager binary handle for `path` -- a plain
    filesystem path (str/os.PathLike, opened normally), or an
    rns510_iso.IsoFileRef (duck-typed here, no import, to keep this
    module dependency-free -- same pattern as research/
    map_compressed_reader.py's own `_open()`): presents a windowed view
    over just its own byte range inside a bigger ISO image, so
    open_flat() can address a FLAT_COMPRESSED file directly inside the
    ISO with NO extraction to a temp file first (README §4
    "direct-from-ISO reading")."""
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


@dataclass
class FlatDoc:
    data: bytes          # raw bytes of the .z file (mmap-friendly if needed)
    version: int
    block_size: int
    total_size: int
    val3: int
    offsets: tuple        # n_blocks+1 uint32 file offsets


def open_flat(path):
    with _open(path) as f:
        data = f.read()
    assert data[:3] == b"zip", f"unexpected magic {data[:3]!r}"
    version = data[3]
    block_size, total_size, val3 = struct.unpack_from("<3I", data, 4)
    n_blocks = -(-total_size // block_size)  # ceil
    offsets = struct.unpack_from(f"<{n_blocks+1}I", data, 16)
    assert offsets[-1] == len(data), (
        f"offset table end {offsets[-1]} != file size {len(data)} "
        "(block_size guess or header parsing is wrong for this file)"
    )
    return FlatDoc(data, version, block_size, total_size, val3, offsets)


def decompress_range(doc: FlatDoc, start_block: int, end_block: int) -> bytes:
    """Blocks [start_block, end_block) of the logical file (native zlib, all
    cores)."""
    import native_core
    import numpy as np
    offs = np.asarray(doc.offsets, dtype=np.uint32)
    return native_core.inflate_blocks(doc.data, offs, start_block, end_block, doc.block_size, doc.total_size)


def decompress_all(doc: FlatDoc, threads: int | None = None) -> bytes:
    """The whole logical file, inflated on all cores in the native core."""
    import native_core
    import numpy as np
    offs = np.asarray(doc.offsets, dtype=np.uint32)
    n_blocks = len(doc.offsets) - 1
    return native_core.inflate_blocks(doc.data, offs, 0, n_blocks, doc.block_size, doc.total_size,
                                      threads=threads)


def iter_decompressed(doc: FlatDoc, piece_blocks: int = 8192, threads: int | None = None):
    """The logical file in order, as pieces of `piece_blocks` blocks each
    (each piece inflated on all cores in the native core) -- for walking a
    big file without holding all of it."""
    import native_core
    import numpy as np
    offs = np.asarray(doc.offsets, dtype=np.uint32)
    n_blocks = len(doc.offsets) - 1
    buf = bytearray(piece_blocks * doc.block_size)
    for a in range(0, n_blocks, piece_blocks):
        b = min(a + piece_blocks, n_blocks)
        n = native_core.inflate_blocks(doc.data, offs, a, b, doc.block_size, doc.total_size, out=buf,
                                       threads=threads)
        yield memoryview(buf)[:n]


def byte_offset_to_block(doc: FlatDoc, logical_offset: int):
    """Given a byte offset into the logical uncompressed file, return
    (block_index, offset_within_decompressed_block)."""
    return divmod(logical_offset, doc.block_size)
