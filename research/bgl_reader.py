"""Reader for the HMI text tables (Language_*.bgl) inside firmware
A_HDD.frg: UTF-16BE text followed by a Java-serialized int[] of
[count, (byte offset, byte length) * count].

Details: wiki Firmware Embedded Java Application Layer."""

import re
import struct

# TC_ARRAY of class "[I": magic, version, 'u', 'r', name length 2, "[I".
_INT_ARRAY_HEADER = re.compile(rb"\xac\xed\x00\x05ur\x00\x02\[I")


def find_tables(data):
    """All language tables in `data`: list of (text_start, [str, ...])."""
    tables = []
    for m in _INT_ARRAY_HEADER.finditer(data):
        p = m.end() + 8  # serialVersionUID
        if data[p:p + 5] != b"\x02\x00\x00xp":  # SC_SERIALIZABLE, 0 fields, end, no super
            continue
        p += 5
        (n,) = struct.unpack_from(">I", data, p)
        if not 3 <= n <= 200000:
            continue
        ints = struct.unpack_from(">%di" % n, data, p + 4)
        count = ints[0]
        if 2 * count + 1 != n:
            continue
        pairs = list(zip(ints[1::2], ints[2::2]))
        size = max(o + ln for o, ln in pairs)
        start = m.start() - size
        if start < 0:
            continue
        strings = [data[start + o:start + o + ln].decode("utf-16-be", "replace") for o, ln in pairs]
        tables.append((start, strings))
    return tables


def english_table(data):
    """The English table: string 2 is "CD list" (Dutch "Cd-lijst",
    German "CD-Liste"; all three have "Repeat" as string 1)."""
    for start, strings in find_tables(data):
        if len(strings) > 2 and strings[2] == "CD list":
            return strings
    return None
