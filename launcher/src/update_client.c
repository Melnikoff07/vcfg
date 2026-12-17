// VCFG beta self-update client implementation (simplified round-3 design).
// Pure C99, zero external JSON/HTTP dependencies, host-testable with fault injection.
#if !defined(_WIN32)
#  ifndef _POSIX_C_SOURCE
#    define _POSIX_C_SOURCE 200809L
#  endif
#endif

#include "update_client.h"
#include "update_sha256.h"

#include <ctype.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  include <winsock2.h>
#  include <ws2tcpip.h>
#  include <windows.h>
#  include <io.h>
#  include <sys/stat.h>
#else
#  include <arpa/inet.h>
#  include <fcntl.h>
#  include <netinet/in.h>
#  include <sys/select.h>
#  include <sys/socket.h>
#  include <sys/stat.h>
#  include <sys/time.h>
#  include <time.h>
#  include <unistd.h>
#endif

const char *const k_vcfg_upd_files[VCFG_UPD_NFILES] = {
    "vcfg16.prx",
    "vcfg_classic51.prx",
    "vcfg_alt_16.prx"
};

static const uint8_t k_fself_magic[8] = { 0x4f, 0x15, 0x3d, 0x1d, 0x00, 0x01, 0x01, 0x12 };

#define UPD_VER_FILE "vcfg_plugins.ver"

// ---- small portable helpers ----
static uint64_t upd_now_ms(void)
{
#ifdef _WIN32
    return (uint64_t)GetTickCount64();
#else
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) == 0)
        return (uint64_t)ts.tv_sec * 1000ull + (uint64_t)(ts.tv_nsec / 1000000ull);
    struct timeval tv;
    if (gettimeofday(&tv, NULL) == 0)
        return (uint64_t)tv.tv_sec * 1000ull + (uint64_t)(tv.tv_usec / 1000ull);
    return (uint64_t)time(NULL) * 1000ull;
#endif
}

static int upd_fs_hook(const VcfgUpdateOps *ops, const char *op, const char *a, const char *b)
{
    if (!ops || !ops->on_fs_op) return 0;
    int r = ops->on_fs_op(ops->ctx, op, a, b);
    if (r == 1) return VCFG_UPD_ERR_FAULT_ABORT;
    if (r == 2) return VCFG_UPD_ERR_FS;
    if (r == 3) return VCFG_UPD_ERR_DISK_FULL;
    return r ? VCFG_UPD_ERR_FAULT_ABORT : 0;
}

static int upd_write_limit(const VcfgUpdateOps *ops, const char *path, size_t nbytes)
{
    if (ops && ops->on_write_limit) return ops->on_write_limit(ops->ctx, path, nbytes);
    return 0;
}

static void upd_progress(const VcfgUpdateOps *ops, int stage, size_t done, size_t total)
{
    if (ops && ops->on_progress) ops->on_progress(ops->progress_ud, stage, done, total);
}

static int upd_path_join2(char *dst, size_t cap, const char *dir, const char *name)
{
    if (!dst || cap == 0 || !dir || !name) return -1;
    int n = snprintf(dst, cap, "%s/%s", dir, name);
    return (n > 0 && (size_t)n < cap) ? 0 : -1;
}

static int upd_path_join3(char *dst, size_t cap, const char *dir, const char *name, const char *suffix)
{
    if (!dst || cap == 0 || !dir || !name || !suffix) return -1;
    int n = snprintf(dst, cap, "%s/%s%s", dir, name, suffix);
    return (n > 0 && (size_t)n < cap) ? 0 : -1;
}

static int upd_buf_append(char *buf, size_t cap, size_t *pos, const char *fmt, ...)
{
    if (!buf || !pos || *pos >= cap) return -1;
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf + *pos, cap - *pos, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= cap - *pos) return -1;
    *pos += (size_t)n;
    return 0;
}

static int upd_file_exists(const char *path)
{
    struct stat sb;
    return stat(path, &sb) == 0;
}

static int upd_unlink(const VcfgUpdateOps *ops, const char *path)
{
    int h = upd_fs_hook(ops, "before_unlink", path, NULL);
    if (h != 0) return h;
    int rc = remove(path);
    int existed_err = (rc != 0 && errno != ENOENT);
    if (existed_err) return VCFG_UPD_ERR_FS;
    h = upd_fs_hook(ops, "after_unlink", path, NULL);
    return h;
}

static int upd_rename_replace(const VcfgUpdateOps *ops, const char *src, const char *dst)
{
    int h = upd_fs_hook(ops, "before_rename", src, dst);
    if (h != 0) return h;
#ifdef _WIN32
    if (!MoveFileExA(src, dst, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
        return VCFG_UPD_ERR_FS;
#else
    if (rename(src, dst) != 0)
        return VCFG_UPD_ERR_FS;
#endif
    h = upd_fs_hook(ops, "after_rename", src, dst);
    return h;
}

static int upd_flush_file(FILE *f)
{
    if (fflush(f) != 0) return -1;
#ifdef _WIN32
    if (_commit(_fileno(f)) != 0) return -1;
#else
    if (fsync(fileno(f)) != 0 && errno != EINVAL) return -1;
#endif
    return 0;
}

static unsigned char *upd_read_all(const char *path, size_t max_bytes, size_t *out_len)
{
    if (out_len) *out_len = 0;
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return NULL; }
    long sz = ftell(f);
    if (sz < 0 || (size_t)sz > max_bytes) { fclose(f); return NULL; }
    rewind(f);
    unsigned char *buf = (unsigned char *)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return NULL; }
    size_t got = sz > 0 ? fread(buf, 1, (size_t)sz, f) : 0;
    fclose(f);
    if (got != (size_t)sz) { free(buf); return NULL; }
    buf[sz] = 0;
    if (out_len) *out_len = (size_t)sz;
    return buf;
}

static int upd_write_atomic(const VcfgUpdateOps *ops, const char *path, const void *data, size_t len)
{
    if (upd_write_limit(ops, path, len)) return VCFG_UPD_ERR_DISK_FULL;
    char tmp[320];
    int tn = snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    if (tn <= 0 || (size_t)tn >= sizeof(tmp)) return VCFG_UPD_ERR_FS;
    int h = upd_fs_hook(ops, "before_write_tmp", tmp, path);
    if (h != 0) return h;
    FILE *f = fopen(tmp, "wb");
    if (!f) {
        int e = errno;
        return (e == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
    }
    size_t w = len > 0 ? fwrite(data, 1, len, f) : 0;
    int fl = (w == len) ? upd_flush_file(f) : -1;
    int cl = fclose(f);
    if (w != len || fl != 0 || cl != 0) {
        int e = errno;
        remove(tmp);
        return (e == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
    }
    size_t rn = 0;
    unsigned char *rb = upd_read_all(tmp, len, &rn);
    int same = (rb != NULL && rn == len && (len == 0 || memcmp(rb, data, len) == 0));
    free(rb);
    if (!same) {
        remove(tmp);
        return VCFG_UPD_ERR_FS;
    }
    h = upd_fs_hook(ops, "after_write_tmp", tmp, path);
    if (h != 0) {
        if (h != VCFG_UPD_ERR_FAULT_ABORT) remove(tmp);
        return h;
    }
    int rrc = upd_rename_replace(ops, tmp, path);
    if (rrc != 0) {
        if (rrc != VCFG_UPD_ERR_FAULT_ABORT) remove(tmp);
        return rrc;
    }
    return 0;
}

static int upd_hash_file(const char *path, int require_fself, uint64_t *out_size, uint8_t out_sha[32])
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    VcfgSha256Ctx ctx;
    vcfg_sha256_init(&ctx);
    uint8_t buf[32768];
    uint64_t total = 0;
    uint8_t head[8];
    size_t head_got = 0;
    for (;;) {
        size_t nr = fread(buf, 1, sizeof(buf), f);
        if (nr > 0) {
            if (head_got < 8) {
                size_t take = 8 - head_got;
                if (take > nr) take = nr;
                memcpy(head + head_got, buf, take);
                head_got += take;
            }
            vcfg_sha256_update(&ctx, buf, nr);
            total += (uint64_t)nr;
            if (total > VCFG_UPD_MAX_BLOB) { fclose(f); return -2; }
        }
        if (nr < sizeof(buf)) {
            if (ferror(f)) { fclose(f); return -1; }
            break;
        }
    }
    fclose(f);
    if (total < VCFG_UPD_MIN_BLOB) return -4;
    if (require_fself) {
        if (head_got < 8 || memcmp(head, k_fself_magic, 8) != 0) return -3;
    }
    vcfg_sha256_final(&ctx, out_sha);
    if (out_size) *out_size = total;
    return 0;
}

static int upd_is_valid_fself(const char *path)
{
    struct stat sb;
    if (stat(path, &sb) != 0) return 0;
    if (sb.st_size < (off_t)VCFG_UPD_MIN_BLOB || (uint64_t)sb.st_size > VCFG_UPD_MAX_BLOB) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    uint8_t head[8];
    size_t nr = fread(head, 1, 8, f);
    fclose(f);
    return nr == 8 && memcmp(head, k_fself_magic, 8) == 0;
}

static int upd_file_matches_spec(const char *path, const VcfgUpdFileSpec *spec, int require_fself)
{
    uint64_t sz = 0;
    uint8_t dg[32];
    if (upd_hash_file(path, require_fself, &sz, dg) != 0) return 0;
    return sz == spec->size && memcmp(dg, spec->sha256, 32) == 0;
}

static int upd_copy_file(const VcfgUpdateOps *ops, const char *src, const char *dst, uint64_t expected_size)
{
    if (expected_size < VCFG_UPD_MIN_BLOB || expected_size > VCFG_UPD_MAX_BLOB)
        return VCFG_UPD_ERR_TOO_LARGE;
    if (upd_write_limit(ops, dst, (size_t)expected_size)) return VCFG_UPD_ERR_DISK_FULL;
    int h = upd_fs_hook(ops, "before_copy", src, dst);
    if (h != 0) return h;
    FILE *in = fopen(src, "rb");
    if (!in) return VCFG_UPD_ERR_FS;
    FILE *out = fopen(dst, "wb");
    if (!out) {
        int e = errno;
        fclose(in);
        return (e == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
    }
    uint8_t buf[32768];
    uint64_t copied = 0;
    int rc = 0;
    for (;;) {
        size_t nr = fread(buf, 1, sizeof(buf), in);
        if (nr > 0) {
            if ((uint64_t)nr > expected_size - copied) {
                rc = VCFG_UPD_ERR_TOO_LARGE;
                break;
            }
            if (fwrite(buf, 1, nr, out) != nr) {
                rc = (errno == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
                break;
            }
            copied += (uint64_t)nr;
        }
        if (nr < sizeof(buf)) {
            if (ferror(in)) rc = VCFG_UPD_ERR_FS;
            break;
        }
    }
    if (rc == 0 && upd_flush_file(out) != 0) rc = (errno == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
    fclose(in);
    if (fclose(out) != 0 && rc == 0) rc = (errno == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
    if (rc != 0 || copied != expected_size) {
        remove(dst);
        return rc != 0 ? rc : VCFG_UPD_ERR_FS;
    }
    return upd_fs_hook(ops, "after_copy", src, dst);
}

static int upd_file_index(const char *name)
{
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (strcmp(name, k_vcfg_upd_files[i]) == 0) return i;
    }
    return -1;
}

static int upd_version_valid(const char *v)
{
    if (!v || !v[0]) return 0;
    size_t n = 0;
    for (; v[n]; n++) {
        char c = v[n];
        if (!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') ||
              (c >= 'a' && c <= 'z') || c == '.' || c == '_' || c == '-'))
            return 0;
    }
    return n >= 1 && n < 32;
}

static void upd_clean_suffix(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops, const char *suffix)
{
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        char fp[256];
        if (upd_path_join3(fp, sizeof(fp), env->plug_dir, k_vcfg_upd_files[i], suffix) == 0 &&
            upd_file_exists(fp)) {
            (void)upd_unlink(ops, fp);
        }
    }
}

// ---- strict JSON parser for manifest.json ----
typedef struct {
    const char *s;
    size_t len;
    size_t pos;
} JsonCur;

static void j_ws(JsonCur *c)
{
    while (c->pos < c->len) {
        char ch = c->s[c->pos];
        if (ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n') c->pos++;
        else break;
    }
}

static int j_expect(JsonCur *c, char ch)
{
    j_ws(c);
    if (c->pos >= c->len || c->s[c->pos] != ch) return -1;
    c->pos++;
    return 0;
}

static int j_put_utf8(char *out, size_t cap, size_t *on, uint32_t cp)
{
    if (cp < 0x20 || (cp >= 0xD800u && cp <= 0xDFFFu)) return -1;
    if (cp < 0x80) {
        if (*on + 1 >= cap) return -1;
        out[(*on)++] = (char)cp;
    } else if (cp < 0x800) {
        if (*on + 2 >= cap) return -1;
        out[(*on)++] = (char)(0xC0u | (cp >> 6));
        out[(*on)++] = (char)(0x80u | (cp & 0x3Fu));
    } else if (cp < 0x10000) {
        if (*on + 3 >= cap) return -1;
        out[(*on)++] = (char)(0xE0u | (cp >> 12));
        out[(*on)++] = (char)(0x80u | ((cp >> 6) & 0x3Fu));
        out[(*on)++] = (char)(0x80u | (cp & 0x3Fu));
    } else {
        return -1;
    }
    return 0;
}

static int j_string(JsonCur *c, char *out, size_t cap)
{
    if (!out || cap == 0) return -1;
    j_ws(c);
    if (c->pos >= c->len || c->s[c->pos] != '"') return -1;
    c->pos++;
    size_t on = 0;
    while (c->pos < c->len) {
        unsigned char ch = (unsigned char)c->s[c->pos++];
        if (ch == '"') {
            out[on] = 0;
            return 0;
        }
        if (ch < 0x20) return -1;
        if (ch == '\\') {
            if (c->pos >= c->len) return -1;
            char e = c->s[c->pos++];
            if (e == '"' || e == '\\' || e == '/') {
                if (on + 1 >= cap) return -1;
                out[on++] = e;
            } else if (e == 'u') {
                if (c->pos + 4 > c->len) return -1;
                uint32_t cp = 0;
                for (int k = 0; k < 4; k++) {
                    int v = vcfg_hex_nibble(c->s[c->pos++]);
                    if (v < 0) return -1;
                    cp = (cp << 4) | (uint32_t)v;
                }
                if (j_put_utf8(out, cap, &on, cp) != 0) return -1;
            } else {
                return -1;
            }
        } else {
            if (on + 1 >= cap) return -1;
            out[on++] = (char)ch;
        }
    }
    return -1;
}

static int j_u64(JsonCur *c, uint64_t *out)
{
    j_ws(c);
    if (c->pos >= c->len) return -1;
    if (c->s[c->pos] < '0' || c->s[c->pos] > '9') return -1;
    uint64_t v = 0;
    size_t start = c->pos;
    if (c->s[c->pos] == '0' && c->pos + 1 < c->len && c->s[c->pos + 1] >= '0' && c->s[c->pos + 1] <= '9')
        return -1;
    while (c->pos < c->len && c->s[c->pos] >= '0' && c->s[c->pos] <= '9') {
        uint64_t d = (uint64_t)(c->s[c->pos++] - '0');
        if (v > (UINT64_MAX - d) / 10ull) return -1;
        v = v * 10ull + d;
    }
    if (c->pos == start) return -1;
    *out = v;
    return 0;
}

#define J_MAX_OBJ_KEYS 32

static int j_record_key(char seen[J_MAX_OBJ_KEYS][64], int *n_seen, const char *key)
{
    for (int i = 0; i < *n_seen; i++) {
        if (strcmp(seen[i], key) == 0) return -1;
    }
    if (*n_seen >= J_MAX_OBJ_KEYS) return -1;
    size_t kl = strlen(key);
    if (kl >= 64) return -1;
    memcpy(seen[*n_seen], key, kl + 1);
    (*n_seen)++;
    return 0;
}

static int j_skip_value(JsonCur *c, int depth);
static int j_skip_value(JsonCur *c, int depth)
{
    if (depth > 8) return -1;
    j_ws(c);
    if (c->pos >= c->len) return -1;
    char ch = c->s[c->pos];
    if (ch == '"') {
        char tmp[256];
        return j_string(c, tmp, sizeof(tmp));
    }
    if (ch == '{') {
        c->pos++;
        j_ws(c);
        if (c->pos < c->len && c->s[c->pos] == '}') { c->pos++; return 0; }
        char seen[J_MAX_OBJ_KEYS][64];
        int n_seen = 0;
        for (;;) {
            char k[64];
            if (j_string(c, k, sizeof(k)) != 0 || j_record_key(seen, &n_seen, k) != 0 ||
                j_expect(c, ':') != 0 || j_skip_value(c, depth + 1) != 0)
                return -1;
            j_ws(c);
            if (c->pos < c->len && c->s[c->pos] == ',') { c->pos++; continue; }
            return j_expect(c, '}');
        }
    }
    if (ch == '[') {
        c->pos++;
        j_ws(c);
        if (c->pos < c->len && c->s[c->pos] == ']') { c->pos++; return 0; }
        for (;;) {
            if (j_skip_value(c, depth + 1) != 0) return -1;
            j_ws(c);
            if (c->pos < c->len && c->s[c->pos] == ',') { c->pos++; continue; }
            return j_expect(c, ']');
        }
    }
    if (ch == '-' || (ch >= '0' && ch <= '9')) {
        if (ch == '-') c->pos++;
        uint64_t dummy = 0;
        return j_u64(c, &dummy);
    }
    if (c->pos + 4 <= c->len && memcmp(c->s + c->pos, "true", 4) == 0) { c->pos += 4; return 0; }
    if (c->pos + 5 <= c->len && memcmp(c->s + c->pos, "false", 5) == 0) { c->pos += 5; return 0; }
    if (c->pos + 4 <= c->len && memcmp(c->s + c->pos, "null", 4) == 0) { c->pos += 4; return 0; }
    return -1;
}

static int j_parse_file_obj(JsonCur *c, VcfgUpdFileSpec *out)
{
    memset(out, 0, sizeof(*out));
    if (j_expect(c, '{') != 0) return -1;
    int got_name = 0, got_size = 0, got_sha = 0;
    char seen[J_MAX_OBJ_KEYS][64];
    int n_seen = 0;
    for (;;) {
        char key[32];
        if (j_string(c, key, sizeof(key)) != 0 || j_record_key(seen, &n_seen, key) != 0 ||
            j_expect(c, ':') != 0)
            return -1;
        if (strcmp(key, "name") == 0) {
            if (got_name || j_string(c, out->name, sizeof(out->name)) != 0) return -1;
            got_name = 1;
        } else if (strcmp(key, "size") == 0) {
            if (got_size || j_u64(c, &out->size) != 0) return -1;
            got_size = 1;
        } else if (strcmp(key, "sha256") == 0) {
            if (got_sha || j_string(c, out->sha256_hex, sizeof(out->sha256_hex)) != 0) return -1;
            if (strlen(out->sha256_hex) != 64 ||
                vcfg_hex_to_bytes(out->sha256_hex, 64, out->sha256, 32) != 0)
                return -1;
            vcfg_sha256_to_hex(out->sha256, out->sha256_hex);
            got_sha = 1;
        } else {
            if (j_skip_value(c, 1) != 0) return -1;
        }
        j_ws(c);
        if (c->pos < c->len && c->s[c->pos] == ',') { c->pos++; continue; }
        if (j_expect(c, '}') != 0) return -1;
        break;
    }
    if (!got_name || !got_size || !got_sha) return -1;
    if (out->size < VCFG_UPD_MIN_BLOB || out->size > VCFG_UPD_MAX_BLOB) return -1;
    return 0;
}

int vcfg_update_parse_manifest(const uint8_t *json, size_t len, VcfgUpdManifest *out)
{
    if (!json || !out || len == 0 || len > VCFG_UPD_MAX_MANIFEST) return VCFG_UPD_ERR_BAD_MANIFEST;
    for (size_t i = 0; i < len; i++) {
        if (json[i] == 0) return VCFG_UPD_ERR_BAD_MANIFEST;
    }
    memset(out, 0, sizeof(*out));
    JsonCur cur = { (const char *)json, len, 0 };
    if (j_expect(&cur, '{') != 0) return VCFG_UPD_ERR_BAD_MANIFEST;

    int got_schema = 0, got_channel = 0, got_ver = 0, got_min_bld = 0, got_files = 0, got_seq = 0;
    int got_cl_en = 0, got_cl_ru = 0;
    int seen_file[VCFG_UPD_NFILES] = { 0, 0, 0 };
    char schema[32] = "";
    char seen[J_MAX_OBJ_KEYS][64];
    int n_seen = 0;

    for (;;) {
        char key[32];
        if (j_string(&cur, key, sizeof(key)) != 0 || j_record_key(seen, &n_seen, key) != 0 ||
            j_expect(&cur, ':') != 0)
            return VCFG_UPD_ERR_BAD_MANIFEST;
        if (strcmp(key, "schema") == 0) {
            if (got_schema || j_string(&cur, schema, sizeof(schema)) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_schema = 1;
        } else if (strcmp(key, "channel") == 0) {
            if (got_channel || j_string(&cur, out->channel, sizeof(out->channel)) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_channel = 1;
        } else if (strcmp(key, "version") == 0) {
            if (got_ver || j_string(&cur, out->version, sizeof(out->version)) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_ver = 1;
        } else if (strcmp(key, "seq") == 0) {
            if (got_seq || j_u64(&cur, &out->seq) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_seq = 1;
        } else if (strcmp(key, "min_launcher_build") == 0) {
            if (got_min_bld || j_u64(&cur, &out->min_launcher_build) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_min_bld = 1;
        } else if (strcmp(key, "changelog_en") == 0 || strcmp(key, "changelog") == 0) {
            if (got_cl_en || j_string(&cur, out->changelog_en, sizeof(out->changelog_en)) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_cl_en = 1;
        } else if (strcmp(key, "changelog_ru") == 0) {
            if (got_cl_ru || j_string(&cur, out->changelog_ru, sizeof(out->changelog_ru)) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_cl_ru = 1;
        } else if (strcmp(key, "files") == 0) {
            if (got_files || j_expect(&cur, '[') != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
            int cnt = 0;
            for (;;) {
                VcfgUpdFileSpec fs;
                if (j_parse_file_obj(&cur, &fs) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
                int idx = upd_file_index(fs.name);
                if (idx < 0 || seen_file[idx]) return VCFG_UPD_ERR_BAD_MANIFEST;
                seen_file[idx] = 1;
                out->files[idx] = fs;
                cnt++;
                j_ws(&cur);
                if (cur.pos < cur.len && cur.s[cur.pos] == ',') { cur.pos++; continue; }
                if (j_expect(&cur, ']') != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
                break;
            }
            if (cnt != VCFG_UPD_NFILES) return VCFG_UPD_ERR_BAD_MANIFEST;
            got_files = 1;
        } else {
            if (j_skip_value(&cur, 1) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
        }
        j_ws(&cur);
        if (cur.pos < cur.len && cur.s[cur.pos] == ',') { cur.pos++; continue; }
        if (j_expect(&cur, '}') != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
        break;
    }
    j_ws(&cur);
    if (cur.pos != cur.len) return VCFG_UPD_ERR_BAD_MANIFEST;
    if (!got_schema || strcmp(schema, "vcfg-update-v1") != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
    if (!got_channel || strcmp(out->channel, "beta") != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
    if (!got_ver || !upd_version_valid(out->version)) return VCFG_UPD_ERR_BAD_MANIFEST;
    if (!got_min_bld || out->min_launcher_build == 0) return VCFG_UPD_ERR_BAD_MANIFEST;
    if (!got_files) return VCFG_UPD_ERR_BAD_MANIFEST;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) if (!seen_file[i]) return VCFG_UPD_ERR_BAD_MANIFEST;
    if (!out->changelog_ru[0]) snprintf(out->changelog_ru, sizeof(out->changelog_ru), "%s", out->changelog_en);
    return VCFG_UPD_OK;
}

uint64_t vcfg_update_download_bytes(const VcfgUpdManifest *m)
{
    if (!m) return 0;
    uint64_t total = 0;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        int dup = 0;
        for (int j = 0; j < i; j++) {
            if (m->files[i].size == m->files[j].size &&
                memcmp(m->files[i].sha256, m->files[j].sha256, 32) == 0) {
                dup = 1;
                break;
            }
        }
        if (!dup) total += m->files[i].size;
    }
    return total;
}

// ---- small version tag file beside plugins (vcfg_plugins.ver / .new / .old) ----
typedef struct {
    char            version[32];
    uint64_t        for_build;
    uint64_t        seq;        // publish seq of this set (0 = not recorded)
    uint64_t        skip_seq;   // manual rollback away from this seq (0 = none)
    int             has_hashes;
    VcfgUpdFileSpec files[VCFG_UPD_NFILES];
} VerMeta;

typedef struct {
    char live[VCFG_UPD_NFILES][256];
    char fnew[VCFG_UPD_NFILES][256];
    char fold[VCFG_UPD_NFILES][256];
    char vp[256], vnp[256], vop[256];
} UpdPaths;

static int upd_build_paths(const char *dir, UpdPaths *p)
{
    if (!dir || !p) return -1;
    if (upd_path_join2(p->vp, sizeof(p->vp), dir, UPD_VER_FILE) != 0 ||
        upd_path_join3(p->vnp, sizeof(p->vnp), dir, UPD_VER_FILE, ".new") != 0 ||
        upd_path_join3(p->vop, sizeof(p->vop), dir, UPD_VER_FILE, ".old") != 0)
        return -1;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (upd_path_join2(p->live[i], sizeof(p->live[i]), dir, k_vcfg_upd_files[i]) != 0 ||
            upd_path_join3(p->fnew[i], sizeof(p->fnew[i]), dir, k_vcfg_upd_files[i], ".new") != 0 ||
            upd_path_join3(p->fold[i], sizeof(p->fold[i]), dir, k_vcfg_upd_files[i], ".old") != 0)
            return -1;
    }
    return 0;
}

static int parse_u64_strict(const char *s, uint64_t *out)
{
    if (!s || !s[0]) return 0;
    uint64_t v = 0;
    for (; *s; s++) {
        if (*s < '0' || *s > '9') return 0;
        uint64_t d = (uint64_t)(*s - '0');
        if (v > (UINT64_MAX - d) / 10ull) return 0;
        v = v * 10ull + d;
    }
    *out = v;
    return 1;
}

static int kv_line_str(const char *txt, const char *key, char *out, size_t cap)
{
    out[0] = 0;
    size_t kl = strlen(key);
    const char *v = NULL;
    for (const char *p = txt; *p; ) {
        if (strncmp(p, key, kl) == 0 && p[kl] == '=') { v = p + kl + 1; break; }
        const char *nl = strchr(p, '\n');
        if (!nl) break;
        p = nl + 1;
    }
    if (!v) return 0;
    size_t i = 0;
    while (v[i] && v[i] != '\r' && v[i] != '\n') {
        if (i + 1 >= cap) return 0;
        out[i] = v[i];
        i++;
    }
    out[i] = 0;
    return i > 0;
}

static int upd_ver_load(const char *path, VerMeta *out)
{
    memset(out, 0, sizeof(*out));
    size_t n = 0;
    unsigned char *raw = upd_read_all(path, 4096, &n);
    if (!raw) return 0;
    if (n == 0 || memchr(raw, 0, n) != NULL) { free(raw); return 0; }
    const char *t = (const char *)raw;
    char fb[32];
    int ok = kv_line_str(t, "version", out->version, sizeof(out->version)) &&
             upd_version_valid(out->version) &&
             kv_line_str(t, "for_build", fb, sizeof(fb)) &&
             parse_u64_strict(fb, &out->for_build);
    if (kv_line_str(t, "seq", fb, sizeof(fb)) && !parse_u64_strict(fb, &out->seq)) out->seq = 0;
    if (kv_line_str(t, "skip_seq", fb, sizeof(fb)) && !parse_u64_strict(fb, &out->skip_seq)) out->skip_seq = 0;
    int all_h = 1;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        char val[128];
        VcfgUpdFileSpec *fs = &out->files[i];
        snprintf(fs->name, sizeof(fs->name), "%s", k_vcfg_upd_files[i]);
        char *col = kv_line_str(t, k_vcfg_upd_files[i], val, sizeof(val)) ? strchr(val, ':') : NULL;
        if (!col || col == val) { all_h = 0; continue; }
        *col = 0;
        uint64_t sz = 0;
        if (!parse_u64_strict(val, &sz) || sz < VCFG_UPD_MIN_BLOB || sz > VCFG_UPD_MAX_BLOB ||
            strlen(col + 1) != 64 || vcfg_hex_to_bytes(col + 1, 64, fs->sha256, 32) != 0) {
            all_h = 0;
            continue;
        }
        fs->size = sz;
        vcfg_sha256_to_hex(fs->sha256, fs->sha256_hex);
    }
    out->has_hashes = all_h;
    free(raw);
    return ok;
}

static int upd_ver_save(const VcfgUpdateOps *ops, const char *path, const char *version,
                        uint64_t for_build, uint64_t seq, uint64_t skip_seq,
                        const VcfgUpdFileSpec specs[VCFG_UPD_NFILES])
{
    char buf[1024];
    size_t pos = 0;
    if (upd_buf_append(buf, sizeof(buf), &pos, "version=%s\nfor_build=%llu\nseq=%llu\n",
                       version, (unsigned long long)for_build, (unsigned long long)seq) != 0)
        return VCFG_UPD_ERR_FS;
    if (skip_seq && upd_buf_append(buf, sizeof(buf), &pos, "skip_seq=%llu\n", (unsigned long long)skip_seq) != 0)
        return VCFG_UPD_ERR_FS;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (upd_buf_append(buf, sizeof(buf), &pos, "%s=%llu:%s\n",
                           k_vcfg_upd_files[i], (unsigned long long)specs[i].size,
                           specs[i].sha256_hex) != 0)
            return VCFG_UPD_ERR_FS;
    }
    return upd_write_atomic(ops, path, buf, pos);
}

// ---- one plugin set = one hash record; files are classified by hash, never by name or header alone ----
typedef struct { int state; uint64_t size; uint8_t sha[32]; } UpdDigest;   // state 0 = not read, 1 = ok, -1 = absent/bad

static int upd_dg_match(UpdDigest *d, const char *path, const VcfgUpdFileSpec *s)
{
    if (d->state == 0) d->state = (upd_hash_file(path, 1, &d->size, d->sha) == 0) ? 1 : -1;
    return d->state == 1 && d->size == s->size && memcmp(d->sha, s->sha256, 32) == 0;
}

static int upd_meta_same_set(const VerMeta *a, const VerMeta *b)
{
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (a->files[i].size != b->files[i].size || memcmp(a->files[i].sha256, b->files[i].sha256, 32) != 0)
            return 0;
    }
    return 1;
}

typedef struct {
    UpdPaths  p;
    UpdDigest dg[3][VCFG_UPD_NFILES];   // [0] live, [1] .new, [2] .old
    VerMeta   rec[3];                   // [0] ver.new (target), [1] ver (current), [2] ver.old (backup)
    int       rec_ok[3];                // record loaded with all 3 hashes
    int       rec_ex[3];                // record file exists (hashless legacy included)
} UpdScan;

enum { LOC_LIVE = 0, LOC_NEW = 1, LOC_OLD = 2 };
enum { REC_NEW = 0, REC_CUR = 1, REC_OLD = 2 };

static const char *upd_loc_path(const UpdScan *s, int loc, int i)
{
    return loc == LOC_LIVE ? s->p.live[i] : (loc == LOC_NEW ? s->p.fnew[i] : s->p.fold[i]);
}

static const char *upd_rec_path(const UpdScan *s, int r)
{
    return r == REC_NEW ? s->p.vnp : (r == REC_CUR ? s->p.vp : s->p.vop);
}

static int upd_scan(const VcfgUpdateEnv *env, UpdScan *s)
{
    memset(s, 0, sizeof(*s));
    if (!env || upd_build_paths(env->plug_dir, &s->p) != 0) return -1;
    for (int r = 0; r < 3; r++) {
        s->rec_ex[r] = upd_file_exists(upd_rec_path(s, r));
        s->rec_ok[r] = upd_ver_load(upd_rec_path(s, r), &s->rec[r]) && s->rec[r].has_hashes;
    }
    return 0;
}

static int upd_loc_is_set(UpdScan *s, int loc, int r)
{
    if (!s->rec_ok[r]) return 0;
    for (int i = 0; i < VCFG_UPD_NFILES; i++)
        if (!upd_dg_match(&s->dg[loc][i], upd_loc_path(s, loc, i), &s->rec[r].files[i])) return 0;
    return 1;
}

// For record r: where each of its 3 files is (live first, then .new, then .old). 1 = all 3 found.
static int upd_find_set(UpdScan *s, int r, int src[VCFG_UPD_NFILES])
{
    if (!s->rec_ok[r]) return 0;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        src[i] = -1;
        for (int loc = 0; loc < 3 && src[i] < 0; loc++)
            if (upd_dg_match(&s->dg[loc][i], upd_loc_path(s, loc, i), &s->rec[r].files[i])) src[i] = loc;
        if (src[i] < 0) return 0;
    }
    return 1;
}

static void upd_clean_tmp(const UpdScan *s, const VcfgUpdateOps *ops)
{
    for (int r = 0; r < 3; r++) {
        char tp[300];
        if (snprintf(tp, sizeof(tp), "%s.tmp", upd_rec_path(s, r)) < (int)sizeof(tp) && upd_file_exists(tp))
            (void)upd_unlink(ops, tp);
    }
}

// The backup (.old + ver.old) stays only while it is a complete set matching ver.old, for this launcher build,
// and different from the live set; anything else is a broken or stale backup and is removed.
static int upd_check_backup(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops)
{
    UpdScan s;
    if (upd_scan(env, &s) != 0) return VCFG_UPD_ERR_FS;
    int keep = s.rec_ok[REC_OLD] &&
               (env->launcher_build == 0 || s.rec[REC_OLD].for_build == env->launcher_build) &&
               !(s.rec_ok[REC_CUR] && upd_meta_same_set(&s.rec[REC_CUR], &s.rec[REC_OLD])) &&
               upd_loc_is_set(&s, LOC_OLD, REC_OLD);
    if (keep) return 0;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (upd_file_exists(s.p.fold[i])) {
            int r = upd_unlink(ops, s.p.fold[i]);
            if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
        }
    }
    if (upd_file_exists(s.p.vop)) {
        int r = upd_unlink(ops, s.p.vop);
        if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
    }
    return 0;
}

// ---- installed / previous version inspection ----
int vcfg_update_get_info(const VcfgUpdateEnv *env, VcfgUpdInfo *out)
{
    if (!out) return 0;
    memset(out, 0, sizeof(*out));
    UpdScan s;
    if (!env || upd_scan(env, &s) != 0) return 0;

    const char *pkg_v = (env->pkg_version && env->pkg_version[0]) ? env->pkg_version : "";
    snprintf(out->installed_ver, sizeof(out->installed_ver), "%s", pkg_v);
    out->installed_seq = env->launcher_build;   // a PKG set is as new as the PKG build

    VerMeta *vm = &s.rec[REC_CUR];
    if (s.rec_ok[REC_CUR] && (env->launcher_build == 0 || vm->for_build == env->launcher_build) &&
        upd_loc_is_set(&s, LOC_LIVE, REC_CUR)) {
        out->is_updated = 1;
        snprintf(out->installed_ver, sizeof(out->installed_ver), "%s", vm->version);
        if (vm->seq) out->installed_seq = vm->seq;
        out->skip_seq = vm->skip_seq;
    }

    VerMeta *vo = &s.rec[REC_OLD];
    if (s.rec_ok[REC_OLD] && (env->launcher_build == 0 || vo->for_build == env->launcher_build) &&
        upd_loc_is_set(&s, LOC_OLD, REC_OLD)) {
        out->can_rollback = 1;
        out->prev_seq = vo->seq;
        snprintf(out->prev_ver, sizeof(out->prev_ver), "%s", vo->version);
    }
    return 1;
}

// the state of one record file for the diagnostics line: absent / no hashes (legacy or unreadable) / its version
static const char *upd_rec_word(const UpdScan *s, int r)
{
    if (!s->rec_ex[r]) return "absent";
    if (!s->rec_ok[r]) return "no-hashes";
    return s->rec[r].version[0] ? s->rec[r].version : "?";
}

// The active-set check (vcfg_update_active_set_ok) and, when out is given, its diagnostics line from the SAME scan:
// every live plugin is hashed at most once per call (upd_dg_match caches each digest), so the line costs no second
// hashing. check_live 0 (a pushed dev set decides the live files): the records are reported, nothing is hashed, 0 is
// returned. The line is always filled (also when the live set is the OTA one): the verdict, then the presence of
// vcfg_plugins.ver / .ver.old / .ver.new. Changes nothing.
int vcfg_update_active_set_diag(const VcfgUpdateEnv *env, int check_live, char *out, size_t cap)
{
    UpdScan s;
    if (out && cap) out[0] = 0;
    if (!env || upd_scan(env, &s) != 0) {
        if (out && cap) snprintf(out, cap, "plugin_state: OTA records not readable (plugin dir paths)");
        return 0;
    }
    const VerMeta *cur = &s.rec[REC_CUR];
    int build_ok = env->launcher_build == 0 || cur->for_build == env->launcher_build;
    int ok = check_live && s.rec_ok[REC_CUR] && build_ok && upd_loc_is_set(&s, LOC_LIVE, REC_CUR);
    if (!out || !cap) return ok;
    const char *ota = cur->version[0] ? cur->version : "?";
    char v[200];
    if (!check_live) {
        snprintf(v, sizeof(v), "live set not checked against the OTA records (pushed dev set)");
    } else if (!s.rec_ex[REC_CUR]) {
        snprintf(v, sizeof(v), "no OTA record (vcfg_plugins.ver absent): live set is not an OTA set");
    } else if (!s.rec_ok[REC_CUR]) {
        snprintf(v, sizeof(v), "OTA record %s unreadable or without hashes: live set unverified", ota);
    } else if (!build_ok) {
        snprintf(v, sizeof(v), "OTA set %s is for build %llu, this package is build %llu: package installed over it, "
                 "OTA set not used", ota, (unsigned long long)cur->for_build, (unsigned long long)env->launcher_build);
    } else if (ok && cur->skip_seq) {
        snprintf(v, sizeof(v), "live set is OTA set %s after a manual rollback (left seq %llu)", ota,
                 (unsigned long long)cur->skip_seq);
    } else if (ok) {
        snprintf(v, sizeof(v), "live set is OTA set %s", ota);
    } else {
        const char *bad = "?";
        for (int i = 0; i < VCFG_UPD_NFILES; i++)
            if (!upd_dg_match(&s.dg[LOC_LIVE][i], s.p.live[i], &cur->files[i])) {   // cached digests: no new hashing
                const char *sl = strrchr(s.p.live[i], '/');
                bad = sl ? sl + 1 : s.p.live[i];
                break;
            }
        const char *src = "matches no OTA record (the package's files or other files over the OTA set)";
        if (s.rec_ok[REC_OLD] && upd_loc_is_set(&s, LOC_LIVE, REC_OLD))
            src = "matches vcfg_plugins.ver.old (older set put back)";
        else if (s.rec_ok[REC_NEW] && upd_loc_is_set(&s, LOC_LIVE, REC_NEW))
            src = "matches vcfg_plugins.ver.new (interrupted switch)";
        snprintf(v, sizeof(v), "live plugins differ from OTA set %s: first mismatch %s, live set %s", ota, bad, src);
    }
    snprintf(out, cap, "plugin_state: OTA %s; vcfg_plugins.ver=%s ver.old=%s ver.new=%s", v,
             upd_rec_word(&s, REC_CUR), upd_rec_word(&s, REC_OLD), upd_rec_word(&s, REC_NEW));
    return ok;
}

int vcfg_update_active_set_ok(const VcfgUpdateEnv *env)
{
    return vcfg_update_active_set_diag(env, 1, NULL, 0);
}

// ---- interrupted-switch recovery: the three plugins switch as one set ----
// All 3 live files present: they are left as they are; only the records are put in order (target reached ->
// ver.new becomes ver; an aborted switch -> ver.new and .new go). A live file missing: the first COMPLETE set of
// target, current, backup (each by its own hashes, files taken from live / .new / .old) is put live. Every step
// is a rename or an unlink, so a power cut inside the recovery leaves a state the next recovery handles again.
static int upd_recover_full_live(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops, int *matched)
{
    UpdScan s;
    *matched = -1;
    if (upd_scan(env, &s) != 0) return VCFG_UPD_ERR_FS;
    int r;
    if (upd_loc_is_set(&s, LOC_LIVE, REC_NEW)) {
        *matched = REC_NEW;
        if (upd_file_exists(s.p.vp)) {
            // the record of the set that left live becomes the backup record only if .old holds that set
            if (s.rec_ok[REC_CUR] && !upd_meta_same_set(&s.rec[REC_CUR], &s.rec[REC_NEW]) &&
                upd_loc_is_set(&s, LOC_OLD, REC_CUR))
                r = upd_rename_replace(ops, s.p.vp, s.p.vop);
            else
                r = upd_unlink(ops, s.p.vp);
            if (r != 0) return r;
        }
        if ((r = upd_rename_replace(ops, s.p.vnp, s.p.vp)) != 0) return r;
    } else if (upd_loc_is_set(&s, LOC_LIVE, REC_CUR)) {
        *matched = REC_CUR;
        if (s.rec_ex[REC_NEW] && (r = upd_unlink(ops, s.p.vnp)) != 0) return r;
    } else if (upd_loc_is_set(&s, LOC_LIVE, REC_OLD)) {
        *matched = REC_OLD;
        if ((r = upd_rename_replace(ops, s.p.vop, s.p.vp)) != 0) return r;
        if (s.rec_ex[REC_NEW] && (r = upd_unlink(ops, s.p.vnp)) != 0) return r;
    } else {
        // live is a set no record knows (PKG copy, dev push): leave it; drop an unfinished target
        if (s.rec_ex[REC_NEW] && (r = upd_unlink(ops, s.p.vnp)) != 0) return r;
    }
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (upd_file_exists(s.p.fnew[i]) && (r = upd_unlink(ops, s.p.fnew[i])) == VCFG_UPD_ERR_FAULT_ABORT) return r;
    }
    upd_clean_tmp(&s, ops);
    if (*matched >= 0) return upd_check_backup(env, ops);
    return 0;
}

int vcfg_update_recover(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                        char *msg_out, size_t msg_cap)
{
    if (msg_out && msg_cap) msg_out[0] = 0;
    UpdScan s;
    if (!env || upd_scan(env, &s) != 0) return VCFG_UPD_REC_NONE;

    int n_live = 0;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) n_live += upd_file_exists(s.p.live[i]);

    // All 3 live files of known sets but not one set (cannot come from our own steps; defensive): place too.
    int mixed_known = 0;
    if (n_live == VCFG_UPD_NFILES && !upd_loc_is_set(&s, LOC_LIVE, REC_NEW) &&
        !upd_loc_is_set(&s, LOC_LIVE, REC_CUR) && !upd_loc_is_set(&s, LOC_LIVE, REC_OLD)) {
        mixed_known = 1;
        for (int i = 0; i < VCFG_UPD_NFILES && mixed_known; i++) {
            int known = 0;
            for (int r = 0; r < 3 && !known; r++)
                known = s.rec_ok[r] && upd_dg_match(&s.dg[LOC_LIVE][i], s.p.live[i], &s.rec[r].files[i]);
            mixed_known = known;
        }
    }

    int placed = -1;
    char placed_ver[32] = "";
    if (n_live < VCFG_UPD_NFILES || mixed_known) {
        int src[VCFG_UPD_NFILES];
        for (int r = REC_NEW; r <= REC_OLD && placed < 0; r++) {
            if (!upd_find_set(&s, r, src)) continue;
            int rc;
            // pass 1: every live file that is not of set r leaves first, so live stays incomplete (a hole) until
            // pass 2 has put the whole set r in; a current-set file displaced by a finishing switch is kept as
            // the backup copy, anything else displaced is dropped
            for (int i = 0; i < VCFG_UPD_NFILES; i++) {
                if (src[i] == LOC_LIVE || !upd_file_exists(s.p.live[i])) continue;
                if (src[i] == LOC_NEW && r != REC_CUR && s.rec_ok[REC_CUR] &&
                    upd_dg_match(&s.dg[LOC_LIVE][i], s.p.live[i], &s.rec[REC_CUR].files[i]))
                    rc = upd_rename_replace(ops, s.p.live[i], s.p.fold[i]);
                else
                    rc = upd_unlink(ops, s.p.live[i]);
                if (rc != 0) return rc;
            }
            // pass 2: set r goes live
            for (int i = 0; i < VCFG_UPD_NFILES; i++) {
                if (src[i] == LOC_LIVE) continue;
                if ((rc = upd_rename_replace(ops, upd_loc_path(&s, src[i], i), s.p.live[i])) != 0) return rc;
            }
            placed = r;
            snprintf(placed_ver, sizeof(placed_ver), "%s", s.rec[r].version);
        }
        if (placed < 0) {
            // legacy backup without hashes (written before hash records): only the whole .old set, never mixed
            int legacy = !s.rec_ok[REC_OLD];
            for (int i = 0; i < VCFG_UPD_NFILES && legacy; i++) legacy = upd_is_valid_fself(s.p.fold[i]);
            if (legacy) {
                int rc;
                for (int i = 0; i < VCFG_UPD_NFILES; i++)
                    if ((rc = upd_rename_replace(ops, s.p.fold[i], s.p.live[i])) != 0) return rc;
                if (s.rec_ex[REC_OLD]) { if ((rc = upd_rename_replace(ops, s.p.vop, s.p.vp)) != 0) return rc; }
                else if (s.rec_ex[REC_CUR] && (rc = upd_unlink(ops, s.p.vp)) != 0) return rc;
                placed = REC_OLD;
            }
        }
        if (placed < 0) {
            upd_clean_suffix(env, ops, ".new");
            upd_clean_suffix(env, ops, ".old");
            if (upd_file_exists(s.p.vnp)) (void)upd_unlink(ops, s.p.vnp);
            if (upd_file_exists(s.p.vop)) (void)upd_unlink(ops, s.p.vop);
            if (upd_file_exists(s.p.vp))  (void)upd_unlink(ops, s.p.vp);
            upd_clean_tmp(&s, ops);
            if (msg_out && msg_cap) snprintf(msg_out, msg_cap, "INTERRUPTED UPDATE: REINSTALLING PKG PLUGINS");
            return VCFG_UPD_REC_NEED_PKG;
        }
    }

    int matched = -1;
    int rc = upd_recover_full_live(env, ops, &matched);
    if (rc != 0) return rc;
    if (placed == REC_NEW || (placed < 0 && matched == REC_NEW)) {
        UpdScan t;
        const char *v = placed_ver;
        if (!v[0] && upd_scan(env, &t) == 0 && t.rec_ok[REC_CUR]) v = t.rec[REC_CUR].version;
        if (msg_out && msg_cap) snprintf(msg_out, msg_cap, "COMPLETED INTERRUPTED SWITCH TO %s", v);
        return VCFG_UPD_REC_COMPLETED_NEW;
    }
    if (placed >= 0) {
        if (msg_out && msg_cap) snprintf(msg_out, msg_cap, "RESTORED PREVIOUS PLUGINS AFTER INTERRUPTED SWITCH");
        return VCFG_UPD_REC_RESTORED_OLD;
    }
    if (matched == REC_OLD) {
        if (msg_out && msg_cap) snprintf(msg_out, msg_cap, "COMPLETED RESTORE OF PREVIOUS PLUGINS");
        return VCFG_UPD_REC_RESTORED_OLD;
    }
    return VCFG_UPD_REC_NONE;
}

// ---- built-in privacy-strict HTTP/1.1 GET ----
static int ascii_starts_ci(const char *s, const char *pfx)
{
    while (*pfx) {
        if (tolower((unsigned char)*s) != tolower((unsigned char)*pfx)) return 0;
        s++; pfx++;
    }
    return 1;
}

#ifdef _WIN32
typedef SOCKET UpdSock;
#define UPD_SOCK_INVALID INVALID_SOCKET
static int upd_wsa_ready = 0;
static void upd_net_init(void)
{
    if (!upd_wsa_ready) {
        WSADATA wsa;
        if (WSAStartup(MAKEWORD(2, 2), &wsa) == 0) upd_wsa_ready = 1;
    }
}
static void upd_sock_close(UpdSock s) { closesocket(s); }
static int upd_sock_wouldblock(void)
{
    int e = WSAGetLastError();
    return e == WSAEWOULDBLOCK || e == WSAEINPROGRESS || e == WSAEINTR;
}
static int upd_sock_select(UpdSock s, fd_set *rfds, fd_set *wfds, fd_set *efds, struct timeval *tv)
{
    (void)s;
    return select(0, rfds, wfds, efds, tv);
}
#else
typedef int UpdSock;
#define UPD_SOCK_INVALID (-1)
static void upd_net_init(void) {}
static void upd_sock_close(UpdSock s) { close(s); }
static int upd_sock_wouldblock(void)
{
    return errno == EAGAIN || errno == EINPROGRESS || errno == EINTR
#ifdef EWOULDBLOCK
        || errno == EWOULDBLOCK
#endif
        ;
}
static int upd_sock_select(UpdSock s, fd_set *rfds, fd_set *wfds, fd_set *efds, struct timeval *tv)
{
    return select(s + 1, rfds, wfds, efds, tv);
}
#endif

static int upd_sock_wait(UpdSock s, int want_write, uint64_t ms)
{
    fd_set fds;
    FD_ZERO(&fds);
    FD_SET(s, &fds);
    struct timeval tv = { (long)(ms / 1000ull), (long)((ms % 1000ull) * 1000ull) };
    return upd_sock_select(s, want_write ? NULL : &fds, want_write ? &fds : NULL, NULL, &tv);
}

static int upd_http_token_safe(const char *s)
{
    if (!s || !s[0]) return 0;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        if (*p <= 0x20 || *p >= 0x7F) return 0;
    }
    return 1;
}

void vcfg_update_http_parser_init(VcfgHttpParser *p, size_t max_bytes,
                                  VcfgUpdHttpWriteCb write_cb, void *write_ud)
{
    memset(p, 0, sizeof(*p));
    p->max_bytes = max_bytes;
    p->write_cb = write_cb;
    p->write_ud = write_ud;
}

int vcfg_update_http_parser_feed(VcfgHttpParser *p, const uint8_t *data, size_t len)
{
    if (!p || (!data && len > 0) || !p->write_cb) return VCFG_UPD_ERR_NET;
    size_t off = 0;
    if (!p->got_hdr) {
        size_t body_off = 0;
        while (off < len && !p->got_hdr) {
            if (data[off] == 0) return VCFG_UPD_ERR_HTTP;
            if (p->hlen >= sizeof(p->hbuf) - 1) return VCFG_UPD_ERR_HTTP;
            p->hbuf[p->hlen++] = (char)data[off++];
            if (p->hlen >= 4 && p->hbuf[p->hlen - 4] == '\r' && p->hbuf[p->hlen - 3] == '\n' &&
                p->hbuf[p->hlen - 2] == '\r' && p->hbuf[p->hlen - 1] == '\n') {
                p->got_hdr = 1;
                body_off = off;
                p->hbuf[p->hlen] = 0;
            }
        }
        if (!p->got_hdr) return VCFG_UPD_OK;

        if (!(strncmp(p->hbuf, "HTTP/1.1 200", 12) == 0 || strncmp(p->hbuf, "HTTP/1.0 200", 12) == 0) ||
            (p->hbuf[12] != ' ' && p->hbuf[12] != '\r')) {
            return VCFG_UPD_ERR_HTTP;
        }
        const char *q = strstr(p->hbuf, "\r\n");
        while (q) {
            q += 2;
            if (q[0] == '\r' && q[1] == '\n') break;
            const char *e = strstr(q, "\r\n");
            if (!e) return VCFG_UPD_ERR_HTTP;
            if (ascii_starts_ci(q, "Transfer-Encoding:")) return VCFG_UPD_ERR_HTTP;
            if (ascii_starts_ci(q, "Content-Encoding:")) {
                const char *v = q + 17;
                while (v < e && (*v == ' ' || *v == '\t')) v++;
                const char *ve = e;
                while (ve > v && (ve[-1] == ' ' || ve[-1] == '\t')) ve--;
                if (!((size_t)(ve - v) == 8 && ascii_starts_ci(v, "identity")))
                    return VCFG_UPD_ERR_HTTP;
            }
            if (ascii_starts_ci(q, "Content-Length:")) {
                if (p->has_cl) return VCFG_UPD_ERR_HTTP;
                const char *v = q + 15;
                while (v < e && (*v == ' ' || *v == '\t')) v++;
                if (v >= e || *v < '0' || *v > '9') return VCFG_UPD_ERR_HTTP;
                uint64_t cl = 0;
                while (v < e && *v >= '0' && *v <= '9') {
                    uint64_t d = (uint64_t)(*v++ - '0');
                    if (cl > (UINT64_MAX - d) / 10ull) return VCFG_UPD_ERR_TOO_LARGE;
                    cl = cl * 10ull + d;
                }
                while (v < e && (*v == ' ' || *v == '\t')) v++;
                if (v != e) return VCFG_UPD_ERR_HTTP;
                if (cl > (uint64_t)p->max_bytes) return VCFG_UPD_ERR_TOO_LARGE;
                p->has_cl = 1;
                p->content_length = cl;
            }
            q = e;
        }
        off = body_off;
    }
    if (p->got_hdr && off < len) {
        size_t chunk = len - off;
        if (chunk > p->max_bytes - p->body_got) return VCFG_UPD_ERR_TOO_LARGE;
        if (p->has_cl && (uint64_t)chunk > p->content_length - (uint64_t)p->body_got)
            return VCFG_UPD_ERR_TOO_LARGE;
        int wrc = p->write_cb(p->write_ud, data + off, chunk);
        if (wrc != 0) return wrc;
        p->body_got += chunk;
    }
    return VCFG_UPD_OK;
}

int vcfg_update_http_parser_finish(const VcfgHttpParser *p)
{
    if (!p || !p->got_hdr) return VCFG_UPD_ERR_NET;
    if (p->has_cl && (uint64_t)p->body_got != p->content_length) return VCFG_UPD_ERR_TRUNCATED;
    return VCFG_UPD_OK;
}

// Last network failure of the built-in HTTP client: source line and errno, for the launcher log.
int g_vcfg_upd_net_line = 0;
int g_vcfg_upd_net_errno = 0;
static int upd_netfail(int line)
{
    g_vcfg_upd_net_line = line;
    g_vcfg_upd_net_errno = errno;
    return VCFG_UPD_ERR_NET;
}

int vcfg_update_http_get_builtin(void *ctx, const char *host, int port, const char *path,
                                 size_t max_bytes, int timeout_ms,
                                 VcfgUpdHttpWriteCb write_cb, void *write_ud,
                                 size_t *out_bytes)
{
    (void)ctx;
    if (out_bytes) *out_bytes = 0;
    if (!upd_http_token_safe(host) || !upd_http_token_safe(path) || path[0] != '/' || !write_cb)
        return upd_netfail(__LINE__);
    if (port <= 0 || port > 65535) port = 80;
    upd_net_init();

    uint64_t eff_to_ms = (timeout_ms > 0) ? (uint64_t)timeout_ms : (uint64_t)VCFG_UPD_CHECK_TIMEOUT_MS;
    uint64_t deadline = upd_now_ms() + eff_to_ms;

    UpdSock s = socket(AF_INET, SOCK_STREAM, 0);
    if (s == UPD_SOCK_INVALID) return upd_netfail(__LINE__);
#ifdef _WIN32
    u_long nb = 1;
    if (ioctlsocket(s, FIONBIO, &nb) != 0) { upd_sock_close(s); return upd_netfail(__LINE__); }
#else
    if (s >= FD_SETSIZE) { upd_sock_close(s); return upd_netfail(__LINE__); }
#  ifdef SO_NOSIGPIPE
    { int one = 1; setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one)); }
#  endif
    {
        int fl = fcntl(s, F_GETFL, 0);
        if (fl >= 0) (void)fcntl(s, F_SETFL, fl | O_NONBLOCK);
    }
#endif

    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
#if defined(__PS4__) || defined(__FreeBSD__) || defined(__APPLE__)
    sa.sin_len = sizeof(sa);
#endif
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    if (inet_pton(AF_INET, host, &sa.sin_addr) != 1) { upd_sock_close(s); return upd_netfail(__LINE__); }

    if (connect(s, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        if (!upd_sock_wouldblock()) { upd_sock_close(s); return upd_netfail(__LINE__); }
        uint64_t now = upd_now_ms();
        uint64_t conn_ms = (deadline > now) ? (deadline - now) : 0;
        if (conn_ms > 2500ull) conn_ms = 2500ull;
        if (conn_ms == 0) { upd_sock_close(s); return upd_netfail(__LINE__); }
        fd_set wfds, efds;
        FD_ZERO(&wfds); FD_ZERO(&efds);
        FD_SET(s, &wfds);
        struct timeval tv = { (long)(conn_ms / 1000ull), (long)((conn_ms % 1000ull) * 1000ull) };
        int sr = upd_sock_select(s, NULL, &wfds, NULL, &tv);
        int so_err = 0;
        socklen_t slen = sizeof(so_err);
        if (sr <= 0 ||
            getsockopt(s, SOL_SOCKET, SO_ERROR, (char *)&so_err, &slen) != 0 || so_err != 0) {
            upd_sock_close(s);
            return upd_netfail(__LINE__);
        }
    }

    // Privacy invariant: ONLY GET path, Host, Connection: close. No User-Agent, no IDs, no versions.
    char req[512];
    int rlen = (port == 80)
        ? snprintf(req, sizeof(req), "GET %s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n", path, host)
        : snprintf(req, sizeof(req), "GET %s HTTP/1.1\r\nHost: %s:%d\r\nConnection: close\r\n\r\n", path, host, port);
    if (rlen <= 0 || (size_t)rlen >= sizeof(req)) { upd_sock_close(s); return upd_netfail(__LINE__); }

    size_t sent = 0;
    while (sent < (size_t)rlen) {
        if (upd_now_ms() >= deadline) { upd_sock_close(s); return upd_netfail(__LINE__); }
        int sflags = 0;
#ifdef MSG_NOSIGNAL
        sflags |= MSG_NOSIGNAL;
#endif
        int nw = (int)send(s, req + sent, (int)((size_t)rlen - sent), sflags);
        if (nw > 0) { sent += (size_t)nw; continue; }
        if (nw == 0 || !upd_sock_wouldblock() || upd_now_ms() >= deadline) { upd_sock_close(s); return upd_netfail(__LINE__); }
        uint64_t now = upd_now_ms(), rem = (deadline > now) ? (deadline - now) : 0;
        (void)upd_sock_wait(s, 1, rem > 250ull ? 250ull : rem);
    }

    VcfgHttpParser parser;
    vcfg_update_http_parser_init(&parser, max_bytes, write_cb, write_ud);
    int rc = VCFG_UPD_OK;
    uint8_t rbuf[16384];

    for (;;) {
        if (upd_now_ms() >= deadline) { rc = parser.got_hdr ? VCFG_UPD_ERR_TRUNCATED : VCFG_UPD_ERR_NET; break; }
        int nr = (int)recv(s, (char *)rbuf, (int)sizeof(rbuf), 0);
        if (nr > 0) {
            rc = vcfg_update_http_parser_feed(&parser, rbuf, (size_t)nr);
            if (rc != VCFG_UPD_OK) break;
            // Finish as soon as declared Content-Length has arrived (never hang waiting for EOF).
            if (parser.got_hdr && parser.has_cl && (uint64_t)parser.body_got == parser.content_length) break;
            continue;
        }
        if (nr == 0) break;
        if (!upd_sock_wouldblock() || upd_now_ms() >= deadline) {
            rc = parser.got_hdr ? VCFG_UPD_ERR_TRUNCATED : VCFG_UPD_ERR_NET;
            break;
        }
        uint64_t now = upd_now_ms(), rem = (deadline > now) ? (deadline - now) : 0;
        if (rem == 0) { rc = parser.got_hdr ? VCFG_UPD_ERR_TRUNCATED : VCFG_UPD_ERR_NET; break; }
        (void)upd_sock_wait(s, 0, rem > 250ull ? 250ull : rem);
    }

    upd_sock_close(s);
    if (rc != VCFG_UPD_OK) return rc;
    rc = vcfg_update_http_parser_finish(&parser);
    if (rc != VCFG_UPD_OK) return rc;
    if (out_bytes) *out_bytes = parser.body_got;
    return VCFG_UPD_OK;
}

typedef struct {
    uint8_t *buf;
    size_t   cap;
    size_t   len;
} MemSink;

static int mem_sink_cb(void *ud, const uint8_t *data, size_t len)
{
    MemSink *m = (MemSink *)ud;
    if (len > m->cap - m->len) return VCFG_UPD_ERR_TOO_LARGE;
    memcpy(m->buf + m->len, data, len);
    m->len += len;
    return 0;
}

static int upd_http_get(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                        const char *rel_path, size_t max_bytes, int timeout_ms,
                        VcfgUpdHttpWriteCb write_cb, void *write_ud, size_t *out_bytes)
{
    char full[320];
    int fn = snprintf(full, sizeof(full), "%s%s", env->base_path ? env->base_path : "/vcfg/beta", rel_path);
    if (fn <= 0 || (size_t)fn >= sizeof(full)) return VCFG_UPD_ERR_NET;
    if (ops && ops->http_get) {
        return ops->http_get(ops->ctx, env->host, env->port, full, max_bytes, timeout_ms,
                             write_cb, write_ud, out_bytes);
    }
    return vcfg_update_http_get_builtin(NULL, env->host, env->port, full, max_bytes, timeout_ms,
                                        write_cb, write_ud, out_bytes);
}

// ---- remote manifest check (5 s total time budget; no writes to plugins) ----
int vcfg_update_check_remote(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                             int dev_active, VcfgUpdManifest *out_manifest,
                             int *out_key_slot)
{
    if (out_key_slot) *out_key_slot = -1;
    if (!env || !env->host || !env->host[0] || !out_manifest) return VCFG_UPD_ERR_NET;
    if (dev_active) return VCFG_UPD_DEV_ACTIVE;

    // Fail closed BEFORE making any network request if verifier or compiled-in keys are absent.
    if (!(ops && ops->verify_sig)) {
        if (!vcfg_ed25519_is_available()) return VCFG_UPD_ERR_NO_CRYPTO;
    }
    if (vcfg_ed25519_key_is_zero(env->pk_primary) && vcfg_ed25519_key_is_zero(env->pk_next))
        return VCFG_UPD_ERR_UNCONFIGURED_KEY;

    uint64_t budget_ms = (ops && ops->http_timeout_override_ms > 0)
        ? (uint64_t)ops->http_timeout_override_ms : (uint64_t)VCFG_UPD_CHECK_TIMEOUT_MS;
    uint64_t deadline = upd_now_ms() + budget_ms;

    upd_progress(ops, 0, 0, 2);

    uint8_t *mbuf = (uint8_t *)malloc(VCFG_UPD_MAX_MANIFEST);
    if (!mbuf) return VCFG_UPD_ERR_FS;
    MemSink ms = { mbuf, VCFG_UPD_MAX_MANIFEST, 0 };
    size_t mlen = 0;
    int rc = upd_http_get(env, ops, "/manifest.json", VCFG_UPD_MAX_MANIFEST, (int)budget_ms,
                          mem_sink_cb, &ms, &mlen);
    if (rc != VCFG_UPD_OK) { free(mbuf); return rc; }

    upd_progress(ops, 0, 1, 2);

    uint64_t now = upd_now_ms();
    if (now >= deadline) { free(mbuf); return VCFG_UPD_ERR_NET; }
    int rem_ms = (int)(deadline - now);

    uint8_t sig[VCFG_UPD_SIG_LEN];
    MemSink ss = { sig, sizeof(sig), 0 };
    size_t slen = 0;
    rc = upd_http_get(env, ops, "/manifest.sig", sizeof(sig), rem_ms, mem_sink_cb, &ss, &slen);
    if (rc != VCFG_UPD_OK) { free(mbuf); return rc; }
    if (slen != VCFG_UPD_SIG_LEN) { free(mbuf); return VCFG_UPD_ERR_BAD_SIG; }

    upd_progress(ops, 0, 2, 2);

    // Verify signature over exact raw downloaded bytes BEFORE parsing or trusting ANY field.
    int slot = -1;
    int vrc;
    if (ops && ops->verify_sig) {
        vrc = ops->verify_sig(ops->ctx, sig, env->pk_primary, env->pk_next, mbuf, mlen, &slot);
    } else {
        vrc = vcfg_ed25519_verify_any_slot(sig, env->pk_primary, env->pk_next, mbuf, mlen, &slot);
    }
    if (vrc == VCFG_SIG_NO_CRYPTO) { free(mbuf); return VCFG_UPD_ERR_NO_CRYPTO; }
    if (vrc == VCFG_SIG_UNCONFIGURED_KEY) { free(mbuf); return VCFG_UPD_ERR_UNCONFIGURED_KEY; }
    if (vrc != VCFG_SIG_OK) { free(mbuf); return VCFG_UPD_ERR_BAD_SIG; }
    if (out_key_slot) *out_key_slot = slot;

    // Parse the EXACT same raw buffer mbuf[0..mlen-1] that just passed Ed25519 verification.
    rc = vcfg_update_parse_manifest(mbuf, mlen, out_manifest);
    free(mbuf);
    if (rc != VCFG_UPD_OK) return rc;

    // Updates only move forward, so a signed manifest without seq is refused (the parser leaves seq 0).
    if (out_manifest->seq == 0) return VCFG_UPD_ERR_BAD_MANIFEST;
    if (out_manifest->min_launcher_build > env->launcher_build) return VCFG_UPD_NEEDS_NEW_PKG;

    // Forward only: a manifest not newer than the installed set (stale file on the server, an older build, a
    // replay, a newer PKG installed by hand) is not offered. After a manual rollback the build the user left is
    // still offered, but not pushed at startup; a newer seq (a fix, or a withdrawal) is pushed again.
    VcfgUpdInfo info;
    vcfg_update_get_info(env, &info);
    if (info.installed_ver[0] && strcmp(out_manifest->version, info.installed_ver) == 0)
        return VCFG_UPD_NO_UPDATE;
    if (out_manifest->seq <= info.installed_seq) return VCFG_UPD_NO_UPDATE;
    if (out_manifest->seq <= info.skip_seq) return VCFG_UPD_AVAILABLE_ROLLED_BACK;
    return VCFG_UPD_AVAILABLE;
}

// ---- streaming file sink for blob download ----
typedef struct {
    const VcfgUpdateOps *ops;
    const char          *path;
    FILE                *f;
    VcfgSha256Ctx        sha;
    uint64_t             written;
    uint64_t             expected;
    uint64_t             prog_base;
    uint64_t             prog_total;
    uint8_t              head[8];
    size_t               head_got;
} FileDownloadSink;

static int file_sink_cb(void *ud, const uint8_t *data, size_t len)
{
    FileDownloadSink *fs = (FileDownloadSink *)ud;
    if ((uint64_t)len > fs->expected - fs->written) return VCFG_UPD_ERR_TOO_LARGE;
    if (upd_write_limit(fs->ops, fs->path, len)) return VCFG_UPD_ERR_DISK_FULL;
    if (fs->head_got < 8) {
        size_t take = 8 - fs->head_got;
        if (take > len) take = len;
        memcpy(fs->head + fs->head_got, data, take);
        fs->head_got += take;
    }
    if (fwrite(data, 1, len, fs->f) != len)
        return (errno == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
    vcfg_sha256_update(&fs->sha, data, len);
    fs->written += (uint64_t)len;
    upd_progress(fs->ops, 1, (size_t)(fs->prog_base + fs->written), (size_t)fs->prog_total);
    return 0;
}

// ---- install: download to .new, verify all 3 hashes, switch live -> .old and .new -> live ----
int vcfg_update_apply(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                      const VcfgUpdManifest *m)
{
    if (!env || !env->plug_dir || !m || !upd_version_valid(m->version))
        return VCFG_UPD_ERR_BAD_MANIFEST;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (strcmp(m->files[i].name, k_vcfg_upd_files[i]) != 0) return VCFG_UPD_ERR_BAD_MANIFEST;
        if (m->files[i].size < VCFG_UPD_MIN_BLOB || m->files[i].size > VCFG_UPD_MAX_BLOB)
            return VCFG_UPD_ERR_BAD_MANIFEST;
        uint8_t chk[32];
        if (strlen(m->files[i].sha256_hex) != 64 ||
            vcfg_hex_to_bytes(m->files[i].sha256_hex, 64, chk, 32) != 0 ||
            memcmp(chk, m->files[i].sha256, 32) != 0)
            return VCFG_UPD_ERR_BAD_MANIFEST;
    }
    if (m->min_launcher_build > env->launcher_build) return VCFG_UPD_NEEDS_NEW_PKG;

    VcfgUpdInfo info;
    vcfg_update_get_info(env, &info);
    if (info.installed_ver[0] && strcmp(m->version, info.installed_ver) == 0)
        return VCFG_UPD_NO_UPDATE;
    if (m->seq == 0 || m->seq <= info.installed_seq) return VCFG_UPD_NO_UPDATE;   // never backwards

    UpdPaths p;
    if (upd_build_paths(env->plug_dir, &p) != 0) return VCFG_UPD_ERR_FS;

    VcfgUpdFileSpec old_specs[VCFG_UPD_NFILES];
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        memset(&old_specs[i], 0, sizeof(old_specs[i]));
        snprintf(old_specs[i].name, sizeof(old_specs[i].name), "%s", k_vcfg_upd_files[i]);
        if (upd_hash_file(p.live[i], 1, &old_specs[i].size, old_specs[i].sha256) != 0)
            return VCFG_UPD_ERR_FS;
        vcfg_sha256_to_hex(old_specs[i].sha256, old_specs[i].sha256_hex);
    }

    upd_clean_suffix(env, NULL, ".new");
    if (upd_file_exists(p.vnp)) (void)upd_unlink(NULL, p.vnp);

    // 1. Download all 3 files to <name>.new (deduplicating identical SHA-256 blobs).
    uint64_t dl_total = vcfg_update_download_bytes(m);
    uint64_t dl_done = 0;
    int blob_to_ms = (ops && ops->http_timeout_override_ms > 0) ? ops->http_timeout_override_ms : 120000;
    upd_progress(ops, 1, 0, (size_t)dl_total);

    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        int dup_of = -1;
        for (int j = 0; j < i; j++) {
            if (m->files[i].size == m->files[j].size &&
                memcmp(m->files[i].sha256, m->files[j].sha256, 32) == 0) {
                dup_of = j;
                break;
            }
        }
        if (dup_of >= 0) {
            int crc = upd_copy_file(ops, p.fnew[dup_of], p.fnew[i], m->files[i].size);
            if (crc != 0) {
                if (crc != VCFG_UPD_ERR_FAULT_ABORT) upd_clean_suffix(env, NULL, ".new");
                return crc;
            }
            continue;
        }

        int h = upd_fs_hook(ops, "before_new_open", p.fnew[i], NULL);
        if (h != 0) {
            if (h != VCFG_UPD_ERR_FAULT_ABORT) upd_clean_suffix(env, NULL, ".new");
            return h;
        }
        FILE *f = fopen(p.fnew[i], "wb");
        if (!f) {
            int e = errno;
            upd_clean_suffix(env, NULL, ".new");
            return (e == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
        }
        FileDownloadSink sink;
        memset(&sink, 0, sizeof(sink));
        sink.ops = ops;
        sink.path = p.fnew[i];
        sink.f = f;
        vcfg_sha256_init(&sink.sha);
        sink.expected = m->files[i].size;
        sink.prog_base = dl_done;
        sink.prog_total = dl_total;

        char rel[96];
        snprintf(rel, sizeof(rel), "/blobs/%s", m->files[i].sha256_hex);
        size_t got = 0;
        int hrc = upd_http_get(env, ops, rel, (size_t)m->files[i].size, blob_to_ms, file_sink_cb, &sink, &got);
        int fl = (hrc == VCFG_UPD_OK) ? upd_flush_file(f) : 0;
        int cl = fclose(f);
        if (hrc != VCFG_UPD_OK) { upd_clean_suffix(env, NULL, ".new"); return hrc; }
        if (fl != 0 || cl != 0) {
            int e = errno;
            upd_clean_suffix(env, NULL, ".new");
            return (e == ENOSPC) ? VCFG_UPD_ERR_DISK_FULL : VCFG_UPD_ERR_FS;
        }
        if (sink.written != m->files[i].size) { upd_clean_suffix(env, NULL, ".new"); return VCFG_UPD_ERR_TRUNCATED; }
        if (sink.head_got < 8 || memcmp(sink.head, k_fself_magic, 8) != 0) {
            upd_clean_suffix(env, NULL, ".new");
            return VCFG_UPD_ERR_BAD_FSELF;
        }
        uint8_t dg[32];
        vcfg_sha256_final(&sink.sha, dg);
        if (memcmp(dg, m->files[i].sha256, 32) != 0) {
            upd_clean_suffix(env, NULL, ".new");
            return VCFG_UPD_ERR_HASH_MISMATCH;
        }
        dl_done += m->files[i].size;
    }

    // 2. Read-back verify all 3 .new files before touching any live file.
    upd_progress(ops, 2, 0, VCFG_UPD_NFILES);
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (!upd_file_matches_spec(p.fnew[i], &m->files[i], 1)) {
            upd_clean_suffix(env, NULL, ".new");
            return VCFG_UPD_ERR_HASH_MISMATCH;
        }
        upd_progress(ops, 2, (size_t)(i + 1), VCFG_UPD_NFILES);
    }

    // 3. Record verified .new version+hashes (and current live version if not yet tagged).
    int wr = upd_ver_save(ops, p.vnp, m->version, env->launcher_build, m->seq, 0, m->files);
    if (wr != 0) {
        if (wr != VCFG_UPD_ERR_FAULT_ABORT) { upd_clean_suffix(env, NULL, ".new"); (void)upd_unlink(NULL, p.vnp); }
        return wr;
    }
    // The live set must have a hash record of its own before it moves (the recovery finds it by these hashes).
    VerMeta cur_vm;
    int cur_ok = upd_ver_load(p.vp, &cur_vm) && cur_vm.has_hashes && cur_vm.for_build == env->launcher_build;
    for (int i = 0; i < VCFG_UPD_NFILES && cur_ok; i++)
        cur_ok = cur_vm.files[i].size == old_specs[i].size && memcmp(cur_vm.files[i].sha256, old_specs[i].sha256, 32) == 0;
    if (!cur_ok) {
        const char *cur_v = info.installed_ver[0] ? info.installed_ver : "pkg";
        wr = upd_ver_save(ops, p.vp, cur_v, env->launcher_build, info.installed_seq, 0, old_specs);
        if (wr != 0) {
            if (wr != VCFG_UPD_ERR_FAULT_ABORT) { upd_clean_suffix(env, NULL, ".new"); (void)upd_unlink(NULL, p.vnp); }
            return wr;
        }
    }

    // 4. Switch Phase A: rename live -> <name>.old (replacing any older .old) + ver -> ver.old.
    upd_progress(ops, 3, 0, VCFG_UPD_NFILES);
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        int r = upd_rename_replace(ops, p.live[i], p.fold[i]);
        if (r != 0) {
            if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
            for (int j = 0; j < i; j++) (void)upd_rename_replace(NULL, p.fold[j], p.live[j]);
            if (i > 0) {
                for (int j = i; j < VCFG_UPD_NFILES; j++) (void)upd_unlink(NULL, p.fold[j]);
                (void)upd_unlink(NULL, p.vop);
            }
            upd_clean_suffix(env, NULL, ".new");
            (void)upd_unlink(NULL, p.vnp);
            return r;
        }
    }
    {
        int r = upd_rename_replace(ops, p.vp, p.vop);
        if (r != 0) {
            if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
            for (int j = 0; j < VCFG_UPD_NFILES; j++) (void)upd_rename_replace(NULL, p.fold[j], p.live[j]);
            (void)upd_unlink(NULL, p.vop);
            upd_clean_suffix(env, NULL, ".new");
            (void)upd_unlink(NULL, p.vnp);
            return r;
        }
    }

    // 5. Switch Phase B: rename <name>.new -> live + ver.new -> ver.
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        int r = upd_rename_replace(ops, p.fnew[i], p.live[i]);
        if (r != 0) {
            if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
            for (int j = 0; j < VCFG_UPD_NFILES; j++) (void)upd_rename_replace(NULL, p.fold[j], p.live[j]);
            (void)upd_rename_replace(NULL, p.vop, p.vp);
            upd_clean_suffix(env, NULL, ".new");
            (void)upd_unlink(NULL, p.vnp);
            return r;
        }
        upd_progress(ops, 3, (size_t)(i + 1), VCFG_UPD_NFILES);
    }
    {
        int r = upd_rename_replace(ops, p.vnp, p.vp);
        if (r != 0) {
            if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
            for (int j = 0; j < VCFG_UPD_NFILES; j++) (void)upd_rename_replace(NULL, p.fold[j], p.live[j]);
            (void)upd_rename_replace(NULL, p.vop, p.vp);
            (void)upd_unlink(NULL, p.vnp);
            return r;
        }
    }
    return VCFG_UPD_OK;
}

// ---- manual rollback: the verified .old set goes live as one set ----
// 1. every .old file must match the hashes of vcfg_plugins.ver.old (else BACKUP_BAD, nothing touched);
// 2. ver.new := the backup's record (the recovery target if power is cut from here on), with skip_seq = the seq
//    being left, so that build is offered on 06 BETA but not pushed at the next start;
// 3. live -> .new (parked), .old -> live, ver.new -> ver; the backup is consumed (ver.old, parked files removed).
int vcfg_update_rollback(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                         char *restored_ver_out, size_t ver_cap)
{
    if (restored_ver_out && ver_cap) restored_ver_out[0] = 0;
    UpdScan s;
    if (!env || upd_scan(env, &s) != 0) return VCFG_UPD_ERR_FS;
    int any_old = 0;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) any_old |= upd_file_exists(s.p.fold[i]);
    if (!any_old) return VCFG_UPD_ERR_NO_PREVIOUS;
    if (!s.rec_ok[REC_OLD] || !upd_loc_is_set(&s, LOC_OLD, REC_OLD) ||
        (env->launcher_build != 0 && s.rec[REC_OLD].for_build != env->launcher_build))
        return VCFG_UPD_ERR_BACKUP_BAD;
    if (!s.rec_ok[REC_CUR] || !upd_loc_is_set(&s, LOC_LIVE, REC_CUR)) {
        // the live set has no record of its own (PKG copy): write one, so an interrupted rollback can return to it
        VcfgUpdFileSpec cur[VCFG_UPD_NFILES];
        for (int i = 0; i < VCFG_UPD_NFILES; i++) {
            memset(&cur[i], 0, sizeof(cur[i]));
            snprintf(cur[i].name, sizeof(cur[i].name), "%s", k_vcfg_upd_files[i]);
            if (upd_hash_file(s.p.live[i], 1, &cur[i].size, cur[i].sha256) != 0) return VCFG_UPD_ERR_FS;
            vcfg_sha256_to_hex(cur[i].sha256, cur[i].sha256_hex);
        }
        const char *pv = (env->pkg_version && env->pkg_version[0]) ? env->pkg_version : "pkg";
        int wr = upd_ver_save(ops, s.p.vp, pv, env->launcher_build, env->launcher_build, 0, cur);
        if (wr != 0) return wr;
        if (upd_scan(env, &s) != 0) return VCFG_UPD_ERR_FS;
    }
    VcfgUpdInfo info;
    vcfg_update_get_info(env, &info);
    const VerMeta *t = &s.rec[REC_OLD];
    upd_clean_suffix(env, NULL, ".new");
    int r = upd_ver_save(ops, s.p.vnp, t->version, env->launcher_build, t->seq, info.installed_seq, t->files);
    if (r != 0) {
        if (r != VCFG_UPD_ERR_FAULT_ABORT) (void)upd_unlink(NULL, s.p.vnp);
        return r;
    }

    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        r = upd_rename_replace(ops, s.p.live[i], s.p.fnew[i]);
        if (r != 0) {
            if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
            for (int j = 0; j < i; j++) (void)upd_rename_replace(NULL, s.p.fnew[j], s.p.live[j]);
            (void)upd_unlink(NULL, s.p.vnp);
            return r;
        }
    }
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        r = upd_rename_replace(ops, s.p.fold[i], s.p.live[i]);
        if (r != 0) {
            if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
            for (int j = 0; j < i; j++) (void)upd_rename_replace(NULL, s.p.live[j], s.p.fold[j]);
            for (int j = 0; j < VCFG_UPD_NFILES; j++) (void)upd_rename_replace(NULL, s.p.fnew[j], s.p.live[j]);
            (void)upd_unlink(NULL, s.p.vnp);
            return r;
        }
    }
    r = upd_rename_replace(ops, s.p.vnp, s.p.vp);
    if (r != 0) {
        if (r == VCFG_UPD_ERR_FAULT_ABORT) return r;
        for (int j = 0; j < VCFG_UPD_NFILES; j++) (void)upd_rename_replace(NULL, s.p.live[j], s.p.fold[j]);
        for (int j = 0; j < VCFG_UPD_NFILES; j++) (void)upd_rename_replace(NULL, s.p.fnew[j], s.p.live[j]);
        (void)upd_unlink(NULL, s.p.vnp);
        return r;
    }
    if (upd_file_exists(s.p.vop) && (r = upd_unlink(ops, s.p.vop)) == VCFG_UPD_ERR_FAULT_ABORT) return r;
    for (int i = 0; i < VCFG_UPD_NFILES; i++) {
        if (upd_file_exists(s.p.fnew[i]) && (r = upd_unlink(ops, s.p.fnew[i])) == VCFG_UPD_ERR_FAULT_ABORT) return r;
    }
    if (restored_ver_out && ver_cap) snprintf(restored_ver_out, ver_cap, "%s", t->version);
    return VCFG_UPD_OK;
}

int vcfg_update_on_pkg_reinstall(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops)
{
    UpdPaths p;
    if (!env || upd_build_paths(env->plug_dir, &p) != 0) return VCFG_UPD_ERR_FS;
    upd_clean_suffix(env, ops, ".new");
    upd_clean_suffix(env, ops, ".old");
    upd_clean_suffix(env, ops, ".stage");
    upd_clean_suffix(env, ops, ".prev");
    upd_clean_suffix(env, ops, ".bad");
    if (upd_file_exists(p.vp))  (void)upd_unlink(ops, p.vp);
    if (upd_file_exists(p.vnp)) (void)upd_unlink(ops, p.vnp);
    if (upd_file_exists(p.vop)) (void)upd_unlink(ops, p.vop);
    return VCFG_UPD_OK;
}

// ---- safety net: did the games that ran on the updated set start? (read at the launcher's next start) ----
// The plugin writes, without any change for this: boot-<CUSA>.txt at every game start (always on, first line
// "plugin_load enter: ... version=<VERSION> ...", every line "[t:<tid> f:<flips>]"; boot_stage.h), and
// late60-<CUSA>.strike / pro_try-<CUSA>.strike while frame generation has not yet made 600 good frames
// (removed after them), with vcfg_ver_<CUSA> = the version that last ran the title.
static int upd_boot_version_is(const char *txt, const char *version)
{
    const char *nl = strchr(txt, '\n');
    size_t first = nl ? (size_t)(nl - txt) : strlen(txt);
    size_t vl = strlen(version);
    for (const char *p = txt; p && (size_t)(p - txt) < first; ) {
        p = strstr(p, "version=");
        if (!p || (size_t)(p - txt) >= first) break;
        p += 8;
        if (strncmp(p, version, vl) == 0 && (p[vl] == ' ' || p[vl] == '\n' || p[vl] == '\r' || p[vl] == 0))
            return 1;
    }
    return 0;
}

static unsigned upd_boot_max_flips(const char *txt)
{
    unsigned mx = 0;
    for (const char *p = txt; (p = strstr(p, " f:")) != NULL; ) {
        p += 3;
        unsigned v = 0;
        int nd = 0;
        while (*p >= '0' && *p <= '9' && nd < 10) { v = v * 10u + (unsigned)(*p - '0'); p++; nd++; }
        if (nd && *p == ']' && v > mx) mx = v;
    }
    return mx;
}

int vcfg_update_health(const char *log_dir, const char *version, const char *const *titles, int ntitles,
                       VcfgUpdHealth *out)
{
    if (!out) return 0;
    memset(out, 0, sizeof(*out));
    if (!log_dir || !version || !version[0] || !titles) return 0;
    for (int i = 0; i < ntitles; i++) {
        const char *t = titles[i];
        if (!t || strncmp(t, "CUSA", 4) != 0 || strlen(t) > 12) continue;
        char path[256];
        snprintf(path, sizeof(path), "%s/boot-%s.txt", log_dir, t);
        size_t n = 0;
        unsigned char *raw = upd_read_all(path, 512u << 10, &n);
        if (!raw) continue;
        int ran_new = n > 0 && memchr(raw, 0, n) == NULL && upd_boot_version_is((const char *)raw, version);
        unsigned flips = ran_new ? upd_boot_max_flips((const char *)raw) : 0;
        free(raw);
        if (!ran_new) continue;
        out->started++;
        int bad = 0;
        if (flips == 0) {
            out->no_frame++;
            bad = 1;
        } else {
            char vp[256], vb[40] = "";
            snprintf(vp, sizeof(vp), "%s/vcfg_ver_%s", log_dir, t);
            size_t vn = 0;
            unsigned char *vr = upd_read_all(vp, 64, &vn);
            if (vr) {
                size_t k = 0;
                while (k < vn && k + 1 < sizeof(vb) && vr[k] != '\n' && vr[k] != '\r') { vb[k] = (char)vr[k]; k++; }
                vb[k] = 0;
                free(vr);
            }
            char sp1[256], sp2[256], sp3[256];
            snprintf(sp1, sizeof(sp1), "%s/late60-%s.strike", log_dir, t);
            snprintf(sp2, sizeof(sp2), "%s/pro_try-%s.strike", log_dir, t);
            snprintf(sp3, sizeof(sp3), "%s/pro_cls-%s.strike", log_dir, t);
            if (strcmp(vb, version) == 0 && (upd_file_exists(sp1) || upd_file_exists(sp2) || upd_file_exists(sp3))) {
                out->fg_short++;
                bad = 1;
            }
        }
        if (bad) {
            out->bad++;
            if (!out->first_bad[0]) snprintf(out->first_bad, sizeof(out->first_bad), "%s", t);
        }
    }
    return out->bad > 0;
}
