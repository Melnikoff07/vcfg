; user_sgprs=2
; tgid_y=1
; ORDGPU A2 (2.36 canvas tier only, c236tr "ordA" / "ord"): per endpoint cell of both grids (ns.py EPO.run after pm):
;   cons = |f_other(landing) - f| <= tol(f) (landing = the cell of the other grid at c + s f, s = -1 for fA, +1 for fB,
;          nearest cell, clipped; tol(v) = max(2, .15 |v|)),
;   tex  = mean over the 3 channels and the cell's 2x2 L3 texels of |P - mean_points(P)| (the source image),
;   ok   = cons & cost <= .03 (good_c) & tex >= .008 (t_tex)
; -> one byte per cell (bit 0 cons, bit 1 tex >= .008, bit 2 ok) at V#ORD + 0x50000 + g x 8160 + c.
; One thread per cell, 255 x 1 groups (16,320 cells: A grid, then B grid).
; table: +0x60 S#, +0x260 / +0x280 T#L3 slots, +0x2B0 V#EP (F1 / C1 = the final fields), +0x2C0 flags (bit 1 r), +0x2D0 V#ORD
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i8(i32, <4 x i32>, i32, i32, i32 immarg)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.floor.f32(float)
declare float @llvm.sqrt.f32(float)

define internal <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v) alwaysinline {
  %r = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %u, float %v, <8 x i32> %t, <4 x i32> %sm, i1 false, i32 0, i32 0)
  ret <4 x float> %r
}

; |(x, y)|
define internal float @hyp(float %x, float %y) alwaysinline {
  %xx = fmul float %x, %x
  %yy = fmul float %y, %y
  %ss = fadd float %xx, %yy
  %h = call float @llvm.sqrt.f32(float %ss)       ; sum of squares >= 0
  ret float %h
}

; the cell of a full-res position on the 120 x 68 grid (floor(p / 16), clipped) -> y * 120 + x
define internal i32 @cellat(float %x, float %y) alwaysinline {
  %xs = fmul float %x, 0x3FB0000000000000 ; / 16
  %ys = fmul float %y, 0x3FB0000000000000
  %fx = call float @llvm.floor.f32(float %xs)
  %fy = call float @llvm.floor.f32(float %ys)
  %cx0 = call float @llvm.maxnum.f32(float %fx, float 0.0)
  %cx1 = call float @llvm.minnum.f32(float %cx0, float 119.0)
  %cy0 = call float @llvm.maxnum.f32(float %fy, float 0.0)
  %cy1 = call float @llvm.minnum.f32(float %cy0, float 67.0)
  %ix = fptosi float %cx1 to i32
  %iy = fptosi float %cy1 to i32
  %r = mul i32 %iy, 120
  %i = add i32 %r, %ix
  ret i32 %i
}

; the L3 texel (2 cx + px, 2 cy + py) of texture %t (the bottom row clamps)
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

define internal float @sum3abs(<4 x float> %d) alwaysinline {
  %d0 = extractelement <4 x float> %d, i32 0
  %d1 = extractelement <4 x float> %d, i32 1
  %d2 = extractelement <4 x float> %d, i32 2
  %a0 = call float @llvm.fabs.f32(float %d0)
  %a1 = call float @llvm.fabs.f32(float %d1)
  %a2 = call float @llvm.fabs.f32(float %d2)
  %s0 = fadd float %a0, %a1
  %s1 = fadd float %s0, %a2
  ret float %s1
}

; the cell's texture: mean over channels and points of |P - mean(P)|
define internal float @tex(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy) alwaysinline {
  %p0 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 0, i32 0)
  %p1 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 1, i32 0)
  %p2 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 0, i32 1)
  %p3 = call <4 x float> @tx(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy, i32 1, i32 1)
  %s01 = fadd <4 x float> %p0, %p1
  %s012 = fadd <4 x float> %s01, %p2
  %s = fadd <4 x float> %s012, %p3
  %m = fmul <4 x float> %s, <float 0.25, float 0.25, float 0.25, float 0.25>
  %e0 = fsub <4 x float> %p0, %m
  %e1 = fsub <4 x float> %p1, %m
  %e2 = fsub <4 x float> %p2, %m
  %e3 = fsub <4 x float> %p3, %m
  %a0 = call float @sum3abs(<4 x float> %e0)
  %a1 = call float @sum3abs(<4 x float> %e1)
  %a2 = call float @sum3abs(<4 x float> %e2)
  %a3 = call float @sum3abs(<4 x float> %e3)
  %b01 = fadd float %a0, %a1
  %b012 = fadd float %b01, %a2
  %b = fadd float %b012, %a3
  %r = fmul float %b, 0x3FB5555560000000 ; 1/12
  ret float %r
}

; the flags byte of cell c of grid g
define internal i32 @okcell(<8 x i32> %t0, <8 x i32> %t1, <4 x i32> %sm, <4 x i32> %vep, i32 %flags, i32 %g, i32 %c) alwaysinline {
  %cy = udiv i32 %c, 120
  %cr = mul i32 %cy, 120
  %cx = sub i32 %c, %cr
  %g2 = shl i32 %g, 1
  %fb0 = add i32 %g2, 1                              ; F1 of grid g
  %fbo = mul i32 %fb0, 65280
  %c8 = shl i32 %c, 3
  %fo = add i32 %fbo, %c8
  %f = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vep, i32 %fo, i32 0, i32 0)
  %cbo0 = mul i32 %fb0, 32640
  %cbo = add i32 %cbo0, 261120
  %c4 = shl i32 %c, 2
  %co = add i32 %cbo, %c4
  %cost = call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> %vep, i32 %co, i32 0, i32 0)
  %fx = extractelement <2 x float> %f, i32 0
  %fy = extractelement <2 x float> %f, i32 1
  ; landing on the other grid: c - f (fA) / c + f (fB)
  %isb = icmp ne i32 %g, 0
  %sg = select i1 %isb, float 1.0, float -1.0
  %sx = fmul float %sg, %fx
  %sy = fmul float %sg, %fy
  %x16 = shl i32 %cx, 4
  %y16 = shl i32 %cy, 4
  %xc = add i32 %x16, 8
  %yc = add i32 %y16, 8
  %xcf = sitofp i32 %xc to float
  %ycf = sitofp i32 %yc to float
  %lx = fadd float %xcf, %sx
  %ly = fadd float %ycf, %sy
  %li = call i32 @cellat(float %lx, float %ly)
  %go = xor i32 %g, 1
  %go2 = shl i32 %go, 1
  %fbl0 = add i32 %go2, 1
  %fbl = mul i32 %fbl0, 65280
  %l8 = shl i32 %li, 3
  %lo = add i32 %fbl, %l8
  %l = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vep, i32 %lo, i32 0, i32 0)
  %lx2 = extractelement <2 x float> %l, i32 0
  %ly2 = extractelement <2 x float> %l, i32 1
  %dx = fsub float %lx2, %fx
  %dy = fsub float %ly2, %fy
  %dd = call float @hyp(float %dx, float %dy)
  %nf = call float @hyp(float %fx, float %fy)
  %tr = fmul float %nf, 0x3FC3333340000000 ; .15
  %tol = call float @llvm.maxnum.f32(float %tr, float 2.0)
  %cons = fcmp ole float %dd, %tol
  ; the source image of the grid: A (slot r ^ 1) for g 0, B (slot r) for g 1
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %ss0 = xor i32 %r, 1
  %ss = xor i32 %ss0, %g
  %s1 = icmp ne i32 %ss, 0
  %ts = select i1 %s1, <8 x i32> %t1, <8 x i32> %t0
  %tv = call float @tex(<8 x i32> %ts, <4 x i32> %sm, i32 %cx, i32 %cy)
  %tex = fcmp oge float %tv, 0x3F80624DE0000000 ; .008
  %good = fcmp ole float %cost, 0x3F9EB851E0000000 ; .03
  %ok0 = and i1 %cons, %tex
  %ok = and i1 %ok0, %good
  %b0 = zext i1 %cons to i32
  %b1z = zext i1 %tex to i32
  %b1 = shl i32 %b1z, 1
  %b2z = zext i1 %ok to i32
  %b2 = shl i32 %b2z, 2
  %b01 = or i32 %b0, %b1
  %b = or i32 %b01, %b2
  ret i32 %b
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
  %b = call i32 @okcell(<8 x i32> %t0, <8 x i32> %t1, <4 x i32> %sm, <4 x i32> %vep, i32 %flags, i32 %g, i32 %c)
  %o = add i32 %t, 327680                            ; 0x50000 + g x 8160 + c
  call void @llvm.amdgcn.raw.buffer.store.i8(i32 %b, <4 x i32> %vor, i32 %o, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
