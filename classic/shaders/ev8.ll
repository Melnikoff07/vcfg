; user_sgprs=2
; tgid_y=1
; ORDGPU A2 (2.36 canvas tier only, c236tr "ordA" / "ord"): neighbour-layer occlusion events of ns.py EPO.run
; (nb_events, ev_own) and their bins (ord_bins). At an inconsistent textured cell c of grid g (ok8's bits 0 / 1), for
; each of the 12 neighbours n (|dy| + |dx| <= 2, in the model's order, edge-clamped) with ok[n], vector v and cost
; C[n] < the best so far: cost_c(v) > .03 (the cell's 2x2 L3 window, as ep8, + .05 off-image), the landing cell
; L = c + s v of the other grid (s = -1 for fA, +1 for fB) is ok with vector w, |w - v| > 2 tol(v) and |f(c) - w| > tol(w)
; -> event (front w, back v) of that neighbour (the last such neighbour in order wins, as the model's running min).
; An event is placed at 3 points along the back layer's path, p = c + s v x {0, .5, 1}, block (trunc(p / 16), clipped),
; and added there with integer atomics (fixed point, exact for the model's integer vectors): channel k at
; V#ORD + (k x 8160 + block) x 4: n, 16 f.x, 16 f.y, 16 b.x, 16 b.y, |f|^2, |b|^2, 16 d.x, 16 d.y, 256 |d| (d = f - b).
; el3 zeroed the bins this frame. One thread per cell, 255 x 1 groups (A grid, then B grid).
; table: +0x60 S#, +0x260 / +0x280 T#L3 slots, +0x2B0 V#EP (F1 / C1), +0x2C0 flags (bit 1 r), +0x2D0 V#ORD (bins at 0,
;        cell bytes at 0x50000)
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.floor.f32(float)
declare float @llvm.trunc.f32(float)
declare float @llvm.rint.f32(float)
declare float @llvm.sqrt.f32(float)

define internal <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v) alwaysinline {
  %r = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %u, float %v, <8 x i32> %t, <4 x i32> %sm, i1 false, i32 0, i32 0)
  ret <4 x float> %r
}

define internal float @hyp(float %x, float %y) alwaysinline {
  %xx = fmul float %x, %x
  %yy = fmul float %y, %y
  %ss = fadd float %xx, %yy
  %h = call float @llvm.sqrt.f32(float %ss)       ; sum of squares >= 0
  ret float %h
}

; tol(v) = max(2, .15 |v|)
define internal float @tolv(float %x, float %y) alwaysinline {
  %n = call float @hyp(float %x, float %y)
  %t = fmul float %n, 0x3FC3333340000000 ; .15
  %r = call float @llvm.maxnum.f32(float %t, float 2.0)
  ret float %r
}

; floor(p / 16) clipped to [0, n - 1] (trunc and floor agree after the clip)
define internal i32 @cl16(float %p, float %nm1) alwaysinline {
  %s = fmul float %p, 0x3FB0000000000000
  %f = call float @llvm.floor.f32(float %s)
  %a = call float @llvm.maxnum.f32(float %f, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float %nm1)
  %i = fptosi float %b to i32
  ret i32 %i
}

define internal <2 x float> @ldF(<4 x i32> %vep, i32 %g, i32 %c) alwaysinline {
  %g2 = shl i32 %g, 1
  %b = add i32 %g2, 1                                ; F1 of grid g
  %bo = mul i32 %b, 65280
  %c8 = shl i32 %c, 3
  %o = add i32 %bo, %c8
  %v = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vep, i32 %o, i32 0, i32 0)
  ret <2 x float> %v
}
define internal float @ldC(<4 x i32> %vep, i32 %g, i32 %c) alwaysinline {
  %g2 = shl i32 %g, 1
  %b = add i32 %g2, 1
  %bo0 = mul i32 %b, 32640
  %bo = add i32 %bo0, 261120
  %c4 = shl i32 %c, 2
  %o = add i32 %bo, %c4
  %v = call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> %vep, i32 %o, i32 0, i32 0)
  ret float %v
}
define internal i32 @ldK(<4 x i32> %vor, i32 %g, i32 %c) alwaysinline {
  %gb = mul i32 %g, 8160
  %i = add i32 %gb, %c
  %o = add i32 %i, 327680
  %v = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %vor, i32 %o, i32 0, i32 0)
  ret i32 %v
}

; point cost: min(mean_c |T((2 cx + fs v.x) + px + .5, ...) - P|, .15) (ep8's @ptd)
define internal float @ptd(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P, i32 %cx, i32 %cy, i32 %px, i32 %py, float %fs, float %vx, float %vy) alwaysinline {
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

; the cell's cost of v: (d0 + d1 + d2 + d3) / 4 + .05 off-image (ep8's @csum + @score)
define internal float @ccost(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P0, <4 x float> %P1, <4 x float> %P2, <4 x float> %P3,
                             i32 %cx, i32 %cy, float %fs, float %vx, float %vy) alwaysinline {
  %d0 = call float @ptd(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P0, i32 %cx, i32 %cy, i32 0, i32 0, float %fs, float %vx, float %vy)
  %d1 = call float @ptd(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P1, i32 %cx, i32 %cy, i32 1, i32 0, float %fs, float %vx, float %vy)
  %d2 = call float @ptd(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P2, i32 %cx, i32 %cy, i32 0, i32 1, float %fs, float %vx, float %vy)
  %d3 = call float @ptd(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P3, i32 %cx, i32 %cy, i32 1, i32 1, float %fs, float %vx, float %vy)
  %s1 = fadd float %d0, %d1
  %s2 = fadd float %s1, %d2
  %s3 = fadd float %s2, %d3
  %c = fmul float %s3, 0.25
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

define internal <4 x float> @tx(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy, i32 %px, i32 %py) alwaysinline {
  %x2 = shl i32 %cx, 1
  %y2 = shl i32 %cy, 1
  %x = add i32 %x2, %px
  %y = add i32 %y2, %py
  %xf = sitofp i32 %x to float
  %yf = sitofp i32 %y to float
  %u = fadd float %xf, 0.5
  %v = fadd float %yf, 0.5
  %r = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v)
  ret <4 x float> %r
}

define internal void @addb(<4 x i32> %vor, i32 %k, i32 %blk, i32 %v) alwaysinline {
  %kb = mul i32 %k, 8160
  %i = add i32 %kb, %blk
  %o = shl i32 %i, 2
  %r = call i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32 %v, <4 x i32> %vor, i32 %o, i32 0, i32 0)
  ret void
}

define internal i32 @fx16(float %v) alwaysinline {
  %s = fmul float %v, 16.0
  %r = call float @llvm.rint.f32(float %s)
  %i = fptosi float %r to i32
  ret i32 %i
}

; one event point: path fraction fr of back layer (bx, by) from the cell centre (xc, yc) along s
define internal void @place(<4 x i32> %vor, float %xc, float %yc, float %sg, float %fr, float %wx, float %wy, float %bx, float %by) alwaysinline {
  %sbx = fmul float %sg, %bx
  %sby = fmul float %sg, %by
  %tx = fmul float %sbx, %fr
  %ty = fmul float %sby, %fr
  %px = fadd float %xc, %tx
  %py = fadd float %yc, %ty
  %ix = call i32 @cl16(float %px, float 119.0)
  %iy = call i32 @cl16(float %py, float 67.0)
  %br = mul i32 %iy, 120
  %blk = add i32 %br, %ix
  call void @addb(<4 x i32> %vor, i32 0, i32 %blk, i32 1)
  %f1 = call i32 @fx16(float %wx)
  call void @addb(<4 x i32> %vor, i32 1, i32 %blk, i32 %f1)
  %f2 = call i32 @fx16(float %wy)
  call void @addb(<4 x i32> %vor, i32 2, i32 %blk, i32 %f2)
  %f3 = call i32 @fx16(float %bx)
  call void @addb(<4 x i32> %vor, i32 3, i32 %blk, i32 %f3)
  %f4 = call i32 @fx16(float %by)
  call void @addb(<4 x i32> %vor, i32 4, i32 %blk, i32 %f4)
  %wxx = fmul float %wx, %wx
  %wyy = fmul float %wy, %wy
  %ff = fadd float %wxx, %wyy
  %ffr = call float @llvm.rint.f32(float %ff)
  %f5 = fptosi float %ffr to i32
  call void @addb(<4 x i32> %vor, i32 5, i32 %blk, i32 %f5)
  %bxx = fmul float %bx, %bx
  %byy = fmul float %by, %by
  %bb = fadd float %bxx, %byy
  %bbr = call float @llvm.rint.f32(float %bb)
  %f6 = fptosi float %bbr to i32
  call void @addb(<4 x i32> %vor, i32 6, i32 %blk, i32 %f6)
  %dx = fsub float %wx, %bx
  %dy = fsub float %wy, %by
  %f7 = call i32 @fx16(float %dx)
  call void @addb(<4 x i32> %vor, i32 7, i32 %blk, i32 %f7)
  %f8 = call i32 @fx16(float %dy)
  call void @addb(<4 x i32> %vor, i32 8, i32 %blk, i32 %f8)
  %dn = call float @hyp(float %dx, float %dy)
  %dn2 = fmul float %dn, 256.0
  %dnr = call float @llvm.rint.f32(float %dn2)
  %f9 = fptosi float %dnr to i32
  call void @addb(<4 x i32> %vor, i32 9, i32 %blk, i32 %f9)
  ret void
}

; the event of cell c of grid g -> ((front wx, wy, back vx, vy), found)
define internal { <4 x float>, i32 } @evcell(<8 x i32> %t0, <8 x i32> %t1, <4 x i32> %sm, <4 x i32> %vep, <4 x i32> %vor, i32 %flags,
                                    i32 %g, i32 %c) alwaysinline {
entry:
  %kc = call i32 @ldK(<4 x i32> %vor, i32 %g, i32 %c)
  %cand0 = and i32 %kc, 3
  %cand = icmp eq i32 %cand0, 2                      ; not consistent, textured
  br i1 %cand, label %setup, label %none
setup:
  %cy = udiv i32 %c, 120
  %cr = mul i32 %cy, 120
  %cx = sub i32 %c, %cr
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %ss0 = xor i32 %r, 1
  %ss = xor i32 %ss0, %g
  %s1 = icmp ne i32 %ss, 0
  %ts = select i1 %s1, <8 x i32> %t1, <8 x i32> %t0
  %tt = select i1 %s1, <8 x i32> %t0, <8 x i32> %t1
  %isb = icmp ne i32 %g, 0
  %fs = select i1 %isb, float 0.125, float -0.125
  %sg = select i1 %isb, float 1.0, float -1.0
  %go = xor i32 %g, 1
  %P0 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 0, i32 0)
  %P1 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 1, i32 0)
  %P2 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 0, i32 1)
  %P3 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 1, i32 1)
  %f = call <2 x float> @ldF(<4 x i32> %vep, i32 %g, i32 %c)
  %fx = extractelement <2 x float> %f, i32 0
  %fy = extractelement <2 x float> %f, i32 1
  %x16 = shl i32 %cx, 4
  %y16 = shl i32 %cy, 4
  %xci = add i32 %x16, 8
  %yci = add i32 %y16, 8
  %xc = sitofp i32 %xci to float
  %yc = sitofp i32 %yci to float
  br label %loop
loop:
  %i = phi i32 [ 0, %setup ], [ %i1, %next ]
  %bc = phi float [ 0x7FF0000000000000, %setup ], [ %bcn, %next ]
  %ev = phi <4 x float> [ zeroinitializer, %setup ], [ %evn, %next ]
  %fd = phi i32 [ 0, %setup ], [ %fdn, %next ]
  %i3 = mul i32 %i, 3
  %i64 = zext i32 %i3 to i64
  %dyp = lshr i64 38038741576, %i64                  ; dy + 2 of the 12 neighbours, 3 bits each
  %dxp = lshr i64 20695516810, %i64
  %dy7 = and i64 %dyp, 7
  %dx7 = and i64 %dxp, 7
  %dy2 = trunc i64 %dy7 to i32
  %dx2 = trunc i64 %dx7 to i32
  %dy = sub i32 %dy2, 2
  %dx = sub i32 %dx2, 2
  %ny0 = add i32 %cy, %dy
  %nx0 = add i32 %cx, %dx
  %ny1 = call i32 @llvm.smax.i32(i32 %ny0, i32 0)
  %ny = call i32 @llvm.smin.i32(i32 %ny1, i32 67)
  %nx1 = call i32 @llvm.smax.i32(i32 %nx0, i32 0)
  %nx = call i32 @llvm.smin.i32(i32 %nx1, i32 119)
  %nr = mul i32 %ny, 120
  %n = add i32 %nr, %nx
  %kn = call i32 @ldK(<4 x i32> %vor, i32 %g, i32 %n)
  %okn0 = and i32 %kn, 4
  %okn = icmp ne i32 %okn0, 0
  %cn = call float @ldC(<4 x i32> %vep, i32 %g, i32 %n)
  %lt = fcmp olt float %cn, %bc
  %pre = and i1 %okn, %lt
  br i1 %pre, label %test, label %next
test:
  %v = call <2 x float> @ldF(<4 x i32> %vep, i32 %g, i32 %n)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %cc = call float @ccost(<8 x i32> %tt, <4 x i32> %sm, <4 x float> %P0, <4 x float> %P1, <4 x float> %P2, <4 x float> %P3,
                          i32 %cx, i32 %cy, float %fs, float %vx, float %vy)
  %occ = fcmp ogt float %cc, 0x3F9EB851E0000000 ; .03
  %svx = fmul float %sg, %vx
  %svy = fmul float %sg, %vy
  %lx = fadd float %xc, %svx
  %ly = fadd float %yc, %svy
  %lix = call i32 @cl16(float %lx, float 119.0)
  %liy = call i32 @cl16(float %ly, float 67.0)
  %lr = mul i32 %liy, 120
  %li = add i32 %lr, %lix
  %w = call <2 x float> @ldF(<4 x i32> %vep, i32 %go, i32 %li)
  %kw = call i32 @ldK(<4 x i32> %vor, i32 %go, i32 %li)
  %wok0 = and i32 %kw, 4
  %wok = icmp ne i32 %wok0, 0
  %wx = extractelement <2 x float> %w, i32 0
  %wy = extractelement <2 x float> %w, i32 1
  %dwx = fsub float %wx, %vx
  %dwy = fsub float %wy, %vy
  %dwv = call float @hyp(float %dwx, float %dwy)
  %tv = call float @tolv(float %vx, float %vy)
  %tv2 = fmul float %tv, 2.0
  %far = fcmp ogt float %dwv, %tv2
  %dfx = fsub float %fx, %wx
  %dfy = fsub float %fy, %wy
  %dfw = call float @hyp(float %dfx, float %dfy)
  %tw = call float @tolv(float %wx, float %wy)
  %own = fcmp ogt float %dfw, %tw
  %e0 = and i1 %occ, %wok
  %e1 = and i1 %e0, %far
  %e = and i1 %e1, %own
  %ne0 = insertelement <4 x float> undef, float %wx, i32 0
  %ne1 = insertelement <4 x float> %ne0, float %wy, i32 1
  %ne2 = insertelement <4 x float> %ne1, float %vx, i32 2
  %ne3 = insertelement <4 x float> %ne2, float %vy, i32 3
  %evt = select i1 %e, <4 x float> %ne3, <4 x float> %ev
  %bct = select i1 %e, float %cn, float %bc
  %fdt = select i1 %e, i32 1, i32 %fd
  br label %next
next:
  %evn = phi <4 x float> [ %ev, %loop ], [ %evt, %test ]
  %bcn = phi float [ %bc, %loop ], [ %bct, %test ]
  %fdn = phi i32 [ %fd, %loop ], [ %fdt, %test ]
  %i1 = add i32 %i, 1
  %more = icmp ult i32 %i1, 12
  br i1 %more, label %loop, label %done, !llvm.loop !1
done:
  %r0v = insertvalue { <4 x float>, i32 } undef, <4 x float> %evn, 0
  %r1v = insertvalue { <4 x float>, i32 } %r0v, i32 %fdn, 1
  ret { <4 x float>, i32 } %r1v
none:
  ret { <4 x float>, i32 } zeroinitializer
}

; the 3 path points of an event of cell c of grid g
define internal void @evplace(<4 x i32> %vor, i32 %g, i32 %c, <4 x float> %ev) alwaysinline {
  %cy = udiv i32 %c, 120
  %cr = mul i32 %cy, 120
  %cx = sub i32 %c, %cr
  %x16 = shl i32 %cx, 4
  %y16 = shl i32 %cy, 4
  %xci = add i32 %x16, 8
  %yci = add i32 %y16, 8
  %xc = sitofp i32 %xci to float
  %yc = sitofp i32 %yci to float
  %isb = icmp ne i32 %g, 0
  %sg = select i1 %isb, float 1.0, float -1.0
  %wx = extractelement <4 x float> %ev, i32 0
  %wy = extractelement <4 x float> %ev, i32 1
  %bx = extractelement <4 x float> %ev, i32 2
  %by = extractelement <4 x float> %ev, i32 3
  call void @place(<4 x i32> %vor, float %xc, float %yc, float %sg, float 0.0, float %wx, float %wy, float %bx, float %by)
  call void @place(<4 x i32> %vor, float %xc, float %yc, float %sg, float 0.5, float %wx, float %wy, float %bx, float %by)
  call void @place(<4 x i32> %vor, float %xc, float %yc, float %sg, float 1.0, float %wx, float %wy, float %bx, float %by)
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %g64 = shl i32 %gx, 6
  %t = add i32 %g64, %tid
  %in = icmp ult i32 %t, 16320
  br i1 %in, label %work, label %exit
work:
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pt0 = getelementptr i8, ptr addrspace(4) %tbl, i64 608
  %t0 = load <8 x i32>, ptr addrspace(4) %pt0, align 32, !invariant.load !0
  %pt1 = getelementptr i8, ptr addrspace(4) %tbl, i64 640
  %t1 = load <8 x i32>, ptr addrspace(4) %pt1, align 32, !invariant.load !0
  %pep = getelementptr i8, ptr addrspace(4) %tbl, i64 688
  %vep = load <4 x i32>, ptr addrspace(4) %pep, align 16, !invariant.load !0
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 704
  %flags = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %por = getelementptr i8, ptr addrspace(4) %tbl, i64 720
  %vor = load <4 x i32>, ptr addrspace(4) %por, align 16, !invariant.load !0
  %isb = icmp uge i32 %t, 8160
  %g = zext i1 %isb to i32
  %tb = sub i32 %t, 8160
  %c = select i1 %isb, i32 %tb, i32 %t
  %er = call { <4 x float>, i32 } @evcell(<8 x i32> %t0, <8 x i32> %t1, <4 x i32> %sm, <4 x i32> %vep, <4 x i32> %vor, i32 %flags,
                                         i32 %g, i32 %c)
  %ev = extractvalue { <4 x float>, i32 } %er, 0
  %fd = extractvalue { <4 x float>, i32 } %er, 1
  %has = icmp ne i32 %fd, 0
  br i1 %has, label %pl, label %exit
pl:
  call void @evplace(<4 x i32> %vor, i32 %g, i32 %c, <4 x float> %ev)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
