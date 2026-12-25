# MP0 / MG1–MG4 Parcel Internals — moved to the wiki

This note has moved to the project wiki, where it was corrected and
extended (the header beyond entry 16 is fully decoded, section ends use
the whole header, the `mg` "segment tail" is the next section, and the
"trailing bytes" after the short address list are the second address
lists):

- [Parcel core sections](https://github.com/krcenov/RNS510-Map-Viewer/wiki/Parcel-Core-Sections) —
  positions, segments, nodes, shapes, address lists, building polylines
- [Parcel header (`pcl_offs`)](https://github.com/krcenov/RNS510-Map-Viewer/wiki/Parcel-Header-pcl_offs) —
  the full 326-byte section table

The other parcel sections (speed limits, turn restrictions, signposts,
traffic signs, lanes, z-levels, time restrictions) have their own wiki
pages, linked from the wiki sidebar. Reader: `research/parcel_reader.py`.
