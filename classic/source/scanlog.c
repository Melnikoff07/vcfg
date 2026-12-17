// scanlog.c - see scanlog.h
#include "scanlog.h"
#include "profile.h"
#include "../../overlay/vcfg_build.h"
#include <string.h>
#include <stdio.h>
#include <stdarg.h>
#ifndef SLOG_HOST
#include "plugin_common.h"
static uint64_t slog_now(void) { return sceKernelGetProcessTime(); }
#define SLOG_DIR "/data/bb_probe"
#else
uint64_t slog_now(void);
int slog_host_flag(char *b, int cap);
int slog_host_open(const char *path, const char *old);   // renames path -> old, creates path; returns fd or -1
int slog_host_write(int fd, const char *s, size_t n);
#define SLOG_DIR "/data/bb_probe"
#endif

// ---------------------------------------------------------------------------------------------------------------
// pure part
static int slog_trylock(slog_queue_t *q) { return !__atomic_exchange_n(&q->lock, 1u, __ATOMIC_ACQUIRE); }
static void slog_unlock(slog_queue_t *q) { __atomic_store_n(&q->lock, 0u, __ATOMIC_RELEASE); }

int slog_q_put(slog_queue_t *q, const char *s, uint64_t now)
{
    if (!s || !s[0]) return 0;
    if (!slog_trylock(q)) { __atomic_add_fetch(&q->lost, 1u, __ATOMIC_RELAXED); return 0; }
    int ok = 0;
    if (q->head - q->tail < SLOG_N) {
        char *o = q->line[q->head % SLOG_N];
        size_t n = strlen(s);
        if (n > SLOG_LEN - 2u) n = SLOG_LEN - 2u;
        memcpy(o, s, n);
        if (!n || o[n - 1] != '\n') o[n++] = '\n';   // one line per entry
        o[n] = 0;
        q->t[q->head % SLOG_N] = now;
        q->head++;
        ok = 1;
    } else q->lost++;
    slog_unlock(q);
    return ok;
}

int slog_q_get(slog_queue_t *q, char *out, size_t cap, uint64_t *t)
{
    if (__atomic_load_n(&q->head, __ATOMIC_ACQUIRE) == q->tail) return 0;
    if (!slog_trylock(q)) return 0;
    int ok = 0;
    if (q->head != q->tail) {
        size_t n = strlen(q->line[q->tail % SLOG_N]);
        if (n > cap - 1u) n = cap - 1u;
        memcpy(out, q->line[q->tail % SLOG_N], n); out[n] = 0;
        if (t) *t = q->t[q->tail % SLOG_N];
        q->tail++;
        ok = 1;
    }
    slog_unlock(q);
    return ok;
}

static int starts(const char *s, const char *p) { return strncmp(s, p, strlen(p)) == 0; }
int slog_want(const char *s, uint64_t now, uint64_t *win)
{
    if (!s) return 0;
    if (s[0] == '\x01') s++;   // CC_QUIET_MARK (periodic diagnostic line)
    static const char *always[] = { "GV", "gvcache", "notify:", "inert", "safe mode", "INERT", "NETPOOL", "canvas stop",
                                    "CANVAS stop", "SUMMARY", "LADDER", "MV_GATE", "VERDICT", "PAIRS" };
    for (size_t i = 0; i < sizeof(always) / sizeof(always[0]); i++) if (starts(s, always[i])) return 1;
    static const char *timing[] = { "CANVAS", "PASSES", "NET pass", "HOOK ms", "LATENCY", "CADENCE" };
    for (size_t i = 0; i < sizeof(timing) / sizeof(timing[0]); i++)
        if (starts(s, timing[i])) {
            if (!*win || now - *win >= SLOG_WIN_US) *win = now;   // a new burst
            return now - *win < SLOG_BURST_US;
        }
    return 0;
}

// ---------------------------------------------------------------------------------------------------------------
// plugin part
static slog_queue_t g_slq;
static volatile int g_sl_state = 0;   // 0 not open yet (lines are queued), 1 writing, 2 off / cap reached / no file
static int g_sl_fd = -1;
static uint32_t g_sl_bytes = 0, g_sl_lost_said = 0;
static uint64_t g_sl_win = 0;
static volatile uint32_t g_sl_winlock = 0;

void slog_put(const char *s)
{
    if (g_sl_state == 2) return;
    slog_q_put(&g_slq, s, slog_now());
}

void slog_printf(const char *fmt, ...)
{
    if (g_sl_state == 2) return;
    char b[SLOG_LEN];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof(b), fmt, ap);
    va_end(ap);
    slog_put(b);
}

void slog_trace_line(const char *line)
{
    if (g_sl_state == 2 || !line) return;
    uint64_t now = slog_now();
    int want;
    if (__atomic_exchange_n(&g_sl_winlock, 1u, __ATOMIC_ACQUIRE)) {   // the burst clock: try once, never wait
        const char *s = line[0] == '\x01' ? line + 1 : line;
        want = strncmp(s, "GV", 2) == 0 || strncmp(s, "notify:", 7) == 0 || strncmp(s, "LADDER", 6) == 0 ||
               strncmp(s, "MV_GATE", 7) == 0 || strncmp(s, "SUMMARY", 7) == 0 || strncmp(s, "VERDICT", 7) == 0;
    } else {
        want = slog_want(line, now, &g_sl_win);
        __atomic_store_n(&g_sl_winlock, 0u, __ATOMIC_RELEASE);
    }
    if (want) slog_q_put(&g_slq, line[0] == '\x01' ? line + 1 : line, now);
}

static int slog_flag_off(void)
{
    char b[32];
    int n;
#ifndef SLOG_HOST
    n = -1;
    int fd = sceKernelOpen(SLOG_DIR "/scanlog", 0 /*O_RDONLY*/, 0);
    if (fd >= 0) { n = (int)sceKernelRead(fd, b, sizeof(b) - 1u); sceKernelClose(fd); }
#else
    n = slog_host_flag(b, (int)sizeof(b));
#endif
    if (n <= 0) return 0;
    b[n] = 0;
    for (int i = 0; b[i]; i++) if (b[i] >= 'A' && b[i] <= 'Z') b[i] = (char)(b[i] - 'A' + 'a');
    return strstr(b, "off") != NULL;
}

static int slog_write(const char *s, size_t n)
{
#ifndef SLOG_HOST
    return (int)sceKernelWrite(g_sl_fd, s, n);
#else
    return slog_host_write(g_sl_fd, s, n);
#endif
}

static void slog_open(const char *title, const char *appver)
{
    char path[96], old[104];
    snprintf(path, sizeof(path), SLOG_DIR "/scan-%s.txt", title);
    snprintf(old, sizeof(old), SLOG_DIR "/scan-%s.old.txt", title);
#ifndef SLOG_HOST
    sceKernelUnlink(old);
    rename(path, old);                                      // the previous session stays as .old
    g_sl_fd = sceKernelOpen(path, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
#else
    g_sl_fd = slog_host_open(path, old);
#endif
    if (g_sl_fd < 0) { g_sl_state = 2; return; }
    char h[240];
    int k = snprintf(h, sizeof(h), "---- session: title %s ver %s git %s boot %08x (scan log: walk pieces, submit calls, "
                     "candidates, notifications, FG state; cap %u KB)\n", title, appver && appver[0] ? appver : "?",
                     VCFG_BUILD_SHA, (unsigned)vcfg_boot_nonce(), SLOG_CAP >> 10);
    if (k > 0) { slog_write(h, (size_t)k); g_sl_bytes += (uint32_t)k; }
    g_sl_state = 1;
}

void slog_io_tick(const char *title, const char *appver, uint64_t now)
{
    if (g_sl_state == 2) {   // off / closed: keep the queue empty
        char d[SLOG_LEN];
        while (slog_q_get(&g_slq, d, sizeof(d), NULL)) {}
        return;
    }
    if (g_sl_state == 0) {
        if (!title || !title[0] || !strncmp(title, "UNKNOWN", 7)) return;   // not known yet: lines wait in the queue
        if (slog_flag_off()) { g_sl_state = 2; return; }
        slog_open(title, appver);
        if (g_sl_state != 1) return;
    }
    char l[SLOG_LEN], o[SLOG_LEN + 24];
    uint64_t t = 0;
    uint32_t lost = __atomic_load_n(&g_slq.lost, __ATOMIC_RELAXED);
    if (lost != g_sl_lost_said) {
        int k = snprintf(o, sizeof(o), "%9.2f (%u lines lost: queue full / contended)\n", (double)now / 1e6, lost - g_sl_lost_said);
        g_sl_lost_said = lost;
        if (k > 0) { slog_write(o, (size_t)k); g_sl_bytes += (uint32_t)k; }
    }
    while (slog_q_get(&g_slq, l, sizeof(l), &t)) {
        int k = snprintf(o, sizeof(o), "%9.2f %s", (double)t / 1e6, l);
        if (k <= 0) continue;
        if ((size_t)k >= sizeof(o)) k = (int)sizeof(o) - 1;
        if (g_sl_bytes + (uint32_t)k + 64u > SLOG_CAP) {
            const char *m = "log cap reached (2 MB this session): no more lines\n";
            slog_write(m, strlen(m));
#ifndef SLOG_HOST
            sceKernelClose(g_sl_fd);
#endif
            g_sl_fd = -1; g_sl_state = 2;
            return;
        }
        slog_write(o, (size_t)k);
        g_sl_bytes += (uint32_t)k;
#if !defined(SLOG_HOST) || defined(SLOG_WITH_PROF)
        prof_text(o);   // the one-run profile keeps the scan log lines too
#endif
    }
}
int slog_enabled(void) { return g_sl_state != 2; }
