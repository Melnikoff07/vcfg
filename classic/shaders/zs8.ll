; user_sgprs=2
; tgid_y=1
; ZCAM (2.36 canvas tier only): camera-fit samples for egomo_solve from the tier's own block field + game depth.
; One lane per 24 px block of egomo's 80x45 sample grid (dispatch 10 x 6 groups of 8x8 lanes, rows >= 45 idle).
; Block centre c = (24 x + 12, 24 y + 12) is taken as the position in B (egomo_solve derives it from the index);
; the vector is the primary (first layer) vector of the 16 px F block under c + v0 / 2, v0 = the vector of the block
; under c (F is a mid-frame field: A at m + v/2, B at m - v/2, so the B -> A motion is +v).
; rho = max of the 4x4 quarter-grid near-depth cells of B around c (larger = nearer, 0 = far plane);
; w = 1 when the 16 cells are one surface (max <= sqrt(2) min; all 0 = sky counts), the 16 px windows at B(c) and
; A(c + v) are textured (variance of 16 2x2-mean luma taps > 0.012^2) and c + v is on screen; else 0.
; table (the slot's egomo table, CV_EGO_TAB): +0x00 T#A, +0x20 T#B, +0x60 S# (unnormalised), +0x80 V#F cur
;        (120x68 float2 packed), +0x90 V#ZB (480x270 FP16), +0xC0 V# ego_samp (3600 x {u, v, rho, w}, written)
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg, float, float, <8 x i32>, <4 x i32>, i1 immarg, i32 immarg, i32 immarg)
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float>, <4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)

; the primary vector of F block (bx, by), clamped to the 120x68 grid (ext8 @subv, first layer only)
define internal <2 x float> @prim(<4 x i32> %vf, i32 %bx0, i32 %by0) alwaysinline {
  %bxa = call i32 @llvm.smax.i32(i32 %bx0, i32 0)
  %bx = call i32 @llvm.smin.i32(i32 %bxa, i32 119)
  %bya = call i32 @llvm.smax.i32(i32 %by0, i32 0)
  %by = call i32 @llvm.smin.i32(i32 %bya, i32 67)
  %r = mul i32 %by, 120
  %i = add i32 %r, %bx
  %o = shl i32 %i, 3
  %raw = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vf, i32 %o, i32 0, i32 0)
  %fx = extractelement <2 x float> %raw, i32 0
  %fy = extractelement <2 x float> %raw, i32 1
  %bxi = bitcast float %fx to i32
  %byi = bitcast float %fy to i32
  %m = and i32 %bxi, 15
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
  %r0 = insertelement <2 x float> undef, float %v1x, i32 0
  %r1 = insertelement <2 x float> %r0, float %v1y, i32 1
  ret <2 x float> %r1
}

; near depth of quarter cell (qx, qy): FP16 at byte 2 (480 qy + qx)
define internal float @zq(<4 x i32> %vz, i32 %qx, i32 %qy) alwaysinline {
  %r = mul i32 %qy, 480
  %i = add i32 %r, %qx
  %b = shl i32 %i, 1
  %o = and i32 %b, -4
  %w = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o, i32 0, i32 0)
  %odd = and i32 %i, 1
  %sh = shl i32 %odd, 4
  %ws = lshr i32 %w, %sh
  %h16 = trunc i32 %ws to i16
  %h = bitcast i16 %h16 to half
  %f = fpext half %h to float
  ret float %f
}

; luma (mean RGB) of the 2x2 mean at the pixel corner (x, y)
define internal float @lum(<8 x i32> %t, <4 x i32> %sm, float %x, float %y) alwaysinline {
  %c = call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 15, float %x, float %y, <8 x i32> %t, <4 x i32> %sm, i1 false, i32 0, i32 0)
  %c0 = extractelement <4 x float> %c, i32 0
  %c1 = extractelement <4 x float> %c, i32 1
  %c2 = extractelement <4 x float> %c, i32 2
  %s0 = fadd float %c0, %c1
  %s1 = fadd float %s0, %c2
  %l = fmul float %s1, 0x3FD5555560000000 ; 1/3
  ret float %l
}

; variance of the 16 luma taps at (x, y) + {-6, -2, 2, 6}^2
define internal float @tvar(<8 x i32> %t, <4 x i32> %sm, float %x, float %y) alwaysinline {
entry:
  br label %lp
lp:
  %k = phi i32 [ 0, %entry ], [ %k1, %lp ]
  %s = phi float [ 0.0, %entry ], [ %sn, %lp ]
  %q = phi float [ 0.0, %entry ], [ %qn, %lp ]
  %kx = and i32 %k, 3
  %ky = lshr i32 %k, 2
  %kxf = sitofp i32 %kx to float
  %kyf = sitofp i32 %ky to float
  %dx0 = fmul float %kxf, 4.0
  %dy0 = fmul float %kyf, 4.0
  %dx = fadd float %dx0, -6.0
  %dy = fadd float %dy0, -6.0
  %px = fadd float %x, %dx
  %py = fadd float %y, %dy
  %l = call float @lum(<8 x i32> %t, <4 x i32> %sm, float %px, float %py)
  %sn = fadd float %s, %l
  %l2 = fmul float %l, %l
  %qn = fadd float %q, %l2
  %k1 = add i32 %k, 1
  %c = icmp ult i32 %k1, 16
  br i1 %c, label %lp, label %done, !llvm.loop !1
done:
  %m1 = fmul float %sn, 0.0625
  %m2 = fmul float %qn, 0.0625
  %mm = fmul float %m1, %m1
  %v = fsub float %m2, %mm
  ret float %v
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %x = add i32 %gx8, %lx
  %y = add i32 %gy8, %ly
  %in = icmp ult i32 %y, 45
  br i1 %in, label %work, label %exit
work:
  %ta = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %ptb = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %tb = load <8 x i32>, ptr addrspace(4) %ptb, align 32, !invariant.load !0
  %psm = getelementptr i8, ptr addrspace(4) %tbl, i64 96
  %sm = load <4 x i32>, ptr addrspace(4) %psm, align 16, !invariant.load !0
  %pf = getelementptr i8, ptr addrspace(4) %tbl, i64 128
  %vf = load <4 x i32>, ptr addrspace(4) %pf, align 16, !invariant.load !0
  %pz = getelementptr i8, ptr addrspace(4) %tbl, i64 144
  %vz = load <4 x i32>, ptr addrspace(4) %pz, align 16, !invariant.load !0
  %ps = getelementptr i8, ptr addrspace(4) %tbl, i64 192
  %vs = load <4 x i32>, ptr addrspace(4) %ps, align 16, !invariant.load !0
  %cxi0 = mul i32 %x, 24
  %cyi0 = mul i32 %y, 24
  %cxi = add i32 %cxi0, 12
  %cyi = add i32 %cyi0, 12
  %cx = sitofp i32 %cxi to float
  %cy = sitofp i32 %cyi to float
  ; v0 = the vector of the block under c, v = the vector of the block under c + v0 / 2
  %b0x = lshr i32 %cxi, 4
  %b0y = lshr i32 %cyi, 4
  %v0 = call <2 x float> @prim(<4 x i32> %vf, i32 %b0x, i32 %b0y)
  %v0x = extractelement <2 x float> %v0, i32 0
  %v0y = extractelement <2 x float> %v0, i32 1
  %hx = fmul float %v0x, 0.5
  %hy = fmul float %v0y, 0.5
  %mx = fadd float %cx, %hx
  %my = fadd float %cy, %hy
  %mxs = fmul float %mx, 0.0625
  %mys = fmul float %my, 0.0625
  %mxf = call float @llvm.maxnum.f32(float %mxs, float 0.0)
  %myf = call float @llvm.maxnum.f32(float %mys, float 0.0)
  %mxc = call float @llvm.minnum.f32(float %mxf, float 119.0)
  %myc = call float @llvm.minnum.f32(float %myf, float 67.0)
  %b1x = fptosi float %mxc to i32
  %b1y = fptosi float %myc to i32
  %v = call <2 x float> @prim(<4 x i32> %vf, i32 %b1x, i32 %b1y)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  ; depth of B around c: quarter cells (6 x + 1 .. 6 x + 4, 6 y + 1 .. 6 y + 4)
  %qx0 = mul i32 %x, 6
  %qy0 = mul i32 %y, 6
  br label %zl
zl:
  %k = phi i32 [ 0, %work ], [ %k1, %zl ]
  %zmx = phi float [ 0.0, %work ], [ %zmxn, %zl ]
  %zmn = phi float [ 1.0, %work ], [ %zmnn, %zl ]
  %kx = and i32 %k, 3
  %ky = lshr i32 %k, 2
  %qxa = add i32 %qx0, %kx
  %qya = add i32 %qy0, %ky
  %qx = add i32 %qxa, 1
  %qy = add i32 %qya, 1
  %z = call float @zq(<4 x i32> %vz, i32 %qx, i32 %qy)
  %zs0 = call float @llvm.maxnum.f32(float %z, float 0.0)
  %zs = call float @llvm.minnum.f32(float %zs0, float 1.0)
  %zmxn = call float @llvm.maxnum.f32(float %zmx, float %zs)
  %zmnn = call float @llvm.minnum.f32(float %zmn, float %zs)
  %k1 = add i32 %k, 1
  %kc = icmp ult i32 %k1, 16
  br i1 %kc, label %zl, label %zd, !llvm.loop !1
zd:
  %lim = fmul float %zmnn, 0x3FF6A09E60000000 ; sqrt(2)
  %uni = fcmp ole float %zmxn, %lim
  ; texture at B(c) and A(c + v); c + v on screen with the 8 px window
  %ax = fadd float %cx, %vx
  %ay = fadd float %cy, %vy
  %ix0 = fcmp oge float %ax, 8.0
  %ix1 = fcmp ole float %ax, 1912.0
  %iy0 = fcmp oge float %ay, 8.0
  %iy1 = fcmp ole float %ay, 1072.0
  %i0 = and i1 %ix0, %ix1
  %i1 = and i1 %iy0, %iy1
  %ins = and i1 %i0, %i1
  %go = and i1 %uni, %ins
  br i1 %go, label %tex, label %st
tex:
  %varb = call float @tvar(<8 x i32> %tb, <4 x i32> %sm, float %cx, float %cy)
  %vara = call float @tvar(<8 x i32> %ta, <4 x i32> %sm, float %ax, float %ay)
  %tbo = fcmp ogt float %varb, 0x3F22DFD6A0000000 ; 0.000144 = 0.012^2
  %tao = fcmp ogt float %vara, 0x3F22DFD6A0000000
  %tok = and i1 %tbo, %tao
  br label %st
st:
  %ok = phi i1 [ false, %zd ], [ %tok, %tex ]
  %w = select i1 %ok, float 1.0, float 0.0
  %o0 = insertelement <4 x float> undef, float %vx, i32 0
  %o1 = insertelement <4 x float> %o0, float %vy, i32 1
  %o2 = insertelement <4 x float> %o1, float %zmxn, i32 2
  %o3 = insertelement <4 x float> %o2, float %w, i32 3
  %row = mul i32 %y, 80
  %idx = add i32 %row, %x
  %off = shl i32 %idx, 4
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %o3, <4 x i32> %vs, i32 %off, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
