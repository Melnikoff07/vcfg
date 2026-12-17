; user_sgprs=2
; tgid_y=1
; c236fix phase 5 (2.36 canvas tier only, never the classic path): EXTSEL (HOLES236 extsel.py 'xp', GPU form =
; E:/ngfg/port/scan/c236fix/extsel_gpu.py), a field pass after mf8, before xc8 / tr8. A sub-block's vector v claims its
; layer is visible at the mid pixel x. Where the layer's own colour continues to B(x - v) (gate: B(x - v), B(x - 3v/4)
; within .08 of B(x - v/2), |v| >= 4, on screen), A(x) must equal B(x - v); likewise B(x) = A(x + v). If the gated
; predictions fail (while A(x) = B(x) within .06: the still content is there), the layer is BEHIND at x: bad when
; ev > max(fit, E0) + .03. A bad sub-block takes the best candidate (0, 4 V2, the F8 sub-blocks at (dy, dx) in
; {-4,-2,0,2,4}^2 \ 0, wrapping) that differs from v (> max(2, .15 |v|)), fits the mid taps (fit <= .09) and passes
; its own test (ext <= ev - .03), by fit + ext, the first best kept; asf.pack writes it as the block's 8x8 split vector.
; Layout as tr8: one 64-lane group per 16-px F block (dispatch 120 x 68), lane = point (2 px lattice) of the block's
; 4 sub-blocks, one bilinear fetch per tap at the 2x2 average (index p + shift, unnormalised + 0.5): 8 fetches per lane
; (A(x), B(x), A(x + v/2), B(x - v/2), A(x + 3v/4), B(x - 3v/4), A(x + v), B(x - v)); groups with a bad sub-block run
; the 26 candidates (6 fetches per lane each). Per-sub-block means: lanes q < 4 sum their 16 lanes from LDS in point
; order k = 4 j + i (sequential), times 1/16. Output: the packed block (or 0xFFFFFFFF, 0xFFFFFFFF = unchanged) into FT
; (+0x180, free after mf8: me1 writes it, mf8 reads it, nothing else in the tier), so no group reads a vector another
; group changed; xc8 copies the changed blocks into F cur.
; table (the slot's 2.36 table): +0x00 T#prev, +0x20 T#cur, +0x60 S#, +0xF0 V#V2 (60x34 int16 x2, L2 px),
;        +0x100 V#F cur (120x68 float2, read), +0x180 V#FT (120x68 float2, written: the staging of the result).
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32>, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.rint.f32(float)

; [k] e0 / ep / fit of lane k (64 each), [192 + q] bad, [196 + q] ev, [200] any bad, [204 + 2q] best v, [212 + q] best score
@lds = internal addrspace(3) global [216 x float] undef, align 16

define internal void @bar() alwaysinline {
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define internal float @sat(float %x) alwaysinline {
  %a = call float @llvm.maxnum.f32(float %x, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float 1.0)
  ret float %b
}

; mean |RGB| difference of two samples
define internal float @mad3(<4 x float> %a, <4 x float> %b) alwaysinline {
  %d = fsub <4 x float> %a, %b
  %d0 = extractelement <4 x float> %d, i32 0
  %d1 = extractelement <4 x float> %d, i32 1
  %d2 = extractelement <4 x float> %d, i32 2
  %a0 = call float @llvm.fabs.f32(float %d0)
  %a1 = call float @llvm.fabs.f32(float %d1)
  %a2 = call float @llvm.fabs.f32(float %d2)
  %s0 = fadd float %a0, %a1
  %s1 = fadd float %s0, %a2
  %m = fmul float %s1, 0x3FD5555560000000 ; 1/3
  ret float %m
}

define internal <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v) alwaysinline {
  %r = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %u, float %v, <8 x i32> %t, <4 x i32> %sm, i1 false, i32 0, i32 0)
  ret <4 x float> %r
}

; the vector of 8x8 sub-block (sbx, sby) of the 240x136 grid: quadrant q = (sbx & 1) + 2 (sby & 1) of F block
; (sbx >> 1, sby >> 1); a split block (mask bits in x & 15) gives its second layer (cx2, cy2) on the quadrants of its
; mask, else the first layer (low mantissa bits cleared, |v| <= 1/16 -> 0); an unsplit block its vector (vm.unpack_f_8x8)
define internal <2 x float> @subv(<4 x i32> %vf, i32 %sbx, i32 %sby) alwaysinline {
  %bx = lshr i32 %sbx, 1
  %by = lshr i32 %sby, 1
  %r = mul i32 %by, 120
  %i = add i32 %r, %bx
  %o = shl i32 %i, 3
  %raw = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vf, i32 %o, i32 0, i32 0)
  %fx = extractelement <2 x float> %raw, i32 0
  %fy = extractelement <2 x float> %raw, i32 1
  %bxi = bitcast float %fx to i32
  %byi = bitcast float %fy to i32
  %m = and i32 %bxi, 15
  %qx = and i32 %sbx, 1
  %qy0 = and i32 %sby, 1
  %qy = shl i32 %qy0, 1
  %q = or i32 %qx, %qy
  %mq = lshr i32 %m, %q
  %u2b = and i32 %mq, 1
  %use2 = icmp ne i32 %u2b, 0
  %cxs = shl i32 %bxi, 20
  %cxa = ashr i32 %cxs, 24
  %cx2i = shl i32 %cxa, 1
  %cys = shl i32 %byi, 24
  %cya = ashr i32 %cys, 24
  %cy2i = shl i32 %cya, 1
  %cx2 = sitofp i32 %cx2i to float
  %cy2 = sitofp i32 %cy2i to float
  %v1xi = and i32 %bxi, -4096
  %v1yi = and i32 %byi, -256
  %v1x0 = bitcast i32 %v1xi to float
  %v1y0 = bitcast i32 %v1yi to float
  %ax = call float @llvm.fabs.f32(float %v1x0)
  %ay = call float @llvm.fabs.f32(float %v1y0)
  %zx = fcmp ole float %ax, 0x3FB0000000000000 ; 0.0625
  %zy = fcmp ole float %ay, 0x3FB0000000000000
  %v1x1 = select i1 %zx, float 0.0, float %v1x0
  %v1y1 = select i1 %zy, float 0.0, float %v1y0
  %spl = icmp ne i32 %m, 0
  %v1x = select i1 %spl, float %v1x1, float %fx
  %v1y = select i1 %spl, float %v1y1, float %fy
  %ox = select i1 %use2, float %cx2, float %v1x
  %oy = select i1 %use2, float %cy2, float %v1y
  %r0 = insertelement <2 x float> undef, float %ox, i32 0
  %r1 = insertelement <2 x float> %r0, float %oy, i32 1
  ret <2 x float> %r1
}


; sample at index-space (x, y): the unnormalised coordinate is (x + .5, y + .5)
define internal <4 x float> @smpi(<8 x i32> %t, <4 x i32> %sm, float %x, float %y) alwaysinline {
  %u = fadd float %x, 0.5
  %v = fadd float %y, 0.5
  %r = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v)
  ret <4 x float> %r
}

; candidate c (0..25) of sub-block (sbx, sby): 0 = zero, 1 = 4 V2 of its L2 block, 2.. = the F8 sub-block at (dy, dx)
; over {-4,-2,0,2,4}^2 \ 0 in row order (dy outer), wrapping like np.roll: F8[(sby - dy) mod 136, (sbx - dx) mod 240]
define internal <2 x float> @cand(<4 x i32> %vf, <4 x i32> %v2, i32 %sbx, i32 %sby, i32 %c) alwaysinline {
entry:
  %is0 = icmp eq i32 %c, 0
  br i1 %is0, label %zero, label %n1
zero:
  br label %done
n1:
  %is1 = icmp eq i32 %c, 1
  br i1 %is1, label %v2l, label %nb
v2l:
  %bx = lshr i32 %sbx, 2
  %by = lshr i32 %sby, 2
  %r = mul i32 %by, 60
  %i = add i32 %r, %bx
  %o = shl i32 %i, 2
  %w = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %v2, i32 %o, i32 0, i32 0)
  %wxs = shl i32 %w, 16
  %wx = ashr i32 %wxs, 16
  %wy = ashr i32 %w, 16
  %fx = sitofp i32 %wx to float
  %fy = sitofp i32 %wy to float
  %vx2 = fmul float %fx, 4.0
  %vy2 = fmul float %fy, 4.0
  %t0 = insertelement <2 x float> undef, float %vx2, i32 0
  %t1 = insertelement <2 x float> %t0, float %vy2, i32 1
  br label %done
nb:
  %k0 = sub i32 %c, 2              ; 0..23 over the 24 offsets (the centre skipped)
  %kc = icmp uge i32 %k0, 12
  %k1 = zext i1 %kc to i32
  %k = add i32 %k0, %k1           ; 0..24 over the 5x5 grid
  %gy = udiv i32 %k, 5
  %gr = mul i32 %gy, 5
  %gx = sub i32 %k, %gr
  %dy2 = shl i32 %gy, 1
  %dx2 = shl i32 %gx, 1
  %dy = sub i32 %dy2, 4
  %dx = sub i32 %dx2, 4
  %ny0 = sub i32 %sby, %dy
  %nx0 = sub i32 %sbx, %dx
  %ny1 = add i32 %ny0, 136
  %nx1 = add i32 %nx0, 240
  %ny = urem i32 %ny1, 136
  %nx = urem i32 %nx1, 240
  %nv = call <2 x float> @subv(<4 x i32> %vf, i32 %nx, i32 %ny)
  br label %done
done:
  %res = phi <2 x float> [ zeroinitializer, %zero ], [ %t1, %v2l ], [ %nv, %nb ]
  ret <2 x float> %res
}

; per point: {ep (gated extent violation, after persistence), fit} of vector (vx, vy) at index point (px, py)
define internal <2 x float> @evfit(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, float %px, float %py, float %vx, float %vy,
                                   <4 x float> %a0, <4 x float> %b0, i1 %keep) alwaysinline {
  %hx = fmul float %vx, 0.5
  %hy = fmul float %vy, 0.5
  %qx = fmul float %vx, 0.75
  %qy = fmul float %vy, 0.75
  %pxp = fadd float %px, %hx
  %pyp = fadd float %py, %hy
  %pxm = fsub float %px, %hx
  %pym = fsub float %py, %hy
  %a = call <4 x float> @smpi(<8 x i32> %tp, <4 x i32> %sm, float %pxp, float %pyp)
  %b = call <4 x float> @smpi(<8 x i32> %tc, <4 x i32> %sm, float %pxm, float %pym)
  %qxp = fadd float %px, %qx
  %qyp = fadd float %py, %qy
  %qxm = fsub float %px, %qx
  %qym = fsub float %py, %qy
  %a3 = call <4 x float> @smpi(<8 x i32> %tp, <4 x i32> %sm, float %qxp, float %qyp)
  %b3 = call <4 x float> @smpi(<8 x i32> %tc, <4 x i32> %sm, float %qxm, float %qym)
  %fxp = fadd float %px, %vx
  %fyp = fadd float %py, %vy
  %fxm = fsub float %px, %vx
  %fym = fsub float %py, %vy
  %aP = call <4 x float> @smpi(<8 x i32> %tp, <4 x i32> %sm, float %fxp, float %fyp)
  %bP = call <4 x float> @smpi(<8 x i32> %tc, <4 x i32> %sm, float %fxm, float %fym)
  %vv0 = fmul float %vx, %vx
  %vv1 = fmul float %vy, %vy
  %vv = fadd float %vv0, %vv1
  %big = fcmp oge float %vv, 16.0
  ; on screen: the predicted points x -/+ v inside [1, 1918] x [1, 1078] (index space)
  %ia0 = fcmp oge float %fxm, 1.0
  %ia1 = fcmp ole float %fxm, 1918.0
  %ia2 = fcmp oge float %fym, 1.0
  %ia3 = fcmp ole float %fym, 1078.0
  %ib0 = fcmp oge float %fxp, 1.0
  %ib1 = fcmp ole float %fxp, 1918.0
  %ib2 = fcmp oge float %fyp, 1.0
  %ib3 = fcmp ole float %fyp, 1078.0
  %ia01 = and i1 %ia0, %ia1
  %ia23 = and i1 %ia2, %ia3
  %inA = and i1 %ia01, %ia23
  %ib01 = and i1 %ib0, %ib1
  %ib23 = and i1 %ib2, %ib3
  %inB = and i1 %ib01, %ib23
  %gA0 = call float @mad3(<4 x float> %bP, <4 x float> %b)
  %gA1 = call float @mad3(<4 x float> %b3, <4 x float> %b)
  %gB0 = call float @mad3(<4 x float> %aP, <4 x float> %a)
  %gB1 = call float @mad3(<4 x float> %a3, <4 x float> %a)
  %cA0 = fcmp ole float %gA0, 0x3FB47AE140000000 ; 0.08
  %cA1 = fcmp ole float %gA1, 0x3FB47AE140000000
  %cB0 = fcmp ole float %gB0, 0x3FB47AE140000000
  %cB1 = fcmp ole float %gB1, 0x3FB47AE140000000
  %pA0 = and i1 %cA0, %cA1
  %pA1 = and i1 %pA0, %big
  %pA = and i1 %pA1, %inA
  %pB0 = and i1 %cB0, %cB1
  %pB1 = and i1 %pB0, %big
  %pB = and i1 %pB1, %inB
  %dA0 = call float @mad3(<4 x float> %a0, <4 x float> %bP)
  %dB0 = call float @mad3(<4 x float> %b0, <4 x float> %aP)
  %dA = select i1 %keep, float %dA0, float 0.0
  %dB = select i1 %keep, float %dB0, float 0.0
  %mn = call float @llvm.minnum.f32(float %dA, float %dB)
  %both = and i1 %pA, %pB
  %npB = xor i1 %pB, true
  %npA = xor i1 %pA, true
  %onlyA = and i1 %pA, %npB
  %onlyB = and i1 %pB, %npA
  %e1 = select i1 %onlyB, float %dB, float 0.0
  %e2 = select i1 %onlyA, float %dA, float %e1
  %ep = select i1 %both, float %mn, float %e2
  %fit = call float @mad3(<4 x float> %a, <4 x float> %b)
  %r0 = insertelement <2 x float> undef, float %ep, i32 0
  %r1 = insertelement <2 x float> %r0, float %fit, i32 1
  ret <2 x float> %r1
}

; the sequential mean of the 16 lanes of sub-block q of array base (k = 4 j + i order), times 1/16
define internal float @mean16(i32 %base, i32 %q) alwaysinline {
entry:
  %lb = shl i32 %q, 4
  %b0 = add i32 %base, 0
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %s = phi float [ 0.0, %entry ], [ %sn, %l ]
  ; lane of point k of sub-block q: lane = 8 (4 (q >> 1) + j) + 4 (q & 1) + i
  %j = lshr i32 %k, 2
  %i = and i32 %k, 3
  %qy = lshr i32 %q, 1
  %qx = and i32 %q, 1
  %ly0 = shl i32 %qy, 2
  %ly = add i32 %ly0, %j
  %lx0 = shl i32 %qx, 2
  %lx = add i32 %lx0, %i
  %ln0 = shl i32 %ly, 3
  %ln = add i32 %ln0, %lx
  %o = add i32 %b0, %ln
  %p = getelementptr [216 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  %v = load float, ptr addrspace(3) %p, align 4
  %sn = fadd float %s, %v
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 16
  br i1 %kc, label %l, label %d, !llvm.loop !1
d:
  %r = fmul float %sn, 0.0625
  ret float %r
}

define internal void @st(i32 %o, float %v) alwaysinline {
  %p = getelementptr [216 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld(i32 %o) alwaysinline {
  %p = getelementptr [216 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}

; differ: |c - v|^2 > max(4, .0225 |v|^2)
define internal i1 @differ(float %cx, float %cy, float %vx, float %vy) alwaysinline {
  %dx = fsub float %cx, %vx
  %dy = fsub float %cy, %vy
  %d0 = fmul float %dx, %dx
  %d1 = fmul float %dy, %dy
  %d = fadd float %d0, %d1
  %n0 = fmul float %vx, %vx
  %n1 = fmul float %vy, %vy
  %n = fadd float %n0, %n1
  %t = fmul float %n, 0x3F970A3D80000000 ; 0.0225
  %tl = call float @llvm.maxnum.f32(float %t, float 4.0)
  %r = fcmp ogt float %d, %tl
  ret i1 %r
}

; ---- the phases of a group (lane = 8 ly + lx: sub-block (2 gx + (lx >> 2), 2 gy + (ly >> 2)), point (lx & 3, ly & 3));
; @main runs them with barriers in between (the host bit-check runs the same functions in the same order)
define internal <2 x float> @pt(i32 %gx, i32 %gy, i32 %tid) alwaysinline {
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %bx3 = shl i32 %gx, 4
  %by3 = shl i32 %gy, 4
  %lx2 = shl i32 %lx, 1
  %ly2 = shl i32 %ly, 1
  %pxi = add i32 %bx3, %lx2            ; 8 sbx + 2 i = 16 gx + 2 lx
  %pyi = add i32 %by3, %ly2
  %pxf = sitofp i32 %pxi to float
  %pyf = sitofp i32 %pyi to float
  %px = fadd float %pxf, 0.5           ; index-space lattice point (extsel.py's px)
  %py = fadd float %pyf, 0.5
  %r0 = insertelement <2 x float> undef, float %px, i32 0
  %r1 = insertelement <2 x float> %r0, float %py, i32 1
  ret <2 x float> %r1
}

define internal i32 @sbx_of(i32 %gx, i32 %tid) alwaysinline {
  %lx = and i32 %tid, 7
  %qx = lshr i32 %lx, 2
  %b = shl i32 %gx, 1
  %r = or i32 %b, %qx
  ret i32 %r
}
define internal i32 @sby_of(i32 %gy, i32 %tid) alwaysinline {
  %ly = lshr i32 %tid, 3
  %qy = lshr i32 %ly, 2
  %b = shl i32 %gy, 1
  %r = or i32 %b, %qy
  ret i32 %r
}

; phase 1 (every lane): a0, b0 of its point; {e0, ep, fit} of the field vector into LDS
define internal void @ph1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vf, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
  %p = call <2 x float> @pt(i32 %gx, i32 %gy, i32 %tid)
  %px = extractelement <2 x float> %p, i32 0
  %py = extractelement <2 x float> %p, i32 1
  %sbx = call i32 @sbx_of(i32 %gx, i32 %tid)
  %sby = call i32 @sby_of(i32 %gy, i32 %tid)
  %v = call <2 x float> @subv(<4 x i32> %vf, i32 %sbx, i32 %sby)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %a0 = call <4 x float> @smpi(<8 x i32> %tp, <4 x i32> %sm, float %px, float %py)
  %b0 = call <4 x float> @smpi(<8 x i32> %tc, <4 x i32> %sm, float %px, float %py)
  %e0p = call float @mad3(<4 x float> %a0, <4 x float> %b0)
  %keep = fcmp ole float %e0p, 0x3FAEB851E0000000 ; 0.06
  %r = call <2 x float> @evfit(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, float %px, float %py, float %vx, float %vy, <4 x float> %a0, <4 x float> %b0, i1 %keep)
  %ep = extractelement <2 x float> %r, i32 0
  %fp = extractelement <2 x float> %r, i32 1
  call void @st(i32 %tid, float %e0p)
  %t64 = add i32 %tid, 64
  call void @st(i32 %t64, float %ep)
  %t128 = add i32 %tid, 128
  call void @st(i32 %t128, float %fp)
  ret void
}

; phase 2 (lanes q < 4): the verdict of sub-block q: bad, ev, best score = inf
define internal void @ph2(i32 %q) alwaysinline {
  %E0 = call float @mean16(i32 0, i32 %q)
  %ev = call float @mean16(i32 64, i32 %q)
  %f0 = call float @mean16(i32 128, i32 %q)
  %mx = call float @llvm.maxnum.f32(float %f0, float %E0)
  %lim = fadd float %mx, 0x3F9EB851E0000000 ; 0.03
  %bad = fcmp ogt float %ev, %lim
  %badf = select i1 %bad, float 1.0, float 0.0
  %o192 = add i32 %q, 192
  call void @st(i32 %o192, float %badf)
  %o196 = add i32 %q, 196
  call void @st(i32 %o196, float %ev)
  %inf = bitcast i32 2139095040 to float
  %o212 = add i32 %q, 212
  call void @st(i32 %o212, float %inf)
  ret void
}

; any sub-block of the group bad (every lane reads the same LDS words: uniform)
define internal i1 @anybad() alwaysinline {
  %b0 = call float @ld(i32 192)
  %b1 = call float @ld(i32 193)
  %b2 = call float @ld(i32 194)
  %b3 = call float @ld(i32 195)
  %s01 = fadd float %b0, %b1
  %s23 = fadd float %b2, %b3
  %s = fadd float %s01, %s23
  %r = fcmp ogt float %s, 0.0
  ret i1 %r
}

; phase 3 (every lane, candidate c): {ep, fit} of the candidate of its sub-block into LDS
define internal void @ph3(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %v2, i32 %gx, i32 %gy, i32 %tid, i32 %c) alwaysinline {
  %p = call <2 x float> @pt(i32 %gx, i32 %gy, i32 %tid)
  %px = extractelement <2 x float> %p, i32 0
  %py = extractelement <2 x float> %p, i32 1
  %sbx = call i32 @sbx_of(i32 %gx, i32 %tid)
  %sby = call i32 @sby_of(i32 %gy, i32 %tid)
  %a0 = call <4 x float> @smpi(<8 x i32> %tp, <4 x i32> %sm, float %px, float %py)
  %b0 = call <4 x float> @smpi(<8 x i32> %tc, <4 x i32> %sm, float %px, float %py)
  %e0p = call float @mad3(<4 x float> %a0, <4 x float> %b0)
  %keep = fcmp ole float %e0p, 0x3FAEB851E0000000 ; 0.06
  %cv = call <2 x float> @cand(<4 x i32> %vf, <4 x i32> %v2, i32 %sbx, i32 %sby, i32 %c)
  %cvx = extractelement <2 x float> %cv, i32 0
  %cvy = extractelement <2 x float> %cv, i32 1
  %r = call <2 x float> @evfit(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, float %px, float %py, float %cvx, float %cvy, <4 x float> %a0, <4 x float> %b0, i1 %keep)
  %ep = extractelement <2 x float> %r, i32 0
  %fp = extractelement <2 x float> %r, i32 1
  %t64 = add i32 %tid, 64
  call void @st(i32 %t64, float %ep)
  %t128 = add i32 %tid, 128
  call void @st(i32 %t128, float %fp)
  ret void
}

; phase 4 (lanes q < 4, candidate c): take c for sub-block q when bad, different, fitting, passing, and better
define internal void @ph4(<4 x i32> %vf, <4 x i32> %v2, i32 %gx, i32 %gy, i32 %q, i32 %c) alwaysinline {
entry:
  %qbx = and i32 %q, 1
  %qby = lshr i32 %q, 1
  %bx2 = shl i32 %gx, 1
  %by2 = shl i32 %gy, 1
  %qsbx = or i32 %bx2, %qbx
  %qsby = or i32 %by2, %qby
  %qv = call <2 x float> @subv(<4 x i32> %vf, i32 %qsbx, i32 %qsby)
  %qvx = extractelement <2 x float> %qv, i32 0
  %qvy = extractelement <2 x float> %qv, i32 1
  %qc = call <2 x float> @cand(<4 x i32> %vf, <4 x i32> %v2, i32 %qsbx, i32 %qsby, i32 %c)
  %qcx = extractelement <2 x float> %qc, i32 0
  %qcy = extractelement <2 x float> %qc, i32 1
  %eu = call float @mean16(i32 64, i32 %q)
  %fu = call float @mean16(i32 128, i32 %q)
  %o192 = add i32 %q, 192
  %qbad = call float @ld(i32 %o192)
  %o196 = add i32 %q, 196
  %qev = call float @ld(i32 %o196)
  %o212 = add i32 %q, 212
  %bst = call float @ld(i32 %o212)
  %isbad = fcmp ogt float %qbad, 0.5
  %dif = call i1 @differ(float %qcx, float %qcy, float %qvx, float %qvy)
  %okf = fcmp ole float %fu, 0x3FB70A3D80000000 ; 0.09
  %evm = fsub float %qev, 0x3F9EB851E0000000 ; ev - 0.03
  %oke = fcmp ole float %eu, %evm
  %sc = fadd float %fu, %eu
  %lt = fcmp olt float %sc, %bst
  %w0 = and i1 %isbad, %dif
  %w1 = and i1 %w0, %okf
  %w2 = and i1 %w1, %oke
  %w = and i1 %w2, %lt
  br i1 %w, label %take, label %done
take:
  call void @st(i32 %o212, float %sc)
  %ox = shl i32 %q, 1
  %o204 = add i32 %ox, 204
  call void @st(i32 %o204, float %qcx)
  %o205 = add i32 %o204, 1
  call void @st(i32 %o205, float %qcy)
  br label %done
done:
  ret void
}

; phase 5 (lane 0): asf.pack of the 4 quadrants (qbit order) -> {x word, y word}; {-1, -1} = unchanged
define internal <2 x i32> @ph5(<4 x i32> %vf, i32 %gx, i32 %gy) alwaysinline {
  %blkr = mul i32 %gy, 120
  %blk = add i32 %blkr, %gx
  %ob = shl i32 %blk, 3
  %s0 = call float @ld(i32 212)
  %s1 = call float @ld(i32 213)
  %s2 = call float @ld(i32 214)
  %s3 = call float @ld(i32 215)
  %inf2 = bitcast i32 2139095040 to float
  %o0 = fcmp olt float %s0, %inf2
  %o1 = fcmp olt float %s1, %inf2
  %o2 = fcmp olt float %s2, %inf2
  %o3 = fcmp olt float %s3, %inf2
  %h01 = or i1 %o0, %o1
  %h23 = or i1 %o2, %o3
  %has = or i1 %h01, %h23
  %bxv0 = call float @ld(i32 204)
  %byv0 = call float @ld(i32 205)
  %bxv1 = call float @ld(i32 206)
  %byv1 = call float @ld(i32 207)
  %bxv2 = call float @ld(i32 208)
  %byv2 = call float @ld(i32 209)
  %bxv3 = call float @ld(i32 210)
  %byv3 = call float @ld(i32 211)
  %sx2 = select i1 %o2, float %bxv2, float %bxv3
  %sy2 = select i1 %o2, float %byv2, float %byv3
  %sx1 = select i1 %o1, float %bxv1, float %sx2
  %sy1 = select i1 %o1, float %byv1, float %sy2
  %vsx = select i1 %o0, float %bxv0, float %sx1
  %vsy = select i1 %o0, float %byv0, float %sy1
  %hx = fmul float %vsx, 0.5
  %hy = fmul float %vsy, 0.5
  %rx = call float @llvm.rint.f32(float %hx)
  %ry = call float @llvm.rint.f32(float %hy)
  %rxc0 = call float @llvm.maxnum.f32(float %rx, float -128.0)
  %rxc = call float @llvm.minnum.f32(float %rxc0, float 127.0)
  %ryc0 = call float @llvm.maxnum.f32(float %ry, float -128.0)
  %ryc = call float @llvm.minnum.f32(float %ryc0, float 127.0)
  %vs2x = fptosi float %rxc to i32
  %vs2y = fptosi float %ryc to i32
  %rsx = shl i32 %vs2x, 1
  %rsy = shl i32 %vs2y, 1
  %vrx = sitofp i32 %rsx to float
  %vry = sitofp i32 %rsy to float
  %c0 = call i1 @close(float %bxv0, float %byv0, float %vrx, float %vry)
  %c1 = call i1 @close(float %bxv1, float %byv1, float %vrx, float %vry)
  %c2 = call i1 @close(float %bxv2, float %byv2, float %vrx, float %vry)
  %c3 = call i1 @close(float %bxv3, float %byv3, float %vrx, float %vry)
  %k0 = and i1 %o0, %c0
  %k1 = and i1 %o1, %c1
  %k2 = and i1 %o2, %c2
  %k3 = and i1 %o3, %c3
  %m0 = zext i1 %k0 to i32
  %m1a = zext i1 %k1 to i32
  %m1 = shl i32 %m1a, 1
  %m2a = zext i1 %k2 to i32
  %m2 = shl i32 %m2a, 2
  %m3a = zext i1 %k3 to i32
  %m3 = shl i32 %m3a, 3
  %m01 = or i32 %m0, %m1
  %m23 = or i32 %m2, %m3
  %mnew = or i32 %m01, %m23
  %raw = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vf, i32 %ob, i32 0, i32 0)
  %rfx = extractelement <2 x float> %raw, i32 0
  %rfy = extractelement <2 x float> %raw, i32 1
  %bxi = bitcast float %rfx to i32
  %byi = bitcast float %rfy to i32
  %xhi = and i32 %bxi, -4096              ; the primary: the cleared float of a split block or the raw vector, masked alike
  %yhi = and i32 %byi, -256
  %lx8 = and i32 %vs2x, 255
  %lxs = shl i32 %lx8, 4
  %xw0 = or i32 %xhi, %lxs
  %xw = or i32 %xw0, %mnew
  %ly8 = and i32 %vs2y, 255
  %yw = or i32 %yhi, %ly8
  %mnz = icmp ne i32 %mnew, 0
  %use = and i1 %has, %mnz
  %outx = select i1 %use, i32 %xw, i32 -1
  %outy = select i1 %use, i32 %yw, i32 -1
  %o0v = insertelement <2 x i32> undef, i32 %outx, i32 0
  %o1v = insertelement <2 x i32> %o0v, i32 %outy, i32 1
  ret <2 x i32> %o1v
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %tp = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %ptc = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %tc = load <8 x i32>, ptr addrspace(4) %ptc, align 32, !invariant.load !0
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pv2 = getelementptr i8, ptr addrspace(4) %tbl, i64 240
  %v2 = load <4 x i32>, ptr addrspace(4) %pv2, align 16, !invariant.load !0
  %pf = getelementptr i8, ptr addrspace(4) %tbl, i64 256
  %vf = load <4 x i32>, ptr addrspace(4) %pf, align 16, !invariant.load !0
  %pft = getelementptr i8, ptr addrspace(4) %tbl, i64 384
  %vft = load <4 x i32>, ptr addrspace(4) %pft, align 16, !invariant.load !0
  call void @ph1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vf, i32 %gx, i32 %gy, i32 %tid)
  call void @bar()
  %isq = icmp ult i32 %tid, 4
  br i1 %isq, label %judge, label %j1
judge:
  call void @ph2(i32 %tid)
  br label %j1
j1:
  call void @bar()
  %anyb = call i1 @anybad()
  br i1 %anyb, label %cl, label %pk
cl:
  %c = phi i32 [ 0, %j1 ], [ %c1, %cj ]
  call void @ph3(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %v2, i32 %gx, i32 %gy, i32 %tid, i32 %c)
  call void @bar()
  br i1 %isq, label %cq, label %cj
cq:
  call void @ph4(<4 x i32> %vf, <4 x i32> %v2, i32 %gx, i32 %gy, i32 %tid, i32 %c)
  br label %cj
cj:
  call void @bar()
  %c1 = add i32 %c, 1
  %cc = icmp ult i32 %c1, 26
  br i1 %cc, label %cl, label %pk, !llvm.loop !1
pk:
  %is0 = icmp eq i32 %tid, 0
  br i1 %is0, label %pack, label %exit
pack:
  %w = call <2 x i32> @ph5(<4 x i32> %vf, i32 %gx, i32 %gy)
  %blkr = mul i32 %gy, 120
  %blk = add i32 %blkr, %gx
  %ob = shl i32 %blk, 3
  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> %w, <4 x i32> %vft, i32 %ob, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

; |q - vr|^2 <= max(4, .0225 |vr|^2)
define internal i1 @close(float %qx, float %qy, float %rx, float %ry) alwaysinline {
  %dx = fsub float %qx, %rx
  %dy = fsub float %qy, %ry
  %d0 = fmul float %dx, %dx
  %d1 = fmul float %dy, %dy
  %d = fadd float %d0, %d1
  %n0 = fmul float %rx, %rx
  %n1 = fmul float %ry, %ry
  %n = fadd float %n0, %n1
  %t = fmul float %n, 0x3F970A3D80000000 ; 0.0225
  %tl = call float @llvm.maxnum.f32(float %t, float 4.0)
  %r = fcmp ole float %d, %tl
  ret i1 %r
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
