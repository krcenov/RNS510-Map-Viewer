"""Reader for eeu.il (`intersectionListFile`): road-name entries tied to
the eeuz.mp0 junction where the road meets another one.

Format write-up: GitHub wiki page "eeu-il-Name-Intersection-Index".

Entry (eeu.mod field names): u32 LE `roadID` (eeu.rd record index), u32 LE
`vnodeID` (eeuz.mp0 tile index << 12 | node id), 3-byte `prefix` (0 on the
reference disc), NUL-terminated name.
"""

import numpy as np

HEADER_SIZE = 94
ENTRY_FIXED = 11
VNODE_NODE_BITS = 12


def _read_all(path):
    if hasattr(path, "image_path") and hasattr(path, "offset"):
        with open(path.image_path, "rb") as f:
            f.seek(path.offset)
            return f.read(path.length)
    with open(path, "rb") as f:
        return f.read()


class IntersectionList:
    """All eeu.il entries as arrays, plus a junction index. `path` may be a
    filesystem path or an rns510_iso.IsoFileRef."""

    def __init__(self, path):
        data = _read_all(path)
        self.data = data
        offsets = []
        pos, end = HEADER_SIZE, len(data)
        find = data.find
        while pos + ENTRY_FIXED <= end:
            nul = find(b"\x00", pos + ENTRY_FIXED)
            if nul < 0:
                break
            offsets.append(pos)
            pos = nul + 1
        self.offsets = np.array(offsets, np.int64)
        raw = np.frombuffer(data, np.uint8)
        o = self.offsets
        u32 = lambda k: (raw[o + k].astype(np.int64) | raw[o + k + 1].astype(np.int64) << 8 |
                         raw[o + k + 2].astype(np.int64) << 16 | raw[o + k + 3].astype(np.int64) << 24)
        self.road = u32(0)
        self.vnode = u32(4)
        order = np.argsort(self.vnode, kind="stable")
        self._by_vnode = order
        self._vnode_sorted = self.vnode[order]
        self._by_name = None

    def __len__(self):
        return len(self.offsets)

    def name(self, i):
        """Entry i's name (latin-1)."""
        start = int(self.offsets[i]) + ENTRY_FIXED
        return self.data[start:self.data.index(b"\x00", start)].decode("latin-1", errors="replace")

    def entries_at(self, tile, node):
        """[(entry index, roadID, name)] of the entries at mp0 junction
        (tile, node)."""
        v = (int(tile) << VNODE_NODE_BITS) | int(node)
        a, b = np.searchsorted(self._vnode_sorted, [v, v + 1])
        return [(int(i), int(self.road[i]), self.name(int(i))) for i in self._by_vnode[a:b]]

    def entries_named(self, name):
        """Indices of the entries whose name is exactly `name` (str, matched
        as stored: upper-case latin-1). Builds a name index on first use
        (about 1-2 s for the reference disc)."""
        if self._by_name is None:
            by_name = {}
            data = self.data
            for i, o in enumerate(self.offsets.tolist()):
                start = o + ENTRY_FIXED
                key = data[start:data.index(b"\x00", start)]
                by_name.setdefault(key, []).append(i)
            self._by_name = by_name
        return self._by_name.get(name.encode("latin-1", errors="replace"), [])
