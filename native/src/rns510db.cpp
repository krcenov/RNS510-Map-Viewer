// rns510db -- SQLite databases read in place (e.g. POI.DB3 inside the map
// ISO) through a read-only VFS over a byte range of a file: only the pages a
// query needs are read, no copy of the database. See rns510core.h.
#define _CRT_SECURE_NO_WARNINGS
#include "rns510core.h"
#include "blob.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include "sqlite3.h"

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <io.h>
#include <windows.h>
#else
#include <sys/mman.h>
#include <unistd.h>
#endif

namespace {

// ---- the slice VFS ------------------------------------------------------
struct SliceFile {
    sqlite3_file base;
    FILE* f;
    int64_t offset;
    int64_t length;
    // the slice memory-mapped on first xFetch (read-only, file-backed): SQLite
    // then reads pages in place instead of copying them through xRead
    bool map_tried;
    void* view;          // the mapping's start (allocation-aligned)
    size_t view_len;
    const uint8_t* map;  // the slice's first byte inside the view
#ifdef _WIN32
    HANDLE hmap;
#endif
};

void slice_map(SliceFile* s) {
    s->map_tried = true;
    if (s->length <= 0) return;
#ifdef _WIN32
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    const int64_t gran = si.dwAllocationGranularity;
    HANDLE fh = reinterpret_cast<HANDLE>(_get_osfhandle(_fileno(s->f)));
    if (fh == INVALID_HANDLE_VALUE) return;
    s->hmap = CreateFileMappingW(fh, nullptr, PAGE_READONLY, 0, 0, nullptr);
    if (!s->hmap) return;
    const int64_t base = s->offset - s->offset % gran;
    const int64_t delta = s->offset - base;
    s->view_len = static_cast<size_t>(delta + s->length);
    s->view = MapViewOfFile(s->hmap, FILE_MAP_READ, static_cast<DWORD>(static_cast<uint64_t>(base) >> 32),
                            static_cast<DWORD>(base & 0xFFFFFFFF), s->view_len);
    if (!s->view) {
        CloseHandle(s->hmap);
        s->hmap = nullptr;
        return;
    }
    s->map = static_cast<const uint8_t*>(s->view) + delta;
#else
    const int64_t gran = sysconf(_SC_PAGESIZE);
    const int64_t base = s->offset - s->offset % gran;
    const int64_t delta = s->offset - base;
    s->view_len = static_cast<size_t>(delta + s->length);
    void* v = mmap(nullptr, s->view_len, PROT_READ, MAP_SHARED, fileno(s->f), static_cast<off_t>(base));
    if (v == MAP_FAILED) return;
    s->view = v;
    s->map = static_cast<const uint8_t*>(v) + delta;
#endif
}

void slice_unmap(SliceFile* s) {
#ifdef _WIN32
    if (s->view) UnmapViewOfFile(s->view);
    if (s->hmap) CloseHandle(s->hmap);
    s->hmap = nullptr;
#else
    if (s->view) munmap(s->view, s->view_len);
#endif
    s->view = nullptr;
    s->map = nullptr;
}

int64_t file_size(FILE* f) {
#ifdef _WIN32
    _fseeki64(f, 0, SEEK_END);
    return _ftelli64(f);
#else
    fseeko(f, 0, SEEK_END);
    return ftello(f);
#endif
}

int x_close(sqlite3_file* p) {
    auto* s = reinterpret_cast<SliceFile*>(p);
    slice_unmap(s);
    if (s->f) fclose(s->f);
    s->f = nullptr;
    return SQLITE_OK;
}

int x_fetch(sqlite3_file* p, sqlite3_int64 ofst, int amt, void** pp) {
    auto* s = reinterpret_cast<SliceFile*>(p);
    *pp = nullptr;
    if (!s->map_tried) slice_map(s);
    if (s->map && ofst >= 0 && ofst + amt <= s->length) *pp = const_cast<uint8_t*>(s->map + ofst);
    return SQLITE_OK;
}

int x_unfetch(sqlite3_file*, sqlite3_int64, void*) { return SQLITE_OK; }

int x_read(sqlite3_file* p, void* buf, int amt, sqlite3_int64 ofst) {
    auto* s = reinterpret_cast<SliceFile*>(p);
    int64_t avail = s->length - ofst;
    int64_t want = amt;
    if (avail < want) want = avail < 0 ? 0 : avail;
    size_t got = 0;
    if (want > 0) {
#ifdef _WIN32
        if (_fseeki64(s->f, s->offset + ofst, SEEK_SET) != 0) return SQLITE_IOERR_READ;
#else
        if (fseeko(s->f, s->offset + ofst, SEEK_SET) != 0) return SQLITE_IOERR_READ;
#endif
        got = fread(buf, 1, static_cast<size_t>(want), s->f);
    }
    if (got < static_cast<size_t>(amt)) {
        std::memset(static_cast<char*>(buf) + got, 0, static_cast<size_t>(amt) - got);
        return SQLITE_IOERR_SHORT_READ;
    }
    return SQLITE_OK;
}

int x_write(sqlite3_file*, const void*, int, sqlite3_int64) { return SQLITE_READONLY; }
int x_truncate(sqlite3_file*, sqlite3_int64) { return SQLITE_READONLY; }
int x_sync(sqlite3_file*, int) { return SQLITE_OK; }
int x_filesize(sqlite3_file* p, sqlite3_int64* size) {
    *size = reinterpret_cast<SliceFile*>(p)->length;
    return SQLITE_OK;
}
int x_lock(sqlite3_file*, int) { return SQLITE_OK; }
int x_unlock(sqlite3_file*, int) { return SQLITE_OK; }
int x_check_reserved(sqlite3_file*, int* out) {
    *out = 0;
    return SQLITE_OK;
}
int x_file_control(sqlite3_file*, int, void*) { return SQLITE_NOTFOUND; }
int x_sector_size(sqlite3_file*) { return 4096; }
int x_device_chars(sqlite3_file*) { return SQLITE_IOCAP_IMMUTABLE; }

const sqlite3_io_methods kSliceIo = {
    3, x_close, x_read, x_write, x_truncate, x_sync, x_filesize, x_lock, x_unlock, x_check_reserved,
    x_file_control, x_sector_size, x_device_chars, nullptr, nullptr, nullptr, nullptr, x_fetch, x_unfetch};

// file name: "<offset>|<length>|<path>" (length <= 0: to the end of the file)
int v_open(sqlite3_vfs*, sqlite3_filename name, sqlite3_file* p, int flags, int* out_flags) {
    auto* s = reinterpret_cast<SliceFile*>(p);
    s->base.pMethods = nullptr;
    s->f = nullptr;
    s->map_tried = false;
    s->view = nullptr;
    s->view_len = 0;
    s->map = nullptr;
#ifdef _WIN32
    s->hmap = nullptr;
#endif
    if (!name || !(flags & SQLITE_OPEN_MAIN_DB)) return SQLITE_CANTOPEN;
    const char* a = std::strchr(name, '|');
    const char* b = a ? std::strchr(a + 1, '|') : nullptr;
    if (!a || !b) return SQLITE_CANTOPEN;
    s->offset = std::strtoll(name, nullptr, 10);
    s->length = std::strtoll(a + 1, nullptr, 10);
    s->f = std::fopen(b + 1, "rb");
    if (!s->f) return SQLITE_CANTOPEN;
    if (s->length <= 0) s->length = file_size(s->f) - s->offset;
    s->base.pMethods = &kSliceIo;
    if (out_flags) *out_flags = SQLITE_OPEN_READONLY;
    return SQLITE_OK;
}

int v_delete(sqlite3_vfs*, const char*, int) { return SQLITE_IOERR_DELETE; }
int v_access(sqlite3_vfs*, const char*, int, int* out) {
    *out = 0;   // no journal / wal files
    return SQLITE_OK;
}
int v_fullpath(sqlite3_vfs*, const char* name, int n, char* out) {
    sqlite3_snprintf(n, out, "%s", name);
    return SQLITE_OK;
}
int v_randomness(sqlite3_vfs*, int n, char* out) {
    std::memset(out, 0, static_cast<size_t>(n));
    return n;
}
int v_sleep(sqlite3_vfs* v, int us) { return sqlite3_vfs_find(nullptr)->xSleep(v, us); }
int v_current_time(sqlite3_vfs*, double* t) {
    sqlite3_vfs* d = sqlite3_vfs_find(nullptr);
    return d->xCurrentTime(d, t);
}
int v_last_error(sqlite3_vfs*, int, char*) { return 0; }

sqlite3_vfs kSliceVfs = {1, sizeof(SliceFile), 1024, nullptr, "rns510slice", nullptr, v_open, v_delete,
                         v_access, v_fullpath, nullptr, nullptr, nullptr, nullptr, v_randomness, v_sleep,
                         v_current_time, v_last_error};

std::once_flag g_vfs_once;

}  // namespace

struct rc_db {
    sqlite3* db = nullptr;
    std::string error;
};

struct rc_rows {
    int64_t nrows = 0, ncols = 0;
    std::vector<int8_t> types;     // per cell: 0 null, 1 integer, 2 float, 3 text, 4 blob
    std::vector<int64_t> ints;     // integer cells
    std::vector<double> floats;    // float cells
    std::vector<int64_t> offs{0};  // text / blob cells: data[offs[k] .. offs[k+1]) (one per cell)
    std::string data;
};


namespace {
sqlite3_stmt* prepare(rc_db* d, const char* sql, const int64_t* params, int32_t n_params) {
    sqlite3_stmt* st = nullptr;
    if (sqlite3_prepare_v2(d->db, sql, -1, &st, nullptr) != SQLITE_OK) {
        d->error = sqlite3_errmsg(d->db);
        return nullptr;
    }
    for (int32_t i = 0; i < n_params; ++i) sqlite3_bind_int64(st, i + 1, params[i]);
    return st;
}

bool step_done(rc_db* d, sqlite3_stmt* st, int rc) {
    if (rc == SQLITE_DONE) return true;
    d->error = sqlite3_errmsg(d->db);
    sqlite3_finalize(st);
    return false;
}
}  // namespace

extern "C" {

rc_db* rc_db_open(const char* path, int64_t offset, int64_t length) {
    std::call_once(g_vfs_once, [] { sqlite3_vfs_register(&kSliceVfs, 0); });
    auto* d = new rc_db();
    char name[4096];
    std::snprintf(name, sizeof(name), "%lld|%lld|%s", static_cast<long long>(offset),
                  static_cast<long long>(length), path);
    if (sqlite3_open_v2(name, &d->db, SQLITE_OPEN_READONLY | SQLITE_OPEN_NOMUTEX, "rns510slice") != SQLITE_OK) {
        d->error = d->db ? sqlite3_errmsg(d->db) : "cannot open";
        if (d->db) sqlite3_close(d->db);
        d->db = nullptr;
    } else {
        // pages read in place from the mapped slice (up to SQLite's 2 GB mmap
        // limit; past it, the rest through xRead and the page cache)
        sqlite3_exec(d->db, "PRAGMA query_only=1; PRAGMA cache_size=-65536; PRAGMA mmap_size=2147418112;",
                     nullptr, nullptr, nullptr);
    }
    return d;
}

const char* rc_db_error(const rc_db* d) { return d->error.c_str(); }
int32_t rc_db_ok(const rc_db* d) { return d->db != nullptr; }

void rc_db_close(rc_db* d) {
    if (d->db) sqlite3_close(d->db);
    delete d;
}

rc_rows* rc_db_query(rc_db* d, const char* sql, const int64_t* params, int32_t n_params) {
    sqlite3_stmt* st = prepare(d, sql, params, n_params);
    if (!st) return nullptr;
    auto* r = new rc_rows();
    r->ncols = sqlite3_column_count(st);
    int rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        for (int c = 0; c < r->ncols; ++c) {
            int t = sqlite3_column_type(st, c);
            int8_t ty = 0;
            int64_t iv = 0;
            double fv = 0;
            if (t == SQLITE_INTEGER) { ty = 1; iv = sqlite3_column_int64(st, c); }
            else if (t == SQLITE_FLOAT) { ty = 2; fv = sqlite3_column_double(st, c); }
            else if (t == SQLITE_TEXT) {
                ty = 3;
                const char* p = reinterpret_cast<const char*>(sqlite3_column_text(st, c));
                r->data.append(p, static_cast<size_t>(sqlite3_column_bytes(st, c)));
            } else if (t == SQLITE_BLOB) {
                ty = 4;
                const char* p = static_cast<const char*>(sqlite3_column_blob(st, c));
                int n = sqlite3_column_bytes(st, c);
                if (p && n) r->data.append(p, static_cast<size_t>(n));
            }
            r->types.push_back(ty);
            r->ints.push_back(iv);
            r->floats.push_back(fv);
            r->offs.push_back(static_cast<int64_t>(r->data.size()));
        }
        ++r->nrows;
    }
    if (!step_done(d, st, rc)) { delete r; return nullptr; }
    sqlite3_finalize(st);
    return r;
}

void rc_rows_shape(const rc_rows* r, int64_t* nrows, int64_t* ncols) {
    *nrows = r->nrows;
    *ncols = r->ncols;
}
const int8_t* rc_rows_types(const rc_rows* r) { return r->types.data(); }
const int64_t* rc_rows_ints(const rc_rows* r) { return r->ints.data(); }
const double* rc_rows_floats(const rc_rows* r) { return r->floats.data(); }
const int64_t* rc_rows_offsets(const rc_rows* r) { return r->offs.data(); }
const char* rc_rows_data(const rc_rows* r) { return r->data.data(); }
int64_t rc_rows_size(const rc_rows* r) { return static_cast<int64_t>(r->data.size()); }
void rc_rows_free(rc_rows* r) { delete r; }

void rc_ints_shape(const rc_ints* r, int64_t* nrows, int64_t* ncols) {
    *nrows = r->nrows;
    *ncols = r->ncols;
}
const int64_t* rc_ints_data(const rc_ints* r) { return r->v.data(); }
void rc_ints_free(rc_ints* r) { delete r; }

struct rc_cols {
    int64_t nrows = 0;
    std::string kinds;
    std::vector<std::vector<int64_t>> ints;   // per column ('i', 'p')
    std::vector<rc_blob*> blobs;              // per column ('t', 'U'), owned until taken
    ~rc_cols() { for (auto* b : blobs) delete b; }
};

rc_cols* rc_db_columns(rc_db* d, const char* sql, const char* kinds) {
    sqlite3_stmt* st = prepare(d, sql, nullptr, 0);
    if (!st) return nullptr;
    auto* r = new rc_cols();
    r->kinds = kinds;
    size_t nc = r->kinds.size();
    // '^' is no query column: the upper-cased copy of the text column before it
    std::vector<int> src(nc, -1);
    int ncols_sql = 0;
    bool bad = false;
    for (size_t c = 0; c < nc; ++c) {
        if (r->kinds[c] == '^') {
            if (c == 0 || r->kinds[c - 1] != 't') bad = true;
        } else {
            src[c] = ncols_sql++;
        }
    }
    if (bad || ncols_sql != sqlite3_column_count(st)) {
        d->error = "column kinds do not match the query";
        sqlite3_finalize(st);
        delete r;
        return nullptr;
    }
    r->ints.resize(nc);
    r->blobs.assign(nc, nullptr);
    for (size_t c = 0; c < nc; ++c)
        if (r->kinds[c] == 't' || r->kinds[c] == 'U' || r->kinds[c] == '^') r->blobs[c] = new rc_blob();
    std::string tmp;
    int rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        for (size_t c = 0; c < nc; ++c) {
            if (r->kinds[c] == '^') {
                rc_blob* from = r->blobs[c - 1];
                rc_blob* b = r->blobs[c];
                std::string_view sv = from->item(from->count() - 1);
                tmp.clear();
                rc_fold_utf8(sv, 1, tmp);
                b->add(tmp);
                b->aux.push_back(from->aux.back());
                continue;
            }
            int ci = src[c];
            int t = sqlite3_column_type(st, ci);
            switch (r->kinds[c]) {
            case 'i':
                r->ints[c].push_back(t == SQLITE_NULL ? -1 : sqlite3_column_int64(st, ci));
                break;
            case 'p': {   // phone: the number when 1..18 ASCII digits, else 0
                int64_t v = 0;
                if (t == SQLITE_TEXT) {
                    const unsigned char* p = sqlite3_column_text(st, ci);
                    int n = sqlite3_column_bytes(st, ci);
                    bool digits = n >= 1 && n <= 18;
                    int64_t x = 0;
                    for (int i = 0; i < n && digits; ++i) {
                        if (p[i] < '0' || p[i] > '9') digits = false;
                        else x = x * 10 + (p[i] - '0');
                    }
                    v = digits ? x : 0;
                }
                r->ints[c].push_back(v);
                break;
            }
            default: {    // 't' text, 'U' text upper-cased (Python's str.upper)
                rc_blob* b = r->blobs[c];
                if (t == SQLITE_NULL) {
                    b->add("", 0);
                    b->aux.push_back(1);
                } else {
                    const char* p = reinterpret_cast<const char*>(sqlite3_column_text(st, ci));
                    std::string_view sv(p, static_cast<size_t>(sqlite3_column_bytes(st, ci)));
                    if (r->kinds[c] == 'U') {
                        tmp.clear();
                        rc_fold_utf8(sv, 1, tmp);
                        b->add(tmp);
                    } else {
                        b->add(sv);
                    }
                    b->aux.push_back(0);
                }
            }
            }
        }
        ++r->nrows;
    }
    if (!step_done(d, st, rc)) { delete r; return nullptr; }
    sqlite3_finalize(st);
    return r;
}

int64_t rc_cols_nrows(const rc_cols* r) { return r->nrows; }
const int64_t* rc_cols_ints(const rc_cols* r, int32_t col) { return r->ints[col].data(); }
rc_blob* rc_cols_take_blob(rc_cols* r, int32_t col) {
    rc_blob* b = r->blobs[col];
    r->blobs[col] = nullptr;
    return b;
}
void rc_cols_free(rc_cols* r) { delete r; }

}  // extern "C"
