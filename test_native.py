"""The native core (native/, research/native_core.py) on the real disc:
counts, sample values and search results it must give.

    python test_native.py

The expected values are what the old Python code gave on the reference disc
(CD_8555); the native results were checked equal to it, row for row, when
the native core replaced that code. The text checks compare with Python's
own str.upper / str.lower / str.strip.

Uses the extracted copy of the disc (BASE/Maps/CD_8555) for the files read
directly, and the ISO for the road-name search.
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "research"))

import native_core as nc  # noqa: E402
import city_reader as cty  # noqa: E402
import road_naming as rdn  # noqa: E402
import poi_db_reader as poidb  # noqa: E402
import flat_compressed_reader as fcr  # noqa: E402
import map_compressed_reader as mcr  # noqa: E402

DB = os.path.join(HERE, "BASE", "Maps", "CD_8555", "db")
POI_DB = os.path.join(HERE, "BASE", "Maps", "CD_8555", "EDB", "POI", "POI.DB3")
ISO = os.environ.get("RNS510_ISO_PATH") or os.path.join(HERE, "BASE", "Archives", "CD_8555.ISO")
T0 = time.time()


def log(msg):
    print("[%5.1fs] %s" % (time.time() - T0, msg), flush=True)


def timed(fn):
    t = time.time()
    r = fn()
    return r, time.time() - t


def check_text_rules():
    """Case and white space follow Python exactly."""
    words = ["  straße ", "Ålborg", "ÉCOLE", "é", "", "  ", "sofia", "İstanbul", "ǅemal", "ﬁx", "Σίσυφος",
             "москва", " nbsp ", "ŉ", "xİy"]
    b = nc.blob_from_strings(words)
    assert b.to_list() == words
    assert nc.upper_sorted_unique(b).to_list() == sorted({w.strip().upper() for w in words if w})
    assert nc.fold(b, "lower").to_list() == [w.lower() for w in words]
    assert nc.fold(b, "upper").to_list() == [w.upper() for w in words]
    idx, total = nc.find(nc.fold(b, "lower"), "so")
    assert idx.tolist() == [i for i, w in enumerate(words) if "so" in w.lower()] and total == len(idx)
    assert len(nc.blob_from_strings([])) == 0
    log("text rules: upper / lower / strip / search equal Python's (ß, İ, ǅ, ﬁ, Σ, Cyrillic, NBSP) -- OK")


def check_street_index():
    rd = rdn.RdCache(os.path.join(DB, "eeu.rd"))
    blob, t_names = timed(rd.distinct_names_blob)
    assert len(blob) == 2674757, len(blob)
    hw = rd.highway_names()
    assert isinstance(hw, set) and len(hw) == 42505, (type(hw), len(hw))
    idx, t_idx = timed(lambda: cty.PrefixNameIndex(blob))
    assert len(idx._sorted) == 2674739 and idx._sorted[:2] == ["'56-OS", "'JORDAN'"], idx._sorted[:2]
    assert idx.count_matches("VITOS") == 23
    assert idx.enabled_next_chars("VITOS") == set(" ACEH")
    assert idx.enabled_next_chars("Ö") == set() and idx.count_matches("Ö") == 0
    root, t_root = timed(lambda: idx.enabled_next_chars(""))
    assert set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ") <= root
    log("street index: %d distinct eeu.rd names (%d highway names), %d upper-case entries; names %.1f s, "
        "index %.1f s, next letters at the start %.3f s -- OK" % (len(blob), len(hw), len(idx._sorted), t_names,
                                                                    t_idx, t_root))


def check_cities():
    cache = cty.CtyCache(os.path.join(DB, "eeu.cty"))
    names, t_names = timed(lambda: cache.names().to_list())
    assert len(names) == 939351
    assert names[0] == "GUITGIA, LAMPEDUSA E LINOSA" and names[123456].startswith("SCHÖNBRUNN, SAALBURG-EBERSDORF")
    for q, total, first in (("tiran", 65, [5348, 5349, 6106]), ("SOFIA", 264, [56271, 56272, 56273]),
                            ("münchen", 246, [7857, 7858, 9371])):
        res, n = cache.search(q, limit=3)
        assert n == total and [r.index for r in res] == first, (q, n, [r.index for r in res])
    places = cache.place_names().to_list()
    assert len(places) == 939351 and places[0] == "GUITGIA" and places[123456] == "SCHÖNBRUNN"
    log("cities: %d eeu.cty names in %.1f s, their place parts; searches give the known hits -- OK"
        % (len(names), t_names))


def check_road_search():
    import rns510_core as core
    mp = core.MapProject(ISO)
    mp.load()
    for q, total, first in (("TIRAN", 97, [139460, 1150059, 1239288]),
                            ("vitosha", 41, [4513494, 4514777, 4515499]), ("Ştefan", 0, [])):
        (res, n), t = timed(lambda: mp.search(q, limit=3))
        assert n == total and [r.index for r in res] == first, (q, n, [r.index for r in res])
    mp.close()
    log("road-name search (eeu.il): known totals and first hits; a search %.2f s -- OK" % t)


def check_house_numbers():
    import numpy as np
    doc = fcr.open_flat(os.path.join(DB, "eeuz.prd"))
    offsets = np.asarray(doc.offsets, np.uint32)
    (ids, lo, hi), t_walk = timed(lambda: nc.prd_ranges(doc.data, offsets, len(offsets) - 1, doc.block_size,
                                                        doc.total_size))
    # one row per road with a range (8,789,272 entries in the file)
    assert len(ids) == 4232625 and ids.dtype == np.uint32 and bool((np.diff(ids.astype(np.int64)) > 0).all())
    assert ids[:3].tolist() == [2, 3, 5] and lo[:3].tolist() == [1, 1, 1] and hi[:3].tolist() == [9, 9, 49]
    assert int(hi.max()) == 55308
    assert [int(a.astype(np.int64).sum() % 1000003) for a in (ids, lo, hi)] == [673478, 995638, 838654]
    log("house numbers: eeuz.prd inflated on threads and walked in one native pass: %d roads with a range in "
        "%.1f s -- OK" % (len(ids), t_walk))


def check_tile_boxes():
    """Every tile's box from the layers' k-d trees (walked natively)."""
    import numpy as np
    for name, n, box100, lon_min_sum in (("eeuz.mg4", 6110, (9.18095, 9.26132, 45.47443, 45.61933), 181478.452),
                                         ("eeuz.mp0", 194705, (6.17547, 6.20862, 46.41648, 46.45699), 5367148.693)):
        path = os.path.join(DB, name)
        directory = mcr.read_directory(path)
        boxes, t = timed(lambda: mcr.kd_tile_boxes(path, directory))
        assert directory["num_tiles"] == n and int((~np.isnan(boxes[0])).sum()) == n, name
        assert all(abs(float(a[100]) - v) < 1e-9 for a, v in zip(boxes, box100)), name
        assert abs(float(np.nansum(boxes[0])) - lon_min_sum) < 1e-3, name
    log("tile boxes: every mg4 / mp0 tile has its k-d tree box (mp0's 194,705 in %.3f s) -- OK" % t)


def check_pois():
    if not os.path.exists(POI_DB):
        log("POIs: SKIPPED (no extracted POI.DB3)")
        return
    (cache, icons), t_load = timed(lambda: poidb.load_poi_cache_and_icons(POI_DB))
    assert len(cache["poi_id"]) == 4733183 and len(icons) == 61
    assert cache["poi_id"][:3].tolist() == [1, 2, 3] and cache["name"][:2] == ["GJANICA", "BLUE POINT"]
    assert int((cache["phone"] > 0).sum()) == 2212264
    assert sum(1 for x in cache["name"] if x is None) == 118421
    assert abs(cache["lon"][0] - 19.707929966971278) < 1e-12 and abs(cache["lat"][0] - 40.63416997902095) < 1e-12
    for q, total, first in (("MCDONALD", 4781, [2605, 12083]), ("аптека", 24713, [2734332, 2734440])):
        hits, n = poidb.search_pois(cache, q, limit=2)
        assert n == total and [h["poi_id"] for h in hits] == first, (q, n, [h["poi_id"] for h in hits])
    log("POIs: %d rows, %d icons, known names / phones / coordinates; load %.1f s; searches give the known "
        "hits -- OK" % (len(cache["poi_id"]), len(icons), t_load))


def main(argv=None):
    if not os.path.isdir(DB) or not os.path.exists(ISO):
        print("SKIPPED: needs %s and %s" % (DB, ISO))
        return
    log("native core version %d" % nc.VERSION)
    check_text_rules()
    check_street_index()
    check_cities()
    check_road_search()
    check_house_numbers()
    check_tile_boxes()
    check_pois()
    log("ALL NATIVE CORE TESTS PASSED")


if __name__ == "__main__":
    main()
