; user_sgprs=2
; tgid_y=1
; ORDGPU A3a (2.36 canvas tier only, c236tr "ordA" / "ord"): the cell contrast of ORDSEL (ns.py EPO.cell_tex, sm 8, rm 1)
; per 8 px sub-block c: the 6x6 L1 window of the cell (L1 texels 4 cx - 1 .. 4 cx + 4, clamped = the model's replicate
; pad), per image t = mean over the 3 channels and 36 texels of |P - mean_texels(P)|, ctex = (t_A + t_B) / 2
; -> CTEX at V#A3 + 0x48000 + 4 c (c = 240 cy + cx, rows < 135).
; One 64-lane group per 4x4 cells (60 x 34): the 18x18 L1 window of both frames into LDS (an L1 texel = one bilinear
; 2x2 average of the frame at unnormalised (2X + 1, 2Y + 1), exact); all 64 lanes = 16 cells x 2 images x 2 halves of the
; window rows: channel sums, then deviation sums, lanes 0..15 the mean of A and B.
; table: +0x00 T#prev (A), +0x20 T#cur (B), +0x60 S#, +0x2E0 V#A3
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.f32(float, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)

; @ldsi [img 2][y 18][x 18] L1 texels packed r | g << 10 | b << 20 (x 1020: exact sums of 4 8-bit values); @lds [3 lane + c]
; half-window channel sums, [192 + lane] half deviation sums (LDS 3.6 KB: the occupancy of the old 8.8 KB float layout
; made this pass latency-bound)
@lds = internal addrspace(3) global [256 x float] undef, align 16
@ldsi = internal addrspace(3) global [648 x i32] undef, align 16

define internal void @bar() alwaysinline {
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define internal void @st(i32 %o, float %v) alwaysinline {
  %p = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld(i32 %o) alwaysinline {
  %p = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}

; item it (0..647) of group (gx, gy): image it / 324, texel (it % 324) of the 18x18 window -> LDS
define internal void @ld1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, i32 %gx, i32 %gy, i32 %it) alwaysinline {
  %im = udiv i32 %it, 324
  %imr = mul i32 %im, 324
  %t = sub i32 %it, %imr
  %ly = udiv i32 %t, 18
  %lyr = mul i32 %ly, 18
  %lx = sub i32 %t, %lyr
  %gx16 = shl i32 %gx, 4
  %gy16 = shl i32 %gy, 4
  %X0 = add i32 %gx16, %lx
  %Y0 = add i32 %gy16, %ly
  %X1 = sub i32 %X0, 1
  %Y1 = sub i32 %Y0, 1
  %X2 = call i32 @llvm.smax.i32(i32 %X1, i32 0)
  %X = call i32 @llvm.smin.i32(i32 %X2, i32 959)
  %Y2 = call i32 @llvm.smax.i32(i32 %Y1, i32 0)
  %Y = call i32 @llvm.smin.i32(i32 %Y2, i32 539)
  %u2 = shl i32 %X, 1
  %v2 = shl i32 %Y, 1
  %u1 = add i32 %u2, 1
  %v1 = add i32 %v2, 1
  %u = sitofp i32 %u1 to float
  %v = sitofp i32 %v1 to float
  %isb = icmp ne i32 %im, 0
  %t8 = select i1 %isb, <8 x i32> %tc, <8 x i32> %tp
  %s = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %u, float %v, <8 x i32> %t8, <4 x i32> %sm, i1 false, i32 0, i32 0)
  %s0 = extractelement <4 x float> %s, i32 0
  %s1 = extractelement <4 x float> %s, i32 1
  %s2 = extractelement <4 x float> %s, i32 2
  %q0 = call i32 @q1020(float %s0)
  %q1 = call i32 @q1020(float %s1)
  %q2 = call i32 @q1020(float %s2)
  %q1s = shl i32 %q1, 10
  %q2s = shl i32 %q2, 20
  %w0 = or i32 %q0, %q1s
  %w = or i32 %w0, %q2s
  %pi = getelementptr [648 x i32], ptr addrspace(3) @ldsi, i32 0, i32 %it
  store i32 %w, ptr addrspace(3) %pi, align 4
  ret void
}

define internal i32 @q1020(float %v) alwaysinline {
  %a = call float @llvm.maxnum.f32(float %v, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float 1.0)
  %m = fmul float %b, 1020.0
  %h = fadd float %m, 0.5
  %q = fptoui float %h to i32
  ret i32 %q
}

; the L1 texel i of the window from LDS (r, g, b)
define internal <3 x float> @ldt(i32 %i) alwaysinline {
  %pi = getelementptr [648 x i32], ptr addrspace(3) @ldsi, i32 0, i32 %i
  %w = load i32, ptr addrspace(3) %pi, align 4
  %r = and i32 %w, 1023
  %g0 = lshr i32 %w, 10
  %g = and i32 %g0, 1023
  %b = lshr i32 %w, 20
  %rf = uitofp i32 %r to float
  %gf = uitofp i32 %g to float
  %bf = uitofp i32 %b to float
  %rv = fmul float %rf, 0x3F50101020000000 ; 1/1020
  %gv = fmul float %gf, 0x3F50101020000000
  %bv = fmul float %bf, 0x3F50101020000000
  %v0 = insertelement <3 x float> undef, float %rv, i32 0
  %v1 = insertelement <3 x float> %v0, float %gv, i32 1
  %v2 = insertelement <3 x float> %v1, float %bv, i32 2
  ret <3 x float> %v2
}

; lane -> (cell q = lane & 15, image im = (lane >> 4) & 1, half h = lane >> 5: window rows 3h .. 3h + 2)
; phase 2a: the half's per-channel sums of its 18 texels -> LDS [3 lane + c]
define internal void @cts(i32 %tid) alwaysinline {
entry:
  %q = and i32 %tid, 15
  %im0 = lshr i32 %tid, 4
  %im = and i32 %im0, 1
  %h = lshr i32 %tid, 5
  %qx = and i32 %q, 3
  %qy = lshr i32 %q, 2
  %x0 = shl i32 %qx, 2
  %y00 = shl i32 %qy, 2
  %h3 = mul i32 %h, 3
  %y0 = add i32 %y00, %h3
  %ib = mul i32 %im, 324
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %m0 = phi float [ 0.0, %entry ], [ %m0n, %l ]
  %m1 = phi float [ 0.0, %entry ], [ %m1n, %l ]
  %m2 = phi float [ 0.0, %entry ], [ %m2n, %l ]
  %ky = udiv i32 %k, 6
  %kr = mul i32 %ky, 6
  %kx = sub i32 %k, %kr
  %yy = add i32 %y0, %ky
  %xx = add i32 %x0, %kx
  %rr = mul i32 %yy, 18
  %tt = add i32 %rr, %xx
  %ti = add i32 %ib, %tt
  %tv = call <3 x float> @ldt(i32 %ti)
  %a0 = extractelement <3 x float> %tv, i32 0
  %a1 = extractelement <3 x float> %tv, i32 1
  %a2 = extractelement <3 x float> %tv, i32 2
  %m0n = fadd float %m0, %a0
  %m1n = fadd float %m1, %a1
  %m2n = fadd float %m2, %a2
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 18
  br i1 %kc, label %l, label %d
d:
  %b3 = mul i32 %tid, 3
  %ob = add i32 %b3, 0
  call void @st(i32 %ob, float %m0n)
  %ob1 = add i32 %ob, 1
  call void @st(i32 %ob1, float %m1n)
  %ob2 = add i32 %ob, 2
  call void @st(i32 %ob2, float %m2n)
  ret void
}

; phase 2b: the half's sum of |P - mean(P)| over its 18 texels x 3 channels (mean of both halves / 36) -> LDS [192 + lane]
define internal void @ctd(i32 %tid) alwaysinline {
entry:
  %q = and i32 %tid, 15
  %im0 = lshr i32 %tid, 4
  %im = and i32 %im0, 1
  %h = lshr i32 %tid, 5
  %qx = and i32 %q, 3
  %qy = lshr i32 %q, 2
  %x0 = shl i32 %qx, 2
  %y00 = shl i32 %qy, 2
  %h3 = mul i32 %h, 3
  %y0 = add i32 %y00, %h3
  %ib = mul i32 %im, 324
  %l0 = and i32 %tid, 31                             ; the lane of half 0 of this (cell, image)
  %l1 = or i32 %l0, 32
  %p0 = mul i32 %l0, 3
  %p1 = mul i32 %l1, 3
  %pa = add i32 %p0, 0
  %pb = add i32 %p1, 0
  %a0 = call float @ld(i32 %pa)
  %b0 = call float @ld(i32 %pb)
  %pa1 = add i32 %pa, 1
  %pb1 = add i32 %pb, 1
  %a1 = call float @ld(i32 %pa1)
  %b1 = call float @ld(i32 %pb1)
  %pa2 = add i32 %pa, 2
  %pb2 = add i32 %pb, 2
  %a2 = call float @ld(i32 %pa2)
  %b2 = call float @ld(i32 %pb2)
  %s0 = fadd float %a0, %b0
  %s1 = fadd float %a1, %b1
  %s2 = fadd float %a2, %b2
  %mu0 = fmul float %s0, 0x3F9C71C720000000 ; 1/36
  %mu1 = fmul float %s1, 0x3F9C71C720000000
  %mu2 = fmul float %s2, 0x3F9C71C720000000
  br label %l
l:
  %j = phi i32 [ 0, %entry ], [ %j1, %l ]
  %s = phi float [ 0.0, %entry ], [ %sn, %l ]
  %jy = udiv i32 %j, 6
  %jr = mul i32 %jy, 6
  %jx = sub i32 %j, %jr
  %yy2 = add i32 %y0, %jy
  %xx2 = add i32 %x0, %jx
  %rr2 = mul i32 %yy2, 18
  %tt2 = add i32 %rr2, %xx2
  %pi2 = add i32 %ib, %tt2
  %pv = call <3 x float> @ldt(i32 %pi2)
  %c0 = extractelement <3 x float> %pv, i32 0
  %c1 = extractelement <3 x float> %pv, i32 1
  %c2 = extractelement <3 x float> %pv, i32 2
  %e0 = fsub float %c0, %mu0
  %e1 = fsub float %c1, %mu1
  %e2 = fsub float %c2, %mu2
  %f0 = call float @llvm.fabs.f32(float %e0)
  %f1 = call float @llvm.fabs.f32(float %e1)
  %f2 = call float @llvm.fabs.f32(float %e2)
  %t0 = fadd float %s, %f0
  %t1 = fadd float %t0, %f1
  %sn = fadd float %t1, %f2
  %j1 = add i32 %j, 1
  %jc = icmp ult i32 %j1, 18
  br i1 %jc, label %l, label %d
d:
  %od = add i32 %tid, 192
  call void @st(i32 %od, float %sn)
  ret void
}

; phase 3 of lane tid < 16: ctex of cell tid of the group -> CTEX: ((dA0 + dA1) / 108 + (dB0 + dB1) / 108) / 2
define internal void @ctw(<4 x i32> %va3, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %ia0 = add i32 %tid, 192
  %ia1 = add i32 %tid, 224
  %ib0 = add i32 %tid, 208
  %ib1 = add i32 %tid, 240
  %a0 = call float @ld(i32 %ia0)
  %a1 = call float @ld(i32 %ia1)
  %b0 = call float @ld(i32 %ib0)
  %b1 = call float @ld(i32 %ib1)
  %sa = fadd float %a0, %a1
  %sb = fadd float %b0, %b1
  %tA = fmul float %sa, 0x3F82F684C0000000 ; 1/108
  %tB = fmul float %sb, 0x3F82F684C0000000
  %sab = fadd float %tA, %tB
  %ct = fmul float %sab, 0.5
  %qx = and i32 %tid, 3
  %qy = lshr i32 %tid, 2
  %gx4 = shl i32 %gx, 2
  %gy4 = shl i32 %gy, 2
  %cx = add i32 %gx4, %qx
  %cy = add i32 %gy4, %qy
  %cell = icmp ult i32 %cy, 135
  br i1 %cell, label %w, label %exit
w:
  %cr = mul i32 %cy, 240
  %c = add i32 %cr, %cx
  %c4 = shl i32 %c, 2
  %o = add i32 %c4, 294912                           ; 0x48000
  call void @llvm.amdgcn.raw.buffer.store.f32(float %ct, <4 x i32> %va3, i32 %o, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %tp = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %ptc = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %tc = load <8 x i32>, ptr addrspace(4) %ptc, align 32, !invariant.load !0
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pa3 = getelementptr i8, ptr addrspace(4) %tbl, i64 736
  %va3 = load <4 x i32>, ptr addrspace(4) %pa3, align 16, !invariant.load !0
  br label %lf
lf:
  %n = phi i32 [ 0, %entry ], [ %n1, %lfn ]
  %n64 = shl i32 %n, 6
  %it = add i32 %n64, %tid
  %in = icmp ult i32 %it, 648
  br i1 %in, label %lfl, label %lfn
lfl:
  call void @ld1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, i32 %gx, i32 %gy, i32 %it)
  br label %lfn
lfn:
  %n1 = add i32 %n, 1
  %nc = icmp ult i32 %n1, 11
  br i1 %nc, label %lf, label %f1
f1:
  call void @bar()
  call void @cts(i32 %tid)
  call void @bar()
  call void @ctd(i32 %tid)
  call void @bar()
  %h2 = icmp ult i32 %tid, 16
  br i1 %h2, label %c2, label %exit
c2:
  call void @ctw(<4 x i32> %va3, i32 %gx, i32 %gy, i32 %tid)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
