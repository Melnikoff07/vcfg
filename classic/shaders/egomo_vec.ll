; user_sgprs=2
; tgid_y=1
; EGOMO pass 4 (egomo_vec): project the solved 3D camera pose (R, t, fx, fy) + real Z32F game depth into a 480x270
; 16_16 FLOAT motion field (ego_vec_raw). Dispatch (60, 34) groups of 64 lanes. Uses the exact F1q nearest-of-4 depth
; texel rule as xcam8.ll. When pose.ok == 0 or depth is invalid / behind camera A, writes {NaN, NaN} (no vector).
; Pure 7-bit ASCII, own code (MIT), 0 fdiv / 0 sqrt / 0 scratch.
; table (CV_EGO_TAB): +0x40 T# Z, +0x70 {zrev, seq, fx, fy}, +0xD0 V# ego_pose, +0xE0 V# ego_vec_raw
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 immarg, i32, i32, <8 x i32>, i32 immarg, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare <2 x half> @llvm.amdgcn.cvt.pkrtz(float, float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.amdgcn.rcp.f32(float)

define internal float @rcp(float %x) alwaysinline {
  %r = call float @llvm.amdgcn.rcp.f32(float %x)
  ret float %r
}

; ---- egovec begin (target independent: tools/tests/test_egomo.py runs this function on the host)
define internal <2 x float> @egovec(<12 x float> %rt, float %fx, float %fy, float %px, float %py, float %rho, i1 %zok) alwaysinline {
  %xs = fmul float %px, 0x3F51111120000000
  %xn = fadd float %xs, -1.0
  %ys = fmul float %py, 0x3F5E573AC0000000
  %yn = fsub float 1.0, %ys
  %ifx = call float @rcp(float %fx)
  %ify = call float @rcp(float %fy)
  %rx = fmul float %xn, %ifx
  %ry = fmul float %yn, %ify
  %r0 = extractelement <12 x float> %rt, i32 0
  %r1 = extractelement <12 x float> %rt, i32 1
  %r2 = extractelement <12 x float> %rt, i32 2
  %r3 = extractelement <12 x float> %rt, i32 3
  %r4 = extractelement <12 x float> %rt, i32 4
  %r5 = extractelement <12 x float> %rt, i32 5
  %r6 = extractelement <12 x float> %rt, i32 6
  %r7 = extractelement <12 x float> %rt, i32 7
  %r8 = extractelement <12 x float> %rt, i32 8
  %t0 = extractelement <12 x float> %rt, i32 9
  %t1 = extractelement <12 x float> %rt, i32 10
  %t2 = extractelement <12 x float> %rt, i32 11
  %x0 = fmul float %r0, %rx
  %x1 = fmul float %r1, %ry
  %xt = fmul float %rho, %t0
  %xs0 = fadd float %x0, %x1
  %xs1 = fadd float %r2, %xt
  %Px = fadd float %xs0, %xs1
  %y0 = fmul float %r3, %rx
  %y1 = fmul float %r4, %ry
  %yt = fmul float %rho, %t1
  %ys0 = fadd float %y0, %y1
  %ys1 = fadd float %r5, %yt
  %Py = fadd float %ys0, %ys1
  %z0 = fmul float %r6, %rx
  %z1 = fmul float %r7, %ry
  %zt = fmul float %rho, %t2
  %zs0 = fadd float %z0, %z1
  %zs1 = fadd float %r8, %zt
  %Pz = fadd float %zs0, %zs1
  %pok = fcmp ogt float %Pz, 0x3F1A36E2E0000000
  %ok = and i1 %zok, %pok
  %invz = call float @rcp(float %Pz)
  %qx = fmul float %Px, %invz
  %qy = fmul float %Py, %invz
  %xa = fmul float %qx, %fx
  %ya = fmul float %qy, %fy
  %dx = fsub float %xa, %xn
  %dy = fsub float %yn, %ya
  %vx0 = fmul float %dx, 960.0
  %vy0 = fmul float %dy, 540.0
  %vx = select i1 %ok, float %vx0, float 0x7FF8000000000000
  %vy = select i1 %ok, float %vy0, float 0x7FF8000000000000
  %v0 = insertelement <2 x float> undef, float %vx, i32 0
  %v = insertelement <2 x float> %v0, float %vy, i32 1
  ret <2 x float> %v
}
; ---- egovec end

define internal float @zkey(float %z, i1 %rev) alwaysinline {
  %n = fsub float 0.0, %z
  %k = select i1 %rev, float %z, float %n
  ret float %k
}

define internal float @zld(<8 x i32> %t, i32 %x, i32 %y) alwaysinline {
  %v = call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 1, i32 %x, i32 %y, <8 x i32> %t, i32 0, i32 0)
  %z = extractelement <4 x float> %v, i32 0
  ret float %z
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %cx = add i32 %gx8, %lx
  %cy = add i32 %gy8, %ly
  %inx = icmp ult i32 %cx, 480
  %iny = icmp ult i32 %cy, 270
  %in = and i1 %inx, %iny
  br i1 %in, label %check_pose, label %exit

check_pose:
  %pp = getelementptr i8, ptr addrspace(4) %tbl, i64 208
  %vp = load <4 x i32>, ptr addrspace(4) %pp, align 16, !invariant.load !0
  %po = getelementptr i8, ptr addrspace(4) %tbl, i64 224
  %vo = load <4 x i32>, ptr addrspace(4) %po, align 16, !invariant.load !0
  %row = mul i32 %cy, 480
  %idx = add i32 %row, %cx
  %o4 = shl i32 %idx, 2
  %pok_i = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp, i32 60, i32 0, i32 0)
  %pok = icmp ne i32 %pok_i, 0
  br i1 %pok, label %work, label %bad

bad:
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 2145419200, <4 x i32> %vo, i32 %o4, i32 0, i32 0)
  br label %exit

work:
  %pz = getelementptr i8, ptr addrspace(4) %tbl, i64 64
  %ts = load <8 x i32>, ptr addrspace(4) %pz, align 32, !invariant.load !0
  %pc = getelementptr i8, ptr addrspace(4) %tbl, i64 112
  %cn = load <4 x i32>, ptr addrspace(4) %pc, align 16, !invariant.load !0
  %zr = extractelement <4 x i32> %cn, i32 0
  %zrb = and i32 %zr, 1
  %rev = icmp ne i32 %zrb, 0
  %fxi = extractelement <4 x i32> %cn, i32 2
  %fyi = extractelement <4 x i32> %cn, i32 3
  %fx = bitcast i32 %fxi to float
  %fy = bitcast i32 %fyi to float
  %p0 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 0, i32 0, i32 0)
  %p1 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 16, i32 0, i32 0)
  %p2 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 32, i32 0, i32 0)
  %rt = shufflevector <4 x float> %p0, <4 x float> %p1, <8 x i32> <i32 0, i32 1, i32 2, i32 3, i32 4, i32 5, i32 6, i32 7>
  %p2x = shufflevector <4 x float> %p2, <4 x float> undef, <8 x i32> <i32 0, i32 1, i32 2, i32 3, i32 undef, i32 undef, i32 undef, i32 undef>
  %rt12 = shufflevector <8 x float> %rt, <8 x float> %p2x, <12 x i32> <i32 0, i32 1, i32 2, i32 3, i32 4, i32 5, i32 6, i32 7, i32 8, i32 9, i32 10, i32 11>

  %px = shl i32 %cx, 2
  %py = shl i32 %cy, 2
  %x1 = or i32 %px, 1
  %x3 = or i32 %px, 3
  %y1 = or i32 %py, 1
  %y3 = or i32 %py, 3
  %z0 = call float @zld(<8 x i32> %ts, i32 %x1, i32 %y1)
  %z1 = call float @zld(<8 x i32> %ts, i32 %x3, i32 %y1)
  %z2 = call float @zld(<8 x i32> %ts, i32 %x1, i32 %y3)
  %z3 = call float @zld(<8 x i32> %ts, i32 %x3, i32 %y3)
  %k0 = call float @zkey(float %z0, i1 %rev)
  %b0 = call float @llvm.maxnum.f32(float 0xFFF0000000000000, float %k0)
  %k1 = call float @zkey(float %z1, i1 %rev)
  %g1 = fcmp ogt float %k1, %b0
  %b1 = call float @llvm.maxnum.f32(float %b0, float %k1)
  %k2 = call float @zkey(float %z2, i1 %rev)
  %g2 = fcmp ogt float %k2, %b1
  %b2 = call float @llvm.maxnum.f32(float %b1, float %k2)
  %k3 = call float @zkey(float %z3, i1 %rev)
  %g3 = fcmp ogt float %k3, %b2
  %b3 = call float @llvm.maxnum.f32(float %b2, float %k3)
  %zok0 = fcmp ogt float %b3, 0xFFF0000000000000
  %za = select i1 %g1, float %z1, float %z0
  %xa = select i1 %g1, i32 %x3, i32 %x1
  %zb = select i1 %g2, float %z2, float %za
  %xb = select i1 %g2, i32 %x1, i32 %xa
  %ybb = select i1 %g2, i32 %y3, i32 %y1
  %zc = select i1 %g3, float %z3, float %zb
  %xc = select i1 %g3, i32 %x3, i32 %xb
  %yc = select i1 %g3, i32 %y3, i32 %ybb
  %zge0 = fcmp oge float %zc, 0.0
  %zle1 = fcmp ole float %zc, 1.0
  %zrng = and i1 %zge0, %zle1
  %zok = and i1 %zok0, %zrng
  %omz0 = fsub float 1.0, %zc
  %omz = call float @llvm.maxnum.f32(float %omz0, float 0.0)
  %rho = select i1 %rev, float %zc, float %omz
  %pxf0 = uitofp i32 %xc to float
  %pyf0 = uitofp i32 %yc to float
  %pxf = fadd float %pxf0, 0.5
  %pyf = fadd float %pyf0, 0.5
  %v = call <2 x float> @egovec(<12 x float> %rt12, float %fx, float %fy, float %pxf, float %pyf, float %rho, i1 %zok)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %pk = call <2 x half> @llvm.amdgcn.cvt.pkrtz(float %vx, float %vy)
  %pi = bitcast <2 x half> %pk to i32
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %pi, <4 x i32> %vo, i32 %o4, i32 0, i32 0)
  br label %exit

exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
