; user_sgprs=2
; tgid_y=1
; ORDGPU A3a (cost fix; 2.36 canvas tier only, c236tr "ordA" / "ord"): ORDSEL's trigger per 8 px cell (newsearch/ordsel.py
; Est.run_mid_only, d5gc / 'gcza', GPU form port/scan/ordgpu/ordselg.py), one LANE per cell (8x8 cells per group, 30 x 17
; groups), except the extent violation (tge, only on F blocks with a vector >= 4 px):
;   c8  = the 'q2' mid cost of F8 (2x2 points on el3's L2 at L1 (4 cx + 1 | 3, 4 cy + 1 | 3), A at p + v / 2, B at p - v / 2,
;         mean of min(mean_c |A - B|, .15) in point order); c8 > .06 -> why bit 4
;   on a cell with contrast ctex >= .006 only: order(F8) = -1 -> bit 2; ambiguity: one of F8 at x +- 2 / y +- 2 cells
;         (clamped), fM_prev (flags bit 2), the camera, FARTHER than 4 px from F8, with q2 cost <= 1.1 c8 + .002 -> bit 8
;         (only those alternatives are fetched: the only ones that can set the bit)
; -> WHY (bits 2, 4, 8; tge adds bit 1), C8, E8 = 0 (tge writes it where F8 >= 4 px) in the A3 state.
; table: +0x60 S#, +0x100 V#F cur, +0x120 V#misc, +0x1C0 / +0x1E0 T#L2 slots (B: r, A: r ^ 1), +0x2C0 flags (bit 1 r, bit 2
;        fM_prev valid), +0x2D0 V#ORD (order map), +0x2E0 V#A3 (CTEX in at 0x48000, fM_prev = FMP[r ^ 1] at 0x88000 + ...)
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

; order(v) at cell (cx, cy): +1 v is the block's front layer, -1 its back layer, 0 none (ns.py EPO.order)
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

; 'q2' point p (x = p & 1, y = p >> 1) of candidate v at cell (cx, cy): min(mean_c |A(L1 (4 cx + v.x / 4) + 1 + 2x) -
; B(L1 (4 cx - v.x / 4) + 1 + 2x)|, .15), L2 sampled at L1 / 2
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

; fM_prev at cell (cx, cy) (V#A3 FMP[r ^ 1])
define internal <2 x float> @pfm(<4 x i32> %va3, i32 %flags, i32 %cx, i32 %cy) alwaysinline {
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %rp = xor i32 %r, 1
  %sb = mul i32 %rp, 262144                          ; 0x40000
  %base = add i32 %sb, 557056                        ; 0x88000
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c8 = shl i32 %c, 3
  %o = add i32 %base, %c8
  %v = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %va3, i32 %o, i32 0, i32 0)
  ret <2 x float> %v
}

; trigger candidate j of cell (cx, cy): 0 F8, 1..4 F8 at (x + 2), (x - 2), (y + 2), (y - 2) (clamped to 240 x 135),
; 5 fM_prev, 6 the camera
define internal <2 x float> @tcand(<4 x i32> %vf, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %cx, i32 %cy, i32 %j) alwaysinline {
entry:
  %is0 = icmp eq i32 %j, 0
  %lt5 = icmp ult i32 %j, 5
  %is5 = icmp eq i32 %j, 5
  br i1 %lt5, label %f8, label %n5
f8:
  %jm = sub i32 %j, 1
  %jh = lshr i32 %jm, 1                              ; 0: along x, 1: along y
  %jn = and i32 %jm, 1                               ; 0: +2, 1: -2
  %s2 = select i1 %is0, i32 0, i32 2
  %sn = sub i32 0, %s2
  %isn = icmp ne i32 %jn, 0
  %sd = select i1 %isn, i32 %sn, i32 %s2
  %isy = icmp ne i32 %jh, 0
  %dx = select i1 %isy, i32 0, i32 %sd
  %dy = select i1 %isy, i32 %sd, i32 0
  %x0 = add i32 %cx, %dx
  %y0 = add i32 %cy, %dy
  %x1 = call i32 @llvm.smax.i32(i32 %x0, i32 0)
  %x = call i32 @llvm.smin.i32(i32 %x1, i32 239)
  %y1 = call i32 @llvm.smax.i32(i32 %y0, i32 0)
  %y = call i32 @llvm.smin.i32(i32 %y1, i32 134)
  %v = call <2 x float> @subv(<4 x i32> %vf, i32 %x, i32 %y)
  br label %done
n5:
  br i1 %is5, label %pf, label %done
pf:
  %p = call <2 x float> @pfm(<4 x i32> %va3, i32 %flags, i32 %cx, i32 %cy)
  br label %done
done:
  %r = phi <2 x float> [ %v, %f8 ], [ %p, %pf ], [ %cam, %n5 ]
  ret <2 x float> %r
}


; the q2 cost of v at cell (cx, cy): the 4 point costs summed in point order, / 4
define internal float @q2cost(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy) alwaysinline {
  %d0 = call float @q2pt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 0)
  %d1 = call float @q2pt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 1)
  %d2 = call float @q2pt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 2)
  %d3 = call float @q2pt(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy, i32 3)
  %s1 = fadd float %d0, %d1
  %s2 = fadd float %s1, %d2
  %s3 = fadd float %s2, %d3
  %c = fmul float %s3, 0.25
  ret float %c
}

; the trigger of cell (cx, cy) -> WHY / C8 / E8
define internal void @tcell(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %va3, <4 x i32> %vor, i32 %flags,
                            <2 x float> %cam, i32 %cx, i32 %cy) alwaysinline {
entry:
  %F8 = call <2 x float> @subv(<4 x i32> %vf, i32 %cx, i32 %cy)
  %fx = extractelement <2 x float> %F8, i32 0
  %fy = extractelement <2 x float> %F8, i32 1
  %c8 = call float @q2cost(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %fx, float %fy)
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c4 = shl i32 %c, 2
  %oct = add i32 %c4, 294912                         ; 0x48000 CTEX
  %ctex = call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> %va3, i32 %oct, i32 0, i32 0)
  %tex = fcmp oge float %ctex, 0x3F789374C0000000 ; .006
  %pv0 = lshr i32 %flags, 2
  %pv = and i32 %pv0, 1
  %c81 = fmul float %c8, 0x3FF19999A0000000 ; 1.1
  %lim = fadd float %c81, 0x3F60624DE0000000 ; .002
  br i1 %tex, label %t1, label %fin
t1:
  %ord = call float @order(<4 x i32> %vor, i32 %cx, i32 %cy, float %fx, float %fy)
  %back = fcmp olt float %ord, 0.0
  br label %l
l:
  %j = phi i32 [ 1, %t1 ], [ %j1, %nx ]
  %am = phi i1 [ false, %t1 ], [ %amn, %nx ]
  %use5 = icmp ne i32 %pv, 0
  %is5 = icmp eq i32 %j, 5
  %np5 = xor i1 %use5, true
  %skip = and i1 %is5, %np5
  br i1 %skip, label %nx, label %ev2
ev2:
  %v = call <2 x float> @tcand(<4 x i32> %vf, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %cx, i32 %cy, i32 %j)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %dx = fsub float %vx, %fx
  %dy = fsub float %vy, %fy
  %dd = call float @hyp(float %dx, float %dy)
  %far = fcmp ogt float %dd, 4.0
  br i1 %far, label %cst, label %nx
cst:
  %ca = call float @q2cost(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, i32 %cx, i32 %cy, float %vx, float %vy)
  %le = fcmp ole float %ca, %lim
  %a2 = or i1 %am, %le
  br label %nx
nx:
  %amn = phi i1 [ %am, %l ], [ %am, %ev2 ], [ %a2, %cst ]
  %j1 = add i32 %j, 1
  %more = icmp ult i32 %j1, 7
  br i1 %more, label %l, label %fin, !llvm.loop !1
fin:
  %amb = phi i1 [ false, %entry ], [ %amn, %nx ]
  %bk = phi i1 [ false, %entry ], [ %back, %nx ]
  %b4 = fcmp ogt float %c8, 0x3FAEB851E0000000 ; .06
  %w2z = zext i1 %bk to i32
  %w2 = shl i32 %w2z, 1
  %w4z = zext i1 %b4 to i32
  %w4 = shl i32 %w4z, 2
  %w8z = zext i1 %amb to i32
  %w8 = shl i32 %w8z, 3
  %w24 = or i32 %w2, %w4
  %why = or i32 %w24, %w8
  call void @llvm.amdgcn.raw.buffer.store.i8(i32 %why, <4 x i32> %va3, i32 %c, i32 0, i32 0)
  %oc8 = add i32 %c4, 32768                          ; 0x8000 C8
  call void @llvm.amdgcn.raw.buffer.store.f32(float %c8, <4 x i32> %va3, i32 %oc8, i32 0, i32 0)
  %oe8 = add i32 %c4, 163840                         ; 0x28000 E8
  call void @llvm.amdgcn.raw.buffer.store.f32(float 0.0, <4 x i32> %va3, i32 %oe8, i32 0, i32 0)
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %cx = add i32 %gx8, %lx
  %cy = add i32 %gy8, %ly
  %in = icmp ult i32 %cy, 135
  br i1 %in, label %go, label %exit
go:
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pvf = getelementptr i8, ptr addrspace(4) %tbl, i64 256
  %vf = load <4 x i32>, ptr addrspace(4) %pvf, align 16, !invariant.load !0
  %pmi = getelementptr i8, ptr addrspace(4) %tbl, i64 288
  %vmi = load <4 x i32>, ptr addrspace(4) %pmi, align 16, !invariant.load !0
  %pl0 = getelementptr i8, ptr addrspace(4) %tbl, i64 448
  %l0 = load <8 x i32>, ptr addrspace(4) %pl0, align 32, !invariant.load !0
  %pl1 = getelementptr i8, ptr addrspace(4) %tbl, i64 480
  %l1 = load <8 x i32>, ptr addrspace(4) %pl1, align 32, !invariant.load !0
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
  call void @tcell(<8 x i32> %ta, <8 x i32> %tb, <4 x i32> %sm, <4 x i32> %vf, <4 x i32> %va3, <4 x i32> %vor, i32 %flags, <2 x float> %cam, i32 %cx, i32 %cy)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
