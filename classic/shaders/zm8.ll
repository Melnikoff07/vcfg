; user_sgprs=2
; tgid_y=1
; ZCAM (2.36 canvas tier only): egomo_solve's pose (ego_pose_t: R[9], t[3], fx, fy, inl, ok) into the pixel-space
; camera model of zc8: x_A ~ H x_B + rho t (homogeneous 1920x1080 px, y down), 16 floats
; {H[9] row-major, t[3], rs = 1, inl, ok as float, 0}. One lane (dispatch 1 x 1, lane 0 works).
; With d = D N x (N: px -> normalised, x right / y up; D = diag(1/fx, 1/fy, 1)) and x' = N^-1 D^-1 P (egomo_vec @egovec):
;   M[i][j] = s_i R[i][j] / s_j, s = (fx, fy, 1);  G = M N: G0 = M0 / 960, G1 = -M1 / 540, G2 = -M0 + M1 + M2 (columns);
;   H row 0 = 960 (G row 0 + G row 2), H row 1 = 540 (G row 2 - G row 1), H row 2 = G row 2;
;   t = (960 (fx t0 + t2), 540 (t2 - fy t1), t2).
; table (the slot's egomo table, CV_EGO_TAB): +0xD0 V# ego_pose (read), +0xE0 V#ZCM (written)
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float>, <4 x i32>, i32, i32, i32 immarg)
declare float @llvm.amdgcn.rcp.f32(float)

; G row i from M row i = (a, b, c): (a / 960, -b / 540, -a + b + c)
define internal <3 x float> @grow(float %a, float %b, float %c) alwaysinline {
  %g0 = fmul float %a, 0x3F51111120000000 ; 1/960
  %g1 = fmul float %b, 0xBF5E573AC0000000 ; -1/540
  %s = fsub float %b, %a
  %g2 = fadd float %s, %c
  %r0 = insertelement <3 x float> undef, float %g0, i32 0
  %r1 = insertelement <3 x float> %r0, float %g1, i32 1
  %r2 = insertelement <3 x float> %r1, float %g2, i32 2
  ret <3 x float> %r2
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %is0 = icmp eq i32 %tid, 0
  br i1 %is0, label %work, label %exit
work:
  %pp = getelementptr i8, ptr addrspace(4) %tbl, i64 208
  %vp = load <4 x i32>, ptr addrspace(4) %pp, align 16, !invariant.load !0
  %pm = getelementptr i8, ptr addrspace(4) %tbl, i64 224
  %vm = load <4 x i32>, ptr addrspace(4) %pm, align 16, !invariant.load !0
  %a = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 0, i32 0, i32 0)
  %b = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 16, i32 0, i32 0)
  %c = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 32, i32 0, i32 0)
  %d = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 48, i32 0, i32 0)
  %r0 = extractelement <4 x float> %a, i32 0
  %r1 = extractelement <4 x float> %a, i32 1
  %r2 = extractelement <4 x float> %a, i32 2
  %r3 = extractelement <4 x float> %a, i32 3
  %r4 = extractelement <4 x float> %b, i32 0
  %r5 = extractelement <4 x float> %b, i32 1
  %r6 = extractelement <4 x float> %b, i32 2
  %r7 = extractelement <4 x float> %b, i32 3
  %r8 = extractelement <4 x float> %c, i32 0
  %t0 = extractelement <4 x float> %c, i32 1
  %t1 = extractelement <4 x float> %c, i32 2
  %t2 = extractelement <4 x float> %c, i32 3
  %fx = extractelement <4 x float> %d, i32 0
  %fy = extractelement <4 x float> %d, i32 1
  %inl = extractelement <4 x float> %d, i32 2
  %okf = extractelement <4 x float> %d, i32 3
  %oki = bitcast float %okf to i32
  %okp = icmp ne i32 %oki, 0
  ; the stand's acceptance (cam.py CFG min_ratio): a model with fewer than 40 % inliers is no model
  %okq = fcmp oge float %inl, 0x3FD99999A0000000
  %okb = and i1 %okp, %okq
  %ok = select i1 %okb, float 1.0, float 0.0
  %ifx = call float @llvm.amdgcn.rcp.f32(float %fx)
  %ify = call float @llvm.amdgcn.rcp.f32(float %fy)
  ; M = S R S^-1
  %fxy = fmul float %fx, %ify
  %fyx = fmul float %fy, %ifx
  %m01 = fmul float %r1, %fxy
  %m02 = fmul float %r2, %fx
  %m10 = fmul float %r3, %fyx
  %m12 = fmul float %r5, %fy
  %m20 = fmul float %r6, %ifx
  %m21 = fmul float %r7, %ify
  %g0 = call <3 x float> @grow(float %r0, float %m01, float %m02)
  %g1 = call <3 x float> @grow(float %m10, float %r4, float %m12)
  %g2 = call <3 x float> @grow(float %m20, float %m21, float %r8)
  %s02 = fadd <3 x float> %g0, %g2
  %h0 = fmul <3 x float> %s02, <float 960.0, float 960.0, float 960.0>
  %d21 = fsub <3 x float> %g2, %g1
  %h1 = fmul <3 x float> %d21, <float 540.0, float 540.0, float 540.0>
  %h00 = extractelement <3 x float> %h0, i32 0
  %h01 = extractelement <3 x float> %h0, i32 1
  %h02 = extractelement <3 x float> %h0, i32 2
  %h10 = extractelement <3 x float> %h1, i32 0
  %h11 = extractelement <3 x float> %h1, i32 1
  %h12 = extractelement <3 x float> %h1, i32 2
  %h20 = extractelement <3 x float> %g2, i32 0
  %h21 = extractelement <3 x float> %g2, i32 1
  %h22 = extractelement <3 x float> %g2, i32 2
  %tx0 = fmul float %fx, %t0
  %tx1 = fadd float %tx0, %t2
  %tx = fmul float %tx1, 960.0
  %ty0 = fmul float %fy, %t1
  %ty1 = fsub float %t2, %ty0
  %ty = fmul float %ty1, 540.0
  %o00 = insertelement <4 x float> undef, float %h00, i32 0
  %o01 = insertelement <4 x float> %o00, float %h01, i32 1
  %o02 = insertelement <4 x float> %o01, float %h02, i32 2
  %o03 = insertelement <4 x float> %o02, float %h10, i32 3
  %o10 = insertelement <4 x float> undef, float %h11, i32 0
  %o11 = insertelement <4 x float> %o10, float %h12, i32 1
  %o12 = insertelement <4 x float> %o11, float %h20, i32 2
  %o13 = insertelement <4 x float> %o12, float %h21, i32 3
  %o20 = insertelement <4 x float> undef, float %h22, i32 0
  %o21 = insertelement <4 x float> %o20, float %tx, i32 1
  %o22 = insertelement <4 x float> %o21, float %ty, i32 2
  %o23 = insertelement <4 x float> %o22, float %t2, i32 3
  %o30 = insertelement <4 x float> undef, float 1.0, i32 0
  %o31 = insertelement <4 x float> %o30, float %inl, i32 1
  %o32 = insertelement <4 x float> %o31, float %ok, i32 2
  %o33 = insertelement <4 x float> %o32, float 0.0, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %o03, <4 x i32> %vm, i32 0, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %o13, <4 x i32> %vm, i32 16, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %o23, <4 x i32> %vm, i32 32, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %o33, <4 x i32> %vm, i32 48, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
