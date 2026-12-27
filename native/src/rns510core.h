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

// --- eeuz.prd --------------------------------------------------------------
// Records after `header` bytes: u8 len + name, u8 len + phonetic text,
// u32 road id, u32 min, u32 max. rc_prd_count: records with max != 0;
// rc_prd_fill writes their road id / min / max (at most cap), returns count.
RC_API int64_t rc_prd_count(const uint8_t* data, int64_t size, int64_t header);
RC_API int64_t rc_prd_fill(const uint8_t* data, int64_t size, int64_t header, uint32_t* ids,
                           uint32_t* lo, uint32_t* hi, int64_t cap);

// --- text columns (sqlite group_concat) ----------------------------------------
// Fields of `text` split at `sep`: integers (empty -> `missing`); returns the
// number of fields (at most cap written).
RC_API int64_t rc_parse_ints(const char* text, int64_t size, char sep, int64_t missing,
                             int64_t* out, int64_t cap);
// Phone fields: the number when the field is 1..18 ASCII digits, else 0.
RC_API int64_t rc_parse_phones(const char* text, int64_t size, char sep, int64_t* out, int64_t cap);

#ifdef __cplusplus
}
#endif
