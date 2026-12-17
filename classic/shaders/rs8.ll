; user_sgprs=3
; tgid_y=1
; ORDGPU A3b (2.36 canvas tier only, c236tr "ordA" / "ord"): ORDSEL's re-search on the triggered 8 px cells
; (newsearch/ordsel.py Est.run_mid_only, d5gc: prop 0, ref_steps (1,), ref_chg; GPU form port/scan/ordgpu/ordselg.py).
; A cell is triggered when WHY != 0 or a 3x3 neighbour has WHY & 3 (dil_ev). Round in user SGPR 2:
;   rd 0 seeds: F8, 0, the camera, 9 V2 (3x3 x 32 px, dy outer), F8 of the 4 neighbours ((0, 1), (0, -1), (1, 0), (-1, 0),
;        clamped), fM_prev and fM_prev advected (sampled at x + fM_prev / 2; flags bit 2) -> S0 (F8 on other cells), CB
;   rd 1 refinement of the triggered cells whose seed winner is > tol(F8) from F8: the winner and +-1 px (dy outer),
;        + the smoothness term to the 3x3 median of S0 -> FMP[r] (S0 elsewhere), CB.
; Score S = q2 cost + .03 min(|v - F8|, 2) / 2 + .02 min(|v - fM_prev|, 16) / 16 (with fM_prev) + [rd 1] l min(|v - med|,
; 16) / 16 (l = .01, .04 on flat cells ctex < .012) + (|v - F8| <= tol(F8) ? e8 : 0); F8's q2 cost = C8, the round-1
; incumbent's = CB. Choice (take): among S <= min S + .015 the key S - 10 order(v) (order counted only on cells with
; ctex >= .006 and where vis(v) >= 1.5), lowest key, first; an ambiguous cell (WHY & 8): among S <= min S + .01 the one
; nearest fM_prev (F8 without it).
; Layout as ep8: a 64-lane group = 8 x 2 cells x 4 q2 points (30 x 68 groups); per candidate 2 fetches per lane, the cell's
; 4 point costs through LDS; S / C of every candidate in LDS for the choice; a group without an active cell skips the round.
; table: +0x60 S#, +0xF0 V#V2, +0x100 V#F cur, +0x120 V#misc, +0x1C0 / +0x1E0 T#L2, +0x2B0 V#EP, +0x2C0 flags,
;        +0x2D0 V#ORD, +0x2E0 V#A3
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
define internal void @bar() alwaysinline {
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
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

define internal float @q2pt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 %p) alwaysinline {
  %x4 = shl i32 %cx, 2
  %y4 = shl i32 %cy, 2
  %gx = sitofp i32 %x4 to float
  %gy = sitofp i32 %y4 to float
  %px = and i32 %p, 1
  %py = lshr i32 %p, 1
  %ox2 = shl i32 %px, 1
  %oy2 = shl i32 %py, 1
  %oxi = add i32 %ox2, 1
  %oyi = add i32 %oy2, 1
  %ox = sitofp i32 %oxi to float
  %oy = sitofp i32 %oyi to float
  %hx = fmul float %vx, 0.25
  %hy = fmul float %vy, 0.25
  %ax0 = fadd float %gx, %hx
  %ay0 = fadd float %gy, %hy
  %ax = fadd float %ax0, %ox
  %ay = fadd float %ay0, %oy
  %nhx = fmul float %vx, -0.25
  %nhy = fmul float %vy, -0.25
  %bx0 = fadd float %gx, %nhx
  %by0 = fadd float %gy, %nhy
  %bx = fadd float %bx0, %ox
  %by = fadd float %by0, %oy
  %au = fmul float %ax, 0.5
  %av = fmul float %ay, 0.5
  %bu = fmul float %bx, 0.5
  %bv = fmul float %by, 0.5
  %a = call <4 x float> @smp(<8 x i32> %ta, <4 x i32> %sm, float %au, float %av)
  %b = call <4 x float> @smp(<8 x i32> %tb, <4 x i32> %sm, float %bu, float %bv)
  %d = call float @mad3(<4 x float> %a, <4 x float> %b)
  %c = call float @llvm.minnum.f32(float %d, float 0x3FC3333340000000) ; .15
  ret float %c
}

define internal float @med9(float %a0, float %a1, float %a2, float %a3, float %a4, float %a5, float %a6, float %a7, float %a8) alwaysinline {
  ; (1,2) (4,5) (7,8)
  %b1 = call float @llvm.minnum.f32(float %a1, float %a2)
  %b2 = call float @llvm.maxnum.f32(float %a1, float %a2)
  %b4 = call float @llvm.minnum.f32(float %a4, float %a5)
  %b5 = call float @llvm.maxnum.f32(float %a4, float %a5)
  %b7 = call float @llvm.minnum.f32(float %a7, float %a8)
  %b8 = call float @llvm.maxnum.f32(float %a7, float %a8)
  ; (0,1) (3,4) (6,7)
  %c0 = call float @llvm.minnum.f32(float %a0, float %b1)
  %c1 = call float @llvm.maxnum.f32(float %a0, float %b1)
  %c3 = call float @llvm.minnum.f32(float %a3, float %b4)
  %c4 = call float @llvm.maxnum.f32(float %a3, float %b4)
  %c6 = call float @llvm.minnum.f32(float %a6, float %b7)
  %c7 = call float @llvm.maxnum.f32(float %a6, float %b7)
  ; (1,2) (4,5) (7,8)
  %d1 = call float @llvm.minnum.f32(float %c1, float %b2)
  %d2 = call float @llvm.maxnum.f32(float %c1, float %b2)
  %d4 = call float @llvm.minnum.f32(float %c4, float %b5)
  %d5 = call float @llvm.maxnum.f32(float %c4, float %b5)
  %d7 = call float @llvm.minnum.f32(float %c7, float %b8)
  %d8 = call float @llvm.maxnum.f32(float %c7, float %b8)
  ; (0,3) (5,8) (4,7)
  %e3 = call float @llvm.maxnum.f32(float %c0, float %c3)
  %e5 = call float @llvm.minnum.f32(float %d5, float %d8)
  %e4 = call float @llvm.minnum.f32(float %d4, float %d7)
  %e7 = call float @llvm.maxnum.f32(float %d4, float %d7)
  ; (3,6) (1,4) (2,5)
  %f3 = call float @llvm.minnum.f32(float %e3, float %c6)
  %f6 = call float @llvm.maxnum.f32(float %e3, float %c6)
  %f4 = call float @llvm.maxnum.f32(float %d1, float %e4)
  %f2 = call float @llvm.minnum.f32(float %d2, float %e5)
  ; (4,7) (4,2) (6,4) (4,2)
  %g4 = call float @llvm.minnum.f32(float %f4, float %e7)
  %h4 = call float @llvm.minnum.f32(float %g4, float %f2)
  %h2 = call float @llvm.maxnum.f32(float %g4, float %f2)
  %i4 = call float @llvm.maxnum.f32(float %f6, float %h4)
  %j4 = call float @llvm.minnum.f32(float %i4, float %h2)
  ret float %j4
}


; A3 state: WHY u8 at c, C8 / E8 / CTEX / CB float at 0x8000 / 0x28000 / 0x48000 / 0x68000 + 4 c, FMP[p] float2 at
; 0x88000 + p 0x40000 + 8 c, S0 float2 at 0x108000 + 8 c (c = 240 cy + cx)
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
define internal void @a3fst(<4 x i32> %va3, i32 %base, i32 %cx, i32 %cy, float %v) alwaysinline {
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c4 = shl i32 %c, 2
  %o = add i32 %base, %c4
  call void @llvm.amdgcn.raw.buffer.store.f32(float %v, <4 x i32> %va3, i32 %o, i32 0, i32 0)
  ret void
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
; FMP base of parity p
define internal i32 @fmp(i32 %p) alwaysinline {
  %s = mul i32 %p, 262144
  %b = add i32 %s, 557056
  ret i32 %b
}

; tol(v) = max(2, .15 |v|)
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

; the trigger of cell (cx, cy) (dl8's WHY bit 4: why != 0 or (why & 3) of a 3x3 neighbour, dil_ev)
define internal i1 @trig(<4 x i32> %va3, i32 %cx, i32 %cy) alwaysinline {
  %w = call i32 @a3why(<4 x i32> %va3, i32 %cx, i32 %cy)
  %b = and i32 %w, 16
  %r = icmp ne i32 %b, 0
  ret i1 %r
}

; (why & 3) of the 3x3 around (cx, cy) (dl8's WHY bit 5: ev_ of the gain test)
define internal i1 @evd(<4 x i32> %va3, i32 %cx, i32 %cy) alwaysinline {
  %w = call i32 @a3why(<4 x i32> %va3, i32 %cx, i32 %cy)
  %b = and i32 %w, 32
  %r = icmp ne i32 %b, 0
  ret i1 %r
}

; the cell of a full-res position on a grid of cell size 1/sc (floor(p sc), clipped to [0, n - 1])
define internal i32 @cl(float %p, float %sc, float %nm1) alwaysinline {
  %s = fmul float %p, %sc
  %f = call float @llvm.floor.f32(float %s)
  %a = call float @llvm.maxnum.f32(float %f, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float %nm1)
  %i = fptosi float %b to i32
  ret i32 %i
}

; vis(v) at cell (cx, cy) (ns.py EPO.vis): fA at x + v / 2 and fB at x - v / 2 confirm v (within tol(v), on screen),
; .5 where that endpoint cell is not reliable (relA / relB = ok8's bits 0 & 1), an off-screen endpoint counts the other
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


%Set = type { <2 x float>, <2 x float>, <2 x float>, <2 x float>, <4 x float>, <4 x i32>, <4 x i32>, i32 }

; [bank * 64 + lane] q2 point costs; [128 + 18 q + i] S of candidate i of cell q, [416 + 18 q + i] its q2 cost, [704 + lane] active
@lds = internal addrspace(3) global [768 x float] undef, align 16

define internal void @st(i32 %o, float %v) alwaysinline {
  %p = getelementptr [768 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld(i32 %o) alwaysinline {
  %p = getelementptr [768 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}

; candidate i of round rd for cell (cx, cy): rd 0 the seeds (header), rd 1 cur + (dx, dy) (i 0 = cur)
define internal <2 x float> @rcand(<4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %rd, i32 %i,
                                   i32 %cx, i32 %cy, <2 x float> %F8, <2 x float> %cur) alwaysinline {
entry:
  %is1 = icmp ne i32 %rd, 0
  br i1 %is1, label %ref, label %s0
ref:
  %is0r = icmp eq i32 %i, 0
  br i1 %is0r, label %done, label %refo
refo:
  %im = sub i32 %i, 1                                ; 0..7 over the 3x3 without its centre
  %hi = icmp uge i32 %im, 4
  %h = zext i1 %hi to i32
  %k = add i32 %im, %h
  %ky = udiv i32 %k, 3
  %kr = mul i32 %ky, 3
  %kx = sub i32 %k, %kr
  %ox = sub i32 %kx, 1
  %oy = sub i32 %ky, 1
  %oxf = sitofp i32 %ox to float
  %oyf = sitofp i32 %oy to float
  %cux = extractelement <2 x float> %cur, i32 0
  %cuy = extractelement <2 x float> %cur, i32 1
  %rx = fadd float %cux, %oxf
  %ry = fadd float %cuy, %oyf
  %r0 = insertelement <2 x float> undef, float %rx, i32 0
  %r1 = insertelement <2 x float> %r0, float %ry, i32 1
  br label %done
s0:
  %i0 = icmp eq i32 %i, 0
  br i1 %i0, label %done, label %s1
s1:
  %i1 = icmp eq i32 %i, 1
  br i1 %i1, label %done, label %s2
s2:
  %i2 = icmp eq i32 %i, 2
  br i1 %i2, label %done, label %s3
s3:
  %iv = icmp ult i32 %i, 12
  br i1 %iv, label %v2l, label %s4
v2l:
  %j = sub i32 %i, 3
  %jy = udiv i32 %j, 3
  %jr = mul i32 %jy, 3
  %jx = sub i32 %j, %jr
  %dy32 = mul i32 %jy, 32
  %dx32 = mul i32 %jx, 32
  %dyy = sub i32 %dy32, 32
  %dxx = sub i32 %dx32, 32
  %x8 = shl i32 %cx, 3
  %y8 = shl i32 %cy, 3
  %xm = add i32 %x8, 4
  %ym = add i32 %y8, 4
  %xq = add i32 %xm, %dxx
  %yq = add i32 %ym, %dyy
  %bx0 = ashr i32 %xq, 5
  %by0 = ashr i32 %yq, 5
  %bx1 = call i32 @llvm.smax.i32(i32 %bx0, i32 0)
  %bx = call i32 @llvm.smin.i32(i32 %bx1, i32 59)
  %by1 = call i32 @llvm.smax.i32(i32 %by0, i32 0)
  %by = call i32 @llvm.smin.i32(i32 %by1, i32 33)
  %vr = mul i32 %by, 60
  %vi = add i32 %vr, %bx
  %vo = shl i32 %vi, 2
  %w = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %v2, i32 %vo, i32 0, i32 0)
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
s4:
  %in = icmp ult i32 %i, 16
  br i1 %in, label %nb, label %s5
nb:
  %n = sub i32 %i, 12                                ; (0, 1), (0, -1), (1, 0), (-1, 0)
  %neg = and i32 %n, 1
  %vert = lshr i32 %n, 1
  %isn = icmp ne i32 %neg, 0
  %sd = select i1 %isn, i32 -1, i32 1
  %isv = icmp ne i32 %vert, 0
  %ddx = select i1 %isv, i32 0, i32 %sd
  %ddy = select i1 %isv, i32 %sd, i32 0
  %nx0 = add i32 %cx, %ddx
  %ny0 = add i32 %cy, %ddy
  %nx1 = call i32 @llvm.smax.i32(i32 %nx0, i32 0)
  %nx = call i32 @llvm.smin.i32(i32 %nx1, i32 239)
  %ny1 = call i32 @llvm.smax.i32(i32 %ny0, i32 0)
  %ny = call i32 @llvm.smin.i32(i32 %ny1, i32 134)
  %nv = call <2 x float> @subv(<4 x i32> %vf, i32 %nx, i32 %ny)
  br label %done
s5:
  %r0p = lshr i32 %flags, 1
  %rr = and i32 %r0p, 1
  %rp = xor i32 %rr, 1
  %pb = call i32 @fmp(i32 %rp)
  %pf = call <2 x float> @a3v(<4 x i32> %va3, i32 %pb, i32 %cx, i32 %cy)
  %i16 = icmp eq i32 %i, 16
  br i1 %i16, label %done, label %adv
adv:                                                 ; fM_prev at x + fM_prev / 2 (8 px cells, clipped)
  %x8b = shl i32 %cx, 3
  %y8b = shl i32 %cy, 3
  %xmb = add i32 %x8b, 4
  %ymb = add i32 %y8b, 4
  %xmf = sitofp i32 %xmb to float
  %ymf = sitofp i32 %ymb to float
  %pfx = extractelement <2 x float> %pf, i32 0
  %pfy = extractelement <2 x float> %pf, i32 1
  %hx = fmul float %pfx, 0.5
  %hy = fmul float %pfy, 0.5
  %ax = fadd float %xmf, %hx
  %ay = fadd float %ymf, %hy
  %acx = call i32 @cl(float %ax, float 0.125, float 239.0)
  %acy = call i32 @cl(float %ay, float 0.125, float 134.0)
  %pa = call <2 x float> @a3v(<4 x i32> %va3, i32 %pb, i32 %acx, i32 %acy)
  br label %done
done:
  %res = phi <2 x float> [ %cur, %ref ], [ %r1, %refo ], [ %F8, %s0 ], [ zeroinitializer, %s1 ], [ %cam, %s2 ], [ %t1, %v2l ],
                         [ %nv, %nb ], [ %pf, %s5 ], [ %pa, %adv ]
  ret <2 x float> %res
}

; S of candidate v with q2 cost c (rd 1 adds the smoothness term to ref)
define internal float @score(float %c, <2 x float> %v, <2 x float> %F8, float %e8, i32 %pv, <2 x float> %pfs, i32 %rd,
                             <2 x float> %ref, float %ctex) alwaysinline {
  %d8 = call float @vd(<2 x float> %v, <2 x float> %F8)
  %m2 = call float @llvm.minnum.f32(float %d8, float 2.0)
  %h0 = fmul float %m2, 0x3F9EB851E0000000 ; .03
  %h = fmul float %h0, 0.5
  %s1 = fadd float %c, %h
  %dp = call float @vd(<2 x float> %v, <2 x float> %pfs)
  %mp = call float @llvm.minnum.f32(float %dp, float 16.0)
  %t0 = fmul float %mp, 0x3F947AE140000000 ; .02
  %t = fmul float %t0, 0.0625
  %ht = icmp ne i32 %pv, 0
  %s2a = fadd float %s1, %t
  %s2 = select i1 %ht, float %s2a, float %s1
  %dr = call float @vd(<2 x float> %v, <2 x float> %ref)
  %mr = call float @llvm.minnum.f32(float %dr, float 16.0)
  %flat = fcmp olt float %ctex, 0x3F889374C0000000 ; .012
  %ls = select i1 %flat, float 0x3FA47AE140000000, float 0x3F847AE140000000 ; .04 / .01
  %l0 = fmul float %ls, %mr
  %l = fmul float %l0, 0.0625
  %hr = icmp ne i32 %rd, 0
  %s3a = fadd float %s2, %l
  %s3 = select i1 %hr, float %s3a, float %s2
  %f8x = extractelement <2 x float> %F8, i32 0
  %f8y = extractelement <2 x float> %F8, i32 1
  %t8 = call float @tolv(float %f8x, float %f8y)
  %near = fcmp ole float %d8, %t8
  %ee = select i1 %near, float %e8, float 0.0
  %s4 = fadd float %s3, %ee
  ret float %s4
}

; the cell's choice from LDS (S, C of its n candidates): (vx, vy, C, index)
define internal <4 x float> @choose(<4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, <4 x i32> %vep, <4 x i32> %vor, i32 %flags,
                                   <2 x float> %cam, i32 %rd, i32 %n, i32 %q, i32 %cx, i32 %cy, <2 x float> %F8, <2 x float> %cur,
                                   <2 x float> %pfs, float %ctex, i32 %why) alwaysinline {
entry:
  %qb = mul i32 %q, 18
  %sb = add i32 %qb, 128
  %cb = add i32 %qb, 416
  br label %lm
lm:
  %i = phi i32 [ 0, %entry ], [ %i1, %lm ]
  %mn = phi float [ 0x7FF0000000000000, %entry ], [ %mnn, %lm ]
  %so = add i32 %sb, %i
  %s = call float @ld(i32 %so)
  %mnn = call float @llvm.minnum.f32(float %mn, float %s)
  %i1 = add i32 %i, 1
  %mc = icmp ult i32 %i1, %n
  br i1 %mc, label %lm, label %k0, !llvm.loop !1
k0:
  %pv0 = lshr i32 %flags, 2
  %pv = and i32 %pv0, 1
  %hp = icmp ne i32 %pv, 0
  %pred = select i1 %hp, <2 x float> %pfs, <2 x float> %F8
  %a8 = and i32 %why, 8
  %amb = icmp ne i32 %a8, 0
  %tex = fcmp oge float %ctex, 0x3F789374C0000000 ; .006
  %e1 = fadd float %mnn, 0x3F8EB851E0000000 ; .015
  %e2 = fadd float %mnn, 0x3F847AE140000000 ; .01
  br label %lk
lk:
  %j = phi i32 [ 0, %k0 ], [ %j1, %lkn ]
  %bk = phi float [ 0x7FF0000000000000, %k0 ], [ %bkn, %lkn ]
  %bi = phi i32 [ 0, %k0 ], [ %bin, %lkn ]
  %so2 = add i32 %sb, %j
  %sj = call float @ld(i32 %so2)
  %v = call <2 x float> @rcand(<4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %rd, i32 %j,
                               i32 %cx, i32 %cy, <2 x float> %F8, <2 x float> %cur)
  br i1 %amb, label %ka, label %ko
ka:
  %el2 = fcmp ole float %sj, %e2
  %dp = call float @vd(<2 x float> %v, <2 x float> %pred)
  %k2 = fsub float %dp, 1000.0
  %ka_ = select i1 %el2, float %k2, float 0x7FF0000000000000
  br label %kc
ko:
  %el = fcmp ole float %sj, %e1
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %or = call float @order(<4 x i32> %vor, i32 %cx, i32 %cy, float %vx, float %vy)
  %vs = call float @vis(<4 x i32> %vep, <4 x i32> %vor, i32 %cx, i32 %cy, float %vx, float %vy)
  %vok = fcmp oge float %vs, 1.5
  %oks = and i1 %vok, %tex
  %orr = select i1 %oks, float %or, float 0.0
  %o10 = fmul float %orr, 10.0
  %kk = fsub float %sj, %o10
  %ko_ = select i1 %el, float %kk, float 0x7FF0000000000000
  br label %kc
kc:
  %key = phi float [ %ka_, %ka ], [ %ko_, %ko ]
  %better = fcmp olt float %key, %bk
  %bkn = select i1 %better, float %key, float %bk
  %bin = select i1 %better, i32 %j, i32 %bi
  br label %lkn
lkn:
  %j1 = add i32 %j, 1
  %jc = icmp ult i32 %j1, %n
  br i1 %jc, label %lk, label %out, !llvm.loop !1
out:
  %vw = call <2 x float> @rcand(<4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %rd, i32 %bin,
                                i32 %cx, i32 %cy, <2 x float> %F8, <2 x float> %cur)
  %co = add i32 %cb, %bin
  %cw = call float @ld(i32 %co)
  %wx = extractelement <2 x float> %vw, i32 0
  %wy = extractelement <2 x float> %vw, i32 1
  %bif = uitofp i32 %bin to float
  %r0 = insertelement <4 x float> undef, float %wx, i32 0
  %r1 = insertelement <4 x float> %r0, float %wy, i32 1
  %r2 = insertelement <4 x float> %r1, float %cw, i32 2
  %r3 = insertelement <4 x float> %r2, float %bif, i32 3
  ret <4 x float> %r3
}

; the per-cell state of lane tid: (cx, cy, active) and the round's inputs
define internal <4 x i32> @cell(i32 %gx, i32 %gy, i32 %tid) alwaysinline {
  %q = lshr i32 %tid, 2
  %qx = and i32 %q, 7
  %qy = lshr i32 %q, 3
  %gx8 = shl i32 %gx, 3
  %cx = add i32 %gx8, %qx
  %gy2 = shl i32 %gy, 1
  %cy = add i32 %gy2, %qy
  %r0 = insertelement <4 x i32> undef, i32 %cx, i32 0
  %r1 = insertelement <4 x i32> %r0, i32 %cy, i32 1
  %r2 = insertelement <4 x i32> %r1, i32 %q, i32 2
  ret <4 x i32> %r2
}

; whether cell (cx, cy) takes part in round rd (rd 0: triggered; rd 1: triggered and S0 > tol(F8) from F8)
define internal i1 @active(<4 x i32> %va3, i32 %rd, i32 %cx, i32 %cy, <2 x float> %F8) alwaysinline {
entry:
  %in = icmp ult i32 %cy, 135
  br i1 %in, label %t, label %no
t:
  %tr = call i1 @trig(<4 x i32> %va3, i32 %cx, i32 %cy)
  %is1 = icmp ne i32 %rd, 0
  br i1 %is1, label %r1, label %done
r1:
  %cur = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %cx, i32 %cy)   ; S0 at 0x108000
  %d = call float @vd(<2 x float> %cur, <2 x float> %F8)
  %fx = extractelement <2 x float> %F8, i32 0
  %fy = extractelement <2 x float> %F8, i32 1
  %tl = call float @tolv(float %fx, float %fy)
  %far = fcmp ogt float %d, %tl
  %a = and i1 %tr, %far
  br label %done
no:
  br label %done
done:
  %r = phi i1 [ %tr, %t ], [ %a, %r1 ], [ false, %no ]
  ret i1 %r
}

; 3x3 median of S0 around (cx, cy) on the 240 x 135 cells
define internal <2 x float> @med3s(<4 x i32> %va3, i32 %cx, i32 %cy) alwaysinline {
  %xm0 = sub i32 %cx, 1
  %xm = call i32 @llvm.smax.i32(i32 %xm0, i32 0)
  %xp0 = add i32 %cx, 1
  %xp = call i32 @llvm.smin.i32(i32 %xp0, i32 239)
  %ym0 = sub i32 %cy, 1
  %ym = call i32 @llvm.smax.i32(i32 %ym0, i32 0)
  %yp0 = add i32 %cy, 1
  %yp = call i32 @llvm.smin.i32(i32 %yp0, i32 134)
  %v0 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %xm, i32 %ym)
  %v1 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %cx, i32 %ym)
  %v2 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %xp, i32 %ym)
  %v3 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %xm, i32 %cy)
  %v4 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %cx, i32 %cy)
  %v5 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %xp, i32 %cy)
  %v6 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %xm, i32 %yp)
  %v7 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %cx, i32 %yp)
  %v8 = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %xp, i32 %yp)
  %x0 = extractelement <2 x float> %v0, i32 0
  %x1 = extractelement <2 x float> %v1, i32 0
  %x2 = extractelement <2 x float> %v2, i32 0
  %x3 = extractelement <2 x float> %v3, i32 0
  %x4 = extractelement <2 x float> %v4, i32 0
  %x5 = extractelement <2 x float> %v5, i32 0
  %x6 = extractelement <2 x float> %v6, i32 0
  %x7 = extractelement <2 x float> %v7, i32 0
  %x8 = extractelement <2 x float> %v8, i32 0
  %y0 = extractelement <2 x float> %v0, i32 1
  %y1 = extractelement <2 x float> %v1, i32 1
  %y2 = extractelement <2 x float> %v2, i32 1
  %y3 = extractelement <2 x float> %v3, i32 1
  %y4 = extractelement <2 x float> %v4, i32 1
  %y5 = extractelement <2 x float> %v5, i32 1
  %y6 = extractelement <2 x float> %v6, i32 1
  %y7 = extractelement <2 x float> %v7, i32 1
  %y8 = extractelement <2 x float> %v8, i32 1
  %mx = call float @med9(float %x0, float %x1, float %x2, float %x3, float %x4, float %x5, float %x6, float %x7, float %x8)
  %my = call float @med9(float %y0, float %y1, float %y2, float %y3, float %y4, float %y5, float %y6, float %y7, float %y8)
  %r0 = insertelement <2 x float> undef, float %mx, i32 0
  %r1 = insertelement <2 x float> %r0, float %my, i32 1
  ret <2 x float> %r1
}

; the per-lane set-up of round rd: {F8, cur, pfs, ref, {c8, e8, ctex, cb0}, {cx, cy (clamped to 134), q, p}, {act, why, pv, n}, cy0}
define internal %Set @setup(<4 x i32> %vf, <4 x i32> %va3, i32 %flags, i32 %rd, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %ce = call <4 x i32> @cell(i32 %gx, i32 %gy, i32 %tid)
  %cx = extractelement <4 x i32> %ce, i32 0
  %cy0 = extractelement <4 x i32> %ce, i32 1
  %q = extractelement <4 x i32> %ce, i32 2
  %cy = call i32 @llvm.smin.i32(i32 %cy0, i32 134)        ; row 135: computed on row 134, never written
  %p = and i32 %tid, 3
  %F8 = call <2 x float> @subv(<4 x i32> %vf, i32 %cx, i32 %cy)
  %act0 = call i1 @active(<4 x i32> %va3, i32 %rd, i32 %cx, i32 %cy0, <2 x float> %F8)
  %why = call i32 @a3why(<4 x i32> %va3, i32 %cx, i32 %cy)
  %c8 = call float @a3f(<4 x i32> %va3, i32 32768, i32 %cx, i32 %cy)
  %e8 = call float @a3f(<4 x i32> %va3, i32 163840, i32 %cx, i32 %cy)
  %ctex = call float @a3f(<4 x i32> %va3, i32 294912, i32 %cx, i32 %cy)
  %cb0 = call float @a3f(<4 x i32> %va3, i32 425984, i32 %cx, i32 %cy)
  %cur = call <2 x float> @a3v(<4 x i32> %va3, i32 1081344, i32 %cx, i32 %cy)
  %r0p = lshr i32 %flags, 1
  %rr = and i32 %r0p, 1
  %rp = xor i32 %rr, 1
  %pb = call i32 @fmp(i32 %rp)
  %pfs = call <2 x float> @a3v(<4 x i32> %va3, i32 %pb, i32 %cx, i32 %cy)
  %pv0 = lshr i32 %flags, 2
  %pv = and i32 %pv0, 1
  %is1 = icmp ne i32 %rd, 0
  br i1 %is1, label %rm, label %fin
rm:
  %mref = call <2 x float> @med3s(<4 x i32> %va3, i32 %cx, i32 %cy)
  br label %fin
fin:
  %ref = phi <2 x float> [ zeroinitializer, %entry ], [ %mref, %rm ]
  %ns0 = select i1 %is1, i32 9, i32 16
  %np = select i1 %is1, i32 0, i32 2
  %pvn = mul i32 %pv, %np
  %n = add i32 %ns0, %pvn
  %f0 = insertelement <4 x float> undef, float %c8, i32 0
  %f1 = insertelement <4 x float> %f0, float %e8, i32 1
  %f2 = insertelement <4 x float> %f1, float %ctex, i32 2
  %f3 = insertelement <4 x float> %f2, float %cb0, i32 3
  %i0 = insertelement <4 x i32> undef, i32 %cx, i32 0
  %i1 = insertelement <4 x i32> %i0, i32 %cy, i32 1
  %i2 = insertelement <4 x i32> %i1, i32 %q, i32 2
  %i3 = insertelement <4 x i32> %i2, i32 %p, i32 3
  %acti = zext i1 %act0 to i32
  %j0 = insertelement <4 x i32> undef, i32 %acti, i32 0
  %j1 = insertelement <4 x i32> %j0, i32 %why, i32 1
  %j2 = insertelement <4 x i32> %j1, i32 %pv, i32 2
  %j3 = insertelement <4 x i32> %j2, i32 %n, i32 3
  %s0 = insertvalue %Set undef, <2 x float> %F8, 0
  %s1 = insertvalue %Set %s0, <2 x float> %cur, 1
  %s2 = insertvalue %Set %s1, <2 x float> %pfs, 2
  %s3 = insertvalue %Set %s2, <2 x float> %ref, 3
  %s4 = insertvalue %Set %s3, <4 x float> %f3, 4
  %s5 = insertvalue %Set %s4, <4 x i32> %i3, 5
  %s6 = insertvalue %Set %s5, <4 x i32> %j3, 6
  %s7 = insertvalue %Set %s6, i32 %cy0, 7
  ret %Set %s7
}

; the cell's result (lane p == 0 of a cell of the image): the choice r of @choose (act) or the kept vector -> S0 (rd 0) /
; FMP[r] (rd 1), CB
define internal void @wout(<4 x i32> %va3, i32 %flags, i32 %rd, i32 %cx, i32 %cy, i1 %act, <2 x float> %cur, <2 x float> %F8, <4 x float> %r) alwaysinline {
entry:
  %is1 = icmp ne i32 %rd, 0
  br i1 %act, label %ch, label %keep
ch:
  %rx = extractelement <4 x float> %r, i32 0
  %ry = extractelement <4 x float> %r, i32 1
  %rc = extractelement <4 x float> %r, i32 2
  %rv0 = insertelement <2 x float> undef, float %rx, i32 0
  %rv = insertelement <2 x float> %rv0, float %ry, i32 1
  call void @a3fst(<4 x i32> %va3, i32 425984, i32 %cx, i32 %cy, float %rc)
  br label %wv
keep:
  %kv = select i1 %is1, <2 x float> %cur, <2 x float> %F8
  br label %wv
wv:
  %ov = phi <2 x float> [ %rv, %ch ], [ %kv, %keep ]
  %r0p = lshr i32 %flags, 1
  %rr = and i32 %r0p, 1
  %rb = call i32 @fmp(i32 %rr)
  %ob = select i1 %is1, i32 %rb, i32 1081344
  call void @a3vst(<4 x i32> %va3, i32 %ob, i32 %cx, i32 %cy, <2 x float> %ov)
  ret void
}

; the q2 cost of candidate i from the cell's 4 point costs (base = 64 bank + 4 q); the known cost for i 0
define internal float @ccost(i32 %base, i32 %i, i32 %rd, float %c8, float %cb0) alwaysinline {
  %sum = call float @csum4(i32 %base)
  %cq = fmul float %sum, 0.25
  %is1 = icmp ne i32 %rd, 0
  %i0 = icmp eq i32 %i, 0
  %c0 = select i1 %is1, float %cb0, float %c8
  %c = select i1 %i0, float %c0, float %cq
  ret float %c
}

; any active cell in the group (LDS [704 + 4 q])
define internal i1 @anyact() alwaysinline {
entry:
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %a = phi float [ 0.0, %entry ], [ %an, %l ]
  %k4 = shl i32 %k, 2
  %o = add i32 %k4, 704
  %v = call float @ld(i32 %o)
  %an = call float @llvm.maxnum.f32(float %a, float %v)
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 16
  br i1 %kc, label %l, label %d, !llvm.loop !1
d:
  %r = fcmp ogt float %an, 0.5
  ret i1 %r
}

; the round of the group (all lanes run every candidate; the barriers are uniform)
define internal void @round(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, <4 x i32> %vep,
                            <4 x i32> %vor, i32 %flags, <2 x float> %cam, i32 %rd, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %S = call %Set @setup(<4 x i32> %vf, <4 x i32> %va3, i32 %flags, i32 %rd, i32 %gx, i32 %gy, i32 %tid)
  %F8 = extractvalue %Set %S, 0
  %cur = extractvalue %Set %S, 1
  %pfs = extractvalue %Set %S, 2
  %ref = extractvalue %Set %S, 3
  %fv = extractvalue %Set %S, 4
  %iv = extractvalue %Set %S, 5
  %jv = extractvalue %Set %S, 6
  %cy0 = extractvalue %Set %S, 7
  %c8 = extractelement <4 x float> %fv, i32 0
  %e8 = extractelement <4 x float> %fv, i32 1
  %ctex = extractelement <4 x float> %fv, i32 2
  %cb0 = extractelement <4 x float> %fv, i32 3
  %cx = extractelement <4 x i32> %iv, i32 0
  %cy = extractelement <4 x i32> %iv, i32 1
  %q = extractelement <4 x i32> %iv, i32 2
  %p = extractelement <4 x i32> %iv, i32 3
  %acti = extractelement <4 x i32> %jv, i32 0
  %why = extractelement <4 x i32> %jv, i32 1
  %pv = extractelement <4 x i32> %jv, i32 2
  %n = extractelement <4 x i32> %jv, i32 3
  %act0 = icmp ne i32 %acti, 0
  %q18 = mul i32 %q, 18
  %q4 = shl i32 %q, 2
  ; the group's early-out: no cell of the group takes part in this round -> straight to the writes (S0 / FMP keep)
  %af = select i1 %act0, float 1.0, float 0.0
  %ao = add i32 %tid, 704
  call void @st(i32 %ao, float %af)
  call void @bar()
  %any = call i1 @anyact()
  br i1 %any, label %loop, label %fin
loop:
  %i = phi i32 [ 0, %entry ], [ %i1, %wn ]
  %v = call <2 x float> @rcand(<4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %rd, i32 %i,
                               i32 %cx, i32 %cy, <2 x float> %F8, <2 x float> %cur)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %i0 = icmp eq i32 %i, 0
  %nofetch0 = xor i1 %act0, true
  %nofetch = or i1 %nofetch0, %i0
  %d = call float @q2opt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 %p, i1 %nofetch)
  %bank = and i32 %i, 1
  %b64 = shl i32 %bank, 6
  %so = add i32 %b64, %tid
  call void @st(i32 %so, float %d)
  call void @bar()
  %base = add i32 %b64, %q4
  %c = call float @ccost(i32 %base, i32 %i, i32 %rd, float %c8, float %cb0)
  %s = call float @score(float %c, <2 x float> %v, <2 x float> %F8, float %e8, i32 %pv, <2 x float> %pfs, i32 %rd, <2 x float> %ref, float %ctex)
  %wr = icmp eq i32 %p, 0
  br i1 %wr, label %ws, label %wn
ws:
  %o1 = add i32 %q18, %i
  %o1s = add i32 %o1, 128
  call void @st(i32 %o1s, float %s)
  %o1c = add i32 %o1, 416
  call void @st(i32 %o1c, float %c)
  br label %wn
wn:
  %i1 = add i32 %i, 1
  %more = icmp ult i32 %i1, %n
  br i1 %more, label %loop, label %fin, !llvm.loop !1
fin:
  call void @bar()
  %first = icmp eq i32 %p, 0
  %wcell = icmp ult i32 %cy0, 135
  %w0 = and i1 %first, %wcell
  br i1 %w0, label %wr1, label %exit
wr1:
  br i1 %act0, label %ch, label %wk
ch:
  %r = call <4 x float> @choose(<4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, <4 x i32> %vep, <4 x i32> %vor, i32 %flags,
                                <2 x float> %cam, i32 %rd, i32 %n, i32 %q, i32 %cx, i32 %cy, <2 x float> %F8, <2 x float> %cur,
                                <2 x float> %pfs, float %ctex, i32 %why)
  br label %wk
wk:
  %rres = phi <4 x float> [ zeroinitializer, %wr1 ], [ %r, %ch ]
  call void @wout(<4 x i32> %va3, i32 %flags, i32 %rd, i32 %cx, i32 %cy, i1 %act0, <2 x float> %cur, <2 x float> %F8, <4 x float> %rres)
  br label %exit
exit:
  ret void
}

; q2 point cost, or 0 without fetching (inactive cell / a candidate whose cost is known)
define internal float @q2opt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 %p, i1 %skip) alwaysinline {
entry:
  br i1 %skip, label %done, label %f
f:
  %d = call float @q2pt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 %p)
  br label %done
done:
  %r = phi float [ 0.0, %entry ], [ %d, %f ]
  ret float %r
}

define internal float @csum4(i32 %base) alwaysinline {
  %d0 = call float @ld(i32 %base)
  %b1 = add i32 %base, 1
  %d1 = call float @ld(i32 %b1)
  %b2 = add i32 %base, 2
  %d2 = call float @ld(i32 %b2)
  %b3 = add i32 %base, 3
  %d3 = call float @ld(i32 %b3)
  %s1 = fadd float %d0, %d1
  %s2 = fadd float %s1, %d2
  %s3 = fadd float %s2, %d3
  ret float %s3
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %rd, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pv2 = getelementptr i8, ptr addrspace(4) %tbl, i64 240
  %v2 = load <4 x i32>, ptr addrspace(4) %pv2, align 16, !invariant.load !0
  %pvf = getelementptr i8, ptr addrspace(4) %tbl, i64 256
  %vf = load <4 x i32>, ptr addrspace(4) %pvf, align 16, !invariant.load !0
  %pmi = getelementptr i8, ptr addrspace(4) %tbl, i64 288
  %vmi = load <4 x i32>, ptr addrspace(4) %pmi, align 16, !invariant.load !0
  %pl0 = getelementptr i8, ptr addrspace(4) %tbl, i64 448
  %l0 = load <8 x i32>, ptr addrspace(4) %pl0, align 32, !invariant.load !0
  %pl1 = getelementptr i8, ptr addrspace(4) %tbl, i64 480
  %l1 = load <8 x i32>, ptr addrspace(4) %pl1, align 32, !invariant.load !0
  %pep = getelementptr i8, ptr addrspace(4) %tbl, i64 688
  %vep = load <4 x i32>, ptr addrspace(4) %pep, align 16, !invariant.load !0
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 704
  %flags = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %por = getelementptr i8, ptr addrspace(4) %tbl, i64 720
  %vor = load <4 x i32>, ptr addrspace(4) %por, align 16, !invariant.load !0
  %pa3 = getelementptr i8, ptr addrspace(4) %tbl, i64 736
  %va3 = load <4 x i32>, ptr addrspace(4) %pa3, align 16, !invariant.load !0
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %rb = icmp ne i32 %r, 0
  %ta = select i1 %rb, <8 x i32> %l0, <8 x i32> %l1
  %tb = select i1 %rb, <8 x i32> %l1, <8 x i32> %l0
  %gmx = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vmi, i32 16, i32 0, i32 0)
  %gmy = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vmi, i32 20, i32 0, i32 0)
  %gmxf = sitofp i32 %gmx to float
  %gmyf = sitofp i32 %gmy to float
  %cmx = fmul float %gmxf, 4.0
  %cmy = fmul float %gmyf, 4.0
  %cm0 = insertelement <2 x float> undef, float %cmx, i32 0
  %cam = insertelement <2 x float> %cm0, float %cmy, i32 1
  call void @round(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %v2, <4 x i32> %va3, <4 x i32> %vep,
                   <4 x i32> %vor, i32 %flags, <2 x float> %cam, i32 %rd, i32 %gx, i32 %gy, i32 %tid)
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
