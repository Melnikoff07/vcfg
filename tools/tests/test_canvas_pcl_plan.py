#!/usr/bin/env python3
"""pc-lite plan (canvas_plan.h, classic/canvas/build.py): the net order's own compact pool layout and the Y + CoCg history
variants.

pc-lite (canvas_live.h g_cv_lite 3 / 4, flag /data/bb_probe/canvas_pcl, titles with game vectors) dispatches only
cv_pc_order. Its pool holds only what that order touches: cv_buffer_pcl[] (parallel to cv_buffer[], bytes 0 = not
touched), CV_PCL_*_OFFSET for the fixed T# / V# names, cv_pc_buf_pcl[] for the net's buffers. Checked here from the graph
itself (classic/canvas graph.make_graph with the build flags of the committed headers):
  - every buffer the net order reads or writes is placed, with its full byte size, below CV_PCL_SCRATCH_BYTES;
  - reset_flag at 0 (the full layout had it at the end of the scratch, read by every order);
  - two buffers share bytes only when neither lives across frames (graph persistent, reset_flag, gmv_stats, vprev) and
    their live spans in the net order do not meet;
  - the Y + CoCg variants exist for box8, pc_feat, pc_out (+ 720p), retain_b, after the 720p code.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
PLAN = (ROOT / "classic" / "source" / "canvas_plan.h").read_text(encoding="utf-8")
sys.path.insert(0, str(ROOT / "classic" / "canvas"))
sys.dont_write_bytecode = True


def table(name):
    m = re.search(r"static const struct \{ uint32_t offset, bytes; \} " + name + r"\[\] = \{\n(.*?)\n\};", PLAN, re.S)
    assert m, f"canvas_plan.h: {name}[]"
    rows = re.findall(r"\{ (\d+)u, (\d+)u \}, /\* (\w+)", m.group(1))
    return [(n, int(o), int(b)) for o, b, n in rows]


def define(name):
    m = re.search(r"^#define " + name + r" (\d+)u$", PLAN, re.M)
    assert m, f"canvas_plan.h: {name}"
    return int(m.group(1))


def main():
    assert "cv_buffer_pcl[]" in PLAN, "canvas_plan.h: pc-lite layout cv_buffer_pcl (build.py place_pcl)"
    full = table("cv_buffer")
    pcl = table("cv_buffer_pcl")
    assert [n for n, _, _ in full] == [n for n, _, _ in pcl], "cv_buffer_pcl parallel to cv_buffer"
    scratch = define("CV_PCL_SCRATCH_BYTES")
    assert scratch <= define("CV_WEIGHT_OFFSET") and scratch % 0x10000 == 0
    assert define("CV_PCL_RESET_OFFSET") == 0

    import build as B
    import pcnet as PC
    from graph import make_graph, allocate
    depth = dict(K=.45, M=.004, NW=(1.0, 0.0), win=1, step=4)
    buffers, steps = make_graph((64, 72, 56, 40, 24), (4, 8, 8, 8, 8), True, True, depth, True, True)
    work = allocate(buffers)
    assert work == define("CV_WEIGHT_OFFSET"), "graph flags do not match the committed headers"
    porder = B.pc_order(steps)
    assert ", ".join(str(i) for i in porder) in PLAN
    uses = dict(B.GMV_USES); uses.update(PC.USES)
    span = B._uses(steps, porder, uses)
    base = B.base_count(steps)
    gmv_sizes = dict(B.GMV_SIZES)
    pcb = {n: b for n, b, _ in PC.PC_BUFFERS}
    place = {}
    for n, o, b in pcl:
        if n in ("depth_a", "depth_b"):
            continue
        if b:
            place[n] = (o, b)
    pcrows = re.search(r"static const uint32_t cv_pc_buf_pcl\[\]\[2\] = \{ (.*?) \};", PLAN)
    assert pcrows, "canvas_plan.h: cv_pc_buf_pcl"
    for (n, _, _), (o, b) in zip(PC.PC_BUFFERS, re.findall(r"\{ (\d+)u, (\d+)u \}", pcrows.group(1))):
        place[n] = (int(o), int(b))
    for k, n in (("GMV_KEY", "gmv_key"), ("GMV_VEC", "gmv_vec"), ("GMV_MASK", "gmv_mask"), ("GMV_STATS", "gmv_stats")):
        place[n] = (define(f"CV_PCL_{k}_OFFSET"), define(f"CV_{k}_BYTES"))
    sizes = {n: v.size for n, v in buffers.items()}
    sizes.update(gmv_sizes); sizes.update(pcb)
    touched = [n for n in span if n not in ("weights", "depth_a", "depth_b")]
    for n in touched:
        assert n in place, f"pc-lite layout misses {n} (net order positions {span[n]})"
        o, b = place[n]
        assert b == sizes[n] and o + b <= scratch and o % 256 == 0, (n, o, b, sizes[n], scratch)
    for n, o, b in pcl:
        if n not in span and n not in ("depth_a", "depth_b"):   # depth: after the scratch (canvas_live.h cv_addr)
            assert b == 0, f"{n} is not touched by the net order but has a pc-lite V# of {b} bytes"
    persistent = {n for n in touched if n in buffers and buffers[n].first == 0 and buffers[n].last >= base}
    persistent |= {"reset_flag", "gmv_stats", "vprev"}
    for i, a in enumerate(touched):
        for c in touched[i + 1:]:
            oa, ba = place[a]; oc, bc = place[c]
            meet = a in persistent or c in persistent or (span[a][0] <= span[c][1] and span[c][0] <= span[a][1])
            if meet:
                assert oa + ba <= oc or oc + bc <= oa, f"pc-lite overlap {a} {place[a]} / {c} {place[c]}"
    for k, n in (("RESET", "reset_flag"), ("HUD", "protect4"), ("A4", "a4"), ("B4", "b4"),
                 ("CORRECTED_FLOW", "corrected_flow"), ("GUIDE", "edge_guide4")):
        assert define(f"CV_PCL_{k}_OFFSET") == place[n][0], k
    for n, _, _ in PC.PC_BUFFERS:
        assert define(f"CV_PCL_PC_{n.upper()}_OFFSET") == place[n][0], n
    # Y + CoCg variants
    m = re.search(r"cv_passy\[\] = \{\n(.*?)\n\};", PLAN, re.S)
    assert m, "canvas_plan.h: cv_passy"
    rows = re.findall(r'\{ "(\w+)", cv_\w+, (\d+)u, 0x\w+u, 0x\w+u, \d+u, \d+u, (\d+)u, (\d+)u, (\d+)u \}', m.group(1))
    names = {r[0] for r in rows}
    assert names == {"box8_y", "pc_feat_y", "pc_out_y", "pc_out_720_y", "retain_b_y"}, names
    assert define("CV_HY_COUNT") == len(rows)
    lo, hi = define("CV_CODE_ALL_BYTES"), define("CV_CODE_ALL_BYTES") + define("CV_CODE_HY_BYTES")
    for n, b, off, of, m720 in rows:
        assert lo <= int(off) and int(off) + int(b) <= hi, (n, off, b)
        assert steps[int(of)]["name"] == n.replace("_720", "").removesuffix("_y"), (n, of)
        assert int(m720) == ("_720" in n)
    print(f"pc-lite plan: {len(touched)} buffers of the net order in {scratch} bytes (full scratch {work}), "
          f"{len(rows)} Y + CoCg variants ({define('CV_CODE_HY_BYTES')} code bytes)")


if __name__ == "__main__":
    main()
