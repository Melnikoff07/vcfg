; user_sgprs=2
; tgid_y=1
; ORDGPU A3c (2.36 canvas tier only, c236tr "ord"): ORDSEL's 'edit 4' packing (newsearch/ns.py pack with Fold): per 16 px
; F block whose 4 quadrants of fM (FMP[r]; the image's last row 135 takes row 134) differ from F8 by > .01 somewhere
; (rows < 135), the block is re-encoded from fM: 2-means of the 4 quadrant vectors (seeds q0 and the farthest, 2 rounds),
; split if the group means differ by > max(2, .125 max |q|); the secondary group = the one nearest 2.36's old split
; vector where the old block was split, else the front group (order of each quadrant; row 135 counts 0), else the
; minority, else the one farther from the camera; secondary rint(v / 2) in 8 bits (|.| <= 254, else no split);
; primary = group mean (float), low 12 / 8 bits = the split, the 4-bit mask; an unsplit block = the quadrant mean with
; the 4 low x bits cleared. Written in place into F cur (V#F +0x100), which tr8, phase8 / warp8t and the next pair's
; me1 then read; an unchanged block exits before the order lookups and the 2-means. Nothing is written on a fade frame (misc dword 7: me1 zeroed the field; the model zeroes ORDSEL's F).
; One thread per block, 128 x 1 groups.
; table: +0x100 V#F cur, +0x120 V#misc, +0x2C0 flags (bit 1 r), +0x2D0 V#ORD, +0x2E0 V#A3
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32>, i32, i32, i32 immarg)
declare float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2f32(<2 x float>, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.f32(float, <4 x i32>, i32, i32, i32 immarg)
declare float @llvm.rint.f32(float)
declare void @llvm.amdgcn.s.barrier()
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.floor.f32(float)
declare float @llvm.sqrt.f32(float)
declare void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32>, <4 x i32>, i32, i32, i32 immarg)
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

define internal <2 x float> @a3v(<4 x i32> %va3, i32 %base, i32 %cx, i32 %cy) alwaysinline {
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c8 = shl i32 %c, 3
  %o = add i32 %base, %c8
  %v = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %va3, i32 %o, i32 0, i32 0)
  ret <2 x float> %v
}

define internal i32 @fmp(i32 %p) alwaysinline {
  %s = mul i32 %p, 262144
  %b = add i32 %s, 557056
  ret i32 %b
}

define internal float @vd(<2 x float> %a, <2 x float> %b) alwaysinline {
  %d = fsub <2 x float> %a, %b
  %dx = extractelement <2 x float> %d, i32 0
  %dy = extractelement <2 x float> %d, i32 1
  %h = call float @hyp(float %dx, float %dy)
  ret float %h
}


; a / n (n = 1 .. 4: the group sizes; the model divides)
define internal float @dv(float %a, float %n) alwaysinline {
  %r = fdiv float %a, %n
  ret float %r
}

; quadrant k (0 (0,0), 1 (0,1), 2 (1,0), 3 (1,1) as (dy, dx)) of block (bx, by): fM (row 135 -> 134), F8, front, valid row
define internal { <2 x float>, <2 x float>, float, i1 } @quad(<4 x i32> %vf, <4 x i32> %vor, <4 x i32> %va3, i32 %fb, i32 %bx, i32 %by, i32 %k) alwaysinline {
  %kx = and i32 %k, 1
  %ky = lshr i32 %k, 1
  %x2 = shl i32 %bx, 1
  %y2 = shl i32 %by, 1
  %cx = add i32 %x2, %kx
  %cy0 = add i32 %y2, %ky
  %in = icmp ult i32 %cy0, 135
  %cy = call i32 @llvm.smin.i32(i32 %cy0, i32 134)
  %fM = call <2 x float> @a3v(<4 x i32> %va3, i32 %fb, i32 %cx, i32 %cy)
  %F8 = call <2 x float> @subv(<4 x i32> %vf, i32 %cx, i32 %cy)
  %fr = select i1 %in, float 0.0, float 0.0               ; the front is computed later (changed blocks only)
  %s0 = insertvalue { <2 x float>, <2 x float>, float, i1 } undef, <2 x float> %fM, 0
  %s1 = insertvalue { <2 x float>, <2 x float>, float, i1 } %s0, <2 x float> %F8, 1
  %s2 = insertvalue { <2 x float>, <2 x float>, float, i1 } %s1, float %fr, 2
  %s3 = insertvalue { <2 x float>, <2 x float>, float, i1 } %s2, i1 %in, 3
  ret { <2 x float>, <2 x float>, float, i1 } %s3
}

; the mean of the quadrants in (g = 1) / out of (g = 0) the mask m, over n of them (n >= 1), or s0 when n = 0
define internal <2 x float> @gmean(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, i32 %m, i32 %g, <2 x float> %s0) alwaysinline {
  %mm = select i1 true, i32 %m, i32 0
  %inv = xor i32 %mm, 15
  %sel = icmp ne i32 %g, 0
  %w = select i1 %sel, i32 %mm, i32 %inv
  %b0 = and i32 %w, 1
  %b1z = lshr i32 %w, 1
  %b1 = and i32 %b1z, 1
  %b2z = lshr i32 %w, 2
  %b2 = and i32 %b2z, 1
  %b3 = lshr i32 %w, 3
  %t0 = icmp ne i32 %b0, 0
  %t1 = icmp ne i32 %b1, 0
  %t2 = icmp ne i32 %b2, 0
  %t3 = icmp ne i32 %b3, 0
  %a0 = select i1 %t0, <2 x float> %q0, <2 x float> zeroinitializer
  %a1 = select i1 %t1, <2 x float> %q1, <2 x float> zeroinitializer
  %a2 = select i1 %t2, <2 x float> %q2, <2 x float> zeroinitializer
  %a3 = select i1 %t3, <2 x float> %q3, <2 x float> zeroinitializer
  %s01 = fadd <2 x float> %a0, %a1
  %s012 = fadd <2 x float> %s01, %a2
  %s = fadd <2 x float> %s012, %a3
  %n01 = add i32 %b0, %b1
  %n23 = add i32 %b2, %b3
  %n = add i32 %n01, %n23
  %nz = icmp ne i32 %n, 0
  %n1 = call i32 @llvm.smax.i32(i32 %n, i32 1)
  %nf = sitofp i32 %n1 to float
  %sx = extractelement <2 x float> %s, i32 0
  %sy = extractelement <2 x float> %s, i32 1
  %mx = call float @dv(float %sx, float %nf)
  %my = call float @dv(float %sy, float %nf)
  %r0 = insertelement <2 x float> undef, float %mx, i32 0
  %r1 = insertelement <2 x float> %r0, float %my, i32 1
  %r = select i1 %nz, <2 x float> %r1, <2 x float> %s0
  ret <2 x float> %r
}

; the mask of quadrants nearer s2 than s1 (g2)
define internal i32 @near2(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, <2 x float> %s1, <2 x float> %s2) alwaysinline {
  %a0 = call float @vd(<2 x float> %q0, <2 x float> %s1)
  %b0 = call float @vd(<2 x float> %q0, <2 x float> %s2)
  %a1 = call float @vd(<2 x float> %q1, <2 x float> %s1)
  %b1 = call float @vd(<2 x float> %q1, <2 x float> %s2)
  %a2 = call float @vd(<2 x float> %q2, <2 x float> %s1)
  %b2 = call float @vd(<2 x float> %q2, <2 x float> %s2)
  %a3 = call float @vd(<2 x float> %q3, <2 x float> %s1)
  %b3 = call float @vd(<2 x float> %q3, <2 x float> %s2)
  %c0 = fcmp olt float %b0, %a0
  %c1 = fcmp olt float %b1, %a1
  %c2 = fcmp olt float %b2, %a2
  %c3 = fcmp olt float %b3, %a3
  %m0 = zext i1 %c0 to i32
  %m1z = zext i1 %c1 to i32
  %m1 = shl i32 %m1z, 1
  %m2z = zext i1 %c2 to i32
  %m2 = shl i32 %m2z, 2
  %m3z = zext i1 %c3 to i32
  %m3 = shl i32 %m3z, 3
  %m01 = or i32 %m0, %m1
  %m23 = or i32 %m2, %m3
  %m = or i32 %m01, %m23
  ret i32 %m
}

define internal float @fsum(float %f0, float %f1, float %f2, float %f3, i32 %w) alwaysinline {
  %b0 = and i32 %w, 1
  %b1z = lshr i32 %w, 1
  %b1 = and i32 %b1z, 1
  %b2z = lshr i32 %w, 2
  %b2 = and i32 %b2z, 1
  %b3 = lshr i32 %w, 3
  %t0 = icmp ne i32 %b0, 0
  %t1 = icmp ne i32 %b1, 0
  %t2 = icmp ne i32 %b2, 0
  %t3 = icmp ne i32 %b3, 0
  %a0 = select i1 %t0, float %f0, float 0.0
  %a1 = select i1 %t1, float %f1, float 0.0
  %a2 = select i1 %t2, float %f2, float 0.0
  %a3 = select i1 %t3, float %f3, float 0.0
  %s01 = fadd float %a0, %a1
  %s012 = fadd float %s01, %a2
  %s = fadd float %s012, %a3
  ret float %s
}

define internal i32 @popc4(i32 %w) alwaysinline {
  %b0 = and i32 %w, 1
  %b1z = lshr i32 %w, 1
  %b1 = and i32 %b1z, 1
  %b2z = lshr i32 %w, 2
  %b2 = and i32 %b2z, 1
  %b3 = lshr i32 %w, 3
  %n01 = add i32 %b0, %b1
  %n23 = add i32 %b2, %b3
  %n = add i32 %n01, %n23
  ret i32 %n
}

; the packed block of block t (0 .. 8159), and whether to write it
define internal { <2 x i32>, i1 } @pack(<4 x i32> %vf, <4 x i32> %vor, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %t) alwaysinline {
entry:
  %by = udiv i32 %t, 120
  %br = mul i32 %by, 120
  %bx = sub i32 %t, %br
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %fb = call i32 @fmp(i32 %r)
  %Q0 = call { <2 x float>, <2 x float>, float, i1 } @quad(<4 x i32> %vf, <4 x i32> %vor, <4 x i32> %va3, i32 %fb, i32 %bx, i32 %by, i32 0)
  %Q1 = call { <2 x float>, <2 x float>, float, i1 } @quad(<4 x i32> %vf, <4 x i32> %vor, <4 x i32> %va3, i32 %fb, i32 %bx, i32 %by, i32 1)
  %Q2 = call { <2 x float>, <2 x float>, float, i1 } @quad(<4 x i32> %vf, <4 x i32> %vor, <4 x i32> %va3, i32 %fb, i32 %bx, i32 %by, i32 2)
  %Q3 = call { <2 x float>, <2 x float>, float, i1 } @quad(<4 x i32> %vf, <4 x i32> %vor, <4 x i32> %va3, i32 %fb, i32 %bx, i32 %by, i32 3)
  %q0 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q0, 0
  %q1 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q1, 0
  %q2 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q2, 0
  %q3 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q3, 0
  %e0 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q0, 1
  %e1 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q1, 1
  %e2 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q2, 1
  %e3 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q3, 1
  %v0 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q0, 3
  %v1 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q1, 3
  %v2 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q2, 3
  %v3 = extractvalue { <2 x float>, <2 x float>, float, i1 } %Q3, 3
  ; a changed quadrant (> .01 from F8, rows < 135)?
  %d0 = call float @vd(<2 x float> %q0, <2 x float> %e0)
  %d1 = call float @vd(<2 x float> %q1, <2 x float> %e1)
  %d2 = call float @vd(<2 x float> %q2, <2 x float> %e2)
  %d3 = call float @vd(<2 x float> %q3, <2 x float> %e3)
  %c0a = fcmp ogt float %d0, 0x3F847AE140000000 ; .01
  %c1a = fcmp ogt float %d1, 0x3F847AE140000000
  %c2a = fcmp ogt float %d2, 0x3F847AE140000000
  %c3a = fcmp ogt float %d3, 0x3F847AE140000000
  %c0 = and i1 %c0a, %v0
  %c1 = and i1 %c1a, %v1
  %c2 = and i1 %c2a, %v2
  %c3 = and i1 %c3a, %v3
  %c01 = or i1 %c0, %c1
  %c23 = or i1 %c2, %c3
  %chg = or i1 %c01, %c23
  br i1 %chg, label %full, label %nochg
nochg:
  ret { <2 x i32>, i1 } zeroinitializer
full:
  ; the front of each quadrant (order of fM; the last row 135 counts 0)
  %x2 = shl i32 %bx, 1
  %y2 = shl i32 %by, 1
  %x2p = add i32 %x2, 1
  %y2p = add i32 %y2, 1
  %y2pc = call i32 @llvm.smin.i32(i32 %y2p, i32 134)
  %q0x = extractelement <2 x float> %q0, i32 0
  %q0y = extractelement <2 x float> %q0, i32 1
  %q1x = extractelement <2 x float> %q1, i32 0
  %q1y = extractelement <2 x float> %q1, i32 1
  %q2x = extractelement <2 x float> %q2, i32 0
  %q2y = extractelement <2 x float> %q2, i32 1
  %q3x = extractelement <2 x float> %q3, i32 0
  %q3y = extractelement <2 x float> %q3, i32 1
  %o0 = call float @order(<4 x i32> %vor, i32 %x2, i32 %y2, float %q0x, float %q0y)
  %o1 = call float @order(<4 x i32> %vor, i32 %x2p, i32 %y2, float %q1x, float %q1y)
  %o2 = call float @order(<4 x i32> %vor, i32 %x2, i32 %y2pc, float %q2x, float %q2y)
  %o3 = call float @order(<4 x i32> %vor, i32 %x2p, i32 %y2pc, float %q3x, float %q3y)
  %f0 = select i1 %v0, float %o0, float 0.0
  %f1 = select i1 %v1, float %o1, float 0.0
  %f2 = select i1 %v2, float %o2, float 0.0
  %f3 = select i1 %v3, float %o3, float 0.0
  ; 2-means: seeds q0 and the farthest quadrant from it (first max)
  %n1 = call float @vd(<2 x float> %q1, <2 x float> %q0)
  %n2 = call float @vd(<2 x float> %q2, <2 x float> %q0)
  %n3 = call float @vd(<2 x float> %q3, <2 x float> %q0)
  %g1 = fcmp ogt float %n1, 0.0
  %m1 = select i1 %g1, float %n1, float 0.0
  %s2a = select i1 %g1, <2 x float> %q1, <2 x float> %q0
  %g2 = fcmp ogt float %n2, %m1
  %m2 = select i1 %g2, float %n2, float %m1
  %s2b = select i1 %g2, <2 x float> %q2, <2 x float> %s2a
  %g3 = fcmp ogt float %n3, %m2
  %s2c = select i1 %g3, <2 x float> %q3, <2 x float> %s2b
  %w1 = call i32 @near2(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, <2 x float> %q0, <2 x float> %s2c)
  %s1i = call <2 x float> @gmean(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, i32 %w1, i32 0, <2 x float> %q0)
  %s2i = call <2 x float> @gmean(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, i32 %w1, i32 1, <2 x float> %s2c)
  %w = call i32 @near2(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, <2 x float> %s1i, <2 x float> %s2i)
  %s1 = call <2 x float> @gmean(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, i32 %w, i32 0, <2 x float> %s1i)
  %s2 = call <2 x float> @gmean(<2 x float> %q0, <2 x float> %q1, <2 x float> %q2, <2 x float> %q3, i32 %w, i32 1, <2 x float> %s2i)
  %nn2 = call i32 @popc4(i32 %w)
  %nn1 = sub i32 4, %nn2
  ; split?
  %z = insertelement <2 x float> zeroinitializer, float 0.0, i32 0
  %r0n = call float @vd(<2 x float> %q0, <2 x float> %z)
  %r1n = call float @vd(<2 x float> %q1, <2 x float> %z)
  %r2n = call float @vd(<2 x float> %q2, <2 x float> %z)
  %r3n = call float @vd(<2 x float> %q3, <2 x float> %z)
  %mx01 = call float @llvm.maxnum.f32(float %r0n, float %r1n)
  %mx23 = call float @llvm.maxnum.f32(float %r2n, float %r3n)
  %mx = call float @llvm.maxnum.f32(float %mx01, float %mx23)
  %tl0 = fmul float %mx, 0.125
  %tl = call float @llvm.maxnum.f32(float %tl0, float 2.0)
  %d12 = call float @vd(<2 x float> %s1, <2 x float> %s2)
  %sp0 = fcmp ogt float %d12, %tl
  %h1 = icmp sgt i32 %nn1, 0
  %h2 = icmp sgt i32 %nn2, 0
  %sp1 = and i1 %sp0, %h1
  %split0 = and i1 %sp1, %h2
  ; which group is secondary
  %winv = xor i32 %w, 15
  %fs1 = call float @fsum(float %f0, float %f1, float %f2, float %f3, i32 %winv)
  %fs2 = call float @fsum(float %f0, float %f1, float %f2, float %f3, i32 %w)
  %nm1 = call i32 @llvm.smax.i32(i32 %nn1, i32 1)
  %nm2 = call i32 @llvm.smax.i32(i32 %nn2, i32 1)
  %nm1f = sitofp i32 %nm1 to float
  %nm2f = sitofp i32 %nm2 to float
  %fr1 = call float @dv(float %fs1, float %nm1f)
  %fr2 = call float @dv(float %fs2, float %nm2f)
  %p1 = call float @vd(<2 x float> %s1, <2 x float> %cam)
  %p2 = call float @vd(<2 x float> %s2, <2 x float> %cam)
  %fne = fcmp une float %fr2, %fr1
  %fgt = fcmp ogt float %fr2, %fr1
  %nne = icmp ne i32 %nn2, %nn1
  %nlt = icmp slt i32 %nn2, %nn1
  %pge = fcmp oge float %p2, %p1
  %sc0 = select i1 %nne, i1 %nlt, i1 %pge
  %sec2a = select i1 %fne, i1 %fgt, i1 %sc0
  ; role continuity with 2.36's old split
  %bo = shl i32 %t, 3
  %old = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vf, i32 %bo, i32 0, i32 0)
  %ox = extractelement <2 x float> %old, i32 0
  %oy = extractelement <2 x float> %old, i32 1
  %oxi = bitcast float %ox to i32
  %oyi = bitcast float %oy to i32
  %mo0 = and i32 %oxi, 15
  %mo = icmp ne i32 %mo0, 0
  %sxs = shl i32 %oxi, 20
  %sxa = ashr i32 %sxs, 24
  %sx2 = shl i32 %sxa, 1
  %sys = shl i32 %oyi, 24
  %sya = ashr i32 %sys, 24
  %sy2 = shl i32 %sya, 1
  %sxf = sitofp i32 %sx2 to float
  %syf = sitofp i32 %sy2 to float
  %so0 = insertelement <2 x float> undef, float %sxf, i32 0
  %so = insertelement <2 x float> %so0, float %syf, i32 1
  %d1o = call float @vd(<2 x float> %s1, <2 x float> %so)
  %d2o = call float @vd(<2 x float> %s2, <2 x float> %so)
  %olt = fcmp olt float %d2o, %d1o
  %sec2 = select i1 %mo, i1 %olt, i1 %sec2a
  %prim = select i1 %sec2, <2 x float> %s1, <2 x float> %s2
  %sec = select i1 %sec2, <2 x float> %s2, <2 x float> %s1
  %mskg = select i1 %sec2, i32 %w, i32 %winv
  %secx = extractelement <2 x float> %sec, i32 0
  %secy = extractelement <2 x float> %sec, i32 1
  %asx = call float @llvm.fabs.f32(float %secx)
  %asy = call float @llvm.fabs.f32(float %secy)
  %rx = fcmp ole float %asx, 254.0
  %ry = fcmp ole float %asy, 254.0
  %rep = and i1 %rx, %ry
  %split = and i1 %split0, %rep
  %hx = fmul float %secx, 0.5
  %hy = fmul float %secy, 0.5
  %rnx = call float @llvm.rint.f32(float %hx)
  %rny = call float @llvm.rint.f32(float %hy)
  %clx0 = call float @llvm.maxnum.f32(float %rnx, float -128.0)
  %clx = call float @llvm.minnum.f32(float %clx0, float 127.0)
  %cly0 = call float @llvm.maxnum.f32(float %rny, float -128.0)
  %cly = call float @llvm.minnum.f32(float %cly0, float 127.0)
  %six = fptosi float %clx to i32
  %siy = fptosi float %cly to i32
  %px = extractelement <2 x float> %prim, i32 0
  %py = extractelement <2 x float> %prim, i32 1
  %pxi = bitcast float %px to i32
  %pyi = bitcast float %py to i32
  %xh = and i32 %pxi, -4096
  %s8x = and i32 %six, 255
  %s8x4 = shl i32 %s8x, 4
  %xw0 = or i32 %xh, %s8x4
  %xw = or i32 %xw0, %mskg
  %yh = and i32 %pyi, -256
  %s8y = and i32 %siy, 255
  %yw = or i32 %yh, %s8y
  ; unsplit: the quadrant mean, x's 4 low bits cleared
  %a01 = fadd <2 x float> %q0, %q1
  %a012 = fadd <2 x float> %a01, %q2
  %a = fadd <2 x float> %a012, %q3
  %mean = fmul <2 x float> %a, <float 0.25, float 0.25>
  %mnx = extractelement <2 x float> %mean, i32 0
  %mny = extractelement <2 x float> %mean, i32 1
  %mnxi = bitcast float %mnx to i32
  %mnyi = bitcast float %mny to i32
  %mnxc = and i32 %mnxi, -16
  %ox1 = select i1 %split, i32 %xw, i32 %mnxc
  %oy1 = select i1 %split, i32 %yw, i32 %mnyi
  %r0v = insertelement <2 x i32> undef, i32 %ox1, i32 0
  %r1v = insertelement <2 x i32> %r0v, i32 %oy1, i32 1
  %res0 = insertvalue { <2 x i32>, i1 } undef, <2 x i32> %r1v, 0
  %res1 = insertvalue { <2 x i32>, i1 } %res0, i1 %chg, 1
  ret { <2 x i32>, i1 } %res1
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %g64 = shl i32 %gx, 6
  %t = add i32 %g64, %tid
  %in = icmp ult i32 %t, 8160
  br i1 %in, label %work, label %exit
work:
  %pvf = getelementptr i8, ptr addrspace(4) %tbl, i64 256
  %vf = load <4 x i32>, ptr addrspace(4) %pvf, align 16, !invariant.load !0
  %pmi = getelementptr i8, ptr addrspace(4) %tbl, i64 288
  %vmi = load <4 x i32>, ptr addrspace(4) %pmi, align 16, !invariant.load !0
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 704
  %flags = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %por = getelementptr i8, ptr addrspace(4) %tbl, i64 720
  %vor = load <4 x i32>, ptr addrspace(4) %por, align 16, !invariant.load !0
  %pa3 = getelementptr i8, ptr addrspace(4) %tbl, i64 736
  %va3 = load <4 x i32>, ptr addrspace(4) %pa3, align 16, !invariant.load !0
  %fade = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vmi, i32 28, i32 0, i32 0)
  %nofade = icmp eq i32 %fade, 0
  br i1 %nofade, label %pk, label %exit
pk:
  %gmx = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vmi, i32 16, i32 0, i32 0)
  %gmy = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vmi, i32 20, i32 0, i32 0)
  %gmxf = sitofp i32 %gmx to float
  %gmyf = sitofp i32 %gmy to float
  %cmx = fmul float %gmxf, 4.0
  %cmy = fmul float %gmyf, 4.0
  %cm0 = insertelement <2 x float> undef, float %cmx, i32 0
  %cam = insertelement <2 x float> %cm0, float %cmy, i32 1
  %r = call { <2 x i32>, i1 } @pack(<4 x i32> %vf, <4 x i32> %vor, <4 x i32> %va3, i32 %flags, <2 x float> %cam, i32 %t)
  %wv = extractvalue { <2 x i32>, i1 } %r, 0
  %ch = extractvalue { <2 x i32>, i1 } %r, 1
  br i1 %ch, label %wr, label %exit
wr:
  %bo = shl i32 %t, 3
  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> %wv, <4 x i32> %vf, i32 %bo, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
