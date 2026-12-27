// rns510core -- the RNS510 Map Viewer's native core: the hot loops over
// the disc's big tables, with a plain C interface (Python calls it through
// ctypes; a C++ application can link it directly).
//
// Text results are "blobs": items in order, each UTF-8 and without NUL,
// stored back to back with a NUL after every item, plus each item's start
// offset (count + 1 offsets, the last one = data size) and an optional
// int64 side array (aux) of one value per item.
#pragma once
#include <stdint.h>

#ifdef _WIN32
#  ifdef RNS510CORE_BUILD
#    define RC_API __declspec(dllexport)
#  else
#    define RC_API __declspec(dllimport)
#  endif
#else
#  define RC_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct rc_blob rc_blob;

RC_API int32_t rc_version(void);

// --- blobs ---------------------------------------------------------------
RC_API const char* rc_blob_data(const rc_blob* b);
RC_API int64_t rc_blob_size(const rc_blob* b);
RC_API int64_t rc_blob_count(const rc_blob* b);
RC_API const int64_t* rc_blob_offsets(const rc_blob* b);
RC_API const int64_t* rc_blob_aux(const rc_blob* b);   // NULL when absent
RC_API void rc_blob_free(rc_blob* b);
// Items given as `data` split at `sep` (e.g. "\0"-joined UTF-8 names).
RC_API rc_blob* rc_blob_from_joined(const char* data, int64_t size, char sep);

// --- fixed-size name fields ------------------------------------------------
// Record i's name: `size` bytes at body[i*rec_size + off], cut at the first
// NUL. encoding 0: Latin-1; 1: UTF-8 when valid, else Latin-1.
RC_API rc_blob* rc_fixed_names(const uint8_t* body, int64_t n, int64_t rec_size, int64_t off,
                               int64_t size, int32_t encoding);
// The distinct items (exact bytes), empty ones dropped, in byte order.
RC_API rc_blob* rc_distinct(const rc_blob* in);
// Python's sorted({s.strip().upper() for s in items if s}).
RC_API rc_blob* rc_upper_sorted_unique(const rc_blob* in);
// Every item through Python's str.lower (mode 0) or str.upper (mode 1).
RC_API rc_blob* rc_fold(const rc_blob* in, int32_t mode);

// Python's [s.split(",", 1)[0].strip() for s in items] keeping the non-empty
// ones, over all items or the n listed in `idx` (in that order).
RC_API rc_blob* rc_place_parts(const rc_blob* in, const int64_t* idx, int64_t n);

// --- eeu.rd ------------------------------------------------------------------
// One pass over n 67-byte records: lon / lat (i32 at 8 / 12) and flags: bit 0
// the highway bit (roadInfo byte 7, bit 0), bit 1 (highway records only) the
// name is route-code shaped, ^[A-Za-z]{0,4}-?\d{1,5}[A-Za-z]?$ (as
// iof_reader.is_route_like_name(), "$" also before one trailing newline).
RC_API void rc_rd_scan(const uint8_t* body, int64_t n, int32_t* lon, int32_t* lat, uint8_t* flags);

// --- search ------------------------------------------------------------------
// Items containing `needle` (bytes): writes the first `cap` indices to `out`,
// returns how many were written; *total = all matches.
RC_API int64_t rc_find(const rc_blob* hay, const char* needle, int64_t needle_len,
                       int64_t* out, int64_t cap, int64_t* total);
// The distinct code points at character position `skip_chars` of items
// [lo, hi) that are longer than that, ascending; returns how many (at most
// `cap` written).
RC_API int64_t rc_next_chars(const rc_blob* sorted, int64_t lo, int64_t hi, int64_t skip_chars,
                             int32_t* out, int64_t cap);

// --- eeu.il --------------------------------------------------------------------
// The name list after the 94-byte header: per entry an 11-byte prefix (first
// u32 = eeu.rd record index, in aux) and a NUL-terminated Latin-1 name.
RC_API rc_blob* rc_il_entries(const uint8_t* body, int64_t size);

// --- FLAT_COMPRESSED (zlib, rns510inflate.cpp) ---------------------------------
// Blocks [first, last) of a flat file inflated on `threads` threads into
// `out`, block k at (k - first) * block_size (each block block_size bytes,
// the file's last block shorter): comp = the whole file, offsets = its
// n + 1 block offsets (u32). Returns the bytes written, -1 if a block fails.
RC_API int64_t rc_inflate_blocks(const uint8_t* comp, const uint32_t* offsets, int64_t first, int64_t last,
                                 int64_t block_size, int64_t total_size, uint8_t* out, int32_t threads);

// --- integer tables -----------------------------------------------------------
// (eeuz.prd's records after `header` bytes: u8 len + name, u8 len + phonetic
// text, u32 road id, u32 min, u32 max -- see rc_prd_ranges below.)
typedef struct rc_ints rc_ints;
RC_API void rc_ints_shape(const rc_ints* r, int64_t* nrows, int64_t* ncols);
RC_API const int64_t* rc_ints_data(const rc_ints* r);   // column after column
RC_API void rc_ints_free(rc_ints* r);

// --- map tiles (MAP_COMPRESSED k-d tree) ------------------------------------------
// The tile boxes from a layer's k-d tree: `nodes` = kd_cnt records of 13
// bytes (i32 edge, i32 lo index, i32 hi index, u8 flags: bit0 cut axis,
// bit1/2/3 lo subtree/empty/leaf, bit5/6/7 hi subtree/empty/leaf), root box
// in 1e-5 degrees. Writes each leaf tile's box (degrees) to lon_min[tile] ...
// (tiles without a box stay NaN); returns how many tiles got one.
RC_API int64_t rc_kd_tile_boxes(const uint8_t* nodes, int64_t kd_cnt, int32_t min_long, int32_t min_lat,
                                int32_t max_long, int32_t max_lat, int64_t num_tiles, double* lon_min,
                                double* lon_max, double* lat_min, double* lat_max);

// --- parcels (a decompressed map tile) ------------------------------------------
// The road segments of one parcel (parcel_reader.parse_parcel() +
// build_polylines(), simple turn bans, node slots): section offsets / sizes /
// counts from the parcel header. NULL when the parcel needs the reference
// decoder (anything it would reject). Arrays (int64) by index:
//  0 seginfo, 1 left, 2 right, 3 starts (segments + 1), 4 lon, 5 lat (1e-5
//  degrees), 6 marker, 7 ban_from, 8 ban_to, 9 ban_side, 10 ns_start,
//  11 ns_count, 12 slot_seg, 13 slot_side.
typedef struct rc_parcel rc_parcel;
RC_API rc_parcel* rc_parcel_decode(const uint8_t* b, int64_t blen, int64_t pos_off, int64_t pos_size,
                                   int64_t pos_cnt, int64_t exc_off, int64_t exc_size, int64_t exc_cnt,
                                   int64_t seg_off, int64_t seg_size, int64_t seg_cnt, int64_t nodes_off,
                                   int64_t nodes_size, int64_t shp_off, int64_t shp_cnt);
RC_API const int64_t* rc_parcel_array(const rc_parcel* p, int32_t which, int64_t* len);
// All 14 arrays back to back into `out` (sizes[k] = length of array k);
// returns the total. Call with out NULL to get the sizes and total only.
RC_API int64_t rc_parcel_pack(const rc_parcel* p, int64_t* sizes, int64_t* out);
RC_API void rc_parcel_free(rc_parcel* p);

// --- SQLite databases read in place (rns510db.cpp) ------------------------------
// A read-only database in `path` at byte `offset`, `length` bytes long (<= 0:
// to the end of the file) -- e.g. POI.DB3 inside the ISO; only the pages a
// query needs are read. Check rc_db_ok(); rc_db_error() after a failure.
typedef struct rc_db rc_db;
typedef struct rc_rows rc_rows;
RC_API rc_db* rc_db_open(const char* path, int64_t offset, int64_t length);
RC_API int32_t rc_db_ok(const rc_db* d);
RC_API const char* rc_db_error(const rc_db* d);
RC_API void rc_db_close(rc_db* d);
// Any query, integer parameters bound in order; NULL on error. Cells row by
// row: types (0 null, 1 integer, 2 float, 3 text, 4 blob), ints, floats, and
// each cell's bytes data[offsets[k] .. offsets[k+1]).
RC_API rc_rows* rc_db_query(rc_db* d, const char* sql, const int64_t* params, int32_t n_params);
RC_API void rc_rows_shape(const rc_rows* r, int64_t* nrows, int64_t* ncols);
RC_API const int8_t* rc_rows_types(const rc_rows* r);
RC_API const int64_t* rc_rows_ints(const rc_rows* r);
RC_API const double* rc_rows_floats(const rc_rows* r);
RC_API const int64_t* rc_rows_offsets(const rc_rows* r);
RC_API const char* rc_rows_data(const rc_rows* r);
RC_API int64_t rc_rows_size(const rc_rows* r);
RC_API void rc_rows_free(rc_rows* r);
// One query's columns in one pass; kinds, one letter per column: 'i' integer
// (NULL -> -1), 'p' phone (the number when 1..18 ASCII digits, else 0), 't'
// text, 'U' text upper-cased like Python's str.upper (text blobs: aux 1 where
// NULL). Take each text column's blob with rc_cols_take_blob (then yours).
typedef struct rc_cols rc_cols;
RC_API rc_cols* rc_db_columns(rc_db* d, const char* sql, const char* kinds);
RC_API int64_t rc_cols_nrows(const rc_cols* r);
RC_API const int64_t* rc_cols_ints(const rc_cols* r, int32_t col);
RC_API rc_blob* rc_cols_take_blob(rc_cols* r, int32_t col);
RC_API void rc_cols_free(rc_cols* r);

// --- route search (rns510route.cpp) --------------------------------------------
// rns510_route.Router's A* over the map tiles (layers 0-4: mp0, mg1..mg4;
// keys in 1e-5 degrees). Its map cells and tiles come from the rc_rtiles set
// with rc_router_set_rtiles() (below), tiles read from the map files when
// first reached. rc_router_run() returns 0 (found), 1 (no route) or 3 (a
// tile could not be read).
typedef struct rc_router rc_router;
RC_API rc_router* rc_router_new(void);
RC_API void rc_router_free(rc_router* r);
RC_API void rc_router_clear(rc_router* r);
RC_API int32_t rc_router_has_tile(const rc_router* r, int32_t layer, int64_t tile_id);
RC_API void rc_router_add_tile(rc_router* r, int32_t layer, int64_t tile_id, int64_t m, const int64_t* ax,
                               const int64_t* ay, const int64_t* bx, const int64_t* by, const double* length,
                               const uint8_t* l2r, const uint8_t* r2l, const int32_t* klass, const uint8_t* toll,
                               const int64_t* speed_lr, const int64_t* speed_rl, const uint8_t* along,
                               int64_t n_bans, const int64_t* ban_from, const int64_t* ban_to);
// variant 0: a leg (all layers within radii, then rc_router_add_start /
// rc_router_add_goal); 1: an mp0 path from src to dst inside the ellipse
// limit_m. mode 0 fastest, 1 shortest, 2 economic. avoid: x0, y0, x1, y1 per area.
RC_API void rc_router_begin(rc_router* r, int32_t variant, int32_t mode, int32_t avoid_motorways,
                            int32_t avoid_ferries, int32_t avoid_tolls, const double* radii, int64_t src_x,
                            int64_t src_y, int64_t dst_x, int64_t dst_y, double limit_m, int64_t max_expanded,
                            double block_penalty, const int64_t* blocked_xy, int64_t n_blocked,
                            const double* avoid, int64_t n_avoid);
RC_API void rc_router_add_start(rc_router* r, int64_t x, int64_t y, double cost, int32_t layer, int64_t tile_id,
                                int32_t edge, int32_t fwd);
RC_API void rc_router_add_goal(rc_router* r, int64_t x, int64_t y, double cost, int32_t fwd);
RC_API int32_t rc_router_run(rc_router* r);
// The path: (layer, tile id, edge, fwd) per step, start to end; end junction
// and the number of expanded junctions.
RC_API int64_t rc_router_path(const rc_router* r, int64_t* out, int64_t cap, int64_t* end_xy, int64_t* expanded);

// --- the router's tiles from parcel bytes (rns510tiles.cpp) ---------------------
// rc_rtiles: the eeu.si lookups (by seginfo index), the layers' k-d tree tile
// boxes (MapData._bbox_arrays) and the blocked stretch's points. A
// decompressed parcel becomes the route graph rns510_route.TileGraph holds:
// end keys, lengths, directions, class, toll, ADAS speeds, simple turn bans,
// "runs along a block" flags (generalized layers). Graph status: 0 decoded,
// 1 not a readable parcel (no roads), 2 the segment decoder refused it (no roads).
typedef struct rc_rtiles rc_rtiles;
typedef struct rc_rgraph rc_rgraph;
RC_API rc_rtiles* rc_rtiles_new(int64_t n_si, const uint8_t* l2r, const uint8_t* r2l, const int32_t* klass,
                                const uint8_t* toll);
RC_API void rc_rtiles_free(rc_rtiles* rt);
RC_API void rc_rtiles_set_boxes(rc_rtiles* rt, int32_t layer, int64_t n, const int64_t* ids, const double* lon_min,
                                const double* lon_max, const double* lat_min, const double* lat_max);
RC_API void rc_rtiles_set_blocked(rc_rtiles* rt, const double* lonlat, int64_t n);
// The sorted tile ids of map cell (cx, cy) (Router.tiles_at): call with out
// NULL to look them up and get the count, then again to copy them.
RC_API int64_t rc_rtiles_cell(rc_rtiles* rt, int32_t layer, int64_t cx, int64_t cy, int64_t* out, int64_t cap);
// The search's map cells and tiles come from `rt` (kept alive by the caller).
RC_API void rc_router_set_rtiles(rc_router* r, rc_rtiles* rt);
// Where `layer`'s tiles are: the file (UTF-8 path), the layer's start in it
// (base: an ISO image's file offset, else 0) and the layer directory per
// tile id (offset from base, decompressed and compressed length).
RC_API void rc_rtiles_set_source(rc_rtiles* rt, int32_t layer, const char* path_utf8, int64_t base, int64_t n,
                                 const int64_t* off, const int64_t* declen, const int64_t* complen);
// Tile `tile_id` of `layer` decompressed (zlib) into a new buffer *out
// (free with rc_rtiles_free_parcel()); returns its length, -1 if unreadable.
RC_API int64_t rc_rtiles_parcel(rc_rtiles* rt, int32_t layer, int64_t tile_id, uint8_t** out);
RC_API void rc_rtiles_free_parcel(uint8_t* p);
// Reads, decodes and adds the tile to `r` (if not there yet); returns the
// graph status, -1 if unreadable. ahead: also read the tiles around it on
// worker threads, for the search to find ready (a long leg search).
RC_API int32_t rc_rtiles_load(rc_rtiles* rt, rc_router* r, int32_t layer, int64_t tile_id, int32_t ahead);
// The same graph for Python (TileGraph): ints 0 ax, 1 ay, 2 bx, 3 by, 4 l2r,
// 5 r2l, 6 klass, 7 toll, 8 speed_lr, 9 speed_rl, 10 ban_from, 11 ban_to.
RC_API rc_rgraph* rc_rgraph_decode(const rc_rtiles* rt, int32_t layer, const uint8_t* blob, int64_t blen);
RC_API int32_t rc_rgraph_status(const rc_rgraph* g);
RC_API const int64_t* rc_rgraph_ints(const rc_rgraph* g, int32_t which, int64_t* len);
RC_API const double* rc_rgraph_length(const rc_rgraph* g, int64_t* len);
RC_API const uint8_t* rc_rgraph_along(const rc_rgraph* g, int64_t* len);
RC_API void rc_rgraph_free(rc_rgraph* g);

// --- firmware menu drawing (rns510render.cpp) ----------------------------------
// The RGBA image src (sw x sh) laid over dst (dw x dh, rows back to back) at
// (x, y), in place and clipped: PIL.Image.alpha_composite's exact pixels.
RC_API void rc_alpha_over(uint8_t* dst, int32_t dw, int32_t dh, const uint8_t* src, int32_t sw, int32_t sh,
                          int32_t x, int32_t y);

// --- area naming / drawing (rns510draw.cpp) -------------------------------------
// eeu.rd records inside a lon/lat box (lon_i/lat_i: every record's 1e-5 degree
// coordinates; body: the records) as a name index: rc_rdidx_match() names
// points by their exact record, else the nearest one within tol_deg
// (cell_deg grid, 3 x 3 cells). Name ids index rc_rdidx_names() (distinct
// non-empty names in byte order).
typedef struct rc_rdidx rc_rdidx;
RC_API rc_rdidx* rc_rdidx_build(const int32_t* lon_i, const int32_t* lat_i, int64_t n, const uint8_t* body,
                                int64_t rec_size, int64_t name_off, int64_t name_size, double lon_min,
                                double lon_max, double lat_min, double lat_max, double cell_deg);
RC_API void rc_rdidx_free(rc_rdidx* ix);
RC_API int64_t rc_rdidx_records(const rc_rdidx* ix);
RC_API rc_blob* rc_rdidx_names(const rc_rdidx* ix);
RC_API void rc_rdidx_match(const rc_rdidx* ix, const double* xy, int64_t n, double tol_deg, int32_t* out);
RC_API int64_t rc_rdidx_exact_ids(const rc_rdidx* ix, int32_t* out);
// Name fields of records ids[0..n) (aux 1: id out of range).
RC_API rc_blob* rc_record_names(const uint8_t* body, int64_t nrec, int64_t rec_size, int64_t name_off,
                                int64_t name_size, const int64_t* ids, int64_t n);
// Distinct name fields of the records with mask[i] != 0, in byte order.
RC_API rc_blob* rc_masked_distinct_names(const uint8_t* body, int64_t nrec, int64_t rec_size, int64_t name_off,
                                         int64_t name_size, const uint8_t* mask);
// No-pan canvas projection (strides in elements; rotate: turn by cos rc, sin rs).
RC_API void rc_project(const double* lon, int64_t lon_stride, const double* lat, int64_t lat_stride, int64_t n,
                       double clon, double clat, double cos_lat, double scale, int32_t rotate, double rc,
                       double rs, double w2, double h2, double* xs, double* ys);
// GL vertices of half-open point ranges; kind 0 edges, 1 divided edges, 2 dots.
RC_API int64_t rc_range_vertices(const double* cx, const double* cy, const int64_t* bounds, int64_t nranges,
                                 int32_t kind, double off, double* out);
// One-way symbol positions (x, y, ux, uy) along segments; returns the count.
RC_API int64_t rc_oneway_symbols(const double* xs, const double* ys, const int64_t* starts, const int64_t* segs,
                                 const uint8_t* fwd, int64_t n, double w, double h, double step, double* out,
                                 int64_t cap);
// Boxes meeting a query box, by area limits; returns the count.
RC_API int64_t rc_box_query(const double* lon_min, const double* lon_max, const double* lat_min,
                            const double* lat_max, const double* area, int64_t n, double q_lon_min, double q_lon_max,
                            double q_lat_min, double q_lat_max, double min_area, int32_t use_max, double max_area,
                            int64_t* out);

// --- loads after the disc opens (rns510loads.cpp) --------------------------------
// POI.DB3 Coordinate values (64-bit Morton codes: even bits longitude, odd
// bits latitude, each over 360 degrees) as degrees.
RC_API void rc_morton_decode(const int64_t* coords, int64_t n, double* lon, double* lat);
// eeuz.prd's house-number ranges in one pass over the FLAT_COMPRESSED file
// (inflated on threads while the records are walked): 3 columns, road id /
// min / max, one row per road id with a range (its first entry), sorted by
// road id. NULL when a block fails to inflate.
RC_API rc_ints* rc_prd_ranges(const uint8_t* comp, const uint32_t* offsets, int64_t n_blocks, int64_t block_size,
                              int64_t total_size, int64_t header, int32_t threads);
// The distinct non-empty name fields of n fixed records (cut at the first NUL,
// Latin-1) as UTF-8, in byte order -- de-duplicated on the raw bytes in one
// pass, so only the distinct names are converted.
RC_API rc_blob* rc_rd_distinct_names(const uint8_t* body, int64_t n, int64_t rec_size, int64_t off, int64_t size);

// --- drawing tiles (rns510tiles_draw.cpp) ---------------------------------------
// One decompressed tile -> map_compressed_reader.build_tile_arrays_from_parcel()'s
// arrays. status 0 decoded; 1 the reference would raise (tile unresolved); 2
// the segment decoder refused the parcel. rc_dtile_pack: 23 int64 arrays
// back to back (sizes into `sizes`, data into `out`, either may be NULL; returns
// the total); rc_dtile_xy: the kept points, lon, lat pairs in degrees.
typedef struct rc_dtile rc_dtile;
RC_API rc_dtile* rc_dtile_decode(const uint8_t* blob, int64_t blen);
RC_API int32_t rc_dtile_status(const rc_dtile* t);
RC_API int64_t rc_dtile_pack(const rc_dtile* t, int64_t* sizes, int64_t* out);
RC_API const double* rc_dtile_xy(const rc_dtile* t, int64_t* n);
RC_API void rc_dtile_free(rc_dtile* t);

#ifdef __cplusplus
}
#endif
