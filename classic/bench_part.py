
# ---- NET_BENCH=1: not the net, one pass per way of doing the same block: where do the milliseconds go ----
WT = pool.add("wt", "INPUT", 0, 4 * 9 * 96 * 96)
F16 = pool.add("f16", "INPUT", 0, 24 * 480 * 272, 0x67FAC)     # 16_16_16_16 FLOAT, typed fetch
PK4, PK16 = pool.add("pk4", "INPUT", 0, 4 * 480 * 272), pool.add("pk16", "INPUT", 0, 4 * 120 * 68)
PO4, PO16 = pool.add("po4", "A", 0, 12 * 480 * 272), pool.add("po16", "A", 0, 16 * 7 * 120 * 68)
FP16 = pool.add("fp16", "INPUT", 0, 16 * 9 * 120 * 68)         # 1/16 input: 12 channels fp32 + 81 costs as bytes


def lvl(sc):
    return next(x for x in L if x[0] == sc)


def bench_conv(mode, sc):
    """res layer of level sc, c x c 3x3: the same multiply-adds, data and weights reach them in different ways."""
    _, c, _, _, w, h, _ = lvl(sc)
    fv = vec(max(c, lvl(sc)[6]))
    s = S(f"b{mode}{sc}", w, h)
    src = B[sc]
    acc = [fl(0.0)] * c
    if mode in ("base", "sgpr"):
        taps = s.taps3(16 * fv)
        wi = 0
        for tap in taps:
            for g in range(vec(c)):
                v = s.load4(src, s.op(f"add i32 {tap}, {16 * g}") if g else tap)
                for q in range(4):
                    if mode == "base":
                        acc = [s.mac(v[q], a) for a in acc]
                    else:
                        for o in range(c):
                            wv = s.op(f"call float @llvm.amdgcn.s.buffer.load.f32(<4 x i32> {s.desc_v(WT)}, i32 {wi * 4}, i32 0)")
                            s.macs += 1
                            acc[o] = s.mad(v[q], wv, acc[o])
                            wi += 1
    elif mode in ("nofetch", "nofetchs"):     # the same multiply-adds on values fetched once
        off = s.here(16 * fv)
        vals = []
        for g in range(vec(c)):
            vals += s.load4(src, s.op(f"add i32 {off}, {16 * g}") if g else off)
        wi = 0
        if c > 16:      # 32 values + 32 accumulators would spill: half the values, twice the rounds
            vals = vals[:len(vals) // 2]
        for t in range(9 * 16 // len(vals) * c // 16 if c > 16 else 9):
            for x in vals:
                if mode == "nofetch":
                    acc = [s.mac(x, a) for a in acc]
                else:
                    for o in range(c):
                        wv = s.op(f"call float @llvm.amdgcn.s.buffer.load.f32(<4 x i32> {s.desc_v(WT)}, i32 {wi * 4}, i32 0)")
                        s.macs += 1
                        acc[o] = s.mad(x, wv, acc[o])
                        wi += 1
    elif mode == "fetch":      # the same fetches, no multiply-adds
        taps = s.taps3(16 * fv)
        for tap in taps:
            for g in range(vec(c)):
                v = s.load4(src, s.op(f"add i32 {tap}, {16 * g}") if g else tap)
                for q in range(4):
                    acc[g * 4 + q] = s.fop("fadd", acc[g * 4 + q], v[q])
    elif mode == "clause":     # all vec4 of one tap, then its multiply-adds: fetches overlap instead of waiting one by one
        taps = s.taps3(16 * fv)
        for tap in taps:
            vals = []
            for g in range(vec(c)):
                vals += s.load4(src, s.op(f"add i32 {tap}, {16 * g}") if g else tap)
            for x in vals:
                acc = [s.mac(x, a) for a in acc]
    elif mode == "f16":        # typed RGBA16F: half the bytes, 24 B per pixel instead of 48
        taps = s.taps3(8 * vec(c))
        for tap in taps:
            for g in range(vec(c)):
                o = s.op(f"add i32 {tap}, {8 * g}") if g else tap
                t = s.op(f"call <4 x float> @llvm.amdgcn.raw.buffer.load.format.v4f32(<4 x i32> {s.desc_v(F16)}, i32 {o}, i32 0, i32 0)")
                for q in range(4):
                    x = s.op(f"extractelement <4 x float> {t}, i32 {q}")
                    acc = [s.mac(x, a) for a in acc]
    elif mode == "lds":        # the group loads its 10 x 10 tile into LDS once, every thread reads its 9 taps from there
        nv = vec(c)
        s.glob = f"@tile = internal addrspace(3) global [{100 * nv} x <4 x float>] undef, align 16\n"

        def tile(ix):
            return s.op(f"getelementptr [{100 * nv} x <4 x float>], ptr addrspace(3) @tile, i32 0, i32 {ix}")

        def fill(texel, tag):
            ty, tx = s.op(f"udiv i32 {texel}, 10"), s.op(f"urem i32 {texel}, 10")
            xx = s.clampi(s.op(f"add i32 {s.op(f'add i32 %bx, {tx}')}, -1"), w - 1)
            yy = s.clampi(s.op(f"add i32 {s.op(f'add i32 %by, {ty}')}, -1"), h - 1)
            a = s.op(f"add i32 {s.op(f'mul i32 {yy}, {w * 16 * fv}')}, {s.op(f'mul i32 {xx}, {16 * fv}')}")
            for g in range(nv):
                v = s.op(f"call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> {s.desc_v(src)}, i32 {s.op(f'add i32 {a}, {16 * g}')}, i32 0, i32 0)")
                p = tile(s.op(f"add i32 {s.op(f'mul i32 {texel}, {nv}')}, {g}"))
                s.e(f"  store <4 x float> {v}, ptr addrspace(3) {p}, align 16")

        fill("%tid", 0)
        more = s.op("icmp ult i32 %tid, 36")
        s.e(f"  br i1 {more}, label %second, label %ready")
        s.e("")
        s.e("second:")
        fill(s.op("add i32 %tid, 64"), 1)
        s.e("  br label %ready")
        s.e("")
        s.e("ready:")
        s.e("  call void @llvm.amdgcn.s.barrier()")
        cx, cy = s.op("add i32 %lx, 1"), s.op("add i32 %ly, 1")
        centre = s.op(f"add i32 {s.op(f'mul i32 {cy}, 10')}, {cx}")
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                t = s.op(f"add i32 {centre}, {dy * 10 + dx}")
                b = s.op(f"mul i32 {t}, {nv}")
                for g in range(nv):
                    p = tile(s.op(f"add i32 {b}, {g}"))
                    v = s.op(f"load <4 x float>, ptr addrspace(3) {p}, align 16")
                    for q in range(4):
                        x = s.op(f"extractelement <4 x float> {v}, i32 {q}")
                        acc = [s.mac(x, a) for a in acc]
    acc = [s.leaky(a) for a in acc] if mode != "fetch" else acc
    off = s.here(16 * fv)
    for g in range(vec(c)):
        s.store4(A[sc], s.op(f"add i32 {off}, {16 * g}") if g else off, (acc + [fl(0.0)] * 3)[g * 4:g * 4 + 4])
    add(s.name, s, *groups(w, h))


def bench_sad_pk(sc):
    """Search on frames packed as RGBA8: 2 dword fetches per offset, one v_sad_u8 instead of 6 instructions."""
    _, _, _, r, w, h, k = lvl(sc)
    src, dst = (PK4, PO4) if sc == 4 else (PK16, PO16)
    nd = (k + 3) // 4
    offs = [(dx, dy) for dy in range(-r, r + 1) for dx in range(-r, r + 1)]
    for part, first in enumerate(range(0, k, 24)):
        s = S(f"sadpk{sc}_{part}", w, h)
        base = s.here(nd * 4)
        word, n_in = "0", 0
        for n, (dx, dy) in enumerate(offs[first:first + 24], first):
            ya = s.op(f"mul i32 {s.clampi(s.op(f'add i32 %y, {dy}'), h - 1)}, {w * 4}")
            yc = s.op(f"mul i32 {s.clampi(s.op(f'add i32 %y, {-dy}'), h - 1)}, {w * 4}")
            xa = s.op(f"shl i32 {s.clampi(s.op(f'add i32 %x, {dx}'), w - 1)}, 2")
            xc = s.op(f"shl i32 {s.clampi(s.op(f'add i32 %x, {-dx}'), w - 1)}, 2")
            va = s.op(f"call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {s.desc_v(src)}, i32 {s.op(f'add i32 {ya}, {xa}')}, i32 0, i32 0)")
            vc = s.op(f"call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> {s.desc_v(src)}, i32 {s.op(f'add i32 {yc}, {xc}')}, i32 0, i32 0)")
            e = s.op(f"call i32 @llvm.amdgcn.sad.u8(i32 {va}, i32 {vc}, i32 0)")
            e = s.op(f"lshr i32 {e}, 2")
            word = s.op(f"or i32 {word}, {s.op(f'shl i32 {e}, {8 * (n % 4)}')}")
            n_in += 1
            if n % 4 == 3 or n == k - 1:
                s.e(f"  call void @llvm.amdgcn.raw.buffer.store.i32(i32 {word}, <4 x i32> {s.desc_v(dst)}, i32 {s.op(f'add i32 {base}, {4 * (n // 4)}')}, i32 0, i32 0)")
                word = "0"
        add(s.name, s, *groups(w, h))


def bench_box_pk(sc):
    """3x3 box over costs kept as bytes: 4 x fewer fetches, even and odd bytes added side by side in 32-bit registers."""
    _, _, _, r, w, h, k = lvl(sc)
    src, dst = (PO4, PO4) if sc == 4 else (PO16, PO16)
    nd = (k + 3) // 4
    for part, first in enumerate(range(0, nd, 12)):
        s = S(f"boxpk{sc}_{part}", w, h)
        dws = list(range(first, min(first + 12, nd)))
        taps = s.taps3(nd * 4)
        ev = [["0"] for _ in dws]
        od = [["0"] for _ in dws]
        ev, od = ["0"] * len(dws), ["0"] * len(dws)
        for tap in taps:
            for j0 in range(0, len(dws), 4):
                a = s.op(f"add i32 {tap}, {4 * dws[j0]}")
                v = s.op(f"call <4 x i32> @llvm.amdgcn.raw.buffer.load.v4i32(<4 x i32> {s.desc_v(src)}, i32 {a}, i32 0, i32 0)")
                for j in range(j0, min(j0 + 4, len(dws))):
                    x = s.op(f"extractelement <4 x i32> {v}, i32 {j - j0}")
                    ev[j] = s.op(f"add i32 {ev[j]}, {s.op(f'and i32 {x}, 16711935')}")
                    od[j] = s.op(f"add i32 {od[j]}, {s.op(f'and i32 {s.op(f'lshr i32 {x}, 8')}, 16711935')}")
        base = s.here(nd * 4)
        for j, d in enumerate(dws):
            # / 9: the two 16-bit lanes, x * 7282 >> 16 per lane
            e0 = s.op(f"mul i32 {s.op(f'and i32 {ev[j]}, 65535')}, 7282")
            e1 = s.op(f"mul i32 {s.op(f'lshr i32 {ev[j]}, 16')}, 7282")
            o0 = s.op(f"mul i32 {s.op(f'and i32 {od[j]}, 65535')}, 7282")
            o1 = s.op(f"mul i32 {s.op(f'lshr i32 {od[j]}, 16')}, 7282")
            w0 = s.op(f"or i32 {s.op(f'lshr i32 {e0}, 16')}, {s.op(f'and i32 {o0}, 16711680')}")
            w1 = s.op(f"or i32 {s.op(f'and i32 {e1}, 16711680')}, {s.op(f'and i32 {o1}, 4278190080')}")
            word = s.op(f"or i32 {w0}, {w1}")
            s.e(f"  call void @llvm.amdgcn.raw.buffer.store.i32(i32 {word}, <4 x i32> {s.desc_v(dst)}, i32 {s.op(f'add i32 {base}, {4 * d}')}, i32 0, i32 0)")
        add(s.name, s, *groups(w, h))


def bench_first16():
    """First layer of 1/16: 12 fp32 channels + 81 costs, here as bytes: 3 + 6 vec4 fetches per tap instead of 24."""
    _, c, _, _, w, h, k = lvl(16)
    s = S("bfirstpk16", w, h)
    taps = s.taps3(16 * 9)
    acc = [fl(0.0)] * c
    for tap in taps:
        for g in range(3):
            v = s.load4(FP16, s.op(f"add i32 {tap}, {16 * g}") if g else tap)
            for x in v:
                acc = [s.mac(x, a) for a in acc]
        n = 0
        for g in range(3, 9):
            a = s.op(f"add i32 {tap}, {16 * g}")
            v = s.op(f"call <4 x i32> @llvm.amdgcn.raw.buffer.load.v4i32(<4 x i32> {s.desc_v(FP16)}, i32 {a}, i32 0, i32 0)")
            for j in range(4):
                d = s.op(f"extractelement <4 x i32> {v}, i32 {j}")
                for b in range(4):
                    if n < k:
                        x = s.op(f"uitofp i32 {s.op(f'and i32 {s.op(f'lshr i32 {d}, {8 * b}')}, 255')} to float")
                        acc = [s.mac(x, a2) for a2 in acc]
                        n += 1
    acc = [s.leaky(a) for a in acc]
    off = s.here(16 * vec(max(c, k)))
    for g in range(vec(c)):
        s.store4(B[16], s.op(f"add i32 {off}, {16 * g}") if g else off, acc[g * 4:g * 4 + 4])
    add(s.name, s, *groups(w, h))


if os.environ.get("NET_BENCH"):
    passes.clear()
    for mode in ("base", "nofetch", "nofetchs", "sgpr", "fetch", "clause", "f16", "lds"):
        bench_conv(mode, 4)
    for mode in ("base", "nofetch", "sgpr", "fetch"):
        bench_conv(mode, 16)
    level_cost(2)
    bench_sad_pk(4)
    bench_box_pk(4)
    level_cost(0)
    bench_sad_pk(16)
    bench_box_pk(16)
    level_conv(0)
    passes[:] = [p for p in passes if not p[0].startswith(("res16", "head16"))]
    bench_first16()
