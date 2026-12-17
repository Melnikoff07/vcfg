; user_sgprs=2
; tgid_y=1
; zc8 (ZCAM mode 2, 2.36 canvas tier only): the ZCHEAP depth rule h2 + cp + zq + raw, policy D3, as one pass AFTER
; warp8z and BEFORE rcas8 that rewrites the scanout T#out in place. Order of the ZCAM passes: zm8 (depth mips), zg8 (tile
; gate), ..., warp8z, zc8. Model / formula table: E:/ngfg/port/scan/zc8/zc8ref.py run_gpu (gate = zg8), bit-checked on
; the host (zc8/bitcheck_zc8.py).
; Dispatch 240 x 135 groups of 8x8 lanes, lane = output px (x = 8 gx + tid % 8, y = 8 gy + tid / 8).
; ROUND 2: dispatch 128 x 16 = 2048 groups (not 240 x 135); group i = 128 gy + gx takes entry i of zg8's open-tile
; list (count at V#ZCW +0x88F00, entries at +0x9A000: tx | ty << 16) and works on that 8 px tile; i >= count -> return
; after 1 scalar load; count > 2048 -> every group returns (the frame keeps warp8z's output: all or nothing). zg8 writes 0 everywhere when the model is absent (flags bit 1) or not ok, so zc8 then changes nothing.
; Each lane reads / writes ONLY its own px of T#out (ph4: one image.load, at most one image.store, at (x, y)).
; Open group: ph2 (all lanes): quad q = 2x2 px decided at its top-left px; 2.36's vector state there recomputed from F /
; F prev exactly as warp8t (coh, bilinear vector, 4 corners); the quad's 4 lanes share the work: layer k (+ k + 4) of
; {0, bilinear, f00, f10, f01, f11} and candidates c = k, k + 4 of (V2, p0, pL, pR, pU, pD, eA, eB) -> LDS records;
; ph3 (lane k = 0): the any-winner fold over the 6 field candidates, eW and its record, the ordered best fold
; (c = 0..7, eW), the current layer (warp8z's stat_w bit of the quad's top-left px: +0x1000 + 8 g), nearer -> LDS;
; ph4 (all lanes): colW, the tau_keep test, warp8z's cut | hud | marker bit (+0x41000 + 8 g: px kept), the store.
; table: +0x00 T#prev = A, +0x20 T#cur = B, +0x40 T#out, +0x60 S#, +0xF0 V#V2, +0x100 V#F cur, +0x110 V#F prev,
;   +0x230 V#ZA, +0x240 V#ZB (480x270 FP16 near depth), +0x250 V#ZCW (model: 16 floats {H[9], t[3], rs, inl, ok, 0}),
;   +0x2F0 flags (bit 0 = F prev is the previous pair's field, else the dynamic-object clause is off).
; Depth taps: NaN -> 0, clamped [0, 1], log2 of max(z, 2^-30). e: 3 fixed-point steps, |den| < 1e-6 -> 1e-6, rcp.
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 immarg, i32, i32, <8 x i32>, i32 immarg, i32 immarg)
declare void @llvm.amdgcn.image.store.2d.v4f32.i32(<4 x float>, i32 immarg, i32, i32, <8 x i32>, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32>, i32, i32 immarg)
declare <2 x i32> @llvm.amdgcn.s.buffer.load.v2i32(<4 x i32>, i32, i32 immarg)
declare i32 @llvm.amdgcn.s.buffer.load.i32(<4 x i32>, i32, i32 immarg)
declare float @llvm.amdgcn.rcp.f32(float)
declare void @llvm.amdgcn.s.barrier()
declare float @llvm.floor.f32(float)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.log2.f32(float)
declare float @llvm.sqrt.f32(float)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)

; LDS (i32 slots): [6 q + 0..5] layers of quad q {0, bilinear, f00, f10, f01, f11}, [96 + q] coh, [112 + q] tr_ok,
; [128 + 6 (8 q + c) + 0..5] candidate record {ss + 2 el, zc, zr, ec, vx, vy}, [896 + 3 q] {nearer, bvx, bvy}.
@lds = internal addrspace(3) global [944 x i32] undef, align 16

define internal void @bar() alwaysinline {
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define internal float @lf(i32 %i) alwaysinline {
  %p = getelementptr [944 x i32], ptr addrspace(3) @lds, i32 0, i32 %i
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}

define internal void @sf(i32 %i, float %v) alwaysinline {
  %p = getelementptr [944 x i32], ptr addrspace(3) @lds, i32 0, i32 %i
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}

define internal void @si(i32 %i, i32 %v) alwaysinline {
  %p = getelementptr [944 x i32], ptr addrspace(3) @lds, i32 0, i32 %i
  store i32 %v, ptr addrspace(3) %p, align 4
  ret void
}

define internal void @amax(i32 %i, float %v) alwaysinline {
  %p = getelementptr [944 x i32], ptr addrspace(3) @lds, i32 0, i32 %i
  %b = bitcast float %v to i32
  %o = atomicrmw umax ptr addrspace(3) %p, i32 %b syncscope("workgroup") monotonic, align 4
  ret void
}

define internal void @amin(i32 %i, float %v) alwaysinline {
  %p = getelementptr [944 x i32], ptr addrspace(3) @lds, i32 0, i32 %i
  %b = bitcast float %v to i32
  %o = atomicrmw umin ptr addrspace(3) %p, i32 %b syncscope("workgroup") monotonic, align 4
  ret void
}

define internal <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 %o) alwaysinline {
  %p = getelementptr i8, ptr addrspace(4) %tbl, i64 %o
  %v = load <4 x i32>, ptr addrspace(4) %p, align 16, !invariant.load !0
  ret <4 x i32> %v
}

define internal <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 %o) alwaysinline {
  %p = getelementptr i8, ptr addrspace(4) %tbl, i64 %o
  %v = load <8 x i32>, ptr addrspace(4) %p, align 32, !invariant.load !0
  ret <8 x i32> %v
}

; packed F word of block (ix, iy) (both already in range)
define internal <2 x float> @ldF(<4 x i32> %vf, i32 %ix, i32 %iy) alwaysinline {
  %r = mul i32 %iy, 120
  %i = add i32 %r, %ix
  %o = shl i32 %i, 3
  %v = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vf, i32 %o, i32 0, i32 0)
  ret <2 x float> %v
}

; packed word -> {prim x, prim y, sec x, sec y} (zw.decode_blocks)
define internal <4 x float> @dec(<2 x float> %w) alwaysinline {
  %x = extractelement <2 x float> %w, i32 0
  %y = extractelement <2 x float> %w, i32 1
  %bx = bitcast float %x to i32
  %by = bitcast float %y to i32
  %m = and i32 %bx, 15
  %ms = icmp ne i32 %m, 0
  %v1xb = and i32 %bx, -4096
  %v1yb = and i32 %by, -256
  %v1x = bitcast i32 %v1xb to float
  %v1y = bitcast i32 %v1yb to float
  %ax = call float @llvm.fabs.f32(float %v1x)
  %ay = call float @llvm.fabs.f32(float %v1y)
  %zx = fcmp ole float %ax, 0.0625
  %zy = fcmp ole float %ay, 0.0625
  %v1xz = select i1 %zx, float 0.0, float %v1x
  %v1yz = select i1 %zy, float 0.0, float %v1y
  %px = select i1 %ms, float %v1xz, float %x
  %py = select i1 %ms, float %v1yz, float %y
  %cxs = shl i32 %bx, 20
  %cxa = ashr i32 %cxs, 24
  %cx2 = shl i32 %cxa, 1
  %cxf = sitofp i32 %cx2 to float
  %cys = shl i32 %by, 24
  %cya = ashr i32 %cys, 24
  %cy2 = shl i32 %cya, 1
  %cyf = sitofp i32 %cy2 to float
  %sx = select i1 %ms, float %cxf, float %px
  %sy = select i1 %ms, float %cyf, float %py
  %r0 = insertelement <4 x float> undef, float %px, i32 0
  %r1 = insertelement <4 x float> %r0, float %py, i32 1
  %r2 = insertelement <4 x float> %r1, float %sx, i32 2
  %r3 = insertelement <4 x float> %r2, float %sy, i32 3
  ret <4 x float> %r3
}

; 8x8 sub-corner (qx, qy) in {0..3}^2 of the 2x2 loaded blocks (vcfg_warp._eval_sub_corner)
define internal <2 x float> @subc(<2 x float> %r00, <2 x float> %r10, <2 x float> %r01, <2 x float> %r11, i32 %qx, i32 %qy) alwaysinline {
  %ux = icmp sge i32 %qx, 2
  %uy = icmp sge i32 %qy, 2
  %rt = select i1 %ux, <2 x float> %r10, <2 x float> %r00
  %rb = select i1 %ux, <2 x float> %r11, <2 x float> %r01
  %raw = select i1 %uy, <2 x float> %rb, <2 x float> %rt
  %qxa = and i32 %qx, 1
  %qya = and i32 %qy, 1
  %qys = shl i32 %qya, 1
  %qb = or i32 %qxa, %qys
  %x = extractelement <2 x float> %raw, i32 0
  %bx = bitcast float %x to i32
  %m = and i32 %bx, 15
  %mm = lshr i32 %m, %qb
  %u2 = and i32 %mm, 1
  %use2 = icmp ne i32 %u2, 0
  %d = call <4 x float> @dec(<2 x float> %raw)
  %ps = shufflevector <4 x float> %d, <4 x float> undef, <2 x i32> <i32 0, i32 1>
  %ss = shufflevector <4 x float> %d, <4 x float> undef, <2 x i32> <i32 2, i32 3>
  %v = select i1 %use2, <2 x float> %ss, <2 x float> %ps
  ret <2 x float> %v
}

; 480x270 cell index of a full-res coordinate: floor((x + .5) / 4), clamped in float (NaN -> 0)
define internal i32 @qcell(float %x, float %hi) alwaysinline {
  %a = fadd float %x, 0.5
  %b = fmul float %a, 0.25
  %f = call float @llvm.floor.f32(float %b)
  %m = call float @llvm.maxnum.f32(float %f, float 0.0)
  %c = call float @llvm.minnum.f32(float %m, float %hi)
  %i = fptosi float %c to i32
  ret i32 %i
}

; raw near depth of cell (ix, iy): FP16, NaN -> 0, clamped [0, 1], +0
define internal float @qtc(<4 x i32> %vz, i32 %ix, i32 %iy) alwaysinline {
  %r = mul i32 %iy, 480
  %i = add i32 %r, %ix
  %o0 = shl i32 %i, 1
  %o = and i32 %o0, -4
  %w = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o, i32 0, i32 0)
  %s0 = and i32 %i, 1
  %s = shl i32 %s0, 4
  %ws = lshr i32 %w, %s
  %h = trunc i32 %ws to i16
  %hf = bitcast i16 %h to half
  %f = fpext half %hf to float
  %a = call float @llvm.maxnum.f32(float %f, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float 1.0)
  %c = fadd float %b, 0.0
  ret float %c
}

define internal float @qt(<4 x i32> %vz, float %x, float %y) alwaysinline {
  %ix = call i32 @qcell(float %x, float 479.0)
  %iy = call i32 @qcell(float %y, float 269.0)
  %z = call float @qtc(<4 x i32> %vz, i32 %ix, i32 %iy)
  ret float %z
}

; layer of vector v at (X, Y): min(qA(p + v/2), qB(p - v/2)), raw
define internal float @lay(<4 x i32> %za, <4 x i32> %zb, float %X, float %Y, float %vx, float %vy) alwaysinline {
  %hx = fmul float %vx, 0.5
  %hy = fmul float %vy, 0.5
  %xa = fadd float %X, %hx
  %ya = fadd float %Y, %hy
  %xb = fsub float %X, %hx
  %yb = fsub float %Y, %hy
  %a = call float @qt(<4 x i32> %za, float %xa, float %ya)
  %b = call float @qt(<4 x i32> %zb, float %xb, float %yb)
  %m = call float @llvm.minnum.f32(float %a, float %b)
  ret float %m
}

define internal float @lz(float %z) alwaysinline {
  %m = call float @llvm.maxnum.f32(float %z, float 0x3E10000000000000)
  %l = call float @llvm.log2.f32(float %m)
  ret float %l
}

define internal float @nrm(float %x, float %y) alwaysinline {
  %a = fmul float %x, %x
  %b = fmul float %y, %y
  %c = fadd float %a, %b
  %s = call float @llvm.sqrt.f32(float %c)
  ret float %s
}

; static vector of raw depth rho at mid px centre (X, Y) (zc8ref.e_vec 'px', NIT 3)
define internal <2 x float> @ev(<4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %X, float %Y, float %rho) alwaysinline {
entry:
  %r = fmul float %rho, %ri
  %h0 = extractelement <4 x float> %m0, i32 0
  %h1 = extractelement <4 x float> %m0, i32 1
  %h2 = extractelement <4 x float> %m0, i32 2
  %h3 = extractelement <4 x float> %m0, i32 3
  %h4 = extractelement <4 x float> %m1, i32 0
  %h5 = extractelement <4 x float> %m1, i32 1
  %h6 = extractelement <4 x float> %m1, i32 2
  %h7 = extractelement <4 x float> %m1, i32 3
  %h8 = extractelement <4 x float> %m2, i32 0
  %h9 = extractelement <4 x float> %m2, i32 1
  %h10 = extractelement <4 x float> %m2, i32 2
  %h11 = extractelement <4 x float> %m2, i32 3
  br label %it
it:
  %i = phi i32 [ 0, %entry ], [ %in, %it ]
  %xb = phi float [ %X, %entry ], [ %xbn, %it ]
  %yb = phi float [ %Y, %entry ], [ %ybn, %it ]
  %d1 = fmul float %h6, %xb
  %d2 = fmul float %h7, %yb
  %d3 = fadd float %d1, %d2
  %d4 = fadd float %d3, %h8
  %d5 = fmul float %h11, %r
  %dn0 = fadd float %d4, %d5
  %adn = call float @llvm.fabs.f32(float %dn0)
  %sml = fcmp olt float %adn, 0x3EB0C6F7A0000000
  %dn = select i1 %sml, float 0x3EB0C6F7A0000000, float %dn0
  %rd = call float @llvm.amdgcn.rcp.f32(float %dn)
  %a1 = fmul float %h0, %xb
  %a2 = fmul float %h1, %yb
  %a3 = fadd float %a1, %a2
  %a4 = fadd float %a3, %h2
  %a5 = fmul float %h9, %r
  %ax = fadd float %a4, %a5
  %vx0 = fmul float %ax, %rd
  %vx = fsub float %vx0, %xb
  %b1 = fmul float %h3, %xb
  %b2 = fmul float %h4, %yb
  %b3 = fadd float %b1, %b2
  %b4 = fadd float %b3, %h5
  %b5 = fmul float %h10, %r
  %ay = fadd float %b4, %b5
  %vy0 = fmul float %ay, %rd
  %vy = fsub float %vy0, %yb
  %hx = fmul float %vx, 0.5
  %hy = fmul float %vy, 0.5
  %xbn = fsub float %X, %hx
  %ybn = fsub float %Y, %hy
  %in = add i32 %i, 1
  %more = icmp ult i32 %in, 3
  br i1 %more, label %it, label %done, !llvm.loop !1
done:
  %o0 = insertelement <2 x float> undef, float %vx, i32 0
  %o1 = insertelement <2 x float> %o0, float %vy, i32 1
  ret <2 x float> %o1
}

; ---------------------------------------------------------------- ph1: the tile's gate byte (zg8) - uniform
define internal i32 @ph1(ptr addrspace(4) %tbl, i32 %gx, i32 %gy) alwaysinline {
  ; the group's entry of zg8's open-tile list: -1 when past the count, or when the count exceeds the dispatch (2048):
  ; then the whole frame keeps warp8z's output (all or nothing, never an arbitrary subset)
  %vz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  %n = call i32 @llvm.amdgcn.s.buffer.load.i32(<4 x i32> %vz, i32 560896, i32 0)
  %g0 = shl i32 %gy, 7
  %g = add i32 %g0, %gx
  %in = icmp ult i32 %g, %n
  %fits = icmp ule i32 %n, 2048
  %ok = and i1 %in, %fits
  br i1 %ok, label %rd, label %no
rd:
  %g4 = shl i32 %g, 2
  %o = add i32 %g4, 630784
  %t = call i32 @llvm.amdgcn.s.buffer.load.i32(<4 x i32> %vz, i32 %o, i32 0)
  ret i32 %t
no:
  ret i32 -1
}

; one candidate's record at the quad px (X, Y): {flags = ss + 2 el, zc = log2 layer, zr = raw layer, ec}
define internal <4 x float> @crec(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %za, <4 x i32> %zb,
                                  <4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %X, float %Y,
                                  float %vx, float %vy, <4 x float> %own, i1 %trok) alwaysinline {
  %cx = fadd float %X, 0.5
  %cy = fadd float %Y, 0.5
  %hx = fmul float %vx, 0.5
  %hy = fmul float %vy, 0.5
  %xa = fadd float %X, %hx
  %ya = fadd float %Y, %hy
  %xb = fsub float %X, %hx
  %yb = fsub float %Y, %hy
  %za_ = call float @qt(<4 x i32> %za, float %xa, float %ya)
  %zb_ = call float @qt(<4 x i32> %zb, float %xb, float %yb)
  %ua = fadd float %cx, %hx
  %va = fadd float %cy, %hy
  %ub = fsub float %cx, %hx
  %vb = fsub float %cy, %hy
  %ca = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %ua, float %va, <8 x i32> %tp, <4 x i32> %sm, i1 false, i32 0, i32 0)
  %cb = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %ub, float %vb, <8 x i32> %tc, <4 x i32> %sm, i1 false, i32 0, i32 0)
  %ec = call float @mean3(<4 x float> %ca, <4 x float> %cb)
  %la = call float @lz(float %za_)
  %lb = call float @lz(float %zb_)
  %dl0 = fsub float %la, %lb
  %dl = call float @llvm.fabs.f32(float %dl0)
  %s1 = fcmp ole float %ec, 0x3FA99999A0000000
  %s2 = fcmp ole float %dl, 0x3FC3333340000000
  %ss = and i1 %s1, %s2
  %zc = call float @llvm.minnum.f32(float %la, float %lb)
  %zr = call float @llvm.minnum.f32(float %za_, float %zb_)
  %rz = call float @llvm.maxnum.f32(float %zr, float 0x3E10000000000000)
  %e2 = call <2 x float> @ev(<4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %cx, float %cy, float %rz)
  %e2x = extractelement <2 x float> %e2, i32 0
  %e2y = extractelement <2 x float> %e2, i32 1
  %sdx = fsub float %vx, %e2x
  %sdy = fsub float %vy, %e2y
  %sn1 = call float @nrm(float %sdx, float %sdy)
  %sn2 = call float @nrm(float %e2x, float %e2y)
  %sl0 = fmul float %sn2, 0x3FB47AE140000000
  %sl = fadd float %sl0, 1.5
  %stv = fcmp ole float %sn1, %sl
  %ox = extractelement <4 x float> %own, i32 0
  %oy = extractelement <4 x float> %own, i32 1
  %osx = extractelement <4 x float> %own, i32 2
  %osy = extractelement <4 x float> %own, i32 3
  %q1x = fsub float %vx, %ox
  %q1y = fsub float %vy, %oy
  %q1ax = call float @llvm.fabs.f32(float %q1x)
  %q1ay = call float @llvm.fabs.f32(float %q1y)
  %q1 = fadd float %q1ax, %q1ay
  %q2x = fsub float %vx, %osx
  %q2y = fsub float %vy, %osy
  %q2ax = call float @llvm.fabs.f32(float %q2x)
  %q2ay = call float @llvm.fabs.f32(float %q2y)
  %q2 = fadd float %q2ax, %q2ay
  %own1 = fcmp ole float %q1, 0x3F847AE140000000
  %own2 = fcmp ole float %q2, 0x3F847AE140000000
  %isown = or i1 %own1, %own2
  %dyn = and i1 %isown, %trok
  %sd = or i1 %stv, %dyn
  %el = and i1 %ss, %sd
  %f1 = select i1 %ss, float 1.0, float 0.0
  %f2 = select i1 %el, float 2.0, float 0.0
  %fl = fadd float %f1, %f2
  %r0 = insertelement <4 x float> undef, float %fl, i32 0
  %r1 = insertelement <4 x float> %r0, float %zc, i32 1
  %r2 = insertelement <4 x float> %r1, float %zr, i32 2
  %r3 = insertelement <4 x float> %r2, float %ec, i32 3
  ret <4 x float> %r3
}

; own block decode (tile-uniform: the 8 px tile lies in one 16 px block)
define internal <4 x float> @ownb(<4 x i32> %vf, i32 %gx, i32 %gy) alwaysinline {
  %bx0 = lshr i32 %gx, 1
  %by0 = lshr i32 %gy, 1
  %bx = call i32 @llvm.smin.i32(i32 %bx0, i32 119)
  %by = call i32 @llvm.smin.i32(i32 %by0, i32 67)
  %w = call <2 x float> @ldF(<4 x i32> %vf, i32 %bx, i32 %by)
  %d = call <4 x float> @dec(<2 x float> %w)
  ret <4 x float> %d
}

; ---------------------------------------------------------------- ph2: quad state + 2 of the 8 candidates per lane
; lane: quad q = (ly / 2) * 4 + lx / 2 (px (8 gx + (lx & 6), 8 gy + (ly & 6))), k = (ly & 1) * 2 + (lx & 1);
; layers {0, 2.36's bilinear vector, f00, f10, f01, f11}: lane k computes layer k (and k + 4 for k < 2);
; candidates (V2, p0, pL, pR, pU, pD, eA, eB): lane k computes c = k and c = k + 4.
define internal i32 @ph2(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %tp = call <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 0)
  %tc = call <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 32)
  %sm = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 96)
  %vf = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 256)
  %vfp = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 272)
  %za = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 560)
  %zb = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 576)
  %vz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  %m0 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 0, i32 0)
  %m1 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 16, i32 0)
  %m2 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 32, i32 0)
  %m3 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 48, i32 0)
  %rs = extractelement <4 x float> %m3, i32 0
  %ri = call float @llvm.amdgcn.rcp.f32(float %rs)
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 752
  %fl = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %fl1 = and i32 %fl, 1
  %trp = icmp ne i32 %fl1, 0
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %lxq = and i32 %lx, 6
  %lyq = and i32 %ly, 6
  %qx = lshr i32 %lx, 1
  %qy = lshr i32 %ly, 1
  %qy4 = shl i32 %qy, 2
  %q = add i32 %qy4, %qx
  %kx = and i32 %lx, 1
  %ky = and i32 %ly, 1
  %ky2 = shl i32 %ky, 1
  %k = add i32 %ky2, %kx
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %xq = add i32 %gx8, %lxq
  %yq = add i32 %gy8, %lyq
  %X = uitofp i32 %xq to float
  %Y = uitofp i32 %yq to float
  %cbx0 = lshr i32 %xq, 4
  %cby0 = lshr i32 %yq, 4
  %cbx = call i32 @llvm.smin.i32(i32 %cbx0, i32 119)
  %cby = call i32 @llvm.smin.i32(i32 %cby0, i32 67)
  %fc = call <2 x float> @ldF(<4 x i32> %vf, i32 %cbx, i32 %cby)
  %fcx = extractelement <2 x float> %fc, i32 0
  %fcy = extractelement <2 x float> %fc, i32 1
  %u = fadd float %X, 0.5
  %v = fadd float %Y, 0.5
  %ub0 = fadd float %u, %fcx
  %vb0 = fadd float %v, %fcy
  %ub1 = fmul float %ub0, 0.0625
  %vb1 = fmul float %vb0, 0.0625
  %ubi = fptosi float %ub1 to i32
  %vbi = fptosi float %vb1 to i32
  %ubx0 = call i32 @llvm.smax.i32(i32 %ubi, i32 0)
  %uby0 = call i32 @llvm.smax.i32(i32 %vbi, i32 0)
  %ubx = call i32 @llvm.smin.i32(i32 %ubx0, i32 119)
  %uby = call i32 @llvm.smin.i32(i32 %uby0, i32 67)
  %fp = call <2 x float> @ldF(<4 x i32> %vfp, i32 %ubx, i32 %uby)
  %fpx = extractelement <2 x float> %fp, i32 0
  %fpy = extractelement <2 x float> %fp, i32 1
  %axq = fsub float %fcx, %fpx
  %ayq = fsub float %fcy, %fpy
  %afcx = call float @llvm.fabs.f32(float %fcx)
  %afcy = call float @llvm.fabs.f32(float %fcy)
  %afpx = call float @llvm.fabs.f32(float %fpx)
  %afpy = call float @llvm.fabs.f32(float %fpy)
  %vmc = fadd float %afcx, %afcy
  %vmp = fadd float %afpx, %afpy
  %vmin = call float @llvm.minnum.f32(float %vmc, float %vmp)
  %dt1 = fmul float %fcx, %fpx
  %dt2 = fmul float %fcy, %fpy
  %dot = fadd float %dt1, %dt2
  %q1 = fcmp ogt float %dot, 0.0
  %q2 = fcmp ogt float %vmin, 2.0
  %aax = call float @llvm.fabs.f32(float %axq)
  %aay = call float @llvm.fabs.f32(float %ayq)
  %am = fadd float %aax, %aay
  %vml = fmul float %vmin, 1.25
  %q3 = fcmp ole float %am, %vml
  %q12 = and i1 %q1, %q2
  %qok = and i1 %q12, %q3
  %dqx0 = fmul float %axq, -0.125
  %dqy0 = fmul float %ayq, -0.125
  %dqx1 = call float @llvm.maxnum.f32(float %dqx0, float -4.0)
  %dqy1 = call float @llvm.maxnum.f32(float %dqy0, float -4.0)
  %dqx2 = call float @llvm.minnum.f32(float %dqx1, float 4.0)
  %dqy2 = call float @llvm.minnum.f32(float %dqy1, float 4.0)
  %dqx = select i1 %qok, float %dqx2, float 0.0
  %dqy = select i1 %qok, float %dqy2, float 0.0
  %xfs = fadd float %X, %dqx
  %yfs = fadd float %Y, %dqy
  %fbx0 = fmul float %xfs, 0.0625
  %fby0 = fmul float %yfs, 0.0625
  %fbx = fsub float %fbx0, 0.46875
  %fby = fsub float %fby0, 0.46875
  %flx = call float @llvm.floor.f32(float %fbx)
  %fly = call float @llvm.floor.f32(float %fby)
  %wx0 = fsub float %fbx, %flx
  %wy0 = fsub float %fby, %fly
  %ixr = fptosi float %flx to i32
  %iyr = fptosi float %fly to i32
  %ixr1 = add i32 %ixr, 1
  %iyr1 = add i32 %iyr, 1
  %ix0a = call i32 @llvm.smax.i32(i32 %ixr, i32 0)
  %ix0 = call i32 @llvm.smin.i32(i32 %ix0a, i32 119)
  %ix1a = call i32 @llvm.smax.i32(i32 %ixr1, i32 0)
  %ix1 = call i32 @llvm.smin.i32(i32 %ix1a, i32 119)
  %iy0a = call i32 @llvm.smax.i32(i32 %iyr, i32 0)
  %iy0 = call i32 @llvm.smin.i32(i32 %iy0a, i32 67)
  %iy1a = call i32 @llvm.smax.i32(i32 %iyr1, i32 0)
  %iy1 = call i32 @llvm.smin.i32(i32 %iy1a, i32 67)
  %r00 = call <2 x float> @ldF(<4 x i32> %vf, i32 %ix0, i32 %iy0)
  %r10 = call <2 x float> @ldF(<4 x i32> %vf, i32 %ix1, i32 %iy0)
  %r01 = call <2 x float> @ldF(<4 x i32> %vf, i32 %ix0, i32 %iy1)
  %r11 = call <2 x float> @ldF(<4 x i32> %vf, i32 %ix1, i32 %iy1)
  %e00 = extractelement <2 x float> %r00, i32 0
  %e10 = extractelement <2 x float> %r10, i32 0
  %e01 = extractelement <2 x float> %r01, i32 0
  %e11 = extractelement <2 x float> %r11, i32 0
  %k00 = bitcast float %e00 to i32
  %k10 = bitcast float %e10 to i32
  %k01 = bitcast float %e01 to i32
  %k11 = bitcast float %e11 to i32
  %ko1 = or i32 %k00, %k10
  %ko2 = or i32 %k01, %k11
  %ko = or i32 %ko1, %ko2
  %km = and i32 %ko, 15
  %split = icmp ne i32 %km, 0
  %fx80 = fmul float %wx0, 2.0
  %fy80 = fmul float %wy0, 2.0
  %fx8 = fadd float %fx80, 0.5
  %fy8 = fadd float %fy80, 0.5
  %ffx = call float @llvm.floor.f32(float %fx8)
  %ffy = call float @llvm.floor.f32(float %fy8)
  %wx8 = fsub float %fx8, %ffx
  %wy8 = fsub float %fy8, %ffy
  %sx = fptosi float %ffx to i32
  %sy = fptosi float %ffy to i32
  %sx1 = add i32 %sx, 1
  %sy1 = add i32 %sy, 1
  %s00 = call <2 x float> @subc(<2 x float> %r00, <2 x float> %r10, <2 x float> %r01, <2 x float> %r11, i32 %sx, i32 %sy)
  %s10 = call <2 x float> @subc(<2 x float> %r00, <2 x float> %r10, <2 x float> %r01, <2 x float> %r11, i32 %sx1, i32 %sy)
  %s01 = call <2 x float> @subc(<2 x float> %r00, <2 x float> %r10, <2 x float> %r01, <2 x float> %r11, i32 %sx, i32 %sy1)
  %s11 = call <2 x float> @subc(<2 x float> %r00, <2 x float> %r10, <2 x float> %r01, <2 x float> %r11, i32 %sx1, i32 %sy1)
  %f00 = select i1 %split, <2 x float> %s00, <2 x float> %r00
  %f10 = select i1 %split, <2 x float> %s10, <2 x float> %r10
  %f01 = select i1 %split, <2 x float> %s01, <2 x float> %r01
  %f11 = select i1 %split, <2 x float> %s11, <2 x float> %r11
  %wx = select i1 %split, float %wx8, float %wx0
  %wy = select i1 %split, float %wy8, float %wy0
  %f00x = extractelement <2 x float> %f00, i32 0
  %f00y = extractelement <2 x float> %f00, i32 1
  %f10x = extractelement <2 x float> %f10, i32 0
  %f10y = extractelement <2 x float> %f10, i32 1
  %f01x = extractelement <2 x float> %f01, i32 0
  %f01y = extractelement <2 x float> %f01, i32 1
  %f11x = extractelement <2 x float> %f11, i32 0
  %f11y = extractelement <2 x float> %f11, i32 1
  %mxa = call float @llvm.maxnum.f32(float %f00x, float %f10x)
  %mxb = call float @llvm.maxnum.f32(float %f01x, float %f11x)
  %mxx = call float @llvm.maxnum.f32(float %mxa, float %mxb)
  %mya = call float @llvm.maxnum.f32(float %f00y, float %f10y)
  %myb = call float @llvm.maxnum.f32(float %f01y, float %f11y)
  %mxy = call float @llvm.maxnum.f32(float %mya, float %myb)
  %nxa = call float @llvm.minnum.f32(float %f00x, float %f10x)
  %nxb = call float @llvm.minnum.f32(float %f01x, float %f11x)
  %nnx = call float @llvm.minnum.f32(float %nxa, float %nxb)
  %nya = call float @llvm.minnum.f32(float %f00y, float %f10y)
  %nyb = call float @llvm.minnum.f32(float %f01y, float %f11y)
  %nny = call float @llvm.minnum.f32(float %nya, float %nyb)
  %spx = fsub float %mxx, %nnx
  %spy = fsub float %mxy, %nny
  %spr = call float @llvm.maxnum.f32(float %spx, float %spy)
  %amxx = call float @llvm.fabs.f32(float %mxx)
  %annx = call float @llvm.fabs.f32(float %nnx)
  %amxy = call float @llvm.fabs.f32(float %mxy)
  %anny = call float @llvm.fabs.f32(float %nny)
  %vm4a = call float @llvm.maxnum.f32(float %amxx, float %annx)
  %vm4b = call float @llvm.maxnum.f32(float %amxy, float %anny)
  %vm4 = fadd float %vm4a, %vm4b
  %ct0 = fmul float %vm4, 0.125
  %ct = call float @llvm.maxnum.f32(float %ct0, float 2.0)
  %coh = fcmp ole float %spr, %ct
  %iwx = fsub float 1.0, %wx
  %iwy = fsub float 1.0, %wy
  %w00 = fmul float %iwx, %iwy
  %w10 = fmul float %wx, %iwy
  %w01 = fmul float %iwx, %wy
  %w11 = fmul float %wx, %wy
  %bx1a = fmul float %f00x, %w00
  %bx1b = fmul float %f10x, %w10
  %qbx1 = fadd float %bx1a, %bx1b
  %bx2a = fmul float %f01x, %w01
  %bx2b = fmul float %f11x, %w11
  %qbx2 = fadd float %bx2a, %bx2b
  %vbx = fadd float %qbx1, %qbx2
  %by1a = fmul float %f00y, %w00
  %by1b = fmul float %f10y, %w10
  %by1s = fadd float %by1a, %by1b
  %by2a = fmul float %f01y, %w01
  %by2b = fmul float %f11y, %w11
  %by2s = fadd float %by2a, %by2b
  %vby = fadd float %by1s, %by2s
  ; layers
  br label %lyl
lyl:
  %li = phi i32 [ %k, %entry ], [ %lin, %lyl ]
  %c1 = icmp eq i32 %li, 1
  %c2 = icmp eq i32 %li, 2
  %c3 = icmp eq i32 %li, 3
  %c4 = icmp eq i32 %li, 4
  %c5 = icmp eq i32 %li, 5
  %sx5 = select i1 %c5, float %f11x, float 0.0
  %sy5 = select i1 %c5, float %f11y, float 0.0
  %sx4 = select i1 %c4, float %f01x, float %sx5
  %sy4 = select i1 %c4, float %f01y, float %sy5
  %sx3 = select i1 %c3, float %f10x, float %sx4
  %sy3 = select i1 %c3, float %f10y, float %sy4
  %sx2 = select i1 %c2, float %f00x, float %sx3
  %sy2 = select i1 %c2, float %f00y, float %sy3
  %lvx = select i1 %c1, float %vbx, float %sx2
  %lvy = select i1 %c1, float %vby, float %sy2
  %lyv = call float @lay(<4 x i32> %za, <4 x i32> %zb, float %X, float %Y, float %lvx, float %lvy)
  %q6 = mul i32 %q, 6
  %lo = add i32 %q6, %li
  call void @sf(i32 %lo, float %lyv)
  %lin = add i32 %li, 4
  %lmore = icmp ult i32 %lin, 6
  br i1 %lmore, label %lyl, label %lyd
lyd:
  ; per-quad flags: coh [96 + q], tr_ok [112 + q] (lane k = 0)
  %own = call <4 x float> @ownb(<4 x i32> %vf, i32 %gx, i32 %gy)
  %ox = extractelement <4 x float> %own, i32 0
  %oy = extractelement <4 x float> %own, i32 1
  br i1 %trp, label %trc, label %trd
trc:
  %pyf0 = fadd float %Y, %oy
  %pxf0 = fadd float %X, %ox
  %pyf1 = fmul float %pyf0, 0.0625
  %pxf1 = fmul float %pxf0, 0.0625
  %pyf = call float @llvm.floor.f32(float %pyf1)
  %pxf = call float @llvm.floor.f32(float %pxf1)
  %pyi = fptosi float %pyf to i32
  %pxi = fptosi float %pxf to i32
  %pyc0 = call i32 @llvm.smax.i32(i32 %pyi, i32 0)
  %pxc0 = call i32 @llvm.smax.i32(i32 %pxi, i32 0)
  %pyc = call i32 @llvm.smin.i32(i32 %pyc0, i32 67)
  %pxc = call i32 @llvm.smin.i32(i32 %pxc0, i32 119)
  %pw = call <2 x float> @ldF(<4 x i32> %vfp, i32 %pxc, i32 %pyc)
  %pd = call <4 x float> @dec(<2 x float> %pw)
  %ppx = extractelement <4 x float> %pd, i32 0
  %ppy = extractelement <4 x float> %pd, i32 1
  %tdx = fsub float %ox, %ppx
  %tdy = fsub float %oy, %ppy
  %tn1 = call float @nrm(float %tdx, float %tdy)
  %tn2 = call float @nrm(float %ox, float %oy)
  %tl0 = fmul float %tn2, 0x3FB47AE140000000
  %tl = fadd float %tl0, 1.5
  %tr = fcmp ole float %tn1, %tl
  br label %trd
trd:
  %trok = phi i1 [ false, %lyd ], [ %tr, %trc ]
  %k0 = icmp eq i32 %k, 0
  br i1 %k0, label %wq, label %cs
wq:
  %qc = add i32 %q, 96
  %cohf = select i1 %coh, float 1.0, float 0.0
  call void @sf(i32 %qc, float %cohf)
  %qt_ = add i32 %q, 112
  %trf = select i1 %trok, float 1.0, float 0.0
  call void @sf(i32 %qt_, float %trf)
  br label %cs
cs:
  ; depth at p of the map eA / eB use (lanes 2, 3 hold c = 6, 7)
  %kb = icmp eq i32 %k, 3
  %zm = select i1 %kb, <4 x i32> %zb, <4 x i32> %za
  %tp0 = call float @qt(<4 x i32> %zm, float %X, float %Y)
  %cxx = fadd float %X, 0.5
  %cyy = fadd float %Y, 0.5
  %v2y0 = lshr i32 %gy, 2
  %v2x0 = lshr i32 %gx, 2
  %v2y = call i32 @llvm.smin.i32(i32 %v2y0, i32 33)
  %v2x = call i32 @llvm.smin.i32(i32 %v2x0, i32 59)
  %bx0 = lshr i32 %gx, 1
  %by0 = lshr i32 %gy, 1
  %bx = call i32 @llvm.smin.i32(i32 %bx0, i32 119)
  %by = call i32 @llvm.smin.i32(i32 %by0, i32 67)
  br label %cl
cl:
  %c = phi i32 [ %k, %cs ], [ %cn, %cst ]
  %isv2 = icmp eq i32 %c, 0
  br i1 %isv2, label %cv2, label %cnb
cv2:
  %vv2 = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 240)
  %v2r = mul i32 %v2y, 60
  %v2i = add i32 %v2r, %v2x
  %v2o = shl i32 %v2i, 2
  %v2w = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vv2, i32 %v2o, i32 0, i32 0)
  %v2xs = shl i32 %v2w, 16
  %v2xa = ashr i32 %v2xs, 16
  %v2ya = ashr i32 %v2w, 16
  %v2xf = sitofp i32 %v2xa to float
  %v2yf = sitofp i32 %v2ya to float
  %v2xv = fmul float %v2xf, 4.0
  %v2yv = fmul float %v2yf, 4.0
  br label %cand
cnb:
  %isnb = icmp ult i32 %c, 6
  br i1 %isnb, label %cblk, label %ce
cblk:
  %cc2 = icmp eq i32 %c, 2
  %cc3 = icmp eq i32 %c, 3
  %cc4 = icmp eq i32 %c, 4
  %cc5 = icmp eq i32 %c, 5
  %ndx0 = select i1 %cc2, i32 -1, i32 0
  %ndx = select i1 %cc3, i32 1, i32 %ndx0
  %ndy0 = select i1 %cc4, i32 -1, i32 0
  %ndy = select i1 %cc5, i32 1, i32 %ndy0
  %nbx0 = add i32 %bx, %ndx
  %nby0 = add i32 %by, %ndy
  %nbx1 = call i32 @llvm.smax.i32(i32 %nbx0, i32 0)
  %nby1 = call i32 @llvm.smax.i32(i32 %nby0, i32 0)
  %nbx = call i32 @llvm.smin.i32(i32 %nbx1, i32 119)
  %nby = call i32 @llvm.smin.i32(i32 %nby1, i32 67)
  %nw = call <2 x float> @ldF(<4 x i32> %vf, i32 %nbx, i32 %nby)
  %nd = call <4 x float> @dec(<2 x float> %nw)
  %nvx = extractelement <4 x float> %nd, i32 0
  %nvy = extractelement <4 x float> %nd, i32 1
  br label %cand
ce:
  %rho = call float @llvm.maxnum.f32(float %tp0, float 0x3E10000000000000)
  %e1 = call <2 x float> @ev(<4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %cxx, float %cyy, float %rho)
  %evx = extractelement <2 x float> %e1, i32 0
  %evy = extractelement <2 x float> %e1, i32 1
  br label %cand
cand:
  %vx = phi float [ %v2xv, %cv2 ], [ %nvx, %cblk ], [ %evx, %ce ]
  %vy = phi float [ %v2yv, %cv2 ], [ %nvy, %cblk ], [ %evy, %ce ]
  %rec = call <4 x float> @crec(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %za, <4 x i32> %zb, <4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %X, float %Y, float %vx, float %vy, <4 x float> %own, i1 %trok)
  br label %cst
cst:
  ; [128 + 6 (8 q + c) + 0..5] = flags, zc, zr, ec, vx, vy
  %q8 = shl i32 %q, 3
  %qc8 = add i32 %q8, %c
  %r6 = mul i32 %qc8, 6
  %rb = add i32 %r6, 128
  %rf = extractelement <4 x float> %rec, i32 0
  %rzc = extractelement <4 x float> %rec, i32 1
  %rzr = extractelement <4 x float> %rec, i32 2
  %rec_ = extractelement <4 x float> %rec, i32 3
  call void @sf(i32 %rb, float %rf)
  %rb1 = add i32 %rb, 1
  call void @sf(i32 %rb1, float %rzc)
  %rb2 = add i32 %rb, 2
  call void @sf(i32 %rb2, float %rzr)
  %rb3 = add i32 %rb, 3
  call void @sf(i32 %rb3, float %rec_)
  %rb4 = add i32 %rb, 4
  call void @sf(i32 %rb4, float %vx)
  %rb5 = add i32 %rb, 5
  call void @sf(i32 %rb5, float %vy)
  %cn = add i32 %c, 4
  %cmore = icmp ult i32 %cn, 8
  br i1 %cmore, label %cl, label %done
done:
  ret i32 1
}

; ---------------------------------------------------------------- ph3: per quad (lane k = 0): folds, eW, decision
define internal i32 @ph3(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %kx = and i32 %lx, 1
  %ky = and i32 %ly, 1
  %kk = or i32 %kx, %ky
  %k0 = icmp eq i32 %kk, 0
  br i1 %k0, label %go, label %out
go:
  %tp = call <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 0)
  %tc = call <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 32)
  %sm = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 96)
  %vf = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 256)
  %za = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 560)
  %zb = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 576)
  %vz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  %m0 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 0, i32 0)
  %m1 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 16, i32 0)
  %m2 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 32, i32 0)
  %m3 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 48, i32 0)
  %rs = extractelement <4 x float> %m3, i32 0
  %ri = call float @llvm.amdgcn.rcp.f32(float %rs)
  %qx = lshr i32 %lx, 1
  %qy = lshr i32 %ly, 1
  %qy4 = shl i32 %qy, 2
  %q = add i32 %qy4, %qx
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %xq = add i32 %gx8, %lx
  %yq = add i32 %gy8, %ly
  %X = uitofp i32 %xq to float
  %Y = uitofp i32 %yq to float
  ; warp8z's stat_w > .5 bit of this (top-left) lane
  %g0 = mul i32 %gy, 240
  %g = add i32 %g0, %gx
  %g8 = shl i32 %g, 3
  %ob1 = add i32 %g8, 4096
  %w1 = call <2 x i32> @llvm.amdgcn.s.buffer.load.v2i32(<4 x i32> %vz, i32 %ob1, i32 0)
  %w1l = bitcast <2 x i32> %w1 to i64
  %tt = zext i32 %tid to i64
  %w1s = lshr i64 %w1l, %tt
  %swb = and i64 %w1s, 1
  %sw = icmp ne i64 %swb, 0
  ; current layer
  %q6 = mul i32 %q, 6
  %zst = call float @lf(i32 %q6)
  %q61 = add i32 %q6, 1
  %zmv = call float @lf(i32 %q61)
  %q62 = add i32 %q6, 2
  %z42 = call float @lf(i32 %q62)
  %q63 = add i32 %q6, 3
  %z43 = call float @lf(i32 %q63)
  %q64 = add i32 %q6, 4
  %z44 = call float @lf(i32 %q64)
  %q65 = add i32 %q6, 5
  %z45 = call float @lf(i32 %q65)
  %z4a = call float @llvm.minnum.f32(float %z42, float %z43)
  %z4b = call float @llvm.minnum.f32(float %z44, float %z45)
  %z4 = call float @llvm.minnum.f32(float %z4a, float %z4b)
  %qc = add i32 %q, 96
  %cf = call float @lf(i32 %qc)
  %coh = fcmp ogt float %cf, 0.5
  %qt_ = add i32 %q, 112
  %tf = call float @lf(i32 %qt_)
  %trok = fcmp ogt float %tf, 0.5
  %zm = select i1 %coh, float %zmv, float %z4
  %zcr = select i1 %sw, float %zst, float %zm
  %zcur = call float @lz(float %zcr)
  %q8 = shl i32 %q, 3
  %q48 = mul i32 %q8, 6
  %rb0 = add i32 %q48, 128
  ; any-winner fold over the 6 field candidates
  br label %al
al:
  %ai = phi i32 [ 0, %go ], [ %ain, %al ]
  %az = phi float [ 0xFFF0000000000000, %go ], [ %azn, %al ]
  %ae = phi float [ 0x7FF0000000000000, %go ], [ %aen, %al ]
  %azr = phi float [ 0.0, %go ], [ %azrn, %al ]
  %ai6 = mul i32 %ai, 6
  %ab = add i32 %rb0, %ai6
  %af = call float @lf(i32 %ab)
  %ab1 = add i32 %ab, 1
  %azc = call float @lf(i32 %ab1)
  %ab2 = add i32 %ab, 2
  %azz = call float @lf(i32 %ab2)
  %ab3 = add i32 %ab, 3
  %aec = call float @lf(i32 %ab3)
  %afi = fptosi float %af to i32
  %ass0 = and i32 %afi, 1
  %ass = icmp ne i32 %ass0, 0
  %azp = fadd float %az, 0x3FD3333340000000
  %azm = fsub float %az, 0x3FD3333340000000
  %t1 = fcmp ogt float %azc, %azp
  %t2 = fcmp oge float %azc, %azm
  %t3 = fcmp olt float %aec, %ae
  %t23 = and i1 %t2, %t3
  %t123 = or i1 %t1, %t23
  %ttk = and i1 %ass, %t123
  %azn = select i1 %ttk, float %azc, float %az
  %aen = select i1 %ttk, float %aec, float %ae
  %azrn = select i1 %ttk, float %azz, float %azr
  %ain = add i32 %ai, 1
  %amore = icmp ult i32 %ain, 6
  br i1 %amore, label %al, label %ew
ew:
  ; eW: the static vector of the any-winner's depth (2^-30 if none), its record
  %azf = fcmp ogt float %azn, 0xFFF0000000000000
  %rw = select i1 %azf, float %azrn, float 0.0
  %rho = call float @llvm.maxnum.f32(float %rw, float 0x3E10000000000000)
  %cx = fadd float %X, 0.5
  %cy = fadd float %Y, 0.5
  %e1 = call <2 x float> @ev(<4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %cx, float %cy, float %rho)
  %wvx = extractelement <2 x float> %e1, i32 0
  %wvy = extractelement <2 x float> %e1, i32 1
  %own = call <4 x float> @ownb(<4 x i32> %vf, i32 %gx, i32 %gy)
  %wrec = call <4 x float> @crec(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %za, <4 x i32> %zb, <4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %X, float %Y, float %wvx, float %wvy, <4 x float> %own, i1 %trok)
  br label %bl
bl:
  ; best fold over c = 0..7 (records) then 8 = eW
  %bi = phi i32 [ 0, %ew ], [ %bin, %bl ]
  %bz = phi float [ 0xFFF0000000000000, %ew ], [ %bzn, %bl ]
  %be = phi float [ 0x7FF0000000000000, %ew ], [ %ben, %bl ]
  %bvx = phi float [ 0.0, %ew ], [ %bvxn, %bl ]
  %bvy = phi float [ 0.0, %ew ], [ %bvyn, %bl ]
  %isw = icmp eq i32 %bi, 8
  %bi6 = mul i32 %bi, 6
  %bb = add i32 %rb0, %bi6
  %bf0 = call float @lf(i32 %bb)
  %bb1 = add i32 %bb, 1
  %bzc0 = call float @lf(i32 %bb1)
  %bb3 = add i32 %bb, 3
  %bec0 = call float @lf(i32 %bb3)
  %bb4 = add i32 %bb, 4
  %bcx0 = call float @lf(i32 %bb4)
  %bb5 = add i32 %bb, 5
  %bcy0 = call float @lf(i32 %bb5)
  %wf = extractelement <4 x float> %wrec, i32 0
  %wzc = extractelement <4 x float> %wrec, i32 1
  %wec = extractelement <4 x float> %wrec, i32 3
  %bf = select i1 %isw, float %wf, float %bf0
  %bzc = select i1 %isw, float %wzc, float %bzc0
  %bec = select i1 %isw, float %wec, float %bec0
  %bcx = select i1 %isw, float %wvx, float %bcx0
  %bcy = select i1 %isw, float %wvy, float %bcy0
  %bfi = fptosi float %bf to i32
  %bel0 = and i32 %bfi, 2
  %bel = icmp ne i32 %bel0, 0
  %bzp = fadd float %bz, 0x3FD3333340000000
  %bzm = fsub float %bz, 0x3FD3333340000000
  %k1 = fcmp ogt float %bzc, %bzp
  %k2 = fcmp oge float %bzc, %bzm
  %k3 = fcmp olt float %bec, %be
  %k23 = and i1 %k2, %k3
  %k123 = or i1 %k1, %k23
  %take = and i1 %bel, %k123
  %bzn = select i1 %take, float %bzc, float %bz
  %ben = select i1 %take, float %bec, float %be
  %bvxn = select i1 %take, float %bcx, float %bvx
  %bvyn = select i1 %take, float %bcy, float %bvy
  %bin = add i32 %bi, 1
  %bmore = icmp ult i32 %bin, 9
  br i1 %bmore, label %bl, label %dec_
dec_:
  %zcp = fadd float %zcur, 0x3FD3333340000000
  %nearer = fcmp ogt float %bzn, %zcp
  %nf = select i1 %nearer, float 1.0, float 0.0
  %q3 = mul i32 %q, 3
  %ro = add i32 %q3, 896
  call void @sf(i32 %ro, float %nf)
  %ro1 = add i32 %ro, 1
  call void @sf(i32 %ro1, float %bvxn)
  %ro2 = add i32 %ro, 2
  call void @sf(i32 %ro2, float %bvyn)
  br label %out
out:
  ret i32 1
}

; ---------------------------------------------------------------- ph4: the lane's px
define internal i32 @ph4(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %qx = lshr i32 %lx, 1
  %qy = lshr i32 %ly, 1
  %qy4 = shl i32 %qy, 2
  %q = add i32 %qy4, %qx
  %q3 = mul i32 %q, 3
  %ro = add i32 %q3, 896
  %nf = call float @lf(i32 %ro)
  %nearer = fcmp ogt float %nf, 0.5
  br i1 %nearer, label %go, label %done
go:
  %tp = call <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 0)
  %tc = call <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 32)
  %to = call <8 x i32> @tsh(ptr addrspace(4) %tbl, i64 64)
  %sm = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 96)
  %vz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  %ro1 = add i32 %ro, 1
  %bvx = call float @lf(i32 %ro1)
  %ro2 = add i32 %ro, 2
  %bvy = call float @lf(i32 %ro2)
  ; warp8z's cut | hud | marker bit of this lane
  %g0 = mul i32 %gy, 240
  %g = add i32 %g0, %gx
  %g8 = shl i32 %g, 3
  %ob2 = add i32 %g8, 266240
  %w2 = call <2 x i32> @llvm.amdgcn.s.buffer.load.v2i32(<4 x i32> %vz, i32 %ob2, i32 0)
  %w2l = bitcast <2 x i32> %w2 to i64
  %tt = zext i32 %tid to i64
  %w2s = lshr i64 %w2l, %tt
  %kpb = and i64 %w2s, 1
  %keep = icmp ne i64 %kpb, 0
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %x = add i32 %gx8, %lx
  %y = add i32 %gy8, %ly
  %xf = uitofp i32 %x to float
  %yf = uitofp i32 %y to float
  %pu = fadd float %xf, 0.5
  %pv = fadd float %yf, 0.5
  %phx = fmul float %bvx, 0.5
  %phy = fmul float %bvy, 0.5
  %pua = fadd float %pu, %phx
  %pva = fadd float %pv, %phy
  %pub = fsub float %pu, %phx
  %pvb = fsub float %pv, %phy
  %wa = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %pua, float %pva, <8 x i32> %tp, <4 x i32> %sm, i1 false, i32 0, i32 0)
  %wb = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %pub, float %pvb, <8 x i32> %tc, <4 x i32> %sm, i1 false, i32 0, i32 0)
  %ws = fadd <4 x float> %wa, %wb
  %colw = fmul <4 x float> %ws, <float 0.5, float 0.5, float 0.5, float 0.5>
  %o = call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 15, i32 %x, i32 %y, <8 x i32> %to, i32 0, i32 0)
  %mk = call float @mean3(<4 x float> %o, <4 x float> %colw)
  %far = fcmp ogt float %mk, 0x3FA47AE140000000
  %nkeep = xor i1 %keep, true
  %ov = and i1 %far, %nkeep
  br i1 %ov, label %st, label %done
st:
  %oa = extractelement <4 x float> %o, i32 3
  %out = insertelement <4 x float> %colw, float %oa, i32 3
  call void @llvm.amdgcn.image.store.2d.v4f32.i32(<4 x float> %out, i32 15, i32 %x, i32 %y, <8 x i32> %to, i32 0, i32 0)
  br label %done
done:
  ret i32 1
}

; ((|a0 - b0| + |a1 - b1|) + |a2 - b2|) * (1/3)
define internal float @mean3(<4 x float> %a, <4 x float> %b) alwaysinline {
  %d = fsub <4 x float> %a, %b
  %d0 = extractelement <4 x float> %d, i32 0
  %d1 = extractelement <4 x float> %d, i32 1
  %d2 = extractelement <4 x float> %d, i32 2
  %a0 = call float @llvm.fabs.f32(float %d0)
  %a1 = call float @llvm.fabs.f32(float %d1)
  %a2 = call float @llvm.fabs.f32(float %d2)
  %s0 = fadd float %a0, %a1
  %s1 = fadd float %s0, %a2
  %m = fmul float %s1, 0x3FD5555560000000
  ret float %m
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  ; first: the group's tile from zg8's list (two scalar loads); a group past the list returns here
  %t = call i32 @ph1(ptr addrspace(4) %tbl, i32 %gx, i32 %gy)
  %run = icmp sge i32 %t, 0
  br i1 %run, label %go, label %out
go:
  %tx = and i32 %t, 65535
  %ty = lshr i32 %t, 16
  %a = call i32 @ph2(ptr addrspace(4) %tbl, i32 %tx, i32 %ty, i32 %tid)
  call void @bar()
  %b = call i32 @ph3(ptr addrspace(4) %tbl, i32 %tx, i32 %ty, i32 %tid)
  call void @bar()
  %c = call i32 @ph4(ptr addrspace(4) %tbl, i32 %tx, i32 %ty, i32 %tid)
  br label %out
out:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
