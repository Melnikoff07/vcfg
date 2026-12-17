#!/usr/bin/env python3
"""Regional title families (overlay/title_families.h) in every title comparison of the plugin.

1. Table: ids unique, every family id maps to itself; entries added from user telemetry (identical eboot.bin segment
   layout in crash dumps) are present, CUSA12605 moved to the CUSA11260 family (its exe layout equals CUSA11260's in
   two versions).
2. gv.c flag lists (depth_probe, depth_fg, mv_fg, gv_wide): a CUSA of the same family matches a listed one
   (CUSA03041 <- 'CUSA08519' in mv_fg); a title without a family matches only itself; '*' as before (not for gv_wide).
   mv= pins: +1000 only for the exact title; for a family match only a preference among targets that pass the gate
   on their own (a pinned weak candidate is not taken: normal search).
3. g_mv_profiles: the CUSA08519 profile serves CUSA03041.
4. canvas_live.h: canvas_ring and canvas_10bit lists by family.
5. debug_hooks.h / main.c / bench_capture.h: the family rules (CUSA05571 boot reserve, CUSA11456 boot shave and pbuf,
   CUSA06782, CUSA26967 / CUSA31580, CUSA44372, bench titles) answer for a regional number; the places kept on the exact
   id on purpose (cv_classic_title, CUSA10249, CUSA07820) still do.
6. Titles without a family: every converted place answers exactly as the old strcmp (random CUSA numbers).
"""
import json
import pathlib
import random
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SRC = ROOT / "classic" / "source"
OVL = ROOT / "overlay"
LLVM = pathlib.Path(cfg["llvm_bin"])
OUT = ROOT / "build" / "tests" / "families"
FAM_H = (OVL / "title_families.h").read_text(encoding="utf-8")
GV = (SRC / "gv.c").read_text(encoding="utf-8")
LIVE = (SRC / "canvas_live.h").read_text(encoding="utf-8")
DH = (SRC / "debug_hooks.h").read_text(encoding="utf-8")
MAIN = (SRC / "main.c").read_text(encoding="utf-8")
BENCH = (SRC / "bench_capture.h").read_text(encoding="utf-8")


def fn(text: str, name: str) -> str:
    m = re.search(r"^[^\n;]*\b" + name + r"\([^)]*\)[^\n{;]*\n\{", text, re.M)   # attributes / trailing comment
    assert m, f"{name} not found"
    pos = text.index("{", m.start())
    depth, end = 1, pos + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[m.start():end] + "\n"


def between(text: str, start: str, end: str) -> str:
    s = text.find(start)
    assert s >= 0, start
    e = text.find(end, s)
    assert e > s, end
    return text[s:e]


def run_c(name: str, body: str) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src, bc = OUT / f"{name}.c", OUT / f"{name}.bc"
    src.write_text(body, encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w",
                    "-I", str(SRC), "-I", str(OVL), "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True, text=True)
    if r.returncode:
        print(r.stdout[-3000:], r.stderr[-3000:])
        raise SystemExit(f"{name}: exit {r.returncode}")
    return r.stdout


ADDED = {   # id -> family, from E:\ngfg\work\gvrelax\_scratch\fam2.out (eboot.bin seg0/seg1 equal in crash dumps)
    "CUSA03448": "CUSA02962", "CUSA34386": "CUSA34384", "CUSA32834": "CUSA32836", "CUSA32837": "CUSA32836",
    "CUSA03952": "CUSA04841", "CUSA24705": "CUSA28561", "CUSA00010": "CUSA00009", "CUSA16579": "CUSA16734",
    "CUSA17776": "CUSA17722", "CUSA20177": "CUSA17722", "CUSA15081": "CUSA15090", "CUSA18536": "CUSA18534",
    "CUSA15027": "CUSA09171", "CUSA02819": "CUSA02902", "CUSA01111": "CUSA01004", "CUSA16972": "CUSA11456",
    "CUSA12584": "CUSA12555", "CUSA12605": "CUSA11260",
}


def table():
    rows = re.findall(r'\{ "(CUSA\d{5})", "(CUSA\d{5})" \}', FAM_H)
    ids = [a for a, _ in rows]
    assert len(ids) == len(set(ids)), [i for i in ids if ids.count(i) > 1]
    fam = dict(rows)
    for f in set(fam.values()):
        assert fam.get(f) == f, f"family {f} must map to itself"
    for a, f in ADDED.items():
        assert fam.get(a) == f, f"{a}: {fam.get(a)} (want {f})"
    assert fam["CUSA03041"] == "CUSA08519" and fam["CUSA00419"] == "CUSA00411"
    print(f"family table: {len(ids)} ids, {len(set(fam.values()))} families, {len(ADDED)} added / corrected entries")
    return fam


HARN = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "title_families.h"
extern int printf(const char *, ...);
extern int _snprintf(char *, size_t, const char *, ...);
#define snprintf _snprintf
extern size_t strlen(const char *);
extern void exit(int);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
"""

GV_MAIN = HARN + r"""
#include "pm4scan.h"
#define GV_DIR "/data/bb_probe"
static void klog(const char *f, ...) { (void)f; }
static void lg(const char *f, ...) { (void)f; }
static uint64_t sim_now = 1000000u;
static uint64_t sceKernelGetProcessTime(void) { return sim_now; }
static const char *g_file = "";
static int g_has_file = 0;
static int sceKernelOpen(const char *p, int f, int m) { (void)p; (void)f; (void)m; return g_has_file ? 3 : -1; }
static long sceKernelRead(int fd, void *b, size_t n) { (void)fd; size_t l = strlen(g_file); if (l > n) l = n; memcpy(b, g_file, l); return (long)l; }
static int sceKernelClose(int fd) { (void)fd; return 0; }
const char *pm4_num_name(uint32_t num) { (void)num; return "num"; }
int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *t, uint32_t *p) { (void)r; (void)t; (void)p; return 0; }
static char g_title[16] = "CUSA00000";
static uint32_t g_dw = 1920, g_dh = 1080;
static pm4_frame_t g_scan;
#include "gvwide.c"
@@DECLS@@
@@PSTRUCT@@
@@FUNCS@@
static int lst(const char *title, const char *file, int star, int *fam_only)
{
    strcpy(g_title, title); g_file = file; g_has_file = 1; g_mv_npin = 0;
    int mv = 0;
    return list_has_title(GV_DIR "/x", NULL, &mv, star, fam_only);
}
static pm4_rt_t tgt(uint64_t base, uint32_t flags, uint32_t draws)
{
    pm4_rt_t r; memset(&r, 0, sizeof(r));
    r.base = base; r.d.fmt = 5; r.d.num = 7; r.d.pitch = 1920; r.d.alloc_h = 1088; r.d.tile = 14; r.w = 1920; r.h = 1080;
    r.draws = draws; r.zdraws = draws; r.flags = flags; r.slot_mask = 1;
    return r;
}
static void pick(const pm4_rt_t *rt, uint32_t n)
{
    memset((void *)&V, 0, sizeof(V)); memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0; memset(g_mvban, 0, sizeof(g_mvban));
    g_mvfg = 1;
    g_scan.nrt = n;
    for (uint32_t i = 0; i < n; i++) g_scan.rt[i] = rt[i];
    P.scans++;
    mv_collect(&g_scan);
    mvfg_pick();
}
int main(void)
{
    int fo = -1;
    /* the owner's example: CUSA08519 in mv_fg works for CUSA03041 */
    ASSERT(lst("CUSA03041", "CUSA08519 mv=08c2610000", 1, &fo) == 1 && fo == 1 && g_mv_npin == 1);   /* gv_probe_load: hint */
    ASSERT(lst("CUSA08519", "CUSA08519 mv=08c2610000", 1, &fo) == 1 && fo == 0);
    ASSERT(lst("CUSA00419", "CUSA00411", 1, &fo) == 1 && fo == 1);
    ASSERT(lst("CUSA03041", "CUSA05571 CUSA13323", 1, &fo) == 0);
    ASSERT(lst("CUSA03041", "CUSA03041", 1, &fo) == 1 && fo == 0);
    ASSERT(lst("CUSA03041", "*", 1, &fo) == 1 && fo == 0 && lst("CUSA03041", "*", 0, &fo) == 0);
    ASSERT(lst("CUSA99999", "CUSA08519 CUSA99998", 1, &fo) == 0 && lst("CUSA99999", "CUSA99999", 1, &fo) == 1);
    g_has_file = 0;
    ASSERT(list_has_title(GV_DIR "/x", NULL, NULL, 1, &fo) == -1);
    /* profiles */
    const char *note = 0;
    strcpy(g_title, "CUSA03041");
    ASSERT(mv_profile_scale(&note) == 1.0f && note && strstr(note, "16_16 FLOAT, display px") != 0);
    strcpy(g_title, "CUSA99999");
    mv_profile_scale(&note);
    ASSERT(strstr(note, "no measured profile") != 0);
    /* pins: exact title -> +1000 (a weak pinned candidate is taken, as on the console for CUSA08519) */
    const uint64_t A = 0x8c2610000ull, B = 0x8d0000000ull;
    pm4_rt_t weak = tgt(A, 0x401u, 524), other = tgt(B, 0x501u, 524);
    lst("CUSA08519", "CUSA08519 mv=8c2610000", 1, &fo); g_mv_pin_hint = fo;
    pick(&weak, 1);
    ASSERT(V.ok && V.addr == A);
    /* family title: the pin is a hint only: the weak pinned candidate (score 80) is not taken ... */
    lst("CUSA03041", "CUSA08519 mv=8c2610000", 1, &fo); g_mv_pin_hint = fo;
    pick(&weak, 1);
    ASSERT(!V.ok);
    /* ... a normal one is (normal search), and among equal ones the pinned address is preferred */
    pm4_rt_t two[2] = { other, tgt(A, 0x501u, 524) };
    pick(two, 2);
    ASSERT(V.ok && V.addr == A);
    pick(&other, 1);
    ASSERT(V.ok && V.addr == B);
    printf("gv.c: lists, profiles, pins by family passed\n");
    return 0;
}
"""


def part_gv():
    decls = between(GV, "#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = between(GV, "#define PD_DIR", "static const char *pdz_name")
    funcs = (between(GV, "static int list_has_title(", "// the classic profile of the title (state accepted, 16_16) into g_gvwc") +
             fn(GV, "mv_score") + fn(GV, "mv_collect") +
             between(GV, "// ---- gv_wide: IO thread", "// ---- gv_wide end") + fn(GV, "mvfg_pick"))
    vn = ("#include \"vnotify.h\"   /* work-notify: gv.c queues events */\n"
          "void vn_event(uint32_t k, uint32_t a, uint32_t b) { (void)k; (void)a; (void)b; }\n")
    body = GV_MAIN.replace("@@DECLS@@", vn + decls).replace("@@PSTRUCT@@", pstruct).replace("@@FUNCS@@", funcs)
    print(run_c("fam_gv", body).strip())


LIVE_MAIN = HARN + r"""
typedef struct { int d; } FILE;
static const char *ring_file = 0;
static FILE fdummy;
static FILE *fopen(const char *p, const char *m) { (void)p; (void)m; return ring_file ? &fdummy : 0; }
static size_t fread(void *b, size_t s, size_t n, FILE *f) { (void)s; (void)f; size_t l = strlen(ring_file); if (l > n) l = n; memcpy(b, ring_file, l); return l; }
static int fclose(FILE *f) { (void)f; return 0; }
static char g_title_id[16] = "UNKNOWN";
@@FUNCS@@
int main(void)
{
    strcpy(g_title_id, "CUSA28863");  ring_file = "CUSA18723";          ASSERT(canvas_ring_listed());   /* family 18723 */
    strcpy(g_title_id, "CUSA18723");  ring_file = "CUSA18723";          ASSERT(canvas_ring_listed());
    strcpy(g_title_id, "CUSA28863");  ring_file = "CUSA05571, CUSA187231"; ASSERT(!canvas_ring_listed());
    strcpy(g_title_id, "CUSA99999");  ring_file = "CUSA18723 CUSA99999"; ASSERT(canvas_ring_listed());
    strcpy(g_title_id, "CUSA99998");  ring_file = "CUSA18723 CUSA99999"; ASSERT(!canvas_ring_listed());
    ring_file = 0; ASSERT(!canvas_ring_listed());
    ASSERT(cv_10bit_decide("CUSA10249", "CUSA07820") == 1);                /* family 04529 */
    ASSERT(cv_10bit_decide("CUSA10249", "CUSA10249") == 1);
    ASSERT(cv_10bit_decide("CUSA10249", "CUSA99999") == 0);
    ASSERT(cv_10bit_decide("*", "CUSA99999") == 1 && cv_10bit_decide("0", "CUSA07820") == 0 && cv_10bit_decide("", "CUSA1") == 1);
    ASSERT(cv_10bit_decide(0, "CUSA07820") == 0);
    printf("canvas_live.h: canvas_ring and canvas_10bit by family passed\n");
    return 0;
}
"""


def part_live():
    funcs = (fn(LIVE, "canvas_ring_listed") +
             between(LIVE, "static int __attribute__((unused)) cv_10bit_decide(", "\n}\n") + "\n}\n")
    pre = between(LIVE, "/* canvas_ring / canvas_10bit lists", "*/") + "*/\n" if "/* canvas_ring / canvas_10bit lists" in LIVE else ""
    helper = between(LIVE, "static int cv_title_token(", "\n}\n") + "\n}\n"
    print(run_c("fam_live", LIVE_MAIN.replace("@@FUNCS@@", pre + helper + funcs)).strip())


RULES_MAIN = HARN + r"""
static char g_title_id[16] = "UNKNOWN";
static int g_canvas_mode = 1;
@@FUNCS@@
static void set(const char *t) { strcpy(g_title_id, t); }
int main(void)
{
    set("CUSA05725"); ASSERT(cv_boot_reserve_title());          /* family CUSA05571 */
    set("CUSA05571"); ASSERT(cv_boot_reserve_title());
    set("CUSA03041"); ASSERT(!cv_boot_reserve_title());
    set("CUSA06782"); ASSERT(is_cusa06782());
    /* kept exact on purpose (debug_hooks.h comment): the rest of the CUSA11456 / CUSA04529 family is not classic */
    set("CUSA13323"); ASSERT(cv_classic_title());
    set("CUSA11456"); ASSERT(!cv_classic_title());
    set("CUSA10249"); ASSERT(cv_classic_title());
    set("CUSA07820"); ASSERT(!cv_classic_title());
    printf("debug_hooks.h: family rules and the exact-id ones passed\n");
    return 0;
}
"""


def part_rules():
    funcs = fn(DH, "cv_boot_reserve_title") + fn(DH, "cv_classic_title") + fn(DH, "is_cusa06782")
    print(run_c("fam_rules", RULES_MAIN.replace("@@FUNCS@@", funcs)).strip())
    # places converted to the family (text): no exact compare of these ids left, the family test instead
    pbuf = fn(MAIN, "alloc_pbuf_history")
    assert 'VCFG_TITLE_IS(g_title_id, "CUSA11456")' in pbuf and 'VCFG_TITLE_IS(g_title_id, "CUSA44372")' in pbuf, "pbuf"
    assert 'VCFG_TITLE_IS(g_title_id, "CUSA06782")' in MAIN and 'strcmp(g_title_id, "CUSA06782")' not in MAIN, "main 06782"
    for t in ("CUSA06782", "CUSA26967", "CUSA31580", "CUSA11456", "CUSA05571"):
        assert f'strcmp(g_title_id, "{t}")' not in DH, f"debug_hooks.h still compares {t} exactly"
    for t in ("CUSA03041", "CUSA05571", "CUSA08519", "CUSA00557", "CUSA09171"):
        assert f'strcmp(g_title_id, "{t}")' not in BENCH, f"bench_capture.h {t}"
    assert 'VCFG_TITLE_IS(g_title_id, "CUSA08519")' in BENCH
    # kept exact on purpose: listed in the report with the reason
    assert 'strcmp(g_title_id, "CUSA13323") == 0 || strcmp(g_title_id, "CUSA10249") == 0' in fn(DH, "cv_classic_title")
    assert MAIN.count('strcmp(g_title_id, "CUSA07820") == 0') == 2 and MAIN.count('strcmp(g_title_id, "CUSA10249") == 0') == 2
    print("main.c / debug_hooks.h / bench_capture.h: converted places use the family, exact ones are the listed ones")


NOFAM_MAIN = HARN + r"""
int main(void)
{
    /* titles without a family: the family of an id is the id itself, so every converted compare is the old strcmp */
    static const char *ids[] = { @@IDS@@ };
    for (unsigned i = 0; i < sizeof(ids) / sizeof(ids[0]); i++) {
        ASSERT(!strcmp(vcfg_title_family(ids[i]), ids[i]));
        for (unsigned j = 0; j < sizeof(ids) / sizeof(ids[0]); j++)
            ASSERT(vcfg_in_family(ids[i], ids[j]) == (strcmp(ids[i], ids[j]) == 0));
    }
    printf("titles without a family: %u random ids compare exactly\n", (unsigned)(sizeof(ids) / sizeof(ids[0])));
    return 0;
}
"""


def part_nofam(fam):
    rnd = random.Random(7)
    ids = []
    while len(ids) < 40:
        c = "CUSA%05d" % rnd.randrange(1, 99999)
        if c not in fam and c not in ids:
            ids.append(c)
    print(run_c("fam_none", NOFAM_MAIN.replace("@@IDS@@", ", ".join(f'"{i}"' for i in ids))).strip())


def main():
    fam = table()
    part_nofam(fam)
    part_gv()
    part_live()
    part_rules()
    print("test_title_families: all checks passed")


if __name__ == "__main__":
    main()
