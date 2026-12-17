#!/usr/bin/env python3
"""gvcache: confirmed game targets remembered per CUSA + app version (/data/bb_probe/gvcache-<CUSA>.txt).

Runs the real gv.c pieces on the host (clang -> lli, like test_gv_wide / test_cvfix_scanner): the decls, mv_collect,
mvfg_pick, gv_mvfg_target, gv_zfg_target, gv_mvfg_invalid, gv_zfg_invalid, gv_mvfg_good, gv_zfg_good and the whole
'---- gvcache' block, with an in-memory file system in place of gvc_fs_read / gvc_fs_write / gvc_fs_unlink.

 1. no file: nothing is seeded; a scanner target is written only after GVC_CONFIRM good canvas checks (velocity) /
    plausible frames (depth), never before and never after a failed check; a confirmed target is not rewritten.
 2. the next start of the same CUSA + version: nothing while the canvas does not run (g_probe_idle), then the velocity
    and depth targets are seeded at once; gv_mvfg_target / gv_zfg_target return the T# / size the scanner's target gave.
 3. a seeded target that fails the canvas check: the address is banned as before, the failure is counted in the file,
    seeded again after the ban; GVC_FAIL_MAX failures in a row delete the file, the scanner path is unchanged after it;
    a confirmation resets the count.
 4. app version or title id different (a regional family member reads its own file, a file made for another CUSA is
    not used), garbage or a non-canvas descriptor: no seeding.
 5. a seeded address that is not GPU-readable: unseeded and retried every 10 s, not counted as a failure.
 6. without mv_fg / depth_fg nothing runs (no file read).
"""
import json
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
GV = (SRC / "gv.c").read_text(encoding="utf-8")
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "gvcache"


def between(start: str, end: str) -> str:
    s = GV.find(start)
    assert s >= 0, start
    e = GV.find(end, s)
    assert e > s, end
    return GV[s:e]


def fn(name: str) -> str:
    m = re.search(r"^(?:static\s+)?[^\n(]+\b" + name + r"\([^)]*\)\n\{", GV, re.M)
    assert m, f"{name} not in gv.c"
    pos = GV.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (GV[end] == "{") - (GV[end] == "}")
        end += 1
    return GV[m.start():end] + "\n"


def one_line(name: str) -> str:
    m = re.search(r"^(?:void|int) +" + name + r"\(void\) \{.*\}\n", GV, re.M)
    assert m, name
    return m.group(0)


HARNESS = r"""
#include <stdint.h>
#include <stddef.h>
#include <stdarg.h>
extern int printf(const char *, ...);
extern int vprintf(const char *, va_list);
extern int _snprintf(char *, size_t, const char *, ...);
#ifndef _WIN32
#define _vsnprintf vsnprintf
#endif
extern int _vsnprintf(char *, size_t, const char *, va_list);
#define snprintf _snprintf
extern void *memset(void *, int, size_t);
extern void *memcpy(void *, const void *, size_t);
extern int memcmp(const void *, const void *, size_t);
extern int strcmp(const char *, const char *);
extern int strncmp(const char *, const char *, size_t);
extern char *strstr(const char *, const char *);
extern char *strcpy(char *, const char *);
extern size_t strlen(const char *);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#include "pm4scan.h"
#include "gvwide.h"
#define GV_DIR "/data/bb_probe"
#define GV_PROF_DIR GV_DIR "/profiles"
#define PROT_GPU_READ 0x10
static uint64_t sim_now = 1000000u;
static uint64_t sceKernelGetProcessTime(void) { return sim_now; }
/* the log: printed and kept for the checks */
static char logbuf[1 << 16]; static size_t logn = 0;
static void lg(const char *fmt, ...)
{
    char line[1024];
    va_list a; va_start(a, fmt); int n = _vsnprintf(line, sizeof(line) - 1, fmt, a); va_end(a);
    if (n < 0) n = (int)sizeof(line) - 1;
    line[n] = 0;
    printf("  lg: %s", line);
    if (logn + (size_t)n + 1 < sizeof(logbuf)) { memcpy(logbuf + logn, line, (size_t)n); logn += (size_t)n; logbuf[logn] = 0; }
}
static int seen(const char *s) { return strstr(logbuf, s) != 0; }
static void log_clear(void) { logn = 0; logbuf[0] = 0; }
const char *pm4_fmt_name(uint32_t depth, uint32_t fmt) { (void)depth; (void)fmt; return "fmt"; }
const char *pm4_num_name(uint32_t num) { return num == 7 ? "FLOAT" : "num"; }
int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *tile, uint32_t *pitch) { (void)r; (void)tile; (void)pitch; return 0; }
static char g_title[16] = "CUSA08519", g_appver[8] = "01.32";
static uint32_t g_dw = 1920, g_dh = 1080;
static int g_gv_neo = 0;
static uint32_t g_mcn = 0;
static uint64_t sim_unmapped = 0;          /* this address is not GPU-readable */
static int mem_ok(uintptr_t a, size_t n, int prot) { (void)n; (void)prot; return (uint64_t)a != sim_unmapped; }
#define mem_ok_canvas mem_ok
static pm4_frame_t g_scan;

/* in-memory file system for gvc_fs_* */
#define FS_N 4
static char fs_name[FS_N][96]; static char fs_data[FS_N][600]; static int fs_used[FS_N];
static int fs_reads = 0, fs_writes = 0, fs_unlinks = 0;
static int fs_find(const char *p) { for (int i = 0; i < FS_N; i++) if (fs_used[i] && !strcmp(fs_name[i], p)) return i; return -1; }
static void fs_put(const char *p, const char *t)
{
    int i = fs_find(p);
    for (int k = 0; i < 0 && k < FS_N; k++) if (!fs_used[k]) i = k;
    ASSERT(i >= 0 && strlen(t) < sizeof(fs_data[0]));
    fs_used[i] = 1; strcpy(fs_name[i], p); strcpy(fs_data[i], t);
}
static const char *fs_get(const char *p) { int i = fs_find(p); return i < 0 ? 0 : fs_data[i]; }
static void fs_reset(void) { memset(fs_used, 0, sizeof(fs_used)); fs_reads = fs_writes = fs_unlinks = 0; }
static int gvc_fs_read(const char *path, char *b, int cap)
{
    fs_reads++;
    int i = fs_find(path);
    if (i < 0) return -1;
    size_t n = strlen(fs_data[i]);
    if (n > (size_t)cap - 1u) n = (size_t)cap - 1u;
    memcpy(b, fs_data[i], n); b[n] = 0;
    return (int)n;
}
static int gvc_fs_write(const char *path, const char *text) { fs_writes++; fs_put(path, text); return 1; }
static void gvc_fs_unlink(const char *path) { fs_unlinks++; int i = fs_find(path); if (i >= 0) fs_used[i] = 0; }
#include "gvwide.c"
#ifndef VN_STUB_DONE
#define VN_STUB_DONE
#include "vnotify.h"   /* work-notify: gv.c queues events */
static int vn_ev_n[VN_KINDS];
void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)a; (void)b; if (k < VN_KINDS) vn_ev_n[k]++; }
#endif
"""

MAIN = r"""
#define F08519 "/data/bb_probe/gvcache-CUSA08519.txt"
#define F03041 "/data/bb_probe/gvcache-CUSA03041.txt"
static const uint64_t AV = 0x8c2610000ull, AZ = 0x8a2710000ull;
/* one scan that sees the velocity target (as in trace .prev: 16_16 FLOAT 1920x1080 pitch 1920 allocH 1088 tile 14) */
static void scan_v(uint64_t base)
{
    pm4_frame_t *f = &g_scan;
    memset(f, 0, sizeof(*f));
    pm4_rt_t *r = &f->rt[0];
    r->base = base; r->d.fmt = 5; r->d.num = 7; r->d.pitch = 1920; r->d.alloc_h = 1088; r->d.tile = 14;
    r->w = 1920; r->h = 1080; r->draws = 524; r->zdraws = 524; r->flags = PM4RT_SAMPLED; r->slot_mask = 5;
    f->nrt = 1;
    mv_collect(f);
    mvfg_pick();
}
/* what probe_scan does with the depth target it found (depth_run1: Z32F 1920x1080 pitch 2048 allocH 1152 tile 0, rev Z) */
static void scan_z(uint64_t base)
{
    Z.gen++; Z.d.depth = 1; Z.d.fmt = 3; Z.d.num = 7; Z.d.pitch = 2048; Z.d.alloc_h = 1152; Z.d.tile = 0;
    Z.addr = base; Z.w = 1920; Z.h = 1080; Z.zrev = 1; Z.seeded = 0; Z.ok = 1; Z.gen++; Z.found++;
}
static int auto_game = 1;   /* every tick is also a scan that saw a game frame */
static void session(const char *title, const char *ver, int mvfg, int zfg)
{
    memset((void *)&V, 0, sizeof(V)); memset((void *)&Z, 0, sizeof(Z)); memset(&GC, 0, sizeof(GC));
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    memset(g_mvban, 0, sizeof(g_mvban)); g_mvban_req = 0;
    g_gvc_req = 0; g_gvc_vgood = g_gvc_zgood = 0; g_gvc_vscore = g_gvc_vtok = 0;
    strcpy(g_title, title); strcpy(g_appver, ver);
    g_mvfg = mvfg; g_zfg = zfg; g_probe_idle = 0; sim_unmapped = 0;
    auto_game = 1;                                   /* scans see game frames (section 7: menu) */
    sim_now += 1000000u;
    log_clear();
}
/* auto_game: every tick is also a scan that saw a game frame (probe_scan counts g_gvc_game_n) */
static void tick(void) { gvc_tick(sim_now); if (auto_game) g_gvc_game_n++; sim_now += 10000u; }
static void goods(int nv, int nz) { for (int i = 0; i < nv; i++) gv_mvfg_good(); for (int i = 0; i < nz; i++) gv_zfg_good(); }
static int vread(uint32_t t[8], uint64_t *a, uint32_t *b)
{
    uint32_t gen; float sc;
    return gv_mvfg_target(t, a, b, &gen, &sc);
}
static int zread(uint32_t t[8], uint64_t *a, uint32_t *b, int *rev)
{
    uint32_t gen;
    return gv_zfg_target(t, a, b, rev, &gen);
}
int main(void)
{
    uint32_t t[8], ts[8], tz[8], tzs[8], b; uint64_t a; int rev;

    /* 1. no file: confirmation first, then the file */
    fs_reset();
    session("CUSA08519", "01.32", 1, 1);
    tick();
    ASSERT(fs_reads == 1 && seen("gvcache: no " F08519) && !V.ok && !Z.ok);
    scan_v(AV);
    ASSERT(V.ok && !V.seeded && V.addr == AV);
    ASSERT(vread(ts, &a, &b) == 1 && a == AV && b == 1920u * 1088u * 4u);
    scan_z(AZ);
    tick();                                                          /* the IO thread sees the new targets (10 ms ticks) */
    ASSERT(zread(tzs, &a, &b, &rev) == 1 && a == AZ && b == 2048u * 1152u * 4u && rev == 1);
    goods(29, 29); tick();
    ASSERT(fs_writes == 0 && !fs_get(F08519));                       /* 29 good checks: not yet */
    gv_mvfg_invalid(); tick();                                       /* failed before confirmation: never written */
    ASSERT(fs_writes == 0 && !V.ok && !GC.v.ok);
    scan_v(AV);                                                      /* the next scan bans it for 60 s */
    ASSERT(!V.ok);
    sim_now += 61000000u;
    scan_v(AV); tick();                                              /* found again (ban over), counters start anew */
    goods(29, 0); tick();
    ASSERT(fs_writes == 0);
    goods(1, 1); tick();
    ASSERT(fs_writes == 1 && seen("gvcache stored " F08519));
    const char *f = fs_get(F08519);
    ASSERT(f && strstr(f, "gvcache 2\ntitle CUSA08519\nver 01.32\nfails 0\n"));
    ASSERT(strstr(f, "mv 08c2610000 fmt 5 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 14 score "));
    ASSERT(strstr(f, " src CB\n"));
    ASSERT(strstr(f, "z 08a2710000 fmt 3 num 7 w 1920 h 1080 pitch 2048 alloch 1152 tile 0 zrev 1\n"));
    goods(200, 200); tick(); tick();
    ASSERT(fs_writes == 1);                                          /* the same targets: no rewrite */
    printf("1 no file: written only after %u good checks (velocity) / plausible frames (depth), not after a failure\n", GVC_CONFIRM);

    /* 2. next start: seeded once the canvas runs */
    session("CUSA08519", "01.32", 1, 1);
    g_probe_idle = 1;
    tick(); tick();
    ASSERT(seen("gvcache loaded " F08519) && !V.ok && !Z.ok);        /* canvas not running: nothing seeded */
    g_probe_idle = 0;
    tick();
    ASSERT(V.ok && V.seeded && Z.ok && Z.seeded);
    ASSERT(seen("GVM target seeded from gvcache: velocity 08c2610000 16_16 FLOAT 1920x1080 pitch 1920 allocH 1088 tile 14"));
    ASSERT(seen("GVM target seeded from gvcache: depth 08a2710000 Z32F 1920x1080 pitch 2048 allocH 1152 tile 0, reversed Z"));
    ASSERT(vread(t, &a, &b) == 1 && a == AV && b == 1920u * 1088u * 4u && !memcmp(t, ts, sizeof(t)));
    ASSERT(zread(tz, &a, &b, &rev) == 1 && a == AZ && b == 2048u * 1152u * 4u && rev == 1 && !memcmp(tz, tzs, sizeof(tz)));
    goods(30, 30); tick();
    ASSERT(seen("gvcache: seeded velocity target 08c2610000 confirmed") && seen("gvcache: seeded depth target 08a2710000 confirmed"));
    ASSERT(fs_writes == 1);
    printf("2 same CUSA + version: seeded when the canvas runs, T# and size equal to the scanner's target\n");

    /* 3. failures: counted, seeded again after the ban, the file deleted after GVC_FAIL_MAX in a row */
    session("CUSA08519", "01.32", 1, 1);
    tick();
    ASSERT(V.seeded);
    gv_mvfg_invalid(); tick();
    ASSERT(!V.ok && GC.fails == 1 && fs_writes == 2 && strstr(fs_get(F08519), "fails 1\n"));
    ASSERT(seen("gvcache: seeded velocity target failed the canvas check (1 of 2 in a row)"));
    ASSERT(Z.ok && Z.seeded);                                        /* the depth stays */
    sim_now += 5000000u; tick();
    ASSERT(!V.ok);                                                   /* keepvec: fails 0 in gvcache -> retried after 10 s */
    sim_now += 6000000u; tick();
    ASSERT(V.ok && V.seeded);
    gv_mvfg_invalid(); tick();
    ASSERT(!V.ok && fs_unlinks == 1 && !fs_get(F08519) && seen("gvcache dropped " F08519));
    sim_now += 120000000u; tick(); tick();
    ASSERT(!V.ok);                                                   /* no more seeding */
    scan_v(0x8c5120000ull);                                          /* the scanner works as before */
    ASSERT(V.ok && !V.seeded && V.addr == 0x8c5120000ull);
    tick();
    goods(30, 0); tick();
    ASSERT(fs_writes == 3 && strstr(fs_get(F08519), "mv 08c5120000 ") && !strstr(fs_get(F08519), "\nz "));
    /* a confirmation resets the count */
    fs_put(F08519, "gvcache 2\ntitle CUSA08519\nver 01.32\nfails 1\n"
                   "mv 08c2610000 fmt 5 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 14 score 1080 src CB\n");
    session("CUSA08519", "01.32", 1, 1);
    tick();
    ASSERT(V.seeded && !Z.ok && GC.fails == 1);
    goods(30, 0); tick();
    ASSERT(GC.fails == 0 && strstr(fs_get(F08519), "fails 0\n") && strstr(fs_get(F08519), "score 1080 src CB"));
    /* depth failure counts too, apart from the velocity (depthfix: GC.zfails; never drops the velocity entry) */
    session("CUSA08519", "01.32", 1, 1);
    tick();
    scan_z(AZ); tick(); goods(0, 30); tick();                                /* depth confirmed by a scan: added to the file */
    ASSERT(strstr(fs_get(F08519), "z 08a2710000 "));
    session("CUSA08519", "01.32", 1, 1);
    tick();
    ASSERT(Z.seeded);
    gv_zfg_invalid(Z.gen); tick();
    ASSERT(!Z.ok && GC.fails == 0 && GC.zfails == 1 && seen("seeded depth target failed the canvas check (1 of 2 in a row, depth only)"));
    sim_now += 30000000u; tick();
    ASSERT(!Z.ok);                                                   /* depth keeps the 60 s ban */
    sim_now += 31000000u; tick();
    ASSERT(Z.ok && Z.seeded);
    printf("3 failed checks: counted in the file, velocity (fails 0) retried after 10 s, depth after 60 s, file deleted after %u in a row\n", GVC_FAIL_MAX);

    /* 4. version / title / family / content */
    const char *good = "gvcache 2\ntitle CUSA08519\nver 01.32\nfails 0\n"
                       "mv 08c2610000 fmt 5 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 14 score 1080 src CB\n"
                       "z 08a2710000 fmt 3 num 7 w 1920 h 1080 pitch 2048 alloch 1152 tile 0 zrev 1\n";
    fs_reset(); fs_put(F08519, good);
    session("CUSA08519", "01.33", 1, 1);
    tick(); tick();
    ASSERT(!V.ok && !Z.ok && seen("not used: another app version"));
    session("CUSA03041", "01.32", 1, 1);                             /* family member: its own file, none */
    tick(); tick();
    ASSERT(!V.ok && !Z.ok && seen("gvcache: no " F03041));
    fs_put(F03041, good);                                            /* a file for another CUSA under its name */
    session("CUSA03041", "01.32", 1, 1);
    tick(); tick();
    ASSERT(!V.ok && !Z.ok && seen("not used: another title id"));
    fs_put(F08519, "garbage\n");
    session("CUSA08519", "01.32", 1, 1);
    tick();
    ASSERT(!V.ok && seen("not used: not a gvcache 2 file"));
    fs_put(F08519, "gvcache 2\ntitle CUSA08519\nver 01.32\nmv 08c2610000 fmt 12 num 7 w 1920 h 1080 pitch 1920 alloch 1088 tile 14\n"
                   "z 08a2710001 fmt 3 num 7 w 1920 h 1080 pitch 2048 alloch 1152 tile 0 zrev 1\n");
    session("CUSA08519", "01.32", 1, 1);
    tick();
    ASSERT(!V.ok && !Z.ok && seen("not used: no usable entry"));
    fs_put(F08519, good);
    session("CUSA08519", "", 1, 1);                                  /* no app version known: off */
    fs_reads = 0; tick();
    ASSERT(fs_reads == 0 && !V.ok);
    printf("4 another version / title id / family member / garbage / bad descriptor: not seeded\n");

    /* 5. not GPU-readable yet: unseeded, retried every 10 s, not counted */
    session("CUSA08519", "01.32", 1, 1);
    sim_unmapped = AV;
    tick();
    ASSERT(V.seeded && vread(t, &a, &b) == 0);
    tick();
    ASSERT(!V.ok && GC.fails == 0 && fs_get(F08519) && seen("not GPU-readable (try 1 of 30)"));
    sim_now += 5000000u; tick();
    ASSERT(!V.ok);
    sim_now += 6000000u; tick();
    ASSERT(V.seeded);
    sim_unmapped = 0;
    V.mem_addr = 0;                                                  /* (the 60-frame recheck) */
    ASSERT(vread(t, &a, &b) == 1 && a == AV);
    tick();
    ASSERT(V.ok && GC.fails == 0 && fs_unlinks == 0);
    printf("5 not GPU-readable: unseeded, seeded again 10 s later, no failure counted\n");

    /* 6. not in mv_fg / depth_fg: nothing at all */
    session("CUSA08519", "01.32", 0, 0);
    fs_reads = 0; tick(); tick();
    ASSERT(fs_reads == 0 && !V.ok && !Z.ok && logn == 0);
    /* 7. failures outside the game (NP4: depth seeded at 5.11 s in the menu, implausible at 7.31 s) */
    fs_reset(); fs_put(F08519, good);
    session("CUSA08519", "01.32", 1, 1);
    auto_game = 0;                                   /* menu: no scan with >= 16 draws */
    tick();
    ASSERT(V.seeded && Z.seeded && gv_mvfg_seeded() == 1);
    gv_zfg_invalid(Z.gen); tick();                        /* no plausible frame since the seed, no game frame */
    ASSERT(!Z.ok && GC.fails == 0 && fs_writes == 0 && seen("seeded depth target failed the canvas check outside the game"));
    gv_mvfg_invalid(); tick();
    ASSERT(!V.ok && GC.fails == 0 && fs_writes == 0 && gv_mvfg_seeded() == 0);
    sim_now += 5000000u; tick();
    ASSERT(!V.ok && !Z.ok);
    sim_now += 6000000u; tick();                     /* not counted: seeded again after 10 s, not 60 s */
    ASSERT(V.seeded && Z.seeded);
    gv_zfg_invalid(Z.gen); tick();                        /* still the menu */
    ASSERT(GC.fails == 0 && fs_get(F08519) && fs_unlinks == 0);
    sim_now += 11000000u; tick();
    ASSERT(Z.seeded);
    goods(0, 1);                                     /* one plausible frame of this target since the seed */
    gv_zfg_invalid(Z.gen); tick();
    ASSERT(GC.fails == 0 && GC.zfails == 1 && strstr(fs_get(F08519), "fails 0\n"));   /* depthfix: depth apart */
    /* a game scan BEFORE the seed only: not counted; a game scan after the seed: counted without evidence */
    fs_put(F08519, good);
    session("CUSA08519", "01.32", 1, 1);
    auto_game = 0;
    g_gvc_game_n += 5;                               /* game frames seen before the seed */
    tick();
    ASSERT(V.seeded);
    gv_mvfg_invalid(); tick();
    ASSERT(GC.fails == 0 && GC.v_unc == 1);
    sim_now += 11000000u; tick();
    ASSERT(V.seeded);
    g_gvc_game_n++;                                  /* a scan with a game frame after the seed */
    gv_mvfg_invalid(); tick();
    ASSERT(GC.fails == 1 && GC.v_unc == 1 && seen("seeded velocity target failed the canvas check (1 of 2 in a row)"));
    /* review B-G1: a wrong velocity address while the scanner stays blind in the game (no game scan ever, no
       good check): at most 3 not-counted episodes, then they count and the file is dropped */
    fs_put(F08519, good); fs_unlinks = 0;
    session("CUSA08519", "01.32", 1, 0);
    auto_game = 0;
    int seeds = 0, episodes = 0;
    for (int i = 0; i < 400 && fs_get(F08519); i++) {   /* 400 x 1 s */
        tick();
        if (V.ok && V.seeded) { seeds++; gv_mvfg_invalid(); tick(); episodes++; }
        sim_now += 1000000u;
    }
    ASSERT(!fs_get(F08519) && fs_unlinks == 1 && GC.v_unc == 3 && episodes == 5 && seeds == 5);
    ASSERT(seen("not counted (3 of 3 this session") && seen("gvcache dropped " F08519));
    sim_now += 300000000u; tick(); tick();
    ASSERT(!V.ok);                                   /* no seeding after the drop */
    /* the scanner picks a target: not seeded any more */
    fs_put(F08519, good);
    session("CUSA08519", "01.32", 1, 1);
    tick();
    ASSERT(gv_mvfg_seeded() == 1);
    scan_v(AV);                                      /* the same address found by a scan: still the seeded one */
    ASSERT(gv_mvfg_seeded() == 1);
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;   /* the old candidate gone: the scan picks another one */
    scan_v(0x8c5120000ull);
    ASSERT(gv_mvfg_seeded() == 0);
    printf("7 outside the game (no good frame and no game scan since the seed): not counted, seeded again in 10 s, "
           "at most 3 per session (blind scanner + wrong address: 3 + 2 episodes, file dropped); counted with one "
           "good frame or a game scan after the seed; gv_mvfg_seeded\n");
    printf("test_gvcache: all checks passed\n");
    return 0;
}
"""


def main() -> None:
    decls = between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = between("#define PD_DIR", "static const char *pdz_name")
    wide = between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    block = between("// ---- gvcache: IO thread", "// ---- gvcache end")
    funcs = (fn("mk_t_target") + fn("mv_score") + fn("mv_collect") + wide + fn("mvfg_pick") + fn("mvw_target") +
             fn("gv_mvfg_target") + fn("gv_zfg_target") + fn("gv_mvfg_invalid") + fn("gv_zfg_invalid") +
             one_line("gv_mvfg_good") + one_line("gv_zfg_good") + one_line("gv_mvfg_seeded"))
    body = HARNESS + decls + pstruct + funcs + block + MAIN
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / "gvcache.c", OUT / "gvcache.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(SRC), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    print(r.stdout[-6000:] if r.returncode else "\n".join(x for x in r.stdout.splitlines() if not x.startswith("  lg:")))
    if r.stderr:
        print(r.stderr[-3000:])
    assert r.returncode == 0, f"gvcache: exit {r.returncode}"


if __name__ == "__main__":
    main()
