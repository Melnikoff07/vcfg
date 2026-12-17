; user_sgprs=2
; tgid_y=1
; EGOMO pass 2 (egomo_bm): high-occupancy (16 waves/CU, 3.5 KB LDS) 2x2-quad tiled coarse-to-fine (L16 -> L4) block matcher.
; Dispatch (40, 23) = 920 groups of 64 lanes. Each group processes a 2x2 quad of 24x24 px blocks (4 sub-blocks x 16 lanes):
;   1) L16 (120x68, 1 px = 16 display px, NO blurry L32 lock): coalesced aligned-i32 preload of the shared 36x36 A16
;      search tile as packed u8 into @s_lds[0..323] (1296 B, 0 byte loads). Each sub-block evaluates ALL 32x32 = 1024
;      full-resolution L16 offsets (dx, dy in [-15..+16], [-240..+256] display px) using a 3-row sliding register window
;      (only 1 new row loaded from LDS per ky!) + integer zero-mean SAD + 0.00025*manhattan penalty, and tracks top-4
;      (sad, ky) per column (Pigeonhole Principle: <=3 rows have |ky-wky|<=1, so top-4 gives the EXACT 1024-cell s2!).
;   2) L4 (480x270, 1 px = 4 display px): reuses @s_lds for packed-u8 12x12 B4, 12x12 A4_zero, and four 10x12 A4 tiles;
;      evaluates 5x5 = 25 6x6 SADs via hardware v_sad_u8 + parabolic subpixel + 2x2 Z32F flatness & peak > 1.12.
; Pure 7-bit ASCII, own code (MIT), 0 fdiv / 0 sqrt / 0 scratch / 0 i8 loads, <= 24 VGPRs, <= 3584 B LDS (16 WG/CU!).
; table (CV_EGO_TAB): +0x40 T# Z, +0x70 {flags, seq, fx, fy}, +0x80 V# A4_y, +0x90 V# B4_y,
;                     +0xA0 V# A16_y, +0xB0 V# B16_y, +0xC0 V# ego_samp, +0xD0 V# ego_pose
target triple = "amdgcn--"
declare <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 immarg, i32, i32, <8 x i32>, i32 immarg, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float>, <4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.sad.u8(i32, i32, i32)
declare i32 @llvm.amdgcn.alignbyte(i32, i32, i32)
declare float @llvm.amdgcn.rcp.f32(float)
declare void @llvm.amdgcn.s.barrier()
declare float @llvm.fabs.f32(float)
declare float @llvm.floor.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare i32 @llvm.umin.i32(i32, i32)
declare i32 @llvm.abs.i32(i32, i1 immarg)

; Shared LDS layout (3472 B total <= 3584 B granule -> 16 waves/CU = 4 waves/SIMD max occupancy!):
;   Stage 1: @s_lds[0..323] = A16 36x36 packed u8 (9 i32/row); [324..359] = B16z 4x9 i32; [384..639] = per-lane top-4 (2x2 i32)
;   Stage 2: @s_lds[0..35]  = B4 12x12 u8 (3 i32/row); [36..71] = A4_zero 12x12 u8; [72..191] = A4 4 x 10x12 u8; [256..383] = fsad/zd
@s_lds    = internal addrspace(3) global [640 x i32] undef, align 16
@s_rkv    = internal addrspace(3) global [128 x i32] undef, align 16
@s_rval   = internal addrspace(3) global [64 x float] undef, align 16
@s_pk16   = internal addrspace(3) global [16 x i32] undef, align 16
@s_sbmeta = internal addrspace(3) global [16 x float] undef, align 16
@s_vzero  = internal addrspace(3) global i32 undef, align 4

define internal i32 @vbar(i32 %x) alwaysinline {
  %z = load volatile i32, ptr addrspace(3) @s_vzero, align 4
  %r = or i32 %x, %z
  ret i32 %r
}

define internal i32 @ld_u8_i32(<4 x i32> %v, i32 %x, i32 %y, i32 %w, i32 %hm1, i32 %wm1) alwaysinline {
  %xc0 = call i32 @llvm.smax.i32(i32 %x, i32 0)
  %xc = call i32 @llvm.smin.i32(i32 %xc0, i32 %wm1)
  %yc0 = call i32 @llvm.smax.i32(i32 %y, i32 0)
  %yc = call i32 @llvm.smin.i32(i32 %yc0, i32 %hm1)
  %row = mul i32 %yc, %w
  %off = add i32 %row, %xc
  %al = and i32 %off, -4
  %rem = and i32 %off, 3
  %sh = shl i32 %rem, 3
  %dw = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %v, i32 %al, i32 0, i32 0)
  %bs = lshr i32 %dw, %sh
  %u = and i32 %bs, 255
  ret i32 %u
}

define internal float @ld_lds_u8f(i32 %base_dw, i32 %byte_idx) alwaysinline {
  %dw_off = lshr i32 %byte_idx, 2
  %idx = add i32 %base_dw, %dw_off
  %p = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %idx
  %dw = load i32, ptr addrspace(3) %p, align 4
  %rem = and i32 %byte_idx, 3
  %sh = shl i32 %rem, 3
  %bs = lshr i32 %dw, %sh
  %u = and i32 %bs, 255
  %f = uitofp i32 %u to float
  %n = fmul float %f, 0x3F70101020000000
  ret float %n
}

define internal i32 @ld_a16_row4(i32 %ty, i32 %tx0) alwaysinline {
  %r9 = mul i32 %ty, 9
  %w0 = lshr i32 %tx0, 2
  %w0_p1 = add i32 %w0, 1
  %w1 = call i32 @llvm.umin.i32(i32 %w0_p1, i32 8)
  %i0 = add i32 %r9, %w0
  %i1 = add i32 %r9, %w1
  %p0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %i0
  %p1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %i1
  %d0 = load i32, ptr addrspace(3) %p0, align 4
  %d1 = load i32, ptr addrspace(3) %p1, align 4
  %pk = call i32 @llvm.amdgcn.alignbyte(i32 %d1, i32 %d0, i32 %tx0)
  ret i32 %pk
}

define internal float @zld(<8 x i32> %tz, i32 %px, i32 %py) alwaysinline {
  %xc = call i32 @llvm.smin.i32(i32 %px, i32 1919)
  %yc = call i32 @llvm.smin.i32(i32 %py, i32 1079)
  %v = call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 1, i32 %xc, i32 %yc, <8 x i32> %tz, i32 0, i32 0)
  %z = extractelement <4 x float> %v, i32 0
  ret float %z
}

define internal float @para1d(float %l, float %m, float %r) alwaysinline {
  %lpr = fadd float %l, %r
  %m2 = fmul float %m, 2.0
  %den = fsub float %lpr, %m2
  %ok = fcmp ogt float %den, 0x3EE4F8B580000000
  %lmr = fsub float %l, %r
  %num = fmul float %lmr, 0.5
  %inv = call float @llvm.amdgcn.rcp.f32(float %den)
  %raw = fmul float %num, %inv
  %c0 = call float @llvm.maxnum.f32(float %raw, float 0xBFDCCCCCC0000000)
  %c1 = call float @llvm.minnum.f32(float %c0, float 0x3FDCCCCCC0000000)
  %res = select i1 %ok, float %c1, float 0.0
  ret float %res
}

; Insert 16-bit entry (u11<<5 | ky) into sorted top-4 at @s_lds[slot .. slot+1], returning updated m3 (u16)
define internal i32 @ins_top4(i32 %slot, i32 %ent) alwaysinline {
  %s1 = add i32 %slot, 1
  %p0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %slot
  %p1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %s1
  %lo = load i32, ptr addrspace(3) %p0, align 8
  %hi = load i32, ptr addrspace(3) %p1, align 4
  %m0 = and i32 %lo, 65535
  %m1 = lshr i32 %lo, 16
  %m2 = and i32 %hi, 65535
  %lt0 = icmp ult i32 %ent, %m0
  %lt1 = icmp ult i32 %ent, %m1
  %lt2 = icmp ult i32 %ent, %m2
  %n0 = select i1 %lt0, i32 %ent, i32 %m0
  %t1 = select i1 %lt0, i32 %m0, i32 %ent
  %n1 = select i1 %lt1, i32 %t1, i32 %m1
  %t2 = select i1 %lt1, i32 %m1, i32 %ent
  %n2 = select i1 %lt2, i32 %t2, i32 %m2
  %n3 = select i1 %lt2, i32 %m2, i32 %ent
  %n1s = shl i32 %n1, 16
  %nlo = or i32 %n0, %n1s
  %n3s = shl i32 %n3, 16
  %nhi = or i32 %n2, %n3s
  store i32 %nlo, ptr addrspace(3) %p0, align 8
  store i32 %nhi, ptr addrspace(3) %p1, align 4
  ret i32 %n3
}

; Evaluate best non-adjacent s2 from a column's sorted top-4 entries in @s_lds[slot..slot+1]
define internal float @best_s2_col(i32 %slot, i1 %far_x, i32 %wky) alwaysinline {
  %s1 = add i32 %slot, 1
  %p0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %slot
  %p1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %s1
  %lo = load i32, ptr addrspace(3) %p0, align 8
  %hi = load i32, ptr addrspace(3) %p1, align 4
  %e0 = and i32 %lo, 65535
  %e1 = lshr i32 %lo, 16
  %e2 = and i32 %hi, 65535
  %e3 = lshr i32 %hi, 16

  %k0 = and i32 %e0, 31
  %d0 = sub i32 %k0, %wky
  %a0 = call i32 @llvm.abs.i32(i32 %d0, i1 false)
  %fy0 = icmp ugt i32 %a0, 1
  %ok0 = or i1 %far_x, %fy0

  %k1 = and i32 %e1, 31
  %d1 = sub i32 %k1, %wky
  %a1 = call i32 @llvm.abs.i32(i32 %d1, i1 false)
  %fy1 = icmp ugt i32 %a1, 1
  %ok1 = or i1 %far_x, %fy1

  %k2 = and i32 %e2, 31
  %d2 = sub i32 %k2, %wky
  %a2 = call i32 @llvm.abs.i32(i32 %d2, i1 false)
  %fy2 = icmp ugt i32 %a2, 1
  %ok2 = or i1 %far_x, %fy2

  %p23 = select i1 %ok2, i32 %e2, i32 %e3
  %p123 = select i1 %ok1, i32 %e1, i32 %p23
  %win = select i1 %ok0, i32 %e0, i32 %p123
  %u11 = lshr i32 %win, 5
  %uf = uitofp i32 %u11 to float
  %s2 = fmul float %uf, 0x3F49621300000000
  ret float %s2
}

; Evaluate TWO adjacent horizontal 3x3 integer zero-mean SADs from 3 packed-u8 rows (%rw0, %rw1, %rw2)
define internal <2 x i32> @eval16_pair_rows(i32 %rw0, i32 %rw1, i32 %rw2, i32 %b_base) alwaysinline {
entry:
  %t0 = call i32 @llvm.amdgcn.sad.u8(i32 %rw0, i32 0, i32 0)
  %t1 = call i32 @llvm.amdgcn.sad.u8(i32 %rw1, i32 0, i32 0)
  %t2 = call i32 @llvm.amdgcn.sad.u8(i32 %rw2, i32 0, i32 0)
  %t01 = add i32 %t0, %t1
  %t012 = add i32 %t01, %t2

  %hi0 = lshr i32 %rw0, 24
  %hi1 = lshr i32 %rw1, 24
  %hi2 = lshr i32 %rw2, 24
  %his01 = add i32 %hi0, %hi1
  %his = add i32 %his01, %hi2
  %sa0 = sub i32 %t012, %his

  %lo0 = and i32 %rw0, 255
  %lo1 = and i32 %rw1, 255
  %lo2 = and i32 %rw2, 255
  %los01 = add i32 %lo0, %lo1
  %los = add i32 %los01, %lo2
  %sa1 = sub i32 %t012, %los
  br label %rloop

rloop:
  %dr  = phi i32 [ 0, %entry ], [ %drn, %rloop ]
  %sd0 = phi i32 [ 0, %entry ], [ %sd0n, %rloop ]
  %sd1 = phi i32 [ 0, %entry ], [ %sd1n, %rloop ]
  %is_r0 = icmp eq i32 %dr, 0
  %is_r1 = icmp eq i32 %dr, 1
  %rw_12 = select i1 %is_r1, i32 %rw1, i32 %rw2
  %rw    = select i1 %is_r0, i32 %rw0, i32 %rw_12

  %dr3 = mul i32 %dr, 3
  %bi0 = add i32 %b_base, %dr3
  %bi1 = add i32 %bi0, 1
  %bi2 = add i32 %bi0, 2
  %pb0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %bi0
  %pb1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %bi1
  %pb2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %bi2
  %b0 = load i32, ptr addrspace(3) %pb0, align 4
  %b1 = load i32, ptr addrspace(3) %pb1, align 4
  %b2 = load i32, ptr addrspace(3) %pb2, align 4

  %a0  = and i32 %rw, 255
  %r1s = lshr i32 %rw, 8
  %a1  = and i32 %r1s, 255
  %r2s = lshr i32 %rw, 16
  %a2  = and i32 %r2s, 255
  %a3  = lshr i32 %rw, 24
  %a0_9 = mul i32 %a0, 9
  %a1_9 = mul i32 %a1, 9
  %a2_9 = mul i32 %a2, 9
  %a3_9 = mul i32 %a3, 9

  %q00 = sub i32 %a0_9, %sa0
  %e00 = sub i32 %q00, %b0
  %f00 = call i32 @llvm.abs.i32(i32 %e00, i1 false)
  %q01 = sub i32 %a1_9, %sa0
  %e01 = sub i32 %q01, %b1
  %f01 = call i32 @llvm.abs.i32(i32 %e01, i1 false)
  %q02 = sub i32 %a2_9, %sa0
  %e02 = sub i32 %q02, %b2
  %f02 = call i32 @llvm.abs.i32(i32 %e02, i1 false)
  %s0a = add i32 %sd0, %f00
  %s0b = add i32 %s0a, %f01
  %sd0n = add i32 %s0b, %f02

  %q10 = sub i32 %a1_9, %sa1
  %e10 = sub i32 %q10, %b0
  %f10 = call i32 @llvm.abs.i32(i32 %e10, i1 false)
  %q11 = sub i32 %a2_9, %sa1
  %e11 = sub i32 %q11, %b1
  %f11 = call i32 @llvm.abs.i32(i32 %e11, i1 false)
  %q12 = sub i32 %a3_9, %sa1
  %e12 = sub i32 %q12, %b2
  %f12 = call i32 @llvm.abs.i32(i32 %e12, i1 false)
  %s1a = add i32 %sd1, %f10
  %s1b = add i32 %s1a, %f11
  %sd1n = add i32 %s1b, %f12

  %drn = add i32 %dr, 1
  %mdr = icmp ult i32 %drn, 3
  br i1 %mdr, label %rloop, label %rdone

rdone:
  %rv0 = insertelement <2 x i32> undef, i32 %sd0n, i32 0
  %rv1 = insertelement <2 x i32> %rv0, i32 %sd1n, i32 1
  ret <2 x i32> %rv1
}

; Race-free 16-lane min reduction per sub-block using single interleaved @s_rkv [128 x i32]
define internal void @reduce16_min_idx(i32 %tid, float %val, i32 %idx) alwaysinline {
entry:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %lt = and i32 %tid, 15
  %t2 = shl i32 %tid, 1
  %t2_1 = or i32 %t2, 1
  %pv = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %t2
  %pi = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %t2_1
  %vbits = bitcast float %val to i32
  store i32 %vbits, ptr addrspace(3) %pv, align 8
  store i32 %idx, ptr addrspace(3) %pi, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %in4 = icmp ult i32 %lt, 4
  br i1 %in4, label %s1_do, label %s1_sync
s1_do:
  br label %s1_loop
s1_loop:
  %k1 = phi i32 [ 1, %s1_do ], [ %k1n, %s1_loop ]
  %mv1 = phi float [ %val, %s1_do ], [ %mv1n, %s1_loop ]
  %mi1 = phi i32 [ %idx, %s1_do ], [ %mi1n, %s1_loop ]
  %sh1 = shl i32 %k1, 3
  %o1 = add i32 %t2, %sh1
  %o1_1 = or i32 %o1, 1
  %qv1 = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %o1
  %qi1 = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %o1_1
  %cv1_i = load i32, ptr addrspace(3) %qv1, align 8
  %cv1 = bitcast i32 %cv1_i to float
  %ci1 = load i32, ptr addrspace(3) %qi1, align 4
  %lt1 = fcmp olt float %cv1, %mv1
  %eq1 = fcmp oeq float %cv1, %mv1
  %id1 = icmp ult i32 %ci1, %mi1
  %tb1 = and i1 %eq1, %id1
  %wn1 = or i1 %lt1, %tb1
  %mv1n = select i1 %wn1, float %cv1, float %mv1
  %mi1n = select i1 %wn1, i32 %ci1, i32 %mi1
  %k1n = add i32 %k1, 1
  %mk1 = icmp ult i32 %k1n, 4
  br i1 %mk1, label %s1_loop, label %s1_st, !llvm.loop !1
s1_st:
  %mv1_b = bitcast float %mv1n to i32
  store i32 %mv1_b, ptr addrspace(3) %pv, align 8
  store i32 %mi1n, ptr addrspace(3) %pi, align 4
  br label %s1_sync
s1_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %is0 = icmp eq i32 %lt, 0
  br i1 %is0, label %s2_do, label %s2_done
s2_do:
  %b0_i = load i32, ptr addrspace(3) %pv, align 8
  %b0_f = bitcast i32 %b0_i to float
  %bi0 = load i32, ptr addrspace(3) %pi, align 4
  br label %s2_loop
s2_loop:
  %k2 = phi i32 [ 1, %s2_do ], [ %k2n, %s2_loop ]
  %mv2 = phi float [ %b0_f, %s2_do ], [ %mv2n, %s2_loop ]
  %mi2 = phi i32 [ %bi0, %s2_do ], [ %mi2n, %s2_loop ]
  %sh2 = shl i32 %k2, 1
  %o2 = add i32 %t2, %sh2
  %o2_1 = or i32 %o2, 1
  %qv2 = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %o2
  %qi2 = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %o2_1
  %cv2_i = load i32, ptr addrspace(3) %qv2, align 8
  %cv2 = bitcast i32 %cv2_i to float
  %ci2 = load i32, ptr addrspace(3) %qi2, align 4
  %lt2 = fcmp olt float %cv2, %mv2
  %eq2 = fcmp oeq float %cv2, %mv2
  %id2 = icmp ult i32 %ci2, %mi2
  %tb2 = and i1 %eq2, %id2
  %wn2 = or i1 %lt2, %tb2
  %mv2n = select i1 %wn2, float %cv2, float %mv2
  %mi2n = select i1 %wn2, i32 %ci2, i32 %mi2
  %k2n = add i32 %k2, 1
  %mk2 = icmp ult i32 %k2n, 4
  br i1 %mk2, label %s2_loop, label %s2_st, !llvm.loop !1
s2_st:
  %mv2_b = bitcast float %mv2n to i32
  store i32 %mv2_b, ptr addrspace(3) %pv, align 8
  store i32 %mi2n, ptr addrspace(3) %pi, align 4
  br label %s2_done
s2_done:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define internal i32 @ld_loc_row4(i32 %sb30, i32 %ty, i32 %dx_loc) alwaysinline {
  %r3 = mul i32 %ty, 3
  %w0 = lshr i32 %dx_loc, 2
  %b0 = add i32 %sb30, %r3
  %i0 = add i32 %b0, %w0
  %i1 = add i32 %i0, 1
  %p0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %i0
  %p1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %i1
  %d0 = load i32, ptr addrspace(3) %p0, align 4
  %d1 = load i32, ptr addrspace(3) %p1, align 4
  %pk = call i32 @llvm.amdgcn.alignbyte(i32 %d1, i32 %d0, i32 %dx_loc)
  ret i32 %pk
}

define internal float @chk_loc_s2(i32 %ent, i32 %wkx, i32 %wky) alwaysinline {
  %kx = and i32 %ent, 31
  %kys = lshr i32 %ent, 5
  %ky = and i32 %kys, 31
  %u11 = lshr i32 %ent, 10
  %dx = sub i32 %kx, %wkx
  %dy = sub i32 %ky, %wky
  %adx = call i32 @llvm.abs.i32(i32 %dx, i1 false)
  %ady = call i32 @llvm.abs.i32(i32 %dy, i1 false)
  %fx = icmp ugt i32 %adx, 1
  %fy = icmp ugt i32 %ady, 1
  %far = or i1 %fx, %fy
  %uf = uitofp i32 %u11 to float
  %s = fmul float %uf, 0x3F49621300000000
  %r = select i1 %far, float %s, float 1000.0
  ret float %r
}

define internal void @s1_l16(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid) alwaysinline {
entry:
  %pb16 = getelementptr i8, ptr addrspace(4) %tbl, i64 176
  %vb16 = load <4 x i32>, ptr addrspace(4) %pb16, align 16, !invariant.load !0

  %is0 = icmp eq i32 %tid, 0
  br i1 %is0, label %init_vz, label %b16_pre
init_vz:
  store i32 0, ptr addrspace(3) @s_vzero, align 4
  %p368_0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 368
  store i32 0, ptr addrspace(3) %p368_0, align 16
  br label %b16_pre

b16_pre:
  %cx16_0 = mul i32 %gx, 3
  %cy16_0 = mul i32 %gy, 3
  %sb = lshr i32 %tid, 4
  %lt = and i32 %tid, 15
  %sbx = and i32 %sb, 1
  %sby = lshr i32 %sb, 1
  %sbx2 = shl i32 %sbx, 1
  %sby2 = shl i32 %sby, 1
  %cx16 = add i32 %cx16_0, %sbx2
  %cy16 = add i32 %cy16_0, %sby2
  %sb9 = mul i32 %sb, 9
  %b_base0 = add i32 %sb9, 324
  %in9 = icmp ult i32 %lt, 9
  br i1 %in9, label %b16_ld, label %b16_sync1
b16_ld:
  %bm9 = mul i32 %lt, 21846
  %br3 = lshr i32 %bm9, 16
  %br3_3 = mul i32 %br3, 3
  %bc3 = sub i32 %lt, %br3_3
  %bdx = add i32 %bc3, -1
  %bdy = add i32 %br3, -1
  %bqx16 = add i32 %cx16, %bdx
  %bqy16 = add i32 %cy16, %bdy
  %vb16_u = call i32 @ld_u8_i32(<4 x i32> %vb16, i32 %bqx16, i32 %bqy16, i32 120, i32 67, i32 119)
  %b16_i = add i32 %b_base0, %lt
  %pb16_s = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %b16_i
  store i32 %vb16_u, ptr addrspace(3) %pb16_s, align 4
  br label %b16_sync1

b16_sync1:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %is_lt0_b16 = icmp eq i32 %lt, 0
  br i1 %is_lt0_b16, label %b16_zm, label %b16_sync2
b16_zm:
  br label %b16_zsum
b16_zsum:
  %zi = phi i32 [ 0, %b16_zm ], [ %zin, %b16_zsum ]
  %zsum = phi i32 [ 0, %b16_zm ], [ %zsumn, %b16_zsum ]
  %zbi = add i32 %b_base0, %zi
  %pzb = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %zbi
  %zbv = load i32, ptr addrspace(3) %pzb, align 4
  %zsumn = add i32 %zsum, %zbv
  %zin = add i32 %zi, 1
  %zm9 = icmp ult i32 %zin, 9
  br i1 %zm9, label %b16_zsum, label %b16_zsub
b16_zsub:
  %zsi = phi i32 [ 0, %b16_zsum ], [ %zsin, %b16_zsub ]
  %zdev = phi i32 [ 0, %b16_zsum ], [ %zdevn, %b16_zsub ]
  %zsbi = add i32 %b_base0, %zsi
  %pzsb = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %zsbi
  %zsv = load i32, ptr addrspace(3) %pzsb, align 4
  %zsv9 = mul i32 %zsv, 9
  %zsd = sub i32 %zsv9, %zsumn
  %azsd = call i32 @llvm.abs.i32(i32 %zsd, i1 false)
  %zdevn = add i32 %zdev, %azsd
  store i32 %zsd, ptr addrspace(3) %pzsb, align 4
  %zsin = add i32 %zsi, 1
  %zsm9 = icmp ult i32 %zsin, 9
  br i1 %zsm9, label %b16_zsub, label %b16_st_tex
b16_st_tex:
  %istx_b = icmp ugt i32 %zdevn, 45
  %istx_i = zext i1 %istx_b to i32
  %tx_sl = add i32 %sb, 364
  %ptx_sl = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %tx_sl
  store i32 %istx_i, ptr addrspace(3) %ptx_sl, align 4
  %sb4_z = shl i32 %sb, 2
  %sb4_z2 = or i32 %sb4_z, 2
  %pm2_z = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %sb4_z2
  store float 0.0, ptr addrspace(3) %pm2_z, align 4
  br label %b16_sync2

b16_sync2:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Fast exit for completely flat quads (all 4 sub-blocks have zero L16 contrast -> peak=0 <= 1.12)
  %pft0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 364
  %pft1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 365
  %pft2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 366
  %pft3 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 367
  %ft0 = load i32, ptr addrspace(3) %pft0, align 16
  %ft1 = load i32, ptr addrspace(3) %pft1, align 4
  %ft2 = load i32, ptr addrspace(3) %pft2, align 8
  %ft3 = load i32, ptr addrspace(3) %pft3, align 4
  %ft01 = or i32 %ft0, %ft1
  %ft23 = or i32 %ft2, %ft3
  %ft_any = or i32 %ft01, %ft23
  %is_flat_q = icmp eq i32 %ft_any, 0
  br i1 %is_flat_q, label %s1_ret_flat, label %chk_prior_q

s1_ret_flat:
  ret void

chk_prior_q:

  ; Check whether consecutive warm prior ego_pose is valid (!cold && vp.size >= 64 && ego_pose.ok == 1)
  %pc_g = getelementptr i8, ptr addrspace(4) %tbl, i64 112
  %cn_g = load <4 x i32>, ptr addrspace(4) %pc_g, align 16, !invariant.load !0
  %pp_g = getelementptr i8, ptr addrspace(4) %tbl, i64 208
  %vp_g = load <4 x i32>, ptr addrspace(4) %pp_g, align 16, !invariant.load !0
  %fl_g = extractelement <4 x i32> %cn_g, i32 0
  %cld_g = and i32 %fl_g, 4
  %not_cld = icmp eq i32 %cld_g, 0
  %vpsz_g = extractelement <4 x i32> %vp_g, i32 2
  %has_vp = icmp uge i32 %vpsz_g, 64
  %try_pr = and i1 %not_cld, %has_vp
  br i1 %try_pr, label %chk_pok_g, label %full_l16

chk_pok_g:
  %pok_v = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp_g, i32 60, i32 0, i32 0)
  %pok_ok = icmp eq i32 %pok_v, 1
  br i1 %pok_ok, label %pred_win, label %full_l16

pred_win:
  %tid_pr = call i32 @vbar(i32 %tid)
  %in4_pr = icmp ult i32 %tid_pr, 4
  br i1 %in4_pr, label %do_pred4, label %sync_pred

do_pred4:
  %pz_pr = getelementptr i8, ptr addrspace(4) %tbl, i64 64
  %tz_pr = load <8 x i32>, ptr addrspace(4) %pz_pr, align 32, !invariant.load !0
  %psbx = and i32 %tid_pr, 1
  %psby = lshr i32 %tid_pr, 1
  %gx2_p = shl i32 %gx, 1
  %gy2_p = shl i32 %gy, 1
  %pbx = add i32 %gx2_p, %psbx
  %pby0 = add i32 %gy2_p, %psby
  %pby = call i32 @llvm.umin.i32(i32 %pby0, i32 44)
  %ppx0 = mul i32 %pbx, 24
  %ppy0 = mul i32 %pby, 24
  %ppx = add i32 %ppx0, 12
  %ppy = add i32 %ppy0, 12
  %zp_v = call float @zld(<8 x i32> %tz_pr, i32 %ppx, i32 %ppy)
  %zrv_b = and i32 %fl_g, 1
  %zrv_p = icmp ne i32 %zrv_b, 0
  %zp_ge0 = fcmp oge float %zp_v, 0.0
  %zp_le1 = fcmp ole float %zp_v, 1.0
  %zp_fin = and i1 %zp_ge0, %zp_le1
  %omz_p = fsub float 1.0, %zp_v
  %rho_p0 = select i1 %zrv_p, float %zp_v, float %omz_p
  %rho_p1 = call float @llvm.maxnum.f32(float %rho_p0, float 0.0)
  %rho_pr = select i1 %zp_fin, float %rho_p1, float 0.0

  %pr03 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp_g, i32 0, i32 0, i32 0)
  %pr47 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp_g, i32 16, i32 0, i32 0)
  %pr8t = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp_g, i32 32, i32 0, i32 0)
  %fx_pi = extractelement <4 x i32> %cn_g, i32 2
  %fy_pi = extractelement <4 x i32> %cn_g, i32 3
  %fx_p = bitcast i32 %fx_pi to float
  %fy_p = bitcast i32 %fy_pi to float
  %ppx_f = uitofp i32 %ppx to float
  %ppy_f = uitofp i32 %ppy to float
  %xn_p0 = fmul float %ppx_f, 0x3F51111120000000
  %xn_p = fadd float %xn_p0, -1.0
  %yn_p0 = fmul float %ppy_f, 0x3F5E573AC0000000
  %yn_p = fsub float 1.0, %yn_p0
  %ifx_p = call float @llvm.amdgcn.rcp.f32(float %fx_p)
  %ify_p = call float @llvm.amdgcn.rcp.f32(float %fy_p)
  %rx_p = fmul float %xn_p, %ifx_p
  %ry_p = fmul float %yn_p, %ify_p

  %mr0 = extractelement <4 x float> %pr03, i32 0
  %mr1 = extractelement <4 x float> %pr03, i32 1
  %mr2 = extractelement <4 x float> %pr03, i32 2
  %mr3 = extractelement <4 x float> %pr03, i32 3
  %mr4 = extractelement <4 x float> %pr47, i32 0
  %mr5 = extractelement <4 x float> %pr47, i32 1
  %mr6 = extractelement <4 x float> %pr47, i32 2
  %mr7 = extractelement <4 x float> %pr47, i32 3
  %mr8 = extractelement <4 x float> %pr8t, i32 0
  %mt0 = extractelement <4 x float> %pr8t, i32 1
  %mt1 = extractelement <4 x float> %pr8t, i32 2
  %mt2 = extractelement <4 x float> %pr8t, i32 3

  %px0 = fmul float %mr0, %rx_p
  %px1 = fmul float %mr1, %ry_p
  %pxt = fmul float %rho_pr, %mt0
  %pxs0 = fadd float %px0, %px1
  %pxs1 = fadd float %mr2, %pxt
  %Px_p = fadd float %pxs0, %pxs1

  %py0 = fmul float %mr3, %rx_p
  %py1 = fmul float %mr4, %ry_p
  %pyt = fmul float %rho_pr, %mt1
  %pys0 = fadd float %py0, %py1
  %pys1 = fadd float %mr5, %pyt
  %Py_p = fadd float %pys0, %pys1

  %pz0 = fmul float %mr6, %rx_p
  %pz1 = fmul float %mr7, %ry_p
  %pzt = fmul float %rho_pr, %mt2
  %pzs0 = fadd float %pz0, %pz1
  %pzs1 = fadd float %mr8, %pzt
  %Pz_p = fadd float %pzs0, %pzs1

  %pz_ok = fcmp ogt float %Pz_p, 0.125
  %ivz_p = call float @llvm.amdgcn.rcp.f32(float %Pz_p)
  %qx_p = fmul float %Px_p, %ivz_p
  %qy_p = fmul float %Py_p, %ivz_p
  %ux_p = fmul float %qx_p, %fx_p
  %uy_p = fmul float %qy_p, %fy_p
  %dux_p = fsub float %ux_p, %xn_p
  %duy_p = fsub float %yn_p, %uy_p
  %vx16_f = fmul float %dux_p, 60.0
  %vy16_f = fmul float %duy_p, 33.75
  %kxf_0 = fadd float %vx16_f, 15.5
  %kyf_0 = fadd float %vy16_f, 15.5
  %kxf_fl = call float @llvm.floor.f32(float %kxf_0)
  %kyf_fl = call float @llvm.floor.f32(float %kyf_0)
  %kxc_i = fptosi float %kxf_fl to i32
  %kyc_i = fptosi float %kyf_fl to i32

  %kx_in0 = icmp sge i32 %kxc_i, -2
  %kx_in1 = icmp sle i32 %kxc_i, 33
  %ky_in0 = icmp sge i32 %kyc_i, -2
  %ky_in1 = icmp sle i32 %kyc_i, 33
  %kxy_0 = and i1 %kx_in0, %kx_in1
  %kxy_1 = and i1 %ky_in0, %ky_in1
  %kxy_ok = and i1 %kxy_0, %kxy_1
  %pr_ok = and i1 %pz_ok, %kxy_ok

  %kx0_u = add i32 %kxc_i, -4
  %ky0_u = add i32 %kyc_i, -4
  %kx0_c0 = call i32 @llvm.smax.i32(i32 %kx0_u, i32 0)
  %kx0_pr = call i32 @llvm.smin.i32(i32 %kx0_c0, i32 24)
  %ky0_c0 = call i32 @llvm.smax.i32(i32 %ky0_u, i32 0)
  %ky0_pr = call i32 @llvm.smin.i32(i32 %ky0_c0, i32 24)
  %ky0_sh = shl i32 %ky0_pr, 8
  %kxy_pk = or i32 %kx0_pr, %ky0_sh
  %sl_kxy = add i32 %tid_pr, 360
  %psl_kxy = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %sl_kxy
  store i32 %kxy_pk, ptr addrspace(3) %psl_kxy, align 4
  br i1 %pr_ok, label %sync_pred, label %mark_pr_bad

mark_pr_bad:
  %p368_b = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 368
  store i32 1, ptr addrspace(3) %p368_b, align 16
  br label %sync_pred

sync_pred:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %p368_r = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 368
  %pr_bad = load i32, ptr addrspace(3) %p368_r, align 16
  %is_pr_bad = icmp ne i32 %pr_bad, 0
  br i1 %is_pr_bad, label %full_l16, label %loc_preload

loc_preload:
  ; Each 16-lane sub-block loads its 12x10 packed-u8 A16 window (30 i32s) into @s_lds[sb*30 .. +29]
  %pa16_l = getelementptr i8, ptr addrspace(4) %tbl, i64 160
  %va16_l = load <4 x i32>, ptr addrspace(4) %pa16_l, align 16, !invariant.load !0
  %tid_lp = call i32 @vbar(i32 %tid)
  %sb_lp = lshr i32 %tid_lp, 4
  %lt_lp = and i32 %tid_lp, 15
  %sbx_lp = and i32 %sb_lp, 1
  %sby_lp = lshr i32 %sb_lp, 1
  %sbx2_lp = shl i32 %sbx_lp, 1
  %sby2_lp = shl i32 %sby_lp, 1
  %cx16_lp0 = mul i32 %gx, 3
  %cy16_lp0 = mul i32 %gy, 3
  %cx16_lp = add i32 %cx16_lp0, %sbx2_lp
  %cy16_lp = add i32 %cy16_lp0, %sby2_lp
  %sl_lp = add i32 %sb_lp, 360
  %psl_lp = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %sl_lp
  %kxy_lp = load i32, ptr addrspace(3) %psl_lp, align 4
  %kx0_lp = and i32 %kxy_lp, 255
  %ky0_lp = lshr i32 %kxy_lp, 8
  %ax_b0 = add i32 %cx16_lp, %kx0_lp
  %ax_bs = add i32 %ax_b0, -16
  %ay_b0 = add i32 %cy16_lp, %ky0_lp
  %ay_bs = add i32 %ay_b0, -16
  %sb30_lp = mul i32 %sb_lp, 30
  br label %lp_loop

lp_loop:
  %gi_l = phi i32 [ %lt_lp, %loc_preload ], [ %gi_ln, %lp_nx ]
  %in30_l = icmp ult i32 %gi_l, 30
  br i1 %in30_l, label %lp_do, label %lp_sync
lp_do:
  %lm3 = mul i32 %gi_l, 21846
  %lry = lshr i32 %lm3, 16
  %lry3 = mul i32 %lry, 3
  %lc3 = sub i32 %gi_l, %lry3
  %lrx = shl i32 %lc3, 2
  %lax0 = add i32 %ax_bs, %lrx
  %lay0 = add i32 %ay_bs, %lry
  %lay_c0 = call i32 @llvm.smax.i32(i32 %lay0, i32 0)
  %lay_c = call i32 @llvm.smin.i32(i32 %lay_c0, i32 67)
  %lx_in0 = icmp sge i32 %lax0, 0
  %lx_in1 = icmp sle i32 %lax0, 116
  %lx_fast = and i1 %lx_in0, %lx_in1
  br i1 %lx_fast, label %lp_fast4, label %lp_clamp4

lp_fast4:
  %lr16 = mul i32 %lay_c, 120
  %lo16 = add i32 %lr16, %lax0
  %lal0 = and i32 %lo16, -4
  %lrm = and i32 %lo16, 3
  %ldw0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va16_l, i32 %lal0, i32 0, i32 0)
  %lis_al = icmp eq i32 %lrm, 0
  br i1 %lis_al, label %lp_st, label %lp_hi
lp_hi:
  %lal1 = add i32 %lal0, 4
  %ldw1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va16_l, i32 %lal1, i32 0, i32 0)
  %ldwm = call i32 @llvm.amdgcn.alignbyte(i32 %ldw1, i32 %ldw0, i32 %lrm)
  br label %lp_st

lp_clamp4:
  %lax1 = add i32 %lax0, 1
  %lax2 = add i32 %lax0, 2
  %lax3 = add i32 %lax0, 3
  %lu0 = call i32 @ld_u8_i32(<4 x i32> %va16_l, i32 %lax0, i32 %lay_c, i32 120, i32 67, i32 119)
  %lu1 = call i32 @ld_u8_i32(<4 x i32> %va16_l, i32 %lax1, i32 %lay_c, i32 120, i32 67, i32 119)
  %lu2 = call i32 @ld_u8_i32(<4 x i32> %va16_l, i32 %lax2, i32 %lay_c, i32 120, i32 67, i32 119)
  %lu3 = call i32 @ld_u8_i32(<4 x i32> %va16_l, i32 %lax3, i32 %lay_c, i32 120, i32 67, i32 119)
  %lu1s = shl i32 %lu1, 8
  %lu2s = shl i32 %lu2, 16
  %lu3s = shl i32 %lu3, 24
  %lu01 = or i32 %lu0, %lu1s
  %lu23 = or i32 %lu2s, %lu3s
  %ldwc = or i32 %lu01, %lu23
  br label %lp_st

lp_st:
  %ldw = phi i32 [ %ldw0, %lp_fast4 ], [ %ldwm, %lp_hi ], [ %ldwc, %lp_clamp4 ]
  %lwi = add i32 %sb30_lp, %gi_l
  %plw = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %lwi
  store i32 %ldw, ptr addrspace(3) %plw, align 4
  br label %lp_nx
lp_nx:
  %gi_ln = add i32 %gi_l, 16
  %mlp = icmp ult i32 %gi_ln, 32
  br i1 %mlp, label %lp_loop, label %lp_sync

lp_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Evaluate 8x8 = 64 zero-mean 3x3 SADs (each lane evaluates a 2x2 block = 2 calls to @eval16_pair_rows!)
  %tid_le0 = call i32 @vbar(i32 %tid)
  %sb_le0 = lshr i32 %tid_le0, 4
  %lt_le0 = and i32 %tid_le0, 15
  %lx4_0 = and i32 %lt_le0, 3
  %ly4_0 = lshr i32 %lt_le0, 2
  %dx_l0 = shl i32 %lx4_0, 1
  %dy_l0 = shl i32 %ly4_0, 1
  %dy_l1 = or i32 %dy_l0, 1
  %dy_l2 = add i32 %dy_l0, 2
  %sb30_le0 = mul i32 %sb_le0, 30
  %lr0 = call i32 @ld_loc_row4(i32 %sb30_le0, i32 %dy_l0, i32 %dx_l0)
  %lr1 = call i32 @ld_loc_row4(i32 %sb30_le0, i32 %dy_l1, i32 %dx_l0)
  %lr2 = call i32 @ld_loc_row4(i32 %sb30_le0, i32 %dy_l2, i32 %dx_l0)
  %sb9_le0 = mul i32 %sb_le0, 9
  %bb_le0 = add i32 %sb9_le0, 324
  %sp_r0 = call <2 x i32> @eval16_pair_rows(i32 %lr0, i32 %lr1, i32 %lr2, i32 %bb_le0)

  %tid_le1 = call i32 @vbar(i32 %tid)
  %sb_le1 = lshr i32 %tid_le1, 4
  %lt_le1 = and i32 %tid_le1, 15
  %lx4_1 = and i32 %lt_le1, 3
  %ly4_1 = lshr i32 %lt_le1, 2
  %dx_l1 = shl i32 %lx4_1, 1
  %dy_l0b = shl i32 %ly4_1, 1
  %dy_l3 = add i32 %dy_l0b, 3
  %sb30_le1 = mul i32 %sb_le1, 30
  %lr3 = call i32 @ld_loc_row4(i32 %sb30_le1, i32 %dy_l3, i32 %dx_l1)
  %sb9_le1 = mul i32 %sb_le1, 9
  %bb_le1 = add i32 %sb9_le1, 324
  %sp_r1 = call <2 x i32> @eval16_pair_rows(i32 %lr1, i32 %lr2, i32 %lr3, i32 %bb_le1)

  %tid_le = call i32 @vbar(i32 %tid)
  %sb_le = lshr i32 %tid_le, 4
  %lt_le = and i32 %tid_le, 15
  %lx4 = and i32 %lt_le, 3
  %ly4 = lshr i32 %lt_le, 2
  %dx_l = shl i32 %lx4, 1
  %dy_la = shl i32 %ly4, 1
  %sl_le = add i32 %sb_le, 360
  %psl_le = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %sl_le
  %kxy_le = load i32, ptr addrspace(3) %psl_le, align 4
  %kx0_le = and i32 %kxy_le, 255
  %ky0_le = lshr i32 %kxy_le, 8
  %kxa = add i32 %kx0_le, %dx_l
  %kxb = add i32 %kxa, 1
  %kya = add i32 %ky0_le, %dy_la
  %kyb = add i32 %kya, 1

  %dxa = add i32 %kxa, -15
  %dxb = add i32 %kxb, -15
  %dya = add i32 %kya, -15
  %dyb = add i32 %kyb, -15
  %adxa = call i32 @llvm.abs.i32(i32 %dxa, i1 false)
  %adxb = call i32 @llvm.abs.i32(i32 %dxb, i1 false)
  %adya = call i32 @llvm.abs.i32(i32 %dya, i1 false)
  %adyb = call i32 @llvm.abs.i32(i32 %dyb, i1 false)

  %v00 = extractelement <2 x i32> %sp_r0, i32 0
  %v10 = extractelement <2 x i32> %sp_r0, i32 1
  %v01 = extractelement <2 x i32> %sp_r1, i32 0
  %v11 = extractelement <2 x i32> %sp_r1, i32 1

  %f00 = uitofp i32 %v00 to float
  %f10 = uitofp i32 %v10 to float
  %f01 = uitofp i32 %v01 to float
  %f11 = uitofp i32 %v11 to float
  %r00 = fmul float %f00, 0x3F09621300000000
  %r10 = fmul float %f10, 0x3F09621300000000
  %r01 = fmul float %f01, 0x3F09621300000000
  %r11 = fmul float %f11, 0x3F09621300000000

  %m00 = add i32 %adxa, %adya
  %m10 = add i32 %adxb, %adya
  %m01 = add i32 %adxa, %adyb
  %m11 = add i32 %adxb, %adyb
  %mf00 = uitofp i32 %m00 to float
  %mf10 = uitofp i32 %m10 to float
  %mf01 = uitofp i32 %m01 to float
  %mf11 = uitofp i32 %m11 to float
  %pn00 = fmul float %mf00, 0x3F30624DE0000000
  %pn10 = fmul float %mf10, 0x3F30624DE0000000
  %pn01 = fmul float %mf01, 0x3F30624DE0000000
  %pn11 = fmul float %mf11, 0x3F30624DE0000000
  %c00 = fadd float %r00, %pn00
  %c10 = fadd float %r10, %pn10
  %c01 = fadd float %r01, %pn01
  %c11 = fadd float %r11, %pn11

  %kya32 = shl i32 %kya, 5
  %kyb32 = shl i32 %kyb, 5
  %pk00 = add i32 %kya32, %kxa
  %pk10 = add i32 %kya32, %kxb
  %pk01 = add i32 %kyb32, %kxa
  %pk11 = add i32 %kyb32, %kxb

  %w_10 = fcmp olt float %c10, %c00
  %bs_a = select i1 %w_10, float %c10, float %c00
  %br_a = select i1 %w_10, float %r10, float %r00
  %bk_a = select i1 %w_10, i32 %pk10, i32 %pk00
  %w_01 = fcmp olt float %c01, %bs_a
  %bs_b = select i1 %w_01, float %c01, float %bs_a
  %br_b = select i1 %w_01, float %r01, float %br_a
  %bk_b = select i1 %w_01, i32 %pk01, i32 %bk_a
  %w_11 = fcmp olt float %c11, %bs_b
  %bs_l = select i1 %w_11, float %c11, float %bs_b
  %br_l = select i1 %w_11, float %r11, float %br_b
  %bk_l = select i1 %w_11, i32 %pk11, i32 %bk_b

  ; Store 4 local cell entries (u11<<10 | pk) in @s_lds[384 + tid*4 .. +3] for exact s2
  %u00_a = add i32 %v00, 8
  %u00_b = lshr i32 %u00_a, 4
  %u00_c = call i32 @llvm.umin.i32(i32 %u00_b, i32 2047)
  %u00_s = shl i32 %u00_c, 10
  %e_00 = or i32 %u00_s, %pk00

  %u10_a = add i32 %v10, 8
  %u10_b = lshr i32 %u10_a, 4
  %u10_c = call i32 @llvm.umin.i32(i32 %u10_b, i32 2047)
  %u10_s = shl i32 %u10_c, 10
  %e_10 = or i32 %u10_s, %pk10

  %u01_a = add i32 %v01, 8
  %u01_b = lshr i32 %u01_a, 4
  %u01_c = call i32 @llvm.umin.i32(i32 %u01_b, i32 2047)
  %u01_s = shl i32 %u01_c, 10
  %e_01 = or i32 %u01_s, %pk01

  %u11_a = add i32 %v11, 8
  %u11_b = lshr i32 %u11_a, 4
  %u11_c = call i32 @llvm.umin.i32(i32 %u11_b, i32 2047)
  %u11_s = shl i32 %u11_c, 10
  %e_11 = or i32 %u11_s, %pk11

  %le_b = shl i32 %tid_le, 2
  %le_0 = add i32 %le_b, 384
  %le_1 = or i32 %le_0, 1
  %le_2 = or i32 %le_0, 2
  %le_3 = or i32 %le_0, 3
  %ple_0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %le_0
  %ple_1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %le_1
  %ple_2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %le_2
  %ple_3 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %le_3
  store i32 %e_00, ptr addrspace(3) %ple_0, align 16
  store i32 %e_10, ptr addrspace(3) %ple_1, align 4
  store i32 %e_01, ptr addrspace(3) %ple_2, align 8
  store i32 %e_11, ptr addrspace(3) %ple_3, align 4

  %prw_ll = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %tid_le
  store float %br_l, ptr addrspace(3) %prw_ll, align 4
  %bkl_sh = shl i32 %bk_l, 6
  %bkl_tg = or i32 %bkl_sh, %tid_le
  call void @reduce16_min_idx(i32 %tid_le, float %bs_l, i32 %bkl_tg)

  %tid_lr = call i32 @vbar(i32 %tid_le)
  %sb_lr = lshr i32 %tid_lr, 4
  %lt_lr = and i32 %tid_lr, 15
  %kv0_lr = shl i32 %sb_lr, 5
  %kv1_lr = or i32 %kv0_lr, 1
  %ptg_lr = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %kv1_lr
  %wtg_lr = load i32, ptr addrspace(3) %ptg_lr, align 4
  %wln_lr = and i32 %wtg_lr, 63
  %wpk_lr = lshr i32 %wtg_lr, 6
  %ps1_lr = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %wln_lr
  %s1_lr = load float, ptr addrspace(3) %ps1_lr, align 4
  %wkx_lr = and i32 %wpk_lr, 31
  %wky_lr = lshr i32 %wpk_lr, 5

  %lr_b = shl i32 %tid_lr, 2
  %lr_i0 = add i32 %lr_b, 384
  %lr_i1 = or i32 %lr_i0, 1
  %lr_i2 = or i32 %lr_i0, 2
  %lr_i3 = or i32 %lr_i0, 3
  %plr_0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %lr_i0
  %plr_1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %lr_i1
  %plr_2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %lr_i2
  %plr_3 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %lr_i3
  %le0_v = load i32, ptr addrspace(3) %plr_0, align 16
  %le1_v = load i32, ptr addrspace(3) %plr_1, align 4
  %le2_v = load i32, ptr addrspace(3) %plr_2, align 8
  %le3_v = load i32, ptr addrspace(3) %plr_3, align 4
  %ls2_0 = call float @chk_loc_s2(i32 %le0_v, i32 %wkx_lr, i32 %wky_lr)
  %ls2_1 = call float @chk_loc_s2(i32 %le1_v, i32 %wkx_lr, i32 %wky_lr)
  %ls2_2 = call float @chk_loc_s2(i32 %le2_v, i32 %wkx_lr, i32 %wky_lr)
  %ls2_3 = call float @chk_loc_s2(i32 %le3_v, i32 %wkx_lr, i32 %wky_lr)
  %ls2_01 = call float @llvm.minnum.f32(float %ls2_0, float %ls2_1)
  %ls2_23 = call float @llvm.minnum.f32(float %ls2_2, float %ls2_3)
  %ls2_m = call float @llvm.minnum.f32(float %ls2_01, float %ls2_23)
  call void @reduce16_min_idx(i32 %tid_lr, float %ls2_m, i32 0)

  %ps2_lr = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %kv0_lr
  %s2i_lr = load i32, ptr addrspace(3) %ps2_lr, align 8
  %s2_lr = bitcast i32 %s2i_lr to float
  %den_lr = fadd float %s1_lr, 0x3F50624DE0000000
  %inv_lr = call float @llvm.amdgcn.rcp.f32(float %den_lr)
  %pk_lr = fmul float %s2_lr, %inv_lr

  %is_lt0_lr = icmp eq i32 %lt_lr, 0
  br i1 %is_lt0_lr, label %chk_loc_gate, label %sync_loc_gate

chk_loc_gate:
  %sb4_lr = shl i32 %sb_lr, 2
  %sb4_lr2 = or i32 %sb4_lr, 2
  %pm2_lr = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %sb4_lr2
  store float %pk_lr, ptr addrspace(3) %pm2_lr, align 4
  %ppk_lr = getelementptr [16 x i32], ptr addrspace(3) @s_pk16, i32 0, i32 %sb_lr
  store i32 %wpk_lr, ptr addrspace(3) %ppk_lr, align 4

  %sl_lg = add i32 %sb_lr, 360
  %psl_lg = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %sl_lg
  %kxy_lg = load i32, ptr addrspace(3) %psl_lg, align 4
  %kx0_lg = and i32 %kxy_lg, 255
  %ky0_lg = lshr i32 %kxy_lg, 8
  %kx7_lg = add i32 %kx0_lg, 7
  %ky7_lg = add i32 %ky0_lg, 7

  %at_xl = icmp eq i32 %wkx_lr, %kx0_lg
  %un_xl = icmp ugt i32 %kx0_lg, 0
  %bd_xl = and i1 %at_xl, %un_xl
  %at_xr = icmp eq i32 %wkx_lr, %kx7_lg
  %un_xr = icmp ult i32 %kx0_lg, 24
  %bd_xr = and i1 %at_xr, %un_xr
  %at_yl = icmp eq i32 %wky_lr, %ky0_lg
  %un_yl = icmp ugt i32 %ky0_lg, 0
  %bd_yl = and i1 %at_yl, %un_yl
  %at_yr = icmp eq i32 %wky_lr, %ky7_lg
  %un_yr = icmp ult i32 %ky0_lg, 24
  %bd_yr = and i1 %at_yr, %un_yr
  %bd_x = or i1 %bd_xl, %bd_xr
  %bd_y = or i1 %bd_yl, %bd_yr
  %hit_bd = or i1 %bd_x, %bd_y

  %hi_sad = fcmp ogt float %s1_lr, 0x3FBFAE1480000000
  %lo_pk = fcmp olt float %pk_lr, 0x3FF1EB8520000000
  %wk_m = or i1 %hi_sad, %lo_pk
  %bad_m = or i1 %hit_bd, %wk_m

  %tx_lg = add i32 %sb_lr, 364
  %ptx_lg = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %tx_lg
  %istx_lg = load i32, ptr addrspace(3) %ptx_lg, align 4
  %has_tx = icmp ne i32 %istx_lg, 0
  %fl_sb = and i1 %has_tx, %bad_m
  %fl_i = zext i1 %fl_sb to i32
  %fl_sl = add i32 %sb_lr, 372
  %pfl_sl = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %fl_sl
  store i32 %fl_i, ptr addrspace(3) %pfl_sl, align 4
  br label %sync_loc_gate

sync_loc_gate:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %ptx0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 364
  %ptx1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 365
  %ptx2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 366
  %ptx3 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 367
  %nt0 = load i32, ptr addrspace(3) %ptx0, align 16
  %nt1 = load i32, ptr addrspace(3) %ptx1, align 4
  %nt2 = load i32, ptr addrspace(3) %ptx2, align 8
  %nt3 = load i32, ptr addrspace(3) %ptx3, align 4
  %nt01 = add i32 %nt0, %nt1
  %nt23 = add i32 %nt2, %nt3
  %ntx = add i32 %nt01, %nt23

  %pfl0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 372
  %pfl1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 373
  %pfl2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 374
  %pfl3 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 375
  %nf0 = load i32, ptr addrspace(3) %pfl0, align 16
  %nf1 = load i32, ptr addrspace(3) %pfl1, align 4
  %nf2 = load i32, ptr addrspace(3) %pfl2, align 8
  %nf3 = load i32, ptr addrspace(3) %pfl3, align 4
  %nf01 = add i32 %nf0, %nf1
  %nf23 = add i32 %nf2, %nf3
  %nfl = add i32 %nf01, %nf23

  %nfl2 = shl i32 %nfl, 1
  %any_tx = icmp ugt i32 %ntx, 0
  %ge_half = icmp uge i32 %nfl2, %ntx
  %do_fb0 = and i1 %any_tx, %ge_half
  br i1 %do_fb0, label %loc_failed, label %s2_l4_pre

loc_failed:
  %seq_s = extractelement <4 x i32> %cn_g, i32 1
  %gx3_s = mul i32 %gx, 3
  %gy5_s = mul i32 %gy, 5
  %gxy_s = add i32 %gx3_s, %gy5_s
  %hsh_s = add i32 %gxy_s, %seq_s
  %m3_s = and i32 %hsh_s, 3
  %is_sent = icmp eq i32 %m3_s, 0
  br i1 %is_sent, label %full_l16, label %drop_loc_quad

drop_loc_quad:
  %tid_dr = call i32 @vbar(i32 %tid)
  %in4_dr = icmp ult i32 %tid_dr, 4
  br i1 %in4_dr, label %clr_dr_pk, label %s2_l4_pre
clr_dr_pk:
  %dr4 = shl i32 %tid_dr, 2
  %dr4_2 = or i32 %dr4, 2
  %pdr = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %dr4_2
  store float 0.0, ptr addrspace(3) %pdr, align 8
  br label %s2_l4_pre

full_l16:
  %pa16 = getelementptr i8, ptr addrspace(4) %tbl, i64 160
  %va16 = load <4 x i32>, ptr addrspace(4) %pa16, align 16, !invariant.load !0
  %tid_fl = call i32 @vbar(i32 %tid)
  ; Initialize per-lane top-4 slots at @s_lds[384 + tid*4 .. +3] to 0xFFFFFFFF
  %t4_b = shl i32 %tid_fl, 2
  %t4_0 = add i32 %t4_b, 384
  %t4_1 = or i32 %t4_0, 1
  %t4_2 = or i32 %t4_0, 2
  %t4_3 = or i32 %t4_0, 3
  %pt4_0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %t4_0
  %pt4_1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %t4_1
  %pt4_2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %t4_2
  %pt4_3 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %t4_3
  store i32 -1, ptr addrspace(3) %pt4_0, align 16
  store i32 -1, ptr addrspace(3) %pt4_1, align 4
  store i32 -1, ptr addrspace(3) %pt4_2, align 8
  store i32 -1, ptr addrspace(3) %pt4_3, align 4

  %cx16_f = mul i32 %gx, 3
  %cy16_f = mul i32 %gy, 3
  %x16_min = add i32 %cx16_f, -16
  %y16_min = add i32 %cy16_f, -16
  br label %a16_pre_loop

a16_pre_loop:
  %gi16 = phi i32 [ %tid_fl, %full_l16 ], [ %gi16n, %a16_pre_nx ]
  %in324 = icmp ult i32 %gi16, 324
  br i1 %in324, label %a16_pre_do, label %full_a16_sync
a16_pre_do:
  %gm9 = mul i32 %gi16, 7282
  %ry36 = lshr i32 %gm9, 16
  %ry36_9 = mul i32 %ry36, 9
  %gc9 = sub i32 %gi16, %ry36_9
  %rx36 = shl i32 %gc9, 2
  %ax0 = add i32 %x16_min, %rx36
  %ay0 = add i32 %y16_min, %ry36
  %ay_c0 = call i32 @llvm.smax.i32(i32 %ay0, i32 0)
  %ay_c = call i32 @llvm.smin.i32(i32 %ay_c0, i32 67)
  %x_in0 = icmp sge i32 %ax0, 0
  %x_in1 = icmp sle i32 %ax0, 116
  %x_fast = and i1 %x_in0, %x_in1
  br i1 %x_fast, label %a16_fast4, label %a16_clamp4

a16_fast4:
  %r16_off = mul i32 %ay_c, 120
  %o16_0 = add i32 %r16_off, %ax0
  %al16_0 = and i32 %o16_0, -4
  %rm16 = and i32 %o16_0, 3
  %dw16_0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va16, i32 %al16_0, i32 0, i32 0)
  %is_al16 = icmp eq i32 %rm16, 0
  br i1 %is_al16, label %a16_st, label %a16_ld_hi
a16_ld_hi:
  %al16_1 = add i32 %al16_0, 4
  %dw16_1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va16, i32 %al16_1, i32 0, i32 0)
  %dw16_m = call i32 @llvm.amdgcn.alignbyte(i32 %dw16_1, i32 %dw16_0, i32 %rm16)
  br label %a16_st

a16_clamp4:
  %ax1 = add i32 %ax0, 1
  %ax2 = add i32 %ax0, 2
  %ax3 = add i32 %ax0, 3
  %uc_0 = call i32 @ld_u8_i32(<4 x i32> %va16, i32 %ax0, i32 %ay_c, i32 120, i32 67, i32 119)
  %uc_1 = call i32 @ld_u8_i32(<4 x i32> %va16, i32 %ax1, i32 %ay_c, i32 120, i32 67, i32 119)
  %uc_2 = call i32 @ld_u8_i32(<4 x i32> %va16, i32 %ax2, i32 %ay_c, i32 120, i32 67, i32 119)
  %uc_3 = call i32 @ld_u8_i32(<4 x i32> %va16, i32 %ax3, i32 %ay_c, i32 120, i32 67, i32 119)
  %uc_1s = shl i32 %uc_1, 8
  %uc_2s = shl i32 %uc_2, 16
  %uc_3s = shl i32 %uc_3, 24
  %uc_01 = or i32 %uc_0, %uc_1s
  %uc_23 = or i32 %uc_2s, %uc_3s
  %dw16_c = or i32 %uc_01, %uc_23
  br label %a16_st

a16_st:
  %dw16 = phi i32 [ %dw16_0, %a16_fast4 ], [ %dw16_m, %a16_ld_hi ], [ %dw16_c, %a16_clamp4 ]
  %p16 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %gi16
  store i32 %dw16, ptr addrspace(3) %p16, align 4
  br label %a16_pre_nx
a16_pre_nx:
  %gi16n = add i32 %gi16, 64
  br label %a16_pre_loop

full_a16_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Full 32x32 = 1024 L16 offset search per sub-block with 3-row sliding window (1 new row loaded per ky!)
  %tid_i = call i32 @vbar(i32 %tid)
  %sb_i = lshr i32 %tid_i, 4
  %lt_i = and i32 %tid_i, 15
  %sbx_i = and i32 %sb_i, 1
  %sby_i = lshr i32 %sb_i, 1
  %sbx2_i = shl i32 %sbx_i, 1
  %sby2_i = shl i32 %sby_i, 1
  %kx0_i = shl i32 %lt_i, 1
  %tx0_i = add i32 %sbx2_i, %kx0_i
  %ty1_i = add i32 %sby2_i, 1
  %rw0_0 = call i32 @ld_a16_row4(i32 %sby2_i, i32 %tx0_i)
  %rw1_0 = call i32 @ld_a16_row4(i32 %ty1_i, i32 %tx0_i)
  br label %c16_loop

c16_loop:
  %ky    = phi i32   [ 0,        %full_a16_sync ], [ %kyn,    %c16_nx ]
  %rw0   = phi i32   [ %rw0_0,   %full_a16_sync ], [ %rw1,    %c16_nx ]
  %rw1   = phi i32   [ %rw1_0,   %full_a16_sync ], [ %rw2,    %c16_nx ]
  %m3_pk = phi i32   [ -1,       %full_a16_sync ], [ %m3_nx,  %c16_nx ]
  %cb_s  = phi float [ 1000.0,   %full_a16_sync ], [ %cb_sn,  %c16_nx ]
  %cb_ki = phi i32   [ 32460799, %full_a16_sync ], [ %cb_kin, %c16_nx ]

  %tid_c  = call i32 @vbar(i32 %tid)
  %sb_c   = lshr i32 %tid_c, 4
  %lt_c   = and i32 %tid_c, 15
  %sbx_c  = and i32 %sb_c, 1
  %sby_c  = lshr i32 %sb_c, 1
  %sbx2_c = shl i32 %sbx_c, 1
  %sby2_c = shl i32 %sby_c, 1
  %kx0    = shl i32 %lt_c, 1
  %tx0_c  = add i32 %sbx2_c, %kx0
  %ty_r2_0 = add i32 %sby2_c, %ky
  %ty_r2  = add i32 %ty_r2_0, 2
  %rw2    = call i32 @ld_a16_row4(i32 %ty_r2, i32 %tx0_c)
  %sb9_c  = mul i32 %sb_c, 9
  %b_base_c = add i32 %sb9_c, 324
  %isads  = call <2 x i32> @eval16_pair_rows(i32 %rw0, i32 %rw1, i32 %rw2, i32 %b_base_c)
  %is0_v  = extractelement <2 x i32> %isads, i32 0
  %is1_v  = extractelement <2 x i32> %isads, i32 1
  %is0_f  = uitofp i32 %is0_v to float
  %is1_f  = uitofp i32 %is1_v to float
  %raw0   = fmul float %is0_f, 0x3F09621300000000
  %raw1   = fmul float %is1_f, 0x3F09621300000000

  %dx0_c = add i32 %kx0, -15
  %kx1_c = or i32 %kx0, 1
  %dx1_c = add i32 %kx1_c, -15
  %dy_c  = add i32 %ky, -15
  %adx0_c = call i32 @llvm.abs.i32(i32 %dx0_c, i1 false)
  %adx1_c = call i32 @llvm.abs.i32(i32 %dx1_c, i1 false)
  %ady_c  = call i32 @llvm.abs.i32(i32 %dy_c, i1 false)

  %mh0 = add i32 %adx0_c, %ady_c
  %mhf0 = uitofp i32 %mh0 to float
  %pen0 = fmul float %mhf0, 0x3F30624DE0000000
  %sc0 = fadd float %raw0, %pen0
  %ky32 = shl i32 %ky, 5
  %k0 = add i32 %ky32, %kx0
  %k0_sh = shl i32 %k0, 16
  %ki0 = or i32 %k0_sh, %is0_v
  %w0 = fcmp olt float %sc0, %cb_s
  %cb_s1 = select i1 %w0, float %sc0, float %cb_s
  %cb_ki1 = select i1 %w0, i32 %ki0, i32 %cb_ki

  %mh1 = add i32 %adx1_c, %ady_c
  %mhf1 = uitofp i32 %mh1 to float
  %pen1 = fmul float %mhf1, 0x3F30624DE0000000
  %sc1 = fadd float %raw1, %pen1
  %k1 = or i32 %k0, 1
  %k1_sh = shl i32 %k1, 16
  %ki1 = or i32 %k1_sh, %is1_v
  %w1 = fcmp olt float %sc1, %cb_s1
  %cb_sn = select i1 %w1, float %sc1, float %cb_s1
  %cb_kin = select i1 %w1, i32 %ki1, i32 %cb_ki1

  ; Top-4 per column update (only touches LDS when ent < m3!)
  %is0_p8 = add i32 %is0_v, 8
  %u11_0r = lshr i32 %is0_p8, 4
  %u11_0  = call i32 @llvm.umin.i32(i32 %u11_0r, i32 2047)
  %u11_0s = shl i32 %u11_0, 5
  %ent0   = or i32 %u11_0s, %ky
  %m3_0   = and i32 %m3_pk, 65535
  %upd0   = icmp ult i32 %ent0, %m3_0
  br i1 %upd0, label %do_t4_0, label %chk_t4_1

do_t4_0:
  %sl0_a = shl i32 %tid_c, 2
  %sl0   = add i32 %sl0_a, 384
  %nm3_0 = call i32 @ins_top4(i32 %sl0, i32 %ent0)
  br label %chk_t4_1

chk_t4_1:
  %m3_0f = phi i32 [ %m3_0, %c16_loop ], [ %nm3_0, %do_t4_0 ]
  %is1_p8 = add i32 %is1_v, 8
  %u11_1r = lshr i32 %is1_p8, 4
  %u11_1  = call i32 @llvm.umin.i32(i32 %u11_1r, i32 2047)
  %u11_1s = shl i32 %u11_1, 5
  %ent1   = or i32 %u11_1s, %ky
  %m3_1   = lshr i32 %m3_pk, 16
  %upd1   = icmp ult i32 %ent1, %m3_1
  br i1 %upd1, label %do_t4_1, label %c16_nx

do_t4_1:
  %sl1_a = shl i32 %tid_c, 2
  %sl1   = add i32 %sl1_a, 386
  %nm3_1 = call i32 @ins_top4(i32 %sl1, i32 %ent1)
  br label %c16_nx

c16_nx:
  %m3_1f = phi i32 [ %m3_1, %chk_t4_1 ], [ %nm3_1, %do_t4_1 ]
  %m3_1s = shl i32 %m3_1f, 16
  %m3_nx = or i32 %m3_0f, %m3_1s
  %kyn = add i32 %ky, 1
  %mc32 = icmp ult i32 %kyn, 32
  br i1 %mc32, label %c16_loop, label %c16_red, !llvm.loop !1

c16_red:
  %tid_s1 = call i32 @vbar(i32 %tid)
  %cb_kn  = lshr i32 %cb_kin, 16
  %cb_is  = and i32 %cb_kin, 65535
  %cb_isf = uitofp i32 %cb_is to float
  %cb_rn  = fmul float %cb_isf, 0x3F09621300000000
  %prw_ln = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %tid_s1
  store float %cb_rn, ptr addrspace(3) %prw_ln, align 4
  %k_sh6 = shl i32 %cb_kn, 6
  %k_tag = or i32 %k_sh6, %tid_s1
  call void @reduce16_min_idx(i32 %tid_s1, float %cb_sn, i32 %k_tag)

  %tid_ex = call i32 @vbar(i32 %tid_s1)
  %sb_ex = lshr i32 %tid_ex, 4
  %lt_ex = and i32 %tid_ex, 15
  %sb_kv0_ex = shl i32 %sb_ex, 5
  %sb_kv1_ex = or i32 %sb_kv0_ex, 1
  %ppk_tag = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %sb_kv1_ex
  %win_tag = load i32, ptr addrspace(3) %ppk_tag, align 4
  %win_ln = and i32 %win_tag, 63
  %pk1_k = lshr i32 %win_tag, 6
  %ps1_f = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %win_ln
  %s1_best = load float, ptr addrspace(3) %ps1_f, align 4

  %wkx = and i32 %pk1_k, 31
  %wky = lshr i32 %pk1_k, 5
  %ekx0 = shl i32 %lt_ex, 1
  %ekx1 = or i32 %ekx0, 1
  %ddx0 = sub i32 %ekx0, %wkx
  %ddx1 = sub i32 %ekx1, %wkx
  %addx0 = call i32 @llvm.abs.i32(i32 %ddx0, i1 false)
  %addx1 = call i32 @llvm.abs.i32(i32 %ddx1, i1 false)
  %far_x0 = icmp ugt i32 %addx0, 1
  %far_x1 = icmp ugt i32 %addx1, 1

  %slt_b = shl i32 %tid_ex, 2
  %slt_0 = add i32 %slt_b, 384
  %slt_1 = add i32 %slt_b, 386
  %s2_c0 = call float @best_s2_col(i32 %slt_0, i1 %far_x0, i32 %wky)
  %s2_c1 = call float @best_s2_col(i32 %slt_1, i1 %far_x1, i32 %wky)
  %s2_en = call float @llvm.minnum.f32(float %s2_c0, float %s2_c1)

  call void @reduce16_min_idx(i32 %tid_ex, float %s2_en, i32 0)
  %psb_s2 = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %sb_kv0_ex
  %sb_s2_i = load i32, ptr addrspace(3) %psb_s2, align 8
  %sb_s2 = bitcast i32 %sb_s2_i to float
  %den_pk = fadd float %s1_best, 0x3F50624DE0000000
  %inv_pk = call float @llvm.amdgcn.rcp.f32(float %den_pk)
  %peak_sb = fmul float %sb_s2, %inv_pk

  %is_lt0_s1 = icmp eq i32 %lt_ex, 0
  br i1 %is_lt0_s1, label %st_pk_early, label %s2_l4_pre
st_pk_early:
  %sb4_e = shl i32 %sb_ex, 2
  %sb4_e2 = or i32 %sb4_e, 2
  %pm2_e = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %sb4_e2
  store float %peak_sb, ptr addrspace(3) %pm2_e, align 4
  %psb_pke = getelementptr [16 x i32], ptr addrspace(3) @s_pk16, i32 0, i32 %sb_ex
  store i32 %pk1_k, ptr addrspace(3) %psb_pke, align 4
  br label %s2_l4_pre

s2_l4_pre:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %gx2 = shl i32 %gx, 1
  %gy2 = shl i32 %gy, 1

  ; Stillness fast-path (vp[10224] == 1 from egomo_pyr: 0 moving L16 tiles!) & Lite checkerboard half-grid ((flags & 2) != 0)
  %pp_top = getelementptr i8, ptr addrspace(4) %tbl, i64 208
  %vp_top = load <4 x i32>, ptr addrspace(4) %pp_top, align 16, !invariant.load !0
  %vpsz_t = extractelement <4 x i32> %vp_top, i32 2
  %has_st = icmp uge i32 %vpsz_t, 10240
  br i1 %has_st, label %chk_still_bm, label %chk_lite_bm

chk_still_bm:
  %ran_cnt = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp_top, i32 10224, i32 0, i32 0)
  %mov_cnt = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp_top, i32 10228, i32 0, i32 0)
  %ran_ok = icmp eq i32 %ran_cnt, 1
  %mov_z  = icmp eq i32 %mov_cnt, 0
  %is_still = and i1 %ran_ok, %mov_z
  br i1 %is_still, label %still_bm_out, label %chk_lite_bm

still_bm_out:
  %in4_st = icmp ult i32 %tid, 4
  br i1 %in4_st, label %still_sb, label %exit
still_sb:
  %st_sbx = and i32 %tid, 1
  %st_sby = lshr i32 %tid, 1
  %st_bx = add i32 %gx2, %st_sbx
  %st_by = add i32 %gy2, %st_sby
  %st_byok = icmp ult i32 %st_by, 45
  br i1 %st_byok, label %still_st, label %exit
still_st:
  %psmp_st = getelementptr i8, ptr addrspace(4) %tbl, i64 192
  %vsmp_st = load <4 x i32>, ptr addrspace(4) %psmp_st, align 16, !invariant.load !0
  %st_bi0 = mul i32 %st_by, 80
  %st_bi = add i32 %st_bi0, %st_bx
  %st_boff = shl i32 %st_bi, 4
  %st_or = or i32 %st_bx, %st_by
  %st_m3 = and i32 %st_or, 3
  %st_keep = icmp eq i32 %st_m3, 0
  %st_w = select i1 %st_keep, float 1.0, float 0.0
  %st_r = select i1 %st_keep, float 0x3F947AE140000000, float 0.0
  %st_v0 = insertelement <4 x float> <float 0.0, float 0.0, float 0.0, float 0.0>, float %st_r, i32 2
  %st_v = insertelement <4 x float> %st_v0, float %st_w, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %st_v, <4 x i32> %vsmp_st, i32 %st_boff, i32 0, i32 0)
  br label %exit

chk_lite_bm:
  %pc_top = getelementptr i8, ptr addrspace(4) %tbl, i64 112
  %cn_top = load <4 x i32>, ptr addrspace(4) %pc_top, align 16, !invariant.load !0
  %fl_top = extractelement <4 x i32> %cn_top, i32 0
  %lt_top = and i32 %fl_top, 2
  %is_lt_b = icmp ne i32 %lt_top, 0
  %gxy_xr = xor i32 %gx, %gy
  %odd_wg = and i32 %gxy_xr, 1
  %is_odd = icmp ne i32 %odd_wg, 0
  %sk_lite = and i1 %is_lt_b, %is_odd
  br i1 %sk_lite, label %lite_zero_out, label %do_s1_bm

lite_zero_out:
  %tid2_l = call i32 @vbar(i32 %tid)
  br label %s2_zero_out

do_s1_bm:
  call void @s1_l16(ptr addrspace(4) %tbl, i32 %gx, i32 %gy, i32 %tid)
  %tid2_s = call i32 @vbar(i32 %tid)

  ; Bit-exact Stage 2 early-exit if all 4 sub-blocks failed the L16 peak > 1.12 gate (w_out is guaranteed 0.0!)
  %ppk_m0 = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 2
  %ppk_m1 = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 6
  %ppk_m2 = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 10
  %ppk_m3 = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 14
  %pkm0 = load float, ptr addrspace(3) %ppk_m0, align 8
  %pkm1 = load float, ptr addrspace(3) %ppk_m1, align 8
  %pkm2 = load float, ptr addrspace(3) %ppk_m2, align 8
  %pkm3 = load float, ptr addrspace(3) %ppk_m3, align 8
  %pkm01 = call float @llvm.maxnum.f32(float %pkm0, float %pkm1)
  %pkm23 = call float @llvm.maxnum.f32(float %pkm2, float %pkm3)
  %pkmx = call float @llvm.maxnum.f32(float %pkm01, float %pkm23)
  %any_pk_ok = fcmp ogt float %pkmx, 0x3FF1EB8520000000
  br i1 %any_pk_ok, label %s2_active, label %s2_zero_out

s2_zero_out:
  %tid2_z = phi i32 [ %tid2_l, %lite_zero_out ], [ %tid2_s, %do_s1_bm ]
  %in4_z = icmp ult i32 %tid2_z, 4
  br i1 %in4_z, label %s2_zsb, label %exit
s2_zsb:
  %z_sbx = and i32 %tid2_z, 1
  %z_sby = lshr i32 %tid2_z, 1
  %z_bx = add i32 %gx2, %z_sbx
  %z_by = add i32 %gy2, %z_sby
  %z_byok = icmp ult i32 %z_by, 45
  br i1 %z_byok, label %s2_zst, label %exit
s2_zst:
  %psmp_z = getelementptr i8, ptr addrspace(4) %tbl, i64 192
  %vsmp_z = load <4 x i32>, ptr addrspace(4) %psmp_z, align 16, !invariant.load !0
  %z_bi0 = mul i32 %z_by, 80
  %z_bi = add i32 %z_bi0, %z_bx
  %z_boff = shl i32 %z_bi, 4
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> zeroinitializer, <4 x i32> %vsmp_z, i32 %z_boff, i32 0, i32 0)
  br label %exit

s2_active:
  %tid2 = call i32 @vbar(i32 %tid2_s)
  %pa4 = getelementptr i8, ptr addrspace(4) %tbl, i64 128
  %va4 = load <4 x i32>, ptr addrspace(4) %pa4, align 16, !invariant.load !0
  %pb4 = getelementptr i8, ptr addrspace(4) %tbl, i64 144
  %vb4 = load <4 x i32>, ptr addrspace(4) %pb4, align 16, !invariant.load !0

  ; Stage 2 (L4, 480x270): Reuse @s_lds for packed-u8 B4 [0..35], A4_zero [36..71], A4_tiles [72..191], fsad/zd [256..383]
  %gx12 = mul i32 %gx, 12
  %gy12 = mul i32 %gy, 12
  %in36_b4 = icmp ult i32 %tid2, 36
  br i1 %in36_b4, label %b4z_dw, label %ld_a4_tiles
b4z_dw:
  %bm3 = mul i32 %tid2, 21846
  %r12 = lshr i32 %bm3, 16
  %r12_3 = mul i32 %r12, 3
  %dw3 = sub i32 %tid2, %r12_3
  %c12_0 = shl i32 %dw3, 2
  %xb4 = add i32 %gx12, %c12_0
  %yb4 = add i32 %gy12, %r12
  %yb4_c = call i32 @llvm.smin.i32(i32 %yb4, i32 269)
  %row4_b = mul i32 %yb4_c, 480
  %off4_b = add i32 %row4_b, %xb4
  %dwb = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vb4, i32 %off4_b, i32 0, i32 0)
  %dwz = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va4, i32 %off4_b, i32 0, i32 0)
  %pb4_w = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %tid2
  %z4_wi = add i32 %tid2, 36
  %pz4_w = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %z4_wi
  store i32 %dwb, ptr addrspace(3) %pb4_w, align 4
  store i32 %dwz, ptr addrspace(3) %pz4_w, align 4
  br label %ld_a4_tiles

ld_a4_tiles:
  %sb_t = lshr i32 %tid2, 4
  %lt_t = and i32 %tid2, 15
  %sbx_t = and i32 %sb_t, 1
  %sby_t = lshr i32 %sb_t, 1
  %bx_t = add i32 %gx2, %sbx_t
  %by_t = add i32 %gy2, %sby_t
  %psb_pkt = getelementptr [16 x i32], ptr addrspace(3) @s_pk16, i32 0, i32 %sb_t
  %pk_t = load i32, ptr addrspace(3) %psb_pkt, align 4
  %kx_t = and i32 %pk_t, 31
  %ky_t = lshr i32 %pk_t, 5
  %vx16_t = add i32 %kx_t, -15
  %vy16_t = add i32 %ky_t, -15
  %vx0 = shl i32 %vx16_t, 2
  %vy0 = shl i32 %vy16_t, 2
  %bx6 = mul i32 %bx_t, 6
  %by6 = mul i32 %by_t, 6
  %ax4_base = add i32 %bx6, %vx0
  %ax4_m2 = add i32 %ax4_base, -2
  %ay4_base = add i32 %by6, %vy0
  %ay4_m2 = add i32 %ay4_base, -2
  %sb30_0 = mul i32 %sb_t, 30
  %sb30 = add i32 %sb30_0, 72
  br label %a4t_loop

a4t_loop:
  %gi4 = phi i32 [ %lt_t, %ld_a4_tiles ], [ %gi4n, %a4t_nx ]
  %in30 = icmp ult i32 %gi4, 30
  br i1 %in30, label %a4t_do, label %a4t_sync
a4t_do:
  %gm3 = mul i32 %gi4, 21846
  %tr10 = lshr i32 %gm3, 16
  %tr10_3 = mul i32 %tr10, 3
  %gc3 = sub i32 %gi4, %tr10_3
  %tc4 = shl i32 %gc3, 2
  %xa0 = add i32 %ax4_m2, %tc4
  %ya0 = add i32 %ay4_m2, %tr10
  %ya_c0 = call i32 @llvm.smax.i32(i32 %ya0, i32 0)
  %ya_c = call i32 @llvm.smin.i32(i32 %ya_c0, i32 269)
  %xa_in0 = icmp sge i32 %xa0, 0
  %xa_in1 = icmp sle i32 %xa0, 476
  %xa_fast = and i1 %xa_in0, %xa_in1
  br i1 %xa_fast, label %a4_fast4, label %a4_clamp4

a4_fast4:
  %r4_off = mul i32 %ya_c, 480
  %o4_0 = add i32 %r4_off, %xa0
  %al4_0 = and i32 %o4_0, -4
  %rm4 = and i32 %o4_0, 3
  %dw4_0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va4, i32 %al4_0, i32 0, i32 0)
  %is_al4 = icmp eq i32 %rm4, 0
  br i1 %is_al4, label %a4_st, label %a4_ld_hi
a4_ld_hi:
  %al4_1 = add i32 %al4_0, 4
  %dw4_1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va4, i32 %al4_1, i32 0, i32 0)
  %dw4_m = call i32 @llvm.amdgcn.alignbyte(i32 %dw4_1, i32 %dw4_0, i32 %rm4)
  br label %a4_st

a4_clamp4:
  %xa1 = add i32 %xa0, 1
  %xa2 = add i32 %xa0, 2
  %xa3 = add i32 %xa0, 3
  %ua_0 = call i32 @ld_u8_i32(<4 x i32> %va4, i32 %xa0, i32 %ya_c, i32 480, i32 269, i32 479)
  %ua_1 = call i32 @ld_u8_i32(<4 x i32> %va4, i32 %xa1, i32 %ya_c, i32 480, i32 269, i32 479)
  %ua_2 = call i32 @ld_u8_i32(<4 x i32> %va4, i32 %xa2, i32 %ya_c, i32 480, i32 269, i32 479)
  %ua_3 = call i32 @ld_u8_i32(<4 x i32> %va4, i32 %xa3, i32 %ya_c, i32 480, i32 269, i32 479)
  %ua_1s = shl i32 %ua_1, 8
  %ua_2s = shl i32 %ua_2, 16
  %ua_3s = shl i32 %ua_3, 24
  %ua_01 = or i32 %ua_0, %ua_1s
  %ua_23 = or i32 %ua_2s, %ua_3s
  %dw4_c = or i32 %ua_01, %ua_23
  br label %a4_st

a4_st:
  %dw4 = phi i32 [ %dw4_0, %a4_fast4 ], [ %dw4_m, %a4_ld_hi ], [ %dw4_c, %a4_clamp4 ]
  %t_wi = add i32 %sb30, %gi4
  %pa4_w = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %t_wi
  store i32 %dw4, ptr addrspace(3) %pa4_w, align 4
  br label %a4t_nx
a4t_nx:
  %gi4n = add i32 %gi4, 16
  %mgi4 = icmp ult i32 %gi4n, 32
  br i1 %mgi4, label %a4t_loop, label %a4t_sync

a4t_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %tid_tz = call i32 @vbar(i32 %tid2)
  %lt_f = and i32 %tid_tz, 15
  %sb_f = lshr i32 %tid_tz, 4
  %sbx_f = and i32 %sb_f, 1
  %sby_f = lshr i32 %sb_f, 1
  %sbx6 = mul i32 %sbx_f, 6
  %sby6 = mul i32 %sby_f, 6
  br label %tz_loop

tz_loop:
  %tzi = phi i32 [ %lt_f, %a4t_sync ], [ %tzin, %tz_next ]
  %tex_acc = phi float [ 0.0, %a4t_sync ], [ %tex_accn, %tz_next ]
  %zd_acc = phi float [ 0.0, %a4t_sync ], [ %zd_accn, %tz_next ]
  %in_tz = icmp ult i32 %tzi, 36
  br i1 %in_tz, label %tz_do, label %tz_skip
tz_do:
  %tzmul = mul i32 %tzi, 10923
  %r6 = lshr i32 %tzmul, 16
  %r6_6 = mul i32 %r6, 6
  %c6 = sub i32 %tzi, %r6_6
  %br = add i32 %sby6, %r6
  %bc = add i32 %sbx6, %c6
  %br12 = mul i32 %br, 12
  %bi0 = add i32 %br12, %bc
  %vb_c = call float @ld_lds_u8f(i32 0, i32 %bi0)
  %vz_c = call float @ld_lds_u8f(i32 36, i32 %bi0)
  %dz0 = fsub float %vz_c, %vb_c
  %adz0 = call float @llvm.fabs.f32(float %dz0)
  %zd_1 = fadd float %zd_acc, %adz0

  %has_gx = icmp ult i32 %c6, 5
  %bi_rx = select i1 %has_gx, i32 1, i32 0
  %bi_r = add i32 %bi0, %bi_rx
  %vb_r = call float @ld_lds_u8f(i32 0, i32 %bi_r)
  %dgx = fsub float %vb_r, %vb_c
  %agx = call float @llvm.fabs.f32(float %dgx)
  %agxs = select i1 %has_gx, float %agx, float 0.0

  %has_gy = icmp ult i32 %r6, 5
  %bi_dy = select i1 %has_gy, i32 12, i32 0
  %bi_d = add i32 %bi0, %bi_dy
  %vb_d = call float @ld_lds_u8f(i32 0, i32 %bi_d)
  %dgy = fsub float %vb_d, %vb_c
  %agy = call float @llvm.fabs.f32(float %dgy)
  %agys = select i1 %has_gy, float %agy, float 0.0
  %agxy = fadd float %agxs, %agys
  %tex_1 = fadd float %tex_acc, %agxy
  br label %tz_next
tz_skip:
  br label %tz_next
tz_next:
  %tex_accn = phi float [ %tex_1, %tz_do ], [ %tex_acc, %tz_skip ]
  %zd_accn = phi float [ %zd_1, %tz_do ], [ %zd_acc, %tz_skip ]
  %tzin = add i32 %tzi, 16
  %mtz = icmp ult i32 %tzin, 48
  br i1 %mtz, label %tz_loop, label %f4_eval

f4_eval:
  %prv16 = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %tid_tz
  %fzi_0 = add i32 %tid_tz, 256
  %pfz = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %fzi_0
  store float %tex_accn, ptr addrspace(3) %prv16, align 4
  %zd_b0 = bitcast float %zd_accn to i32
  store i32 %zd_b0, ptr addrspace(3) %pfz, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %in4_tz = icmp ult i32 %lt_f, 4
  br i1 %in4_tz, label %tz_r4, label %tz_r4_sync
tz_r4:
  %ot4 = add i32 %tid_tz, 4
  %ot8 = add i32 %tid_tz, 8
  %ot12 = add i32 %tid_tz, 12
  %pt4 = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %ot4
  %pt8 = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %ot8
  %pt12 = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %ot12
  %oz4 = add i32 %fzi_0, 4
  %oz8 = add i32 %fzi_0, 8
  %oz12 = add i32 %fzi_0, 12
  %pz4 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %oz4
  %pz8 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %oz8
  %pz12 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %oz12
  %tv0 = load float, ptr addrspace(3) %prv16, align 4
  %tv1 = load float, ptr addrspace(3) %pt4, align 4
  %tv2 = load float, ptr addrspace(3) %pt8, align 4
  %tv3 = load float, ptr addrspace(3) %pt12, align 4
  %tv01 = fadd float %tv0, %tv1
  %tv23 = fadd float %tv2, %tv3
  %tvs4 = fadd float %tv01, %tv23
  store float %tvs4, ptr addrspace(3) %prv16, align 4
  %zv0_i = load i32, ptr addrspace(3) %pfz, align 4
  %zv1_i = load i32, ptr addrspace(3) %pz4, align 4
  %zv2_i = load i32, ptr addrspace(3) %pz8, align 4
  %zv3_i = load i32, ptr addrspace(3) %pz12, align 4
  %zv0 = bitcast i32 %zv0_i to float
  %zv1 = bitcast i32 %zv1_i to float
  %zv2 = bitcast i32 %zv2_i to float
  %zv3 = bitcast i32 %zv3_i to float
  %zv01 = fadd float %zv0, %zv1
  %zv23 = fadd float %zv2, %zv3
  %zvs4 = fadd float %zv01, %zv23
  %zvs4_i = bitcast float %zvs4 to i32
  store i32 %zvs4_i, ptr addrspace(3) %pfz, align 4
  br label %tz_r4_sync
tz_r4_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %is_lt0 = icmp eq i32 %lt_f, 0
  br i1 %is_lt0, label %save_meta, label %f25_sync0
save_meta:
  %u_t1 = add i32 %tid_tz, 1
  %u_t2 = add i32 %tid_tz, 2
  %u_t3 = add i32 %tid_tz, 3
  %qt1 = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %u_t1
  %qt2 = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %u_t2
  %qt3 = getelementptr [64 x float], ptr addrspace(3) @s_rval, i32 0, i32 %u_t3
  %tx0 = load float, ptr addrspace(3) %prv16, align 4
  %tx1 = load float, ptr addrspace(3) %qt1, align 4
  %tx2 = load float, ptr addrspace(3) %qt2, align 4
  %tx3 = load float, ptr addrspace(3) %qt3, align 4
  %tx01 = fadd float %tx0, %tx1
  %tx23 = fadd float %tx2, %tx3
  %tex_raw = fadd float %tx01, %tx23
  %tex_sb = fmul float %tex_raw, 0x3F9C71C720000000
  %sb4 = lshr i32 %tid_tz, 2
  %pm0 = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %sb4
  store float %tex_sb, ptr addrspace(3) %pm0, align 4
  %uz1_i = add i32 %fzi_0, 1
  %uz2_i = add i32 %fzi_0, 2
  %uz3_i = add i32 %fzi_0, 3
  %qz1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %uz1_i
  %qz2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %uz2_i
  %qz3 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %uz3_i
  %zx0_i = load i32, ptr addrspace(3) %pfz, align 4
  %zx1_i = load i32, ptr addrspace(3) %qz1, align 4
  %zx2_i = load i32, ptr addrspace(3) %qz2, align 4
  %zx3_i = load i32, ptr addrspace(3) %qz3, align 4
  %zx0 = bitcast i32 %zx0_i to float
  %zx1 = bitcast i32 %zx1_i to float
  %zx2 = bitcast i32 %zx2_i to float
  %zx3 = bitcast i32 %zx3_i to float
  %zx01 = fadd float %zx0, %zx1
  %zx23 = fadd float %zx2, %zx3
  %zd_raw = fadd float %zx01, %zx23
  %zd_sb = fmul float %zd_raw, 0x3F9C71C720000000
  %sb4_1 = or i32 %sb4, 1
  %pm1 = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %sb4_1
  store float %zd_sb, ptr addrspace(3) %pm1, align 4
  br label %f25_sync0

f25_sync0:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %tid_25 = call i32 @vbar(i32 %tid)
  %sb_25 = lshr i32 %tid_25, 4
  %lt_25 = and i32 %tid_25, 15
  %sbx_25 = and i32 %sb_25, 1
  %sby_25 = lshr i32 %sb_25, 1
  %sby6_25 = mul i32 %sby_25, 6
  %sb30_a = mul i32 %sb_25, 30
  %sb30_25 = add i32 %sb30_a, 72
  %sb32_a = shl i32 %sb_25, 5
  %sb32 = add i32 %sb32_a, 256
  %is_sbx1 = icmp ne i32 %sbx_25, 0
  br label %f25_loop

f25_loop:
  %fi = phi i32 [ %lt_25, %f25_sync0 ], [ %fin, %f25_next ]
  %fb_s = phi float [ 1000.0, %f25_sync0 ], [ %fb_sn, %f25_next ]
  %fb_k = phi i32 [ 12, %f25_sync0 ], [ %fb_kn, %f25_next ]
  %in25 = icmp ult i32 %fi, 25
  br i1 %in25, label %f25_do, label %f25_skip
f25_do:
  %fmul5 = mul i32 %fi, 13108
  %fyi = lshr i32 %fmul5, 16
  %fyi5 = mul i32 %fyi, 5
  %fxi = sub i32 %fi, %fyi5
  %wi_a = lshr i32 %fxi, 2
  %wi_b = add i32 %wi_a, 1
  %wi_c0 = add i32 %wi_a, 2
  %wi_c = call i32 @llvm.umin.i32(i32 %wi_c0, i32 2)
  br label %f6_row

f6_row:
  %ry = phi i32 [ 0, %f25_do ], [ %ryn, %f6_row ]
  %fs_acc = phi i32 [ 0, %f25_do ], [ %fs_accn, %f6_row ]
  %ar = add i32 %fyi, %ry
  %ar3 = mul i32 %ar, 3
  %ar_base = add i32 %sb30_25, %ar3
  %ai_0 = add i32 %ar_base, %wi_a
  %ai_1 = add i32 %ar_base, %wi_b
  %ai_2 = add i32 %ar_base, %wi_c
  %pa0 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %ai_0
  %pa1 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %ai_1
  %pa2 = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %ai_2
  %aw0 = load i32, ptr addrspace(3) %pa0, align 4
  %aw1 = load i32, ptr addrspace(3) %pa1, align 4
  %aw2 = load i32, ptr addrspace(3) %pa2, align 4
  %a_lo4 = call i32 @llvm.amdgcn.alignbyte(i32 %aw1, i32 %aw0, i32 %fxi)
  %a_hi4 = call i32 @llvm.amdgcn.alignbyte(i32 %aw2, i32 %aw1, i32 %fxi)
  %a_hi2 = and i32 %a_hi4, 65535

  %br_f = add i32 %sby6_25, %ry
  %br_f3 = mul i32 %br_f, 3
  %bi_1 = add i32 %br_f3, 1
  %bi_2 = add i32 %br_f3, 2
  %pb0f = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %br_f3
  %pb1f = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %bi_1
  %pb2f = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %bi_2
  %bw0 = load i32, ptr addrspace(3) %pb0f, align 4
  %bw1 = load i32, ptr addrspace(3) %pb1f, align 4
  %bw2 = load i32, ptr addrspace(3) %pb2f, align 4
  %b1_lo4 = call i32 @llvm.amdgcn.alignbyte(i32 %bw2, i32 %bw1, i32 2)
  %b0_hi2 = and i32 %bw1, 65535
  %b1_hi2 = lshr i32 %bw2, 16
  %b_lo4 = select i1 %is_sbx1, i32 %b1_lo4, i32 %bw0
  %b_hi2 = select i1 %is_sbx1, i32 %b1_hi2, i32 %b0_hi2

  %sad_lo = call i32 @llvm.amdgcn.sad.u8(i32 %a_lo4, i32 %b_lo4, i32 %fs_acc)
  %fs_accn = call i32 @llvm.amdgcn.sad.u8(i32 %a_hi2, i32 %b_hi2, i32 %sad_lo)
  %ryn = add i32 %ry, 1
  %mry = icmp ult i32 %ryn, 6
  br i1 %mry, label %f6_row, label %f6_done, !llvm.loop !1

f6_done:
  %fs_f = uitofp i32 %fs_accn to float
  %fs_nrm = fmul float %fs_f, 0x3F1C8E5580000000
  %fs_idx = add i32 %sb32, %fi
  %pfsad = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %fs_idx
  %fs_bits = bitcast float %fs_nrm to i32
  store i32 %fs_bits, ptr addrspace(3) %pfsad, align 4
  %wf = fcmp olt float %fs_nrm, %fb_s
  %fb_s1 = select i1 %wf, float %fs_nrm, float %fb_s
  %fb_k1 = select i1 %wf, i32 %fi, i32 %fb_k
  br label %f25_next
f25_skip:
  br label %f25_next
f25_next:
  %fb_sn = phi float [ %fb_s1, %f6_done ], [ %fb_s, %f25_skip ]
  %fb_kn = phi i32 [ %fb_k1, %f6_done ], [ %fb_k, %f25_skip ]
  %fin = add i32 %fi, 16
  %mf25 = icmp ult i32 %fin, 32
  br i1 %mf25, label %f25_loop, label %f25_red

f25_red:
  %tid_r25 = call i32 @vbar(i32 %tid_25)
  call void @reduce16_min_idx(i32 %tid_r25, float %fb_sn, i32 %fb_kn)

  %tid_em = call i32 @vbar(i32 %tid_r25)
  %in4 = icmp ult i32 %tid_em, 4
  br i1 %in4, label %emit_sb, label %exit

emit_sb:
  %ex_sbx = and i32 %tid_em, 1
  %ex_sby = lshr i32 %tid_em, 1
  %ex_bx = add i32 %gx2, %ex_sbx
  %ex_by = add i32 %gy2, %ex_sby
  %by_ok = icmp ult i32 %ex_by, 45
  br i1 %by_ok, label %emit_do, label %exit

emit_do:
  %esb_kv0 = shl i32 %tid_em, 5
  %esb_kv1 = or i32 %esb_kv0, 1
  %esb32_0 = shl i32 %tid_em, 5
  %esb32 = add i32 %esb32_0, 256
  %esb4 = shl i32 %tid_em, 2
  %p_fbs = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %esb_kv0
  %p_fbk = getelementptr [128 x i32], ptr addrspace(3) @s_rkv, i32 0, i32 %esb_kv1
  %fbsn_i = load i32, ptr addrspace(3) %p_fbs, align 8
  %fbsn = bitcast i32 %fbsn_i to float
  %fbk = load i32, ptr addrspace(3) %p_fbk, align 4

  %pm_tex = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %esb4
  %esb4_1 = or i32 %esb4, 1
  %esb4_2 = or i32 %esb4, 2
  %pm_zd = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %esb4_1
  %pm_pk = getelementptr [16 x float], ptr addrspace(3) @s_sbmeta, i32 0, i32 %esb4_2
  %tex = load float, ptr addrspace(3) %pm_tex, align 4
  %zdiff = load float, ptr addrspace(3) %pm_zd, align 4
  %peak = load float, ptr addrspace(3) %pm_pk, align 4

  %psb_mv2 = getelementptr [16 x i32], ptr addrspace(3) @s_pk16, i32 0, i32 %tid_em
  %pk_em = load i32, ptr addrspace(3) %psb_mv2, align 4
  %ekx_em = and i32 %pk_em, 31
  %eky_em = lshr i32 %pk_em, 5
  %evx16 = add i32 %ekx_em, -15
  %evy16 = add i32 %eky_em, -15
  %evx0 = shl i32 %evx16, 2
  %evy0 = shl i32 %evy16, 2

  %efmul = mul i32 %fbk, 13108
  %efyi = lshr i32 %efmul, 16
  %efyi5 = mul i32 %efyi, 5
  %efxi = sub i32 %fbk, %efyi5
  %inx1 = icmp ugt i32 %efxi, 0
  %inx2 = icmp ult i32 %efxi, 4
  %inx_p = and i1 %inx1, %inx2
  %iny1 = icmp ugt i32 %efyi, 0
  %iny2 = icmp ult i32 %efyi, 4
  %iny_p = and i1 %iny1, %iny2
  %xl_d = select i1 %inx_p, i32 -1, i32 0
  %xr_d = select i1 %inx_p, i32 1, i32 0
  %yl_d = select i1 %iny_p, i32 -5, i32 0
  %yr_d = select i1 %iny_p, i32 5, i32 0
  %k_c = add i32 %esb32, %fbk
  %k_xl = add i32 %k_c, %xl_d
  %k_xr = add i32 %k_c, %xr_d
  %k_yl = add i32 %k_c, %yl_d
  %k_yr = add i32 %k_c, %yr_d
  %pxl = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %k_xl
  %pxr = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %k_xr
  %pyl = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %k_yl
  %pyr = getelementptr [640 x i32], ptr addrspace(3) @s_lds, i32 0, i32 %k_yr
  %sxl_i = load i32, ptr addrspace(3) %pxl, align 4
  %sxr_i = load i32, ptr addrspace(3) %pxr, align 4
  %syl_i = load i32, ptr addrspace(3) %pyl, align 4
  %syr_i = load i32, ptr addrspace(3) %pyr, align 4
  %sxl = bitcast i32 %sxl_i to float
  %sxr = bitcast i32 %sxr_i to float
  %syl = bitcast i32 %syl_i to float
  %syr = bitcast i32 %syr_i to float
  %subx0 = call float @para1d(float %sxl, float %fbsn, float %sxr)
  %suby0 = call float @para1d(float %syl, float %fbsn, float %syr)
  %subx = select i1 %inx_p, float %subx0, float 0.0
  %suby = select i1 %iny_p, float %suby0, float 0.0

  %dfx = add i32 %efxi, -2
  %dfy = add i32 %efyi, -2
  %vxf_i = add i32 %evx0, %dfx
  %vyf_i = add i32 %evy0, %dfy
  %vxf_f = sitofp i32 %vxf_i to float
  %vyf_f = sitofp i32 %vyf_i to float
  %ux4 = fadd float %vxf_f, %subx
  %uy4 = fadd float %vyf_f, %suby
  %u_px = fmul float %ux4, 4.0
  %v_px = fmul float %uy4, 4.0

  %ebx6 = mul i32 %ex_bx, 6
  %eby6 = mul i32 %ex_by, 6
  %ax_min = add i32 %ebx6, %vxf_i
  %ax_max = add i32 %ax_min, 5
  %ay_min = add i32 %eby6, %vyf_i
  %ay_max = add i32 %ay_min, 5
  %b_ok0 = icmp sge i32 %ax_min, 1
  %b_ok1 = icmp sle i32 %ax_max, 478
  %b_ok2 = icmp sge i32 %ay_min, 1
  %b_ok3 = icmp sle i32 %ay_max, 268
  %b_ok01 = and i1 %b_ok0, %b_ok1
  %b_ok23 = and i1 %b_ok2, %b_ok3
  %b_ok = and i1 %b_ok01, %b_ok23

  %pz = getelementptr i8, ptr addrspace(4) %tbl, i64 64
  %tz = load <8 x i32>, ptr addrspace(4) %pz, align 32, !invariant.load !0
  %pc = getelementptr i8, ptr addrspace(4) %tbl, i64 112
  %cn = load <4 x i32>, ptr addrspace(4) %pc, align 16, !invariant.load !0
  %psmp = getelementptr i8, ptr addrspace(4) %tbl, i64 192
  %vsmp = load <4 x i32>, ptr addrspace(4) %psmp, align 16, !invariant.load !0
  %zr = extractelement <4 x i32> %cn, i32 0
  %zrb = and i32 %zr, 1
  %rev = icmp ne i32 %zrb, 0
  %px24 = mul i32 %ex_bx, 24
  %py24 = mul i32 %ex_by, 24
  %zpx0 = add i32 %px24, 6
  %zpx1 = add i32 %px24, 18
  %zpy0 = add i32 %py24, 6
  %zpy1 = add i32 %py24, 18
  %z00 = call float @zld(<8 x i32> %tz, i32 %zpx0, i32 %zpy0)
  %z10 = call float @zld(<8 x i32> %tz, i32 %zpx1, i32 %zpy0)
  %z01 = call float @zld(<8 x i32> %tz, i32 %zpx0, i32 %zpy1)
  %z11 = call float @zld(<8 x i32> %tz, i32 %zpx1, i32 %zpy1)
  %zmx0 = call float @llvm.maxnum.f32(float %z00, float %z10)
  %zmx1 = call float @llvm.maxnum.f32(float %z01, float %z11)
  %zmx = call float @llvm.maxnum.f32(float %zmx0, float %zmx1)
  %zmn0 = call float @llvm.minnum.f32(float %z00, float %z10)
  %zmn1 = call float @llvm.minnum.f32(float %z01, float %z11)
  %zmn = call float @llvm.minnum.f32(float %zmn0, float %zmn1)
  %zf0 = fcmp oge float %zmn, 0.0
  %zf1 = fcmp ole float %zmx, 1.0
  %zfin = and i1 %zf0, %zf1
  %omz0 = fsub float 1.0, %zmn
  %omz = call float @llvm.maxnum.f32(float %omz0, float 0.0)
  %rho = select i1 %rev, float %zmx, float %omz
  %rhoc = call float @llvm.maxnum.f32(float %rho, float 0x3EE4F8B580000000)
  %zspan = fsub float %zmx, %zmn
  %zlim = fmul float %rhoc, 0x3FC3333340000000
  %z_flat = fcmp ole float %zspan, %zlim

  %tok_v = fcmp ogt float %tex, 0x3F889374C0000000
  %pok_v = fcmp ogt float %peak, 0x3FF1EB8520000000
  %sok_v = fcmp olt float %fbsn, 0x3FC70A3D80000000

  %v01 = and i1 %b_ok, %zfin
  %v23 = and i1 %z_flat, %tok_v
  %v45 = and i1 %pok_v, %sok_v
  %v0123 = and i1 %v01, %v23
  %valid = and i1 %v0123, %v45
  %w_pos = fadd float 1.0, %zdiff
  %w_out = select i1 %valid, float %w_pos, float 0.0

  %out0 = insertelement <4 x float> undef, float %u_px, i32 0
  %out1 = insertelement <4 x float> %out0, float %v_px, i32 1
  %out2 = insertelement <4 x float> %out1, float %rho, i32 2
  %out3 = insertelement <4 x float> %out2, float %w_out, i32 3
  %bidx = mul i32 %ex_by, 80
  %bidx2 = add i32 %bidx, %ex_bx
  %boff = shl i32 %bidx2, 4
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %out3, <4 x i32> %vsmp, i32 %boff, i32 0, i32 0)
  br label %exit

exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "amdgpu-num-vgpr"="24" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
!1 = distinct !{!1, !2}
!2 = !{!"llvm.loop.unroll.disable"}
