"""Static cost of each pass from the compiler: code bytes, VGPRs, spills, fetches, waits, ALU, with and without the fence
between fetches (gen_net S.sync). Next to the console's ms from a log. Usage: asm_stats.py <shaders dir> <trace log>"""
import os, re, subprocess, sys

LLC = "C:/vcfg-work/toolchain_22_1_8_codex/llvm-amd/bin/llc.exe"
sd, log = sys.argv[1], sys.argv[2]
ms = {}
for l in open(log, encoding="utf-8", errors="replace"):
    if "NET pass:" in l:
        for n, v in re.findall(r"(\w+) ([0-9.]+)", l.split("NET pass:")[1]):
            ms[n] = float(v)


def stats(text):
    p = subprocess.run([LLC, "-mcpu=gfx700", "-O2", "-enable-misched=0", "-filetype=asm", "-", "-o", "-"], input=text, capture_output=True, text=True)
    a = p.stdout
    if not a:
        return None
    ins = [l.strip() for l in a.split("\n") if l.startswith("\t") and not l.strip().startswith(".") and not l.strip().startswith(";")]
    g = lambda pat: sum(1 for i in ins if re.match(pat, i))
    code = re.search(r"codeLenInByte = (\d+)", a)
    vg = re.search(r"NumVgprs: (\d+)", a)
    sc = re.search(r"ScratchSize: (\d+)", a)
    # waits that block on fetches, and fetches that run in a row without one
    return {"code": int(code.group(1)) if code else -1, "vgpr": int(vg.group(1)) if vg else -1, "scratch": int(sc.group(1)) if sc else -1,
            "fetch": g(r"(buffer_load|tbuffer_load|image_|mubuf)"), "store": g(r"(buffer_store|tbuffer_store)"), "wait": g(r"s_waitcnt"),
            "mad": g(r"v_(mad|mac)"), "alu": g(r"v_"), "literal": sum(1 for i in ins if i.startswith("v_") and "0x" in i)}


print(f"{'pass':10s} {'ms':>6s} | {'code':>6s} {'vgpr':>4s} {'scr':>4s} {'fetch':>5s} {'store':>5s} {'wait':>5s} {'alu':>6s} | no fence: {'code':>6s} {'vgpr':>4s} {'scr':>4s} {'wait':>5s}")
for f in sorted(os.listdir(sd), key=lambda n: os.path.getmtime(os.path.join(sd, n))):
    if not f.endswith(".ll"):
        continue
    t = open(os.path.join(sd, f)).read()
    n = f[2:-3]
    a = stats(t)
    b = stats("\n".join(l for l in t.split("\n") if "s.waitcnt(i32 0)" not in l or "declare" in l)) if "s.waitcnt(i32 0)" in t else None
    tail = f"{b['code']:6d} {b['vgpr']:4d} {b['scratch']:4d} {b['wait']:5d}" if b else "-"
    print(f"{n:10s} {ms.get(n, -1):6.3f} | {a['code']:6d} {a['vgpr']:4d} {a['scratch']:4d} {a['fetch']:5d} {a['store']:5d} {a['wait']:5d} {a['alu']:6d} | no fence: {tail}", flush=True)
