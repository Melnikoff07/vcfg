; user_sgprs=2
; tgid_y=1
; zd8 (the helper wrote it as "zm8"; renamed: zm8 is the pose -> model pass) (ZCAM mode 2, 2.36 canvas tier only, before zg8): min / max mips of the 480x270 FP16 near depth maps of A / B
; (V#ZA +0x230, V#ZB +0x240) for the tile gate zg8. Values cleaned as zc8 taps them (NaN -> 0, clamped [0, 1], +0).
; Dispatch 15 x 9 groups of 8x8 lanes; lane = one level-2 cell (4x4 depth cells = 16x16 px): cx = 8 gx + tid % 8,
; cy = 8 gy + tid / 8 (cy < 68; the last row covers depth rows 268, 269 only). Output in the ZCAM work region V#ZCW
; (+0x250): level 2 at +0x89000 + 8 (cy * 120 + cx), level 4 (16x16 depth cells, 30 x 17) at +0x99000 + 8 (cy4 * 30 + cx4),
; each cell 4 x FP16 {max A, min A, max B, min B}. Level 4 = the group's 2x2 level-4 cells from LDS after one barrier.
; Model: E:/ngfg/port/scan/zc8/zc8ref.py mips(). No division. Lane 0 of group (0, 0) also zeroes zg8's open-tile
; counter (+0x88F00).
target triple = "amdgcn--"
declare <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32>, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)

; [4 t + 0..3] the lane's {max A, min A, max B, min B}
@lds = internal addrspace(3) global [256 x float] undef, align 16

define internal void @bar() alwaysinline {
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define internal <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 %o) alwaysinline {
  %p = getelementptr i8, ptr addrspace(4) %tbl, i64 %o
  %v = load <4 x i32>, ptr addrspace(4) %p, align 16, !invariant.load !0
  ret <4 x i32> %v
}

define internal float @h2f(i32 %w) alwaysinline {
  %h = trunc i32 %w to i16
  %hf = bitcast i16 %h to half
  %f = fpext half %hf to float
  %a = call float @llvm.maxnum.f32(float %f, float 0.0)
  %b = call float @llvm.minnum.f32(float %a, float 1.0)
  %c = fadd float %b, 0.0
  ret float %c
}

define internal i32 @pk(float %a, float %b) alwaysinline {
  %ha = fptrunc float %a to half
  %hb = fptrunc float %b to half
  %ia = bitcast half %ha to i16
  %ib = bitcast half %hb to i16
  %za = zext i16 %ia to i32
  %zb = zext i16 %ib to i32
  %sb = shl i32 %zb, 16
  %r = or i32 %za, %sb
  ret i32 %r
}

; max / min of the 4 halves of a row word pair
define internal <2 x float> @row(<2 x i32> %w, <2 x float> %acc) alwaysinline {
  %w0 = extractelement <2 x i32> %w, i32 0
  %w1 = extractelement <2 x i32> %w, i32 1
  %w0h = lshr i32 %w0, 16
  %w1h = lshr i32 %w1, 16
  %a = call float @h2f(i32 %w0)
  %b = call float @h2f(i32 %w0h)
  %c = call float @h2f(i32 %w1)
  %d = call float @h2f(i32 %w1h)
  %m0 = extractelement <2 x float> %acc, i32 0
  %n0 = extractelement <2 x float> %acc, i32 1
  %m1 = call float @llvm.maxnum.f32(float %m0, float %a)
  %m2 = call float @llvm.maxnum.f32(float %m1, float %b)
  %m3 = call float @llvm.maxnum.f32(float %m2, float %c)
  %m4 = call float @llvm.maxnum.f32(float %m3, float %d)
  %n1 = call float @llvm.minnum.f32(float %n0, float %a)
  %n2 = call float @llvm.minnum.f32(float %n1, float %b)
  %n3 = call float @llvm.minnum.f32(float %n2, float %c)
  %n4 = call float @llvm.minnum.f32(float %n3, float %d)
  %r0 = insertelement <2 x float> undef, float %m4, i32 0
  %r1 = insertelement <2 x float> %r0, float %n4, i32 1
  ret <2 x float> %r1
}

define internal i32 @ph1(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %cx = add i32 %gx8, %lx
  %cy = add i32 %gy8, %ly
  %ok = icmp ult i32 %cy, 68
  br i1 %ok, label %go, label %done
go:
  %za = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 560)
  %zb = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 576)
  %y0 = shl i32 %cy, 2
  %cx8 = shl i32 %cx, 3
  br label %rl
rl:
  %r = phi i32 [ 0, %go ], [ %rn, %rnext ]
  %aa = phi <2 x float> [ <float 0.0, float 1.0>, %go ], [ %aan, %rnext ]
  %ab = phi <2 x float> [ <float 0.0, float 1.0>, %go ], [ %abn, %rnext ]
  %y = add i32 %y0, %r
  %vy = icmp ult i32 %y, 270
  br i1 %vy, label %rd, label %rnext
rd:
  %yo = mul i32 %y, 960
  %o = add i32 %yo, %cx8
  %wa = call <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32> %za, i32 %o, i32 0, i32 0)
  %wb = call <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32> %zb, i32 %o, i32 0, i32 0)
  %aa2 = call <2 x float> @row(<2 x i32> %wa, <2 x float> %aa)
  %ab2 = call <2 x float> @row(<2 x i32> %wb, <2 x float> %ab)
  br label %rnext
rnext:
  %aan = phi <2 x float> [ %aa, %rl ], [ %aa2, %rd ]
  %abn = phi <2 x float> [ %ab, %rl ], [ %ab2, %rd ]
  %rn = add i32 %r, 1
  %more = icmp ult i32 %rn, 4
  br i1 %more, label %rl, label %st
st:
  %mxa = extractelement <2 x float> %aan, i32 0
  %mna = extractelement <2 x float> %aan, i32 1
  %mxb = extractelement <2 x float> %abn, i32 0
  %mnb = extractelement <2 x float> %abn, i32 1
  %vz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  %pa = call i32 @pk(float %mxa, float %mna)
  %pb = call i32 @pk(float %mxb, float %mnb)
  %p0 = insertelement <2 x i32> undef, i32 %pa, i32 0
  %p1 = insertelement <2 x i32> %p0, i32 %pb, i32 1
  %ci = mul i32 %cy, 120
  %cc = add i32 %ci, %cx
  %c8 = shl i32 %cc, 3
  %so = add i32 %c8, 561152
  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> %p1, <4 x i32> %vz, i32 %so, i32 0, i32 0)
  %t4 = shl i32 %tid, 2
  %l0 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %t4
  store float %mxa, ptr addrspace(3) %l0, align 4
  %t41 = add i32 %t4, 1
  %l1 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %t41
  store float %mna, ptr addrspace(3) %l1, align 4
  %t42 = add i32 %t4, 2
  %l2 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %t42
  store float %mxb, ptr addrspace(3) %l2, align 4
  %t43 = add i32 %t4, 3
  %l3 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %t43
  store float %mnb, ptr addrspace(3) %l3, align 4
  br label %done
done:
  ret i32 1
}

; lanes 0..3: level-4 cell (2 gx + t % 2, 2 gy + t / 2) from the 4x4 level-2 cells of the group
define internal i32 @ph2(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %on = icmp ult i32 %tid, 4
  %qx = and i32 %tid, 1
  %qy = lshr i32 %tid, 1
  %gx2 = shl i32 %gx, 1
  %gy2 = shl i32 %gy, 1
  %c4x = add i32 %gx2, %qx
  %c4y = add i32 %gy2, %qy
  %vy = icmp ult i32 %c4y, 17
  %go0 = and i1 %on, %vy
  br i1 %go0, label %go, label %done
go:
  %bx = shl i32 %qx, 2
  %by = shl i32 %qy, 2
  br label %l
l:
  %i = phi i32 [ 0, %go ], [ %in, %l ]
  %m0 = phi float [ 0.0, %go ], [ %m0n, %l ]
  %n0 = phi float [ 1.0, %go ], [ %n0n, %l ]
  %m1 = phi float [ 0.0, %go ], [ %m1n, %l ]
  %n1 = phi float [ 1.0, %go ], [ %n1n, %l ]
  %ix = and i32 %i, 3
  %iy = lshr i32 %i, 2
  %lx = add i32 %bx, %ix
  %ly = add i32 %by, %iy
  %ly8 = shl i32 %ly, 3
  %lt = add i32 %ly8, %lx
  %b4 = shl i32 %lt, 2
  %p0 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %b4
  %v0 = load float, ptr addrspace(3) %p0, align 4
  %b41 = add i32 %b4, 1
  %p1 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %b41
  %v1 = load float, ptr addrspace(3) %p1, align 4
  %b42 = add i32 %b4, 2
  %p2 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %b42
  %v2 = load float, ptr addrspace(3) %p2, align 4
  %b43 = add i32 %b4, 3
  %p3 = getelementptr [256 x float], ptr addrspace(3) @lds, i32 0, i32 %b43
  %v3 = load float, ptr addrspace(3) %p3, align 4
  %m0n = call float @llvm.maxnum.f32(float %m0, float %v0)
  %n0n = call float @llvm.minnum.f32(float %n0, float %v1)
  %m1n = call float @llvm.maxnum.f32(float %m1, float %v2)
  %n1n = call float @llvm.minnum.f32(float %n1, float %v3)
  %in = add i32 %i, 1
  %more = icmp ult i32 %in, 16
  br i1 %more, label %l, label %st, !llvm.loop !1
st:
  %vz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  %pa = call i32 @pk(float %m0n, float %n0n)
  %pb = call i32 @pk(float %m1n, float %n1n)
  %q0 = insertelement <2 x i32> undef, i32 %pa, i32 0
  %q1 = insertelement <2 x i32> %q0, i32 %pb, i32 1
  %ci = mul i32 %c4y, 30
  %cc = add i32 %ci, %c4x
  %c8 = shl i32 %cc, 3
  %so = add i32 %c8, 626688
  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> %q1, <4 x i32> %vz, i32 %so, i32 0, i32 0)
  br label %done
done:
  ret i32 1
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
  ; ZCAM round 2: zero zg8's open-tile counter (V#ZCW +0x88F00) before zg8 runs (next dispatch)
  %zo0 = or i32 %gx, %gy
  %zo1 = or i32 %zo0, %tid
  %zf = icmp eq i32 %zo1, 0
  br i1 %zf, label %zc, label %zgo
zc:
  %zvz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 0, <4 x i32> %zvz, i32 560896, i32 0, i32 0)
  br label %zgo
zgo:
  %a = call i32 @ph1(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid)
  call void @bar()
  %b = call i32 @ph2(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid)
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
