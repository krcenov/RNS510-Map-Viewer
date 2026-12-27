# RNS510 Map Viewer

A viewer for the navigation map discs of the VW RNS-510 head unit. It reads the
map disc image (ISO) directly and shows it the way the unit does: the roads, POIs,
traffic messages and guidance on the map, with the head unit's own menus, texts,
icons and colours read from its firmware at runtime. It is read-only: it never
changes the map disc.

**All research findings, file-format documentation and firmware reverse
engineering live in the [project wiki](https://github.com/krcenov/RNS510-Map-Viewer/wiki)**;
this README only covers what you need to run the viewer. Start at the wiki's
[Home page](https://github.com/krcenov/RNS510-Map-Viewer/wiki/Home).

Editing maps (adding or changing roads, building a new disc image) is not part of
this project; it will be a separate project.

---

## What you need

- **A map disc image**, e.g. `CD_8555.ISO` (~6.5 GB): an official VW navigation map
  disc, "EU East V17" (Navteq EEU 2019Q1, VW part number `1T0051859AR`). Open it with
  *File → Open Map ISO…*, then press the power knob on the left of the bezel.
- **The head unit's firmware**, for the menus: its HMI archive `A_HDD.FRG` (firmware
  6276, also read from 1500), expected at
  `BASE/Firmware/6276_MOD_C14/APPS/SILVER_1/RNSMIDEC/PROG/A_HDD.FRG`. Without it the
  viewer cannot bring up the map.
- Python 3 with `pycdlib`, `Pillow`, `numpy`, `PyOpenGL` and `pyopengltk`. Optional:
  `numba` (faster tile loading). Everything else is the standard library (`tkinter`,
  `sqlite3`, `zlib`).

No firmware is included in this repository; `test_data/` holds only a few small
map-tile samples for the tests (see Licence).

---

## Running

    py rns510_map_viewer.py          # the map viewer
    py rns510_firmware_viewer.py     # explores the firmware's embedded Java application
    py run_all_tests.py              # every test suite, in one window

Use the `py` launcher (plain `python` may not be on `PATH`). The wiki's
[Map Viewer Tool](https://github.com/krcenov/RNS510-Map-Viewer/wiki/Map-Viewer-Tool)
page lists the viewer's features.

---

## Repo layout

- `rns510_map_viewer.py` — the map viewer (map data, drawing, the bezel, guidance).
- `rns510_fwmenus.py` — the head unit's menus, drawn from its firmware.
- `rns510_hmi.py` — the navigation state behind the menus (destinations, tours, settings).
- `rns510_route.py` — route calculation and guidance.
- `rns510_core.py` — the road name index (`eeu.rd` / `eeu.il`), read in place for search.
- `rns510_iso.py` — reading files straight out of the ISO image.
- `rns510_firmware_viewer.py` — a firmware explorer (the embedded Java classes).
- `research/` — format readers, one per file format; `research/parcel_reader.py`
  reads the road tiles (`mp0`, `mg1`–`mg4`) and `research/hmi_firmware.py` the
  firmware's screens, texts, images and fonts. `research/parcel_fast.py` is an
  optional Numba version of the tile decoding.
- `test_map_viewer.py`, `test_fw_menus.py` — tests against the real map disc and
  firmware; `test_parcel_reader.py` runs on small samples in `test_data/`.
  `run_all_tests.py` runs all three in one window.

---

## Contributing / continuing this work

This is a personal research project, not a packaged product: no installer, no
guarantees. If you're picking up where this left off, read the wiki's
[Home page](https://github.com/krcenov/RNS510-Map-Viewer/wiki/Home) first.

## Licence

The code in this repository is licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE): you may use, change and share it
for any **noncommercial** purpose (personal study, research, hobby projects,
education and the like). **Commercial use is not permitted** without a separate
licence from the author.

Anyone who passes on any part of this code must include the licence (or its URL)
and this line from it:

    Required Notice: Copyright (c) 2026 Kristiyan (krcenov) - RNS510 Map Viewer, https://github.com/krcenov/RNS510-Map-Viewer

If you build on this project or its findings, please credit it with a link to
<https://github.com/krcenov/RNS510-Map-Viewer>.

Earlier versions of this repository were published under GPL v3 and stay
available under it. The first map-tile parcel decoder was contributed by
[dmorsin](https://github.com/dmorsin) (pull request #1, under GPL v3); the
current `research/parcel_reader.py` core is a rewrite.

The licence covers the code and documentation written for this project only. The
small map-tile samples in `test_data/` are taken from the map disc and are not
covered by it; no firmware is included.
