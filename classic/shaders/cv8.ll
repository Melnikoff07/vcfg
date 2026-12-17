; user_sgprs=2
; tgid_y=1
; CAMVEC (CAMCAP round 7, the 2.36 tier only, /data/bb_probe/camvec): the followed camera's static-world motion at the
; block centres of the tier's two searches, as CANDIDATES (me3c phase A lane 2, me1c slot 9); SAD still chooses.
; Dispatch 15 x 12 groups of 8x8 lanes: gy 0..8 = L1 blocks (120 x 68 of 16 px, centre (16 bx + 8, 16 by + 8)), gy 9..11
; = L3 blocks (30 x 17 of 64 px, centre (64 bx + 32, 64 by + 32)); other lanes idle.
; depth: the game's depth T# at the 4 texels (c -1 | +1, c -1 | +1) around the centre, the nearest one (reverse Z max,
; normal Z min: the rule of xcam8 / depth_near / F1q) = the centre's surface; sky (z = 0 reversed) is the far limit, so the
; vector is the camera's rotation only. The CPU folds the depth target's convention into H (camcb.c cam_hom_zfix_n).
; vector = camvec (xcam8's function, bit for bit): B -> A in display px; NaN = no vector (the point behind camera A).
; L3 blocks (me3: cur grid) at the block centre in B; L1 blocks (me1: MID grid) at the B pixel m - v / 2 (one fixed-point
; step from the centre m).
; out: float2 per block: CAM1 120 x 68 (65,280 B), CAM3 30 x 17 (4,080 B), row-major.
; table (the tier's CAMVEC table in the work): +0x00 T# game depth, +0x20 V# CAM1, +0x30 V# CAM3, +0x40 {zrev, 0, 0, 0},
;        +0x50 H (16 floats, row-major, jitter removed, z mapped)
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 immarg, i32, i32, <8 x i32>, i32 immarg, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2f32(<2 x float>, <4 x i32>, i32, i32, i32 immarg)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.amdgcn.rcp.f32(float)

; 1 / x (v_rcp_f32, 1 ulp; x > 1e-7 where the result is used; the host test defines it as an exact division)
define internal float @rcp(float %x) alwaysinline {
  %r = call float @llvm.amdgcn.rcp.f32(float %x)
  ret float %r
}

; ---- camvec begin (target independent: tools/tests/test_cammv.py runs this function on the host)
; display pixel centre (px, py) of frame B with depth z -> vector B -> A in display px; NaN when clip_A.w <= 1e-7
define internal <2 x float> @camvec(<16 x float> %h, float %px, float %py, float %z) alwaysinline {
  %xs = fmul float %px, 0x3F51111120000000
  %xn = fadd float %xs, -1.0
  %ys = fmul float %py, 0x3F5E573AC0000000
  %yn = fsub float 1.0, %ys
  %h0 = extractelement <16 x float> %h, i32 0
  %h1 = extractelement <16 x float> %h, i32 1
  %h2 = extractelement <16 x float> %h, i32 2
  %h3 = extractelement <16 x float> %h, i32 3
  %h4 = extractelement <16 x float> %h, i32 4
  %h5 = extractelement <16 x float> %h, i32 5
  %h6 = extractelement <16 x float> %h, i32 6
  %h7 = extractelement <16 x float> %h, i32 7
  %h12 = extractelement <16 x float> %h, i32 12
  %h13 = extractelement <16 x float> %h, i32 13
  %h14 = extractelement <16 x float> %h, i32 14
  %h15 = extractelement <16 x float> %h, i32 15
  %xa0 = fmul float %h0, %xn
  %xa1 = fmul float %h1, %yn
  %xa2 = fmul float %h2, %z
  %xb0 = fadd float %xa0, %xa1
  %xb1 = fadd float %xa2, %h3
  %cx = fadd float %xb0, %xb1
  %ya0 = fmul float %h4, %xn
  %ya1 = fmul float %h5, %yn
  %ya2 = fmul float %h6, %z
  %yb0 = fadd float %ya0, %ya1
  %yb1 = fadd float %ya2, %h7
  %cy = fadd float %yb0, %yb1
  %wa0 = fmul float %h12, %xn
  %wa1 = fmul float %h13, %yn
  %wa2 = fmul float %h14, %z
  %wb0 = fadd float %wa0, %wa1
  %wb1 = fadd float %wa2, %h15
  %cw = fadd float %wb0, %wb1
  %ok = fcmp ogt float %cw, 0x3E7AD7F2A0000000
  %rw = call float @rcp(float %cw)
  %xa = fmul float %cx, %rw
  %ya = fmul float %cy, %rw
  %dx = fsub float %xa, %xn
  %dy = fsub float %yn, %ya
  %vx0 = fmul float %dx, 960.0
  %vy0 = fmul float %dy, 540.0
  %vx = select i1 %ok, float %vx0, float 0x7FF8000000000000
  %vy = select i1 %ok, float %vy0, float 0x7FF8000000000000
  %r0 = insertelement <2 x float> undef, float %vx, i32 0
  %r = insertelement <2 x float> %r0, float %vy, i32 1
  ret <2 x float> %r
}
; ---- camvec end

; depth key: bigger = nearer in both conventions (reverse Z: z, normal Z: -z)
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
  %ts = load <8 x i32>, ptr addrspace(4) %tbl, align 32, !invariant.load !0
  %p1 = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %v1 = load <4 x i32>, ptr addrspace(4) %p1, align 16, !invariant.load !0
  %p3 = getelementptr i8, ptr addrspace(4) %tbl, i64 48
  %v3 = load <4 x i32>, ptr addrspace(4) %p3, align 16, !invariant.load !0
  %pc = getelementptr i8, ptr addrspace(4) %tbl, i64 64
  %cn = load <4 x i32>, ptr addrspace(4) %pc, align 16, !invariant.load !0
  %ph = getelementptr i8, ptr addrspace(4) %tbl, i64 80
  %h = load <16 x float>, ptr addrspace(4) %ph, align 16, !invariant.load !0
  %zr = extractelement <4 x i32> %cn, i32 0
  %rev = icmp ne i32 %zr, 0
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %isl3 = icmp uge i32 %gy, 9
  %gyl = sub i32 %gy, 9
  %gys = select i1 %isl3, i32 %gyl, i32 %gy
  %gy8 = shl i32 %gys, 3
  %bx = add i32 %gx8, %lx
  %by = add i32 %gy8, %ly
  %nw = select i1 %isl3, i32 30, i32 120
  %nh = select i1 %isl3, i32 17, i32 68
  %inx = icmp ult i32 %bx, %nw
  %iny = icmp ult i32 %by, %nh
  %in = and i1 %inx, %iny
  br i1 %in, label %work, label %exit
work:
  %sh = select i1 %isl3, i32 6, i32 4
  %half = select i1 %isl3, i32 32, i32 8
  %cxb = shl i32 %bx, %sh
  %cyb = shl i32 %by, %sh
  %cx = add i32 %cxb, %half
  %cy = add i32 %cyb, %half
  %x1 = sub i32 %cx, 1
  %x3 = add i32 %cx, 1
  %y1 = sub i32 %cy, 1
  %y3 = add i32 %cy, 1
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
  %za = select i1 %g1, float %z1, float %z0
  %zb = select i1 %g2, float %z2, float %za
  %zc = select i1 %g3, float %z3, float %zb
  %pxf0 = uitofp i32 %cx to float
  %pyf0 = uitofp i32 %cy to float
  %v0 = call <2 x float> @camvec(<16 x float> %h, float %pxf0, float %pyf0, float %zc)
  ; L1 blocks sit on me1's MID grid (A at m + v / 2, B at m - v / 2): evaluate the camera at the B pixel m - v0 / 2
  %v0x = extractelement <2 x float> %v0, i32 0
  %v0y = extractelement <2 x float> %v0, i32 1
  %hvx = fmul float %v0x, 0.5
  %hvy = fmul float %v0y, 0.5
  %pxb = fsub float %pxf0, %hvx
  %pyb = fsub float %pyf0, %hvy
  %vm1 = call <2 x float> @camvec(<16 x float> %h, float %pxb, float %pyb, float %zc)
  %v = select i1 %isl3, <2 x float> %v0, <2 x float> %vm1
  %row = mul i32 %by, %nw
  %idx = add i32 %row, %bx
  %o8 = shl i32 %idx, 3
  br i1 %isl3, label %st3, label %st1
st1:
  call void @llvm.amdgcn.raw.buffer.store.v2f32(<2 x float> %v, <4 x i32> %v1, i32 %o8, i32 0, i32 0)
  br label %exit
st3:
  call void @llvm.amdgcn.raw.buffer.store.v2f32(<2 x float> %v, <4 x i32> %v3, i32 %o8, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
