; user_sgprs=2
; tgid_y=1
; ORDGPU A3b (2.36 canvas tier only, c236tr "ordA" / "ord"): ORDSEL's acceptance (ordsel.py run_mid_only after the
; re-search, d5gc; GPU form port/scan/ordgpu/ordselg.py), per 8 px cell, in the model's order, on fM = FMP[r]:
;   ext_f8 (was the pass wx8): a change > tol(F8) with |fM| >= 4 whose own extent (ext8's 16-point taps) is violated -> F8
;   verify_vis 1.0: a change (> tol(F8)) without extent / order evidence (WHY & 3 == 0) with vis(fM) < 1 -> F8
;   hp_sup .005 (hp_rel): a change whose own taps have mean |Laplacian| < .005 while F8's have >= .005 -> F8 (6x6 L1
;        window at A x + v / 2 and B x - v / 2, min of the two; each tap one frame fetch at full-res unnormalised 2X)
;   acc .6 / .05 (acc_full): unless a 3x3 neighbour has WHY & 3, keep the change only if its cost <= .6 x F8's and <= .05;
;        cost = CB (the re-search's q2 cost) on triggered cells, else C8, and for a moved cell (> .01) both costs on the
;        full 6x6 L1 window (4x4 core + ring .5, the same fetches)
;   keep_front: never from the local front layer (order(F8) > 0) to anything else (order(fM) <= 0)
; -> FMP[r] (= fM_prev of the next pair). One thread per cell (510 x 1 groups); an unchanged cell (fM == F8) exits at
; once (every guard keeps it); the windows only on changed cells.
; table: +0x00 T#prev, +0x20 T#cur, +0x60 S#, +0x100 V#F cur, +0x2B0 V#EP, +0x2C0 flags (bit 1 r), +0x2D0 V#ORD, +0x2E0 V#A3
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32>, i32, i32, i32 immarg)
declare float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2f32(<2 x float>, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.f32(float, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.floor.f32(float)
declare float @llvm.sqrt.f32(float)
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

define internal float @hyp(float %x, float %y) alwaysinline {
  %xx = fmul float %x, %x
  %yy = fmul float %y, %y
  %ss = fadd float %xx, %yy
  %h = call float @llvm.sqrt.f32(float %ss)       ; sum of squares >= 0
  ret float %h
}

define internal float @order(<4 x i32> %vor, i32 %cx, i32 %cy, float %vx, float %vy) alwaysinline {
  %bx = lshr i32 %cx, 1
  %by0 = lshr i32 %cy, 1
  %by = call i32 @llvm.smin.i32(i32 %by0, i32 67)
  %br = mul i32 %by, 120
  %b = add i32 %br, %bx
  %b16 = shl i32 %b, 4
  %om = add i32 %b16, 344064                         ; 0x54000
  %m = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vor, i32 %om, i32 0, i32 0)
  %oo = add i32 %b, 475136                           ; 0x74000
  %okb = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %vor, i32 %oo, i32 0, i32 0)
  %ok = icmp ne i32 %okb, 0
  %fx = extractelement <4 x float> %m, i32 0
  %fy = extractelement <4 x float> %m, i32 1
  %bx_ = extractelement <4 x float> %m, i32 2
  %by_ = extractelement <4 x float> %m, i32 3
  %dfx = fsub float %vx, %fx
  %dfy = fsub float %vy, %fy
  %df = call float @hyp(float %dfx, float %dfy)
  %dbx = fsub float %vx, %bx_
  %dby = fsub float %vy, %by_
  %db = call float @hyp(float %dbx, float %dby)
  %nf = call float @hyp(float %fx, float %fy)
  %nb = call float @hyp(float %bx_, float %by_)
  %tf0 = fmul float %nf, 0x3FC99999A0000000 ; .2
  %tf = call float @llvm.maxnum.f32(float %tf0, float 4.0)
  %tb0 = fmul float %nb, 0x3FC99999A0000000
  %tb = call float @llvm.maxnum.f32(float %tb0, float 4.0)
  %f0 = fcmp olt float %df, %db
  %f1 = fcmp ole float %df, %tf
  %b0 = fcmp olt float %db, %df
  %b1 = fcmp ole float %db, %tb
  %isf0 = and i1 %f0, %f1
  %isf = and i1 %isf0, %ok
  %isb0 = and i1 %b0, %b1
  %isb = and i1 %isb0, %ok
  %pf = select i1 %isf, float 1.0, float 0.0
  %pb = select i1 %isb, float 1.0, float 0.0
  %r = fsub float %pf, %pb
  ret float %r
}

define internal i32 @a3why(<4 x i32> %va3, i32 %cx, i32 %cy) alwaysinline {
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %w = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %va3, i32 %c, i32 0, i32 0)
  ret i32 %w
}

define internal float @a3f(<4 x i32> %va3, i32 %base, i32 %cx, i32 %cy) alwaysinline {
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c4 = shl i32 %c, 2
  %o = add i32 %base, %c4
  %v = call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> %va3, i32 %o, i32 0, i32 0)
  ret float %v
}

define internal <2 x float> @a3v(<4 x i32> %va3, i32 %base, i32 %cx, i32 %cy) alwaysinline {
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c8 = shl i32 %c, 3
  %o = add i32 %base, %c8
  %v = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %va3, i32 %o, i32 0, i32 0)
  ret <2 x float> %v
}

define internal void @a3vst(<4 x i32> %va3, i32 %base, i32 %cx, i32 %cy, <2 x float> %v) alwaysinline {
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c8 = shl i32 %c, 3
  %o = add i32 %base, %c8
  call void @llvm.amdgcn.raw.buffer.store.v2f32(<2 x float> %v, <4 x i32> %va3, i32 %o, i32 0, i32 0)
  ret void
}

define internal i32 @fmp(i32 %p) alwaysinline {
  %s = mul i32 %p, 262144
  %b = add i32 %s, 557056
  ret i32 %b
}

define internal float @tolv(float %x, float %y) alwaysinline {
  %n = call float @hyp(float %x, float %y)
  %t = fmul float %n, 0x3FC3333340000000 ; .15
  %r = call float @llvm.maxnum.f32(float %t, float 2.0)
  ret float %r
}

define internal float @vd(<2 x float> %a, <2 x float> %b) alwaysinline {
  %d = fsub <2 x float> %a, %b
  %dx = extractelement <2 x float> %d, i32 0
  %dy = extractelement <2 x float> %d, i32 1
  %h = call float @hyp(float %dx, float %dy)
  ret float %h
}

define internal i1 @trig(<4 x i32> %va3, i32 %cx, i32 %cy) alwaysinline {
  %w = call i32 @a3why(<4 x i32> %va3, i32 %cx, i32 %cy)
  %b = and i32 %w, 16
  %r = icmp ne i32 %b, 0
  ret i1 %r
}

define internal i1 @evd(<4 x i32> %va3, i32 %cx, i32 %cy) alwaysinline {
  %w = call i32 @a3why(<4 x i32> %va3, i32 %cx, i32 %cy)
  %b = and i32 %w, 32
  %r = icmp ne i32 %b, 0
  ret i1 %r
}

define internal i32 @cl(float %p, float %sc, float %nm1) alwaysinline {
  %s = fmul float %p, %sc
  %f = call float @llvm.floor.f32(float %s)
  %a = call float @llvm.maxnum.f32(float %f, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float %nm1)
  %i = fptosi float %b to i32
  ret i32 %i
}

define internal float @vis(<4 x i32> %vep, <4 x i32> %vor, i32 %cx, i32 %cy, float %vx, float %vy) alwaysinline {
  %x8 = shl i32 %cx, 3
  %y8 = shl i32 %cy, 3
  %xmi = add i32 %x8, 4
  %ymi = add i32 %y8, 4
  %xm = sitofp i32 %xmi to float
  %ym = sitofp i32 %ymi to float
  %hx = fmul float %vx, 0.5
  %hy = fmul float %vy, 0.5
  %ax = fadd float %xm, %hx
  %ay = fadd float %ym, %hy
  %bx = fsub float %xm, %hx
  %by = fsub float %ym, %hy
  %iax = call i32 @cl(float %ax, float 0x3FB0000000000000, float 119.0)
  %iay = call i32 @cl(float %ay, float 0x3FB0000000000000, float 67.0)
  %ibx = call i32 @cl(float %bx, float 0x3FB0000000000000, float 119.0)
  %iby = call i32 @cl(float %by, float 0x3FB0000000000000, float 67.0)
  %ar = mul i32 %iay, 120
  %ai = add i32 %ar, %iax
  %br = mul i32 %iby, 120
  %bi = add i32 %br, %ibx
  %ao8 = shl i32 %ai, 3
  %ao = add i32 %ao8, 65280                          ; F1 of the A grid
  %bo8 = shl i32 %bi, 3
  %bo = add i32 %bo8, 195840                         ; F1 of the B grid
  %fa = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vep, i32 %ao, i32 0, i32 0)
  %fb = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vep, i32 %bo, i32 0, i32 0)
  %ka0 = add i32 %ai, 327680                         ; 0x50000 cell bytes of the A grid
  %ka = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %vor, i32 %ka0, i32 0, i32 0)
  %kb0 = add i32 %bi, 335840                         ; + 8160: the B grid
  %kb = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %vor, i32 %kb0, i32 0, i32 0)
  %ra0 = and i32 %ka, 3
  %ra = icmp eq i32 %ra0, 3
  %rb0 = and i32 %kb, 3
  %rb = icmp eq i32 %rb0, 3
  %tl = call float @tolv(float %vx, float %vy)
  %ia0 = fcmp oge float %ax, 0.0
  %ia1 = fcmp olt float %ax, 1920.0
  %ia2 = fcmp oge float %ay, 0.0
  %ia3 = fcmp olt float %ay, 1080.0
  %ia01 = and i1 %ia0, %ia1
  %ia23 = and i1 %ia2, %ia3
  %ina = and i1 %ia01, %ia23
  %ib0 = fcmp oge float %bx, 0.0
  %ib1 = fcmp olt float %bx, 1920.0
  %ib2 = fcmp oge float %by, 0.0
  %ib3 = fcmp olt float %by, 1080.0
  %ib01 = and i1 %ib0, %ib1
  %ib23 = and i1 %ib2, %ib3
  %inb = and i1 %ib01, %ib23
  %v0 = insertelement <2 x float> undef, float %vx, i32 0
  %v = insertelement <2 x float> %v0, float %vy, i32 1
  %da = call float @vd(<2 x float> %fa, <2 x float> %v)
  %db = call float @vd(<2 x float> %fb, <2 x float> %v)
  %ca = fcmp ole float %da, %tl
  %cb = fcmp ole float %db, %tl
  %va0 = and i1 %ca, %ina
  %vb0 = and i1 %cb, %inb
  %vaf = select i1 %va0, float 1.0, float 0.0
  %vbf = select i1 %vb0, float 1.0, float 0.0
  %va1 = select i1 %ra, float %vaf, float 0.5
  %vb1 = select i1 %rb, float %vbf, float 0.5
  %va2 = select i1 %ina, float %va1, float %vb1
  %vb2 = select i1 %inb, float %vb1, float %va2
  %s = fadd float %va2, %vb2
  ret float %s
}


define internal <4 x float> @smp2(<8 x i32> %t, <4 x i32> %sm, float %X, float %Y) alwaysinline {
  %u = fmul float %X, 2.0
  %v = fmul float %Y, 2.0
  %r = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v)
  ret <4 x float> %r
}

; the tap (wx, wy) in 0..5 of the 6x6 L1 window of cell (cx, cy) shifted by s v: L1 X = (4 cx + s v.x) + wx - .5
define internal <4 x float> @wtap(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, float %sx, float %sy, i32 %wx, i32 %wy) alwaysinline {
  %x4 = shl i32 %cx, 2
  %y4 = shl i32 %cy, 2
  %gx = sitofp i32 %x4 to float
  %gy = sitofp i32 %y4 to float
  %bx = fadd float %gx, %sx
  %by = fadd float %gy, %sy
  %wxf = sitofp i32 %wx to float
  %wyf = sitofp i32 %wy to float
  %ox = fsub float %wxf, 0.5
  %oy = fsub float %wyf, 0.5
  %X = fadd float %bx, %ox
  %Y = fadd float %by, %oy
  %r = call <4 x float> @smp2(<8 x i32> %t, <4 x i32> %sm, float %X, float %Y)
  ret <4 x float> %r
}

; the full 6x6 window mid cost of v at cell (cx, cy): sum of w min(mad3(A(x + v/2), B(x - v/2)), .15), w = 1/26 (core),
; .5/26 (ring)
define internal float @fullc(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy) alwaysinline {
entry:
  %ax = fmul float %vx, 0.25
  %ay = fmul float %vy, 0.25
  %bx = fmul float %vx, -0.25
  %by = fmul float %vy, -0.25
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %s = phi float [ 0.0, %entry ], [ %sn, %l ]
  %wy = udiv i32 %k, 6
  %wr = mul i32 %wy, 6
  %wx = sub i32 %k, %wr
  %a = call <4 x float> @wtap(<8 x i32> %ta, <4 x i32> %sm, i32 %cx, i32 %cy, float %ax, float %ay, i32 %wx, i32 %wy)
  %b = call <4 x float> @wtap(<8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %bx, float %by, i32 %wx, i32 %wy)
  %d0 = call float @mad3(<4 x float> %a, <4 x float> %b)
  %d = call float @llvm.minnum.f32(float %d0, float 0x3FC3333340000000) ; .15
  %rx0 = icmp eq i32 %wx, 0
  %rx5 = icmp eq i32 %wx, 5
  %ry0 = icmp eq i32 %wy, 0
  %ry5 = icmp eq i32 %wy, 5
  %rx = or i1 %rx0, %rx5
  %ry = or i1 %ry0, %ry5
  %ring = or i1 %rx, %ry
  %w = select i1 %ring, float 0x3F93B13B20000000, float 0x3FA3B13B20000000 ; .5/26, 1/26
  %dw = fmul float %d, %w
  %sn = fadd float %s, %dw
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 36
  br i1 %kc, label %l, label %d1, !llvm.loop !1
d1:
  ret float %sn
}

; mean |Laplacian| over the 4x4 interior of the 6x6 window of one image (shift s v)
define internal float @hp1(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, float %sx, float %sy) alwaysinline {
entry:
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %s = phi float [ 0.0, %entry ], [ %sn, %l ]
  %iy = lshr i32 %k, 2
  %ix = and i32 %k, 3
  %wx = add i32 %ix, 1
  %wy = add i32 %iy, 1
  %wxm = sub i32 %wx, 1
  %wxp = add i32 %wx, 1
  %wym = sub i32 %wy, 1
  %wyp = add i32 %wy, 1
  %c = call <4 x float> @wtap(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, float %sx, float %sy, i32 %wx, i32 %wy)
  %u = call <4 x float> @wtap(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, float %sx, float %sy, i32 %wx, i32 %wym)
  %dn = call <4 x float> @wtap(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, float %sx, float %sy, i32 %wx, i32 %wyp)
  %lf = call <4 x float> @wtap(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, float %sx, float %sy, i32 %wxm, i32 %wy)
  %rt = call <4 x float> @wtap(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, float %sx, float %sy, i32 %wxp, i32 %wy)
  %c4 = fmul <4 x float> %c, <float 4.0, float 4.0, float 4.0, float 4.0>
  %l1 = fsub <4 x float> %c4, %u
  %l2 = fsub <4 x float> %l1, %dn
  %l3 = fsub <4 x float> %l2, %lf
  %l4 = fsub <4 x float> %l3, %rt
  %e0 = extractelement <4 x float> %l4, i32 0
  %e1 = extractelement <4 x float> %l4, i32 1
  %e2 = extractelement <4 x float> %l4, i32 2
  %a0 = call float @llvm.fabs.f32(float %e0)
  %a1 = call float @llvm.fabs.f32(float %e1)
  %a2 = call float @llvm.fabs.f32(float %e2)
  %s0 = fadd float %s, %a0
  %s1 = fadd float %s0, %a1
  %sn = fadd float %s1, %a2
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 16
  br i1 %kc, label %l, label %d, !llvm.loop !1
d:
  %r = fmul float %sn, 0x3F95555560000000 ; 1/48
  ret float %r
}

; high-pass support of v: min over A (x + v/2) and B (x - v/2)
define internal float @hp(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy) alwaysinline {
  %ax = fmul float %vx, 0.25
  %ay = fmul float %vy, 0.25
  %bx = fmul float %vx, -0.25
  %by = fmul float %vy, -0.25
  %ha = call float @hp1(<8 x i32> %ta, <4 x i32> %sm, i32 %cx, i32 %cy, float %ax, float %ay)
  %hb = call float @hp1(<8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %bx, float %by)
  %m = call float @llvm.minnum.f32(float %ha, float %hb)
  ret float %m
}

; the winner's extent violation > 0 of v at cell (cx, cy): ext8's taps at the 16 lattice points in point order (k = 4 j + i),
; sequential sums x 1/16 (the GPU form's mean16), e = ev - max(fit, E0) - .03
define internal i1 @wext(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy) alwaysinline {
entry:
  %x8 = shl i32 %cx, 3
  %y8 = shl i32 %cy, 3
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %sE = phi float [ 0.0, %entry ], [ %sEn, %l ]
  %sv = phi float [ 0.0, %entry ], [ %svn, %l ]
  %sf = phi float [ 0.0, %entry ], [ %sfn, %l ]
  %i = and i32 %k, 3
  %j = lshr i32 %k, 2
  %i2 = shl i32 %i, 1
  %j2 = shl i32 %j, 1
  %pxi = add i32 %x8, %i2
  %pyi = add i32 %y8, %j2
  %pxf = sitofp i32 %pxi to float
  %pyf = sitofp i32 %pyi to float
  %px = fadd float %pxf, 0.5
  %py = fadd float %pyf, 0.5
  %a0 = call <4 x float> @smpi(<8 x i32> %tp, <4 x i32> %sm, float %px, float %py)
  %b0 = call <4 x float> @smpi(<8 x i32> %tc, <4 x i32> %sm, float %px, float %py)
  %e0p = call float @mad3(<4 x float> %a0, <4 x float> %b0)
  %keep = fcmp ole float %e0p, 0x3FAEB851E0000000 ; 0.06
  %r = call <2 x float> @evfit(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, float %px, float %py, float %vx, float %vy, <4 x float> %a0, <4 x float> %b0, i1 %keep)
  %ep = extractelement <2 x float> %r, i32 0
  %fp = extractelement <2 x float> %r, i32 1
  %sEn = fadd float %sE, %e0p
  %svn = fadd float %sv, %ep
  %sfn = fadd float %sf, %fp
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 16
  br i1 %kc, label %l, label %d, !llvm.loop !1
d:
  %E0 = fmul float %sEn, 0.0625
  %ev = fmul float %svn, 0.0625
  %f0 = fmul float %sfn, 0.0625
  %mx = call float @llvm.maxnum.f32(float %f0, float %E0)
  %e0 = fsub float %ev, %mx
  %e1 = fsub float %e0, 0x3F9EB851E0000000 ; .03
  %bad = fcmp ogt float %e1, 0.0
  ret i1 %bad
}

; the guards of cell t (0 .. 32639) -> FMP[r]
define internal void @guard(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %vep, <4 x i32> %vor, <4 x i32> %va3,
                            i32 %flags, i32 %t) alwaysinline {
entry:
  %cy = udiv i32 %t, 240
  %cr = mul i32 %cy, 240
  %cx = sub i32 %t, %cr
  %in = icmp ult i32 %cy, 135
  br i1 %in, label %go, label %exit
go:
  %F8 = call <2 x float> @subv(<4 x i32> %vf, i32 %cx, i32 %cy)
  %f8x = extractelement <2 x float> %F8, i32 0
  %f8y = extractelement <2 x float> %F8, i32 1
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %fb = call i32 @fmp(i32 %r)
  %fMw = call <2 x float> @a3v(<4 x i32> %va3, i32 %fb, i32 %cx, i32 %cy)
  %m0xe = extractelement <2 x float> %fMw, i32 0
  %m0ye = extractelement <2 x float> %fMw, i32 1
  %ex = fcmp oeq float %m0xe, %f8x
  %ey = fcmp oeq float %m0ye, %f8y
  %same = and i1 %ex, %ey
  br i1 %same, label %exit, label %go2
go2:
  %tl = call float @tolv(float %f8x, float %f8y)
  ; the winner's extent (ordsel.py ext_f8, was wx8): a change > tol(F8) with |fM| >= 4 that fails its own extent -> F8
  %dw = call float @vd(<2 x float> %fMw, <2 x float> %F8)
  %chw = fcmp ogt float %dw, %tl
  %mwx = extractelement <2 x float> %fMw, i32 0
  %mwy = extractelement <2 x float> %fMw, i32 1
  %mxx = fmul float %mwx, %mwx
  %myy = fmul float %mwy, %mwy
  %mvv = fadd float %mxx, %myy
  %mbig = fcmp oge float %mvv, 16.0
  %tx = and i1 %chw, %mbig
  br i1 %tx, label %wx, label %go3
wx:
  %bad = call i1 @wext(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %mwx, float %mwy)
  %fMwx = select i1 %bad, <2 x float> %F8, <2 x float> %fMw
  br label %go3
go3:
  %fM0 = phi <2 x float> [ %fMw, %go2 ], [ %fMwx, %wx ]
  %why = call i32 @a3why(<4 x i32> %va3, i32 %cx, i32 %cy)
  ; verify_vis
  %d0 = call float @vd(<2 x float> %fM0, <2 x float> %F8)
  %ch0 = fcmp ogt float %d0, %tl
  %w3 = and i32 %why, 3
  %noev = icmp eq i32 %w3, 0
  %vt = and i1 %ch0, %noev
  br i1 %vt, label %vv, label %hpc
vv:
  %m0x = extractelement <2 x float> %fM0, i32 0
  %m0y = extractelement <2 x float> %fM0, i32 1
  %vs = call float @vis(<4 x i32> %vep, <4 x i32> %vor, i32 %cx, i32 %cy, float %m0x, float %m0y)
  %vbad = fcmp olt float %vs, 1.0
  %fM1v = select i1 %vbad, <2 x float> %F8, <2 x float> %fM0
  br label %hpc
hpc:
  %fM1 = phi <2 x float> [ %fM0, %go3 ], [ %fM1v, %vv ]
  %d1 = call float @vd(<2 x float> %fM1, <2 x float> %F8)
  %ch1 = fcmp ogt float %d1, %tl
  br i1 %ch1, label %hh, label %acc
hh:
  %m1x = extractelement <2 x float> %fM1, i32 0
  %m1y = extractelement <2 x float> %fM1, i32 1
  %hpn = call float @hp(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %m1x, float %m1y)
  %hp8 = call float @hp(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %f8x, float %f8y)
  %lo = fcmp olt float %hpn, 0x3F747AE140000000 ; .005
  %hi8 = fcmp oge float %hp8, 0x3F747AE140000000
  %hbad = and i1 %lo, %hi8
  %fM2h = select i1 %hbad, <2 x float> %F8, <2 x float> %fM1
  br label %acc
acc:
  %fM2 = phi <2 x float> [ %fM1, %hpc ], [ %fM2h, %hh ]
  %ev = call i1 @evd(<4 x i32> %va3, i32 %cx, i32 %cy)
  %tr = call i1 @trig(<4 x i32> %va3, i32 %cx, i32 %cy)
  %c8 = call float @a3f(<4 x i32> %va3, i32 32768, i32 %cx, i32 %cy)
  %cb = call float @a3f(<4 x i32> %va3, i32 425984, i32 %cx, i32 %cy)
  %cfin0 = select i1 %tr, float %cb, float %c8
  %d2 = call float @vd(<2 x float> %fM2, <2 x float> %F8)
  %mv = fcmp ogt float %d2, 0x3F847AE140000000 ; .01
  %nev = xor i1 %ev, true
  %full = and i1 %mv, %nev
  br i1 %full, label %fc, label %gn
fc:
  %m2x = extractelement <2 x float> %fM2, i32 0
  %m2y = extractelement <2 x float> %fM2, i32 1
  %cfn = call float @fullc(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %m2x, float %m2y)
  %c8n = call float @fullc(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %f8x, float %f8y)
  br label %gn
gn:
  %cfin = phi float [ %cfin0, %acc ], [ %cfn, %fc ]
  %c8g = phi float [ %c8, %acc ], [ %c8n, %fc ]
  %lim = fmul float %c8g, 0x3FE3333340000000 ; .6
  %g0 = fcmp ole float %cfin, %lim
  %g1 = fcmp ole float %cfin, 0x3FA99999A0000000 ; .05
  %gain = and i1 %g0, %g1
  %keep0 = or i1 %ev, %gain
  %m3x = extractelement <2 x float> %fM2, i32 0
  %m3y = extractelement <2 x float> %fM2, i32 1
  %ofr = call float @order(<4 x i32> %vor, i32 %cx, i32 %cy, float %f8x, float %f8y)
  %onw = call float @order(<4 x i32> %vor, i32 %cx, i32 %cy, float %m3x, float %m3y)
  %fr = fcmp ogt float %ofr, 0.0
  %nw = fcmp ole float %onw, 0.0
  %off = and i1 %fr, %nw
  %noff = xor i1 %off, true
  %keep = and i1 %keep0, %noff
  %fM3 = select i1 %keep, <2 x float> %fM2, <2 x float> %F8
  call void @a3vst(<4 x i32> %va3, i32 %fb, i32 %cx, i32 %cy, <2 x float> %fM3)
  br label %exit
exit:
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %g64 = shl i32 %gx, 6
  %t = add i32 %g64, %tid
  %tp = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %ptc = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %tc = load <8 x i32>, ptr addrspace(4) %ptc, align 32, !invariant.load !0
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pvf = getelementptr i8, ptr addrspace(4) %tbl, i64 256
  %vf = load <4 x i32>, ptr addrspace(4) %pvf, align 16, !invariant.load !0
  %pep = getelementptr i8, ptr addrspace(4) %tbl, i64 688
  %vep = load <4 x i32>, ptr addrspace(4) %pep, align 16, !invariant.load !0
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 704
  %flags = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %por = getelementptr i8, ptr addrspace(4) %tbl, i64 720
  %vor = load <4 x i32>, ptr addrspace(4) %por, align 16, !invariant.load !0
  %pa3 = getelementptr i8, ptr addrspace(4) %tbl, i64 736
  %va3 = load <4 x i32>, ptr addrspace(4) %pa3, align 16, !invariant.load !0
  call void @guard(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %vep, <4 x i32> %vor, <4 x i32> %va3, i32 %flags, i32 %t)
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
