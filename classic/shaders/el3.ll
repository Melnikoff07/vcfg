; user_sgprs=2
; tgid_y=1
; ORDGPU A1' (2.36 canvas tier only, c236tr "ordA" / "ord"; never the classic path): the L2 and L3 colour images of
; ORDSEL (ns.py EPO.run ep_l3: avg_pool2d x 3 of the frame = 8x8 box means; ordsel.py 'q2': avg_pool2d x 2 = 4x4 means),
; RGB. L3: 240 x 135 texels, 16_16_16_16 UNORM (r | g << 16, b), pitch 256 (ep8 / ok8 / ev8 sample it); L2: 480 x 270,
; 2_10_10_10 UNORM (r | g << 10 | b << 20), pitch 512 (tgc / rs8 sample it). Both through T#s of two slots: B goes to
; slot r, A to slot r ^ 1 (r = flags bit 1). With flags bit 0 (the previous pair ran ordA / ord on seq - 1: its B is this
; A, already in slot r ^ 1) the dispatch is 60 x 34 and builds only B; else 60 x 68 and groups gy >= 34 build A.
; Coalesced layout (ORDGPU cost fix): a 64-lane group = 8x8 L2 texels (32x32 px), a lane = one L2 texel = 4 bilinear 2x2
; averages at unnormalised (4x + 1 | 3, 4y + 1 | 3), ((s0 + s1) + (s2 + s3)) / 4, through LDS; lanes 0..15 then the
; group's 4x4 L3 texels = ((l00 + l10) + (l01 + l11)) / 4 of their 2x2 L2 texels (the old per-L3-texel threads read 8 px
; apart). A2's event bins (V#ORD +0, 81,600 dwords) are zeroed by the B groups (130,560 threads, one dword each).
; table: +0x00 T#prev (A), +0x20 T#cur (B), +0x60 S#, +0x1B0 V#L2 (2 x 0x87000 bytes), +0x2A0 V#L3 (2 x 0x43800 bytes),
;        +0x2C0 flags, +0x2D0 V#ORD
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32>, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)

; [3 lane + c] the group's L2 texels
@lds = internal addrspace(3) global [192 x float] undef, align 16

define internal void @bar() alwaysinline {
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define internal void @st(i32 %o, float %v) alwaysinline {
  %p = getelementptr [192 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  store float %v, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld(i32 %o) alwaysinline {
  %p = getelementptr [192 x float], ptr addrspace(3) @lds, i32 0, i32 %o
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}

define internal <4 x float> @smp(<8 x i32> %t, <4 x i32> %sm, float %u, float %v) alwaysinline {
  %r = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %u, float %v, <8 x i32> %t, <4 x i32> %sm, i1 false, i32 0, i32 0)
  ret <4 x float> %r
}

; the L2 texel whose 4x4 full px block starts at (x0, y0): 4 bilinear 2x2 averages, ((s0 + s1) + (s2 + s3)) / 4
define internal <4 x float> @m4(<8 x i32> %t, <4 x i32> %sm, i32 %x0i, i32 %y0i) alwaysinline {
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

; unorm10 / unorm16 of a channel: round(sat(v) * 1023 | 65535)
define internal i32 @un(float %v, float %s) alwaysinline {
  %a = call float @llvm.maxnum.f32(float %v, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float 1.0)
  %m = fmul float %b, %s
  %h = fadd float %m, 0.5
  %q = fptoui float %h to i32
  ret i32 %q
}

; image of group row gy: (is A, the group row within the image, the slot)
define internal <3 x i32> @img(i32 %flags, i32 %gy) alwaysinline {
  %isa = icmp uge i32 %gy, 34                        ; groups 34..67: A (cold dispatch only)
  %gya = sub i32 %gy, 34
  %gyy = select i1 %isa, i32 %gya, i32 %gy
  %r0 = lshr i32 %flags, 1
  %r = and i32 %r0, 1
  %ra = xor i32 %r, 1
  %slot = select i1 %isa, i32 %ra, i32 %r
  %ai = zext i1 %isa to i32
  %v0 = insertelement <3 x i32> undef, i32 %ai, i32 0
  %v1 = insertelement <3 x i32> %v0, i32 %gyy, i32 1
  %v2 = insertelement <3 x i32> %v1, i32 %slot, i32 2
  ret <3 x i32> %v2
}

; phase 1 of lane tid: bins zeroing (B groups), the lane's L2 texel -> L2 slot + LDS
define internal void @el2a(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vor, <4 x i32> %vl2, i32 %flags, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %im = call <3 x i32> @img(i32 %flags, i32 %gy)
  %ai = extractelement <3 x i32> %im, i32 0
  %gyy = extractelement <3 x i32> %im, i32 1
  %slot = extractelement <3 x i32> %im, i32 2
  %isa = icmp ne i32 %ai, 0
  br i1 %isa, label %tex, label %zero
zero:
  %gr = mul i32 %gy, 60
  %gi = add i32 %gr, %gx
  %g64 = shl i32 %gi, 6
  %t0 = add i32 %g64, %tid
  %zz = icmp ult i32 %t0, 81600                      ; 10 channels x 8160 blocks
  br i1 %zz, label %zs, label %tex
zs:
  %o0 = shl i32 %t0, 2
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 0, <4 x i32> %vor, i32 %o0, i32 0, i32 0)
  br label %tex
tex:
  %t = select i1 %isa, <8 x i32> %tp, <8 x i32> %tc
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gyy, 3
  %x = add i32 %gx8, %lx
  %y = add i32 %gy8, %ly
  %x4 = shl i32 %x, 2
  %y4 = shl i32 %y, 2
  %m = call <4 x float> @m4(<8 x i32> %t, <4 x i32> %sm, i32 %x4, i32 %y4)
  %r = extractelement <4 x float> %m, i32 0
  %g = extractelement <4 x float> %m, i32 1
  %b = extractelement <4 x float> %m, i32 2
  %b3 = mul i32 %tid, 3
  call void @st(i32 %b3, float %r)
  %b31 = add i32 %b3, 1
  call void @st(i32 %b31, float %g)
  %b32 = add i32 %b3, 2
  call void @st(i32 %b32, float %b)
  %iny = icmp ult i32 %y, 270
  br i1 %iny, label %w2, label %done
w2:
  %qr = call i32 @un(float %r, float 1023.0)
  %qg = call i32 @un(float %g, float 1023.0)
  %qb = call i32 @un(float %b, float 1023.0)
  %qg1 = shl i32 %qg, 10
  %qb1 = shl i32 %qb, 20
  %w0 = or i32 %qr, %qg1
  %w = or i32 %w0, %qb1
  %row = shl i32 %y, 9
  %idx = add i32 %row, %x
  %ib = shl i32 %idx, 2
  %sb = mul i32 %slot, 552960                        ; 0x87000 = 512 * 270 * 4
  %off = add i32 %sb, %ib
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %w, <4 x i32> %vl2, i32 %off, i32 0, i32 0)
  br label %done
done:
  ret void
}

; phase 2 of lane tid < 16: the L3 texel (4 gx + (tid & 3), 4 gyy + (tid >> 2)) from its 2x2 L2 texels in LDS
define internal void @el3b(<4 x i32> %vl3, i32 %flags, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %im = call <3 x i32> @img(i32 %flags, i32 %gy)
  %gyy = extractelement <3 x i32> %im, i32 1
  %slot = extractelement <3 x i32> %im, i32 2
  %qx = and i32 %tid, 3
  %qy = lshr i32 %tid, 2
  %gx4 = shl i32 %gx, 2
  %gy4 = shl i32 %gyy, 2
  %x = add i32 %gx4, %qx
  %y = add i32 %gy4, %qy
  %iny = icmp ult i32 %y, 135
  br i1 %iny, label %w, label %done
w:
  %lx = shl i32 %qx, 1
  %ly = shl i32 %qy, 1
  %r0 = shl i32 %ly, 3
  %l00 = add i32 %r0, %lx                            ; lanes (2qy, 2qx), (2qy, 2qx + 1), (2qy + 1, 2qx), (2qy + 1, 2qx + 1)
  %l10 = add i32 %l00, 1
  %l01 = add i32 %l00, 8
  %l11 = add i32 %l00, 9
  %a00 = call <4 x float> @ldv(i32 %l00)
  %a10 = call <4 x float> @ldv(i32 %l10)
  %a01 = call <4 x float> @ldv(i32 %l01)
  %a11 = call <4 x float> @ldv(i32 %l11)
  %s01 = fadd <4 x float> %a00, %a10
  %s23 = fadd <4 x float> %a01, %a11
  %s = fadd <4 x float> %s01, %s23
  %m = fmul <4 x float> %s, <float 0.25, float 0.25, float 0.25, float 0.25>
  %mr = extractelement <4 x float> %m, i32 0
  %mg = extractelement <4 x float> %m, i32 1
  %mb = extractelement <4 x float> %m, i32 2
  %qr = call i32 @un(float %mr, float 65535.0)
  %qg = call i32 @un(float %mg, float 65535.0)
  %qb = call i32 @un(float %mb, float 65535.0)
  %qg16 = shl i32 %qg, 16
  %w0 = or i32 %qr, %qg16
  %p0 = insertelement <2 x i32> undef, i32 %w0, i32 0
  %p1 = insertelement <2 x i32> %p0, i32 %qb, i32 1
  %row = shl i32 %y, 8
  %idx = add i32 %row, %x
  %ib = shl i32 %idx, 3
  %sb = mul i32 %slot, 276480                        ; 0x43800 = 256 * 135 * 8
  %off = add i32 %sb, %ib
  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> %p1, <4 x i32> %vl3, i32 %off, i32 0, i32 0)
  br label %done
done:
  ret void
}

define internal <4 x float> @ldv(i32 %lane) alwaysinline {
  %b = mul i32 %lane, 3
  %r = call float @ld(i32 %b)
  %b1 = add i32 %b, 1
  %g = call float @ld(i32 %b1)
  %b2 = add i32 %b, 2
  %bb = call float @ld(i32 %b2)
  %v0 = insertelement <4 x float> zeroinitializer, float %r, i32 0
  %v1 = insertelement <4 x float> %v0, float %g, i32 1
  %v2 = insertelement <4 x float> %v1, float %bb, i32 2
  ret <4 x float> %v2
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %tp = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %ptc = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %tc = load <8 x i32>, ptr addrspace(4) %ptc, align 32, !invariant.load !0
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pl3 = getelementptr i8, ptr addrspace(4) %tbl, i64 672
  %vl3 = load <4 x i32>, ptr addrspace(4) %pl3, align 16, !invariant.load !0
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 704
  %flags = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %por = getelementptr i8, ptr addrspace(4) %tbl, i64 720
  %vor = load <4 x i32>, ptr addrspace(4) %por, align 16, !invariant.load !0
  %pl2 = getelementptr i8, ptr addrspace(4) %tbl, i64 432
  %vl2 = load <4 x i32>, ptr addrspace(4) %pl2, align 16, !invariant.load !0
  call void @el2a(<8 x i32> %tp, <8 x i32> %tc, <4 x i32> %sm, <4 x i32> %vor, <4 x i32> %vl2, i32 %flags, i32 %gx, i32 %gy, i32 %tid)
  call void @bar()
  %h = icmp ult i32 %tid, 16
  br i1 %h, label %l3, label %exit
l3:
  call void @el3b(<4 x i32> %vl3, i32 %flags, i32 %gx, i32 %gy, i32 %tid)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
