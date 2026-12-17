; user_sgprs=3
; tgid_y=1
; ORDGPU A1' (2.36 canvas tier only, c236tr "ordA" / "ord"; never the classic path): the ORDSEL endpoint fields fA (A
; grid) and fB (B grid), 16 px cells (120 x 68), as E:/ngfg/port/scan/newsearch/ns.py EPO.run with the port target d5gc
; (D5SA_SPEC section 1, ep_l3, it_e 0): costs on the 4x4-averaged L1 (= L3 mip, el3's 240 x 135 images, sampled
; bilinear), the cell's 2x2 L3 texels, no ring, cost = mean over the 4 points of min(mean_c |T(p + s v / 8) - S(p)|, .15),
; + .05 when the cell centre lands outside the image (fA: S = A, T = B, s = -1; fB: S = B, T = A, s = +1).
; Rounds (user SGPR 2 = rd, one dispatch each, 15 x 68 groups: gy < 34 the A grid, gy >= 34 the B grid):
;   rd 0 seeds: 0, camera (gm8 x 4), V2 x 4 at (+-16, +-16) px (dy outer), prev fB at c (flags bit 0), for fB also prev
;        fB at c + v0 (v0 = prev fB at c); first best kept (strict <), no regulariser.   -> F0, C0
;   rd 1 refinement +-1 px: ref = 3x3 median (per component, edge-clamped) of F0, incumbent not re-scored, 8 candidates
;        v + (dx, dy) (dy outer), each + .004 min(|v - ref|, 16) / 4.
;        F0 -> F1 (final: fA = F1 of grid 0, fB = F1 of grid 1, its cost C1; fB is the next pair's prev fB).
; Layout: a 64-lane group = 8 x 2 cells x 4 points (lane = 4 q + 2 py + px, cell q = (q & 7, q >> 3)); per candidate each
; lane fetches its point (1 bilinear fetch), stores d in LDS (2 banks alternating), one barrier, and every lane of a cell
; sums the cell's 4 values in point order (identical state in the 4 lanes); lane px = py = 0 writes the cell.
; table: +0x60 S#, +0xF0 V#V2 (60x34 int16 x2, L2 px), +0x120 V#misc (dwords 4, 5 = gm8, L2 px), +0x260 T#L3 slot 0,
;        +0x280 T#L3 slot 1 (B in slot r, A in r ^ 1), +0x2B0 V#EP (F(g, b) float2 at (2g + b) x 65280, C(g, b) float at
;        261120 + (2g + b) x 32640), +0x2C0 flags (bit 0 prev valid, bit 1 parity r)
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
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

; [bank * 64 + lane] point costs of the current candidate (bank = candidate & 1)
@lds = internal addrspace(3) global [128 x float] undef, align 16

define internal void @bar() alwaysinline {
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define internal <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v) alwaysinline {
  %r = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %u, float %v, <8 x i32> %t, <4 x i32> %sm, i1 false, i32 0, i32 0)
  ret <4 x float> %r
}

define internal void @st(i32 %o, float %v) alwaysinline {
  %p = getelementptr [128 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}

; the source texel of the lane's point: S at (2 cx + px + .5, 2 cy + py + .5) (the bottom row clamps = the model's
; replicate pad)
define internal <4 x float> @srcpix(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 %px, i32 %py) alwaysinline {
  %x4 = shl i32 %cx, 1
  %y4 = shl i32 %cy, 1
  %x = add i32 %x4, %px
  %y = add i32 %y4, %py
  %xf = sitofp i32 %x to float
  %yf = sitofp i32 %y to float
  %u = fadd float %xf, 0.5
  %v = fadd float %yf, 0.5
  %r = call <4 x float> @smp(<8 x i32> %ts, <4 x i32> %sm, float %u, float %v)
  ret <4 x float> %r
}

; point cost of candidate v: min(mean_c |T((2 cx + s v.x / 8) + px + .5, ...) - P|, .15) (the model's addition order)
define internal float @ptd(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P, i32 %cx, i32 %cy, i32 %px, i32 %py, float %fs, <2 x float> %v) alwaysinline {
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %x4 = shl i32 %cx, 1
  %y4 = shl i32 %cy, 1
  %gxf = sitofp i32 %x4 to float
  %gyf = sitofp i32 %y4 to float
  %sx = fmul float %vx, %fs
  %sy = fmul float %vy, %fs
  %bx = fadd float %gxf, %sx
  %by = fadd float %gyf, %sy
  %pxf = sitofp i32 %px to float
  %pyf = sitofp i32 %py to float
  %ox = fadd float %pxf, 0.5
  %oy = fadd float %pyf, 0.5
  %u = fadd float %bx, %ox
  %w = fadd float %by, %oy
  %s = call <4 x float> @smp(<8 x i32> %tt, <4 x i32> %sm, float %u, float %w)
  %d = fsub <4 x float> %s, %P
  %d0 = extractelement <4 x float> %d, i32 0
  %d1 = extractelement <4 x float> %d, i32 1
  %d2 = extractelement <4 x float> %d, i32 2
  %a0 = call float @llvm.fabs.f32(float %d0)
  %a1 = call float @llvm.fabs.f32(float %d1)
  %a2 = call float @llvm.fabs.f32(float %d2)
  %s0 = fadd float %a0, %a1
  %s1 = fadd float %s0, %a2
  %m = fmul float %s1, 0x3FD5555560000000 ; 1/3
  %c = call float @llvm.minnum.f32(float %m, float 0x3FC3333340000000) ; .15
  ret float %c
}

; the cell's 4 point costs from LDS (base = bank * 64 + 4 q), summed in point order
define internal float @csum(i32 %base) alwaysinline {
  %p0 = getelementptr [128 x float], ptr addrspace(3) @lds, i32 0, i32 %base
  %q0 = load <4 x float>, ptr addrspace(3) %p0, align 16
  %e0 = extractelement <4 x float> %q0, i32 0
  %e1 = extractelement <4 x float> %q0, i32 1
  %e2 = extractelement <4 x float> %q0, i32 2
  %e3 = extractelement <4 x float> %q0, i32 3
  %s1 = fadd float %e0, %e1
  %s2 = fadd float %s1, %e2
  %s3 = fadd float %s2, %e3
  ret float %s3
}

; the cell cost: sum / 4, + .05 when the cell centre (2 cx + 1 + s v.x / 8, ...) lies outside the 240 x 135 image
define internal float @score(float %sum, i32 %cx, i32 %cy, float %fs, <2 x float> %v) alwaysinline {
  %c = fmul float %sum, 0.25
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %x4 = shl i32 %cx, 1
  %y4 = shl i32 %cy, 1
  %gxf = sitofp i32 %x4 to float
  %gyf = sitofp i32 %y4 to float
  %hx = fadd float %gxf, 1.0
  %hy = fadd float %gyf, 1.0
  %sx = fmul float %vx, %fs
  %sy = fmul float %vy, %fs
  %ccx = fadd float %hx, %sx
  %ccy = fadd float %hy, %sy
  %o0 = fcmp olt float %ccx, 0.0
  %o1 = fcmp ogt float %ccx, 240.0
  %o2 = fcmp olt float %ccy, 0.0
  %o3 = fcmp ogt float %ccy, 135.0
  %o01 = or i1 %o0, %o1
  %o23 = or i1 %o2, %o3
  %oob = or i1 %o01, %o23
  %cp = fadd float %c, 0x3FA99999A0000000 ; .05
  %r = select i1 %oob, float %cp, float %c
  ret float %r
}

; regulariser .004 x min(|a - b|, 16) / 4
define internal float @reg(<2 x float> %a, <2 x float> %b) alwaysinline {
  %d = fsub <2 x float> %a, %b
  %dx = extractelement <2 x float> %d, i32 0
  %dy = extractelement <2 x float> %d, i32 1
  %xx = fmul float %dx, %dx
  %yy = fmul float %dy, %dy
  %ss = fadd float %xx, %yy
  %h = call float @llvm.sqrt.f32(float %ss)       ; sum of squares >= 0
  %m = call float @llvm.minnum.f32(float %h, float 16.0)
  %l = fmul float %m, 0x3F70624DE0000000 ; .004
  %r = fmul float %l, 0.25
  ret float %r
}

; state (vx, vy, cost, 0): take candidate v with score s (+ the regulariser to ref when usereg) if strictly better
define internal <4 x float> @take(<4 x float> %st, <2 x float> %v, float %s, <2 x float> %ref, i32 %usereg) alwaysinline {
  %rg = call float @reg(<2 x float> %v, <2 x float> %ref)
  %ur = icmp ne i32 %usereg, 0
  %sr = fadd float %s, %rg
  %sc = select i1 %ur, float %sr, float %s
  %bc = extractelement <4 x float> %st, i32 2
  %better = fcmp olt float %sc, %bc
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %n0 = insertelement <4 x float> zeroinitializer, float %vx, i32 0
  %n1 = insertelement <4 x float> %n0, float %vy, i32 1
  %n2 = insertelement <4 x float> %n1, float %sc, i32 2
  %r = select i1 %better, <4 x float> %n2, <4 x float> %st
  ret <4 x float> %r
}

; byte offsets of F(g, b) / C(g, b) in V#EP
define internal i32 @fbase(i32 %g, i32 %b) alwaysinline {
  %g2 = shl i32 %g, 1
  %i = add i32 %g2, %b
  %o = mul i32 %i, 65280
  ret i32 %o
}
define internal i32 @cbase(i32 %g, i32 %b) alwaysinline {
  %g2 = shl i32 %g, 1
  %i = add i32 %g2, %b
  %o0 = mul i32 %i, 32640
  %o = add i32 %o0, 261120
  ret i32 %o
}

; F at cell (x, y) clamped to the 120 x 68 grid
define internal <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %x, i32 %y) alwaysinline {
  %x0 = call i32 @llvm.smax.i32(i32 %x, i32 0)
  %xc = call i32 @llvm.smin.i32(i32 %x0, i32 119)
  %y0 = call i32 @llvm.smax.i32(i32 %y, i32 0)
  %yc = call i32 @llvm.smin.i32(i32 %y0, i32 67)
  %r = mul i32 %yc, 120
  %i = add i32 %r, %xc
  %ib = shl i32 %i, 3
  %o = add i32 %fb, %ib
  %v = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vep, i32 %o, i32 0, i32 0)
  ret <2 x float> %v
}

; median of 9 (Devillard's opt_med9 network: 19 compare-exchanges; p4 is the median)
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

; 3x3 median (per component, edge-clamped) of F(fb) around (x, y)
define internal <2 x float> @med3(<4 x i32> %vep, i32 %fb, i32 %x, i32 %y) alwaysinline {
  %xm = sub i32 %x, 1
  %xp = add i32 %x, 1
  %ym = sub i32 %y, 1
  %yp = add i32 %y, 1
  %v0 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %xm, i32 %ym)
  %v1 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %x, i32 %ym)
  %v2 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %xp, i32 %ym)
  %v3 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %xm, i32 %y)
  %v4 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %x, i32 %y)
  %v5 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %xp, i32 %y)
  %v6 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %xm, i32 %yp)
  %v7 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %x, i32 %yp)
  %v8 = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %xp, i32 %yp)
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

; the round's start state (vx, vy, cost, 0) of cell (cx, cy): rd 0 (0, 0, inf); rd 1 the input cell (F0 / C0) as it is
; (pm's refinement does not re-score the incumbent)
define internal <4 x float> @start(<4 x i32> %vep, i32 %rd, i32 %g, i32 %cx, i32 %cy, <2 x float> %ref) alwaysinline {
entry:
  %is0 = icmp eq i32 %rd, 0
  br i1 %is0, label %seed, label %inp
seed:
  br label %done
inp:
  %fb = call i32 @fbase(i32 %g, i32 0)
  %cb = call i32 @cbase(i32 %g, i32 0)
  %v = call <2 x float> @ldF(<4 x i32> %vep, i32 %fb, i32 %cx, i32 %cy)
  %r = mul i32 %cy, 120
  %i = add i32 %r, %cx
  %ib = shl i32 %i, 2
  %co = add i32 %cb, %ib
  %c = call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> %vep, i32 %co, i32 0, i32 0)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %s0 = insertelement <4 x float> zeroinitializer, float %vx, i32 0
  %s1 = insertelement <4 x float> %s0, float %vy, i32 1
  %s2 = insertelement <4 x float> %s1, float %c, i32 2
  br label %done
done:
  %st = phi <4 x float> [ <float 0.0, float 0.0, float 0x7FF0000000000000, float 0.0>, %seed ], [ %s2, %inp ]
  ret <4 x float> %st
}

; the round's reference field value (3x3 median of F0; rd 0: none)
define internal <2 x float> @rref(<4 x i32> %vep, i32 %rd, i32 %g, i32 %cx, i32 %cy) alwaysinline {
entry:
  %is0 = icmp eq i32 %rd, 0
  br i1 %is0, label %done, label %inp
inp:
  %fb = call i32 @fbase(i32 %g, i32 0)
  %m = call <2 x float> @med3(<4 x i32> %vep, i32 %fb, i32 %cx, i32 %cy)
  br label %done
done:
  %r = phi <2 x float> [ zeroinitializer, %entry ], [ %m, %inp ]
  ret <2 x float> %r
}

; the number of candidates of the round: seeds 6 (+ 1 prev fB for fA, + 2 for fB when flags bit 0), refinement 8
define internal i32 @ncand(i32 %rd, i32 %g, i32 %flags) alwaysinline {
  %pv = and i32 %flags, 1
  %pg = add i32 %g, 1
  %pn = mul i32 %pv, %pg
  %ns = add i32 %pn, 6
  %is0 = icmp eq i32 %rd, 0
  %n = select i1 %is0, i32 %ns, i32 8
  ret i32 %n
}

; candidate i of round rd for cell (cx, cy) of grid g (st0 = the round's start state, ref its reference)
define internal <2 x float> @cand(<4 x i32> %vep, <4 x i32> %v2, <2 x float> %cam, i32 %rd, i32 %i, i32 %g, i32 %cx, i32 %cy,
                                  <4 x float> %st0, <2 x float> %ref) alwaysinline {
entry:
  %is0 = icmp eq i32 %rd, 0
  br i1 %is0, label %seed, label %nseed
seed:
  %i0 = icmp eq i32 %i, 0
  br i1 %i0, label %done, label %s1
s1:
  %i1 = icmp eq i32 %i, 1
  br i1 %i1, label %done, label %s2
s2:
  %iv = icmp ult i32 %i, 6
  br i1 %iv, label %v2l, label %prev
v2l:
  %j = sub i32 %i, 2
  %jy = lshr i32 %j, 1
  %jx = and i32 %j, 1
  %jy32 = shl i32 %jy, 5
  %jx32 = shl i32 %jx, 5
  %dyy = sub i32 %jy32, 16                         ; -16 / +16
  %dxx = sub i32 %jx32, 16
  %cx16 = shl i32 %cx, 4
  %cy16 = shl i32 %cy, 4
  %xs = add i32 %cx16, 8
  %ys = add i32 %cy16, 8
  %xq = add i32 %xs, %dxx
  %yq = add i32 %ys, %dyy
  %bx0 = ashr i32 %xq, 5                           ; floor(x / 32)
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
prev:
  %pfb = call i32 @fbase(i32 1, i32 1)             ; the previous pair's fB (F1 of the B grid)
  %p0 = call <2 x float> @ldF(<4 x i32> %vep, i32 %pfb, i32 %cx, i32 %cy)
  %i6 = icmp eq i32 %i, 6
  br i1 %i6, label %done, label %padv
padv:                                              ; fB only: prev fB at c + v0
  %cx16b = shl i32 %cx, 4
  %cy16b = shl i32 %cy, 4
  %xsb = add i32 %cx16b, 8
  %ysb = add i32 %cy16b, 8
  %xsf = sitofp i32 %xsb to float
  %ysf = sitofp i32 %ysb to float
  %p0x = extractelement <2 x float> %p0, i32 0
  %p0y = extractelement <2 x float> %p0, i32 1
  %ax = fadd float %xsf, %p0x
  %ay = fadd float %ysf, %p0y
  %axs = fmul float %ax, 0x3FB0000000000000      ; / 16
  %ays = fmul float %ay, 0x3FB0000000000000
  %fxl = call float @llvm.floor.f32(float %axs)
  %fyl = call float @llvm.floor.f32(float %ays)
  %fxc0 = call float @llvm.maxnum.f32(float %fxl, float 0.0)
  %fxc = call float @llvm.minnum.f32(float %fxc0, float 119.0)
  %fyc0 = call float @llvm.maxnum.f32(float %fyl, float 0.0)
  %fyc = call float @llvm.minnum.f32(float %fyc0, float 67.0)
  %qx = fptosi float %fxc to i32
  %qy = fptosi float %fyc to i32
  %p1 = call <2 x float> @ldF(<4 x i32> %vep, i32 %pfb, i32 %qx, i32 %qy)
  br label %done
nseed:
  br label %refine
refine:                                            ; v + (dx, dy), dy outer over (-1, 0, 1), the centre skipped
  %hi = icmp uge i32 %i, 4
  %h = zext i1 %hi to i32
  %k = add i32 %i, %h
  %ky = udiv i32 %k, 3
  %kr = mul i32 %ky, 3
  %kx = sub i32 %k, %kr
  %ox = sub i32 %kx, 1
  %oy = sub i32 %ky, 1
  %oxf = sitofp i32 %ox to float
  %oyf = sitofp i32 %oy to float
  %sx = extractelement <4 x float> %st0, i32 0
  %sy = extractelement <4 x float> %st0, i32 1
  %rx = fadd float %sx, %oxf
  %ry = fadd float %sy, %oyf
  %r0 = insertelement <2 x float> undef, float %rx, i32 0
  %r1 = insertelement <2 x float> %r0, float %ry, i32 1
  br label %done
done:
  %res = phi <2 x float> [ zeroinitializer, %seed ], [ %cam, %s1 ], [ %t1, %v2l ], [ %p0, %prev ], [ %p1, %padv ],
                         [ %r1, %refine ]
  ret <2 x float> %res
}

; the cell's result into F / C of the round's output buffer (rd 0: buffer 0; rd 1: buffer 1)
define internal void @wcell(<4 x i32> %vep, i32 %rd, i32 %g, i32 %cx, i32 %cy, <4 x float> %st) alwaysinline {
  %wb = and i32 %rd, 1
  %fbw = call i32 @fbase(i32 %g, i32 %wb)
  %cbw = call i32 @cbase(i32 %g, i32 %wb)
  %ri = mul i32 %cy, 120
  %ci = add i32 %ri, %cx
  %fo8 = shl i32 %ci, 3
  %fo = add i32 %fbw, %fo8
  %co4 = shl i32 %ci, 2
  %co = add i32 %cbw, %co4
  %ox = extractelement <4 x float> %st, i32 0
  %oy = extractelement <4 x float> %st, i32 1
  %oc = extractelement <4 x float> %st, i32 2
  %o0 = insertelement <2 x float> undef, float %ox, i32 0
  %o1 = insertelement <2 x float> %o0, float %oy, i32 1
  call void @llvm.amdgcn.raw.buffer.store.v2f32(<2 x float> %o1, <4 x i32> %vep, i32 %fo, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.f32(float %oc, <4 x i32> %vep, i32 %co, i32 0, i32 0)
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %rd, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pv2 = getelementptr i8, ptr addrspace(4) %tbl, i64 240
  %v2 = load <4 x i32>, ptr addrspace(4) %pv2, align 16, !invariant.load !0
  %pmi = getelementptr i8, ptr addrspace(4) %tbl, i64 288
  %vmi = load <4 x i32>, ptr addrspace(4) %pmi, align 16, !invariant.load !0
  %pt0 = getelementptr i8, ptr addrspace(4) %tbl, i64 608
  %t0 = load <8 x i32>, ptr addrspace(4) %pt0, align 32, !invariant.load !0
  %pt1 = getelementptr i8, ptr addrspace(4) %tbl, i64 640
  %t1 = load <8 x i32>, ptr addrspace(4) %pt1, align 32, !invariant.load !0
  %pep = getelementptr i8, ptr addrspace(4) %tbl, i64 688
  %vep = load <4 x i32>, ptr addrspace(4) %pep, align 16, !invariant.load !0
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 704
  %flags = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %isb = icmp uge i32 %gy, 34
  %g = zext i1 %isb to i32
  %gyb = sub i32 %gy, 34
  %gyy = select i1 %isb, i32 %gyb, i32 %gy
  %q = lshr i32 %tid, 2
  %k = and i32 %tid, 3
  %px = and i32 %k, 1
  %py = lshr i32 %k, 1
  %qx = and i32 %q, 7
  %qy = lshr i32 %q, 3
  %gx8 = shl i32 %gx, 3
  %cx = add i32 %gx8, %qx
  %gy2 = shl i32 %gyy, 1
  %cy = add i32 %gy2, %qy
  ; textures: A in slot r ^ 1, B in slot r; the source of grid g is A (g 0) / B (g 1)
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %ss0 = xor i32 %r, 1
  %ss = xor i32 %ss0, %g
  %srcs1 = icmp ne i32 %ss, 0
  %ts = select i1 %srcs1, <8 x i32> %t1, <8 x i32> %t0
  %tt = select i1 %srcs1, <8 x i32> %t0, <8 x i32> %t1
  %fs = select i1 %isb, float 0.125, float -0.125
  %gmx = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vmi, i32 16, i32 0, i32 0)
  %gmy = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vmi, i32 20, i32 0, i32 0)
  %gmxf = sitofp i32 %gmx to float
  %gmyf = sitofp i32 %gmy to float
  %cmx = fmul float %gmxf, 4.0
  %cmy = fmul float %gmyf, 4.0
  %cm0 = insertelement <2 x float> undef, float %cmx, i32 0
  %cam = insertelement <2 x float> %cm0, float %cmy, i32 1
  %P = call <4 x float> @srcpix(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 %px, i32 %py)
  %ref = call <2 x float> @rref(<4 x i32> %vep, i32 %rd, i32 %g, i32 %cx, i32 %cy)
  %st0 = call <4 x float> @start(<4 x i32> %vep, i32 %rd, i32 %g, i32 %cx, i32 %cy, <2 x float> %ref)
  %n = call i32 @ncand(i32 %rd, i32 %g, i32 %flags)
  %ur0 = icmp ne i32 %rd, 0
  %ur = zext i1 %ur0 to i32
  %q16 = shl i32 %q, 2
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %i1, %loop ]
  %st = phi <4 x float> [ %st0, %entry ], [ %stn, %loop ]
  %v = call <2 x float> @cand(<4 x i32> %vep, <4 x i32> %v2, <2 x float> %cam, i32 %rd, i32 %i, i32 %g, i32 %cx, i32 %cy,
                              <4 x float> %st0, <2 x float> %ref)
  %dpt = call float @ptd(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P, i32 %cx, i32 %cy, i32 %px, i32 %py, float %fs, <2 x float> %v)
  %bank = and i32 %i, 1
  %b64 = shl i32 %bank, 6
  %so = add i32 %b64, %tid
  call void @st(i32 %so, float %dpt)
  call void @bar()
  %base = add i32 %b64, %q16
  %sum = call float @csum(i32 %base)
  %sc = call float @score(float %sum, i32 %cx, i32 %cy, float %fs, <2 x float> %v)
  %stn = call <4 x float> @take(<4 x float> %st, <2 x float> %v, float %sc, <2 x float> %ref, i32 %ur)
  %i1 = add i32 %i, 1
  %more = icmp ult i32 %i1, %n
  br i1 %more, label %loop, label %fin, !llvm.loop !1
fin:
  %k0 = icmp eq i32 %k, 0
  br i1 %k0, label %wr, label %exit
wr:
  call void @wcell(<4 x i32> %vep, i32 %rd, i32 %g, i32 %cx, i32 %cy, <4 x float> %stn)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
