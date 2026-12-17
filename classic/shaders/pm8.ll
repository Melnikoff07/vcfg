; user_sgprs=2
; tgid_y=1
; c236fix phase 6 (2.36 canvas tier only, c236tr "own"): the own-flow stationarity map (canvas hud pass emit.py:707-741;
; HOLES236 m236.persist_map, variant xpp) on the quarter grid (480 x 270 cells of 4x4 px):
;   a4, b4 = 4x4 means of A, B (4 bilinear fetches of 2x2 averages each), lum = 0.299 r + 0.587 g + 0.114 b of a4,
;   good = |lum - mean3x3(lum)| > 0.02 (the mean over the cells inside the frame), now = max_c |a4 - b4| < 0.028,
;   prev = now of the previous tier pair (its B is this A: |P4 - A4|), valid only when that pair ran this pass (flag),
;   protect = good & now & prev, dilated 3x3 -> PERS; warp8t then takes the static average where PERS is set.
; One 64-lane group per 8x8 cells (dispatch 60 x 34): a 12x12 halo of cells (8 fetches each) into LDS, lum's 3x3 mean
; and protect on the 10x10, the 3x3 max on the 8x8. State, one byte per cell at +0x1A0 (V#PM, 480 x 270): bit p = now of
; the pair of pyramid parity p (this pair writes bit r, reads bit r ^ 1), bit 2 = PERS of this pair (read by warp8t).
; A thread writes only its own cell's byte and keeps bit r ^ 1 as it was, so the neighbours' reads of it are not raced.
; table: +0x00 T#prev, +0x20 T#cur, +0x60 S#, +0x190 flags (bit 0 prev valid, bit 1 parity r, bit 2 PERS on), +0x1A0 V#PM
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i8(i32, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)

; [c] lum, [144 + c] now (1/0), [288 + c] prev (1/0, flag applied), [432 + c] raw byte, [576 + c] inside, [720 + d] protect
@lds = internal addrspace(3) global [820 x float] undef, align 16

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
  %p = getelementptr [820 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld(i32 %o) alwaysinline {
  %p = getelementptr [820 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}

; 4x4 mean of a texture at cell (cx, cy): the 2x2 averages at unnormalised (4 cx + 1 + 2 i, 4 cy + 1 + 2 j)
define internal <4 x float> @m4(<8 x i32> %t, <4 x i32> %sm, i32 %cx, i32 %cy) alwaysinline {
  %x0i = shl i32 %cx, 2
  %y0i = shl i32 %cy, 2
  %x0f = sitofp i32 %x0i to float
  %y0f = sitofp i32 %y0i to float
  %xa = fadd float %x0f, 1.0
  %xb = fadd float %x0f, 3.0
  %ya = fadd float %y0f, 1.0
  %yb = fadd float %y0f, 3.0
  %s0 = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %xa, float %ya)
  %s1 = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %xb, float %ya)
  %s2 = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %xa, float %yb)
  %s3 = call <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %xb, float %yb)
  %a01 = fadd <4 x float> %s0, %s1
  %a23 = fadd <4 x float> %s2, %s3
  %a = fadd <4 x float> %a01, %a23
  %r = fmul <4 x float> %a, <float 0.25, float 0.25, float 0.25, float 0.25>
  ret <4 x float> %r
}

; phase 1, halo cell idx (0..143) of group (gx, gy): lum, now, prev, raw byte, inside -> LDS
define internal void @ph1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vpm, i32 %flags, i32 %gx, i32 %gy, i32 %idx) alwaysinline {
entry:
  %hy = udiv i32 %idx, 12
  %hr = mul i32 %hy, 12
  %hx = sub i32 %idx, %hr
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %cx0 = add i32 %gx8, %hx
  %cy0 = add i32 %gy8, %hy
  %cx = sub i32 %cx0, 2
  %cy = sub i32 %cy0, 2
  %inx = icmp ult i32 %cx, 480
  %iny = icmp ult i32 %cy, 270
  %in = and i1 %inx, %iny
  br i1 %in, label %work, label %out
work:
  %a = call <4 x float> @m4(<8 x i32> %tp, <4 x i32> %sm, i32 %cx, i32 %cy)
  %b = call <4 x float> @m4(<8 x i32> %tc, <4 x i32> %sm, i32 %cx, i32 %cy)
  %ar = extractelement <4 x float> %a, i32 0
  %ag = extractelement <4 x float> %a, i32 1
  %ab = extractelement <4 x float> %a, i32 2
  %l0 = fmul float %ar, 0x3FD322D0E0000000 ; 0.299
  %l1 = fmul float %ag, 0x3FE2C8B440000000 ; 0.587
  %l2 = fmul float %ab, 0x3FBD2F1AA0000000 ; 0.114
  %l01 = fadd float %l0, %l1
  %lum = fadd float %l01, %l2
  %d = fsub <4 x float> %a, %b
  %d0 = extractelement <4 x float> %d, i32 0
  %d1 = extractelement <4 x float> %d, i32 1
  %d2 = extractelement <4 x float> %d, i32 2
  %e0 = call float @llvm.fabs.f32(float %d0)
  %e1 = call float @llvm.fabs.f32(float %d1)
  %e2 = call float @llvm.fabs.f32(float %d2)
  %m01 = call float @llvm.maxnum.f32(float %e0, float %e1)
  %m = call float @llvm.maxnum.f32(float %m01, float %e2)
  %nw = fcmp olt float %m, 0x3F9CAC0840000000 ; 0.028
  %ci = mul i32 %cy, 480
  %co = add i32 %ci, %cx
  %raw = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %vpm, i32 %co, i32 0, i32 0)
  %r = lshr i32 %flags, 1
  %r1 = and i32 %r, 1
  %rp = xor i32 %r1, 1
  %pb0 = lshr i32 %raw, %rp
  %pb = and i32 %pb0, 1
  %pv = and i32 %flags, 1
  %pbv = and i32 %pb, %pv
  %prev = icmp ne i32 %pbv, 0
  %nwf = select i1 %nw, float 1.0, float 0.0
  %pvf = select i1 %prev, float 1.0, float 0.0
  %rawf = uitofp i32 %raw to float
  br label %out
out:
  %Lum = phi float [ 0.0, %entry ], [ %lum, %work ]
  %Now = phi float [ 0.0, %entry ], [ %nwf, %work ]
  %Prv = phi float [ 0.0, %entry ], [ %pvf, %work ]
  %Raw = phi float [ 0.0, %entry ], [ %rawf, %work ]
  %Inf = select i1 %in, float 1.0, float 0.0
  call void @st(i32 %idx, float %Lum)
  %o1 = add i32 %idx, 144
  call void @st(i32 %o1, float %Now)
  %o2 = add i32 %idx, 288
  call void @st(i32 %o2, float %Prv)
  %o3 = add i32 %idx, 432
  call void @st(i32 %o3, float %Raw)
  %o4 = add i32 %idx, 576
  call void @st(i32 %o4, float %Inf)
  ret void
}

; phase 2, inner cell d (0..99, the 10x10 at halo (1..10)^2): protect = good & now & prev (inside only) -> LDS [720 + d]
define internal void @ph2(i32 %d) alwaysinline {
entry:
  %ry = udiv i32 %d, 10
  %rr = mul i32 %ry, 10
  %rx = sub i32 %d, %rr
  %hy = add i32 %ry, 1
  %hx = add i32 %rx, 1
  %hrow = mul i32 %hy, 12
  %c = add i32 %hrow, %hx
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %s = phi float [ 0.0, %entry ], [ %sn, %l ]
  %n = phi float [ 0.0, %entry ], [ %nn, %l ]
  %ky = udiv i32 %k, 3
  %kr = mul i32 %ky, 3
  %kx = sub i32 %k, %kr
  %ny = add i32 %hy, %ky
  %nx = add i32 %hx, %kx
  %ny1 = sub i32 %ny, 1
  %nx1 = sub i32 %nx, 1
  %nrow = mul i32 %ny1, 12
  %nc = add i32 %nrow, %nx1
  %lv = call float @ld(i32 %nc)
  %oi = add i32 %nc, 576
  %iv = call float @ld(i32 %oi)
  %lw = fmul float %lv, %iv
  %sn = fadd float %s, %lw
  %nn = fadd float %n, %iv
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 9
  br i1 %kc, label %l, label %d2, !llvm.loop !1
d2:
  ; the mean over the cells inside the frame (9, 6 or 4): times 1/9, 1/6, 1/4 (no fdiv; torch divides)
  %n9 = fcmp ogt float %nn, 7.0
  %n6 = fcmp ogt float %nn, 5.0
  %rc0 = select i1 %n6, float 0x3FC5555560000000, float 0.25
  %rc = select i1 %n9, float 0x3FBC71C720000000, float %rc0
  %m3 = fmul float %sn, %rc
  %lum = call float @ld(i32 %c)
  %dl = fsub float %lum, %m3
  %adl = call float @llvm.fabs.f32(float %dl)
  %good = fcmp ogt float %adl, 0x3F947AE140000000 ; 0.02
  %c1 = add i32 %c, 144
  %now = call float @ld(i32 %c1)
  %c2 = add i32 %c, 288
  %prv = call float @ld(i32 %c2)
  %c4 = add i32 %c, 576
  %ins = call float @ld(i32 %c4)
  %np = fmul float %now, %prv
  %npi = fmul float %np, %ins
  %okn = fcmp ogt float %npi, 0.5
  %pr = and i1 %good, %okn
  %prf = select i1 %pr, float 1.0, float 0.0
  %od = add i32 %d, 720
  call void @st(i32 %od, float %prf)
  ret void
}

; phase 3, own cell t (0..63): PERS = max 3x3 of protect; the cell's new byte: bit r = now, bit r ^ 1 kept, bit 2 = PERS
define internal i32 @ph3(i32 %flags, i32 %t) alwaysinline {
entry:
  %ty = lshr i32 %t, 3
  %tx = and i32 %t, 7
  br label %l
l:
  %k = phi i32 [ 0, %entry ], [ %k1, %l ]
  %m = phi float [ 0.0, %entry ], [ %mn, %l ]
  %ky = udiv i32 %k, 3
  %kr = mul i32 %ky, 3
  %kx = sub i32 %k, %kr
  %dy = add i32 %ty, %ky
  %dx = add i32 %tx, %kx
  %drow = mul i32 %dy, 10
  %dd = add i32 %drow, %dx
  %od = add i32 %dd, 720
  %pv = call float @ld(i32 %od)
  %mn = call float @llvm.maxnum.f32(float %m, float %pv)
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 9
  br i1 %kc, label %l, label %d3, !llvm.loop !1
d3:
  %hy = add i32 %ty, 2
  %hx = add i32 %tx, 2
  %hrow = mul i32 %hy, 12
  %c = add i32 %hrow, %hx
  %c1 = add i32 %c, 144
  %now = call float @ld(i32 %c1)
  %c3 = add i32 %c, 432
  %rawf = call float @ld(i32 %c3)
  %raw = fptoui float %rawf to i32
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %rp = xor i32 %r, 1
  %keepm = shl i32 1, %rp
  %kept = and i32 %raw, %keepm
  %nwi = fptoui float %now to i32
  %nws = shl i32 %nwi, %r
  %ps = fcmp ogt float %mn, 0.5
  %psi = select i1 %ps, i32 4, i32 0
  %b0 = or i32 %kept, %nws
  %b = or i32 %b0, %psi
  ret i32 %b
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %tp = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %ptc = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %tc = load <8 x i32>, ptr addrspace(4) %ptc, align 32, !invariant.load !0
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 400
  %flags = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %ppm = getelementptr i8, ptr addrspace(4) %tbl, i64 416
  %vpm = load <4 x i32>, ptr addrspace(4) %ppm, align 16, !invariant.load !0
  call void @ph1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vpm, i32 %flags, i32 %gx, i32 %gy, i32 %tid)
  %i1 = add i32 %tid, 64
  call void @ph1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vpm, i32 %flags, i32 %gx, i32 %gy, i32 %i1)
  %i2 = add i32 %tid, 128
  %h2 = icmp ult i32 %i2, 144
  br i1 %h2, label %third, label %p1d
third:
  call void @ph1(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vpm, i32 %flags, i32 %gx, i32 %gy, i32 %i2)
  br label %p1d
p1d:
  call void @bar()
  call void @ph2(i32 %tid)
  %d1 = add i32 %tid, 64
  %h3 = icmp ult i32 %d1, 100
  br i1 %h3, label %p2b, label %p2d
p2b:
  call void @ph2(i32 %d1)
  br label %p2d
p2d:
  call void @bar()
  %b = call i32 @ph3(i32 %flags, i32 %tid)
  %ty = lshr i32 %tid, 3
  %tx = and i32 %tid, 7
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %cx = add i32 %gx8, %tx
  %cy = add i32 %gy8, %ty
  %iny = icmp ult i32 %cy, 270
  br i1 %iny, label %wr, label %exit
wr:
  %ci = mul i32 %cy, 480
  %co = add i32 %ci, %cx
  call void @llvm.amdgcn.raw.buffer.store.i8(i32 %b, <4 x i32> %vpm, i32 %co, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
