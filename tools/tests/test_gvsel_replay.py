#!/usr/bin/env python3
"""
Replay real PS4 hardware scanner & shadow-check traces (tools/tests/gvsel_traces.json,
extracted from beta7run / beta8run / wave6b console logs) against the real C
implementation of classic/source/gv.c, gvwide.c, gvfit.c, pm4scan.c, and canvas_live.h
compiled via clang.exe + lli.exe.

Verifies (with zero per-address constants in rule logic):
  1. beta8run CUSA13801 sequence (51.40 s -> 99.50 s: 8.7 s static, 33.1 s moving, 6.3 s static;
     SCAN 39 sees geometry source + composed TAA + ping-pong):
       - standing still (51.40..60.10 s) neither fails decodes nor bans any candidate;
       - during motion, unconfirmable source buffer fails all decodes in < 10 s, is banned for
         the session and persisted in gvcache ('ban <hex>');
       - scanner immediately switches to the next candidate by score (composed TAA 094ce80000),
         confirms '-ndc' well within the beta8run window, switches canvas to gmv/pcnet, and
         writes confirmed 'mv 094ce80000 ... dn -ndc' + 'ban 0932328000' to gvcache.
  2. Next-boot gvcache persistence: starting a new CUSA13801 session with that gvcache file
     seeds 094ce80000 '-ndc' immediately and pre-loads 0932328000 into the session ban list.
  3. Static-scene non-ban guard: if all decodes of a candidate drop while < 24 moving frames
     were observed (localized < 16-cell flicker on a static camera), the candidate is NOT
     banned for the session and NOT written as 'ban' to gvcache.
  4. beta7run CUSA13801 sequence (43.69 s -> 70.0 s: partial stuck SCAN 35 with 094ce80000
     score 980): still selects and confirms 094ce80000 '-ndc' without regression.
  5. beta8run CUSA08519 sequence (reinstalled 01.32, mv_fg pin, no gvcache, 1-call multi-IB
     frame aborting at 10 ms in shadow passes, 100% static camera): resumable multi-piece walk
     reaches G-buffer passes and selects pinned velocity + depth with zero motion required.
"""

from __future__ import annotations
import json
import os
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
SRC = ROOT / "classic" / "source"
TRACES_JSON = HERE / "gvsel_traces.json"
OUT = pathlib.Path(os.environ.get("VCFG_TEST_OUT", str(ROOT / "build" / "tests" / "gvsel_replay"))).resolve()
DEFAULT_SCAN_ROOT = pathlib.Path("E:/ngfg/port/scan")


def parse_cusa13801_run(run_dir: pathlib.Path, label: str) -> dict:
    scan_txt = (run_dir / "scan-CUSA13801.txt").read_text(encoding="utf-8", errors="replace")
    gvw_txt = (run_dir / "gvw-CUSA13801.txt").read_text(encoding="utf-8", errors="replace")

    ver_m = re.search(r"title (CUSA\d{5}) ver ([0-9.]+)", gvw_txt)
    assert ver_m, f"missing session header in {run_dir}/gvw-CUSA13801.txt"
    title, ver = ver_m.group(1), ver_m.group(2)

    # Extract all scans in chronological order that produced GVP mv cand lines
    scan_headers = list(
        re.finditer(
            r"([0-9.]+)\s+SCAN (\d+) frame (\d+): (\d+) submit calls.*?(\d+) draws, (\d+) dispatches, "
            r"(\d+) passes, (\d+) targets, (\d+) dw, abort (\d+)",
            scan_txt,
        )
    )
    assert scan_headers, f"no SCAN headers in {label}"
    scans = []
    z_info = None
    for idx, sh in enumerate(scan_headers):
        end_pos = scan_headers[idx + 1].start() if idx + 1 < len(scan_headers) else len(scan_txt)
        sblk = scan_txt[sh.start():end_pos]
        if "GVP mv cand " not in sblk:
            continue
        taa_m = re.search(
            r"GV TAA pass: scan \d+.*?\bvel=([0-9a-fA-F]+).*?\bhist=([0-9a-fA-F]+).*?\bdepth=([0-9a-fA-F]+)",
            sblk,
        )
        src_m = re.search(r"GV TAA velocity source: ([0-9a-fA-F]+)\s+.*?->\s+([0-9a-fA-F]+)", sblk)
        scands = []
        for cm in re.finditer(
            r"GVP mv cand \d+: ([0-9a-fA-F]+) 16_16 (\w+) (\d+)x(\d+) pitch (\d+) allocH (\d+) tile (\d+) "
            r"\(capture T#: (game|CB) pitch (\d+) tile (\d+)\) \| draws (\d+) zdraws (\d+) slots ([0-9a-fA-F]+) "
            r"flags ([0-9a-fA-F]+) sampled ps (\d+) cs (\d+) \| ord (\d+) seen \d+ last scan \d+ \| score (-?\d+)([^\n]*)",
            sblk,
        ):
            tail = cm.group(19)
            scands.append({
                "base": "0x" + cm.group(1).lower(),
                "num": 7 if cm.group(2) == "FLOAT" else 0,
                "w": int(cm.group(3)),
                "h": int(cm.group(4)),
                "pitch": int(cm.group(5)),
                "alloc_h": int(cm.group(6)),
                "tile": int(cm.group(7)),
                "game_tsharp": 1 if cm.group(8) == "game" else 0,
                "cap_pitch": int(cm.group(9)),
                "cap_tile": int(cm.group(10)),
                "draws": int(cm.group(11)),
                "zdraws": int(cm.group(12)),
                "slots": int(cm.group(13), 16),
                "flags": int(cm.group(14), 16),
                "samp_ps": int(cm.group(15)),
                "samp_cs": int(cm.group(16)),
                "ord": int(cm.group(17)),
                "log_score": int(cm.group(18)),
                "writer_unknown": 1 if ("writer unknown" in tail or (int(cm.group(14), 16) & 0x1000)) else 0,
                "sampled_late": 1 if ("sampled late" in tail or f"sampled late) {cm.group(1).lower()}" in sblk) else 0,
            })
        zm = re.search(
            r"GVZ depth target (?:cached|confirmed): ([0-9a-fA-F]+) (Z32F|Z16) (\d+)x(\d+) pitch (\d+) tile (\d+), "
            r"(reversed|normal) Z",
            sblk,
        )
        if zm:
            z_info = {
                "base": "0x" + zm.group(1).lower(),
                "fmt": 3 if zm.group(2) == "Z32F" else 1,
                "w": int(zm.group(3)),
                "h": int(zm.group(4)),
                "pitch": int(zm.group(5)),
                "tile": int(zm.group(6)),
                "zrev": 1 if zm.group(7) == "reversed" else 0,
            }
        scans.append({
            "scan_no": int(sh.group(2)),
            "scan_time_s": float(sh.group(1)),
            "scan_draws": int(sh.group(5)),
            "scan_abort": int(sh.group(10)),
            "taa_vel": ("0x" + taa_m.group(1).lower()) if taa_m else None,
            "taa_src": ("0x" + src_m.group(1).lower()) if src_m else None,
            "cands": scands,
        })
    assert scans and z_info, f"missing candidate scans or GVZ in {label}"
    last_s = scans[-1]
    scan_time_s = last_s["scan_time_s"]
    scan_no = last_s["scan_no"]
    scan_draws = last_s["scan_draws"]
    scan_abort = last_s["scan_abort"]
    taa_vel = last_s["taa_vel"]
    taa_hist = "0x0"
    taa_depth = z_info["base"]
    taa_src = last_s["taa_src"]
    cands = last_s["cands"]

    # Extract motion timeline windows from gvw-CUSA13801.txt
    windows = []
    t_prev = scan_time_s
    q_prev = 0
    last_dec = ""
    for wm in re.finditer(
        r"([0-9.]+)\s+window ([0-9a-fA-F]+) '([^']+)' shadow (\d+) good (\d+) \(\d+/\d+\) none (\d+) bad (\d+) quiet (\d+)/120",
        gvw_txt,
    ):
        wt = float(wm.group(1))
        dec = wm.group(3)
        sh_n = int(wm.group(4))
        good_n = int(wm.group(5))
        bad_n = int(wm.group(7))
        q_cur = int(wm.group(8))
        if dec != last_dec:
            q_prev = 0
            last_dec = dec
        dq = max(0, q_cur - q_prev)
        q_prev = q_cur
        moving = 1 if (dq > 0 or good_n > 0 or bad_n > 0) else 0
        windows.append({
            "t_end_s": round(wt, 2),
            "dt_s": round(max(0.1, wt - t_prev), 2),
            "frames": max(1, sh_n),
            "moving": moving,
        })
        t_prev = wt

    return {
        "label": label,
        "title": title,
        "ver": ver,
        "scan_no": scan_no,
        "scan_time_s": scan_time_s,
        "scan_draws": scan_draws,
        "scan_abort": scan_abort,
        "taa_vel": taa_vel,
        "taa_hist": taa_hist,
        "taa_depth": taa_depth,
        "taa_src": taa_src,
        "depth": z_info,
        "cands": cands,
        "scans": scans,
        "windows": windows,
    }


def parse_cusa08519_run(beta8_dir: pathlib.Path, wave6b_dir: pathlib.Path) -> dict:
    scan_b8 = (beta8_dir / "scan-CUSA08519.txt").read_text(encoding="utf-8", errors="replace")
    mv_fg = (beta8_dir / "mv_fg").read_text(encoding="utf-8", errors="replace")
    pin_m = re.search(r"^CUSA08519\s+mv=([0-9a-fA-F]+)", mv_fg, re.M)
    assert pin_m, "missing CUSA08519 mv= pin in beta8run/mv_fg"
    pin_hex = "0x" + pin_m.group(1).lower()

    aborts = re.findall(
        r"SCAN (\d+) frame (\d+): (\d+) submit calls, (\d+) entries, (\d+) IBs .*? (\d+) draws, .*? (\d+) dw, abort 1",
        scan_b8,
    )
    assert len(aborts) >= 5, "expected aborted 1-call multi-IB gameplay scans in beta8run/scan-CUSA08519.txt"
    s65 = aborts[0]

    gvc_w6 = (wave6b_dir / "gvcache-CUSA08519.txt").read_text(encoding="utf-8", errors="replace")
    zm = re.search(r"^z ([0-9a-fA-F]+) fmt (\d+) num (\d+) w (\d+) h (\d+) pitch (\d+) alloch (\d+) tile (\d+) zrev (\d+)", gvc_w6, re.M)
    vm = re.search(r"^mv ([0-9a-fA-F]+) fmt (\d+) num (\d+) w (\d+) h (\d+) pitch (\d+) alloch (\d+) tile (\d+) score (\d+)", gvc_w6, re.M)
    assert zm and vm, "missing z/mv entries in wave6b/gvcache-CUSA08519.txt"

    return {
        "title": "CUSA08519",
        "ver": "01.32",
        "pin_line": f"CUSA08519 mv={pin_m.group(1).lower()}\n",
        "pin_addr": pin_hex,
        "piece1_shadow_draws": int(s65[5]),
        "piece1_ibs": int(s65[4]),
        "z_addr": "0x" + zm.group(1).lower(),
        "v_addr": "0x" + vm.group(1).lower(),
    }


def load_or_export_traces(export: bool) -> dict:
    have_logs = (
        (DEFAULT_SCAN_ROOT / "beta8run" / "scan-CUSA13801.txt").exists()
        and (DEFAULT_SCAN_ROOT / "beta7run" / "scan-CUSA13801.txt").exists()
        and (DEFAULT_SCAN_ROOT / "beta8run" / "scan-CUSA08519.txt").exists()
        and (DEFAULT_SCAN_ROOT / "wave6b" / "gvcache-CUSA08519.txt").exists()
    )
    if export or (have_logs and not TRACES_JSON.exists()):
        assert have_logs, f"log directories not found under {DEFAULT_SCAN_ROOT}"
        data = {
            "cusa13801_beta8": parse_cusa13801_run(DEFAULT_SCAN_ROOT / "beta8run", "beta8run"),
            "cusa13801_beta7": parse_cusa13801_run(DEFAULT_SCAN_ROOT / "beta7run", "beta7run"),
            "cusa08519_beta8": parse_cusa08519_run(DEFAULT_SCAN_ROOT / "beta8run", DEFAULT_SCAN_ROOT / "wave6b"),
        }
        TRACES_JSON.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return data
    data = json.loads(TRACES_JSON.read_text(encoding="utf-8"))
    if have_logs:
        live_b8 = parse_cusa13801_run(DEFAULT_SCAN_ROOT / "beta8run", "beta8run")
        live_b7 = parse_cusa13801_run(DEFAULT_SCAN_ROOT / "beta7run", "beta7run")
        assert live_b8["cands"] == data["cusa13801_beta8"]["cands"], "gvsel_traces.json out of sync with beta8run"
        assert live_b7["cands"] == data["cusa13801_beta7"]["cands"], "gvsel_traces.json out of sync with beta7run"
    return data


def build_c_source(traces: dict) -> str:
    sys.path.insert(0, str(HERE))
    import test_keepvec as KV
    import test_searchmode as SM

    b8 = traces["cusa13801_beta8"]
    b7 = traces["cusa13801_beta7"]
    c85 = traces["cusa08519_beta8"]

    def emit_scans_fn(fn_name: str, run: dict) -> str:
        out = []
        for si, sc in enumerate(run["scans"]):
            cname = f"{fn_name}_S{si}"
            out.append(f"static const replay_cand_t {cname}[] = {{")
            for c in sc["cands"]:
                out.append(
                    f"    {{ {c['base']}ull, {c['num']}u, {c['w']}u, {c['h']}u, {c['pitch']}u, {c['alloc_h']}u, "
                    f"{c['tile']}u, {c['cap_pitch']}u, {c['cap_tile']}u, {c['game_tsharp']}, {c['draws']}u, {c['zdraws']}u, "
                    f"0x{c['slots']:x}u, 0x{c['flags']:x}u, {c['samp_ps']}u, {c['samp_cs']}u, {c['ord']}u, "
                    f"{c['writer_unknown']}, {c['sampled_late']}, 0u, {c['log_score']} }},"
                )
            out.append("};")
        out.append(f"static void {fn_name}(void) {{")
        z = run["depth"]
        for si, sc in enumerate(run["scans"]):
            cname = f"{fn_name}_S{si}"
            tvel = f"{sc['taa_vel']}ull" if sc["taa_vel"] else "0ull"
            tsrc = f"{sc['taa_src']}ull" if sc["taa_src"] else "0ull"
            out.append(
                f"    feed_parsed_scan({cname}, (uint32_t)(sizeof({cname}) / sizeof({cname}[0])), "
                f"{sc['scan_draws']}u, {sc['scan_abort']}, {tvel}, {tsrc}, "
                f"{z['base']}ull, {z['fmt']}u, {z['pitch']}u, {z['tile']}u, {z['zrev']});"
            )
            if si + 1 < len(run["scans"]):
                dt = max(0.1, run["scans"][si + 1]["scan_time_s"] - sc["scan_time_s"])
                out.append(f"    sim_now += {int(round(dt * 1e6))}ull;")
        out.append("}")
        return "\n".join(out)

    def emit_cands_array(name: str, run: dict) -> str:
        lines = [f"static const replay_cand_t {name}[] = {{"]
        for c in run["cands"]:
            taa_kind = 2 if (run["taa_src"] and int(c["base"], 16) == int(run["taa_src"], 16)) else (
                1 if int(c["base"], 16) == int(run["taa_vel"], 16) else 0
            )
            lines.append(
                f"    {{ {c['base']}ull, {c['num']}u, {c['w']}u, {c['h']}u, {c['pitch']}u, {c['alloc_h']}u, "
                f"{c['tile']}u, {c['cap_pitch']}u, {c['cap_tile']}u, {c['game_tsharp']}, {c['draws']}u, {c['zdraws']}u, "
                f"0x{c['slots']:x}u, 0x{c['flags']:x}u, {c['samp_ps']}u, {c['samp_cs']}u, {c['ord']}u, "
                f"{c['writer_unknown']}, {c['sampled_late']}, {taa_kind}u, {c['log_score']} }},"
            )
        lines.append("};")
        return "\n".join(lines)

    def emit_windows_array(name: str, run: dict) -> str:
        lines = [f"static const replay_win_t {name}[] = {{"]
        for w in run["windows"]:
            lines.append(f"    {{ {int(round(w['dt_s'] * 1e6))}ull, {w['frames']}u, {w['moving']} }},")
        lines.append("};")
        return "\n".join(lines)

    # Part 1: Full canvas_live.h + gv.c candidate/decode/gvfit/gvcache replay (using test_keepvec's real canvas+gv slice)
    h = KV.HARNESS
    h = h.replace(
        '#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\\n", __LINE__, #c); exit(1); } } while (0)',
        '#define ASSERT(c) do { if (!(c)) { printf("LOG:\\n%s\\nASSERT FAILED line %d: %s\\n", logbuf, __LINE__, #c); exit(1); } } while (0)',
    )
    h = h.replace("#define FS_N 4", "#define FS_N 8").replace("fs_data[FS_N][600]", "fs_data[FS_N][1024]")
    tm = KV.TEST_MAIN[:KV.TEST_MAIN.index("int main(void)")]
    decls = KV.between("#define PD_SLOTS", "// descriptors (same encodings")
    pstruct = KV.between("#define PD_DIR", "static const char *pdz_name")
    wide = KV.between("// ---- gv_wide: IO thread", "// ---- gv_wide end")
    gv_dfg = KV.between("// ---- depth_fg:", "void gv_scan_gate")
    gv_mfg = KV.between("int gv_mvfg_target(", "int gv_scan_only_on(")
    gvc_blk = KV.between("// ---- gvcache: IO thread", "// ---- gvcache end")
    dfix = KV.between("// ---- depthfix:", "// ---- depthfix end")
    fg_tbl = KV.DESC[KV.DESC.index("static uint64_t g_scan_lin_lo"):KV.DESC.index("static inline void fill_pcopy8_table")]
    funcs = (
        KV.fn("mk_t_target")
        + KV.fn("mv_score")
        + KV.fn("mv_collect")
        + wide
        + KV.fn("mvfg_pick")
        + KV.fn("mvw_target")
    )

    main_body = f"""
typedef struct {{
    uint64_t base;
    uint32_t num, w, h, pitch, alloc_h, tile, cap_pitch, cap_tile;
    int tok;
    uint32_t draws, zdraws, slots, flags, samp_ps, samp_cs, ord;
    int writer_unk, late;
    uint32_t taa_kind;
    int log_score;
}} replay_cand_t;

typedef struct {{
    uint64_t dt_us;
    uint32_t frames;
    int moving;
}} replay_win_t;

{emit_cands_array("B8_CANDS", b8)}
{emit_windows_array("B8_WINS", b8)}
{emit_cands_array("B7_CANDS", b7)}
{emit_windows_array("B7_WINS", b7)}

static void reset_full_session(const char *title, const char *ver)
{{
    memset(&P, 0, sizeof(P));
    memset((void *)&V, 0, sizeof(V));
    memset((void *)&Z, 0, sizeof(Z));
    memset(&ZP, 0, sizeof(ZP));
    memset(ZR, 0, sizeof(ZR)); g_zr_next = 0;
    memset(g_zrej, 0, sizeof(g_zrej)); g_zrej_next = 0;
    g_zst_on = g_vst_on = 0; g_zst_gen = g_vst_gen = 0;
    memset(&GC, 0, sizeof(GC));
    memset(g_mvc, 0, sizeof(g_mvc)); g_mvc_n = 0;
    memset(g_mvban, 0, sizeof(g_mvban)); g_mvban_req = 0; g_mvfg_only_banned = 0;
    memset(g_mvw, 0, sizeof(g_mvw)); g_mvw_next_req = 0; g_gvc_ban_addr = 0;
    g_mvw_ndead = 0; g_mvw_dead_gvc = 0; g_mvw_mov_us = 0; g_mvw_retry_mov0 = 0; g_mvw_retry_pend = 0; g_mvw_retry_done = 0;
    g_mvw_gaveup = 0;
    g_mvw_unk_next = 0; g_mvw_unk_addr = 0; g_mvw_unk_n = 0; g_mvw_route_said = 0;
    memset(&g_gvwc, 0, sizeof(g_gvwc));
    memset(&g_gvf, 0, sizeof(g_gvf)); memset((void *)&g_gvf_box, 0, sizeof(g_gvf_box));
    memset(g_gvf_ord, 0, sizeof(g_gvf_ord));
    g_gvf_addr = 0; g_gvf_num = 99u; g_gvf_seen = 0; g_gvf_inf_log = 0;
    g_mvinv_req = 0; g_mvinv_apply = 0;
    g_gvc_req = 0; g_gvc_vgood = 0; g_gvc_zgood = 0; g_gvc_game_n = 0; g_gvc_vscore = 0; g_gvc_vtok = 0;
    g_tr_gen = 0xffffffffu; g_tr_good0 = 0; g_tr_ok = 0; g_vn_trust_addr = 0;
    g_mv_done = 0; g_search_locked = 0; g_search_slow = 0;
    g_taa_boost = 1; g_taa_vel = 0; g_taa_src = 0;
    memset(vn_ev_n, 0, sizeof(vn_ev_n));

    strcpy(g_title, title);
    strcpy(g_title_id, title);
    strcpy(g_appver, ver);
    g_mvfg = 1; g_zfg = 1; g_gvwide = 1; g_gvwide_fg = 1; g_mvsearch = 1; g_probe_idle = 0; g_scan_done = 0;

    cv_gov_reset();
    cv_pending_seq = 0; cv_samples = 0; cv_copies = 0; cv_busy_skips = 0;
    cv_mv_pend = 0; cv_mv_prev = 0; cv_mv_bad = 0; cv_mv_logged = 0;
    cv_mvn_used = cv_mvn_good = cv_mvn_neutral = cv_mvn_bad = 0;
    cv_mv_spend = 0; cv_mv_pid = 0; cv_mv_pgen = 0; cv_mv_qgen = 0; cv_mv_quiet = 0; cv_mvn_shadow = 0;
    cv_mv_fb = cv_mv_fb_run = cv_mv_id_good = cv_mv_id_bad = 0u; cv_mv_fb_gen = 0xffffffffu;
    cv_mv_wide = 0; cv_mv_wpend = 0; cv_mv_wgen = 0; cv_mv_wpgen = 0; cv_mv_wgood = 0; cv_mv_zrun = 0;
    cv_mv_wpstrict = 0; cv_mv_bgen = 0xffffffffu;
    cv_zbad = 0; cv_zgood_gen = 0; cv_zbad_gen = 0xffffffffu; cv_zstale = cv_zfresh = 0; cv_zstale_gen = 0xffffffffu;
    cv_zok_seq = 0; cv_zpend_read = 0;
    sim_now += 5000000ull;
    log_clear();
    run_frame(0, 3.f);
    cv_samples = 0;
}}

static void feed_parsed_scan(
    const replay_cand_t *cs, uint32_t nc, uint32_t fdraws, int abort_code,
    uint64_t taa_vel, uint64_t taa_src, uint64_t z_base, uint32_t z_fmt, uint32_t z_pitch, uint32_t z_tile, int z_rev
) {{
    memset(&g_scan, 0, sizeof(g_scan));
    g_scan.draws = fdraws;
    g_scan.dispatches = 40u;
    g_scan.abort = abort_code;
    g_taa_vel = taa_vel;
    g_taa_src = taa_src;

    for (uint32_t i = 0; i < nc; ++i) {{
        pm4_rt_t *r = &g_scan.rt[i];
        memset(r, 0, sizeof(*r));
        r->base = cs[i].base;
        r->d.fmt = 5u;
        r->d.num = cs[i].num;
        r->d.pitch = cs[i].pitch;
        r->d.alloc_h = cs[i].alloc_h;
        r->d.tile = cs[i].tile;
        r->w = cs[i].w;
        r->h = cs[i].h;
        r->draws = cs[i].draws;
        r->wdraws = cs[i].writer_unk ? 0u : cs[i].draws;
        r->zdraws = cs[i].zdraws;
        r->slot_mask = cs[i].slots;
        r->flags = cs[i].flags;
        r->samp_ps = cs[i].samp_ps;
        r->samp_cs = cs[i].samp_cs;
        r->samp_last = cs[i].late ? (fdraws + 20u) : 10u;
        r->ordinal = cs[i].ord;
    }}
    g_scan.nrt = nc;
    P.scans++;
    if (fdraws >= GVW_GAME_DRAWS) g_gvc_game_n++;
    mv_collect(&g_scan);

    // Arm Z from the scan's GVZ record
    Z.gen++;
    Z.d.depth = 1; Z.d.fmt = z_fmt; Z.d.num = 7u; Z.d.pitch = z_pitch; Z.d.alloc_h = 1080u; Z.d.tile = z_tile;
    Z.addr = z_base; Z.w = 1920u; Z.h = 1080u; Z.zrev = z_rev; Z.seeded = 0; Z.ok = 1;
    Z.gen++;
    Z.found++;

    mvfg_pick();
}}

{emit_scans_fn("feed_b8_scans", b8)}
{emit_scans_fn("feed_b7_scans", b7)}

/* Physical gmv_resolve model on the 64 check cells:
   Reads the actual bound maddr + CV_GWIDE decode written by canvas_build() and evaluates
   whether the candidate buffer's raw values explain the frame's camera + object motion.
   - Composed TAA velocity buffer: carries full camera + object velocity in '-ndc' (-960, -540)
   - Geometry-only source buffer: carries object velocity only (0 on the 85% static-world background cells
     during camera rotation, or uncalibrated object-space raw on foreground cells, matching beta8run!). */
static void step_physical_frame(int moving, int local_flicker_only, uint64_t composed_addr, uint32_t fidx)
{{
    fill_plausible_depth();
    uint32_t *dcb_out = 0;
    uint32_t n = canvas_build(&dcb_out, B_ADDR, MID_ADDR, 1920u, 8u, seq % 4u, seq, 33333u, 1u, 1, 15u, tail);
    ASSERT(n > 0u);

    uint8_t *page = ctl + cv_pending_slot * CV_SLOT_BYTES;
    const uint32_t *t = (const uint32_t *)page;
    const uint32_t *tg = t + (CV_GTABLE + 32u) / 4u;
    uint64_t bound_addr = ((uint64_t)(tg[1] & 0x3Fu) << 40) | ((uint64_t)tg[0] << 8);
    const float *wd = (const float *)(t + CV_GWIDE / 4u);
    float ax = wd[0], ay = wd[1], bx = wd[2], by = wd[3];

    volatile uint64_t *ts = (volatile uint64_t *)(page + CV_STAMPS);
    uint64_t base_t = 1000000ull * seq;
    for (unsigned i = 0; i <= CV_COUNT; ++i) ts[i] = base_t + 100u * i;
    ts[CV_COUNT + 1u] = ts[CV_WAIT_PASS] + 10u;

    float *st = (float *)(work + CV_GMV_STATS_OFFSET);
    // Smoothly varying 2D camera pan+tilt on moving frames
    float cam_fx = 0.f, cam_fy = 0.f;
    if (moving) {{
        int ph = (int)(fidx % 23u) - 11;
        int pv = (int)((fidx * 7u) % 19u) - 9;
        cam_fx = (float)ph * 1.35f + (ph >= 0 ? 3.2f : -3.2f);
        cam_fy = (float)pv * 0.85f + (pv >= 0 ? 2.1f : -2.1f);
    }}

    for (unsigned j = 0; j < 64u; ++j) {{
        float fx = 0.f, fy = 0.f, e0 = 0.004f, eown = 0.003f;
        float rx = 0.f, ry = 0.f;
        if (local_flicker_only) {{
            // < 16 moving cells (only 10 cells have e0 > 0.02 -> gvw_moving == 0, static camera!)
            if (j < 10u) {{
                e0 = 0.08f; eown = 0.07f;
                rx = 0.6f; ry = -0.6f;   // non-matching animated UI/flame values
            }}
        }} else if (moving) {{
            // 48 of 64 cells have textured scene motion (e0 > 0.02), 16 cells flat sky/HUD
            if (j < 48u) {{
                float depth_par = 1.0f + 0.01f * (float)(j & 7u);
                fx = cam_fx * depth_par;
                fy = cam_fy * depth_par;
                e0 = 0.12f;
                eown = 0.025f;
                if (bound_addr == composed_addr) {{
                    // Composed TAA buffer encodes full B->A motion in '-ndc' (fx = -960 * rx, fy = -540 * ry)
                    rx = -fx / 960.0f;
                    ry = -fy / 540.0f;
                }} else {{
                    // Geometry-only / uncomposed source buffer: static world has 0 camera velocity on 34 cells,
                    // while 14 character/cloth cells have object-relative velocity incompatible with camera flow
                    if (j < 14u) {{
                        rx = (fx * 0.35f + 6.0f) / -960.0f;
                        ry = (fy * 1.95f - 5.5f) / -540.0f;
                    }} else {{
                        rx = 0.f;
                        ry = 0.f;
                    }}
                }}
            }}
        }}

        float vx = ax * rx + bx;
        float vy = ay * ry + by;
        float mag2 = vx * vx + vy * vy;
        // Fast 3-step Newton sqrt for mag & residual error
        float mag = 0.f;
        if (mag2 > 1e-8f) {{
            union {{ float f; uint32_t u; }} u = {{ mag2 }};
            u.u = 0x1fbd1df5u + (u.u >> 1);
            mag = u.f;
            mag = 0.5f * (mag + mag2 / mag);
            mag = 0.5f * (mag + mag2 / mag);
        }}
        float dx = vx - fx, dy = vy - fy;
        float err2 = dx * dx + dy * dy;
        float ev = e0;
        if (local_flicker_only && j < 10u) {{
            ev = 0.11f;
            if (mag < 0.8f) mag = 1.2f;
        }} else if (moving && j < 48u) {{
            // Photometric residual grows with vector error relative to ~2.5 px correlation basin
            ev = err2 < 1.0f ? (0.02f + 0.03f * err2) : (e0 * (0.85f + 0.05f * (err2 > 10.f ? 10.f : err2)));
        }}
        st[4u * j + 0u] = ev;
        st[4u * j + 1u] = e0;
        st[4u * j + 2u] = mag > 250.f ? 250.f : mag;
        st[4u * j + 3u] = 0.5f;
        st[256u + 4u * j + 0u] = fx;
        st[256u + 4u * j + 1u] = fy;
        st[256u + 4u * j + 2u] = rx;
        st[256u + 4u * j + 3u] = ry;
        st[512u + 4u * j + 0u] = eown;
        st[512u + 4u * j + 1u] = e0;
        st[512u + 4u * j + 2u] = 1.f;
        st[512u + 4u * j + 3u] = 0.f;
    }}

    *(float *)(work + CV_RESET_OFFSET) = 0.f;
    *((float *)(work + CV_RESET_OFFSET) + 2) = moving ? 0.08f : 0.f;
    *cv_label = seq;
    canvas_harvest();
    seq++;

    // IO tick runs every frame (~33 ms; real bb_io ticks every 10 ms)
    if (g_mvinv_req) mvinv_tick();
    if (g_gvwide_fg && mvw_all_banned_retry_tick() && g_mvc_n > 0) mvfg_pick();
    if (g_gvwide_fg && __atomic_load_n(&g_mvw_next_req, __ATOMIC_ACQUIRE)) mvfg_pick();
    if (g_gvwide_fg) gvf_tick();
    gvc_tick(sim_now);
}}

/* Moving-without-evidence shadow frame (36-draw scene / video / overlay where velocity target stays 0):
   mode 1: 48 moving cells with coherent own flow (trips subpx@15*ev_mul, zrun@45*ev_mul, quiet@120*ev_mul)
   mode 2: 48 changing cells without coherent own flow (trips zrun@45*ev_mul and quiet@120*ev_mul, not subpx)
   mode 3: 24 moderately moving cells (e0=0.035, <40 cells >0.05: trips quiet@120*ev_mul only) */
static int noev_raw_live = 1;   /* 0: the buffer is not written at all (the same raw value in every cell) */
static void step_noev_frame(int mode, uint32_t fidx)
{{
    fill_plausible_depth();
    uint32_t *dcb_out = 0;
    uint32_t n = canvas_build(&dcb_out, B_ADDR, MID_ADDR, 1920u, 8u, seq % 4u, seq, 33333u, 1u, 1, 15u, tail);
    ASSERT(n > 0u);

    uint8_t *page = ctl + cv_pending_slot * CV_SLOT_BYTES;
    volatile uint64_t *ts = (volatile uint64_t *)(page + CV_STAMPS);
    uint64_t base_t = 1000000ull * seq;
    for (unsigned i = 0; i <= CV_COUNT; ++i) ts[i] = base_t + 100u * i;
    ts[CV_COUNT + 1u] = ts[CV_WAIT_PASS] + 10u;

    float *st = (float *)(work + CV_GMV_STATS_OFFSET);
    float fx_v = 4.5f + (float)(fidx % 5u) * 0.4f;
    float fy_v = -2.8f;
    unsigned nmov = (mode == 3) ? 24u : 48u;
    float e0_mov = (mode == 3) ? 0.035f : 0.12f;
    float eown_mov = (mode == 1) ? 0.025f : e0_mov;

    for (unsigned j = 0; j < 64u; ++j) {{
        int mv = j < nmov;
        float e0 = mv ? e0_mov : 0.004f;
        st[4u * j + 0u] = e0;
        st[4u * j + 1u] = e0;
        st[4u * j + 2u] = 0.f;   /* decoded magnitude 0: a decode of too small a scale, or a buffer not written */
        st[4u * j + 3u] = 0.5f;
        st[256u + 4u * j + 0u] = mv ? fx_v : 0.f;
        st[256u + 4u * j + 1u] = mv ? fy_v : 0.f;
        st[256u + 4u * j + 2u] = noev_raw_live ? 1e-4f * (float)(j + 1u) : 0.f;
        st[256u + 4u * j + 3u] = 0.f;
        st[512u + 4u * j + 0u] = mv ? eown_mov : 0.003f;
        st[512u + 4u * j + 1u] = e0;
        st[512u + 4u * j + 2u] = 1.f;
        st[512u + 4u * j + 3u] = 0.f;
    }}

    *(float *)(work + CV_RESET_OFFSET) = 0.f;
    *((float *)(work + CV_RESET_OFFSET) + 2) = 0.08f;
    *cv_label = seq;
    canvas_harvest();
    seq++;

    if (g_mvinv_req) mvinv_tick();
    if (g_gvwide_fg && __atomic_load_n(&g_mvw_next_req, __ATOMIC_ACQUIRE)) mvfg_pick();
    if (g_gvwide_fg) gvf_tick();
    gvc_tick(sim_now);
}}

int main(void)
{{
    tail[0] = PKT3(0x10, 63, 0);
    const uint64_t B8_COMP = {b8['taa_vel']}ull;
    const uint64_t B8_SRC  = {b8['taa_src'] or '0'}ull;
    const uint64_t B8_Z    = {b8['depth']['base']}ull;
    const char *FCACHE_13801 = "/data/bb_probe/gvcache-CUSA13801.txt";

    /* =========================================================================
       1. beta8run CUSA13801 real-log sequence replay:
          - SCAN 39 feeds 0932328000 (score 1000, source) + 094ce80000 (score 880, composed TAA) + 094c688000 (80)
          - Standing still (windows 0..2, 51.40..60.10 s): 0932328000 stays on 'px', 0 drops, NOT banned
          - Moving windows (60.10..93.24 s): 0932328000 fails all decodes quickly, is banned + written to gvcache,
            scanner immediately picks 094ce80000, confirms '-ndc', and stores mv 094ce80000 '-ndc' in gvcache!
       ========================================================================= */
    fs_reset();
    reset_full_session("{b8['title']}", "{b8['ver']}");
    gvc_tick(sim_now);
    feed_b8_scans();
    ASSERT(V.ok && V.wide && V.addr == B8_SRC && !strcmp(V.dec.name, "px"));

    uint32_t fidx = 0u;
    uint64_t switch_frame = 0, confirm_frame = 0;
    for (size_t w = 0; w < sizeof(B8_WINS) / sizeof(B8_WINS[0]); ++w) {{
        uint64_t dt_per_f = B8_WINS[w].frames ? (B8_WINS[w].dt_us / B8_WINS[w].frames) : 33333ull;
        for (uint32_t f = 0; f < B8_WINS[w].frames; ++f) {{
            sim_now += dt_per_f;
            step_physical_frame(B8_WINS[w].moving, 0, B8_COMP, fidx++);
            if (!switch_frame && V.ok && V.addr == B8_COMP) switch_frame = fidx;
            if (!confirm_frame && GC.vconf && GC.v.ok && GC.v.addr == B8_COMP) confirm_frame = fidx;
        }}
        if (w == 2u) {{
            // End of 51.40 -> 60.10 s standing-still phase: zero drops, still on 1st decode, not dead!
            ASSERT(V.ok && V.addr == B8_SRC && V.hyp == 0 && !mvw_dead(B8_SRC) && V.lost == 0u);
        }}
    }}
    ASSERT(mvw_dead(B8_SRC) == 1);
    ASSERT(switch_frame > 0u && confirm_frame > switch_frame);
    ASSERT(V.ok && V.addr == B8_COMP && !strcmp(V.dec.name, "-ndc"));
    ASSERT(gv_mvfg_trusted(V.gen) == 1 && !cv_mv_spend && cv_mvn_used > 0u);
    const char *saved_gvc = fs_get(FCACHE_13801);
    ASSERT(saved_gvc != 0);
    ASSERT(strstr(saved_gvc, "mv 094ce80000") != 0 && strstr(saved_gvc, "dn -ndc") != 0);
    ASSERT(strstr(saved_gvc, "ban 0932328000") != 0);
    printf("1 beta8run CUSA13801 replay: still phase 0 drops -> 0932328000 banned at frame %llu -> 094ce80000 '-ndc' confirmed at frame %llu (gvcache mv + ban written)\\n",
           (unsigned long long)switch_frame, (unsigned long long)confirm_frame);

    /* =========================================================================
       2. Next-boot gvcache replay + 3-session ban TTL expiry (review item 1 / 2b):
          - Session +1 loads gvcache-CUSA13801.txt (ban 3 -> 2): 094ce80000 '-ndc' seeded, 0932328000 pre-banned
          - Session +2 (ban 2 -> 1): 0932328000 still pre-banned
          - Session +3 (ban 1 -> expired!): 0932328000 no longer banned and removed from gvcache!
       ========================================================================= */
    reset_full_session("{b8['title']}", "{b8['ver']}");
    gvc_tick(sim_now);
    ASSERT(V.ok && V.seeded && V.wide && V.addr == B8_COMP && !strcmp(V.dec.name, "-ndc"));
    ASSERT(Z.ok && Z.seeded && Z.addr == B8_Z);
    ASSERT(mvw_dead(B8_SRC) == 1 && strstr(fs_get(FCACHE_13801), "ban 0932328000 2") != 0);

    reset_full_session("{b8['title']}", "{b8['ver']}");
    gvc_tick(sim_now);
    ASSERT(mvw_dead(B8_SRC) == 1 && strstr(fs_get(FCACHE_13801), "ban 0932328000 1") != 0);

    reset_full_session("{b8['title']}", "{b8['ver']}");
    gvc_tick(sim_now);
    ASSERT(mvw_dead(B8_SRC) == 0 && strstr(fs_get(FCACHE_13801), "ban ") == 0);
    printf("2 CUSA13801 next-boot gvcache replay: 094ce80000 '-ndc' seeded immediately, 0932328000 ban expired after 3 sessions\\n");

    /* =========================================================================
       3. Static-scene non-ban guard (owner addendum c):
          Localized < 16-cell flicker drops all 6 decodes with 0 real moving frames ->
          candidate is NOT session-banned (mvw_dead == 0) and NOT written as 'ban' to gvcache!
       ========================================================================= */
    fs_reset();
    reset_full_session("{b8['title']}", "{b8['ver']}");
    gvc_tick(sim_now);
    feed_parsed_scan(
        B8_CANDS, 1u,   /* test single candidate under localized static-camera flicker */
        {b8['scan_draws']}u, 0, B8_COMP, 0ull,
        B8_Z, {b8['depth']['fmt']}u, {b8['depth']['pitch']}u, {b8['depth']['tile']}u, {b8['depth']['zrev']}
    );
    uint64_t c0_addr = B8_CANDS[0].base;
    ASSERT(V.ok && V.addr == c0_addr);
    for (uint32_t f = 0; f < 110u; ++f) {{
        sim_now += 33333ull;
        step_physical_frame(0, 1, B8_COMP, f);
    }}
    ASSERT(mvw_dead(c0_addr) == 0 && !g_mvw_gaveup);
    const char *st_gvc = fs_get(FCACHE_13801);
    ASSERT(!st_gvc || strstr(st_gvc, "ban ") == 0);
    printf("3 static-scene guard: 6 decode drops with 0 moving frames (< 24) -> temporary pause only, mvw_dead == 0, 0 gvcache bans\\n");

    /* =========================================================================
       4. beta7run CUSA13801 real-log sequence replay:
          Partial stuck SCAN 35 (094ce80000 score 980) -> still confirms 094ce80000 '-ndc'!
       ========================================================================= */
    fs_reset();
    reset_full_session("{b7['title']}", "{b7['ver']}");
    gvc_tick(sim_now);
    feed_b7_scans();
    ASSERT(V.ok && V.wide && V.addr == {b7['taa_vel']}ull);
    fidx = 0u;
    uint64_t b7_conf = 0;
    for (size_t w = 0; w < sizeof(B7_WINS) / sizeof(B7_WINS[0]); ++w) {{
        uint64_t dt_per_f = B7_WINS[w].frames ? (B7_WINS[w].dt_us / B7_WINS[w].frames) : 33333ull;
        for (uint32_t f = 0; f < B7_WINS[w].frames; ++f) {{
            sim_now += dt_per_f;
            step_physical_frame(B7_WINS[w].moving, 0, {b7['taa_vel']}ull, fidx++);
            if (!b7_conf && GC.vconf && GC.v.ok && GC.v.addr == {b7['taa_vel']}ull) b7_conf = fidx;
        }}
    }}
    ASSERT(b7_conf > 0u && V.ok && V.addr == {b7['taa_vel']}ull && !strcmp(V.dec.name, "-ndc"));
    printf("4 beta7run CUSA13801 replay: 094ce80000 '-ndc' confirmed at frame %llu without regression\\n",
           (unsigned long long)b7_conf);

    /* =========================================================================
       6. Review item 1 (2b):
          a) When all candidates in gvcache are banned (+ vfails >= GVC_FAIL_MAX), GVC_FAIL_MAX does NOT permanently
             lock out vector search, and scanning clears all gvcache bans to restart search instead of g_mvw_gaveup!
          b) In the current session, if all candidates get banned, 66 s of static frames do NOT retry, then 60 s of
             real motion triggers one retry round and confirms 094ce80000 '-ndc'!
       ========================================================================= */
    fs_reset();
    fs_put(FCACHE_13801,
           "gvcache 2\\n"
           "title {b8['title']}\\n"
           "ver {b8['ver']}\\n"
           "vfails 2\\n"
           "ban 0932328000 3\\n"
           "ban 094ce80000 3\\n");
    reset_full_session("{b8['title']}", "{b8['ver']}");
    gvc_tick(sim_now);
    ASSERT(!g_mvw_gaveup && GC.vfails == 0u && GC.nban == 2u);
    feed_b8_scans();
    gvc_tick(sim_now);
    ASSERT(!g_mvw_gaveup && V.ok && V.addr == B8_SRC && GC.nban == 0u && !fs_get(FCACHE_13801));

    fs_reset();
    reset_full_session("{b8['title']}", "{b8['ver']}");
    gvc_tick(sim_now);
    feed_b8_scans();
    // Make BOTH eligible candidates fail all decodes on real motion (scene transition / mismatch)
    for (uint32_t f = 0; f < 600u && !g_mvw_gaveup; ++f) {{
        sim_now += 33333ull;
        step_physical_frame(1, 0, 0xDEAD000000ull, f);
    }}
    ASSERT(g_mvw_gaveup == 1 && g_mvw_retry_pend == 1 && !g_mvw_retry_done && !V.ok);
    ASSERT(GC.nban == 2u && GC.vfails == 0u);
    // 66.7 s of standing still (moving == 0) must NOT advance real-motion timer or clear bans
    for (uint32_t f = 0; f < 2000u; ++f) {{
        sim_now += 33333ull;
        step_physical_frame(0, 0, B8_COMP, 1000u + f);
    }}
    ASSERT(g_mvw_gaveup == 1 && g_mvw_retry_pend == 1 && !V.ok);
    // 60 s of real motion (~1801 frames at 33.333 ms) triggers ONE retry round and confirms B8_COMP '-ndc'!
    uint64_t retry_conf = 0;
    for (uint32_t f = 0; f < 2300u; ++f) {{
        sim_now += 33333ull;
        step_physical_frame(1, 0, B8_COMP, 4000u + f);
        if (!retry_conf && GC.vconf && GC.v.ok && GC.v.addr == B8_COMP) retry_conf = f + 1u;
    }}
    ASSERT(g_mvw_retry_done == 1 && !g_mvw_gaveup && retry_conf > 1800u);
    ASSERT(V.ok && V.addr == B8_COMP && !strcmp(V.dec.name, "-ndc"));
    printf("6 ban recovery (2b): all-banned gvcache + vfails 2 cleared on scan; in-session all-banned retried after 60 s real motion -> confirmed at +%llu frames\\n",
           (unsigned long long)retry_conf);

    /* =========================================================================
       8. Pre-identification fast reject vs post-identification persistence
          (replaces deleted evkeep 8x multiplier):
          - Before identification (< 30 good checks, both 0 good and 9 good): subpx drops at 15,
            zrun drops at 45, quiet drops at 120 frames (no 8x delay on unconfirmed candidates).
          - Once identified (>= 30 good checks): 150 frames of moving-without-evidence never drop V!
       ========================================================================= */
    for (int mode = 1; mode <= 3; ++mode) {{
        uint32_t want_drop = (mode == 1) ? 15u : (mode == 2 ? 45u : 120u);

        /* Both 0 good checks AND 9 good checks (< 30, CHECKING) drop at want_drop without 8x inflation */
        for (int pre_good = 0; pre_good <= 9; pre_good += 9) {{
            fs_reset();
            reset_full_session("{b7['title']}", "{b7['ver']}");
            gvc_tick(sim_now);
            feed_b7_scans();
            if (pre_good) {{
                for (uint32_t f = 0u; f < 40u && !(V.ok && !strcmp(V.dec.name, "-ndc") && cv_mv_wgood == 9u); ++f) {{
                    sim_now += 33333ull;
                    step_physical_frame(1, 0, B8_COMP, 7000u + f);
                }}
                ASSERT(V.ok && !V.id && cv_mv_wgood == 9u);
            }}
            uint32_t lost0 = V.lost, drop_at = 0u;
            for (uint32_t f = 1u; f <= want_drop + 2u; ++f) {{
                sim_now += 33333ull;
                step_noev_frame(mode, f);
                if (V.lost > lost0) {{ drop_at = f; break; }}
            }}
            ASSERT(drop_at == want_drop);
        }}

        /* beta13 (beta12 CUSA13323): the buffer is not written at all (a menu / a video over the game): the same raw
           value in every cell says nothing about the decode. 300 such frames: no decode is failed, the decode index
           of the candidate stays (it may only step aside for another candidate) */
        {{
            fs_reset();
            reset_full_session("{b7['title']}", "{b7['ver']}");
            gvc_tick(sim_now);
            feed_b7_scans();
            ASSERT(V.ok && !V.id);
            uint64_t a0 = V.addr;
            uint32_t lost0 = V.lost;
            int hyp0 = mvw_hyp(a0);
            P.scans += 3u;   /* the last scans (a menu) did not see the game draw into it */
            noev_raw_live = 0;
            for (uint32_t f = 1u; f <= 300u; ++f) {{
                sim_now += 33333ull;
                step_noev_frame(mode, f);
            }}
            noev_raw_live = 1;
            ASSERT(V.lost == lost0 && mvw_hyp(a0) == hyp0 && !g_mvw_gaveup && !mvw_dead(a0));
        }}
        /* the same silence while the game does draw into the buffer (seen in the last complete game scan): evidence
           against the candidate, not its decodes: after 3 reports it is set aside like a failed candidate, the
           decode index kept, never dead for the session */
        {{
            fs_reset();
            reset_full_session("{b7['title']}", "{b7['ver']}");
            gvc_tick(sim_now);
            feed_b7_scans();
            ASSERT(V.ok && !V.id);
            uint64_t a0 = V.addr;
            uint32_t lost0 = V.lost;
            int hyp0 = mvw_hyp(a0);
            int ck = -1;
            for (int k = 0; k < g_mvc_n; k++) if (g_mvc[k].base == a0) ck = k;
            ASSERT(ck >= 0 && g_mvc[ck].fscan);
            /* the trace row is T#-only (writer unknown): without a real write seen by the scan there is no report at
               all, however long the silence lasts */
            ASSERT(g_mvc[ck].wdraws == 0u && g_mvc[ck].wscan == 0u);
            noev_raw_live = 0;
            for (uint32_t f = 1u; f <= 300u; ++f) {{
                sim_now += 33333ull;
                step_noev_frame(mode, 1000u + f);
            }}
            ASSERT(V.lost == lost0 && V.ok && !mvw_banned(a0, sim_now));
            g_mvc[ck].wdraws = 20u; g_mvc[ck].wscan = g_mvc[ck].fscan;   /* from here: the last complete scan saw the game write it */
            /* one complete scan backs one report: 300 silent moving frames after a single scan do not set it aside */
            noev_raw_live = 0;
            for (uint32_t f = 1u; f <= 300u; ++f) {{
                sim_now += 33333ull;
                step_noev_frame(mode, f);
            }}
            ASSERT(V.lost == lost0 && V.ok && !mvw_banned(a0, sim_now));
            /* a scan that sees the surface but no real write into it (a menu reads it) backs nothing */
            P.scans++; g_mvc[ck].fscan = P.scans; g_mvc[ck].wdraws = 0u;
            for (uint32_t f = 301u; f <= 500u; ++f) {{
                sim_now += 33333ull;
                step_noev_frame(mode, f);
            }}
            ASSERT(V.lost == lost0 && V.ok && !mvw_banned(a0, sim_now));
            /* three complete scans that do see the writes: the third report sets it aside */
            for (uint32_t f = 501u; f <= 1200u && V.lost == lost0; ++f) {{
                if (f == 501u || f == 700u || f == 900u) {{ P.scans++; g_mvc[ck].fscan = P.scans; g_mvc[ck].wscan = P.scans; g_mvc[ck].wdraws = 20u; }}
                sim_now += 33333ull;
                step_noev_frame(mode, f);
            }}
            noev_raw_live = 1;
            ASSERT(V.lost == lost0 + 1u && !V.ok && mvw_banned(a0, sim_now) == 1 && mvw_hyp(a0) == hyp0);
            ASSERT(!g_mvw_gaveup && !mvw_dead(a0));
        }}

        /* Once IDENTIFIED (>= 30 good checks on '-ndc'), 150 noev frames cause ZERO drops! */
        fs_reset();
        reset_full_session("{b7['title']}", "{b7['ver']}");
        gvc_tick(sim_now);
        feed_b7_scans();
        for (uint32_t f = 0u; f < 80u && !(V.ok && !strcmp(V.dec.name, "-ndc") && V.id == 1); ++f) {{
            sim_now += 33333ull;
            step_physical_frame(1, 0, B8_COMP, 7300u + f);
        }}
        ASSERT(V.ok && V.id == 1 && V.addr == B8_COMP && !strcmp(V.dec.name, "-ndc"));
        uint32_t lost0 = V.lost, gen0 = V.gen;
        for (uint32_t f = 0u; f < 150u; ++f) {{
            sim_now += 33333ull;
            step_noev_frame(mode, 7500u + f);
        }}
        ASSERT(V.ok && V.id == 1 && V.addr == B8_COMP && V.gen == gen0 && V.lost == lost0);
    }}
    printf("8 pre-id fast reject vs post-id hold: <30 good drops at 15/45/120 frames; identified (>=30 good) survives 150 noev frames\\n");
    return 0;
}}
"""
    return (
        KV.macro("PKT3")
        + h
        + fg_tbl
        + KV.macro("PASS_BARRIER")
        + KV.macro("SET_PASS")
        + decls
        + pstruct
        + funcs
        + gv_dfg
        + gv_mfg
        + gvc_blk
        + dfix
        + tm
        + main_body
    )


def build_cusa08519_walk_c(traces: dict) -> str:
    sys.path.insert(0, str(HERE))
    import test_searchmode as SM

    c85 = traces["cusa08519_beta8"]
    drv = SM.DRIVER_C
    cut = drv.index("static void run_t5_r1(")
    pre = drv[:cut]
    # Map the 0x08a0000000..0x08d0000000 GPU range used by CUSA08519
    pre = pre.replace(
        "if (a >= 0x0700000000ull && a < 0x0701000000ull) {",
        "if (a >= 0x08a0000000ull && a < 0x08e0000000ull) { *out_s = a & ~0xFFFFull; *out_e = (a & ~0xFFFFull) + 0x2000000ull; *out_direct = 1; return 1; }\n    if (a >= 0x0700000000ull && a < 0x0701000000ull) {",
    )
    hook = 'fs_set(GV_DIR "/profile", "*\\n");'
    pre = pre.replace(
        hook,
        hook
        + '\n    if (g_mvfg_txt) fs_set(GV_DIR "/mv_fg", g_mvfg_txt);'
        + '\n    if (g_depthfg_txt) fs_set(GV_DIR "/depth_fg", g_depthfg_txt);'
        + '\n    if (g_depthprobe_txt) fs_set(GV_DIR "/depth_probe", g_depthprobe_txt);'
        + '\n    g_mvfg_txt = NULL; g_depthfg_txt = NULL; g_depthprobe_txt = NULL;',
    )
    pre = pre.replace(
        "static void reset_runtime(",
        "static const char *g_mvfg_txt = NULL, *g_depthfg_txt = NULL, *g_depthprobe_txt = NULL;\nstatic void reset_runtime(",
        1,
    )

    body = f"""
static void run_cusa08519_replay(void) {{
    const uint64_t Z_MAIN = {c85['z_addr']}ull;
    const uint64_t V_PIN  = {c85['v_addr']}ull;
    const uint64_t Z_SHAD = 0x08c0a30000ull;
    const uint64_t COL_RT = 0x08c1000000ull;

    size_t words = 128u * 1024u;
    uint32_t *dcb = (uint32_t *)calloc(words, sizeof(uint32_t));
    ASSERT(dcb != NULL);
    g_host_lo1 = (uintptr_t)dcb;
    g_host_hi1 = g_host_lo1 + words * sizeof(uint32_t);

    // Build 1-submit-call, 21-IB frame matching beta8run CUSA08519 ("1 submit calls, 1 entries, 21 IBs"):
    // IBs 0..6: early 128x128 Z32F shadow-map draws (where 1-frame walk previously aborted at dw ~18690!)
    // IBs 7..13: main G-buffer Z32F (08a2710000) + colour draws
    // IBs 14..20: velocity 16_16 FLOAT (08c2610000) + post-process sample
    uint32_t *ibs[21];
    uint32_t ib_dw[21];
    for (int i = 0; i < 21; ++i) {{
        ibs[i] = dcb + (uint32_t)((i + 1) * 4096);
        uint32_t k = 0;
        if (i < 7) {{
            emit_depth(ibs[i], &k, Z_SHAD);
            ibs[i][k - 8] = (128u / 8u - 1u) | ((128u / 8u - 1u) << 11);
            ibs[i][k - 5] = 128u * 128u / 64u - 1u;
            emit_draws(ibs[i], &k, 20);
        }} else if (i < 14) {{
            emit_depth(ibs[i], &k, Z_MAIN);
            emit_cb0(ibs[i], &k, COL_RT, 1920u, 1080u, 10u, 0u);
            emit_draws(ibs[i], &k, 30);
        }} else {{
            emit_depth(ibs[i], &k, Z_MAIN);
            emit_cb0(ibs[i], &k, V_PIN, 1920u, 1080u, 5u, 7u);
            emit_tsharp_sample(ibs[i], &k, 0x00Cu, V_PIN, 1920u, 1080u);
            emit_draws(ibs[i], &k, 25);
        }}
        ib_dw[i] = k;
    }}
    uint32_t n = 0;
    for (int i = 0; i < 21; ++i) {{
        uint64_t iba = (uint64_t)(uintptr_t)ibs[i];
        dcb[n++] = PKT3_RAW(0x3F, 2);   // OP_INDIRECT_BUFFER
        dcb[n++] = (uint32_t)iba;
        dcb[n++] = (uint32_t)(iba >> 32);
        dcb[n++] = ib_dw[i];
    }}

    g_mvfg_txt = "{c85['pin_line'].strip()}\\n";
    reset_runtime("{c85['title']}", "{c85['ver']}", NULL, NULL, NULL);
    ASSERT(g_mvfg == 1 && g_zfg == 1 && g_gvwide == 0 && g_mvsearch == 0 && gv_resumable_walk() == 1);

    // Simulate 30 fps frame cadence (33.3 ms -> 5 ms piece budget) + clock step so piece 1 aborts inside shadow IBs!
    g_flip_dt_us = 33333u;
    g_scan_state = 1;
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    int frames_run = 0;
    for (int fr = 0; fr < 120 && g_scan_state == 1; ++fr) {{
        g_now += 33333ull;
        void *dcbs[1] = {{ dcb }};
        uint32_t szs[1] = {{ n * 4u }};
        g_clock_step_per_pkt = 400u;
        gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
        gv_frame_end();
        g_clock_step_per_pkt = 0;
        frames_run++;
    }}
    ASSERT(g_scan_state == 2 && g_scan_rs.pieces >= 2u && g_scan_rs.result == PM4_RS_DONE);
    g_now += 10000u;
    gv_io_tick();

    // Even with 0 camera motion (standing completely still), both Z and pinned V are found & trusted!
    ASSERT(Z.ok == 1 && Z.addr == Z_MAIN);
    ASSERT(V.ok == 1 && !V.wide && V.addr == V_PIN && gv_mvfg_trusted(V.gen) == 1);
    printf("5 beta8run CUSA08519 replay: 1-call 21-IB frame walked in %u pieces (%d frames) -> Z=%010llx + pinned V=%010llx found & trusted while static\\n",
           g_scan_rs.pieces, frames_run, (unsigned long long)Z.addr, (unsigned long long)V.addr);

    // 7. Review item 5 (2a): pinned mv_fg auto-gv_wide fallback safety:
    //    - gv_wide_possible() == 1 for own-pinned mv_fg title so canvas_setup stages gmv_splat_w upfront
    //    - If gmv_splat_w was NOT staged (gv_wide_code_ready(0)), 8 absent scans log & fall back to standard search (g_gvwide_fg == 0)
    //    - If gmv_splat_w WAS staged (gv_wide_code_ready(1)), 8 absent scans safely enable g_gvwide_fg == 1 and pick wide 960x540 V!
    const uint64_t V_WIDE = 0x08c2800000ull;
    for (int i = 14; i < 21; ++i) {{
        uint32_t k = 0;
        emit_depth(ibs[i], &k, Z_MAIN);
        emit_cb0(ibs[i], &k, V_WIDE, 960u, 540u, 5u, 7u);
        emit_tsharp_sample(ibs[i], &k, 0x00Cu, V_WIDE, 960u, 540u);
        emit_draws(ibs[i], &k, 25);
        ib_dw[i] = k;
        dcb[i * 4 + 3] = k;
    }}
    for (int staged = 0; staged <= 1; ++staged) {{
        g_mvfg_txt = "{c85['pin_line'].strip()}\\n";
        reset_runtime("{c85['title']}", "{c85['ver']}", NULL, NULL, NULL);
        ASSERT(gv_wide_possible() == 1 && g_gvwide_fg == 0);
        gv_wide_code_ready(staged);
        g_flip_dt_us = 16667u;
        for (int sc = 0; sc < 8; ++sc) {{
            g_scan_state = 1;
            g_now += 2100000ull;
            void *dcbs[1] = {{ dcb }};
            uint32_t szs[1] = {{ n * 4u }};
            gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
            gv_frame_end();
            ASSERT(g_scan_state == 2 && g_scan_rs.result <= 1);
            g_now += 10000ull;
            gv_io_tick();
        }}
        if (!staged) {{
            ASSERT(g_mv_npin == 0u && g_gvwide_fg == 0 && !V.ok);
            ASSERT(log_seen("gmv_splat_w code slot not staged, falling back to standard search without gv_wide"));
        }} else {{
            ASSERT(g_mv_npin == 0u && g_gvwide_fg == 1 && V.ok && V.wide && V.addr == V_WIDE);
        }}
    }}
    printf("7 pin fallback guard (2a): unstaged slot stays standard (g_gvwide_fg=0); staged slot switches to gv_wide & picks 960x540 %010llx\\n",
           (unsigned long long)V_WIDE);
    free(dcb);
}}

static void emit_depth_wh(uint32_t *dcb, uint32_t *n, uint64_t zva, uint32_t w, uint32_t h) {{
    uint32_t ah = (h + 7u) & ~7u;
    emit_ctx(dcb, n, CTX_DB_Z_INFO, 3u | (2u << 20));
    emit_ctx(dcb, n, CTX_DB_Z_READ_BASE, (uint32_t)(zva >> 8));
    emit_ctx(dcb, n, CTX_DB_Z_WRITE_BASE, (uint32_t)(zva >> 8));
    emit_ctx(dcb, n, CTX_DB_DEPTH_SIZE, ((w / 8u - 1u) & 0x7FFu) | (((ah / 8u) - 1u) << 11));
    emit_ctx(dcb, n, CTX_DB_DEPTH_SIZE + 1u, (w * ah) / 64u - 1u);
    emit_ctx(dcb, n, CTX_PA_SC_SCREEN_SCISSOR_BR, w | (h << 16));
    emit_ctx(dcb, n, CTX_DB_DEPTH_CONTROL, (1u << 1) | (1u << 2) | (4u << 4));
}}

static void run_one_scan_dcb(uint32_t *dcb, uint32_t ndw, uint64_t pkt_step) {{
    void *od[GV_MAXE]; uint32_t os[GV_MAXE]; void *oc[GV_MAXE]; uint32_t ocs[GV_MAXE];
    void *dcbs[1] = {{ dcb }};
    uint32_t szs[1] = {{ ndw * 4u }};
    g_scan_state = 1;
    g_now += 2500000ull;
    g_clock_step_per_pkt = pkt_step;
    gv_rewrite(1u, dcbs, szs, NULL, NULL, od, os, oc, ocs, 1);
    gv_frame_end();
    g_clock_step_per_pkt = 0;
    if (g_scan_state == 1) {{
        /* Force structure change on next frame so partial scan publishes immediately with PM4_RS_CHANGED */
        uint32_t short_dcb[64];
        uint32_t sn = 0;
        emit_depth_wh(short_dcb, &sn, 0x08a2710000ull, 1920u, 1080u);
        emit_draws(short_dcb, &sn, 10);
        void *s_dcbs[1] = {{ short_dcb }};
        uint32_t s_szs[1] = {{ sn * 4u }};
        for (int f = 0; f < 8 && g_scan_state == 1; ++f) {{
            g_now += 33333ull;
            gv_rewrite(1u, s_dcbs, s_szs, NULL, NULL, od, os, oc, ocs, 1);
            gv_frame_end();
        }}
    }}
    ASSERT(g_scan_state == 2);
    g_now += 10000ull;
    gv_io_tick();
}}

static void run_scan2_review_cases(void) {{
    const uint64_t Z_A    = 0x08a2710000ull;
    const uint64_t Z_B    = 0x08a3800000ull;
    const uint64_t Z_HALF = 0x08a5000000ull;
    const uint64_t Z_SHAD = 0x08c0a30000ull;
    const uint64_t V_PIN  = 0x08c2610000ull;
    const uint64_t V_STD  = 0x08c3100000ull;

    size_t words = 64u * 1024u;
    uint32_t *dcb = (uint32_t *)calloc(words, sizeof(uint32_t));
    ASSERT(dcb != NULL);
    g_host_lo1 = (uintptr_t)dcb;
    g_host_hi1 = g_host_lo1 + words * sizeof(uint32_t);

    /* -------------------------------------------------------------------------
       (a) zkeep:
         - Z.ok == 0: 1920x1080 depth Z_A is taken immediately on first scan;
         - working 1920x1080 Z_A is NOT replaced by 960x540 Z_HALF in a 36-draw frame;
         - working Z_A (still z-tested in frame) is NOT replaced on 1st complete scan preferring Z_B,
           IS replaced on 2nd consecutive complete scan preferring Z_B;
         - when Z.ok == 0 again (dropped), new depth is taken immediately on 1st scan;
         - unusable 2048x2048 first depth is immediately replaced by usable 1920x1080 depth even on a partial scan;
         - freed/unmapped depth in SEARCH mode (!g_search_locked) is dropped by searchmode_tick so new depth is taken.
       ------------------------------------------------------------------------- */
    g_depthfg_txt = "CUSA13323\\n";
    reset_runtime("CUSA13323", "02.19", NULL, NULL, NULL);
    ASSERT(!Z.ok);

    /* 1. Z.ok == 0 -> Z_A taken immediately */
    uint32_t n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_draws(dcb, &n, 120);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && Z.w == 1920u && Z.h == 1080u && Z.found == 1u);

    /* 2. 36-draw frame writing 960x540 Z_HALF -> Z_A kept */
    n = 0;
    emit_depth_wh(dcb, &n, Z_HALF, 960u, 540u);
    emit_draws(dcb, &n, 36);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && Z.w == 1920u && Z.h == 1080u && Z.found == 1u);

    /* 3. Complete game frame where Z_A is still z-tested (30 draws) and Z_B has 150 draws:
          1st complete scan -> Z_A kept; 2nd consecutive complete scan -> Z_B replaces Z_A */
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_draws(dcb, &n, 30);
    emit_depth_wh(dcb, &n, Z_B, 1920u, 1080u);
    emit_draws(dcb, &n, 150);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && Z.found == 1u);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_B && Z.w == 1920u && Z.h == 1080u && Z.found == 2u);

    /* 4. Z.ok == 0 -> Z_A taken immediately on single scan */
    gv_zfg_invalid(Z.gen);
    ASSERT(Z.ok == 0);
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_draws(dcb, &n, 120);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && Z.found == 3u);

    /* 5. Unusable 2048x2048 first depth does NOT block usable 1920x1080 depth on a partial scan */
    g_depthfg_txt = "CUSA00207\\n";
    reset_runtime("CUSA00207", "01.09", NULL, NULL, NULL);
    n = 0;
    emit_depth_wh(dcb, &n, Z_SHAD, 2048u, 2048u);
    emit_draws(dcb, &n, 80);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_SHAD && Z.w == 2048u);
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_draws(dcb, &n, 300);
    run_one_scan_dcb(dcb, n, 150u);   /* aborts mid-frame -> partial scan */
    ASSERT(Z.ok == 1 && Z.addr == Z_A && Z.w == 1920u && Z.h == 1080u);

    /* 6. Unmapped depth in SEARCH mode (!g_search_locked) is invalidated by searchmode_tick */
    g_depthfg_txt = "CUSA13323\\n";
    reset_runtime("CUSA13323", "02.19", NULL, NULL, NULL);
    n = 0;
    emit_depth_wh(dcb, &n, SIM_Z_ADDR, 1920u, 1080u);
    emit_draws(dcb, &n, 120);
    run_one_scan_dcb(dcb, n, 0);
    uint32_t tdesc[8], zbytes = 0, zgen = 0; uint64_t zout = 0; int zrev = 0;
    ASSERT(gv_zfg_target(tdesc, &zout, &zbytes, &zrev, &zgen) == 1 && !gv_search_locked());
    g_z_mapped = 0;
    Z.mem_frames = 60u;
    ASSERT(gv_zfg_target(tdesc, &zout, &zbytes, &zrev, &zgen) == 0);
    g_now += 10000ull;
    gv_io_tick();
    ASSERT(Z.ok == 0 && Z.want_scan == 1);
    printf("9 zkeep (a): 1920x1080 kept vs 36-draw 960x540 & 1 complete scan, switches on 2nd; Z.ok=0/unusable/unmapped replace at once\\n");
    /* 7. zuse (beta14 CUSA13323, scan 20): no target yet; a complete game frame where a 960x540 depth has five times the
          z-tested draws of the 1920x1080 one. The canvas reads only display-size depth: the 1920x1080 target is taken */
    g_depthfg_txt = "CUSA13323\\n";
    reset_runtime("CUSA13323", "02.19", NULL, NULL, NULL);
    ASSERT(!Z.ok);
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_draws(dcb, &n, 30);
    emit_depth_wh(dcb, &n, Z_HALF, 960u, 540u);
    emit_draws(dcb, &n, 150);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && Z.w == 1920u && Z.h == 1080u);

    /* 8. zuse: a depth target the canvas cannot read is not 'found' for the scanner. Only a 960x540 depth in the game
          frame: it is published as before, but the next scan comes at the search pace, not after ZFG_REFRESH_US (120 s);
          with a 1920x1080 target the scanner rests */
    gv_zfg_invalid(Z.gen);
    ASSERT(Z.ok == 0);
    n = 0;
    emit_depth_wh(dcb, &n, Z_HALF, 960u, 540u);
    emit_draws(dcb, &n, 150);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_HALF && Z.w == 960u && !z_have());
    g_scan_state = 0; P.t_scan = g_now;
    g_now += 20000000ull;
    gv_io_tick();
    ASSERT(g_scan_state == 1);
    pm4_resume_abort(&R.rs); g_scan_state = 0;
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_draws(dcb, &n, 150);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && z_have());
    g_scan_state = 0; P.t_scan = g_now;
    g_now += 20000000ull;
    gv_io_tick();
    ASSERT(g_scan_state == 0);
    /* 8b. review 7: the working 1920x1080 target is gone from the frame (the scene now renders at 960x540): one
           complete scan without it keeps it, the second in a row drops it; the unreadable one is then published and
           the scanner does not rest on it */
    ASSERT(Z.ok == 1 && Z.addr == Z_A);
    n = 0;
    emit_depth_wh(dcb, &n, Z_HALF, 960u, 540u);
    emit_draws(dcb, &n, 150);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && Z.id_miss == 1u && z_have());
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.addr == Z_HALF && !z_have());
    /* 8c. review (beta 15): the address of the working single-sample target now holds an MSAA depth of the same size:
           a different surface, the old identity is dropped at the first complete scan */
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_draws(dcb, &n, 150);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(Z.ok == 1 && Z.addr == Z_A && z_have());
    {{
        uint32_t lost0 = Z.lost;
        n = 0;
        emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
        emit_ctx(dcb, &n, CTX_DB_Z_INFO, 3u | (2u << 20) | (2u << 2));   /* 4 samples */
        emit_draws(dcb, &n, 150);
        run_one_scan_dcb(dcb, n, 0);
        ASSERT(Z.lost == lost0 + 1u && !z_have());
    }}
    /* 9. zuse review: two readable 1920x1080 depth targets in a complete frame; the first is the one the TAA pass
          reads but has no z-tested draw (clear only), the second has 60 z-tested draws: the second is picked */
    {{
        static pm4_frame_t zf;
        memset(&zf, 0, sizeof(zf));
        zf.nrt = 2u; zf.draws = 200u;
        zf.rt[0].d.depth = 1; zf.rt[0].d.fmt = 3u; zf.rt[0].w = 1920u; zf.rt[0].h = 1080u; zf.rt[0].base = Z_B;
        zf.rt[0].zfunc[7] = 1u; zf.rt[0].score = 60;
        zf.rt[1].d.depth = 1; zf.rt[1].d.fmt = 3u; zf.rt[1].w = 1920u; zf.rt[1].h = 1080u; zf.rt[1].base = Z_A;
        zf.rt[1].zfunc[3] = 60u; zf.rt[1].zdraws = 60u; zf.rt[1].score = 50;
        int old_boost = g_taa_boost; uint64_t old_td = g_taa_depth;
        g_taa_boost = 1; g_taa_depth = Z_B;
        ASSERT(!z_evidence(&zf.rt[0]) && z_evidence(&zf.rt[1]));
        ASSERT(z_pick(&zf) == 1);
        zf.rt[1].zfunc[3] = 0u;                 /* nothing z-tested in the frame: the old order (the TAA-read one) */
        ASSERT(z_pick(&zf) == 0);
        g_taa_boost = old_boost; g_taa_depth = old_td;
    }}
    printf("9b zuse: display-size depth wins over a half-size one; an unreadable depth keeps the scanner searching\\n");


    /* -------------------------------------------------------------------------
       (c) Pin identification & identity revocation (replaces deleted 10 s softban):
         - CUSA08519 own mv= pin is immediately IDENTIFIED (V.id == 1), stays held while present
           in complete game scans, and is revoked when absent in 2 complete game scans.
         - Unpinned standard CHECKING candidate dropped before 30 good checks stays banned for 60 s.
       ------------------------------------------------------------------------- */
    g_mvfg_txt = "CUSA08519 mv=08c2610000\\n";
    reset_runtime("CUSA08519", "01.32", NULL, NULL, NULL);
    ASSERT(g_mv_npin == 1 && g_mv_pin[0] == V_PIN && !g_mv_pin_hint);
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_cb0(dcb, &n, V_PIN, 1920u, 1080u, 5u, 7u);
    emit_tsharp_sample(dcb, &n, 0x00Cu, V_PIN, 1920u, 1080u);
    emit_draws(dcb, &n, 160);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(V.ok == 1 && V.addr == V_PIN && V.id == 1 && V.pinned == 1 && gv_mvfg_trusted(V.gen) == 1);

    /* Present in subsequent complete scan -> stays held without drops */
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(V.ok == 1 && V.addr == V_PIN && V.id == 1 && V.lost == 0u);

    /* Disappears from 2 complete game scans -> identity revoked! */
    uint32_t n_nopin = 0;
    emit_depth_wh(dcb, &n_nopin, Z_A, 1920u, 1080u);
    emit_cb0(dcb, &n_nopin, 0x08c1000000ull, 1920u, 1080u, 10u, 0u);
    dcb[n_nopin++] = PKT3_RAW(0x76, 8); dcb[n_nopin++] = 0x00Cu;
    for (int z = 0; z < 8; z++) dcb[n_nopin++] = 0u;
    emit_draws(dcb, &n_nopin, 160);
    run_one_scan_dcb(dcb, n_nopin, 0);
    ASSERT(V.ok == 1 && V.id_miss == 1u);
    run_one_scan_dcb(dcb, n_nopin, 0);
    ASSERT(V.ok == 0 && V.id == 0 && V.lost == 1u);

    /* Unpinned candidate on CUSA08519 (mv_fg with gv_wide 'diag': standard gate without own pin) */
    g_mvfg_txt = "CUSA08519\\n";
    reset_runtime("CUSA08519", "01.32", NULL, "CUSA08519 diag\\n", NULL);
    ASSERT(g_mvfg == 1 && g_gvwide_fg == 0 && g_mv_npin == 0);
    n = 0;
    emit_depth_wh(dcb, &n, Z_A, 1920u, 1080u);
    emit_cb0(dcb, &n, V_STD, 1920u, 1080u, 5u, 7u);
    emit_tsharp_sample(dcb, &n, 0x00Cu, V_STD, 1920u, 1080u);
    emit_draws(dcb, &n, 160);
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(V.ok == 1 && V.addr == V_STD && !V.pinned);
    uint64_t t_drop = g_now;
    gv_mvfg_invalid_gen(V.gen);
    g_now += 1000ull;
    gv_io_tick();
    ASSERT(V.ok == 0);
    g_now = t_drop + 2500000ull;   /* +5.0 s: consumes ban request -> banned for 60 s */
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(V.ok == 0);
    g_now = t_drop + 7700000ull;   /* +10.2 s: unpinned candidate is STILL banned */
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(V.ok == 0);
    g_now = t_drop + 63500000ull;  /* +66.0 s (> 5 s + 60 s): 60 s ban expired -> picked again */
    run_one_scan_dcb(dcb, n, 0);
    ASSERT(V.ok == 1 && V.addr == V_STD);
    printf("10 pin-id & identity (c): own mv= pin identified immediately & revoked on 2 missing scans; unpinned banned 60 s\\n");

    /* -------------------------------------------------------------------------
       (d) pinscope:
         - File "CUSA08519 mv=08c2610000\\n":
           * unlisted title (CUSA13323, both standalone and armed via depth_fg): g_mv_npin == 0;
           * CUSA08519: g_mv_npin == 1, g_mv_pin[0] == 0x08c2610000, g_mv_pin_hint == 0.
         - File "CUSA08519 mv=08c2610000\\nCUSA13323\\n":
           * CUSA13323: g_mv_npin == 0, searched by default (g_gvwide_fg == 1);
           * CUSA11456 (family sibling of CUSA13323): g_mv_npin == 0, g_mv_pin_hint == 0;
           * CUSA13323 + depth_probe="CUSA13323\\n": g_mv_npin == 0;
           * CUSA13323 + depth_probe="CUSA13323 mv=1524c80000\\n": g_mv_npin == 1 (0x1524c80000 only);
           * CUSA03041 (family sibling of CUSA08519): g_mv_npin == 1, g_mv_pin_hint == 1;
           * CUSA08519: g_mv_npin == 1, g_mv_pin[0] == 0x08c2610000, g_mv_pin_hint == 0.
       ------------------------------------------------------------------------- */
    g_scan_only = 1; gv_scan_only_stop(NULL);
    strcpy(g_cur_title, "CUSA13323"); strcpy(g_cur_ver, "02.19");
    fs_clear();
    fs_set(GV_DIR "/mv_fg", "CUSA08519 mv=08c2610000\\n");
    ASSERT(gv_probe_load(test_gv_alloc) == 0 && g_mv_npin == 0 && g_mv_pin_hint == 0);

    g_mvfg_txt = "CUSA08519 mv=08c2610000\\n";
    g_depthfg_txt = "CUSA13323\\n";
    reset_runtime("CUSA13323", "02.19", NULL, NULL, NULL);
    ASSERT(g_mv_npin == 0 && g_mv_pin_hint == 0 && g_zfg == 1 && g_mvfg == 0);

    g_mvfg_txt = "CUSA08519 mv=08c2610000\\n";
    reset_runtime("CUSA08519", "01.32", NULL, NULL, NULL);
    ASSERT(g_mv_npin == 1 && g_mv_pin[0] == V_PIN && g_mv_pin_hint == 0 && g_gvwide == 0);

    const char *MV_TWO = "CUSA08519 mv=08c2610000\\nCUSA13323\\n";
    g_mvfg_txt = MV_TWO;
    reset_runtime("CUSA13323", "02.19", NULL, NULL, NULL);
    ASSERT(g_mv_npin == 0 && g_mv_pin_hint == 0 && g_gvwide_fg == 1 && g_mvsearch == 1);

    g_mvfg_txt = MV_TWO;
    reset_runtime("CUSA11456", "01.00", NULL, NULL, NULL);
    ASSERT(g_mv_npin == 0 && g_mv_pin_hint == 0 && g_gvwide_fg == 1 && g_mvsearch == 1);

    g_mvfg_txt = MV_TWO;
    g_depthprobe_txt = "CUSA13323\\n";
    reset_runtime("CUSA13323", "02.19", NULL, NULL, NULL);
    ASSERT(g_probe_diag == 1 && g_mv_npin == 0 && g_mv_pin_hint == 0);

    g_mvfg_txt = MV_TWO;
    g_depthprobe_txt = "CUSA13323 mv=1524c80000\\n";
    reset_runtime("CUSA13323", "02.19", NULL, NULL, NULL);
    ASSERT(g_probe_diag == 1 && g_mv_npin == 1 && g_mv_pin[0] == 0x1524c80000ull && g_mv_pin_hint == 0);

    g_mvfg_txt = MV_TWO;
    reset_runtime("CUSA03041", "01.00", NULL, NULL, NULL);
    ASSERT(g_mv_npin == 1 && g_mv_pin[0] == V_PIN && g_mv_pin_hint == 1 && g_gvwide_fg == 1);

    g_mvfg_txt = MV_TWO;
    reset_runtime("CUSA08519", "01.32", NULL, NULL, NULL);
    ASSERT(g_mv_npin == 1 && g_mv_pin[0] == V_PIN && g_mv_pin_hint == 0 && g_gvwide == 0);
    printf("11 pinscope (d): unlisted/CUSA13323/family-CUSA11456 get g_mv_npin=0; CUSA08519 keeps own pin, CUSA03041 gets hint\\n");

    free(dcb);
}}

int main(int argc, char **argv) {{
    if (argc > 1) snprintf(g_bb_dir, sizeof(g_bb_dir), "%s", argv[1]);
    run_cusa08519_replay();
    run_scan2_review_cases();
    return 0;
}}
"""
    return SM.COMMON_H, pre + body


def build_pm4_snap_c(direct_read: bool = False) -> str:
    pm4_c = (SRC / "pm4scan.c").read_text(encoding="utf-8")
    if direct_read:
        old_fn = pm4_c[pm4_c.index("static void pm4_snap_raw("):pm4_c.index("\n}\n", pm4_c.index("static void pm4_snap_raw(")) + 3]
        pm4_c = pm4_c.replace(
            old_fn,
            "static void pm4_snap_raw(uint32_t *dst, const uint32_t *src, uint32_t dw)\n{\n"
            "    if (dw > PM4_TBL_DW) dw = PM4_TBL_DW;\n"
            "    for (uint32_t i = 0; i < dw; ++i) dst[i] = src[i];\n"
            "}\n",
            1,
        )
    return r"""
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
__declspec(dllimport) int __stdcall VirtualProtect(void *, size_t, unsigned long, unsigned long *);
__declspec(dllimport) int __stdcall VirtualFree(void *, size_t, unsigned long);
static uint8_t *alloc_guarded_16k(uintptr_t *out_end) {
    uint8_t *p = (uint8_t *)VirtualAlloc(NULL, 0x8000u, 0x3000u, 0x04u);
    if (!p) return NULL;
    unsigned long oldp = 0;
    if (!VirtualProtect(p + 0x4000u, 0x4000u, 0x01u /* PAGE_NOACCESS */, &oldp)) return NULL;
    *out_end = (uintptr_t)(p + 0x4000u);
    return p;
}
static void free_guarded_16k(uint8_t *p) { VirtualFree(p, 0, 0x8000u); }
#else
#include <sys/mman.h>
/* mmap only guarantees 4 KB alignment: map 48 KB and align to 16 KB inside it */
static uint8_t *g_guard_base = NULL;
static uint8_t *alloc_guarded_16k(uintptr_t *out_end) {
    uint8_t *base = (uint8_t *)mmap(NULL, 0xC000u, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (base == MAP_FAILED) return NULL;
    uint8_t *p = (uint8_t *)(((uintptr_t)base + 0x3FFFu) & ~(uintptr_t)0x3FFFu);
    if (mprotect(p + 0x4000u, 0x4000u, PROT_NONE) != 0) return NULL;
    g_guard_base = base;
    *out_end = (uintptr_t)(p + 0x4000u);
    return p;
}
static void free_guarded_16k(uint8_t *p) { (void)p; munmap(g_guard_base, 0xC000u); g_guard_base = NULL; }
#endif

#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define PKT3_H(op, nb) (0xC0000000u | (((uint32_t)(nb) - 1u) << 16) | ((uint32_t)(op) << 8))

#include "pm4scan.h"
""" + pm4_c + r"""

static uintptr_t g_page_lo = 0, g_page_end = 0;
static uintptr_t g_cmd_lo = 0, g_cmd_end = 0;
static uint32_t g_oob_queries = 0;
static uint64_t g_fake_clk = 1000u;

static int snap_rd(const void *p, size_t len, void *u) {
    (void)u;
    uintptr_t a = (uintptr_t)p;
    if (a >= g_page_lo && a < g_page_end) {
        if (len > g_page_end - a) { g_oob_queries++; return 0; }
        return 1;
    }
    if (a >= g_page_end && a < g_page_end + 0x4000u) { g_oob_queries++; return 0; }
    if (a >= g_cmd_lo && len <= g_cmd_end - g_cmd_lo && a - g_cmd_lo <= g_cmd_end - g_cmd_lo - len) return 1;
    return 0;
}
static uint64_t snap_clk(void *u) { (void)u; return ++g_fake_clk; }

static void mk_tsharp_tex(uint32_t t[8], uint64_t va, uint32_t w, uint32_t h, uint32_t dfmt, uint32_t nfmt, uint32_t tile) {
    memset(t, 0, 32u);
    t[0] = (uint32_t)(va >> 8);
    t[1] = ((uint32_t)(va >> 40) & 0x3Fu) | (dfmt << 20) | (nfmt << 26);
    t[2] = (w - 1u) | ((h - 1u) << 14);
    t[3] = (9u << 28) | ((tile & 0x1Fu) << 20);
    t[4] = (w - 1u) << 13;
}
static void mk_vsharp_cb(uint32_t v[4], uint64_t va, uint32_t bytes) {
    v[0] = (uint32_t)va;
    v[1] = ((uint32_t)(va >> 32) & 0xFFFFu) | (16u << 16);
    v[2] = bytes / 16u;
    v[3] = 0x20077facu;
}

int main(void) {
    uintptr_t page_end = 0;
    uint8_t *page = alloc_guarded_16k(&page_end);
    ASSERT(page != NULL && (page_end & 0x3FFFu) == 0u);
    g_page_lo = (uintptr_t)page;
    g_page_end = page_end;

    uint32_t cmd[512];
    g_cmd_lo = (uintptr_t)cmd;
    g_cmd_end = (uintptr_t)(cmd + 512);

    /* Test offsets from end of readable 16 KB page (next page is hardware PAGE_NOACCESS / PROT_NONE):
       8 and 32 dwords (exact 8/32 checks) plus 8B-aligned non-16B-aligned 10 dwords (8-dw check, p&15==8)
       and 34 dwords (32-dw check, p&15==8). */
    const uint32_t dws[4] = { 8u, 32u, 10u, 34u };
    for (int ci = 0; ci < 4; ++ci) {
        uint32_t ndw = dws[ci];
        memset(page, 0, 0x4000u);
        uint32_t *tb = (uint32_t *)(page_end - (size_t)ndw * 4u);

        mk_tsharp_tex(tb + 0, 0x08c2610000ull, 1920u, 1080u, 5u, 7u, 14u);   /* 16_16 FLOAT velocity */
        if (ndw >= 32u) {
            mk_tsharp_tex(tb + 8, 0x08a2710000ull, 1920u, 1080u, 4u, 7u, 2u);    /* Z32F depth */
            mk_vsharp_cb(tb + 16, 0x1800002000ull, 512u);                        /* V# camera CB */
            mk_tsharp_tex(tb + 24, 0x08c4370000ull, 1920u, 1080u, 12u, 7u, 14u); /* RGBA16F right up to page_end-4! */
        }

        /* Count direct scalar tsharp_match hits on the checked table prefix (8 or 32 dwords) */
        static pm4_frame_t fd;
        memset(&fd, 0, sizeof(fd));
        fd.mode = PM4_FULL; fd.readable = snap_rd; fd.clock = snap_clk;
        fd.budget_us = 100000u; fd.max_dwords = 1u << 20;
        pm4_frame_begin(&fd);
        uint32_t checked = readable_table_dwords(&fd, tb);
        ASSERT(checked == ndw);
        for (uint32_t j = 0; j + 8u <= checked; j += 2u) tsharp_match(&fd, tb + j, 0);
        uint32_t direct_hits = fd.tsharp_hits;
        ASSERT(direct_hits == (ndw >= 32u ? 3u : 1u));

        /* Build PM4 stream binding tb as PS + CS user-data table and issuing draw + CS dispatch */
        uint32_t *p = cmd;
        uint64_t tva = (uint64_t)(uintptr_t)tb;
        uint32_t ah = 1088u;
        *p++ = PKT3_H(0x69, 2); *p++ = CTX_DB_Z_INFO; *p++ = 3u | (2u << 20);
        *p++ = PKT3_H(0x69, 2); *p++ = CTX_DB_Z_READ_BASE; *p++ = (uint32_t)(0x08a2710000ull >> 8);
        *p++ = PKT3_H(0x69, 2); *p++ = CTX_DB_Z_WRITE_BASE; *p++ = (uint32_t)(0x08a2710000ull >> 8);
        *p++ = PKT3_H(0x69, 3); *p++ = CTX_DB_DEPTH_SIZE;
        *p++ = (1920u / 8u - 1u) | ((ah / 8u - 1u) << 11); *p++ = (1920u * ah) / 64u - 1u;
        *p++ = PKT3_H(0x69, 2); *p++ = CTX_PA_SC_SCREEN_SCISSOR_BR; *p++ = 1920u | (1080u << 16);
        *p++ = PKT3_H(0x69, 2); *p++ = CTX_DB_DEPTH_CONTROL; *p++ = 0x6u;
        *p++ = PKT3_H(0x76, 3); *p++ = SH_USER_DATA_PS_0 + 2u; *p++ = (uint32_t)tva; *p++ = (uint32_t)(tva >> 32);
        *p++ = PKT3_H(0x2D, 1); *p++ = 3u;
        *p++ = PKT3_H(0x76, 4); *p++ = SH_COMPUTE_NUM_THREAD_X; *p++ = 8u; *p++ = 8u; *p++ = 1u;
        *p++ = PKT3_H(0x76, 3); *p++ = SH_COMPUTE_USER_DATA_0 + 2u; *p++ = (uint32_t)tva; *p++ = (uint32_t)(tva >> 32);
        *p++ = PKT3_H(0x15, 4); *p++ = 240u; *p++ = 135u; *p++ = 1u; *p++ = 1u;

        static pm4_frame_t f;
        memset(&f, 0, sizeof(f));
        f.mode = PM4_FULL; f.readable = snap_rd; f.clock = snap_clk;
        f.budget_us = 100000u; f.max_dwords = 1u << 20;
        f.cam_on = 1; f.taa_on = 1;
        pm4_frame_begin(&f); pm4_call_begin(&f);
        pm4_walk_entry(&f, cmd, (uint32_t)(p - cmd), 0);
        pm4_rank(&f, 1920u, 1080u);

        ASSERT(f.abort == PM4_OK && f.tables_read == 1u);
        ASSERT(f.tsharp_hits == direct_hits);
        printf("SNAP dw=%u checked=%u hits=%u nrt=%u ncam=%u rt0=%010llx\n",
               ndw, checked, f.tsharp_hits, f.nrt, f.ncam_cb, (unsigned long long)f.rt[0].base);
    }
    free_guarded_16k(page);
    return 0;
}
"""


def run_lli(
    name: str,
    src_code: str,
    inc_dirs: list[pathlib.Path],
    defines: list[str],
    args: list[str] = (),
    opt: str = "-O1",
    extra_cflags: list[str] = (),
) -> str:
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / f"{name}.c"
    src.write_text(src_code, encoding="utf-8")
    if os.name != "nt":
        import shutil as _sh
        cc = _sh.which("clang") or _sh.which("cc")
        exe = OUT / f"{name}.bin"
        subprocess.run(
            [cc, opt, *extra_cflags, "-fno-builtin", "-w",
             *[f"-D{d}" for d in defines], *[x for d in inc_dirs for x in ("-I", str(d))],
             str(src), "-o", str(exe)],
            check=True, timeout=300,
        )
        r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=300)
    else:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        llvm = pathlib.Path(cfg["llvm_bin"])
        bc = OUT / f"{name}.bc"
        cmd = [
            str(llvm / "clang.exe"),
            "--target=x86_64-pc-windows-msvc",
            opt,
            *extra_cflags,
            "-fno-builtin",
            "-w",
            *[f"-D{d}" for d in defines],
            *[x for d in inc_dirs for x in ("-I", str(d))],
            "-emit-llvm",
            "-c",
            str(src),
            "-o",
            str(bc),
        ]
        subprocess.run(cmd, check=True, timeout=300)
        r = subprocess.run(
            [str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc), *args],
            capture_output=True, text=True, timeout=300,
        )
    if r.returncode != 0:
        print(r.stdout[-4000:])
        print(r.stderr[-3000:])
        raise SystemExit(f"{name} failed with exit code {r.returncode}")
    return r.stdout


def main() -> None:
    export = "--export" in sys.argv
    traces = load_or_export_traces(export)

    out1 = run_lli("gvsel_canvas_replay", build_c_source(traces), [SRC], [])
    print(out1, end="")

    common_h, c85_src = build_cusa08519_walk_c(traces)
    inc = OUT / "inc"
    inc.mkdir(parents=True, exist_ok=True)
    (inc / "Common.h").write_text(common_h, encoding="utf-8")
    bb_dir = OUT / "bb_08519"
    bb_dir.mkdir(parents=True, exist_ok=True)
    out2 = run_lli("gvsel_08519_walk", c85_src, [inc, SRC, ROOT / "overlay"], ["GV_FIT=1"], [str(bb_dir)])
    print(out2, end="")

    out_snap = run_lli("gvsel_pm4_snap_o2", build_pm4_snap_c(False), [SRC], [], opt="-O2", extra_cflags=["-fno-strict-aliasing"])
    out_direct = run_lli("gvsel_pm4_snap_direct", build_pm4_snap_c(True), [SRC], [], opt="-O0")
    assert out_snap == out_direct and "SNAP dw=8 " in out_snap and "SNAP dw=32 " in out_snap, (out_snap, out_direct)
    print("12 pm4_snap (e): -O2 MOVNTDQA at 8 & 32 dwords (+ 8B-aligned 10 & 34) before PAGE_NOACCESS guard page == direct read")
    print("test_gvsel_replay: ALL 12 REAL-LOG & REVIEW REPLAYS PASSED")


if __name__ == "__main__":
    main()
