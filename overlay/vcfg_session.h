// VCFG session summary (docs/telemetry/session-v1.md), shared by both engines and by the host test
// (tools/tests/test_session_telemetry.py). One JSON object per game launch in VS_DIR/session-<boot>.json.
// Writers: the IO thread every 30 s (end "running"), plugin_unload (end "exit"), the classic crash handler
// (end "crash"). Each writer builds the JSON with snprintf into a bounded buffer and writes <file><tmp ext>, then
// renames it over the file, so a reader never sees half a file. No heap, no stdio FILE.
// Privacy: the file carries no PSN userId, no IP, no /user listing and no game name (CUSA only).
// Write order: g_vs.final is set before the exit/crash write starts, and the periodic writer checks it under the lock
// and again just before its rename. A periodic writer that passed that last check can still rename after a final
// writer that did not hold the lock (crash, or exit after a 200 ms wait); so such a final writer, after its own rename,
// waits up to ~100 ms for the lock to be free and then writes its file once more. An "exit" or "crash" file is
// replaced by a "running" one only if the periodic writer stays inside that window longer (e.g. the crash is on the IO
// thread itself, which then never renames again anyway).
// Only a real title (CUSA + 5 digits) gets a file: "UNKNOWN" and other names are never written.
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#ifndef VS_DIR
#define VS_DIR "/data/bb_probe/sessions"
#endif
#ifndef VS_CID_PATH
#define VS_CID_PATH "/data/vcfg_cid"
#endif
#ifndef VS_REASON_PATH
#define VS_REASON_PATH "/data/bb_probe/plugin_reason"   // the launcher's token of its last plugin change (apply_reason)
#endif
#define VS_MAX_FILES 200
#define VS_SCAN_MAX 512
#define VS_PERIOD_US 30000000ull
#define VS_JSON_MAX 3072
#define VS_NA ((int)0x80000000)   // int field absent

// Raw file I/O. The PS4 build uses the kernel calls (stdio is unsafe in plugin_load and in the crash handler); the
// host test gets POSIX.
#ifdef __PS4__
#define VS_O_RD 0x0
#define VS_O_WCT 0x601                 // O_WRONLY | O_CREAT | O_TRUNC
#define VS_O_DIR 0x20000               // O_RDONLY | O_DIRECTORY
#define VS_OPEN(p, f, m) sceKernelOpen((p), (f), (m))
#define VS_READ(fd, b, n) sceKernelRead((fd), (b), (n))
#define VS_WRITE(fd, b, n) sceKernelWrite((fd), (b), (n))
#define VS_FSYNC(fd) sceKernelFsync(fd)
#define VS_CLOSE(fd) sceKernelClose(fd)
#define VS_RENAME(a, b) sceKernelRename((a), (b))
#define VS_UNLINK(p) sceKernelUnlink(p)
#define VS_MKDIR(p) sceKernelMkdir((p), 0777)
#define VS_USLEEP(us) sceKernelUsleep(us)
#define VS_NOW_US() sceKernelGetProcessTime()
int32_t sceKernelGetSystemSwVersion(OrbisKernelSwVersion *version);
static inline int64_t vs_unix_now(void)
{
    OrbisKernelTimeval tv;
    memset(&tv, 0, sizeof(tv));
    return sceKernelGettimeofday(&tv) == 0 ? (int64_t)tv.tv_sec : 0;
}
#else
#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#define VS_O_RD O_RDONLY
#define VS_O_WCT (O_WRONLY | O_CREAT | O_TRUNC)
#define VS_OPEN(p, f, m) open((p), (f), (m))
#define VS_READ(fd, b, n) read((fd), (b), (n))
#define VS_WRITE(fd, b, n) write((fd), (b), (n))
#define VS_FSYNC(fd) fsync(fd)
#define VS_CLOSE(fd) close(fd)
#define VS_RENAME(a, b) rename((a), (b))
#define VS_UNLINK(p) unlink(p)
#define VS_MKDIR(p) mkdir((p), 0777)
#define VS_USLEEP(us) usleep(us)
#include <time.h>
static inline uint64_t vs_host_now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000ull + (uint64_t)ts.tv_nsec / 1000ull;
}
#define VS_NOW_US() vs_host_now_us()
static inline int64_t vs_unix_now(void) { return (int64_t)time(NULL); }
#endif
#define VS_TS_MIN 1500000000ll   // start_ts below this (2017) or above VS_TS_MAX: the console clock is not set, sent absent
#define VS_TS_MAX 4000000000ll

typedef struct {
    // who
    char cusa[16], app_ver[17], vcfg_ver[33], engine[8], fw[9];
    int neo;
    char console_id[17], boot[17];
    int64_t start_ts;   // unix seconds at plugin load (-1: clock not set)
    // screen
    int w, h, hdr;
    char fmt[17];
    // settings
    int fg, mode, sharp, enhance, overlay, fps_lock, below30, shallow_queue;
    char preset[17], fg_path[17], inert[65];
    // AUTO recipe
    int two_buffer, shave, reg, pace, ladder;
    // run
    int secs, rate_changes;
    double first_frame_s;
    char fg_state[8], fg_reason[33];
    char apply_reason[33];   // token [A-Z0-9_]{1,32}, session-v1.md "Apply reasons"
    // fps
    double native_fps_avg, native_fps_min, native_fps_max, output_fps_avg;
    int le35, mid, ge48;
    int64_t fg_hits, fg_frames;
    // memory and boot
    int dm_tot, dm_free;
    char boot_stage[33];
    // end
    char end[8];
    int sig, code, t_crash, game_oom;
    char thread[33], module[49], off[19];
} VcfgSession;

// Engine-independent session state. The game threads write the counters, the IO thread / unload / crash read them
// (single-writer fields, torn reads only cost one frame of accuracy).
typedef struct {
    char boot[17], cid[17], fw[9];
    char launcher_reason[33];                 // VS_REASON_PATH at plugin load ("": none or not a valid token)
    int64_t start_ts;                         // unix seconds at plugin load, -1 when the clock is not plausible
    uint64_t t0_us, next_us;
    volatile uint64_t first_us;               // first presented game frame (0: none yet)
    volatile uint64_t frames_native;          // game frames seen by tick()
    volatile uint64_t fg_frames, fg_hits;     // session totals of g_st_fg_frames / g_st_fg_hits
    uint64_t last_frames, last_hits;          // at the previous periodic write (fg_state from the delta)
    volatile uint32_t wins, le35, mid, ge48, min_x10, max_x10;   // 0.5 s native fps windows
    volatile uint32_t rate_changes;
    volatile int ladder;
    int dm_tot, dm_free;
    int pruned, dir_made, writes, fails;
    volatile int final;                       // exit or crash write started: no more periodic writes
    volatile uint32_t lock;
    char boot_stage[33];
} VsRt;

static VsRt g_vs;

static inline uint64_t vs_mix64(uint64_t z)
{
    z += 0x9e3779b97f4a7c15ull;
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ull;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebull;
    return z ^ (z >> 31);
}

// No kernel RNG is in use in the plugins: the nonce mixes two TSC reads around the caller's salt (process time) and
// stack/code addresses (ASLR). Good enough to tell launches and consoles apart; not a secret.
static inline uint64_t vs_rand64(uint64_t salt)
{
    volatile uint64_t on_stack = salt;
    uint64_t r = vs_mix64(__builtin_ia32_rdtsc() ^ vs_mix64(salt ^ (uint64_t)(uintptr_t)&on_stack));
    return vs_mix64(r ^ __builtin_ia32_rdtsc() ^ (uint64_t)(uintptr_t)&vs_rand64);
}

static inline void vs_hex16(uint64_t v, char out[17]) { snprintf(out, 17, "%016llx", (unsigned long long)v); }

static inline int vs_is_hex16(const char *s)
{
    for (int i = 0; i < 16; i++)
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f'))) return 0;
    return 1;
}

// "CUSA" + 5 digits and nothing after: the only titles that get a session file
static inline int vs_is_cusa(const char *s)
{
    if (!s || strncmp(s, "CUSA", 4) != 0) return 0;
    for (int i = 4; i < 9; i++)
        if (s[i] < '0' || s[i] > '9') return 0;
    return s[9] == 0;
}

static inline void vs_init(VcfgSession *s)
{
    memset(s, 0, sizeof(*s));
    s->neo = s->w = s->h = s->hdr = VS_NA;
    s->fg = s->mode = s->sharp = s->enhance = s->overlay = s->fps_lock = s->below30 = s->shallow_queue = VS_NA;
    s->two_buffer = s->shave = s->reg = s->pace = s->ladder = VS_NA;
    s->secs = s->rate_changes = s->le35 = s->mid = s->ge48 = VS_NA;
    s->dm_tot = s->dm_free = VS_NA;
    s->sig = s->code = s->t_crash = s->game_oom = VS_NA;
    s->first_frame_s = s->native_fps_avg = s->native_fps_min = s->native_fps_max = s->output_fps_avg = -1.0;
    s->fg_hits = s->fg_frames = -1;
    s->start_ts = -1;
}

static inline void vs_str(char *dst, size_t cap, const char *src) { snprintf(dst, cap, "%s", src ? src : ""); }

// ---- JSON ----
typedef struct { char *b; size_t cap, n; int bad, first; } VsJson;

static inline void vs_j_raw(VsJson *j, const char *s, size_t len)
{
    if (j->bad) return;
    if (j->n + len >= j->cap) { j->bad = 1; return; }
    memcpy(j->b + j->n, s, len);
    j->n += len;
    j->b[j->n] = 0;
}

static inline void vs_j_key(VsJson *j, const char *k)
{
    if (!j->first) vs_j_raw(j, ",", 1);
    j->first = 0;
    vs_j_raw(j, "\"", 1);
    vs_j_raw(j, k, strlen(k));
    vs_j_raw(j, "\":", 2);
}

// A JSON string of at most max source bytes, always inside the server's free-text set (TEXT_RE in
// tools/telemetry_server/telemetry_db.py): control bytes (< 0x20) and bytes >= 0x7f become '?', and the printable
// characters the server refuses (quote, apostrophe, backslash, backtick, < > &) become '_'. The output therefore
// needs no JSON escape, whatever the game or the kernel put in the source.
static inline char vs_j_text_char(unsigned char c)
{
    if (c < 0x20 || c >= 0x7f) return '?';
    if (c == '"' || c == '\\' || c == '\'' || c == '`' || c == '<' || c == '>' || c == '&') return '_';
    return (char)c;
}

static inline void vs_j_esc(VsJson *j, const char *s, size_t max)
{
    vs_j_raw(j, "\"", 1);
    for (size_t i = 0; s && i < max && s[i]; i++) {
        char c = vs_j_text_char((unsigned char)s[i]);
        vs_j_raw(j, &c, 1);
    }
    vs_j_raw(j, "\"", 1);
}

// The crash module in the server's MODULE_RE form: a name of at most 40 chars of [A-Za-z0-9_.-] (anything else
// becomes '_'), then an optional "[segN]" or "[N]" suffix as crash_resolve_addr writes it ("lib.sprx[seg1]",
// "flex_vmap[12]"); any other suffix is dropped.
static inline void vs_j_module(VsJson *j, const char *k, const char *v)
{
    char out[49];
    size_t n = 0, i = 0;
    if (!v || !v[0] || v[0] == '[') return;
    for (; v[i] && v[i] != '['; i++) {
        unsigned char c = (unsigned char)v[i];
        int ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '.' ||
                 c == '-';
        if (n < 40) out[n++] = ok ? (char)c : '_';
    }
    if (v[i] == '[') {
        size_t p = i + 1, d = 0;
        if (strncmp(v + p, "seg", 3) == 0) p += 3;
        while (v[p + d] >= '0' && v[p + d] <= '9') d++;
        int seg = p == i + 4;
        if (d >= 1 && d <= (seg ? 1u : 3u) && v[p + d] == ']' && v[p + d + 1] == 0) {
            memcpy(out + n, v + i, p + d + 1 - i);
            n += p + d + 1 - i;
        }
    }
    out[n] = 0;
    vs_j_key(j, k);
    vs_j_esc(j, out, sizeof(out) - 1);
}

static inline void vs_j_s(VsJson *j, const char *k, const char *v, size_t max)
{
    if (!v || !v[0]) return;
    vs_j_key(j, k);
    vs_j_esc(j, v, max);
}
static inline void vs_j_sreq(VsJson *j, const char *k, const char *v, size_t max) { vs_j_key(j, k); vs_j_esc(j, v ? v : "", max); }
static inline void vs_j_i(VsJson *j, const char *k, int v)
{
    char t[16];
    if (v == VS_NA) return;
    vs_j_key(j, k);
    vs_j_raw(j, t, (size_t)snprintf(t, sizeof(t), "%d", v));
}
static inline void vs_j_i64(VsJson *j, const char *k, int64_t v)
{
    char t[24];
    if (v < 0) return;
    vs_j_key(j, k);
    vs_j_raw(j, t, (size_t)snprintf(t, sizeof(t), "%lld", (long long)v));
}
static inline void vs_j_b(VsJson *j, const char *k, int v)
{
    if (v == VS_NA) return;
    vs_j_key(j, k);
    if (v) vs_j_raw(j, "true", 4);
    else vs_j_raw(j, "false", 5);
}
// One decimal, rounded half up, formatted from integers only: no %f, so the crash handler never enters libc's
// floating-point conversion (it may lock or allocate).
static inline void vs_j_f(VsJson *j, const char *k, double v)
{
    char t[24];
    if (!(v >= 0.0) || v > 1e6) return;
    long long x10 = (long long)(v * 10.0 + 0.5);
    vs_j_key(j, k);
    vs_j_raw(j, t, (size_t)snprintf(t, sizeof(t), "%lld.%d", x10 / 10, (int)(x10 % 10)));
}

// Returns the length, or -1 when the buffer is too small (nothing usable is written then).
static inline int vs_json(const VcfgSession *s, char *buf, size_t cap)
{
    VsJson j = {buf, cap, 0, 0, 1};
    if (!buf || cap < 2) return -1;
    buf[0] = 0;
    vs_j_raw(&j, "{", 1);
    vs_j_key(&j, "v"); vs_j_raw(&j, "1", 1);
    vs_j_sreq(&j, "cusa", s->cusa, 9);
    vs_j_s(&j, "app_ver", s->app_ver, 16);
    vs_j_s(&j, "vcfg_ver", s->vcfg_ver, 32);
    vs_j_s(&j, "engine", s->engine, 8);
    vs_j_s(&j, "fw", s->fw, 8);
    vs_j_b(&j, "neo", s->neo);
    vs_j_sreq(&j, "console_id", s->console_id, 16);
    vs_j_sreq(&j, "boot", s->boot, 16);
    vs_j_i64(&j, "start_ts", s->start_ts);
    vs_j_i(&j, "w", s->w);
    vs_j_i(&j, "h", s->h);
    vs_j_s(&j, "fmt", s->fmt, 10);
    vs_j_b(&j, "hdr", s->hdr);
    vs_j_i(&j, "fg", s->fg);
    vs_j_i(&j, "mode", s->mode);
    vs_j_s(&j, "preset", s->preset, 8);
    vs_j_i(&j, "sharp", s->sharp);
    vs_j_i(&j, "enhance", s->enhance);
    vs_j_i(&j, "overlay", s->overlay);
    vs_j_i(&j, "fps_lock", s->fps_lock);
    vs_j_i(&j, "below30", s->below30);
    vs_j_i(&j, "shallow_queue", s->shallow_queue);
    vs_j_s(&j, "fg_path", s->fg_path, 8);
    vs_j_s(&j, "inert", s->inert, 64);
    vs_j_i(&j, "two_buffer", s->two_buffer);
    vs_j_i(&j, "shave", s->shave);
    vs_j_i(&j, "reg", s->reg);
    vs_j_i(&j, "pace", s->pace);
    vs_j_i(&j, "ladder", s->ladder);
    vs_j_i(&j, "secs", s->secs);
    vs_j_f(&j, "first_frame_s", s->first_frame_s);
    vs_j_s(&j, "fg_state", s->fg_state, 4);
    vs_j_s(&j, "fg_reason", s->fg_reason, 32);
    vs_j_s(&j, "apply_reason", s->apply_reason, 32);
    vs_j_i(&j, "rate_changes", s->rate_changes);
    vs_j_f(&j, "native_fps_avg", s->native_fps_avg);
    vs_j_f(&j, "native_fps_min", s->native_fps_min);
    vs_j_f(&j, "native_fps_max", s->native_fps_max);
    vs_j_f(&j, "output_fps_avg", s->output_fps_avg);
    vs_j_i(&j, "le35", s->le35);
    vs_j_i(&j, "mid", s->mid);
    vs_j_i(&j, "ge48", s->ge48);
    vs_j_i64(&j, "fg_hits", s->fg_hits);
    vs_j_i64(&j, "fg_frames", s->fg_frames);
    vs_j_i(&j, "dm_tot", s->dm_tot);
    vs_j_i(&j, "dm_free", s->dm_free);
    vs_j_s(&j, "boot_stage", s->boot_stage, 32);
    vs_j_sreq(&j, "end", s->end[0] ? s->end : "running", 7);
    vs_j_i(&j, "sig", s->sig);
    vs_j_i(&j, "code", s->code);
    vs_j_s(&j, "thread", s->thread, 32);
    vs_j_module(&j, "module", s->module);
    vs_j_s(&j, "off", s->off, 18);
    vs_j_i(&j, "t_crash", s->t_crash);
    vs_j_b(&j, "game_oom", s->game_oom);
    vs_j_raw(&j, "}", 1);
    return j.bad ? -1 : (int)j.n;
}

// ---- file ----
// Writes dir/session-<boot>.json through dir/session-<boot>.json<tmp_ext> and a rename. abort_if (may be NULL): when
// it is set by the time the data is written, the temp file is dropped instead of renamed. Returns 0 on success.
static inline int vs_write_file(const char *dir, const char *boot, const char *json, size_t len, const char *tmp_ext,
                                volatile int *abort_if)
{
    char fin[96], tmp[104];
    int a = snprintf(fin, sizeof(fin), "%s/session-%s.json", dir, boot);
    if (a < 0 || (size_t)a >= sizeof(fin)) return -1;
    a = snprintf(tmp, sizeof(tmp), "%s%s", fin, tmp_ext);
    if (a < 0 || (size_t)a >= sizeof(tmp)) return -1;
    int fd = VS_OPEN(tmp, VS_O_WCT, 0666);
    if (fd < 0) return -2;
    size_t off = 0;
    while (off < len) {
        long w = (long)VS_WRITE(fd, json + off, len - off);
        if (w <= 0) break;
        off += (size_t)w;
    }
    if (off == len) VS_FSYNC(fd);
    VS_CLOSE(fd);
    if (off != len || (abort_if && __atomic_load_n(abort_if, __ATOMIC_SEQ_CST))) { VS_UNLINK(tmp); return -3; }
    if (VS_RENAME(tmp, fin) != 0) { VS_UNLINK(tmp); return -4; }
    return 0;
}

// ---- cap ----
// Pure part of the cap: n existing session files with these mtimes; one new file is about to be created. Picks the
// oldest ones so that at most max_files remain after the new one (ties: the earlier index). Returns the count put in
// out_idx (at most n).
static inline int vs_prune_pick(const int64_t *mtime, int n, int max_files, int *out_idx)
{
    unsigned char used[VS_SCAN_MAX];
    int k = n + 1 - max_files;
    if (n > VS_SCAN_MAX) n = VS_SCAN_MAX;
    if (k <= 0 || n <= 0) return 0;
    if (k > n) k = n;
    memset(used, 0, sizeof(used));
    for (int c = 0; c < k; c++) {
        int best = -1;
        for (int i = 0; i < n; i++)
            if (!used[i] && (best < 0 || mtime[i] < mtime[best])) best = i;
        used[best] = 1;
        out_idx[c] = best;
    }
    return k;
}

// "session-" + 16 hex + ".json"
static inline int vs_is_session_name(const char *nm, size_t len)
{
    return len == 29 && memcmp(nm, "session-", 8) == 0 && vs_is_hex16(nm + 8) && memcmp(nm + 24, ".json", 5) == 0;
}

typedef struct { char name[32]; int64_t mt; } VsEnt;
static VsEnt g_vs_ents[VS_SCAN_MAX];   // IO thread only (under g_vs.lock)

// One directory entry: a session file joins the list; a leftover temp file of another launch is removed.
static inline void vs_scan_one(const char *dir, const char *cur_boot, const char *nm, size_t len, int *n)
{
    char path[128];
    if (len < 9 || len > 40 || memcmp(nm, "session-", 8) != 0) return;   // 40: room for leftover temp names
    if (len >= 24 && memcmp(nm + 8, cur_boot, 16) == 0) return;   // this launch's own files
    if (snprintf(path, sizeof(path), "%s/%.*s", dir, (int)len, nm) >= (int)sizeof(path)) return;
    if (!vs_is_session_name(nm, len)) {
        if (len > 29 && vs_is_session_name(nm, 29)) VS_UNLINK(path);   // session-<x>.json.tmp/.ctmp/.utmp
        return;
    }
    if (*n >= VS_SCAN_MAX) return;
    int64_t mt;
#ifdef __PS4__
    OrbisKernelStat st;
    if (sceKernelStat(path, &st) != 0) return;
    mt = (int64_t)st.st_mtim.tv_sec;
#else
    struct stat st;
    if (stat(path, &st) != 0) return;
    mt = (int64_t)st.st_mtime;
#endif
    memcpy(g_vs_ents[*n].name, nm, len);
    g_vs_ents[*n].name[len] = 0;
    g_vs_ents[*n].mt = mt;
    (*n)++;
}

// Before this launch's first file: delete the oldest session files so that at most VS_MAX_FILES remain with it.
// Returns the number deleted, or -1 when the directory cannot be read.
static inline int vs_prune(const char *dir, const char *cur_boot)
{
    int n = 0;
#ifdef __PS4__
    char db[2048];
    int fd = sceKernelOpen(dir, VS_O_DIR, 0);
    if (fd < 0) return -1;
    for (;;) {
        int r = sceKernelGetdents(fd, db, (int)sizeof(db));
        if (r <= 0) break;
        for (int p = 0; p + 8 <= r;) {
            uint16_t reclen;
            memcpy(&reclen, db + p + 4, 2);
            uint8_t namlen = (uint8_t)db[p + 7];
            if (reclen < 8 || p + reclen > r) break;
            if (8 + (int)namlen <= (int)reclen) vs_scan_one(dir, cur_boot, db + p + 8, namlen, &n);
            p += reclen;
        }
    }
    sceKernelClose(fd);
#else
    DIR *d = opendir(dir);
    if (!d) return -1;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) vs_scan_one(dir, cur_boot, e->d_name, strlen(e->d_name), &n);
    closedir(d);
#endif
    static int64_t mt[VS_SCAN_MAX];   // IO thread only, as g_vs_ents
    static int idx[VS_SCAN_MAX];
    for (int i = 0; i < n; i++) mt[i] = g_vs_ents[i].mt;
    int k = vs_prune_pick(mt, n, VS_MAX_FILES, idx);
    for (int i = 0; i < k; i++) {
        char path[128];
        snprintf(path, sizeof(path), "%s/%s", dir, g_vs_ents[idx[i]].name);
        VS_UNLINK(path);
    }
    return k;
}

// ---- console id ----
// The launcher's anonymous console id (launcher/src/main.c get_anon_console_id): the file holds 8 hex chars and a
// newline. Read as the launcher reads it: the first 8 chars, any case, sent lowercase. A file that has them is never
// rewritten; only a missing or broken file is (re)created, in the launcher's format, so both keep the same id.
static inline int vs_is_hex8_any(const char *s)
{
    for (int i = 0; i < 8; i++)
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f') || (s[i] >= 'A' && s[i] <= 'F'))) return 0;
    return 1;
}
static inline void vs_cid_load(const char *path, uint64_t salt, char out[17])
{
    char b[40];
    out[0] = 0;
    int fd = VS_OPEN(path, VS_O_RD, 0);
    if (fd >= 0) {
        long r = (long)VS_READ(fd, b, sizeof(b) - 1);
        VS_CLOSE(fd);
        if (r >= 8 && vs_is_hex8_any(b)) {
            for (int i = 0; i < 8; i++) out[i] = (b[i] >= 'A' && b[i] <= 'F') ? (char)(b[i] + 32) : b[i];
            out[8] = 0;
            return;
        }
    }
    char tmp[96], line[9];
    uint64_t v = vs_rand64(salt ^ 0x636964ull);
    snprintf(out, 17, "%08x", (unsigned)(v ^ (v >> 32)));
    memcpy(line, out, 8);
    line[8] = '\n';
    if (snprintf(tmp, sizeof(tmp), "%s.tmp", path) >= (int)sizeof(tmp)) return;
    fd = VS_OPEN(tmp, VS_O_WCT, 0666);
    if (fd < 0) return;   // keep the id for this launch; the next launch (or the launcher) tries again
    long w = (long)VS_WRITE(fd, line, 9);
    VS_CLOSE(fd);
    if (w != 9 || VS_RENAME(tmp, path) != 0) VS_UNLINK(tmp);
}

// apply_reason tokens (docs/telemetry/session-v1.md "Apply reasons"): [A-Z0-9_], 1..32 chars.
static inline int vs_is_token(const char *s)
{
    size_t n = 0;
    for (; s[n]; n++)
        if (!((s[n] >= 'A' && s[n] <= 'Z') || (s[n] >= '0' && s[n] <= '9') || s[n] == '_')) return 0;
    return n >= 1 && n <= 32;
}

// The launcher's token file: one token and a newline. Anything else (missing, empty, odd bytes) gives "".
static inline void vs_reason_load(const char *path, char out[33])
{
    char b[40];
    out[0] = 0;
    int fd = VS_OPEN(path, VS_O_RD, 0);
    if (fd < 0) return;
    long r = (long)VS_READ(fd, b, sizeof(b) - 1);
    VS_CLOSE(fd);
    if (r <= 0) return;
    b[r] = 0;
    size_t n = strcspn(b, "\r\n");
    b[n] = 0;
    if (vs_is_token(b)) memcpy(out, b, n + 1);
}

// "tag" alone, or "tag <digit>..." (the size follows): "RES 3360x1890" is RES, "PRO RES HDR" is not PRO RES.
static inline int vs_tag_is(const char *p, const char *tag)
{
    size_t n = strlen(tag);
    return !strncmp(p, tag, n) && (!p[n] || (p[n] == ' ' && p[n + 1] >= '0' && p[n + 1] <= '9'));
}

// An engine's inert text ("INERT: NO MBUF (3)", "INERT: SAFE CANVAS LOWMEM", "SAFE MODE (CRASH #2)") -> a token.
// w x h: the output size (<= 0: unknown), named in the resolution token. "" for an empty text.
static inline void vs_reason_from_inert(char out[33], const char *inert, int w, int h)
{
    out[0] = 0;
    if (!inert || !inert[0]) return;
    const char *p = inert;
    if (!strncmp(p, "INERT: ", 7)) p += 7;
    if (!strncmp(p, "SAFE ", 5)) p += 5;
    if (!strncmp(p, "NO MBUF", 7)) { vs_str(out, 33, "NO_MBUF"); return; }
    if (strstr(p, "LOWMEM")) { vs_str(out, 33, "LOWMEM"); return; }
    if (!strncmp(p, "MODE (CRASH", 11)) { vs_str(out, 33, "CRASH_GUARD_FG_OFF"); return; }
    if (vs_tag_is(p, "RES") || vs_tag_is(p, "PRO RES") || vs_tag_is(p, "CANVAS RES")) {
        if (w > 0 && h > 0 && w < 100000 && h < 100000) snprintf(out, 33, "RES_REJECT_%dX%d", w, h);
        else vs_str(out, 33, "RES_REJECT");
        return;
    }
    size_t o = 0;   // any other text: upper case, each run of other chars one '_', no '_' at either end
    for (; *p && o < 32; p++) {
        char c = *p;
        if (c >= 'a' && c <= 'z') c = (char)(c - 32);
        if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) out[o++] = c;
        else if (o && out[o - 1] != '_') out[o++] = '_';
    }
    while (o && out[o - 1] == '_') o--;
    out[o] = 0;
}

// ---- runtime hooks (engines) ----
static inline int vs_trylock(int spins)
{
    for (int i = 0; i < spins; i++)
        if (!__atomic_exchange_n(&g_vs.lock, 1u, __ATOMIC_ACQUIRE)) return 1;
    return 0;
}
static inline void vs_unlock(void) { __atomic_store_n(&g_vs.lock, 0u, __ATOMIC_RELEASE); }

// Firmware string as the kernel gives it (" 9.000.001", "09.000.001", "11.00") -> "9.00" / "11.00"; empty if odd.
static inline void vs_fw_short(const char *v, char out[9])
{
    int major = 0, nd = 0;
    out[0] = 0;
    while (*v == ' ') v++;
    for (; *v >= '0' && *v <= '9' && nd < 3; v++, nd++) major = major * 10 + (*v - '0');
    if (!nd || *v != '.' || v[1] < '0' || v[1] > '9' || v[2] < '0' || v[2] > '9') return;
    snprintf(out, 9, "%d.%c%c", major, v[1], v[2]);
}

// plugin_load: the launch nonce, the console id (raw kernel I/O only) and the firmware. g_vs is not cleared: boot
// stages noted before this call stay.
static inline void vs_start(uint64_t now_us)
{
    g_vs.t0_us = now_us;
    g_vs.ladder = VS_NA;
    g_vs.dm_tot = g_vs.dm_free = VS_NA;
    int64_t ts = vs_unix_now();
    g_vs.start_ts = (ts >= VS_TS_MIN && ts <= VS_TS_MAX) ? ts : -1;
    vs_hex16(vs_rand64(now_us), g_vs.boot);
    vs_cid_load(VS_CID_PATH, now_us, g_vs.cid);
    vs_reason_load(VS_REASON_PATH, g_vs.launcher_reason);
#ifdef __PS4__
    OrbisKernelSwVersion sw;
    memset(&sw, 0, sizeof(sw));
    sw.Size = sizeof(sw);
    if (sceKernelGetSystemSwVersion(&sw) == 0) vs_fw_short(sw.VersionString, g_vs.fw);
#endif
}

// tick(): one game frame (the first one stamps first_frame_s).
static inline void vs_frame(void)
{
    if (!g_vs.first_us) g_vs.first_us = VS_NOW_US();
    g_vs.frames_native++;
}

// tick(): a closed ~0.5 s window, native fps x10 (the overlay's smoothed value, as PRODIAG fps "now").
// Bands as in PRODIAG fps: <= 35.0 / 35.1..47.9 / >= 48.0; a window counts as half a second.
static inline void vs_window(uint32_t window_x10)
{
    if (!window_x10 || window_x10 > 2000u) return;
    g_vs.wins++;
    if (window_x10 <= 350u) g_vs.le35++;
    else if (window_x10 < 480u) g_vs.mid++;
    else g_vs.ge48++;
    if (!g_vs.min_x10 || window_x10 < g_vs.min_x10) g_vs.min_x10 = window_x10;
    if (window_x10 > g_vs.max_x10) g_vs.max_x10 = window_x10;
}

// The last boot stage reached: the message up to its first ':' (at most 32 chars).
static inline void vs_note_stage(const char *msg)
{
    size_t i = 0;
    for (; msg && msg[i] && msg[i] != ':' && msg[i] != '\n' && i < sizeof(g_vs.boot_stage) - 1u; i++) g_vs.boot_stage[i] = msg[i];
    g_vs.boot_stage[i] = 0;
}

// Fills the engine-independent fields: ids, run time, fps, counters, boot stage. The engine fills the rest.
static inline void vs_fill_rt(VcfgSession *s, uint64_t now_us)
{
    vs_str(s->console_id, sizeof(s->console_id), g_vs.cid);
    if (!s->fw[0]) vs_str(s->fw, sizeof(s->fw), g_vs.fw);
    vs_str(s->boot, sizeof(s->boot), g_vs.boot);
    s->start_ts = g_vs.start_ts;
    if (now_us >= g_vs.t0_us) s->secs = (int)((now_us - g_vs.t0_us) / 1000000ull);
    uint64_t f0 = g_vs.first_us, nf = g_vs.frames_native, ff = g_vs.fg_frames, fh = g_vs.fg_hits;
    if (f0 && f0 >= g_vs.t0_us) s->first_frame_s = (double)(f0 - g_vs.t0_us) / 1e6;
    if (f0 && now_us > f0 + 1000000ull) {
        s->native_fps_avg = (double)nf * 1e6 / (double)(now_us - f0);
        // output = native frames plus generated frames (1 per hit, see the session spec note on 3-slot pairs)
        if (ff) s->output_fps_avg = s->native_fps_avg * (double)(ff + fh) / (double)ff;
        else s->output_fps_avg = s->native_fps_avg;
    }
    if (g_vs.wins) {
        s->native_fps_min = g_vs.min_x10 / 10.0;
        s->native_fps_max = g_vs.max_x10 / 10.0;
        s->le35 = (int)(g_vs.le35 / 2u);
        s->mid = (int)(g_vs.mid / 2u);
        s->ge48 = (int)(g_vs.ge48 / 2u);
    }
    s->rate_changes = (int)g_vs.rate_changes;
    s->ladder = g_vs.ladder;
    s->fg_hits = (int64_t)fh;
    s->fg_frames = (int64_t)ff;
    s->dm_tot = g_vs.dm_tot;
    s->dm_free = g_vs.dm_free;
    vs_str(s->boot_stage, sizeof(s->boot_stage), g_vs.boot_stage);
    if (!s->apply_reason[0]) vs_str(s->apply_reason, sizeof(s->apply_reason), g_vs.launcher_reason);   // engine first
    if (!s->fg_state[0]) {   // engines without a status flag: more than half of the frames since the last write
        uint64_t df = ff - g_vs.last_frames, dh = fh - g_vs.last_hits;
        vs_str(s->fg_state, sizeof(s->fg_state), df && dh * 2u > df ? "on" : "off");
    }
}

typedef void (*vs_collect_fn)(VcfgSession *s, uint64_t now_us);

static char g_vs_json_io[VS_JSON_MAX], g_vs_json_end[VS_JSON_MAX], g_vs_json_crash[VS_JSON_MAX];
static VcfgSession g_vs_s_io, g_vs_s_end;
static VcfgSession g_vs_s_crash;   // the crash handler fills it (vs_init + collect + crash fields), then calls vs_crash

// Returns the JSON length when the file was written, 0 when skipped (not a CUSA title), -1 on a failure.
static inline int vs_build_and_write(VcfgSession *s, char *buf, const char *end, const char *tmp_ext, volatile int *abort_if)
{
    if (!vs_is_cusa(s->cusa)) return 0;
    vs_str(s->end, sizeof(s->end), end);
    int n = vs_json(s, buf, VS_JSON_MAX);
    if (n <= 0 || vs_write_file(VS_DIR, g_vs.boot, buf, (size_t)n, tmp_ext, abort_if) != 0) { g_vs.fails++; return -1; }
    g_vs.writes++;
    return n;
}

// A final (exit/crash) file written without the lock: a periodic writer that passed its last g_vs.final check may still
// rename its "running" file over it. Wait (bounded, ~100 ms) for the lock to be free, then write the same JSON again.
static inline void vs_final_rewrite(const char *buf, int n, const char *tmp_ext)
{
    if (n <= 0) return;
    int busy = 0, i = 0;
    for (; i < 100 && __atomic_load_n(&g_vs.lock, __ATOMIC_SEQ_CST); i++) { busy = 1; VS_USLEEP(1000); }
    if (busy && i < 100) vs_write_file(VS_DIR, g_vs.boot, buf, (size_t)n, tmp_ext, NULL);
}

static inline void vs_mkdir_once(void)
{
    if (g_vs.dir_made) return;
    VS_MKDIR(VS_DIR);   // already there: EEXIST, fine
    g_vs.dir_made = 1;
}

// IO thread: the first call writes at once, then every 30 s. Returns 1 when it wrote.
static inline int vs_io_tick(uint64_t now_us, vs_collect_fn collect)
{
    if (!g_vs.boot[0] || __atomic_load_n(&g_vs.final, __ATOMIC_SEQ_CST) || now_us < g_vs.next_us) return 0;
    if (!vs_trylock(100)) return 0;
    if (__atomic_load_n(&g_vs.final, __ATOMIC_SEQ_CST)) { vs_unlock(); return 0; }
    g_vs.next_us = now_us + VS_PERIOD_US;
    vs_mkdir_once();
    if (!g_vs.pruned) { g_vs.pruned = 1; vs_prune(VS_DIR, g_vs.boot); }
    vs_init(&g_vs_s_io);
    collect(&g_vs_s_io, now_us);
    vs_fill_rt(&g_vs_s_io, now_us);
    g_vs.last_frames = (uint64_t)g_vs_s_io.fg_frames;
    g_vs.last_hits = (uint64_t)g_vs_s_io.fg_hits;
    vs_build_and_write(&g_vs_s_io, g_vs_json_io, "running", ".tmp", &g_vs.final);
    vs_unlock();
    return 1;
}

// plugin_unload: the last write, end "exit". Waits up to ~200 ms for a periodic write in progress.
static inline void vs_exit(uint64_t now_us, vs_collect_fn collect)
{
    if (!g_vs.boot[0] || __atomic_exchange_n(&g_vs.final, 1, __ATOMIC_SEQ_CST)) return;
    int got = 0;
    for (int i = 0; i < 200 && !(got = vs_trylock(100)); i++) VS_USLEEP(1000);
    vs_mkdir_once();
    vs_init(&g_vs_s_end);
    collect(&g_vs_s_end, now_us);
    vs_fill_rt(&g_vs_s_end, now_us);
    int n = vs_build_and_write(&g_vs_s_end, g_vs_json_end, "exit", got ? ".tmp" : ".utmp", NULL);
    if (got) vs_unlock();
    else vs_final_rewrite(g_vs_json_end, n, ".utmp");
}

// Crash handler (async-signal context): s is already filled by the engine (collect + crash fields). Only integer
// snprintf into static buffers and raw kernel I/O, as the rest of the handler; never takes the lock (the crashing
// thread may hold it: then it writes through its own temp name, and the bounded rewrite wait gives up after ~100 ms).
static inline void vs_crash(VcfgSession *s, uint64_t now_us)
{
    if (!g_vs.boot[0] || __atomic_exchange_n(&g_vs.final, 1, __ATOMIC_SEQ_CST)) return;
    vs_fill_rt(s, now_us);
    vs_final_rewrite(g_vs_json_crash, vs_build_and_write(s, g_vs_json_crash, "crash", ".ctmp", NULL), ".ctmp");
}
