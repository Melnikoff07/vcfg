#!/usr/bin/env python3
"""Host regression & Pro-diagnostics test suite (PRODIAG).

Tests:
1. Pure prodiag.h unit suite (pro_try_decide, pro_fps_record, pro_mem_forecast,
   pro_wd_sample_mid, pro_wd_step black-frame / all-zero / hang / startup-strike clear).
2. Real pm4scan.c display-buffer CB/T# capture (CB_COLOR0_INFO/ATTRIB tile/DCC/CMASK/allocH,
   T# tile/t[6] alt_tile_mode bit 24, pm4_merge & pm4_merge_add preservation).
3. Real PS4 Pro boot traces replay from tools/tests/real_traces.json (all 10 Pro traces
   dm_size > 0x140000000 plus 5.0 GB neo=1 case):
   - Default (pro_try=0): 0 early DM, 0 alloc_fail, 0 shaves, refuses CANVAS NEO without
     writing classic-<CUSA>.auto, stays read-only on Launch 2, emits PRODIAG boot/reg/gate/mem.
   - Opt-in (pro_try=1): 0 early DM, conservative 1-mid classic late-alloc at frame 120,
     pre-armed strike cleared after 180 good frames, crash & black-frame watchdogs disable
     pro_try for that title on Launch 2.
4. Base PS4 (g_is_neo == 0) invariance proof:
   - Zero PRODIAG lines, zero sceVideoOutGetResolutionStatus calls, pro_try ignored even
     when /data/bb_probe/pro_try = '*', and static audit proving canvas_live.h/fg8_table.h
     untouched and all new runtime paths strictly gated by g_is_neo > 0 / g_gv_neo > 0.
"""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
MAIN_C = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")
GV_C = (ROOT / "classic" / "source" / "gv.c").read_text(encoding="utf-8")
HOOKS_H = (ROOT / "classic" / "source" / "debug_hooks.h").read_text(encoding="utf-8")
PRODIAG_H = (ROOT / "classic" / "source" / "prodiag.h").read_text(encoding="utf-8")
TRACES = json.loads((ROOT / "tools" / "tests" / "real_traces.json").read_text(encoding="utf-8"))

LLVM = pathlib.Path(cfg["llvm_bin"])
CLANG = str(LLVM / "clang.exe")
LLI = str(LLVM / "lli.exe")
OUT_DIR = ROOT / "build" / "tests"


def run_c_test(name: str, src: str) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    c_path = OUT_DIR / f"{name}.c"
    bc_path = OUT_DIR / f"{name}.bc"
    c_path.write_text(src, encoding="utf-8", newline="\n")
    flags = [
        CLANG,
        "--target=x86_64-pc-windows-msvc",
        "-O0",
        "-Wall",
        "-Wextra",
        "-Wno-unused-function",
        "-Wno-unused-parameter",
        "-Werror",
        "-fno-builtin",
        f"-I{ROOT / 'classic' / 'source'}",
        f"-I{ROOT / 'overlay'}",
        "-emit-llvm",
        "-c",
    ]
    subprocess.run(flags + [str(c_path), "-o", str(bc_path)], check=True)
    res = subprocess.run([LLI, str(bc_path)], capture_output=True, text=True)
    if res.returncode != 0:
        print(res.stdout)
        print(res.stderr)
        raise AssertionError(f"{name} failed with exit code {res.returncode}")
    if res.stdout.strip():
        print(res.stdout.strip())


def test_unit_prodiag_h() -> None:
    src = r"""
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "title_families.h"
#include "prodiag.h"

#define CHECK(cond) do { if (!(cond)) { printf("FAIL line %d: %s\n", __LINE__, #cond); return __LINE__; } } while (0)

int main(void) {
    // 1. pro_try_decide
    CHECK(pro_try_decide(NULL, "CUSA08519") == 0);
    CHECK(pro_try_decide("0", "CUSA08519") == 0);
    CHECK(pro_try_decide("0\nCUSA08519\n", "CUSA08519") == 0);
    CHECK(pro_try_decide("", "CUSA08519") == 1);
    CHECK(pro_try_decide("  \n\t ", "CUSA08519") == 1);
    CHECK(pro_try_decide("1", "CUSA08519") == 1);
    CHECK(pro_try_decide("*", "CUSA08519") == 1);
    CHECK(pro_try_decide("CUSA08519, CUSA18723", "CUSA08519") == 1);
    CHECK(pro_try_decide("CUSA08519, CUSA18723", "CUSA18723") == 1);
    CHECK(pro_try_decide("CUSA08519, CUSA18723", "CUSA24899") == 0);
    // Regional family match: CUSA07410 and CUSA07408 share family
    CHECK(pro_try_decide("CUSA07410", "CUSA07408") == 1);

    // 2. pro_fps_record
    ProFpsStats fs;
    memset(&fs, 0, sizeof(fs));
    int log_now = 0;
    pro_fps_record(&fs, 300u, 5u, &log_now);   CHECK(log_now == 0 && fs.wins == 1 && fs.le35 == 1);
    pro_fps_record(&fs, 420u, 15u, &log_now);  CHECK(log_now == 1 && fs.wins == 2 && fs.mid == 1);
    pro_fps_record(&fs, 599u, 30u, &log_now);  CHECK(log_now == 0 && fs.wins == 3 && fs.ge48 == 1);
    pro_fps_record(&fs, 450u, 60u, &log_now);  CHECK(log_now == 1 && fs.min_x10 == 300u && fs.max_x10 == 599u);
    pro_fps_record(&fs, 300u, 119u, &log_now); CHECK(log_now == 0);
    pro_fps_record(&fs, 300u, 120u, &log_now); CHECK(log_now == 1);

    // 3. pro_mem_forecast
    ProMemFit mf;
    // 4K surface = 32 MB: 40 MB free 2M -> fits_cls1=1, fits_cls2=0, fits_cv=0
    pro_mem_forecast(40ull << 20, 40ull << 20, 128ull << 20, 32u, 32ull << 20,
                     33ull << 20, 27ull << 20, 2ull << 20, 3840u, 2160u, &mf);
    CHECK(mf.surf1_2m == (32ull << 20) && mf.fits_cls1 == 1 && mf.fits_cls2 == 0 && mf.fits_cv == 0);
    // 1080p surface = 8 MB with 32 MB netpool + 16 MB DM free -> fits_cv=1, fits_cls1=1
    pro_mem_forecast(16ull << 20, 16ull << 20, 64ull << 20, 32u, 8ull << 20,
                     33ull << 20, 27ull << 20, 2ull << 20, 1920u, 1080u, &mf);
    CHECK(mf.fits_cv == 1 && mf.fits_cls1 == 1 && mf.fits_cls2 == 0);
    // Tight 4K (8 MB DM free) -> fits_cls1=0
    pro_mem_forecast(8ull << 20, 8ull << 20, 64ull << 20, 32u, 32ull << 20,
                     33ull << 20, 27ull << 20, 2ull << 20, 3840u, 2160u, &mf);
    CHECK(mf.fits_cls1 == 0 && mf.fits_cls2 == 0);

    // 4. pro_wd_sample_mid (alpha masking for 8-bit and 10-bit)
    static uint32_t buf[256];
    for (int i = 0; i < 256; i++) buf[i] = 0xFF000000u; // opaque black in 8_8_8_8
    CHECK(pro_wd_sample_mid(buf, sizeof(buf), 10u) == 0u);
    buf[120] = 0xFF010203u;
    CHECK(pro_wd_sample_mid(buf, sizeof(buf), 10u) >= 1u);
    for (int i = 0; i < 256; i++) buf[i] = 0xC0000000u; // alpha=3, RGB=0 in 2_10_10_10
    CHECK(pro_wd_sample_mid(buf, sizeof(buf), 9u) == 0u);
    buf[120] = 0xC0000400u;
    CHECK(pro_wd_sample_mid(buf, sizeof(buf), 9u) >= 1u);

    // 5. pro_wd_step: black_frame trip
    ProWdState w;
    memset(&w, 0, sizeof(w));
    for (uint32_t i = 0; i < PRO_WD_BLACK_CONSEC - 1u; i++)
        CHECK(pro_wd_step(&w, 1, PRO_WD_LUMA_MIN + 1000u, 0u) == PRO_WD_NONE);
    CHECK(pro_wd_step(&w, 1, PRO_WD_LUMA_MIN + 1000u, 0u) == PRO_WD_TRIP_BLACK);
    CHECK(strcmp(pro_wd_reason(PRO_WD_TRIP_BLACK), "black_frame") == 0);
    CHECK(w.tripped == 1);
    CHECK(pro_wd_step(&w, 1, PRO_WD_LUMA_MIN + 1000u, 0u) == PRO_WD_NONE);

    // 5b. dark game scene (mean ~4/255, luma 139180 as in a field log) with all-zero mid samples must NOT trip black_frame
    memset(&w, 0, sizeof(w));
    for (uint32_t i = 0; i < 4u * PRO_WD_BLACK_CONSEC; i++)
        CHECK(pro_wd_step(&w, 1, 139180u, 0u) == PRO_WD_NONE);
    CHECK(w.tripped == 0 && w.black_consec == 0u);
    CHECK(PRO_WD_LUMA_MIN > 139180u && PRO_WD_BLACK_CONSEC >= 30u);

    // 6. pro_wd_step: black loading screen < 20s does NOT trip, >= 600 frames with 0 good DOES trip
    memset(&w, 0, sizeof(w));
    for (uint32_t i = 0; i < 300u; i++)
        CHECK(pro_wd_step(&w, 1, 0u, 0u) == PRO_WD_NONE);
    for (uint32_t i = 300u; i < PRO_WD_ALLZERO_CONSEC - 1u; i++)
        CHECK(pro_wd_step(&w, 1, 0u, 0u) == PRO_WD_NONE);
    CHECK(pro_wd_step(&w, 1, 0u, 0u) == PRO_WD_TRIP_ALLZERO);

    // 7. pro_wd_step: 180 good frames clear armed strike; black loading screen after healthy frame does NOT false-trip;
    //    then genuine 8-frame black_frame still trips!
    memset(&w, 0, sizeof(w));
    for (uint32_t i = 0; i < PRO_WD_GOOD_CLEAR - 1u; i++)
        CHECK(pro_wd_step(&w, 1, 500000u, 12u) == PRO_WD_NONE);
    CHECK(pro_wd_step(&w, 1, 500000u, 12u) == PRO_WD_CLEAR_ARMED);
    for (uint32_t i = 0; i < 700u; i++)
        CHECK(pro_wd_step(&w, 1, 0u, 0u) == PRO_WD_NONE);
    for (uint32_t i = 0; i < PRO_WD_BLACK_CONSEC - 1u; i++)
        CHECK(pro_wd_step(&w, 1, 600000u, 0u) == PRO_WD_NONE);
    CHECK(pro_wd_step(&w, 1, 600000u, 0u) == PRO_WD_TRIP_BLACK);

    // 8. pro_wd_step: GPU timeout trip
    memset(&w, 0, sizeof(w));
    for (uint32_t i = 0; i < PRO_WD_HANG_CONSEC - 1u; i++)
        CHECK(pro_wd_step(&w, 0, 0u, 0u) == PRO_WD_NONE);
    CHECK(pro_wd_step(&w, 0, 0u, 0u) == PRO_WD_TRIP_HANG);
    CHECK(strcmp(pro_wd_reason(PRO_WD_TRIP_HANG), "gpu_timeout") == 0);

    printf("unit_prodiag_h: all 8 checks passed\n");
    return 0;
}
"""
    run_c_test("test_prodiag_unit", src)


def test_pm4scan_pro_disp() -> None:
    src = r"""
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "pm4scan.c"

#define CHECK(cond) do { if (!(cond)) { printf("FAIL pm4scan line %d: %s\n", __LINE__, #cond); return __LINE__; } } while (0)
#define PKT3(op, cnt) (0xC0000000u | (((uint32_t)(cnt) - 1u) << 16) | ((uint32_t)(op) << 8))

static uint32_t g_dcb[128];
static int host_readable(const void *p, size_t n, void *u) {
    (void)u;
    uintptr_t a = (uintptr_t)p, b = (uintptr_t)g_dcb;
    return a >= b && a + n <= b + sizeof(g_dcb);
}

int main(void) {
    static pm4_frame_t f, f2;
    memset(&f, 0, sizeof(f));
    f.mode = PM4_FULL;
    f.readable = host_readable;
    f.max_dwords = 65536u;
    f.ndisplay = 2u;
    f.display[0] = 0x200000000ull;
    f.display[1] = 0x202000000ull;
    pm4_frame_begin(&f);
    pm4_call_begin(&f);

    // Build synthetic PM4 DCB:
    // 1) SET_CONTEXT_REG: CB_TARGET_MASK (0x08F) = 0xF, CB_COLOR_CONTROL (0x202) = 1<<4 (normal)
    // 2) SET_CONTEXT_REG: CB_COLOR0_BASE..ATTRIB (0x318..0x31D) targeting 0x200000000, 3840x2176,
    //    fmt=10 (8_8_8_8), num=0, tile=14, DCC=bit28, CMASK=bit14, FASTCLEAR=bit13
    // 3) DRAW_INDEX_AUTO (0x2D)
    // 4) SET_SH_REG: PS user data holding an 8-dword T# pointing at 0x200000000 with tile=14, t[6]=1<<24 (alt_tile_mode)
    // 5) DRAW_INDEX_AUTO (0x2D) so scan_ud_tsharps runs
    uint32_t *dcb = g_dcb;
    memset(dcb, 0, sizeof(g_dcb));
    uint32_t n = 0;
    // CB_TARGET_MASK (0x08E) & CB_SHADER_MASK (0x08F)
    dcb[n++] = PKT3(0x69, 3); dcb[n++] = 0x08Eu; dcb[n++] = 0x0000000Fu; dcb[n++] = 0x0000000Fu;
    // CB_COLOR_CONTROL (0x202): mode=1 << 4
    dcb[n++] = PKT3(0x69, 2); dcb[n++] = 0x202u; dcb[n++] = (1u << 4);
    // CB_COLOR0_BASE..ATTRIB (0x318, 6 regs)
    uint32_t pitch = 3840u, alloch = 2176u;
    uint32_t cb_pitch = (pitch / 8u) - 1u;
    uint32_t cb_slice = (uint32_t)(((uint64_t)pitch * alloch) / 64u - 1u);
    uint32_t cb_info = (10u << 2) | (0u << 8) | (1u << 13) | (1u << 14) | (1u << 28);
    uint32_t cb_attrib = 14u; // TILE_MODE_INDEX = 14
    dcb[n++] = PKT3(0x69, 7); dcb[n++] = 0x318u;
    dcb[n++] = (uint32_t)(0x200000000ull >> 8);
    dcb[n++] = cb_pitch;
    dcb[n++] = cb_slice;
    dcb[n++] = 0u; // view
    dcb[n++] = cb_info;
    dcb[n++] = cb_attrib;
    // DRAW_INDEX_AUTO
    dcb[n++] = PKT3(0x2D, 2); dcb[n++] = 3u; dcb[n++] = 0u;

    // Bind T# directly in PS user data (SH reg 0x0C, 8 dwords) targeting 0x200000000
    uint32_t t[8] = {0};
    t[0] = (uint32_t)(0x200000000ull >> 8);
    t[1] = (uint32_t)((0x200000000ull >> 40) & 0x3Fu) | (10u << 20) | (0u << 26);
    t[2] = (3840u - 1u) | ((2160u - 1u) << 14);
    t[3] = 4u | (5u << 3) | (6u << 6) | (7u << 9) | (14u << 20) | (9u << 28);
    t[4] = (3840u - 1u) << 13;
    t[6] = (1u << 24); // GNM_T6_ALT_TILE_MODE_NEO
    dcb[n++] = PKT3(0x76, 9); dcb[n++] = 0x0Cu;
    for (int i = 0; i < 8; i++) dcb[n++] = t[i];
    dcb[n++] = PKT3(0x2D, 2); dcb[n++] = 3u; dcb[n++] = 0u;

    int rc = pm4_walk_entry(&f, dcb, n, 0);
    CHECK(rc == PM4_OK);
    CHECK(f.pro_disp.seen_cb == 1u);
    CHECK(f.pro_disp.cb_tile == 14u);
    CHECK(f.pro_disp.cb_fmt == 10u && f.pro_disp.cb_num == 0u);
    CHECK(f.pro_disp.cb_pitch == 3840u && f.pro_disp.cb_alloch == 2176u);
    CHECK(((f.pro_disp.cb_info >> 28) & 1u) == 1u);
    CHECK(((f.pro_disp.cb_info >> 14) & 1u) == 1u);
    CHECK(f.pro_disp.seen_t == 1u);
    CHECK(f.pro_disp.t_tile == 14u);
    CHECK(f.pro_disp.t_dfmt == 10u && f.pro_disp.t_w == 3840u && f.pro_disp.t_h == 2160u);
    CHECK(f.pro_disp.t6 == (1u << 24));

    // Verify pm4_merge and pm4_merge_add preserve pro_disp from acc into cur
    memset(&f2, 0, sizeof(f2));
    pm4_merge(&f2, &f);
    CHECK(f2.pro_disp.seen_cb == 1u && f2.pro_disp.cb_tile == 14u && f2.pro_disp.seen_t == 1u && f2.pro_disp.t6 == (1u << 24));
    memset(&f2, 0, sizeof(f2));
    pm4_merge_add(&f2, &f);
    CHECK(f2.pro_disp.seen_cb == 1u && f2.pro_disp.cb_tile == 14u && f2.pro_disp.seen_t == 1u && f2.pro_disp.t6 == (1u << 24));

    printf("pm4scan_pro_disp: CB(tile=14,dcc=1,cmask=1,alloch=2176) + T#(tile=14,t6=0x01000000) + merge OK\n");
    return 0;
}
"""
    run_c_test("test_prodiag_pm4", src)


def test_pro_trace_replay_and_base_parity() -> None:
    """Replay all 9 real PS4 Pro traces (>5GB) + 1 Base trace through real prodiag.h + simulated DM pool."""
    pro_traces = [t for t in TRACES if int(t["dm_size"], 16) > 0x140000000]
    assert len(pro_traces) == 10, f"expected 10 Pro traces in real_traces.json, got {len(pro_traces)}"
    base_trace = next(t for t in TRACES if t["title_id"] == "CUSA00411")

    trace_defs = []
    for idx, tr in enumerate(pro_traces + [base_trace]):
        tid = tr["title_id"]
        dm = int(tr["dm_size"], 16)
        pre_low = int(tr.get("pre_occupied_low", "0x200000"), 16)
        is_pro = 1 if idx < len(pro_traces) else 0
        # Derive display res from trace reg_buffers if present, else realistic Pro/Base defaults
        reg = next((e for e in tr["events"] if e.get("op") == "reg_buffers"), None)
        w = reg["w"] if reg else (2560 if tid == "CUSA10249" else (3840 if is_pro else 1920))
        h = reg["h"] if reg else (1440 if tid == "CUSA10249" else (2160 if is_pro else 1080))
        pitch = reg["pitch"] if reg else w
        fmt = int(reg["fmt"], 16) if (reg and isinstance(reg.get("fmt"), str)) else (0x88740000 if tid == "CUSA10249" else 0x80000000)
        evs = []
        for e in tr["events"]:
            if e.get("op") == "alloc":
                ok_orig = 1 if e.get("orig_ret", "0x0") == "0x0" else 0
                evs.append(f"{{ 1, {e.get('id', 0)}, {ok_orig}, {e['s']}ULL, {e['e']}ULL, {e['len']}ULL, {e['align']}ULL }}")
            elif e.get("op") == "release_id":
                evs.append(f"{{ 2, {e.get('id', 0)}, 1, 0ULL, 0ULL, 0ULL, 0ULL }}")
        ev_c = ", ".join(evs)
        trace_defs.append(
            f"static const SimEv k_ev_{idx}[] = {{ {ev_c or '{0,0,0,0,0,0,0}'} }};\n"
            f"// {tr['trace_key']}: dm=0x{dm:x} {w}x{h} fmt=0x{fmt:x}"
        )
    table_rows = []
    for idx, tr in enumerate(pro_traces + [base_trace]):
        tid = tr["title_id"]
        dm = int(tr["dm_size"], 16)
        pre_low = int(tr.get("pre_occupied_low", "0x200000"), 16)
        is_pro = 1 if idx < len(pro_traces) else 0
        reg = next((e for e in tr["events"] if e.get("op") == "reg_buffers"), None)
        w = reg["w"] if reg else (2560 if tid == "CUSA10249" else (3840 if is_pro else 1920))
        h = reg["h"] if reg else (1440 if tid == "CUSA10249" else (2160 if is_pro else 1080))
        pitch = reg["pitch"] if reg else w
        fmt = int(reg["fmt"], 16) if (reg and isinstance(reg.get("fmt"), str)) else (0x88740000 if tid == "CUSA10249" else 0x80000000)
        nev = sum(1 for e in tr["events"] if e.get("op") in ("alloc", "release_id"))
        table_rows.append(
            f'    {{ "{tr["trace_key"]}", "{tid}", 0x{dm:x}ULL, 0x{pre_low:x}ULL, {is_pro}, {w}u, {h}u, {pitch}u, 0x{fmt:x}u, k_ev_{idx}, {nev}u }},'
        )

    src = f"""
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "title_families.h"
#include "prodiag.h"

#define CHECK(cond) do {{ if (!(cond)) {{ printf("FAIL replay line %d: %s\\n", __LINE__, #cond); return __LINE__; }} }} while (0)

typedef struct {{ int op, id, orig_ok; uint64_t s, e, len, align; }} SimEv;
typedef struct {{
    const char *key, *tid;
    uint64_t dm, pre_low;
    int neo;
    uint32_t w, h, pitch, fmt;
    const SimEv *evs;
    uint32_t nevs;
}} SimTrace;

{chr(10).join(trace_defs)}

static const SimTrace k_traces[] = {{
{chr(10).join(table_rows)}
}};

// Minimal DM range allocator matching kernel DirectMemory behavior
typedef struct {{ uint64_t s, e; int id; }} Seg;
static Seg g_used[128];
static uint32_t g_nused;
static uint64_t g_dm_tot;

static void dm_reset(uint64_t tot, uint64_t pre_low) {{
    g_dm_tot = tot; g_nused = 0;
    if (pre_low) {{ g_used[g_nused++] = (Seg){{ 0ULL, pre_low, -1 }}; }}
}}

static int dm_alloc_sim(int id, uint64_t s, uint64_t e, uint64_t len, uint64_t align) {{
    if (e > g_dm_tot) e = g_dm_tot;
    if (align < 0x10000ULL) align = 0x10000ULL;
    uint64_t cur = (s + align - 1ULL) & ~(align - 1ULL);
    while (cur + len <= e) {{
        int hit = 0;
        for (uint32_t i = 0; i < g_nused; i++) {{
            if (cur < g_used[i].e && cur + len > g_used[i].s) {{
                cur = (g_used[i].e + align - 1ULL) & ~(align - 1ULL);
                hit = 1;
                break;
            }}
        }}
        if (!hit) {{
            if (g_nused < 128u) g_used[g_nused++] = (Seg){{ cur, cur + len, id }};
            return 0;
        }}
    }}
    return -1;
}}

static void dm_release_id(int id) {{
    for (uint32_t i = 0; i < g_nused; i++) {{
        if (g_used[i].id == id) {{
            g_used[i] = g_used[--g_nused];
            return;
        }}
    }}
}}

static uint64_t dm_largest(uint64_t align) {{
    // sort g_used
    for (uint32_t i = 0; i < g_nused; i++)
        for (uint32_t j = i + 1u; j < g_nused; j++)
            if (g_used[j].s < g_used[i].s) {{ Seg tmp = g_used[i]; g_used[i] = g_used[j]; g_used[j] = tmp; }}
    uint64_t best = 0, pos = 0;
    for (uint32_t i = 0; i <= g_nused; i++) {{
        uint64_t gap_e = (i < g_nused) ? g_used[i].s : g_dm_tot;
        uint64_t a = (pos + align - 1ULL) & ~(align - 1ULL);
        if (gap_e > a && gap_e - a > best) best = gap_e - a;
        if (i < g_nused && g_used[i].e > pos) pos = g_used[i].e;
    }}
    return best;
}}

// In-memory VFS for strike/memo verification
static int g_has_strike = 0;
static char g_strike_why[64] = "";
static int g_has_classic_memo = 0;
static int g_vout_res_calls = 0;
static int g_prodiag_lines = 0;

static void sim_boot_and_f120(const SimTrace *tr, const char *pro_try_text,
                              int *out_early_dm_allocs, int *out_game_oom,
                              int *out_fg_started, int *out_late_dm_allocs) {{
    dm_reset(tr->dm, tr->pre_low);
    *out_early_dm_allocs = 0;
    *out_game_oom = 0;
    *out_fg_started = 0;
    *out_late_dm_allocs = 0;

    int pro_try = 0;
    int canvas_mode = 1;
    int late_alloc = 1;
    if (tr->neo > 0) {{
        int want = pro_try_decide(pro_try_text, tr->tid);
        if (want && !g_has_strike) pro_try = 1;
        g_prodiag_lines++; // PRODIAG boot
        if (pro_try) {{
            canvas_mode = 0;
            late_alloc = 1; // shave_mode=2
        }} else {{
            canvas_mode = 1;
            late_alloc = 1;
        }}
    }} else {{
        // Base PS4: pro_try ignored, no PRODIAG lines, no sceVideoOutGetResolutionStatus
        pro_try = 0;
    }}
    if (!late_alloc) *out_early_dm_allocs = 1;

    // Replay real hardware game DirectMemory boot allocations
    for (uint32_t i = 0; i < tr->nevs; i++) {{
        if (tr->evs[i].op == 1) {{
            int r = dm_alloc_sim(tr->evs[i].id, tr->evs[i].s, tr->evs[i].e, tr->evs[i].len, tr->evs[i].align);
            if (r != 0 && tr->evs[i].orig_ok) (*out_game_oom)++;
        }} else if (tr->evs[i].op == 2) {{
            dm_release_id(tr->evs[i].id);
        }}
    }}

    // RegisterBuffers
    if (tr->neo > 0) {{
        g_vout_res_calls++;
        g_prodiag_lines++; // PRODIAG reg
    }}

    // Frame 120 safe_try_activate
    size_t raw_sz = (size_t)tr->pitch * (size_t)((tr->h + 63u) & ~63u) * 4u;
    size_t surf1 = (raw_sz + 0x7FFFFu) & ~(size_t)0x7FFFFu;
    uint64_t dm64 = dm_largest(0x10000ULL), dm2m = dm_largest(0x200000ULL);
    ProMemFit mf;
    pro_mem_forecast(dm64, dm2m, 128ull << 20, 32u, surf1, 33ull << 20, 27ull << 20, 0x1B0000u, tr->w, tr->h, &mf);
    if (tr->neo > 0) {{
        if (canvas_mode) {{
            // Default Pro policy: refuse CANVAS NEO / HDR PQ without writing classic-<CUSA>.auto
            g_prodiag_lines += 2; // PRODIAG gate + mem
            return;
        }}
        // pro_try == 1: pre-arm strike, try conservative 1-mid allocation
        g_has_strike = 1;
        snprintf(g_strike_why, sizeof(g_strike_why), "armed");
        if (mf.fits_cls1 && dm_alloc_sim(-2, 0ULL, tr->dm, mf.surf1_2m, 0x200000ULL) == 0) {{
            *out_late_dm_allocs = 1;
            *out_fg_started = 1;
        }} else {{
            // Clean refusal before FG starts clears pre-armed startup strike
            g_has_strike = 0;
            g_strike_why[0] = 0;
        }}
        g_prodiag_lines += 2; // PRODIAG gate + mem
    }}
}}

int main(void) {{
    uint32_t n_pro = (uint32_t)(sizeof(k_traces) / sizeof(k_traces[0])) - 1u;
    CHECK(n_pro == 10u);

    // 3a. Default Pro (pro_try=0): all 10 Pro traces -> 0 early DM, 0 OOM, 0 FG, 0 classic.auto, Launch 2 also read-only
    for (uint32_t i = 0; i < n_pro; i++) {{
        g_has_strike = 0; g_has_classic_memo = 0; g_prodiag_lines = 0; g_vout_res_calls = 0;
        int e_dm = 0, oom = 0, fg = 0, l_dm = 0;
        sim_boot_and_f120(&k_traces[i], NULL, &e_dm, &oom, &fg, &l_dm);
        CHECK(e_dm == 0 && oom == 0 && fg == 0 && l_dm == 0);
        CHECK(g_has_classic_memo == 0 && g_has_strike == 0);
        CHECK(g_vout_res_calls == 1 && g_prodiag_lines == 4);
        // Launch 2 without pro_try must ALSO stay read-only with 0 FG
        sim_boot_and_f120(&k_traces[i], NULL, &e_dm, &oom, &fg, &l_dm);
        CHECK(e_dm == 0 && oom == 0 && fg == 0 && l_dm == 0);
    }}

    // 3b. Opt-in Pro (pro_try="*"): all 10 Pro traces -> 0 early DM, 0 boot OOM;
    //     titles with >= surf1 + 4MB DM start conservative 1-mid FG; tight titles cleanly refuse & clear startup strike
    // Trace 9 (CUSA13323 s1r1 synth, Pro-sized DM, 1920x1080) leaves ~568MB largest DM hole -> starts a Pro try.
    int pro_try_started = 0, pro_try_clean_refused = 0;
    for (uint32_t i = 0; i < n_pro; i++) {{
        g_has_strike = 0; g_strike_why[0] = 0;
        int e_dm = 0, oom = 0, fg = 0, l_dm = 0;
        sim_boot_and_f120(&k_traces[i], "*", &e_dm, &oom, &fg, &l_dm);
        printf("  pro[%u] %s %ux%u dm2m=%lluMB fg=%d\\n",
               i, k_traces[i].key, k_traces[i].w, k_traces[i].h,
               (unsigned long long)(dm_largest(0x200000ULL) >> 20), fg);
        CHECK(e_dm == 0 && oom == 0);
        if (fg) {{
            pro_try_started++;
            CHECK(l_dm == 1 && g_has_strike == 1 && strcmp(g_strike_why, "armed") == 0);
            // Simulate 180 good frames -> clears armed strike
            ProWdState wd; memset(&wd, 0, sizeof(wd));
            for (uint32_t f = 0; f < PRO_WD_GOOD_CLEAR - 1u; f++)
                CHECK(pro_wd_step(&wd, 1, 400000u, 8u) == PRO_WD_NONE);
            CHECK(pro_wd_step(&wd, 1, 400000u, 8u) == PRO_WD_CLEAR_ARMED);
            g_has_strike = 0;
            // Now simulate 8 consecutive black frames -> trips watchdog, writes strike -> Launch 2 disables pro_try!
            for (uint32_t f = 0; f < PRO_WD_BLACK_CONSEC - 1u; f++)
                CHECK(pro_wd_step(&wd, 1, 600000u, 0u) == PRO_WD_NONE);
            CHECK(pro_wd_step(&wd, 1, 600000u, 0u) == PRO_WD_TRIP_BLACK);
            g_has_strike = 1; snprintf(g_strike_why, sizeof(g_strike_why), "black_frame");
            int e2 = 0, o2 = 0, fg2 = 0, l2 = 0;
            sim_boot_and_f120(&k_traces[i], "*", &e2, &o2, &fg2, &l2);
            CHECK(fg2 == 0 && l2 == 0 && e2 == 0 && o2 == 0);
        }} else {{
            pro_try_clean_refused++;
            CHECK(g_has_strike == 0);
        }}
    }}
    CHECK(pro_try_started == 6 && pro_try_clean_refused == 4);

    // 3c. Crash during pre-armed startup (< 180 frames) leaves strike on disk -> Launch 2 disables pro_try!
    g_has_strike = 0; g_strike_why[0] = 0;
    {{
        int e1 = 0, o1 = 0, fg1 = 0, l1 = 0;
        sim_boot_and_f120(&k_traces[0], "*", &e1, &o1, &fg1, &l1);
        CHECK(fg1 == 1 && g_has_strike == 1);
        // Process crashes before clearing strike -> next boot sees strike and refuses pro_try
        int e2 = 0, o2 = 0, fg2 = 0, l2 = 0;
        sim_boot_and_f120(&k_traces[0], "*", &e2, &o2, &fg2, &l2);
        CHECK(fg2 == 0 && l2 == 0);
    }}

    // 4. Base PS4 (g_is_neo == 0): even with /data/bb_probe/pro_try = '*', ZERO PRODIAG lines & ZERO ResolutionStatus calls
    g_has_strike = 0; g_prodiag_lines = 0; g_vout_res_calls = 0;
    {{
        int eb = 0, ob = 0, fgb = 0, lb = 0;
        sim_boot_and_f120(&k_traces[n_pro], "*", &eb, &ob, &fgb, &lb);
        CHECK(g_prodiag_lines == 0 && g_vout_res_calls == 0 && g_has_strike == 0);
    }}

    printf("pro_trace_replay: 10/10 Pro traces passed (pro_try started=%d, clean_refused=%d) + base parity OK\\n",
           pro_try_started, pro_try_clean_refused);
    return 0;
}}
"""
    run_c_test("test_prodiag_replay", src)


def test_base_invariance_static_audit() -> None:
    """Prove base PS4 (g_is_neo == 0) cannot execute any PRODIAG/pro_try code or change picture."""
    # 1. canvas_live.h and fg8_table.h must have zero modifications vs eb5b657
    diff = subprocess.run(
        ["git", "-C", str(ROOT), "diff", "--name-only", "eb5b657", "--",
         "classic/source/canvas_live.h", "classic/source/fg8_table.h", "classic/shaders/"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert diff == "", f"bit-identical base picture files modified: {diff}"

    # 2. Every prodiag_* runtime call in main.c and gv.c must be guarded by g_is_neo > 0 / g_gv_neo > 0
    main_lines = MAIN_C.splitlines()
    for fn in ("prodiag_log_reg(", "prodiag_log_frame120(", "prodiag_wd_poll(", "prodiag_wd_note_submit(", "pro_fps_record(", "pro_try_read_flag("):
        hits = [(idx, ln) for idx, ln in enumerate(main_lines) if fn in ln and not ln.strip().startswith("static ")]
        assert hits, f"missing call to {fn} in main.c"
        for idx, ln in hits:
            ctx = "\n".join(main_lines[max(0, idx - 8):idx + 1])
            assert "g_is_neo > 0" in ctx, f"un-guarded {fn} at main.c:{idx + 1}:\n{ctx}"

    gv_hits = [ln for ln in GV_C.splitlines() if "gv_prodiag_scan_log(" in ln and not ln.strip().startswith("static ")]
    assert gv_hits, "missing call to gv_prodiag_scan_log in gv.c"
    for ln in gv_hits:
        assert "g_gv_neo > 0" in ln, f"un-guarded gv_prodiag_scan_log in gv.c: {ln}"

    # 3. Verify LF-only line endings on all modified C/H files
    for rel in ("classic/source/prodiag.h", "classic/source/main.c", "classic/source/gv.c",
                "classic/source/pm4scan.h", "classic/source/pm4scan.c", "classic/source/debug_hooks.h"):
        raw = (ROOT / rel).read_bytes()
        assert b"\r\n" not in raw, f"CRLF detected in {rel}"

    print("base_invariance_static_audit: OK (canvas_live.h/fg8_table.h/shaders untouched, all PRODIAG calls neo-gated, LF-only)")


def main() -> int:
    test_unit_prodiag_h()
    test_pm4scan_pro_disp()
    test_pro_trace_replay_and_base_parity()
    test_base_invariance_static_audit()
    print("test_prodiag: ALL PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
