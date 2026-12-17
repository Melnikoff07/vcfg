; user_sgprs=2
; tgid_y=1
; ORDGPU A3a (cost fix; 2.36 canvas tier only, c236tr "ordA" / "ord"): the pointwise extent violation of F8 (ordsel.py
; trig_e / ext_f8, in ext8's form: 16 lattice points, ext8's @evfit, persistence .06, gate .08) per 8 px cell,
; e8 = max(ev - max(fit, E0) - .03, 0) -> E8, why bit 1 (added to tgc's byte). Only on F blocks with a sub-block vector
; >= 4 px: below that no point passes the gate and e8 = 0 exactly (tgc wrote 0) - a block without one exits at once.
; Layout = ext8's: one 64-lane group per 16 px F block (120 x 68), lane = point of the block's 8x8 lattice.
; table: +0x00 T#prev (A), +0x20 T#cur (B), +0x60 S#, +0x100 V#F cur, +0x2E0 V#A3
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32>, i32, i32, i32 immarg)
declare float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.f32(float, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i8(i32, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.sqrt.f32(float)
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

define internal <4 x float> @smpi(<8 x i32> %t, <4 x i32> %sm, float %x, float %y) alwaysinline {
  %u = fadd float %x, 0.5
  %v = fadd float %y, 0.5
  %r = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v)
  ret <4 x float> %r
}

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
  %p = getelementptr [192 x float], ptr addrspace(3) @lds, i32 0, i32 %o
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
  %p = getelementptr [192 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}


; [0, 64) e0p, [64, 128) ep, [128, 192) fit of the lane's point
@lds = internal addrspace(3) global [192 x float] undef, align 16

define internal i1 @bigv(<2 x float> %v) alwaysinline {
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %a = fmul float %vx, %vx
  %b = fmul float %vy, %vy
  %s = fadd float %a, %b
  %r = fcmp oge float %s, 16.0
  ret i1 %r
}

; does F block (gx, gy) have a sub-block vector >= 4 px (group-uniform)
define internal i1 @anybig(<4 x i32> %vf, i32 %gx, i32 %gy) alwaysinline {
  %x0 = shl i32 %gx, 1
  %y0 = shl i32 %gy, 1
  %x1 = add i32 %x0, 1
  %y1 = add i32 %y0, 1
  %v0 = call <2 x float> @subv(<4 x i32> %vf, i32 %x0, i32 %y0)
  %v1 = call <2 x float> @subv(<4 x i32> %vf, i32 %x1, i32 %y0)
  %v2 = call <2 x float> @subv(<4 x i32> %vf, i32 %x0, i32 %y1)
  %v3 = call <2 x float> @subv(<4 x i32> %vf, i32 %x1, i32 %y1)
  %b0 = call i1 @bigv(<2 x float> %v0)
  %b1 = call i1 @bigv(<2 x float> %v1)
  %b2 = call i1 @bigv(<2 x float> %v2)
  %b3 = call i1 @bigv(<2 x float> %v3)
  %o01 = or i1 %b0, %b1
  %o23 = or i1 %b2, %b3
  %o = or i1 %o01, %o23
  ret i1 %o
}

; phase 1 of lane tid: the extent taps of F8 at the lane's point (zeros below 4 px) -> LDS (ext8's @ph1)
define internal void @phe(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vf, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %p = call <2 x float> @pt(i32 %gx, i32 %gy, i32 %tid)
  %px = extractelement <2 x float> %p, i32 0
  %py = extractelement <2 x float> %p, i32 1
  %sbx = call i32 @sbx_of(i32 %gx, i32 %tid)
  %sby = call i32 @sby_of(i32 %gy, i32 %tid)
  %v = call <2 x float> @subv(<4 x i32> %vf, i32 %sbx, i32 %sby)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %bigv = call i1 @bigv(<2 x float> %v)
  br i1 %bigv, label %taps, label %wr
taps:
  %a0 = call <4 x float> @smpi(<8 x i32> %tp, <4 x i32> %sm, float %px, float %py)
  %b0 = call <4 x float> @smpi(<8 x i32> %tc, <4 x i32> %sm, float %px, float %py)
  %e0p0 = call float @mad3(<4 x float> %a0, <4 x float> %b0)
  %keep = fcmp ole float %e0p0, 0x3FAEB851E0000000 ; 0.06
  %r = call <2 x float> @evfit(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, float %px, float %py, float %vx, float %vy, <4 x float> %a0, <4 x float> %b0, i1 %keep)
  %ep0 = extractelement <2 x float> %r, i32 0
  %fp0 = extractelement <2 x float> %r, i32 1
  br label %wr
wr:
  %e0p = phi float [ 0.0, %entry ], [ %e0p0, %taps ]
  %ep = phi float [ 0.0, %entry ], [ %ep0, %taps ]
  %fp = phi float [ 0.0, %entry ], [ %fp0, %taps ]
  call void @st(i32 %tid, float %e0p)
  %t64 = add i32 %tid, 64
  call void @st(i32 %t64, float %ep)
  %t128 = add i32 %tid, 128
  call void @st(i32 %t128, float %fp)
  ret void
}

; phase 2 of lane tid (the first lane of a sub-block of a cell >= 4 px): E8, why bit 1
define internal void @phw(<4 x i32> %vf, <4 x i32> %va3, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %i = and i32 %lx, 3
  %j = and i32 %ly, 3
  %k0 = or i32 %i, %j
  %first = icmp eq i32 %k0, 0
  %cx = call i32 @sbx_of(i32 %gx, i32 %tid)
  %cy = call i32 @sby_of(i32 %gy, i32 %tid)
  %cell = icmp ult i32 %cy, 135
  %fc = and i1 %first, %cell
  br i1 %fc, label %c, label %exit
c:
  %v = call <2 x float> @subv(<4 x i32> %vf, i32 %cx, i32 %cy)
  %big = call i1 @bigv(<2 x float> %v)
  br i1 %big, label %e, label %exit
e:
  %qx = lshr i32 %lx, 2
  %qy = lshr i32 %ly, 2
  %qy2 = shl i32 %qy, 1
  %q = or i32 %qy2, %qx
  %E0 = call float @mean16(i32 0, i32 %q)
  %ev = call float @mean16(i32 64, i32 %q)
  %f0 = call float @mean16(i32 128, i32 %q)
  %mx = call float @llvm.maxnum.f32(float %f0, float %E0)
  %e0 = fsub float %ev, %mx
  %e1 = fsub float %e0, 0x3F9EB851E0000000 ; .03
  %e8 = call float @llvm.maxnum.f32(float %e1, float 0.0)
  %cr = mul i32 %cy, 240
  %c_ = add i32 %cr, %cx
  %c4 = shl i32 %c_, 2
  %oe8 = add i32 %c4, 163840                         ; 0x28000 E8
  call void @llvm.amdgcn.raw.buffer.store.f32(float %e8, <4 x i32> %va3, i32 %oe8, i32 0, i32 0)
  %bad = fcmp ogt float %e8, 0.0
  br i1 %bad, label %wb, label %exit
wb:
  %w = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %va3, i32 %c_, i32 0, i32 0)
  %w1 = or i32 %w, 1
  call void @llvm.amdgcn.raw.buffer.store.i8(i32 %w1, <4 x i32> %va3, i32 %c_, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %pvf = getelementptr i8, ptr addrspace(4) %tbl, i64 256
  %vf = load <4 x i32>, ptr addrspace(4) %pvf, align 16, !invariant.load !0
  %any = call i1 @anybig(<4 x i32> %vf, i32 %gx, i32 %gy)
  br i1 %any, label %go, label %exit
go:
  %tp = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %ptc = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %tc = load <8 x i32>, ptr addrspace(4) %ptc, align 32, !invariant.load !0
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pa3 = getelementptr i8, ptr addrspace(4) %tbl, i64 736
  %va3 = load <4 x i32>, ptr addrspace(4) %pa3, align 16, !invariant.load !0
  call void @phe(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vf, i32 %gx, i32 %gy, i32 %tid)
  call void @bar()
  call void @phw(<4 x i32> %vf, <4 x i32> %va3, i32 %gx, i32 %gy, i32 %tid)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
