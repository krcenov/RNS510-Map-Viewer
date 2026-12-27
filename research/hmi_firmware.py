"""Head-unit HMI screens rendered from the firmware's own data (A_HDD.frg):
screen layouts from vdo/rns/ui/PresSpaceManager (one builder method per
screen, run here by a small bytecode interpreter), button appearances, the
HighLine skin images (DDB), image definitions, colour table, VW Thesis fonts
and the English texts.

Details: wiki HMI Menus and Texts."""

import os
import collections.abc
import re
import struct
import zlib

import numpy as np

import native_core

SCREEN_W, SCREEN_H = 800, 480
_PS_CLASS = "vdo/rns/ui/PresSpaceManager.class"
_APPEAR_CLASS = "vdo/rns/uig/gen/op/std/AppearancePlugin.class"
_TEXTCOLOR_CLASS = "vdo/rns/uig/gen/op/std/TextColorPlugin.class"
_PS_DESC = "()Lvdo/mex/out/gfx/GraphicPresSpaceInterface;"


# ------------------------------------------------------------ class files

def parse_class(data):
    """(constant pool, {name+descriptor: code bytes}) of a .class file."""
    n = struct.unpack_from(">H", data, 8)[0]
    cp, i, k = [None] * n, 10, 1
    while k < n:
        t = data[i]
        if t == 1:
            ln = struct.unpack_from(">H", data, i + 1)[0]
            cp[k] = ("U", data[i + 3:i + 3 + ln].decode("utf-8", "replace"))
            i += 3 + ln
        elif t in (3, 4):
            cp[k] = ("I", struct.unpack_from(">i" if t == 3 else ">f", data, i + 1)[0])
            i += 5
        elif t in (5, 6):
            cp[k] = ("J", struct.unpack_from(">q" if t == 5 else ">d", data, i + 1)[0])
            i += 9
            k += 1
        elif t in (7, 8, 16):
            cp[k] = ("C" if t == 7 else ("S" if t == 8 else "M"), struct.unpack_from(">H", data, i + 1)[0])
            i += 3
        elif t in (9, 10, 11, 12):
            cp[k] = ("R" if t != 12 else "N", struct.unpack_from(">HH", data, i + 1))
            i += 5
        elif t == 15:
            i += 4
        elif t == 18:
            i += 5
        else:
            raise ValueError("constant tag %d" % t)
        k += 1
    i += 6
    ni = struct.unpack_from(">H", data, i)[0]
    i += 2 + 2 * ni

    def skip_members(i, keep):
        cnt = struct.unpack_from(">H", data, i)[0]
        i += 2
        out = {}
        for _ in range(cnt):
            _acc, ni_, di_, ac = struct.unpack_from(">HHHH", data, i)
            i += 8
            for _ in range(ac):
                an, al = struct.unpack_from(">HI", data, i)
                if keep and cp[an][1] == "Code":
                    cl = struct.unpack_from(">I", data, i + 10)[0]
                    out[cp[ni_][1] + cp[di_][1]] = data[i + 14:i + 14 + cl]
                i += 6 + al
        return i, out
    i, _ = skip_members(i, False)
    _, methods = skip_members(i, True)
    return cp, methods


def _member(cp, idx):
    """(class, name, descriptor) of a Fieldref/Methodref constant."""
    ci, nti = cp[idx][1]
    cls = cp[cp[ci][1]][1]
    ni, di = cp[nti][1]
    return cls, cp[ni][1], cp[di][1]


def _nargs(desc):
    args = desc[1:desc.index(")")]
    n, i = 0, 0
    while i < len(args):
        c = args[i]
        if c == "L":
            i = args.index(";", i)
        elif c == "[":
            i += 1
            continue
        n += 1
        i += 1
    return n, not desc.endswith(")V")


class Node:
    """A widget created by a builder method."""
    __slots__ = ("cls", "name", "props", "children", "init")

    def __init__(self, cls):
        self.cls = cls
        self.name = None
        self.props = {}
        self.children = []
        self.init = []

    def to_dict(self):
        d = {"cls": self.cls.rsplit("/", 1)[-1], "name": self.name}
        d.update(self.props)
        if self.children:
            d["children"] = [c.to_dict() for c in self.children]
        return d


_GEOMETRY = ("java/awt/Point", "java/awt/Dimension", "java/awt/Rectangle")


def _plain(v):
    if isinstance(v, Node) and v.cls in _GEOMETRY:
        return [_plain(x) for x in v.init]   # x, y[, w, h]
    if isinstance(v, Node):
        return v.init[0] if v.init and not isinstance(v.init[0], Node) else v.cls.rsplit("/", 1)[-1]
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def interpret(cp, code, this=None, fields=None):
    """Run a method symbolically and return the Nodes it creates, in order
    (a screen builder's first Node is the presentation space). `this` and
    `fields` carry an instance across methods (constructor, then
    initComponents)."""
    stack, created = [], []
    local = {0: this} if this is not None else {}
    fields = {} if fields is None else fields
    i, n = 0, len(code)

    def const(idx):
        t, v = cp[idx]
        if t == "S":
            return cp[v][1]
        if t in ("I", "J"):
            return v
        return None
    while i < n:
        op = code[i]
        if op == 0x01:
            stack.append(None); i += 1
        elif 0x02 <= op <= 0x08:
            stack.append(op - 3); i += 1
        elif op in (0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x0e, 0x0f):
            stack.append(0); i += 1
        elif op == 0x10:
            stack.append(struct.unpack_from(">b", code, i + 1)[0]); i += 2
        elif op == 0x11:
            stack.append(struct.unpack_from(">h", code, i + 1)[0]); i += 3
        elif op == 0x12:
            stack.append(const(code[i + 1])); i += 2
        elif op in (0x13, 0x14):
            stack.append(const(struct.unpack_from(">H", code, i + 1)[0])); i += 3
        elif op in (0x15, 0x16, 0x17, 0x18, 0x19):
            stack.append(local.get(code[i + 1])); i += 2
        elif 0x1a <= op <= 0x2d:
            stack.append(local.get((op - 0x1a) % 4)); i += 1
        elif op in (0x36, 0x37, 0x38, 0x39, 0x3a):
            local[code[i + 1]] = stack.pop() if stack else None; i += 2
        elif 0x3b <= op <= 0x4e:
            local[(op - 0x3b) % 4] = stack.pop() if stack else None; i += 1
        elif op in (0x4f, 0x53, 0x50, 0x51, 0x52, 0x54, 0x55, 0x56):
            v = stack.pop(); k = stack.pop(); arr = stack.pop()
            if isinstance(arr, list) and isinstance(k, int) and 0 <= k < len(arr):
                arr[k] = v
            i += 1
        elif op == 0x57:
            stack and stack.pop(); i += 1
        elif op == 0x58:
            stack and stack.pop(); stack and stack.pop(); i += 1
        elif op == 0x59:
            stack.append(stack[-1] if stack else None); i += 1
        elif op == 0xbc:  # newarray
            cnt = stack.pop() if stack else 0
            stack.append([0] * (cnt if isinstance(cnt, int) and 0 <= cnt < 100000 else 0)); i += 2
        elif op == 0xbd:  # anewarray
            cnt = stack.pop() if stack else 0
            stack.append([None] * (cnt if isinstance(cnt, int) and 0 <= cnt < 100000 else 0)); i += 3
        elif op == 0xbb:
            idx = struct.unpack_from(">H", code, i + 1)[0]
            node = Node(cp[cp[idx][1]][1])
            created.append(node)
            stack.append(node); i += 3
        elif op == 0xc0:
            i += 3
        elif op in (0xb2, 0xb4):
            if op == 0xb4 and stack:
                stack.pop()
            fname = _member(cp, struct.unpack_from(">H", code, i + 1)[0])[1]
            stack.append(fields.get(fname, ("field", fname))); i += 3
        elif op in (0xb3, 0xb5):
            v = stack.pop() if stack else None
            if op == 0xb5 and stack:
                stack.pop()
            fields[_member(cp, struct.unpack_from(">H", code, i + 1)[0])[1]] = v
            i += 3
        elif op in (0xb6, 0xb7, 0xb8, 0xb9):
            idx = struct.unpack_from(">H", code, i + 1)[0]
            _cls, name, desc = _member(cp, idx)
            na, ret = _nargs(desc)
            args = [stack.pop() if stack else None for _ in range(na)][::-1]
            target = None if op == 0xb8 else (stack.pop() if stack else None)
            res = None
            if isinstance(target, Node):
                if name == "<init>":
                    target.init = args
                elif name == "setName":
                    target.name = args[0]
                elif name == "add" and args and isinstance(args[0], Node):
                    target.children.append(args[0]); res = args[0]
                elif name.startswith("set") and name not in ("setParentButtonListener",):
                    target.props[name[3:]] = _plain(args[0] if len(args) == 1 else args)
            stack.append(res) if ret else None
            i += 5 if op == 0xb9 else 3
        elif op in (0xb0, 0xb1, 0xac, 0xad, 0xae, 0xaf):
            break
        elif op == 0xa7:
            i += 3
        elif 0x99 <= op <= 0xa6 or op in (0xc6, 0xc7):
            pops = 1 if (0x99 <= op <= 0x9e or op in (0xc6, 0xc7)) else 2
            for _ in range(pops):
                stack and stack.pop()
            i += 3
        elif op == 0xc4:  # wide
            sub = code[i + 1]
            ix = struct.unpack_from(">H", code, i + 2)[0]
            if sub in (0x15, 0x16, 0x17, 0x18, 0x19):
                stack.append(local.get(ix))
            elif sub in (0x36, 0x37, 0x38, 0x39, 0x3a):
                local[ix] = stack.pop() if stack else None
            i += 6 if sub == 0x84 else 4
        elif op == 0x84:
            i += 3
        else:
            i += 1
    return created


# --------------------------------------------------------------- firmware

class _LazyScreens(collections.abc.Mapping):
    """Screen name -> widget tree, each built on first access (see
    HmiFirmware.screens())."""

    def __init__(self, cp, codes):
        self._cp, self._codes, self._built = cp, codes, {}

    def __getitem__(self, name):
        tree = self._built.get(name)
        if tree is None:
            code = self._codes[name]          # KeyError for an unknown name
            created = interpret(self._cp, code)
            if not created:
                raise KeyError(name)
            tree = self._built[name] = created[0].to_dict()
        return tree

    def __iter__(self):
        return iter(self._codes)

    def __len__(self):
        return len(self._codes)


class HmiFirmware:
    """Reads the HMI pieces out of firmware 1500's A_HDD.frg."""

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            self.data = f.read()
        self._files = None

    # zip entries ---------------------------------------------------------
    def zip_entry(self, name):
        nb = name.encode()
        for m in re.finditer(re.escape(nb), self.data):
            h = m.start() - 30
            if h >= 0 and self.data[h:h + 4] == b"PK\x03\x04":
                method, = struct.unpack_from("<H", self.data, h + 8)
                nlen, xlen = struct.unpack_from("<HH", self.data, h + 26)
                start = h + 30 + nlen + xlen
                if method == 8:
                    z = zlib.decompressobj(-15)
                    out = z.decompress(self.data[start:start + 4000000])
                    if out[:4] == b"\xca\xfe\xba\xbe":
                        return out
        return None

    # file system ---------------------------------------------------------
    def _parse_entry(self, p):
        d = self.data
        f = d[p]
        sl = f & 0x0f
        if (f >> 4) != 1 or not 1 <= sl <= 4:
            return None
        size = int.from_bytes(d[p + 3:p + 3 + sl], "big")
        q = p + 3 + sl
        n = d[q]
        extra = d[q + 1:q + 1 + n]
        q += 1 + n
        ln = d[q]
        name = d[q + 1:q + 1 + ln]
        if not ln or not all(32 <= c < 127 for c in name):
            return None
        return size, extra, name.decode(), q + 1 + ln

    def _walk(self, p):
        out = []
        while True:
            e = self._parse_entry(p)
            if not e:
                return out
            out.append((p,) + e[:3])
            p = e[3]

    def files(self):
        """{"dir/.../name": (offset, size)} for the resources block of the
        file directory. Files are stored back to back in directory order;
        offsets are anchored on HighLine/Day color_bin.ser."""
        if self._files is not None:
            return self._files
        d = self.data
        # Folder names: a NUL-separated table, folder id = position, starting
        # with the flash volume name "tffs0".
        names_at = d.find(b"\x00resources\x00VWModelTarget\x00")
        start = d.rfind(b"tffs0\x00", 0, names_at)
        dirnames = d[start:d.find(b"\x00\x00", names_at)].split(b"\x00") if names_at > 0 else []
        target = d.find(b"\x0dcolor_bin.ser")
        ents = []
        for s in range(max(0, target - 0x4000), target):
            e = self._walk(s)
            if e and len(e) > 50 and any(x[0] < target < x[0] + 64 for x in e):
                ents = e
                break
        k = next(i for i, e in enumerate(ents) if e[3] == "color_bin.ser")
        # The first colour table (an object stream of block data) whose
        # font_bin.ser stream starts exactly `size` bytes later.
        size = ents[k][1]
        anchor = -1
        for m in re.finditer(rb"\xac\xed\x00\x05\x7a\x00\x00\x04\x00", d):
            if d[m.start() + size:m.start() + size + 5] == b"\xac\xed\x00\x05\x77":
                anchor = m.start()
                break
        offs = [0] * len(ents)
        offs[k] = anchor
        for i in range(k + 1, len(ents)):
            offs[i] = offs[i - 1] + ents[i - 1][1]
        for i in range(k - 1, -1, -1):
            offs[i] = offs[i + 1] - ents[i][1]
        files = {}
        for (p, size, extra, name), off in zip(ents, offs):
            parts = []
            for b in extra[2:]:
                parts.append(dirnames[b].decode("latin1") if b < len(dirnames) else str(b))
            files["/".join(parts + [name])] = (off, size)
        self._files = files
        return files

    def file(self, path):
        off, size = self.files()[path]
        return self.data[off:off + size]

    # texts ---------------------------------------------------------------
    def texts(self, lcid="0809"):
        """Language table (string index -> text); 0809 = English UK."""
        base = "resources/VWModelTarget/"
        text = self.file(base + lcid + ".bin")
        inf = self.file(base + lcid + ".inf")
        p = inf.index(b"ur\x00\x02[I") + 6 + 8 + 5
        n = struct.unpack_from(">I", inf, p)[0]
        ints = struct.unpack_from(">%di" % n, inf, p + 4)
        return [text[o:o + ln].decode("utf-16-be", "replace") for o, ln in zip(ints[1::2], ints[2::2])]

    # skin ----------------------------------------------------------------
    def colors(self, skin="HighLine/Day"):
        b = self.file("resources/VWModelTarget/%s/color_bin.ser" % skin)
        out, i = b"", 4
        while i < len(b):
            t = b[i]
            if t == 0x77:
                ln = b[i + 1]; out += b[i + 2:i + 2 + ln]; i += 2 + ln
            elif t == 0x7a:
                ln = struct.unpack_from(">I", b, i + 1)[0]; out += b[i + 5:i + 5 + ln]; i += 5 + ln
            else:
                break
        n = struct.unpack_from(">i", out, 0)[0]
        ints = struct.unpack_from(">%di" % n, out, 4)
        return [tuple(ints[k:k + 4]) for k in range(0, n, 4)]

    def font_table(self, skin="HighLine/Day"):
        """(font names, sizes) from font_bin.ser."""
        b = self.file("resources/VWModelTarget/%s/font_bin.ser" % skin)
        nn, ns = struct.unpack_from(">ii", b, 6)
        p, names = 14, []
        for _ in range(nn):
            ln = struct.unpack_from(">H", b, p + 1)[0]
            names.append(b[p + 3:p + 3 + ln].decode()); p += 3 + ln
        p += 2
        sizes = list(struct.unpack_from(">%di" % ns, b, p))
        return names, sizes

    def fonts(self):
        """{"arial", "VWThesisSans", "VWThesisSansLight", "VWThesisSansSemibold"}: TTF bytes
        (found once per firmware image; every skin shares them)."""
        if getattr(self, "_fonts", None) is not None:
            return self._fonts
        out = {}
        d = self.data
        for m in re.finditer(rb"\x00\x01\x00\x00\x00[\x08-\x20]", d):
            p = m.start()
            nt = d[p + 5]
            table_dir = d[p + 12:p + 12 + 16 * nt]
            if b"glyf" not in table_dir or b"name" not in table_dir:
                continue        # quick: neither tag anywhere in the table directory
            tags = [d[p + 12 + 16 * k:p + 16 + 16 * k] for k in range(nt)]
            if b"glyf" not in tags or b"name" not in tags:
                continue
            end = max(sum(struct.unpack_from(">II", d, p + 12 + 16 * k + 8)) for k in range(nt))
            blob = d[p:p + end]
            try:
                import io
                from PIL import ImageFont
                family, style = ImageFont.truetype(io.BytesIO(blob), 10).getname()
            except Exception:
                continue
            full = (family + " " + style).lower()
            if "thesis" in full:
                key = ("VWThesisSansSemibold" if "semibold" in full else
                       "VWThesisSansLight" if "light" in full else "VWThesisSans")
            elif "arial" in full:
                key = "arial"
            else:
                continue
            out.setdefault(key, blob)
        self._fonts = out
        return out

    def image_sets(self, skin="HighLine/Day"):
        base = "resources/VWModelTarget/"
        sets = {}
        for key, folder in ((0, "Generic"), (1, skin), (2, "Guidance")):
            info = self.file(base + folder + "/imagesInfo.bin")
            n = struct.unpack_from(">i", info, 0)[0]
            recs = [struct.unpack_from(">5i", info, 4 + 20 * k) for k in range(n)]
            off, _size = self.files()[base + folder + "/multiImage"]
            sets[key] = (recs, off)
        return sets

    def image_defs(self):
        b = self.file("resources/VWModelTarget/imgdefArray.ser")
        n = struct.unpack_from(">i", b, 0)[0]
        p, out = 4, []
        for _ in range(n):
            t = struct.unpack_from(">i", b, p)[0]; p += 4
            if t in (1, 2):
                v = struct.unpack_from(">3h", b, p); p += 6
            elif t == 4:
                v = struct.unpack_from(">9h", b, p); p += 18
            elif t == 5:
                m = struct.unpack_from(">i", b, p)[0]; p += 4
                v = struct.unpack_from(">%dh" % m, b, p); p += 2 * m
            else:
                raise ValueError("image def type %d" % t)
            out.append((t, v))
        return out

    # screens -------------------------------------------------------------
    def screens(self):
        """{screen name: widget tree dict} for every presentation space, as a
        read-only mapping that builds a screen's tree (by interpreting its
        PresSpaceManager method) the first time it is asked for -- loading
        the firmware no longer interprets all of them up front."""
        cp, methods = parse_class(self.zip_entry(_PS_CLASS))
        codes = {key[:-len(_PS_DESC)]: code for key, code in methods.items() if key.endswith(_PS_DESC)}
        return _LazyScreens(cp, codes)

    def keyboards(self, language="English"):
        """Speller keyboards from resources/VWModelTarget/Alphabet/<language>.alf:
        {layout name: [key dict(x, y, w, h, label, value, template, sub)]};
        "sub" keys belong to the accent pop-up of the main key before them."""
        return parse_alf(self.file("resources/VWModelTarget/Alphabet/%s.alf" % language))

    def map_icon(self, name):
        """A map icon from the firmware's map/ folder (PNG bytes), or None."""
        path = "map/%s.png" % name
        return self.file(path) if path in self.files() else None

    def poi_icon_rules(self):
        """map/mappoiicons.prop: {"shadows": {n: (2D png, 3D png)},
        "category_shadow": {category id: n}, "perspective": {category id:
        (2D png, 3D png)}, "traffic": [(cat, icon, severity, priority)]}."""
        out = {"shadows": {}, "category_shadow": {}, "perspective": {}, "traffic": []}
        if "map/mappoiicons.prop" not in self.files():
            return out
        section = None
        for raw in self.file("map/mappoiicons.prop").decode("latin1").splitlines():
            line = raw.split("#", 1)[0].split()
            if not line:
                continue
            if line[0] in ("Shadows", "CatIDWithShadow", "Perspective", "TrafficInfo"):
                section = line[0]
                continue
            try:
                key = int(line[0])
            except ValueError:
                continue
            strip = lambda x: x.split("/")[-1].rsplit(".", 1)[0]
            if section == "Shadows" and len(line) >= 3:
                out["shadows"][key] = (strip(line[1]), strip(line[2]))
            elif section == "CatIDWithShadow" and len(line) >= 2:
                out["category_shadow"][key] = int(line[1])
            elif section == "Perspective" and len(line) >= 3:
                out["perspective"][key] = (strip(line[1]), strip(line[2]))
            elif section == "TrafficInfo" and len(line) >= 4:
                out["traffic"].append(tuple(int(x) for x in line[:4]))
        return out

    def map_config(self, which="day"):
        """map/mapconfig_<day|night>.xml (Java preferences): {setting path
        under Map/MapConfig, e.g. "RoadNetwork/Design/Class0/Linecolor":
        "#rrggbb"}; {} if the file is missing."""
        import xml.etree.ElementTree as ET
        path = "map/mapconfig_%s.xml" % which
        if path not in self.files():
            return {}
        out = {}

        def walk(node, parts):
            for e in node.findall("map/entry"):
                v = e.get("value") or ""
                if e.get("key") == "CurrentValue" and v.lower().startswith("0x") and len(v) == 10:
                    out["/".join(parts[2:])] = "#" + v[4:].lower()   # 0xAARRGGBB
            for c in node.findall("node"):
                walk(c, parts + [c.get("name")])
        root = ET.fromstring(self.file(path)).find("root")
        if root is not None:
            walk(root, [])
        return out

    def guidance_pictograms(self, variant="VWHU_2D"):
        """Guidance pictograms (resources/VWModelTarget/Guidance): {"names":
        {name: pictogram id} from PictogramDescriptions_<variant>.idx,
        "layers": {id: [(group, image id, x, y, w, h), ...]} from
        <variant>/guidanceInfoFile.bin}. Group 0 layers are always drawn,
        groups 1.. are the optional side roads of a junction. Image ids are
        in the Guidance image set (2xxxx)."""
        base = "resources/VWModelTarget/Guidance/"
        names, layers = {}, {}
        idx = base + "PictogramDescriptions_%s.idx" % variant
        if idx in self.files():
            d = self.file(idx)
            for m in re.finditer(rb"[A-Za-z][A-Za-z0-9_\-]{3,}", d):
                p = m.start()
                if p < 8 or struct.unpack_from(">i", d, p - 4)[0] != len(m.group()):
                    continue
                pid = struct.unpack_from(">i", d, p + len(m.group()))[0]
                names.setdefault(m.group().decode(), pid)
        info = base + "%s/guidanceInfoFile.bin" % variant
        if info in self.files():
            g = self.file(info)
            n = struct.unpack_from(">i", g, 0)[0]
            p = 4
            for _ in range(n):
                rid, cnt = struct.unpack_from(">ii", g, p)
                p += 8
                ints = struct.unpack_from(">%di" % cnt, g, p)
                p += 4 * cnt
                layers[rid] = [tuple(ints[j:j + 6]) for j in range(0, cnt - 6, 7)]
        return {"names": names, "layers": layers}

    def lane_images(self):
        """resources/VWModelTarget/Lane/Lane.info (LaneManager): {"lane":
        {arrow mask: image id}, "end": {mask: image id}, "separator": image
        id}. Lane masks (the navigation engine's): 1 sharp right, 4 right,
        8 slight right, 16 straight, 32 slight left, 64 left, 128 sharp
        left, 256 U-turn, 512 no arrow; +1024 the recommended (filled) tile.
        Image ids are Generic images (set 0)."""
        out = {"lane": {}, "end": {}, "separator": None}
        path = "resources/VWModelTarget/Lane/Lane.info"
        if path not in self.files():
            return out
        for line in self.file(path).decode("latin1").splitlines():
            parts = [x.strip() for x in line.split(",")]
            try:
                if parts[0] == "3" and len(parts) >= 2:
                    out["separator"] = int(parts[1])
                elif parts[0] in ("1", "2") and len(parts) >= 3:
                    out["lane" if parts[0] == "1" else "end"][int(parts[1])] = int(parts[2])
            except ValueError:
                continue
        return out

    def rule_text_ids(self, screen):
        """Text indexes a screen's Rules class formats into its widgets (the
        numeric strings of its constant pool, in order)."""
        data = self.zip_entry("vdo/rns/ui/%sRules.class" % screen)
        if not data:
            return []
        cp, _ = parse_class(data)
        return [int(e[1]) for e in cp if e and e[0] == "U" and e[1].isdigit()]

    def static_int_arrays(self, cls_name):
        """The int[] arrays a plugin class's <clinit> builds, in order."""
        cp, methods = parse_class(self.zip_entry(cls_name))
        created = interpret(cp, methods.get("<clinit>()V", b""))
        return [n.init[0] for n in created if n.init and isinstance(n.init[0], list)]

    def component(self, cls_name):
        """Widget tree a component class builds in its constructor and
        initComponents() (list items: vdo/rns/uig/xbc/list/...Component)."""
        cache = self.__dict__.setdefault("_components", {})
        if cls_name in cache:
            return cache[cls_name]
        data = self.zip_entry(cls_name.replace(".", "/") + ".class")
        if not data:
            cache[cls_name] = None
            return None
        cp, methods = parse_class(data)
        this, fields = Node(cls_name), {}
        for key in ("<init>()V", "initComponents()V"):
            if key in methods:
                interpret(cp, methods[key], this, fields)
        cache[cls_name] = this.to_dict()
        return cache[cls_name]

    def appearances(self):
        return self.static_int_arrays(_APPEAR_CLASS)

    def text_colors(self):
        return self.static_int_arrays(_TEXTCOLOR_CLASS)


def _alf_tokens(d):
    """Tokens of a Java object stream made of block data and strings."""
    i, out, handles = 4, [], []
    while i < len(d):
        t = d[i]
        if t == 0x77:
            ln = d[i + 1]; out.append(("B", d[i + 2:i + 2 + ln])); i += 2 + ln
        elif t == 0x7a:
            ln = struct.unpack_from(">I", d, i + 1)[0]; out.append(("B", d[i + 5:i + 5 + ln])); i += 5 + ln
        elif t == 0x74:
            ln = struct.unpack_from(">H", d, i + 1)[0]
            v = d[i + 3:i + 3 + ln].decode("utf-8", "replace")
            handles.append(v); out.append(("S", v)); i += 3 + ln
        elif t == 0x70:
            out.append(("N", None)); i += 1
        elif t == 0x71:
            h = struct.unpack_from(">I", d, i + 1)[0] - 0x7e0000
            out.append(("S", handles[h] if 0 <= h < len(handles) else None)); i += 5
        else:
            break
    return out


SUB_KEY_ROWS = (20, 100, 180, 260)   # accent pop-up rows; main rows are 75, 155, 235, 315, 395


def parse_alf(data):
    """Keyboard layouts of an .alf file (see HmiFirmware.keyboards)."""
    tk = _alf_tokens(data)
    layouts, cur, i = {}, None, 0
    while i < len(tk):
        t, v = tk[i]
        if t == "S" and v and v.endswith(".xml") and i > 0 and tk[i - 1][0] == "S":
            n = struct.unpack(">i", tk[i + 1][1][:4])[0]
            temps = [tk[i + 2 + k][1] for k in range(n)]
            cur = {"templates": temps, "keys": []}
            layouts[tk[i - 1][1]] = cur
            i += 2 + n
            continue
        if t == "B" and cur is not None and len(v) >= 28:
            g = struct.unpack(">7i", v[-28:])
            if g[4] == 2 and g[5] == -1 and 0 <= g[0] <= 800 and 0 <= g[1] <= 480:
                lab = tk[i + 1][1] if i + 1 < len(tk) and tk[i + 1][0] == "S" else None
                tmpl = 0
                if i + 2 < len(tk) and tk[i + 2][0] == "B" and len(tk[i + 2][1]) >= 4:
                    tmpl = struct.unpack(">i", tk[i + 2][1][:4])[0]
                val = tk[i + 3][1] if i + 3 < len(tk) and tk[i + 3][0] == "S" else None
                icons = target = None
                for j in range(i + 4, min(i + 8, len(tk))):
                    if tk[j][0] == "B" and tk[j][1] is not None and len(tk[j][1]) == 23:
                        icons = struct.unpack(">xiii", tk[j][1][:13])
                        # the layout the key switches to (Shift -> Free_Lower_Latin,
                        # "$..% 0..9" -> SpecialChar_Free, ...), right after its icons
                        if j + 1 < len(tk) and tk[j + 1][0] == "S" and tk[j + 1][1]:
                            target = tk[j + 1][1]
                        break
                    if tk[j][0] == "B" and tk[j][1] is not None and len(tk[j][1]) >= 28:
                        break
                cur["keys"].append({"x": g[0], "y": g[1], "w": g[2], "h": g[3], "label": lab, "value": val,
                                    "icons": icons, "target": target,
                                    "template": cur["templates"][tmpl] if 0 <= tmpl < len(cur["templates"]) else "",
                                    "sub": g[1] in SUB_KEY_ROWS})
        i += 1
    out = {k: v["keys"] for k, v in layouts.items()}
    for keys in out.values():          # only names of real layouts are switch targets
        for k in keys:
            if k.get("target") not in out:
                k["target"] = None
    return out


def _with_color(tree, rgba):
    """A copy of `tree` whose texts are all drawn in `rgba` (ForceColor)."""
    import copy
    t = copy.deepcopy(tree)
    stack = [t]
    while stack:
        n = stack.pop()
        if n.get("cls") == "WLabel" or str(n.get("cls", "")).startswith("VWGUITextfield") or "Text" in n:
            n["ForceColor"] = tuple(rgba)
        stack.extend(n.get("children", []))
    return t


def _buttons(tree):
    out, stack = [], [tree]
    while stack:
        t = stack.pop()
        if t.get("cls", "").endswith("Button"):
            out.append(t.get("name"))
        stack.extend(t.get("children", []))
    return out


def find_node(tree, name):
    stack = [tree]
    while stack:
        t = stack.pop()
        if t.get("name") == name:
            return t
        stack.extend(t.get("children", []))
    return None


def list_templates(fw, tree, list_name):
    """Item component trees of a list's VWListItemContainer, in anchor order
    (static lists such as Setup) - [] if the list has no fixed items."""
    node = find_node(tree, list_name)
    if node is None:
        return []
    cont = next((c for c in node.get("children", []) if c.get("cls") == "VWListItemContainer"), None)
    if cont is None:
        return []
    items = []
    for c in cont.get("children", []):
        m = re.match(r"List_Item(\d*)", c.get("name") or "")
        num = int(m.group(1)) if m and m.group(1) else 0
        items.append((num, fw.component("vdo/rns/uig/xbc/list/%sComponent" % c["cls"])))
    items.sort(key=lambda x: x[0])
    return [t for _n, t in items]


def decode_ddb(blob):
    """DDB image ("DDBDDB\\x01B__RGB555", u16 w, u16 h, u16 format, zlib of
    an RGB555 plane then an alpha plane) -> (w, h, RGBA uint8 array)."""
    w, h, _fmt = struct.unpack_from(">HHH", blob, 16)
    raw = zlib.decompress(blob[22:])
    n = w * h
    col = np.frombuffer(raw[:2 * n], dtype=">u2").reshape(h, w)
    alpha = (np.frombuffer(raw[2 * n:3 * n], dtype=np.uint8).reshape(h, w)
             if len(raw) >= 3 * n else np.full((h, w), 255, np.uint8))
    r = ((col >> 10) & 31) * 255 // 31
    g = ((col >> 5) & 31) * 255 // 31
    b = (col & 31) * 255 // 31
    return w, h, np.dstack([r, g, b, alpha]).astype(np.uint8)


# ------------------------------------------------------------- rendering

STATE_SLOTS = {"normal": 0, "pressed": 1, "disabled": 2, "selected": 3, "selected_pressed": 4,
               "checked": 0}


class HmiSkin:
    """Draws firmware screen trees with the HighLine skin (PIL)."""

    def __init__(self, fw, skin="HighLine/Day"):
        from PIL import ImageFont  # noqa: F401  (fail early without PIL)
        import io
        self.fw = fw
        self.colors = fw.colors(skin)
        self.font_names, self.font_sizes = fw.font_table(skin)
        self.ttf = fw.fonts()
        self.sets = fw.image_sets(skin)
        self.defs = fw.image_defs()
        self.appear = fw.appearances()
        self.textcolors = fw.text_colors()
        self.texts = fw.texts()
        self._img, self._fonts, self._io = {}, {}, io
        self._sized = {}    # (img_id, w, h) -> image drawn into exactly w x h (built once per run)
        self._pixels = {}   # id(image) -> (image, native_core.Pixels) of the kept images

    def put(self, screen, im, xy):
        """One of this skin's kept images (image(), scaled(), fitted()) laid
        over the screen picture (native_core.Pixels) at xy, in place: the
        pixels of PIL's alpha_composite (native_core.alpha_over)."""
        p = self._pixels.get(id(im))
        if p is None or p[0] is not im:
            p = self._pixels[id(im)] = (im, native_core.Pixels(im))
        native_core.alpha_over(screen, p[1], xy[0], xy[1])

    def color(self, i):
        if not isinstance(i, int) or not 0 <= i < len(self.colors):
            return None
        return tuple(self.colors[i])

    def font(self, name_idx, size_idx):
        from PIL import ImageFont
        name_idx = name_idx if isinstance(name_idx, int) and 0 <= name_idx < len(self.font_names) else 1
        size_idx = size_idx if isinstance(size_idx, int) and 0 <= size_idx < len(self.font_sizes) else 0
        key = (name_idx, size_idx)
        if key not in self._fonts:
            name = self.font_names[name_idx]
            blob = (self.ttf.get("VWThesisSansSemibold") if "Semibold" in name else
                    self.ttf.get("VWThesisSansLight") if "Light" in name else
                    self.ttf.get("VWThesisSans") if "Thesis" in name else self.ttf.get("arial"))
            blob = blob or self.ttf.get("arial")
            self._fonts[key] = ImageFont.truetype(self._io.BytesIO(blob), self.font_sizes[size_idx])
        return self._fonts[key]

    def image(self, img_id):
        """Plain skin image `img_id` (file = id // 10000) as a PIL RGBA image."""
        from PIL import Image
        if img_id in self._img:
            return self._img[img_id]
        im = None
        recs, base = self.sets.get(img_id // 10000, (None, 0))
        k = img_id % 10000
        if recs and 0 <= k < len(recs) and recs[k][4] > 0:
            _w, _h, _a, off, cnt = recs[k]
            try:
                w, h, rgba = decode_ddb(self.fw.data[base + off:base + off + cnt])
                im = Image.fromarray(rgba, "RGBA").copy()   # owning its pixels (native_core.Pixels)
            except (zlib.error, ValueError, struct.error):
                im = None
        self._img[img_id] = im
        return im

    def pictogram(self, layers, size=(400, 250), groups=(0,)):
        """A guidance pictogram (HmiFirmware.guidance_pictograms() layers)
        drawn into a transparent image of `size`."""
        from PIL import Image
        out = Image.new("RGBA", size, (0, 0, 0, 0))
        for grp, img_id, x, y, w, h in layers:
            if grp not in groups:
                continue
            im = self.image(img_id)
            if im is None or w <= 0 or h <= 0:
                continue
            if im.size != (w, h):
                im = im.resize((w, h))
            out.alpha_composite(im, (x, y)) if 0 <= x < size[0] and 0 <= y < size[1] else None
        return out

    def fitted(self, img_id, w, h):
        """scaled(img_id, w, h) resized to exactly w x h, kept for the rest of
        the run: the menus draw the same button looks again on every refresh."""
        key = (img_id, w, h)
        im = self._sized.get(key)
        if im is None and key not in self._sized:
            im = self.scaled(img_id, w, h)
            if im is not None and im.size != (w, h):
                im = im.resize((w, h))
            self._sized[key] = im
        return im

    def scaled(self, img_id, w, h):
        """An image or image definition (id with bit 31 set) drawn into w x h."""
        from PIL import Image
        if not isinstance(img_id, int) or img_id == -1 or w <= 0 or h <= 0:
            return None
        if img_id >= 0:
            return self.image(img_id)
        key = ("def", img_id, w, h)
        if key in self._sized:
            return self._sized[key]
        self._sized[key] = out = self._compose(img_id, w, h)
        return out

    def _compose(self, img_id, w, h):
        from PIL import Image
        k = img_id & 0x7fffffff
        if k >= len(self.defs):
            return None
        t, v = self.defs[k]
        ims = [self.image(x) if x >= 0 else None for x in v]
        out = Image.new("RGBA", (w, h), (0, 0, 0, 0))

        def put(im, x, y, ww, hh):
            if im is not None and ww > 0 and hh > 0:
                out.alpha_composite(im if im.size == (ww, hh) else im.resize((ww, hh)), (x, y))
        if t == 1:
            left, mid, right = ims
            lw = left.width if left else 0
            rw = right.width if right else 0
            put(left, 0, 0, lw, h)
            put(mid, lw, 0, w - lw - rw, h)
            put(right, w - rw, 0, rw, h)
        elif t == 2:
            top, mid, bot = ims
            th = top.height if top else 0
            bh = bot.height if bot else 0
            put(top, 0, 0, w, th)
            put(mid, 0, th, w, h - th - bh)
            put(bot, 0, h - bh, w, bh)
        elif t == 4:
            g = [ims[r * 3:r * 3 + 3] for r in range(3)]
            lw = g[0][0].width if g[0][0] else 0
            rw = g[0][2].width if g[0][2] else 0
            th = g[0][0].height if g[0][0] else 0
            bh = g[2][0].height if g[2][0] else 0
            xs = [(0, lw), (lw, w - lw - rw), (w - rw, rw)]
            ys = [(0, th), (th, h - th - bh), (h - bh, bh)]
            for r in range(3):
                for c in range(3):
                    put(g[r][c], xs[c][0], ys[r][0], xs[c][1], ys[r][1])
        elif t == 5:
            put(ims[0] if ims else None, 0, 0, w, h)
        return out

    def render(self, tree, texts=None, states=None, hidden=(), lists=None, img=None, origin=(0, 0),
               shown=()):
        """Draw `tree`. texts: {widget name: text} for %D/%S labels (or to
        override); states: {button name: "normal"|"disabled"|"selected"...};
        hidden: widget names not to draw; shown: widgets to draw although
        they start invisible; lists: {list name: spec} (see draw_list).
        Returns (image, hotspots) - hotspots [(name, event, x, y, w, h)],
        top-most first."""
        from PIL import Image, ImageDraw
        if img is None:
            img = Image.new("RGBA", (SCREEN_W, SCREEN_H), (0, 0, 0, 255))
        texts, states, lists = texts or {}, states or {}, lists or {}
        hotspots = []
        draw = ImageDraw.Draw(img)
        screen = native_core.Pixels(img)    # skin images go on in place (put)
        put = self.put

        def text_of(node):
            name = node.get("name")
            if name in texts:
                return texts[name]
            idx = node.get("LabelIdx")
            if isinstance(idx, int) and 0 <= idx < len(self.texts):
                return self.texts[idx]
            t = node.get("Text")
            if isinstance(t, str) and not t.startswith("%"):
                return t
            return None

        def label(node, x, y, w, h, slot_color):
            txt = text_of(node)
            if not txt:
                return
            f = self.font(node.get("FontNameIdx"), node.get("FontSizeIdx"))
            # ForceColor: a colour set by the caller (the map viewer marks
            # its own additions this way), over the skin's colours.
            fg = node.get("ForceColor") or slot_color or self.color(node.get("Foreground")) or (232, 232, 232, 255)
            lines = txt.split("\n")
            asc, desc = f.getmetrics()
            lh = asc + desc
            rows = node.get("NumberOfVisibleRows")
            if isinstance(rows, int) and rows > 0:
                lines = lines[:rows]
            ty = y + (h - lh * len(lines)) // 2 if node.get("VerticalAlignment", 1) == 1 else y
            al = node.get("HorizontalAlignment", 1)
            for ln in lines:
                while ln and draw.textlength(ln, font=f) > w and len(ln) > 1:
                    ln = ln[:-2] + "…" if not ln.endswith("…") else ln[:-2] + "…"
                tw = draw.textlength(ln, font=f)
                tx = x + (w - tw) / 2 if al == 0 else (x + w - tw if al == 2 else x)
                draw.text((tx, ty), ln, font=f, fill=fg)
                ty += lh

        def draw_thumb(node, X, Y, nrows, off, page):
            """The scrollbar thumb (WSlider ThumbAppearanceUp, with its
            RippleImage grip) for `page` of `nrows` rows from `off`; the
            track above / below it pages up / down."""
            sb = next((c for c in node.get("children", []) if c.get("cls") == "WScrollBar"), None)
            sl = next((c for c in (sb or {}).get("children", []) if c.get("cls") == "WSlider"), None)
            if sl is None or page <= 0:
                return
            sx, sy = (sb.get("Bounds") or [0, 0])[:2]
            tx, ty, tw, th = sl.get("Bounds") or [0, 0, 0, 0]
            X0, Y0 = X + sx + tx, Y + sy + ty
            if nrows > page:
                thumb_h = max(40, min(th, int(th * page / float(nrows))))
                pos = Y0 + int((th - thumb_h) * off / float(nrows - page))
                look = sl.get("ThumbAppearanceUp")
            else:
                thumb_h, pos, look = th, Y0, sl.get("ThumbAppearanceDisabledUp")
            im = self.fitted(look, tw, thumb_h)
            if im is not None:
                put(screen, im, (X0, pos))
            grip = self.scaled(sl.get("RippleImage"), tw, thumb_h)
            if grip is not None and nrows > page:
                put(screen, grip, (X0 + (tw - grip.width) // 2, pos + (thumb_h - grip.height) // 2))
            if pos > Y0:
                hotspots.append(("ScrollTrack_up", "ScrollBar_Up", X0, Y0, tw, pos - Y0, "normal"))
            if pos + thumb_h < Y0 + th:
                hotspots.append(("ScrollTrack_down", "ScrollBar_Down", X0, pos + thumb_h, tw,
                                 Y0 + th - pos - thumb_h, "normal"))

        def draw_list(node, X, Y, spec):
            """Rows of a VWGUIList: spec = {"templates": [component tree, ...]
            (one per anchor, or one for all), "rows": [str or {label: text}],
            "offset": first row}."""
            pm = next((c for c in node.get("children", []) if c.get("cls") == "VWListLayoutFixPositions"), None)
            if pm is None:
                return
            px, py = (pm.get("Bounds") or [0, 0])[:2]
            ax, ay = pm.get("AnchorsX") or [], pm.get("AnchorsY") or []
            rows, tpls, off = spec.get("rows", []), spec.get("templates", []), spec.get("offset", 0)
            row_tpls = spec.get("row_templates")      # one template per row (browsers: group / item)
            draw_thumb(node, X, Y, len(rows), off, min(len(ax), len(ay)))
            for k in range(min(len(ax), len(ay))):
                r = off + k
                if r >= len(rows) or not (tpls or row_tpls):
                    break
                tpl = row_tpls[r] if row_tpls else (tpls[k] if len(tpls) > 1 else tpls[0])
                if tpl is None:
                    continue
                row = rows[r]
                rt = dict(row) if isinstance(row, dict) else None
                if isinstance(row, (list, tuple)):
                    labs, stack = [], [(tpl, 0)]
                    while stack:
                        t, ox_ = stack.pop()
                        bx = ox_ + (t.get("Bounds") or [0])[0]
                        if isinstance(t.get("Text"), str) and (t["Text"].startswith("%") or t["Text"] == ""):
                            labs.append((bx, t.get("name")))
                        stack.extend((c, bx) for c in t.get("children", []))
                    labs.sort()
                    rt = {name: txt for (_x, name), txt in zip(labs, row)}
                elif rt is None:
                    rt = {}
                    stack = [tpl]
                    while stack:
                        t = stack.pop()
                        if isinstance(t.get("Text"), str) and t["Text"].startswith("%"):
                            rt.setdefault(t.get("name"), row)
                        stack.extend(t.get("children", []))
                rcolor = spec.get("colors", {}).get(r)
                if rcolor:
                    tpl = _with_color(tpl, rcolor)
                rs = dict(states)
                rstate = spec.get("states", {}).get(r)
                if rstate:
                    for b in _buttons(tpl):
                        rs[b] = rstate
                # per-button states of a row with several buttons
                rs.update(spec.get("button_states", {}).get(r, {}))
                sub, hs = self.render(tpl, rt, rs, hidden, None, img, (X + px + ax[k], Y + py + ay[k]), shown)
                for h in hs:
                    hotspots.append(((node.get("name"), r), h[1], h[2], h[3], h[4], h[5], h[6]))

        def walk(node, ox, oy, slot_color=None, icon_swap=None):
            if node.get("name") in hidden or (node.get("Visible") == 0 and node.get("name") not in shown):
                return
            if "ForegroundSingleLine" in node and "Foreground" not in node:
                node = dict(node, Foreground=node.get("ForegroundSingleLine"),
                            FontNameIdx=node.get("FontNameSingleLine"), FontSizeIdx=node.get("FontSizeSingleLine"),
                            HorizontalAlignment=node.get("HorizontalAlignmentSingleLine"),
                            Background=node.get("BackgroundSingleLine"))
            b = node.get("Bounds") or [0, 0] + list(node.get("Size") or [SCREEN_W, SCREEN_H])
            x, y, w, h = b
            X, Y = ox + x, oy + y
            cls = node.get("cls", "")
            if cls.endswith("Button"):
                state = states.get(node.get("name"), "normal")
                slot = STATE_SLOTS.get(state, 0)
                ap = node.get("Appearances")
                if isinstance(ap, int) and 0 <= ap < len(self.appear):
                    seq = self.appear[ap]
                    im = self.fitted(seq[slot] if seq[slot] != -1 else seq[0], w, h)
                    if im is not None:
                        put(screen, im, (X, Y))
                tc = node.get("TextColors")
                slot_color = None
                if isinstance(tc, int) and 0 <= tc < len(self.textcolors) and slot < len(self.textcolors[tc]):
                    slot_color = self.color(self.textcolors[tc][slot])
                if node.get("EventSender") is not None or node.get("name"):
                    hotspots.append((node.get("name"), node.get("EventSender"), X, Y, w, h, state))
            img_id = node.get("Image")
            if icon_swap and img_id in icon_swap:
                img_id = icon_swap[img_id]
            if cls == "VWCheckBoxButton":
                if states.get(node.get("name")) == "checked":
                    icon_swap = {node.get("AppearanceUnchecked"): node.get("AppearanceChecked")}
                else:
                    icon_swap = None
            pic = texts.get(node.get("name"))
            if cls == "WImage" and pic is not None and not isinstance(pic, str):
                # a picture from the caller (a POI category icon in a canvas):
                # centred in the box
                p_ = pic if pic.width <= w and pic.height <= h else pic.copy()
                if p_ is not pic:
                    p_.thumbnail((w, h))
                native_core.alpha_over(screen, native_core.Pixels(p_.convert("RGBA")),   # convert: a copy
                                       X + (w - p_.width) // 2, Y + (h - p_.height) // 2)
            elif isinstance(img_id, int) and img_id != -1:
                im = self.scaled(img_id, w, h) if img_id >= 0 else self.fitted(img_id, w, h)
                if im is not None:
                    if im.size != (w, h) and img_id >= 0:
                        # A plain image keeps its size, drawn from the box's
                        # top-left and clipped to the box (NewImagePainter.
                        # drawNoTexture at the image's real offset, which is 0
                        # for every image: ImageInfoTable builds them with the
                        # 6-argument ImageInfo constructor).
                        key = ("crop", img_id, w, h)
                        part = self._sized.get(key)
                        if part is None:
                            part = self._sized[key] = im.crop((0, 0, min(w, im.width), min(h, im.height)))
                        put(screen, part, (X, Y))
                    else:
                        put(screen, im, (X, Y))
            if cls == "WProgressBar":
                # BackgroundGraphic over the bar, IncrementBitmap filled from
                # the left up to BitmapPositionMaxWidth x the value (texts:
                # {bar name: 0.0 .. 1.0}), centred in the bar like the track.
                bg_im = self.fitted(node.get("BackgroundGraphic"), w, h)
                if bg_im is not None:
                    put(screen, bg_im, (X, Y))
                v = texts.get(node.get("name"))
                maxw = node.get("BitmapPositionMaxWidth") or w
                fill = int(round(maxw * min(1.0, max(0.0, float(v))))) if isinstance(v, (int, float)) else 0
                inc = self.fitted(node.get("IncrementBitmap"), fill, h) if fill > 0 else None
                if inc is not None:
                    put(screen, inc, (X + (w - maxw) // 2, Y))
            if cls in ("WLabel",) or cls.startswith("VWGUITextfield") or "LabelIdx" in node:
                bg = self.color(node.get("Background"))
                if bg and bg[3]:
                    draw.rectangle([X, Y, X + w - 1, Y + h - 1], fill=bg)
                label(node, X, Y, w, h, slot_color)
            spec = lists.get(node.get("name"))
            kids = node.get("children", [])
            if spec is not None:
                kids = [c for c in kids if c.get("cls") not in ("VWListItemContainer", "VWBrowserItemContainer") and
                        not (spec.get("rows") and c.get("name", "").startswith("EmptyList"))]
            for c in reversed(kids):
                walk(c, X, Y, slot_color, icon_swap)
            if spec is not None:
                draw_list(node, X, Y, spec)
        walk(tree, origin[0], origin[1])
        hotspots.reverse()
        return img, hotspots
