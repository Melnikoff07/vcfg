// VCFG flight recorder: always on (also with the debug log off), tiny, per title.
// LOG_DIR/trace-<TITLE>.txt is a head + tail ring, not the whole session: a header, the first TRACE_HEAD (200) log
// lines of this game start (load crashes happen there) and the last TRACE_TAIL (1000) lines, with the count of the
// lines skipped in between. The middle of a long session is not in this file; the persistent scan log
// LOG_DIR/scan-<CUSA>.txt (classic/source/scanlog.h) keeps it. The file is updated in place (lite mode, the default:
// the new lines are written over the end marker) and rewritten whole only when the appended tail wraps; at most every
// 2 s, and right away while the head fills up and for urgent lines (FAIL, stop, crash, ...). The previous game start is
// kept as trace-<TITLE>.prev.txt. The app's bug report reads both, so a crash can be understood from the report alone.
// Include after LOG_DIR, g_title_id and klog are defined; call vcfg_trace() from lg_write.
// VCFG_TRACE_IO (classic): once the IO thread calls vcfg_trace_io_tick, vcfg_trace only copies the line into the ring
// under a short lock and the IO thread writes the file (no file I/O on the game's thread); before that (early boot,
// or no IO thread) every call flushes directly as before. The crash handler calls vcfg_trace_crash_flush. Without
// VCFG_TRACE_IO (the other engine) the flush is always direct and there is no lock.
#pragma once
#include <stdio.h>
#include <string.h>
#include "vcfg_build.h"

#define VCFG_TSTR2(x) #x
#define VCFG_TSTR(x) VCFG_TSTR2(x)
#ifdef VCFG_VER
#define VCFG_TRACE_VERSION VCFG_TSTR(VCFG_VER)
#else
#define VCFG_TRACE_VERSION "dev"
#endif
#ifndef VCFG_ENGINE
#define VCFG_ENGINE "unknown"
#endif
#define TRACE_HEAD 200
#define TRACE_TAIL 1000
#define TRACE_W 320

static char g_tr_head[TRACE_HEAD][TRACE_W], g_tr_tail[TRACE_TAIL][TRACE_W];
static unsigned g_tr_nhead, g_tr_ntail, g_tr_total;
static uint64_t g_tr_started, g_tr_last_us;
static char g_tr_path[96];
// Lite mode (the default in both engines; the old opt-in file LOG_DIR/tracelite_<TITLE> changes nothing now, 0 = the
// whole-rewrite format for the host tests): the new lines are written over
// the end marker of the file in place, the header's two counters are rewritten in place (fixed-width fields), and the
// whole file is rewritten only when the appended tail reaches TRACE_TAIL lines. Same content for the readers: header,
// the first lines, the last lines with the skipped count, the end marker last.
static int g_tr_lite = 1;
static unsigned g_tr_in_file;          // lite: lines of this game start in the file (0: next flush rewrites it whole)
static unsigned g_tr_appended;         // lite: tail lines appended since the last whole rewrite
static long g_tr_hdr_off, g_tr_end_off; // lite: offset of "log lines:" and of the end marker
static int g_tr_file_lite;             // the file on disk has the fixed-width header (written whole in lite mode)
static unsigned g_tr_flushes;          // flushes (whole or in place) and bytes written, for the CPU plugin line
static uint64_t g_tr_bytes;

int32_t sceKernelGetSystemSwVersion(OrbisKernelSwVersion *version);

// Locks (VCFG_TRACE_IO only). g_tr_lock: the ring and its counters (g_tr_head / g_tr_tail / g_tr_nhead / g_tr_ntail /
// g_tr_total), held for one line copy at a time. g_tr_flock: the file and the flush state (g_tr_in_file, offsets,
// counters), one flusher at a time; a direct flush that finds it busy skips, the next call or IO tick catches up.
#ifdef VCFG_TRACE_IO
static volatile uint32_t g_tr_lock, g_tr_flock;
static volatile int g_tr_deferred;     // set by the first vcfg_trace_io_tick: from then on the IO thread writes the file
static volatile int g_tr_urgent;       // an urgent line is in the ring and not yet in the file
static int vcfg_tr_try(volatile uint32_t *l, int spins)
{
    for (int i = 0; i < spins; i++)
        if (!__atomic_exchange_n(l, 1u, __ATOMIC_ACQUIRE)) return 1;
    return 0;
}
static void vcfg_tr_lock(void)
{
    while (!vcfg_tr_try(&g_tr_lock, 1000)) sceKernelUsleep(50);
}
static void vcfg_tr_unlock(void) { __atomic_store_n(&g_tr_lock, 0u, __ATOMIC_RELEASE); }
static int vcfg_tr_ftrylock(void) { return vcfg_tr_try(&g_tr_flock, 1000); }
static void vcfg_tr_funlock(void) { __atomic_store_n(&g_tr_flock, 0u, __ATOMIC_RELEASE); }
#define VCFG_TR_DEFERRED() __atomic_load_n(&g_tr_deferred, __ATOMIC_ACQUIRE)
#else
static int g_tr_urgent;
static void vcfg_tr_lock(void) {}
static void vcfg_tr_unlock(void) {}
static int vcfg_tr_ftrylock(void) { return 1; }
static void vcfg_tr_funlock(void) {}
#define VCFG_TR_DEFERRED() 0
#endif

static const char *vcfg_trace_line(unsigned i)   // i-th line of this game start, if still held (ring lock held)
{
    if (i < g_tr_nhead) return g_tr_head[i];
    unsigned j = i - TRACE_HEAD;
    if (i < TRACE_HEAD || j >= g_tr_ntail || g_tr_ntail - j > TRACE_TAIL) return NULL;
    return g_tr_tail[j % TRACE_TAIL];
}
static int vcfg_trace_copy(unsigned i, char *out)   // copy of the i-th line into out[TRACE_W]; 0: no longer held
{
    vcfg_tr_lock();
    const char *l = vcfg_trace_line(i);
    if (l) memcpy(out, l, TRACE_W);
    vcfg_tr_unlock();
    out[TRACE_W - 1] = 0;
    return l != NULL;
}
static void vcfg_trace_snap(unsigned *total, unsigned *nhead, unsigned *ntail)
{
    vcfg_tr_lock();
    *total = g_tr_total; *nhead = g_tr_nhead; *ntail = g_tr_ntail;
    vcfg_tr_unlock();
}
static void vcfg_trace_counts(FILE *f, unsigned total)
{
    if (g_tr_lite) fprintf(f, "log lines: %-10u\nseconds since start: %-10llu\n", total,
                           (unsigned long long)((sceKernelGetProcessTime() - g_tr_started) / 1000000ull));
    else fprintf(f, "log lines: %u\nseconds since start: %llu\n", total,
                 (unsigned long long)((sceKernelGetProcessTime() - g_tr_started) / 1000000ull));
}
// The file name of this game start; the previous start's file becomes trace-<TITLE>.prev.txt (flusher only).
static void vcfg_trace_open(void)
{
    char prev[96];
    snprintf(g_tr_path, sizeof(g_tr_path), LOG_DIR "/trace-%s.txt", g_title_id);
    snprintf(prev, sizeof(prev), LOG_DIR "/trace-%s.prev.txt", g_title_id);
    sceKernelMkdir(LOG_DIR, 0777);
    remove(prev); rename(g_tr_path, prev);
}

static void vcfg_trace_flush(void)
{
    if (!g_tr_path[0]) vcfg_trace_open();
    unsigned total, nhead, ntail;
    vcfg_trace_snap(&total, &nhead, &ntail);
    FILE *f = fopen(g_tr_path, "w");
    if (!f) return;
    char l[TRACE_W];
    OrbisKernelSwVersion sw; memset(&sw, 0, sizeof(sw)); sw.Size = sizeof(sw);
    int swr = sceKernelGetSystemSwVersion(&sw);
    fprintf(f, "VCFG trace git=%s boot=%08x\nversion: %s\nengine: %s\ntitle: %s\nfirmware: %s\n",
            VCFG_BUILD_SHA, (unsigned)vcfg_boot_nonce(), VCFG_TRACE_VERSION, VCFG_ENGINE, g_title_id,
            swr == 0 ? sw.VersionString : "?");
    g_tr_hdr_off = ftell(f);
    vcfg_trace_counts(f, total);
    fprintf(f, "---- first lines ----\n");
    for (unsigned i = 0; i < nhead; i++) fputs(g_tr_head[i], f);   // head lines never change once counted
    if (total > TRACE_HEAD) {
        unsigned n = ntail < TRACE_TAIL ? ntail : TRACE_TAIL, from = ntail - n;
        fprintf(f, "---- last lines (%u skipped before) ----\n", total - TRACE_HEAD - n);
        for (unsigned i = from; i < ntail; i++)
            if (vcfg_trace_copy(TRACE_HEAD + i, l)) fputs(l, f);
    }
    g_tr_end_off = ftell(f);
    fprintf(f, "---- end of trace ----\n");
    g_tr_flushes++;
    long sz = ftell(f);
    if (sz > 0) g_tr_bytes += (uint64_t)sz;
    fclose(f);
    g_tr_in_file = total;
    g_tr_appended = 0;
    g_tr_file_lite = g_tr_lite;
}

// Lite: the lines added since the last flush, over the end marker; whole rewrite when that is not possible.
static void vcfg_trace_flush_lite(void)
{
    unsigned total, nhead, ntail;
    char l[TRACE_W];
    vcfg_trace_snap(&total, &nhead, &ntail);
    unsigned add = total - g_tr_in_file;
    if (!g_tr_path[0] || !g_tr_in_file || !g_tr_file_lite || g_tr_hdr_off <= 0 || g_tr_end_off <= 0 ||
        add > TRACE_TAIL || g_tr_appended + add > TRACE_TAIL || !vcfg_trace_copy(g_tr_in_file, l)) {
        vcfg_trace_flush();
        return;
    }
    FILE *f = fopen(g_tr_path, "r+");
    if (!f) { vcfg_trace_flush(); return; }
    long w0 = 0;
    if (fseek(f, g_tr_hdr_off, SEEK_SET) == 0) vcfg_trace_counts(f, total);
    if (fseek(f, g_tr_end_off, SEEK_SET) != 0) { fclose(f); vcfg_trace_flush(); return; }
    w0 = g_tr_end_off;
    for (unsigned i = g_tr_in_file; i < total; i++) {
        if (i == TRACE_HEAD) fprintf(f, "---- last lines (0 skipped before) ----\n");   // the head just filled up
        if (vcfg_trace_copy(i, l)) fputs(l, f);
        if (i >= TRACE_HEAD) g_tr_appended++;
    }
    g_tr_end_off = ftell(f);
    fprintf(f, "---- end of trace ----\n");
    g_tr_flushes++;
    long sz = ftell(f);
    if (sz > w0) g_tr_bytes += (uint64_t)(sz - w0) + 40u;   // + the two header counters
    fclose(f);
    g_tr_in_file = total;
}

// One flusher at a time; the caller's clock for the 2 s period.
static void vcfg_trace_write(uint64_t now)
{
    if (!vcfg_tr_ftrylock()) return;
    g_tr_last_us = now;
    g_tr_urgent = 0;   // cleared before the snapshot: a later urgent line sets it again
    if (g_tr_lite) vcfg_trace_flush_lite();
    else vcfg_trace_flush();
    vcfg_tr_funlock();
}

static void vcfg_trace(const char *line)
{
    if (strncmp(g_title_id, "CUSA", 4)) return;      // not a game process (or title not known yet)
    uint64_t now = sceKernelGetProcessTime();
    if (!g_tr_started) g_tr_started = now ? now : 1ull;   // the file itself is opened by the first flush
    char t[TRACE_W];
    uint64_t dt_us = now >= g_tr_started ? (now - g_tr_started) : 0ull;
    uint64_t cs = (dt_us + 5000ull) / 10000ull;
    snprintf(t, sizeof(t), "%4llu.%02llu %s", (unsigned long long)(cs / 100ull), (unsigned long long)(cs % 100ull), line);
    size_t l = strlen(t); if (!l || t[l - 1] != '\n') { if (l >= TRACE_W - 1) l = TRACE_W - 2; t[l] = '\n'; t[l + 1] = 0; }
    int urgent = strstr(line, "FAIL") || strstr(line, "fail") || strstr(line, "stop") || strstr(line, "inert") ||
                 strstr(line, "crash") || strstr(line, "overflow");      // reasons are written out right away
    vcfg_tr_lock();
    g_tr_total++;
    if (g_tr_nhead < TRACE_HEAD) memcpy(g_tr_head[g_tr_nhead++], t, TRACE_W);
    else memcpy(g_tr_tail[g_tr_ntail++ % TRACE_TAIL], t, TRACE_W);
    int filling = g_tr_nhead < TRACE_HEAD;
    if (urgent) g_tr_urgent = 1;
    vcfg_tr_unlock();
    if (VCFG_TR_DEFERRED()) return;                   // classic after IO start: vcfg_trace_io_tick writes the file
    if (filling || g_tr_urgent || now - g_tr_last_us > 2000000ull) vcfg_trace_write(now);
}

#ifdef VCFG_TRACE_IO
// IO thread, every loop: the file writes vcfg_trace no longer does (same rule: while the head fills, urgent lines at
// the next tick, otherwise every 2 s).
static void vcfg_trace_io_tick(void)
{
    if (!__atomic_load_n(&g_tr_deferred, __ATOMIC_RELAXED)) __atomic_store_n(&g_tr_deferred, 1, __ATOMIC_RELEASE);
    if (!g_tr_started || __atomic_load_n(&g_tr_total, __ATOMIC_ACQUIRE) == g_tr_in_file) return;
    uint64_t now = sceKernelGetProcessTime();
    if (g_tr_in_file < TRACE_HEAD || __atomic_load_n(&g_tr_urgent, __ATOMIC_ACQUIRE) || now - g_tr_last_us > 2000000ull)
        vcfg_trace_write(now);
}

static void vcfg_trace_crash_put(int fd, const char *s)
{
    size_t n = 0;
    while (n < TRACE_W && s[n]) n++;
    if (fd >= 0 && n) sceKernelWrite(fd, s, n);
}
// Crash handler (debug_hooks.h), on the faulting thread: the whole file again with raw syscalls (no stdio). Locks are
// only tried for a bounded time (the faulting thread may hold one; it never resumes): then the ring is read as it is.
// Without g_tr_flock the IO thread may be writing trace-<TITLE>.txt right now: the dump then goes to a separate
// trace-<TITLE>.crash.txt (the live file is not truncated) and the flush state is left alone.
static void vcfg_trace_crash_flush(void)
{
    if (strncmp(g_title_id, "CUSA", 4) || !g_tr_started) return;
    int fl = 0;
    for (int k = 0; k < 400 && !(fl = vcfg_tr_try(&g_tr_flock, 100)); k++) sceKernelUsleep(50);
    int rl = vcfg_tr_try(&g_tr_lock, 20000);
    unsigned total = g_tr_total, nhead = g_tr_nhead, ntail = g_tr_ntail;
    if (rl) vcfg_tr_unlock();
    if (fl && total == g_tr_in_file) { vcfg_tr_funlock(); return; }   // the file is complete
    char crash_path[96];
    const char *path = g_tr_path;
    if (fl) {
        if (!g_tr_path[0]) vcfg_trace_open();
    } else {
        snprintf(crash_path, sizeof(crash_path), LOG_DIR "/trace-%s.crash.txt", g_title_id);
        path = crash_path;
    }
    int fd = sceKernelOpen(path, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd < 0) { if (fl) vcfg_tr_funlock(); return; }
    char b[TRACE_W];
    OrbisKernelSwVersion sw; memset(&sw, 0, sizeof(sw)); sw.Size = sizeof(sw);
    int swr = sceKernelGetSystemSwVersion(&sw);
    snprintf(b, sizeof(b), "VCFG trace git=%s boot=%08x\nversion: %s\nengine: %s\ntitle: %s\nfirmware: %s\n",
             VCFG_BUILD_SHA, (unsigned)vcfg_boot_nonce(), VCFG_TRACE_VERSION, VCFG_ENGINE, g_title_id,
             swr == 0 ? sw.VersionString : "?");
    vcfg_trace_crash_put(fd, b);
    snprintf(b, sizeof(b), "log lines: %u\nseconds since start: %llu\n---- first lines ----\n", total,
             (unsigned long long)((sceKernelGetProcessTime() - g_tr_started) / 1000000ull));
    vcfg_trace_crash_put(fd, b);
    for (unsigned i = 0; i < nhead && i < TRACE_HEAD; i++) vcfg_trace_crash_put(fd, g_tr_head[i]);
    if (total > TRACE_HEAD) {
        unsigned n = ntail < TRACE_TAIL ? ntail : TRACE_TAIL, from = ntail - n;
        snprintf(b, sizeof(b), "---- last lines (%u skipped before) ----\n", total - TRACE_HEAD - n);
        vcfg_trace_crash_put(fd, b);
        for (unsigned i = from; i < ntail; i++) vcfg_trace_crash_put(fd, g_tr_tail[i % TRACE_TAIL]);
    }
    vcfg_trace_crash_put(fd, "---- end of trace ----\n");
    sceKernelClose(fd);
    if (!fl) return;   // the live file and its flush state belong to the IO thread
    g_tr_in_file = total;
    g_tr_file_lite = 0;   // plain counters now: a later flush (if the process lives on) rewrites the file whole
    vcfg_tr_funlock();
}
#endif
