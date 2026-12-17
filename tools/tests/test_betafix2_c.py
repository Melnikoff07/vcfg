#!/usr/bin/env python3
"""BETAFIX2 C: netpool helper unreachable (classic/source/netpool.h np_send, physhm_probe.h ph_d_autostart, main.c
np_loader_notice, vnotify VN_NP_OFF). Host test on the fake world of test_netpool.py (same harness, own scenarios).

C1. the connect to 127.0.0.1:9090 fails (nothing sent): ph_d_autostart flags it at once (g_ph_d_noconn) and main.c's
    frame-120 wait (every NP_HOLD() site) stops on it; one send attempt only; the netpool service is unchanged
    (netpool.h byte-identical to f851d5b, it still ends NP-NO-CREATOR after NP_READY_US in the background).
C2. the send went out but the creator never answers: the wait for its ready file is kept (NP_READY_US), no notice.
C3. the creator .bin is refused before any send: unchanged (waits, NP-NO-CREATOR), no notice.
C4. main.c: one notice per session on the io thread (inside VCFG_NETPOOL), one log line; the text is ASCII <= 80 and
    names what is off and what to turn on.
"""
import json
import pathlib
import re
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_netpool as tn  # noqa: E402  (the harness: fake BinLoader, creator, physhm)

NO_LOADER = "g_ph_d_noconn" if "g_ph_d_noconn" in tn.PH_H else "0"

MAIN = r"""
int main(void)
{
    static const World z = { 0 };
    World ok = z; ok.ready_delay = 300000; ok.pool = 32 * MB; ok.va_low = 0x8000;
    {
        static const char tag[] = "....physhm-d.go....";
        for (int i = 0; i < 2048; i++) bin[i] = (uint8_t)(i * 7);
        memcpy(bin + 100, tag, sizeof(tag)); bin_n = 2048;
        uint8_t dg[32]; ph_sha256(bin, (uint32_t)bin_n, dg);
        char hex[65]; for (int i = 0; i < 32; i++) { hex[2 * i] = "0123456789abcdef"[dg[i] >> 4]; hex[2 * i + 1] = "0123456789abcdef"[dg[i] & 15]; }
        hex[64] = 0;
        ph_fmt(sig_text, sizeof(sig_text), "size %d\nsha256 %s\n", bin_n, hex);
    }
    {   /* C1: 9090 closed */
        World w = ok; w.send_fail = 1; reset(w);
        run_until(1100000);
        ASSERT(n_send == 1);
        uint64_t ts = t_sent;
        ASSERT(NO_LOADER == 1);   /* known at the send itself: main.c np_loader_gone() releases the frame-120 wait */
        ASSERT(n_open == 0 && has_line("AUTOSTART SEND FAILED"));
        run_until(ts + 6500000);  /* the service is unchanged (netpool.h = f851d5b): it ends after NP_READY_US */
        ASSERT(st() == NP_FAILED && has_line("NP-NO-CREATOR"));
        printf("C1 9090 closed: refused connect flagged at the send (0 ms), one send; the service ends as before\n");
        int c = n_calls; run_until(60000000); ASSERT(n_calls == c && n_send == 1);
    }
    {   /* C2: sent, the creator never answers: the 6 s wait stays */
        World w = ok; w.ready_delay = 0; reset(w);
        run_until(1100000); ASSERT(n_send == 1);
        uint64_t ts = t_sent;
        run_until(ts + 5500000); ASSERT(st() == NP_PENDING);
        run_until(ts + 6500000); ASSERT(st() == NP_FAILED && has_line("NP-NO-CREATOR") && NO_LOADER == 0);
        printf("C2 sent, no creator: still waits NP_READY_US (6 s), NP-NO-CREATOR, no notice\n");
    }
    {   /* C3: .bin refused before the send: unchanged */
        World w = ok; w.no_bin = 1; reset(w);
        run_until(6900000); ASSERT(st() == NP_PENDING);
        run_until(7200000); ASSERT(st() == NP_FAILED && n_send == 0 && has_line("NP-NO-CREATOR") && NO_LOADER == 0);
        printf("C3 .bin refused: unchanged (wait, NP-NO-CREATOR), no notice\n");
    }
    printf(g_fail ? "betafix2 C: FAILED\n" : "betafix2 C: all passed\n");
    return g_fail;
}
"""


def host_part() -> None:
    cfg = json.loads((tn.ROOT / "config.json").read_text(encoding="utf-8"))
    out = pathlib.Path(tempfile.mkdtemp(prefix="betafix2_c_"))
    tests = tn.TESTS[:tn.TESTS.index("int main(void)")]
    tests = tests.replace("CV_NP_STATE_HERE", tn.CV_NP_STATE).replace("CV_ADDR_HERE", tn.CV_ADDR)
    src = out / "t.c"
    src.write_text(tn.PRELUDE + tn.PH_SHADER_H.replace("#pragma once", "") + tn.PH_CORE + tn.CV_DEFS + tn.NP_CORE + tests +
                   MAIN.replace("NO_LOADER", NO_LOADER), encoding="utf-8")
    llvm = pathlib.Path(cfg["llvm_bin"])
    bc = out / "t.bc"
    subprocess.run([str(llvm / "clang.exe"), "--target=x86_64-pc-windows-msvc", "-O0", "-Wall", "-Wextra", "-Werror",
                    "-Wno-format", "-Wno-unused-function", "-Wno-unused-variable", "-fno-builtin", "-emit-llvm", "-c", str(src),
                    "-o", str(bc)], check=True)
    r = subprocess.run([str(llvm / "lli.exe"), "--dlopen=msvcrt.dll", str(bc)], capture_output=True)
    print(r.stdout.decode("utf-8", "replace"), end="")
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "replace")[-3000:])
        raise SystemExit(f"test_betafix2_c: exit {r.returncode}")


def part_c4() -> None:
    src = tn.SRC
    m = tn.MAIN_C.replace("\r\n", "\n")
    vn = (src / "vnotify.c").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert m.count("np_loader_notice();") == 1, "one call site"
    io = m[m.index("static void *io_thread(void *arg)"):]
    io = io[:io.index("\nstatic ", 10)]
    assert "np_loader_notice();" in io, "on the io thread"
    fn = m[m.index("static void np_loader_notice(void)"):]
    fn = fn[:fn.index("\n}\n")]
    assert "if (told || !np_loader_gone()) return;" in fn and "told = 1;" in fn
    assert fn.count("lg(") == 1 and fn.count("vn_event(VN_NP_OFF, 0, 0);") == 1
    pre = m[:m.index("static void np_loader_notice(void)")]
    assert pre.rstrip().endswith("#ifdef VCFG_NETPOOL") or pre[pre.rindex("#if"):].startswith("#ifdef VCFG_NETPOOL")
    mm = re.search(r'case VN_NP_OFF:\s*snprintf\(t, sizeof\(t\), "([^"]+)"\)', vn)
    assert mm, "VN_NP_OFF text"
    t = mm.group(1)
    assert t.startswith("VCFG: ") and len(t) <= 80 and all(ord(c) < 128 for c in t)
    assert "pool off" in t and "BinLoader" in t and "9090" in t and "turn on" in t
    assert "k == VN_NP_OFF" in vn, "once per session"
    code = re.sub(r"//[^\n]*", "", m)
    holds = re.findall(r"[^\n]*\bNP_HOLD\(\)[^\n]*", code)
    assert holds and all("NP_HOLD() && !np_loader_gone()" in h for h in holds), holds
    assert "static int np_loader_gone(void) { return __atomic_load_n(&g_ph_d_noconn, __ATOMIC_ACQUIRE) != 0; }" in m
    ph = tn.PH_H.replace("\r\n", "\n")
    auto = ph[ph.index("static int ph_d_autostart(const PhOps *o)"):]
    auto = auto[:auto.index("\n}\n")]
    assert "if (r == PH_SEND_NOCONN) __atomic_store_n(&g_ph_d_noconn, 1, __ATOMIC_RELEASE);" in auto
    assert "rc == -2 ? PH_SEND_NOCONN" in ph, "NOCONN = send_local -2 (connect refused / SO_ERROR / no answer)"
    print(f"C4 main.c: every frame-120 NP_HOLD() site released by np_loader_gone() ({len(holds)} sites)")
    print(f"C4 main.c: one notice per session on the io thread + one log line; text '{t}' ({len(t)} chars)")


def main() -> None:
    host_part()
    part_c4()
    print("test_betafix2_c: OK")


if __name__ == "__main__":
    main()
