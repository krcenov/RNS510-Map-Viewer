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

// --- eeuz.prd (house-number ranges) ------------------------------------------
// Records after `header` bytes: u8 len + name, u8 len + phonetic text,
// u32 road id, u32 min, u32 max.
// Streaming walk: feed the decompressed file in order, piece by piece (a
// record may span pieces); the first `header` bytes are skipped. Then
// rc_prd_stream_finish(): road id / min / max of the records with max != 0,
// as an rc_ints (3 columns); the stream is freed.
typedef struct rc_prd_stream rc_prd_stream;
typedef struct rc_ints rc_ints;
RC_API rc_prd_stream* rc_prd_stream_new(int64_t header);
RC_API void rc_prd_stream_feed(rc_prd_stream* s, const uint8_t* data, int64_t size);
RC_API rc_ints* rc_prd_stream_finish(rc_prd_stream* s);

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
// Every column of the result as int64 (NULL -> missing), column after column.
RC_API rc_ints* rc_db_int_columns(rc_db* d, const char* sql, int64_t missing);
// One text column as phone numbers: the number when 1..18 ASCII digits, else 0.
RC_API rc_ints* rc_db_phone_column(rc_db* d, const char* sql);
RC_API void rc_ints_shape(const rc_ints* r, int64_t* nrows, int64_t* ncols);
RC_API const int64_t* rc_ints_data(const rc_ints* r);
RC_API void rc_ints_free(rc_ints* r);
// One text column as a blob; aux 1 where the value is NULL.
RC_API rc_blob* rc_db_text_column(rc_db* d, const char* sql);

// --- route search (rns510route.cpp) --------------------------------------------
// rns510_route.Router's A* over tile graphs handed over by Python (layers 0-4:
// mp0, mg1..mg4; keys in 1e-5 degrees). Resumable: rc_router_run() returns 0
// (found), 1 (no route) or 2 (needs data: rc_router_need() gives (layer, cx, cy)
// cells or (layer, -1, tile id) tiles; add them and run again).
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
RC_API void rc_router_set_cell(rc_router* r, int32_t layer, int64_t cx, int64_t cy, const int64_t* tile_ids,
                               int64_t n);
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
RC_API int64_t rc_router_need(const rc_router* r, int64_t* out, int64_t cap);
// The path: (layer, tile id, edge, fwd) per step, start to end; end junction
// and the number of expanded junctions.
RC_API int64_t rc_router_path(const rc_router* r, int64_t* out, int64_t cap, int64_t* end_xy, int64_t* expanded);

#ifdef __cplusplus
}
#endif
