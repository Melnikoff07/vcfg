// scanlog.h - persistent scan log /data/bb_probe/scan-<CUSA>.txt for the diagnostic builds (the trace-*.txt is a
// head + tail ring and loses the middle of a session). Any thread puts a line (try-lock, copy, never waits, never
// does file I/O: a contended or full queue drops the line, counted); the IO thread (main.c io_thread, slog_io_tick)
// writes them. One "---- session" header per run; the previous session's file is kept as scan-<CUSA>.old.txt; at
// SLOG_CAP bytes a last "log cap reached" line and nothing more this session. Flag /data/bb_probe/scanlog containing
// "off" disables (default on).
#pragma once
#include <stdint.h>
#include <stddef.h>

#define SLOG_N    96u               // queued lines
#define SLOG_LEN  240u              // bytes per line (longer lines are cut)
#define SLOG_CAP  (2u << 20)        // bytes per session
#define SLOG_WIN_US   10000000ull   // timing lines (CANVAS / PASSES / NET pass / HOOK ms / LATENCY): one burst per 10 s
#define SLOG_BURST_US 300000ull     // ... the lines that come within this time after the burst opened

typedef struct {
    volatile uint32_t lock;
    uint32_t head, tail, lost;
    uint64_t t[SLOG_N];
    char line[SLOG_N][SLOG_LEN];
} slog_queue_t;

// pure part (host-tested, tools/tests/test_scanlog.py)
int slog_q_put(slog_queue_t *q, const char *s, uint64_t now);           // 1 queued, 0 dropped (lost++)
int slog_q_get(slog_queue_t *q, char *out, size_t cap, uint64_t *t);    // IO thread: 1 = a line
// which trace lines go to the scan log: scanner / vectors / notify / inert lines always, timing lines in a burst once
// per SLOG_WIN_US (*win: the burst start, kept by the caller)
int slog_want(const char *line, uint64_t now, uint64_t *win);

// plugin API
void slog_put(const char *s);                       // any thread
void slog_printf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void slog_trace_line(const char *line);             // main.c lg_write: the filter, then slog_put
// IO thread: opens the file once the title is known (flag read then), writes the queued lines
void slog_io_tick(const char *title, const char *appver, uint64_t now);
int slog_enabled(void);
