#!/usr/bin/env python3
"""pairs4 / CAMCB step A: constant-buffer V# capture in the profile (classic/source/profile.c on the host) + --camera.

A. prof_vsharp_cb: GNM constant-buffer V# (w1 stride 16 / 32 in bits 16..29, w3 0x20077fac with MTYPE bit 29) taken,
   base / dwords right, 2 KB cap; vertex buffer (64 KB), non-buffer type, data format 0, ADD_TID, swizzle, small refused.
B. a synthetic game: DCB with an inline CB V# in VS user data (784 B, the view CB) -> copied (196 dw); a CHAIN of two IBs
   whose last one binds a descriptor table holding a CB V# (288 B) and a vertex-buffer V# (64 KB): the chain keeps
   depth 1, so the table (depth 2) is scanned and the CB copied, the VB not. The entry list is latched at the round
   start: the game publishes other entry pointers on odd frames while the round's DCB copy spans several ticks, every
   copied DCB chunk is one of the round's SUBMITS entries. PROF_MAXP 4096 / 13-bit dedupe.
C. tools/camfind.py through profile_read --camera: the view CB holds a row-major ViewProj (FOV 70, 16:9) whose yaw the
   game turns by 10 degrees between rounds, the table CB a col-major infinite reversed-Z one; both found in every round
   with the right yaw; garbage (identity, rotation, NOP headers) not taken.
"""
import json
import math
import pathlib
import subprocess
import sys

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "classic" / "source"
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
LLVM = pathlib.Path(CFG["llvm_bin"])
OUT = ROOT / "build" / "tests" / "profile_cb"
sys.path.insert(0, str(ROOT / "tools"))
import camfind  # noqa: E402
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("profile_read", ROOT / "tools" / "profile_read.py")
PR = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PR)


def viewproj(yaw_deg: float, pitch_deg: float = 2.0, fx: float = 1.42799, aspect: float = 16 / 9) -> np.ndarray:
    y, p = math.radians(yaw_deg), math.radians(pitch_deg)
    f = np.array([math.sin(y) * math.cos(p), math.sin(p), math.cos(y) * math.cos(p)])
    r = np.cross([0, 1, 0], f); r /= np.linalg.norm(r)
    u = np.cross(f, r)
    m = np.zeros((4, 4))
    m[0, :3] = fx * r; m[1, :3] = fx * aspect * u; m[2, :3] = 1.00002 * f; m[3, :3] = f
    c = np.array([-26.0, 41.9, 246.5])
    m[:, 3] = -m[:, :3] @ c
    m[2, 3] -= 0.05
    return m.astype(np.float32)


def inf_rev(yaw_deg: float) -> np.ndarray:
    m = viewproj(yaw_deg, 0.0, 1.5)
    m[2, :] = 0
    m[2, 3] = 10.0
    return m


DRIVER = r"""
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
#define PROF_HOST 1
#include "profile.c"
__declspec(dllimport) void *__stdcall VirtualAlloc(void *, size_t, unsigned long, unsigned long);
#define ASSERT(c) do { if (!(c)) { printf("ASSERT FAILED line %d: %s\n", __LINE__, #c); fflush(stdout); exit(1); } } while (0)
#define PKT3(op, n) ((3u << 30) | ((((uint32_t)(n)) & 0x3FFFu) << 16) | ((uint32_t)(op) << 8))
static uint64_t tnow = 1000000;
uint64_t prof_now(void) { return tnow; }
int prof_flag_read(char *b, int cap) { (void)b; (void)cap; return -1; }
static FILE *fo;
int prof_open_file(const char *path, const char *old) { (void)path; (void)old; fo = fopen("@OUT@/cb_profile.bin", "wb"); return fo ? 3 : -1; }
int prof_write(int fd, const void *p, size_t n) { (void)fd; return (int)fwrite(p, 1, n, fo); }
void prof_close(int fd) { (void)fd; if (fo) fclose(fo); fo = 0; }
void prof_host_mid(void) {}
#define BASE 0x0880000000ull
static uint8_t *mem;
static uint32_t rd_cost = 0;
static int rd(const void *p, size_t n) { uint64_t a = (uint64_t)(uintptr_t)p; tnow += rd_cost; return a >= BASE && a + n <= BASE + (64u << 20); }
static void vsh(uint32_t *w, uint64_t base, uint32_t stride, uint32_t nrec, uint32_t w3)
{
    w[0] = (uint32_t)base; w[1] = (uint32_t)(base >> 32) | (stride << 16); w[2] = nrec; w[3] = w3;
}
static uint32_t *W; static uint32_t nw;
static void sh(uint32_t off, const uint32_t *v, uint32_t n) { W[nw++] = PKT3(0x76, n); W[nw++] = off; for (uint32_t i = 0; i < n; i++) W[nw++] = v[i]; }
static void draw(void) { W[nw++] = PKT3(0x2D, 1); W[nw++] = 3; W[nw++] = 2; }
static void ib(uint64_t a, uint32_t ndw, int chain) { W[nw++] = PKT3(0x3F, 2); W[nw++] = (uint32_t)a; W[nw++] = (uint32_t)(a >> 32) & 0xFFFFu; W[nw++] = ndw | (chain ? 1u << 20 : 0u); }
#define CB1 (BASE + 0x400000)   /* 784 B view CB, inline V# */
#define CB2 (BASE + 0x410000)   /* 288 B CB in a table */
#define VB  (BASE + 0x420000)   /* 64 KB vertex buffer in the same table */
#define TBL (BASE + 0x430000)
#define DCB0 BASE
#define DCBA (BASE + 0x8000)
#define DCBB (BASE + 0xC000)
#define IB1 (BASE + 0x10000)
#define IB2 (BASE + 0x20000)
static uint32_t n0, na, nb, n1, n2;
static void load_mat(uint64_t a, const char *name)
{
    char path[512]; snprintf(path, sizeof(path), "@OUT@/%s", name);
    FILE *f = fopen(path, "rb"); ASSERT(f); fread((void *)(uintptr_t)a, 1, 64, f); fclose(f);
}
int main(void)
{
    /* A: the decoder */
    uint32_t w[4]; uint64_t b; uint32_t n;
    vsh(w, 0x020185fb90ull, 16, 49, 0x20077facu);        ASSERT(prof_vsharp_cb(w, &b, &n) && b == 0x020185fb90ull && n == 196u);
    w[0] = 0x0185fb90u; w[1] = 0x00100002u; w[2] = 0x31u; w[3] = 0x20077facu;   /* the CUSA05571 words (CAMCB) */
    ASSERT(prof_vsharp_cb(w, &b, &n) && b == 0x020185fb90ull && n == 196u);
    vsh(w, 0x089ec03e40ull, 32, 9, 0x20077facu);         ASSERT(prof_vsharp_cb(w, &b, &n) && n == 72u);
    vsh(w, 0x089ec03e40ull, 0, 1000, 0x20077facu);       ASSERT(prof_vsharp_cb(w, &b, &n) && n == 250u);   /* stride 0: bytes */
    vsh(w, 0x089ec03e40ull, 16, 256, 0x20077facu);       ASSERT(prof_vsharp_cb(w, &b, &n) && n == PROF_CB_DW);   /* 4 KB: 2 KB cap */
    vsh(w, 0x089ec03e40ull, 16, 4096, 0x20077facu);      ASSERT(!prof_vsharp_cb(w, &b, &n));   /* 64 KB: vertex data */
    vsh(w, 0x089ec03e40ull, 16, 3, 0x20077facu);         ASSERT(!prof_vsharp_cb(w, &b, &n));   /* 48 B */
    vsh(w, 0x089ec03e40ull, 16, 49, 0x20077facu | (2u << 30)); ASSERT(!prof_vsharp_cb(w, &b, &n));   /* T# type */
    vsh(w, 0x089ec03e40ull, 16, 49, 0x20007facu);        ASSERT(!prof_vsharp_cb(w, &b, &n));   /* dfmt 0 */
    vsh(w, 0x089ec03e40ull, 16, 49, 0x20877facu);        ASSERT(!prof_vsharp_cb(w, &b, &n));   /* ADD_TID */
    vsh(w, 0x089ec03e40ull, 16, 49, 0x20077facu); w[1] |= 1u << 31; ASSERT(!prof_vsharp_cb(w, &b, &n));   /* swizzle */
    vsh(w, 0x089ec03e40ull, 16, 49, 0x20077f92u);        ASSERT(!prof_vsharp_cb(w, &b, &n));   /* dst_sel 2 / 3 */
    printf("A V# decoder: GNM CB words taken (784 / 288 B, stride 0, 2 KB cap); VB, small, T#, dfmt 0, ADD_TID, swizzle refused\n");

    mem = (uint8_t *)VirtualAlloc((void *)(uintptr_t)BASE, 64u << 20, 0x3000, 0x04);
    ASSERT(mem == (uint8_t *)(uintptr_t)BASE);
    /* DCB0: inline V# of CB1 in VS user data 0x04C..0x04F, a draw, CHAIN -> IB1 */
    W = (uint32_t *)(uintptr_t)DCB0; nw = 0;
    uint32_t v1[4]; vsh(v1, CB1, 16, 49, 0x20077facu);
    sh(0x04C, v1, 4); draw();
    uint32_t i1_at = nw; ib(IB1, 0, 1); n0 = nw;
    /* IB1: CHAIN -> IB2;  IB2: table pointer in PS user data, a draw */
    W = (uint32_t *)(uintptr_t)IB1; nw = 0; uint32_t i2_at = nw; ib(IB2, 0, 1); n1 = nw;
    W = (uint32_t *)(uintptr_t)IB2; nw = 0;
    uint32_t tp[2] = { (uint32_t)TBL, (uint32_t)(TBL >> 32) }; sh(0x00C, tp, 2); draw(); n2 = nw;
    ((uint32_t *)(uintptr_t)DCB0)[i1_at + 3] = n1 | (1u << 20);
    ((uint32_t *)(uintptr_t)IB1)[i2_at + 3] = n2 | (1u << 20);
    /* the table: a T#-like junk pair, then a CB V# (288 B) at dword 4, a vertex buffer V# (64 KB) at dword 8 */
    uint32_t *t = (uint32_t *)(uintptr_t)TBL; memset(t, 0, 512);
    vsh(t + 4, CB2, 32, 9, 0x20077facu); vsh(t + 8, VB, 16, 4096, 0x20077facu);
    /* two other small entries (NOPs) the game alternates */
    W = (uint32_t *)(uintptr_t)DCBA; nw = 0; for (int i = 0; i < 64; i++) W[nw++] = 0x80000000u; na = nw;
    W = (uint32_t *)(uintptr_t)DCBB; nw = 0; for (int i = 0; i < 96; i++) W[nw++] = 0x80000000u; nb = nw;
    /* CB contents: CB2 constant (col-major infinite reversed-Z), CB1 per round; garbage in the rest of CB1 */
    load_mat(CB2 + 0x20, "cb2.bin");
    float *g = (float *)(uintptr_t)(CB1 + 0x40);
    for (int i = 0; i < 16; i++) g[i] = (i % 5 == 0) ? 1.0f : 0.0f;   /* identity */
    ((uint32_t *)(uintptr_t)(CB1 + 0x100))[0] = 0xC0016900u;          /* a PM4 header (-2.02f) */

    prof_set_readable(rd);
    prof_game_frame(400);
    prof_io_tick("CUSA99999", "01.00", tnow);
    ASSERT(g_pst8 == 1);
    rd_cost = 2600;   /* every copy 2.6 ms: a round's 3 DCB entries take two ticks (budget 5 ms) */
    int last_round = -1;
    for (int f = 0; f < 400 && g_round < PROF_ROUNDS; f++) {
        if ((int)g_round != last_round && g_rgoal == 0) {   /* the game turns the camera between rounds */
            char nm[32]; snprintf(nm, sizeof(nm), "cb1_r%u.bin", g_round); load_mat(CB1, nm); last_round = (int)g_round;
        }
        /* entries 0, 1 the same on every frame, entry 2 alternates: it is copied in the round's second tick */
        void *e[3] = { (void *)(uintptr_t)DCB0, (void *)(uintptr_t)DCBA, (void *)(uintptr_t)((f & 1) ? DCBB : (DCBB + 0x1000)) };
        uint32_t s[3] = { n0 * 4u, na * 4u, nb * 4u };
        prof_submit(3, e, s);
        prof_flip();
        prof_io_tick("CUSA99999", "01.00", tnow);
        tnow += 33333;
    }
    ASSERT(g_round == PROF_ROUNDS);
    prof_end("cb end");
    printf("DRIVER OK\n");
    return 0;
}
"""


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "cb2.bin").write_bytes(np.ascontiguousarray(inf_rev(30.0).T).tobytes())   # stored by columns
    for r in range(3):
        (OUT / f"cb1_r{r}.bin").write_bytes(viewproj(10.0 * r).tobytes())          # row-major
    src, bc = OUT / "drv.c", OUT / "drv.bc"
    src.write_text(DRIVER.replace("@OUT@", OUT.as_posix()), encoding="utf-8")
    subprocess.run([str(LLVM / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-fno-builtin", "-w", "-I", str(SRC),
                    "-emit-llvm", "-c", str(src), "-o", str(bc)], check=True)
    r = subprocess.run([str(LLVM / "lli.exe"), "--dlopen=msvcrt.dll", "--dlopen=kernel32.dll", str(bc)], capture_output=True,
                       text=True)
    print(r.stdout, end="")
    if r.returncode or "DRIVER OK" not in r.stdout:
        print(r.stderr[-3000:])
        raise SystemExit("driver failed")
    pr = PR.parse(OUT / "cb_profile.bin")
    base = 0x0880000000
    CB1, CB2, VB, TBL = base + 0x400000, base + 0x410000, base + 0x420000, base + 0x430000
    for rnd in range(3):
        ch = [c for c in pr["chunks"] if c["round"] == rnd]
        cb1 = [c for c in ch if c["addr"] == CB1]
        cb2 = [c for c in ch if c["addr"] == CB2]
        assert len(cb1) == 1 and cb1[0]["ndw"] == 196 and cb1[0]["kind"] == 2, [(c["addr"], c["ndw"]) for c in ch]
        assert len(cb2) == 1 and cb2[0]["ndw"] == 72, "the table under the CHAIN IBs was not scanned"
        assert not any(c["addr"] == VB for c in ch), "vertex buffer copied"
        assert any(c["addr"] == TBL for c in ch)
        sub = next(s for s in pr["submits"] if s["round"] == rnd)
        ents = {e[0] for e in sub["entries"]}
        dcb = [c["addr"] for c in ch if c["kind"] == 0]
        assert set(dcb) <= ents and len(dcb) == len(sub["entries"]), (dcb, ents)
    print("B 3 rounds: inline CB (196 dw) + table CB under 2 CHAIN IBs (72 dw) copied, VB not; DCB chunks = the latched "
          "SUBMITS entries although the game alternated entry 2 between frames")
    by = camfind.find(pr)
    for rnd in range(3):
        hits = by.get(rnd, [])
        row = [h for h in hits if h["addr"] == CB1 and h["layout"] == "row"]
        col = [h for h in hits if h["addr"] == CB2 and h["layout"] == "col"]
        assert row and abs(row[0]["info"]["yaw"] - 10.0 * rnd) < 0.01 and abs(row[0]["info"]["hfov"] - 70.0) < 0.05, row
        assert col and col[0]["info"]["zkind"] == "infinite reversed-Z" and abs(col[0]["info"]["yaw"] - 30.0) < 0.01, col
        assert all(h["addr"] in (CB1, CB2) for h in hits), [(hex(h["addr"]), h["off"]) for h in hits]
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "profile_read.py"), str(OUT / "cb_profile.bin"), "--camera"],
                         capture_output=True, text=True, check=True).stdout
    lines = [ln for ln in out.splitlines() if ln.startswith(("camera", "    other"))]
    print("C profile_read --camera:\n  " + "\n  ".join(lines))
    assert sum(ln.startswith("camera round") for ln in lines) == 3
    print("test_profile_cb: OK")


if __name__ == "__main__":
    main()
