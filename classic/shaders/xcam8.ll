; user_sgprs=2
; tgid_y=1
; cam_mv (camnet): camera-derived motion of the static world for the canvas game-vector path. Only dispatched when
; /data/bb_probe/cam_mv is on, the game has no velocity target, the game's depth is read this frame and the camera
; matrices of frames A (T-1) and B (T) passed the CPU checks (canvas_live.h, camcb.c cam_mv_table). One lane per quarter
; cell of the 480 x 270 grid, dispatch (60, 34) groups of 8x8 lanes (the last 2 rows idle). Per cell: the nearest of
; the 4 depth texels (1 | 3, 1 | 3) of the cell (the rule of depth_near / F1q: reverse Z max, normal Z min, the first on
; a tie, a NaN sample never wins), its display pixel centre p, x = p.x / 960 - 1, y = 1 - p.y / 540, z = the game's
; depth value; clip_A = H * [x, y, z, 1] (H = M_A * M_B^-1 in double on the CPU, TAA jitter removed from both, the
; scale of the homogeneous map normalised): the vector B -> A in display px is ((xA - x) * 960, (y - yA) * 540). It does
; not depend on standard / reversed / infinite Z: z is the value the game's own projection wrote. Out: 16_16 FLOAT
; {vx, vy} per cell (4 bytes, row-major 480 x 270), read by gmv_splat_w / pcnet._vel as a gv_wide target of 1/4 the
; display size with the decode a = 1, b = 0. No valid depth or the point behind camera A: NaN (= no vector there).
; table: +0x00 T# game depth (CV_ZTEX), +0x20 V# out, +0x30 {zrev, 0, 0, 0}, +0x40 H (16 floats, row-major)
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 immarg, i32, i32, <8 x i32>, i32 immarg, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare <2 x half> @llvm.amdgcn.cvt.pkrtz(float, float)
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
  %po = getelementptr i8, ptr addrspace(4) %tbl, i64 32
  %vo = load <4 x i32>, ptr addrspace(4) %po, align 16, !invariant.load !0
  %pc = getelementptr i8, ptr addrspace(4) %tbl, i64 48
  %cn = load <4 x i32>, ptr addrspace(4) %pc, align 16, !invariant.load !0
  %ph = getelementptr i8, ptr addrspace(4) %tbl, i64 64
  %h = load <16 x float>, ptr addrspace(4) %ph, align 16, !invariant.load !0
  %zr = extractelement <4 x i32> %cn, i32 0
  %rev = icmp ne i32 %zr, 0
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %cx = add i32 %gx8, %lx
  %cy = add i32 %gy8, %ly
  %inx = icmp ult i32 %cx, 480
  %iny = icmp ult i32 %cy, 270
  %in = and i1 %inx, %iny
  br i1 %in, label %work, label %exit
work:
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
  ; _f1q_pick: best = maxnum(-inf, key0) (NaN -> -inf), then the strictly bigger key wins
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
  %xa = select i1 %g1, i32 %x3, i32 %x1
  %zb = select i1 %g2, float %z2, float %za
  %xb = select i1 %g2, i32 %x1, i32 %xa
  %ybb = select i1 %g2, i32 %y3, i32 %y1
  %zc = select i1 %g3, float %z3, float %zb
  %xc = select i1 %g3, i32 %x3, i32 %xb
  %yc = select i1 %g3, i32 %y3, i32 %ybb
  %pxf0 = uitofp i32 %xc to float
  %pyf0 = uitofp i32 %yc to float
  %pxf = fadd float %pxf0, 0.5
  %pyf = fadd float %pyf0, 0.5
  %v = call <2 x float> @camvec(<16 x float> %h, float %pxf, float %pyf, float %zc)
  %vx = extractelement <2 x float> %v, i32 0
  %vy = extractelement <2 x float> %v, i32 1
  %pk = call <2 x half> @llvm.amdgcn.cvt.pkrtz(float %vx, float %vy)
  %pi = bitcast <2 x half> %pk to i32
  %row = mul i32 %cy, 480
  %idx = add i32 %row, %cx
  %o4 = shl i32 %idx, 2
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %pi, <4 x i32> %vo, i32 %o4, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
