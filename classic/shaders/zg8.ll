; user_sgprs=2
; tgid_y=1
; zg8 (ZCAM mode 2, 2.36 canvas tier only, after zm8, before the warp): the tile gate of zc8, one LANE per 8 px tile.
; Dispatch 30 x 17 groups of 8x8 lanes; tile (tx, ty) = (8 gx + tid % 8, 8 gy + tid / 8), ty < 135.
; Writes one byte per tile to V#ZCW (+0x250) +0x81000 + ty * 240 + tx: 1 = zc8 runs the rule there, 0 = zc8's group returns.
; Model not present (flags +0x2F0 bit 1) or ok == 0 -> every byte 0 (zc8 then changes nothing).
; Round 2: each open tile is also appended to zc8's work list: slot = atomic add of 1 on the counter at +0x88F00
; (zeroed by zd8), entry at +0x9A000 + 4 slot = tx | ty << 16 (order arbitrary; zc8's result does not depend on it).
; Conservative bound (model: E:/ngfg/port/scan/zc8/zc8ref.py zg8, checked 0 overrides lost on the check frames):
;   D = {0, V2 of the tile's 32 px block, prim + sec of the 3x3 16 px blocks around the tile's block} holds every field
;   candidate and every 2.36 corner vector. Per v in D: max / min of qA over the cells of the tile's deciding px + v/2
;   and of qB over - v/2 (<= 3x3 cells) -> hi_D = max_v min(max A, max B), rho_hi = max of every such max.
;   eA / eB / eW: the box of e over the tile's 4 corner deciding px x {rho 0, rho_hi} (8 e evaluations) + 1 px:
;   hi_E = min(max qA over A + box, max qB over B - box). hi = max(hi_D, hi_E).
;   lo (lower bound of the current layer): min of the v = 0 windows and of ONE box per map: the bounding box of the
;   18 block vectors' windows grown by g = max(Mx / 8, 1) px (Mx = max |component| over them), via the mips: a 2.36
;   corner is a block vector, and 2.36's bilinear vector on a coherent px is within spr / 2 <= max(vm4 / 16, 1) <= g
;   px of each of its corners. A D vector whose two cell windows equal the previous queried pair is skipped.
;   Every window = 9 loads issued together; no LDS (occupancy set by VGPRs only).
;   gate = e not finite or log2(hi) > log2(lo) + .3 (the rule's own comparison form).
;   ASSUMPTION (GUESS, as zk.gate_map): e is monotone in rho per axis on [0, rho_hi] and near-affine over a tile
;   (brute force: zc8/mono_check.py).
; Box queries: level 0 (the FP16 map) if the box spans <= 3x3 cells, else zm8's level 2 (4x4 cells) if <= 3x3 of those,
; else level 4 (16x16 cells), else (max 1, min 0) = open. No division.
target triple = "amdgcn--"
declare <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i8(i8, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32>, i32, i32 immarg)
declare float @llvm.amdgcn.rcp.f32(float)
declare float @llvm.floor.f32(float)
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.log2.f32(float)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)

define internal <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 %o) alwaysinline {
  %p = getelementptr i8, ptr addrspace(4) %tbl, i64 %o
  %v = load <4 x i32>, ptr addrspace(4) %p, align 16, !invariant.load !0
  ret <4 x i32> %v
}

define internal <2 x float> @ldF(<4 x i32> %vf, i32 %ix, i32 %iy) alwaysinline {
  %r = mul i32 %iy, 120
  %i = add i32 %r, %ix
  %o = shl i32 %i, 3
  %v = call <2 x float> @llvm.amdgcn.raw.buffer.load.v2f32(<4 x i32> %vf, i32 %o, i32 0, i32 0)
  ret <2 x float> %v
}

define internal <4 x float> @dec(<2 x float> %w) alwaysinline {
  %x = extractelement <2 x float> %w, i32 0
  %y = extractelement <2 x float> %w, i32 1
  %bx = bitcast float %x to i32
  %by = bitcast float %y to i32
  %m = and i32 %bx, 15
  %ms = icmp ne i32 %m, 0
  %v1xb = and i32 %bx, -4096
  %v1yb = and i32 %by, -256
  %v1x = bitcast i32 %v1xb to float
  %v1y = bitcast i32 %v1yb to float
  %ax = call float @llvm.fabs.f32(float %v1x)
  %ay = call float @llvm.fabs.f32(float %v1y)
  %zx = fcmp ole float %ax, 0.0625
  %zy = fcmp ole float %ay, 0.0625
  %v1xz = select i1 %zx, float 0.0, float %v1x
  %v1yz = select i1 %zy, float 0.0, float %v1y
  %px = select i1 %ms, float %v1xz, float %x
  %py = select i1 %ms, float %v1yz, float %y
  %cxs = shl i32 %bx, 20
  %cxa = ashr i32 %cxs, 24
  %cx2 = shl i32 %cxa, 1
  %cxf = sitofp i32 %cx2 to float
  %cys = shl i32 %by, 24
  %cya = ashr i32 %cys, 24
  %cy2 = shl i32 %cya, 1
  %cyf = sitofp i32 %cy2 to float
  %sx = select i1 %ms, float %cxf, float %px
  %sy = select i1 %ms, float %cyf, float %py
  %r0 = insertelement <4 x float> undef, float %px, i32 0
  %r1 = insertelement <4 x float> %r0, float %py, i32 1
  %r2 = insertelement <4 x float> %r1, float %sx, i32 2
  %r3 = insertelement <4 x float> %r2, float %sy, i32 3
  ret <4 x float> %r3
}

define internal i32 @qcell(float %x, float %hi) alwaysinline {
  %a = fadd float %x, 0.5
  %b = fmul float %a, 0.25
  %f = call float @llvm.floor.f32(float %b)
  %m = call float @llvm.maxnum.f32(float %f, float 0.0)
  %c = call float @llvm.minnum.f32(float %m, float %hi)
  %i = fptosi float %c to i32
  ret i32 %i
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

; {max, min} over the cells hit by full-res x in [xl, xh], y in [yl, yh] of map m (0 = A, 1 = B)
define internal <2 x float> @c9(<4 x i32> %zm, i32 %cx0, i32 %cx1, i32 %cy0, i32 %cy1) alwaysinline {
; 9 level-0 cells [cx0, cx1] x [cy0, cy1] (<= 3 per axis; repeats clamp), all loads issued before the reduction
  %y0a = add i32 %cy0, 0
  %y0 = call i32 @llvm.smin.i32(i32 %y0a, i32 %cy1)
  %x0a = add i32 %cx0, 0
  %x0 = call i32 @llvm.smin.i32(i32 %x0a, i32 %cx1)
  %r0 = mul i32 %y0, 480
  %c0 = add i32 %r0, %x0
  %oa0 = shl i32 %c0, 1
  %o0 = and i32 %oa0, -4
  %w0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o0, i32 0, i32 0)
  %y1a = add i32 %cy0, 0
  %y1 = call i32 @llvm.smin.i32(i32 %y1a, i32 %cy1)
  %x1a = add i32 %cx0, 1
  %x1 = call i32 @llvm.smin.i32(i32 %x1a, i32 %cx1)
  %r1 = mul i32 %y1, 480
  %c1 = add i32 %r1, %x1
  %oa1 = shl i32 %c1, 1
  %o1 = and i32 %oa1, -4
  %w1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o1, i32 0, i32 0)
  %y2a = add i32 %cy0, 0
  %y2 = call i32 @llvm.smin.i32(i32 %y2a, i32 %cy1)
  %x2a = add i32 %cx0, 2
  %x2 = call i32 @llvm.smin.i32(i32 %x2a, i32 %cx1)
  %r2 = mul i32 %y2, 480
  %c2 = add i32 %r2, %x2
  %oa2 = shl i32 %c2, 1
  %o2 = and i32 %oa2, -4
  %w2 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o2, i32 0, i32 0)
  %y3a = add i32 %cy0, 1
  %y3 = call i32 @llvm.smin.i32(i32 %y3a, i32 %cy1)
  %x3a = add i32 %cx0, 0
  %x3 = call i32 @llvm.smin.i32(i32 %x3a, i32 %cx1)
  %r3 = mul i32 %y3, 480
  %c3 = add i32 %r3, %x3
  %oa3 = shl i32 %c3, 1
  %o3 = and i32 %oa3, -4
  %w3 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o3, i32 0, i32 0)
  %y4a = add i32 %cy0, 1
  %y4 = call i32 @llvm.smin.i32(i32 %y4a, i32 %cy1)
  %x4a = add i32 %cx0, 1
  %x4 = call i32 @llvm.smin.i32(i32 %x4a, i32 %cx1)
  %r4 = mul i32 %y4, 480
  %c4 = add i32 %r4, %x4
  %oa4 = shl i32 %c4, 1
  %o4 = and i32 %oa4, -4
  %w4 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o4, i32 0, i32 0)
  %y5a = add i32 %cy0, 1
  %y5 = call i32 @llvm.smin.i32(i32 %y5a, i32 %cy1)
  %x5a = add i32 %cx0, 2
  %x5 = call i32 @llvm.smin.i32(i32 %x5a, i32 %cx1)
  %r5 = mul i32 %y5, 480
  %c5 = add i32 %r5, %x5
  %oa5 = shl i32 %c5, 1
  %o5 = and i32 %oa5, -4
  %w5 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o5, i32 0, i32 0)
  %y6a = add i32 %cy0, 2
  %y6 = call i32 @llvm.smin.i32(i32 %y6a, i32 %cy1)
  %x6a = add i32 %cx0, 0
  %x6 = call i32 @llvm.smin.i32(i32 %x6a, i32 %cx1)
  %r6 = mul i32 %y6, 480
  %c6 = add i32 %r6, %x6
  %oa6 = shl i32 %c6, 1
  %o6 = and i32 %oa6, -4
  %w6 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o6, i32 0, i32 0)
  %y7a = add i32 %cy0, 2
  %y7 = call i32 @llvm.smin.i32(i32 %y7a, i32 %cy1)
  %x7a = add i32 %cx0, 1
  %x7 = call i32 @llvm.smin.i32(i32 %x7a, i32 %cx1)
  %r7 = mul i32 %y7, 480
  %c7 = add i32 %r7, %x7
  %oa7 = shl i32 %c7, 1
  %o7 = and i32 %oa7, -4
  %w7 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o7, i32 0, i32 0)
  %y8a = add i32 %cy0, 2
  %y8 = call i32 @llvm.smin.i32(i32 %y8a, i32 %cy1)
  %x8a = add i32 %cx0, 2
  %x8 = call i32 @llvm.smin.i32(i32 %x8a, i32 %cx1)
  %r8 = mul i32 %y8, 480
  %c8 = add i32 %r8, %x8
  %oa8 = shl i32 %c8, 1
  %o8 = and i32 %oa8, -4
  %w8 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %zm, i32 %o8, i32 0, i32 0)
  %s0a = and i32 %c0, 1
  %s0 = shl i32 %s0a, 4
  %ws0 = lshr i32 %w0, %s0
  %v0 = call float @h2f(i32 %ws0)
  %s1a = and i32 %c1, 1
  %s1 = shl i32 %s1a, 4
  %ws1 = lshr i32 %w1, %s1
  %v1 = call float @h2f(i32 %ws1)
  %s2a = and i32 %c2, 1
  %s2 = shl i32 %s2a, 4
  %ws2 = lshr i32 %w2, %s2
  %v2 = call float @h2f(i32 %ws2)
  %s3a = and i32 %c3, 1
  %s3 = shl i32 %s3a, 4
  %ws3 = lshr i32 %w3, %s3
  %v3 = call float @h2f(i32 %ws3)
  %s4a = and i32 %c4, 1
  %s4 = shl i32 %s4a, 4
  %ws4 = lshr i32 %w4, %s4
  %v4 = call float @h2f(i32 %ws4)
  %s5a = and i32 %c5, 1
  %s5 = shl i32 %s5a, 4
  %ws5 = lshr i32 %w5, %s5
  %v5 = call float @h2f(i32 %ws5)
  %s6a = and i32 %c6, 1
  %s6 = shl i32 %s6a, 4
  %ws6 = lshr i32 %w6, %s6
  %v6 = call float @h2f(i32 %ws6)
  %s7a = and i32 %c7, 1
  %s7 = shl i32 %s7a, 4
  %ws7 = lshr i32 %w7, %s7
  %v7 = call float @h2f(i32 %ws7)
  %s8a = and i32 %c8, 1
  %s8 = shl i32 %s8a, 4
  %ws8 = lshr i32 %w8, %s8
  %v8 = call float @h2f(i32 %ws8)
  %mx0 = call float @llvm.maxnum.f32(float %v0, float %v1)
  %mn0 = call float @llvm.minnum.f32(float %v0, float %v1)
  %mx1 = call float @llvm.maxnum.f32(float %mx0, float %v2)
  %mn1 = call float @llvm.minnum.f32(float %mn0, float %v2)
  %mx2 = call float @llvm.maxnum.f32(float %mx1, float %v3)
  %mn2 = call float @llvm.minnum.f32(float %mn1, float %v3)
  %mx3 = call float @llvm.maxnum.f32(float %mx2, float %v4)
  %mn3 = call float @llvm.minnum.f32(float %mn2, float %v4)
  %mx4 = call float @llvm.maxnum.f32(float %mx3, float %v5)
  %mn4 = call float @llvm.minnum.f32(float %mn3, float %v5)
  %mx5 = call float @llvm.maxnum.f32(float %mx4, float %v6)
  %mn5 = call float @llvm.minnum.f32(float %mn4, float %v6)
  %mx6 = call float @llvm.maxnum.f32(float %mx5, float %v7)
  %mn6 = call float @llvm.minnum.f32(float %mn5, float %v7)
  %mx7 = call float @llvm.maxnum.f32(float %mx6, float %v8)
  %mn7 = call float @llvm.minnum.f32(float %mn6, float %v8)
  %q0 = insertelement <2 x float> undef, float %mx7, i32 0
  %q1 = insertelement <2 x float> %q0, float %mn7, i32 1
  ret <2 x float> %q1
}

define internal <2 x float> @m9(<4 x i32> %vz, i32 %base, i32 %pitch, i32 %cx0, i32 %cx1, i32 %cy0, i32 %cy1) alwaysinline {
; 9 mip cells {max, min} (FP16 pair per word at base + 8 cell), all loads issued before the reduction
  %y0a = add i32 %cy0, 0
  %y0 = call i32 @llvm.smin.i32(i32 %y0a, i32 %cy1)
  %x0a = add i32 %cx0, 0
  %x0 = call i32 @llvm.smin.i32(i32 %x0a, i32 %cx1)
  %r0 = mul i32 %y0, %pitch
  %c0 = add i32 %r0, %x0
  %oa0 = shl i32 %c0, 3
  %o0 = add i32 %oa0, %base
  %w0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o0, i32 0, i32 0)
  %y1a = add i32 %cy0, 0
  %y1 = call i32 @llvm.smin.i32(i32 %y1a, i32 %cy1)
  %x1a = add i32 %cx0, 1
  %x1 = call i32 @llvm.smin.i32(i32 %x1a, i32 %cx1)
  %r1 = mul i32 %y1, %pitch
  %c1 = add i32 %r1, %x1
  %oa1 = shl i32 %c1, 3
  %o1 = add i32 %oa1, %base
  %w1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o1, i32 0, i32 0)
  %y2a = add i32 %cy0, 0
  %y2 = call i32 @llvm.smin.i32(i32 %y2a, i32 %cy1)
  %x2a = add i32 %cx0, 2
  %x2 = call i32 @llvm.smin.i32(i32 %x2a, i32 %cx1)
  %r2 = mul i32 %y2, %pitch
  %c2 = add i32 %r2, %x2
  %oa2 = shl i32 %c2, 3
  %o2 = add i32 %oa2, %base
  %w2 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o2, i32 0, i32 0)
  %y3a = add i32 %cy0, 1
  %y3 = call i32 @llvm.smin.i32(i32 %y3a, i32 %cy1)
  %x3a = add i32 %cx0, 0
  %x3 = call i32 @llvm.smin.i32(i32 %x3a, i32 %cx1)
  %r3 = mul i32 %y3, %pitch
  %c3 = add i32 %r3, %x3
  %oa3 = shl i32 %c3, 3
  %o3 = add i32 %oa3, %base
  %w3 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o3, i32 0, i32 0)
  %y4a = add i32 %cy0, 1
  %y4 = call i32 @llvm.smin.i32(i32 %y4a, i32 %cy1)
  %x4a = add i32 %cx0, 1
  %x4 = call i32 @llvm.smin.i32(i32 %x4a, i32 %cx1)
  %r4 = mul i32 %y4, %pitch
  %c4 = add i32 %r4, %x4
  %oa4 = shl i32 %c4, 3
  %o4 = add i32 %oa4, %base
  %w4 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o4, i32 0, i32 0)
  %y5a = add i32 %cy0, 1
  %y5 = call i32 @llvm.smin.i32(i32 %y5a, i32 %cy1)
  %x5a = add i32 %cx0, 2
  %x5 = call i32 @llvm.smin.i32(i32 %x5a, i32 %cx1)
  %r5 = mul i32 %y5, %pitch
  %c5 = add i32 %r5, %x5
  %oa5 = shl i32 %c5, 3
  %o5 = add i32 %oa5, %base
  %w5 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o5, i32 0, i32 0)
  %y6a = add i32 %cy0, 2
  %y6 = call i32 @llvm.smin.i32(i32 %y6a, i32 %cy1)
  %x6a = add i32 %cx0, 0
  %x6 = call i32 @llvm.smin.i32(i32 %x6a, i32 %cx1)
  %r6 = mul i32 %y6, %pitch
  %c6 = add i32 %r6, %x6
  %oa6 = shl i32 %c6, 3
  %o6 = add i32 %oa6, %base
  %w6 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o6, i32 0, i32 0)
  %y7a = add i32 %cy0, 2
  %y7 = call i32 @llvm.smin.i32(i32 %y7a, i32 %cy1)
  %x7a = add i32 %cx0, 1
  %x7 = call i32 @llvm.smin.i32(i32 %x7a, i32 %cx1)
  %r7 = mul i32 %y7, %pitch
  %c7 = add i32 %r7, %x7
  %oa7 = shl i32 %c7, 3
  %o7 = add i32 %oa7, %base
  %w7 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o7, i32 0, i32 0)
  %y8a = add i32 %cy0, 2
  %y8 = call i32 @llvm.smin.i32(i32 %y8a, i32 %cy1)
  %x8a = add i32 %cx0, 2
  %x8 = call i32 @llvm.smin.i32(i32 %x8a, i32 %cx1)
  %r8 = mul i32 %y8, %pitch
  %c8 = add i32 %r8, %x8
  %oa8 = shl i32 %c8, 3
  %o8 = add i32 %oa8, %base
  %w8 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vz, i32 %o8, i32 0, i32 0)
  %h0 = lshr i32 %w0, 16
  %a0 = call float @h2f(i32 %w0)
  %b0 = call float @h2f(i32 %h0)
  %h1 = lshr i32 %w1, 16
  %a1 = call float @h2f(i32 %w1)
  %b1 = call float @h2f(i32 %h1)
  %h2 = lshr i32 %w2, 16
  %a2 = call float @h2f(i32 %w2)
  %b2 = call float @h2f(i32 %h2)
  %h3 = lshr i32 %w3, 16
  %a3 = call float @h2f(i32 %w3)
  %b3 = call float @h2f(i32 %h3)
  %h4 = lshr i32 %w4, 16
  %a4 = call float @h2f(i32 %w4)
  %b4 = call float @h2f(i32 %h4)
  %h5 = lshr i32 %w5, 16
  %a5 = call float @h2f(i32 %w5)
  %b5 = call float @h2f(i32 %h5)
  %h6 = lshr i32 %w6, 16
  %a6 = call float @h2f(i32 %w6)
  %b6 = call float @h2f(i32 %h6)
  %h7 = lshr i32 %w7, 16
  %a7 = call float @h2f(i32 %w7)
  %b7 = call float @h2f(i32 %h7)
  %h8 = lshr i32 %w8, 16
  %a8 = call float @h2f(i32 %w8)
  %b8 = call float @h2f(i32 %h8)
  %mx0 = call float @llvm.maxnum.f32(float %a0, float %a1)
  %mn0 = call float @llvm.minnum.f32(float %b0, float %b1)
  %mx1 = call float @llvm.maxnum.f32(float %mx0, float %a2)
  %mn1 = call float @llvm.minnum.f32(float %mn0, float %b2)
  %mx2 = call float @llvm.maxnum.f32(float %mx1, float %a3)
  %mn2 = call float @llvm.minnum.f32(float %mn1, float %b3)
  %mx3 = call float @llvm.maxnum.f32(float %mx2, float %a4)
  %mn3 = call float @llvm.minnum.f32(float %mn2, float %b4)
  %mx4 = call float @llvm.maxnum.f32(float %mx3, float %a5)
  %mn4 = call float @llvm.minnum.f32(float %mn3, float %b5)
  %mx5 = call float @llvm.maxnum.f32(float %mx4, float %a6)
  %mn5 = call float @llvm.minnum.f32(float %mn4, float %b6)
  %mx6 = call float @llvm.maxnum.f32(float %mx5, float %a7)
  %mn6 = call float @llvm.minnum.f32(float %mn5, float %b7)
  %mx7 = call float @llvm.maxnum.f32(float %mx6, float %a8)
  %mn7 = call float @llvm.minnum.f32(float %mn6, float %b8)
  %q0 = insertelement <2 x float> undef, float %mx7, i32 0
  %q1 = insertelement <2 x float> %q0, float %mn7, i32 1
  ret <2 x float> %q1
}

; {max, min} over the cells hit by full-res x in [xl, xh], y in [yl, yh] of map m (0 = A, 1 = B): level 0 if the box spans
; <= 3x3 cells, else zm8's level 2, else level 4 (each <= 3x3 cells: 9 loads in flight), else {1, 0} (= open)
define internal <2 x float> @query(<4 x i32> %za, <4 x i32> %zb, <4 x i32> %vz, i32 %m, float %xl, float %xh, float %yl, float %yh) alwaysinline {
entry:
  %cx0 = call i32 @qcell(float %xl, float 479.0)
  %cx1 = call i32 @qcell(float %xh, float 479.0)
  %cy0 = call i32 @qcell(float %yl, float 269.0)
  %cy1 = call i32 @qcell(float %yh, float 269.0)
  %dx0 = sub i32 %cx1, %cx0
  %dy0 = sub i32 %cy1, %cy0
  %l0x = icmp ule i32 %dx0, 2
  %l0y = icmp ule i32 %dy0, 2
  %l0 = and i1 %l0x, %l0y
  br i1 %l0, label %lev0, label %lm
lev0:
  %mb = icmp ne i32 %m, 0
  %zm = select i1 %mb, <4 x i32> %zb, <4 x i32> %za
  %r0 = call <2 x float> @c9(<4 x i32> %zm, i32 %cx0, i32 %cx1, i32 %cy0, i32 %cy1)
  br label %done
lm:
  %a2x = lshr i32 %cx0, 2
  %b2x = lshr i32 %cx1, 2
  %a2y = lshr i32 %cy0, 2
  %b2y = lshr i32 %cy1, 2
  %d2x = sub i32 %b2x, %a2x
  %d2y = sub i32 %b2y, %a2y
  %l2x = icmp ule i32 %d2x, 2
  %l2y = icmp ule i32 %d2y, 2
  %l2 = and i1 %l2x, %l2y
  %a4x = lshr i32 %cx0, 4
  %b4x = lshr i32 %cx1, 4
  %a4y = lshr i32 %cy0, 4
  %b4y = lshr i32 %cy1, 4
  %d4x = sub i32 %b4x, %a4x
  %d4y = sub i32 %b4y, %a4y
  %l4x = icmp ule i32 %d4x, 2
  %l4y = icmp ule i32 %d4y, 2
  %l4 = and i1 %l4x, %l4y
  %use = or i1 %l2, %l4
  br i1 %use, label %mip, label %done
mip:
  %x0 = select i1 %l2, i32 %a2x, i32 %a4x
  %x1 = select i1 %l2, i32 %b2x, i32 %b4x
  %y0 = select i1 %l2, i32 %a2y, i32 %a4y
  %y1 = select i1 %l2, i32 %b2y, i32 %b4y
  %pa = select i1 %l2, i32 120, i32 30
  %ba0 = select i1 %l2, i32 561152, i32 626688
  %m4 = shl i32 %m, 2
  %ba = add i32 %ba0, %m4
  %r1 = call <2 x float> @m9(<4 x i32> %vz, i32 %ba, i32 %pa, i32 %x0, i32 %x1, i32 %y0, i32 %y1)
  br label %done
done:
  %r = phi <2 x float> [ %r0, %lev0 ], [ %r1, %mip ], [ <float 1.0, float 0.0>, %lm ]
  ret <2 x float> %r
}

define internal <2 x float> @ev(<4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %X, float %Y, float %rho) alwaysinline {
entry:
  %r = fmul float %rho, %ri
  %h0 = extractelement <4 x float> %m0, i32 0
  %h1 = extractelement <4 x float> %m0, i32 1
  %h2 = extractelement <4 x float> %m0, i32 2
  %h3 = extractelement <4 x float> %m0, i32 3
  %h4 = extractelement <4 x float> %m1, i32 0
  %h5 = extractelement <4 x float> %m1, i32 1
  %h6 = extractelement <4 x float> %m1, i32 2
  %h7 = extractelement <4 x float> %m1, i32 3
  %h8 = extractelement <4 x float> %m2, i32 0
  %h9 = extractelement <4 x float> %m2, i32 1
  %h10 = extractelement <4 x float> %m2, i32 2
  %h11 = extractelement <4 x float> %m2, i32 3
  br label %it
it:
  %i = phi i32 [ 0, %entry ], [ %in, %it ]
  %xb = phi float [ %X, %entry ], [ %xbn, %it ]
  %yb = phi float [ %Y, %entry ], [ %ybn, %it ]
  %d1 = fmul float %h6, %xb
  %d2 = fmul float %h7, %yb
  %d3 = fadd float %d1, %d2
  %d4 = fadd float %d3, %h8
  %d5 = fmul float %h11, %r
  %dn0 = fadd float %d4, %d5
  %adn = call float @llvm.fabs.f32(float %dn0)
  %sml = fcmp olt float %adn, 0x3EB0C6F7A0000000
  %dn = select i1 %sml, float 0x3EB0C6F7A0000000, float %dn0
  %rd = call float @llvm.amdgcn.rcp.f32(float %dn)
  %a1 = fmul float %h0, %xb
  %a2 = fmul float %h1, %yb
  %a3 = fadd float %a1, %a2
  %a4 = fadd float %a3, %h2
  %a5 = fmul float %h9, %r
  %ax = fadd float %a4, %a5
  %vx0 = fmul float %ax, %rd
  %vx = fsub float %vx0, %xb
  %b1 = fmul float %h3, %xb
  %b2 = fmul float %h4, %yb
  %b3 = fadd float %b1, %b2
  %b4 = fadd float %b3, %h5
  %b5 = fmul float %h10, %r
  %ay = fadd float %b4, %b5
  %vy0 = fmul float %ay, %rd
  %vy = fsub float %vy0, %yb
  %hx = fmul float %vx, 0.5
  %hy = fmul float %vy, 0.5
  %xbn = fsub float %X, %hx
  %ybn = fsub float %Y, %hy
  %in = add i32 %i, 1
  %more = icmp ult i32 %in, 3
  br i1 %more, label %it, label %done, !llvm.loop !1
done:
  %o0 = insertelement <2 x float> undef, float %vx, i32 0
  %o1 = insertelement <2 x float> %o0, float %vy, i32 1
  ret <2 x float> %o1
}

define internal i32 @ph1(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  %tx = add i32 %gx8, %lx
  %ty = add i32 %gy8, %ly
  %vt = icmp ult i32 %ty, 135
  br i1 %vt, label %chk, label %out
chk:
  %vz = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 592)
  %pfl = getelementptr i8, ptr addrspace(4) %tbl, i64 752
  %fl = load i32, ptr addrspace(4) %pfl, align 4, !invariant.load !0
  %b1 = and i32 %fl, 2
  %on = icmp ne i32 %b1, 0
  %m3 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 48, i32 0)
  %okf = extractelement <4 x float> %m3, i32 2
  %okb = fcmp une float %okf, 0.0
  %run = and i1 %on, %okb
  br i1 %run, label %go, label %wr
go:
  %vf = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 256)
  %za = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 560)
  %zb = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 576)
  %m0 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 0, i32 0)
  %m1 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 16, i32 0)
  %m2 = call <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32> %vz, i32 32, i32 0)
  %rs = extractelement <4 x float> %m3, i32 0
  %ri = call float @llvm.amdgcn.rcp.f32(float %rs)
  %txf0 = shl i32 %tx, 3
  %tyf0 = shl i32 %ty, 3
  %X0 = uitofp i32 %txf0 to float
  %Y0 = uitofp i32 %tyf0 to float
  %X6 = fadd float %X0, 6.0
  %Y6 = fadd float %Y0, 6.0
  %oby = lshr i32 %ty, 1
  %obx = lshr i32 %tx, 1
  %oby1 = call i32 @llvm.smin.i32(i32 %oby, i32 67)
  %obx1 = call i32 @llvm.smin.i32(i32 %obx, i32 119)
  br label %dl
dl:
  ; k = 0: zero, 1: V2, 2..19: block (k - 2) / 2 of the 3x3 (dx fastest), prim (even k) / sec (odd k)
  %k = phi i32 [ 0, %go ], [ %kn, %dnext ]
  %bjx = phi i32 [ -1, %go ], [ %bjxn, %dnext ]
  %bjy = phi i32 [ -1, %go ], [ %bjyn, %dnext ]
  %nd = phi i32 [ 0, %go ], [ %ndn, %dnext ]
  %pk0 = phi i32 [ -1, %go ], [ %pk0n, %dnext ]
  %pk1 = phi i32 [ -1, %go ], [ %pk1n, %dnext ]
  %pk2 = phi i32 [ -1, %go ], [ %pk2n, %dnext ]
  %hiD = phi float [ 0.0, %go ], [ %hiDn, %dnext ]
  %rho = phi float [ 0.0, %go ], [ %rhon, %dnext ]
  %lo = phi float [ 1.0, %go ], [ %lon, %dnext ]
  %mxa = phi float [ 0.0, %go ], [ %mxan, %dnext ]
  %hl = phi float [ 0x7FF0000000000000, %go ], [ %hln, %dnext ]
  %hh = phi float [ 0xFFF0000000000000, %go ], [ %hhn, %dnext ]
  %vl = phi float [ 0x7FF0000000000000, %go ], [ %vln, %dnext ]
  %vh = phi float [ 0xFFF0000000000000, %go ], [ %vhn, %dnext ]
  %isz = icmp eq i32 %k, 0
  %isv2 = icmp eq i32 %k, 1
  %isblk = icmp uge i32 %k, 2
  br i1 %isv2, label %kv2, label %kblk
kv2:
  %vv2 = call <4 x i32> @vsh(ptr addrspace(4) %tbl, i64 240)
  %v2y0 = lshr i32 %ty, 2
  %v2x0 = lshr i32 %tx, 2
  %v2y = call i32 @llvm.smin.i32(i32 %v2y0, i32 33)
  %v2x = call i32 @llvm.smin.i32(i32 %v2x0, i32 59)
  %v2r = mul i32 %v2y, 60
  %v2i = add i32 %v2r, %v2x
  %v2o = shl i32 %v2i, 2
  %v2w = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vv2, i32 %v2o, i32 0, i32 0)
  %v2xs = shl i32 %v2w, 16
  %v2xa = ashr i32 %v2xs, 16
  %v2ya = ashr i32 %v2w, 16
  %v2xf = sitofp i32 %v2xa to float
  %v2yf = sitofp i32 %v2ya to float
  %v2xv = fmul float %v2xf, 4.0
  %v2yv = fmul float %v2yf, 4.0
  br label %kv
kblk:
  br i1 %isz, label %kv, label %kb
kb:
  %kbb = and i32 %k, 1
  %ksec = icmp ne i32 %kbb, 0
  %bbx0 = add i32 %obx1, %bjx
  %bby0 = add i32 %oby1, %bjy
  %bbx1 = call i32 @llvm.smax.i32(i32 %bbx0, i32 0)
  %bby1 = call i32 @llvm.smax.i32(i32 %bby0, i32 0)
  %bbx = call i32 @llvm.smin.i32(i32 %bbx1, i32 119)
  %bby = call i32 @llvm.smin.i32(i32 %bby1, i32 67)
  %bw = call <2 x float> @ldF(<4 x i32> %vf, i32 %bbx, i32 %bby)
  %bd = call <4 x float> @dec(<2 x float> %bw)
  %bpx = extractelement <4 x float> %bd, i32 0
  %bpy = extractelement <4 x float> %bd, i32 1
  %bsx = extractelement <4 x float> %bd, i32 2
  %bsy = extractelement <4 x float> %bd, i32 3
  %bvx = select i1 %ksec, float %bsx, float %bpx
  %bvy = select i1 %ksec, float %bsy, float %bpy
  br label %kv
kv:
  %vx = phi float [ %v2xv, %kv2 ], [ 0.0, %kblk ], [ %bvx, %kb ]
  %vy = phi float [ %v2yv, %kv2 ], [ 0.0, %kblk ], [ %bvy, %kb ]
  %hx = fmul float %vx, 0.5
  %hy = fmul float %vy, 0.5
  ; block vectors: Mx and the bounding box of their half-vectors (for lo)
  %avx = call float @llvm.fabs.f32(float %vx)
  %avy = call float @llvm.fabs.f32(float %vy)
  %av = call float @llvm.maxnum.f32(float %avx, float %avy)
  %mxa1 = call float @llvm.maxnum.f32(float %mxa, float %av)
  %hl1 = call float @llvm.minnum.f32(float %hl, float %hx)
  %hh1 = call float @llvm.maxnum.f32(float %hh, float %hx)
  %vl1 = call float @llvm.minnum.f32(float %vl, float %hy)
  %vh1 = call float @llvm.maxnum.f32(float %vh, float %hy)
  %mxan = select i1 %isblk, float %mxa1, float %mxa
  %hln = select i1 %isblk, float %hl1, float %hl
  %hhn = select i1 %isblk, float %hh1, float %hh
  %vln = select i1 %isblk, float %vl1, float %vl
  %vhn = select i1 %isblk, float %vh1, float %vh
  ; the vector's two windows (A at + v/2, B at - v/2) as cell ranges; a window pair already handled is skipped
  ; (per-lane list of packed keys in LDS: different vectors often hit the same cells)
  %axl = fadd float %X0, %hx
  %axh = fadd float %X6, %hx
  %ayl = fadd float %Y0, %hy
  %ayh = fadd float %Y6, %hy
  %bxl = fsub float %X0, %hx
  %bxh = fsub float %X6, %hx
  %byl = fsub float %Y0, %hy
  %byh = fsub float %Y6, %hy
  %ca0 = call i32 @qcell(float %axl, float 479.0)
  %ca1 = call i32 @qcell(float %axh, float 479.0)
  %ca2 = call i32 @qcell(float %ayl, float 269.0)
  %ca3 = call i32 @qcell(float %ayh, float 269.0)
  %cb0 = call i32 @qcell(float %bxl, float 479.0)
  %cb1 = call i32 @qcell(float %bxh, float 479.0)
  %cb2 = call i32 @qcell(float %byl, float 269.0)
  %cb3 = call i32 @qcell(float %byh, float 269.0)
  %k1a = shl i32 %ca1, 9
  %k2a = shl i32 %ca2, 18
  %k0a = or i32 %ca0, %k1a
  %key0 = or i32 %k0a, %k2a
  %k1b = shl i32 %cb0, 9
  %k2b = shl i32 %cb1, 18
  %k0b = or i32 %ca3, %k1b
  %key1 = or i32 %k0b, %k2b
  %k1c = shl i32 %cb3, 9
  %key2 = or i32 %cb2, %k1c
  %e0 = icmp eq i32 %pk0, %key0
  %e1 = icmp eq i32 %pk1, %key1
  %e2 = icmp eq i32 %pk2, %key2
  %e01 = and i1 %e0, %e1
  %eq = and i1 %e01, %e2
  br i1 %eq, label %dnext0, label %dupe
dupe:
  %ndi = add i32 %nd, 1
  %rA = call <2 x float> @c9(<4 x i32> %za, i32 %ca0, i32 %ca1, i32 %ca2, i32 %ca3)
  %r = call <2 x float> @c9(<4 x i32> %zb, i32 %cb0, i32 %cb1, i32 %cb2, i32 %cb3)
  br label %md
md:
  %mxA = extractelement <2 x float> %rA, i32 0
  %mnA = extractelement <2 x float> %rA, i32 1
  %mxB = extractelement <2 x float> %r, i32 0
  %mnB = extractelement <2 x float> %r, i32 1
  %hv = call float @llvm.minnum.f32(float %mxA, float %mxB)
  %hiD2 = call float @llvm.maxnum.f32(float %hiD, float %hv)
  %rv = call float @llvm.maxnum.f32(float %mxA, float %mxB)
  %rho2 = call float @llvm.maxnum.f32(float %rho, float %rv)
  %lv = call float @llvm.minnum.f32(float %mnA, float %mnB)
  %lo1 = call float @llvm.minnum.f32(float %lo, float %lv)
  %lo2 = select i1 %isz, float %lo1, float %lo
  br label %dnext0
dnext0:
  %hiDn = phi float [ %hiD, %kv ], [ %hiD2, %md ]
  %rhon = phi float [ %rho, %kv ], [ %rho2, %md ]
  %lon = phi float [ %lo, %kv ], [ %lo2, %md ]
  %ndn = phi i32 [ %nd, %kv ], [ %ndi, %md ]
  %pk0n = phi i32 [ %pk0, %kv ], [ %key0, %md ]
  %pk1n = phi i32 [ %pk1, %kv ], [ %key1, %md ]
  %pk2n = phi i32 [ %pk2, %kv ], [ %key2, %md ]
  br label %dnext
dnext:
  %kn = add i32 %k, 1
  %kodd = and i32 %kn, 1
  %adv0 = icmp eq i32 %kodd, 0
  %adv1 = icmp uge i32 %kn, 4
  %adv = and i1 %adv0, %adv1
  %bjx1 = add i32 %bjx, 1
  %bwrap = icmp sgt i32 %bjx1, 1
  %bjx2 = select i1 %bwrap, i32 -1, i32 %bjx1
  %bjy1 = add i32 %bjy, 1
  %bjy2 = select i1 %bwrap, i32 %bjy1, i32 %bjy
  %bjxn = select i1 %adv, i32 %bjx2, i32 %bjx
  %bjyn = select i1 %adv, i32 %bjy2, i32 %bjy
  %kmore = icmp ult i32 %kn, 20
  br i1 %kmore, label %dl, label %ebox, !llvm.loop !4
ebox:
  %gg0 = fmul float %mxan, 0.125
  %gg = call float @llvm.maxnum.f32(float %gg0, float 1.0)
  br label %el
el:
  %i = phi i32 [ 0, %ebox ], [ %in, %el ]
  %fin = phi i1 [ true, %ebox ], [ %finn, %el ]
  %exl0 = phi float [ 0x7FF0000000000000, %ebox ], [ %exl0n, %el ]
  %exh0 = phi float [ 0xFFF0000000000000, %ebox ], [ %exh0n, %el ]
  %eyl0 = phi float [ 0x7FF0000000000000, %ebox ], [ %eyl0n, %el ]
  %eyh0 = phi float [ 0xFFF0000000000000, %ebox ], [ %eyh0n, %el ]
  %eb0 = and i32 %i, 1
  %eb1a = lshr i32 %i, 1
  %eb1 = and i32 %eb1a, 1
  %eb0b = icmp ne i32 %eb0, 0
  %eb1b = icmp ne i32 %eb1, 0
  %ehi = icmp uge i32 %i, 4
  %eox = select i1 %eb0b, float 6.5, float 0.5
  %eoy = select i1 %eb1b, float 6.5, float 0.5
  %err = select i1 %ehi, float %rhon, float 0.0
  %epx = fadd float %X0, %eox
  %epy = fadd float %Y0, %eoy
  %e = call <2 x float> @ev(<4 x float> %m0, <4 x float> %m1, <4 x float> %m2, float %ri, float %epx, float %epy, float %err)
  %ex = extractelement <2 x float> %e, i32 0
  %ey = extractelement <2 x float> %e, i32 1
  %aex = call float @llvm.fabs.f32(float %ex)
  %aey = call float @llvm.fabs.f32(float %ey)
  %fx = fcmp olt float %aex, 0x7FF0000000000000
  %fy = fcmp olt float %aey, 0x7FF0000000000000
  %fxy = and i1 %fx, %fy
  %finn = and i1 %fin, %fxy
  %exl0n = call float @llvm.minnum.f32(float %exl0, float %ex)
  %exh0n = call float @llvm.maxnum.f32(float %exh0, float %ex)
  %eyl0n = call float @llvm.minnum.f32(float %eyl0, float %ey)
  %eyh0n = call float @llvm.maxnum.f32(float %eyh0, float %ey)
  %in = add i32 %i, 1
  %emore = icmp ult i32 %in, 8
  br i1 %emore, label %el, label %eqs, !llvm.loop !5
eqs:
  %exla = fmul float %exl0n, 0.5
  %exl = fsub float %exla, 1.0
  %exha = fmul float %exh0n, 0.5
  %exh = fadd float %exha, 1.0
  %eyla = fmul float %eyl0n, 0.5
  %eyl = fsub float %eyla, 1.0
  %eyha = fmul float %eyh0n, 0.5
  %eyh = fadd float %eyha, 1.0
  ; general queries: j = 0 / 1: lo box A / B (min), 2 / 3: e box A / B (max; only with finite e)
  %nqe = select i1 %finn, i32 4, i32 2
  br label %eql
eql:
  %jq = phi i32 [ 0, %eqs ], [ %jqn, %eql ]
  %lq = phi float [ %lon, %eqs ], [ %lqn, %eql ]
  %hE = phi float [ 1.0, %eqs ], [ %hEn, %eql ]
  %jm0 = and i32 %jq, 1
  %jmb = icmp ne i32 %jm0, 0
  %je = icmp uge i32 %jq, 2
  ; lo box: A [X0 + hl - g, X6 + hh + g], B [X0 - hh - g, X6 - hl + g] (y alike)
  %lax0 = fadd float %X0, %hln
  %lax = fsub float %lax0, %gg
  %lbx0 = fsub float %X0, %hhn
  %lbx = fsub float %lbx0, %gg
  %lah0 = fadd float %X6, %hhn
  %lah = fadd float %lah0, %gg
  %lbh0 = fsub float %X6, %hln
  %lbh = fadd float %lbh0, %gg
  %lay0 = fadd float %Y0, %vln
  %lay = fsub float %lay0, %gg
  %lby0 = fsub float %Y0, %vhn
  %lby = fsub float %lby0, %gg
  %layh0 = fadd float %Y6, %vhn
  %layh = fadd float %layh0, %gg
  %lbyh0 = fsub float %Y6, %vln
  %lbyh = fadd float %lbyh0, %gg
  ; e box: A [X0 + exl, X6 + exh], B [X0 - exh, X6 - exl]
  %eax = fadd float %X0, %exl
  %eah = fadd float %X6, %exh
  %eay = fadd float %Y0, %eyl
  %eayh = fadd float %Y6, %eyh
  %ebx = fsub float %X0, %exh
  %ebh = fsub float %X6, %exl
  %eby = fsub float %Y0, %eyh
  %ebyh = fsub float %Y6, %eyl
  %qxl0 = select i1 %jmb, float %lbx, float %lax
  %qxh0 = select i1 %jmb, float %lbh, float %lah
  %qyl0 = select i1 %jmb, float %lby, float %lay
  %qyh0 = select i1 %jmb, float %lbyh, float %layh
  %qxl1 = select i1 %jmb, float %ebx, float %eax
  %qxh1 = select i1 %jmb, float %ebh, float %eah
  %qyl1 = select i1 %jmb, float %eby, float %eay
  %qyh1 = select i1 %jmb, float %ebyh, float %eayh
  %qxl = select i1 %je, float %qxl1, float %qxl0
  %qxh = select i1 %je, float %qxh1, float %qxh0
  %qyl = select i1 %je, float %qyl1, float %qyl0
  %qyh = select i1 %je, float %qyh1, float %qyh0
  %er = call <2 x float> @query(<4 x i32> %za, <4 x i32> %zb, <4 x i32> %vz, i32 %jm0, float %qxl, float %qxh, float %qyl, float %qyh)
  %erx = extractelement <2 x float> %er, i32 0
  %ern = extractelement <2 x float> %er, i32 1
  %hE1 = call float @llvm.minnum.f32(float %hE, float %erx)
  %hEn = select i1 %je, float %hE1, float %hE
  %lq1 = call float @llvm.minnum.f32(float %lq, float %ern)
  %lqn = select i1 %je, float %lq, float %lq1
  %jqn = add i32 %jq, 1
  %jmore = icmp ult i32 %jqn, %nqe
  br i1 %jmore, label %eql, label %gate
gate:
  %hEf = select i1 %finn, float %hEn, float 0.0
  %hi = call float @llvm.maxnum.f32(float %hiDn, float %hEf)
  %hm = call float @llvm.maxnum.f32(float %hi, float 0x3E10000000000000)
  %lm = call float @llvm.maxnum.f32(float %lqn, float 0x3E10000000000000)
  %lh = call float @llvm.log2.f32(float %hm)
  %ll = call float @llvm.log2.f32(float %lm)
  %lt3 = fadd float %ll, 0x3FD3333340000000
  %gt = fcmp ogt float %lh, %lt3
  %nfin = xor i1 %finn, true
  %g = or i1 %nfin, %gt
  br label %wr
wr:
  %gv = phi i1 [ false, %chk ], [ %g, %gate ]
  %gb = zext i1 %gv to i8
  %row = mul i32 %ty, 240
  %gi = add i32 %row, %tx
  %go8 = add i32 %gi, 528384
  call void @llvm.amdgcn.raw.buffer.store.i8(i8 %gb, <4 x i32> %vz, i32 %go8, i32 0, i32 0)
  br i1 %gv, label %app, label %out
app:
  ; append the open tile to zc8's list: slot = atomic add on the counter (+0x88F00), list at +0x9A000 (tx | ty << 16)
  %slot = call i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32 1, <4 x i32> %vz, i32 560896, i32 0, i32 0)
  %s4 = shl i32 %slot, 2
  %lo4 = add i32 %s4, 630784
  %tyh = shl i32 %ty, 16
  %tv = or i32 %tx, %tyh
  %inl = icmp ult i32 %slot, 32400
  br i1 %inl, label %apw, label %out
apw:
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %tv, <4 x i32> %vz, i32 %lo4, i32 0, i32 0)
  br label %out
out:
  ret i32 1
}

declare <4 x float> @llvm.fabs.v4f32(<4 x float>)

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
  %a = call i32 @ph1(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid)
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
!3 = distinct !{!3, !2}
!4 = distinct !{!4, !2}
!5 = distinct !{!5, !2}
!6 = distinct !{!6, !2}
