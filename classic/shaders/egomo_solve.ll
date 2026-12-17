; user_sgprs=2
; tgid_y=1
; EGOMO pass 3 (egomo_solve): multi-group (16+1) GPU SO(3)/SE(3) 3-DoF + 6-DoF RANSAC + Huber/Tukey LM solver.
; Dispatched in 2 phases on V# ego_pose (+0xD0, 0x2800 B in cv_ego_buf at +0x168000, 0 extra DirectMemory):
;   Phase 0 (gy=0, gx=1..16 -> gid=0..15 across 16 CUs):
;     - Scans 100% of V# ego_samp[0..3599] across 192 contiguous stride-1 strips (0 skipped blocks, <=192 static samples),
;       computes outlier-resistant rscale, compacts in parallel across all 64 lanes, and gid=0 exports compact 16 B/pt
;       packets to V# ego_pose scratch (+0x1110, <=3072 B).
;     - Evaluates 5 3-DoF triad hypotheses + 4 6-DoF minimal 4-pt DLT hypotheses per group in parallel across 64 lanes
;       (Total across 16 groups: 80 3-DoF + 64 6-DoF hypotheses evaluated in parallel across 16 CUs!).
;   Phase 1 (gy=1, 1x1 group = 64 lanes):
;     - Loads <=192 compacted points, reduces the 16 group winners, runs 3 parallel LM-IRLS iterations (1 Huber + 2 Tukey,
;       with early exit on step convergence) and wave-parallel Gauss-Jordan elimination (solve_wave) for 3-DoF, refines R3
;       in 6-DoF AND (when DLT6 < min(sc_ref3 * 1.15, 0.99)) refines DLT6 in 6-DoF, picks best model, writes ego_pose_t.
; Pure 7-bit ASCII, own code (MIT), <= 24 VGPRs, 0 fdiv / 0 sqrt / 0 scratch / 0 int-div.
; table (CV_EGO_TAB): +0x70 {zrev, seq, fx, fy}, +0xC0 V# ego_samp, +0xD0 V# ego_pose
target triple = "amdgcn--"
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float>, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.s.barrier()
declare float @llvm.fabs.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare float @llvm.amdgcn.rcp.f32(float)
declare float @llvm.amdgcn.rsq.f32(float)
declare i32 @llvm.umin.i32(i32, i32)

@s_ctl  = internal addrspace(3) global [8 x i32] undef, align 16
@s_cf   = internal addrspace(3) global [8 x float] undef, align 16
@s_rx   = internal addrspace(3) global [192 x float] undef, align 16
@s_ry   = internal addrspace(3) global [192 x float] undef, align 16
@s_u    = internal addrspace(3) global [192 x float] undef, align 16
@s_v    = internal addrspace(3) global [192 x float] undef, align 16
@s_rho  = internal addrspace(3) global [192 x float] undef, align 16
@s_itl2 = internal addrspace(3) global [192 x float] undef, align 16
@s_ok   = internal addrspace(3) global [192 x i32] undef, align 16
@s_c1   = internal addrspace(3) global [64 x i32] undef, align 16
@s_c2   = internal addrspace(3) global [64 x i32] undef, align 16
@s_f    = internal addrspace(3) global [64 x float] undef, align 16
@s_R    = internal addrspace(3) global [256 x float] undef, align 16
@s_Hg   = internal addrspace(3) global [32 x float] undef, align 16
@s_mat  = internal addrspace(3) global [48 x float] undef, align 16
@s_cur  = internal addrspace(3) global [16 x float] undef, align 16
@s_cand = internal addrspace(3) global [16 x float] undef, align 16
@s_r3   = internal addrspace(3) global [12 x float] undef, align 16
@s_b6   = internal addrspace(3) global [12 x float] undef, align 16
@s_jac  = internal addrspace(3) global [1024 x float] undef, align 16

@s_vzero = internal addrspace(3) global i32 undef, align 4
define internal i32 @vbar(i32 %x) alwaysinline {
  %z = load volatile i32, ptr addrspace(3) @s_vzero, align 4
  %r = or i32 %x, %z
  ret i32 %r
}
define internal float @fbar(float %x) alwaysinline {
  %i = bitcast float %x to i32
  %b = call i32 @vbar(i32 %i)
  %r = bitcast i32 %b to float
  ret float %r
}
define internal void @st_ctl(i32 %idx, i32 %val) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 %i
  store i32 %val, ptr addrspace(3) %p, align 4
  ret void
}
define internal i32 @ld_ctl(i32 %idx) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 %i
  %v = load i32, ptr addrspace(3) %p, align 4
  ret i32 %v
}
define internal void @st_cur(i32 %idx, float %val) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 %i
  store float %val, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld_cur(i32 %idx) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 %i
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}
define internal void @st_cand(i32 %idx, float %val) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [16 x float], ptr addrspace(3) @s_cand, i32 0, i32 %i
  store float %val, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld_cand(i32 %idx) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [16 x float], ptr addrspace(3) @s_cand, i32 0, i32 %i
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}
define internal void @st_mat(i32 %idx, float %val) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [48 x float], ptr addrspace(3) @s_mat, i32 0, i32 %i
  store float %val, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld_mat(i32 %idx) alwaysinline {
  %i = call i32 @vbar(i32 %idx)
  %p = getelementptr [48 x float], ptr addrspace(3) @s_mat, i32 0, i32 %i
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}
define internal void @st_j(i32 %jb, i32 %k, float %val) alwaysinline {
  %b = call i32 @vbar(i32 %jb)
  %i = add i32 %b, %k
  %p = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %i
  store float %val, ptr addrspace(3) %p, align 4
  ret void
}
define internal float @ld_j(i32 %jb, i32 %k) alwaysinline {
  %b = call i32 @vbar(i32 %jb)
  %i = add i32 %b, %k
  %p = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %i
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}
define internal float @ld_sR(i32 %base, i32 %off) alwaysinline {
  %b = call i32 @vbar(i32 %base)
  %i = add i32 %b, %off
  %p = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %i
  %v = load float, ptr addrspace(3) %p, align 4
  ret float %v
}

define internal i32 @get_ha(i32 %idx) alwaysinline {
  %sh3 = mul i32 %idx, 3
  %sh64 = zext i32 %sh3 to i64
  %v64 = lshr i64 6420841298313609216, %sh64
  %v32 = trunc i64 %v64 to i32
  %r = and i32 %v32, 7
  ret i32 %r
}
define internal i32 @get_hb(i32 %idx) alwaysinline {
  %sh3 = mul i32 %idx, 3
  %sh64 = zext i32 %sh3 to i64
  %v64 = lshr i64 6569755928097638024, %sh64
  %v32 = trunc i64 %v64 to i32
  %r = and i32 %v32, 7
  ret i32 %r
}

define internal float @fast_sqrt(float %x) alwaysinline {
  %ok = fcmp ogt float %x, 0.0
  %inv = call float @llvm.amdgcn.rsq.f32(float %x)
  %s = fmul float %x, %inv
  %r = select i1 %ok, float %s, float 0.0
  ret float %r
}

define internal <3 x float> @v3_cross(<3 x float> %a, <3 x float> %b) alwaysinline {
  %ax = extractelement <3 x float> %a, i32 0
  %ay = extractelement <3 x float> %a, i32 1
  %az = extractelement <3 x float> %a, i32 2
  %bx = extractelement <3 x float> %b, i32 0
  %by = extractelement <3 x float> %b, i32 1
  %bz = extractelement <3 x float> %b, i32 2
  %p0 = fmul float %ay, %bz
  %q0 = fmul float %az, %by
  %cx = fsub float %p0, %q0
  %p1 = fmul float %az, %bx
  %q1 = fmul float %ax, %bz
  %cy = fsub float %p1, %q1
  %p2 = fmul float %ax, %by
  %q2 = fmul float %ay, %bx
  %cz = fsub float %p2, %q2
  %r0 = insertelement <3 x float> undef, float %cx, i32 0
  %r1 = insertelement <3 x float> %r0, float %cy, i32 1
  %r2 = insertelement <3 x float> %r1, float %cz, i32 2
  ret <3 x float> %r2
}

define internal <3 x float> @v3_norm(<3 x float> %v) alwaysinline {
  %x = extractelement <3 x float> %v, i32 0
  %y = extractelement <3 x float> %v, i32 1
  %z = extractelement <3 x float> %v, i32 2
  %x2 = fmul float %x, %x
  %y2 = fmul float %y, %y
  %z2 = fmul float %z, %z
  %s0 = fadd float %x2, %y2
  %n2 = fadd float %s0, %z2
  %ir = call float @llvm.amdgcn.rsq.f32(float %n2)
  %nx = fmul float %x, %ir
  %ny = fmul float %y, %ir
  %nz = fmul float %z, %ir
  %r0 = insertelement <3 x float> undef, float %nx, i32 0
  %r1 = insertelement <3 x float> %r0, float %ny, i32 1
  %r2 = insertelement <3 x float> %r1, float %nz, i32 2
  ret <3 x float> %r2
}

define internal void @st_v3_jac(i32 %base, <3 x float> %v) alwaysinline {
  %v0 = extractelement <3 x float> %v, i32 0
  %v1 = extractelement <3 x float> %v, i32 1
  %v2 = extractelement <3 x float> %v, i32 2
  %p0 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %base
  %i1 = add i32 %base, 1
  %p1 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %i1
  %i2 = add i32 %base, 2
  %p2 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %i2
  store float %v0, ptr addrspace(3) %p0, align 4
  store float %v1, ptr addrspace(3) %p1, align 4
  store float %v2, ptr addrspace(3) %p2, align 4
  ret void
}

define internal void @rodrigues_to_lds(float %wx, float %wy, float %wz, ptr addrspace(3) %dst) alwaysinline {
  %wx2 = fmul float %wx, %wx
  %wy2 = fmul float %wy, %wy
  %wz2 = fmul float %wz, %wz
  %s01 = fadd float %wx2, %wy2
  %th2 = fadd float %s01, %wz2
  %ts1 = fmul float %th2, 0x3F81111120000000
  %ts2 = fsub float 0x3FC5555560000000, %ts1
  %ts3 = fmul float %th2, %ts2
  %sinc = fsub float 1.0, %ts3
  %tc1 = fmul float %th2, 0x3F56C16C20000000
  %tc2 = fsub float 0x3FA5555560000000, %tc1
  %tc3 = fmul float %th2, %tc2
  %cosc = fsub float 0.5, %tc3

  %yz2 = fadd float %wy2, %wz2
  %cyz2 = fmul float %cosc, %yz2
  %r0 = fsub float 1.0, %cyz2
  store float %r0, ptr addrspace(3) %dst, align 4

  %xz2 = fadd float %wx2, %wz2
  %cxz2 = fmul float %cosc, %xz2
  %r4 = fsub float 1.0, %cxz2
  %p4 = getelementptr float, ptr addrspace(3) %dst, i32 4
  store float %r4, ptr addrspace(3) %p4, align 4

  %cxy2 = fmul float %cosc, %s01
  %r8 = fsub float 1.0, %cxy2
  %p8 = getelementptr float, ptr addrspace(3) %dst, i32 8
  store float %r8, ptr addrspace(3) %p8, align 4

  %wxy = fmul float %wx, %wy
  %cxy = fmul float %cosc, %wxy
  %swz = fmul float %sinc, %wz
  %r1 = fsub float %cxy, %swz
  %r3 = fadd float %cxy, %swz
  %p1 = getelementptr float, ptr addrspace(3) %dst, i32 1
  %p3 = getelementptr float, ptr addrspace(3) %dst, i32 3
  store float %r1, ptr addrspace(3) %p1, align 4
  store float %r3, ptr addrspace(3) %p3, align 4

  %wxz = fmul float %wx, %wz
  %cxz = fmul float %cosc, %wxz
  %swy = fmul float %sinc, %wy
  %r2 = fadd float %cxz, %swy
  %r6 = fsub float %cxz, %swy
  %p2 = getelementptr float, ptr addrspace(3) %dst, i32 2
  %p6 = getelementptr float, ptr addrspace(3) %dst, i32 6
  store float %r2, ptr addrspace(3) %p2, align 4
  store float %r6, ptr addrspace(3) %p6, align 4

  %wyz = fmul float %wy, %wz
  %cyz = fmul float %cosc, %wyz
  %swx = fmul float %sinc, %wx
  %r5 = fsub float %cyz, %swx
  %r7 = fadd float %cyz, %swx
  %p5 = getelementptr float, ptr addrspace(3) %dst, i32 5
  %p7 = getelementptr float, ptr addrspace(3) %dst, i32 7
  store float %r5, ptr addrspace(3) %p5, align 4
  store float %r7, ptr addrspace(3) %p7, align 4
  ret void
}

; Wave-parallel Gauss-Jordan elimination on @s_mat (stride 7, dim in {3, 6}):
; Lanes 0..41 normalize & eliminate all 6x7 entries in 1 parallel step per column!
; @s_ctl layout: [0]=tmp/in3, [1]=tmp/in6a, [2]=batch/in6b, [3]=phr, [4]=it, [5]=cand_ok, [6]=acc, [7]=npts
; Use @s_c2[0..2] inside solve_wave so @s_ctl[2] (LM trial counter!) is NEVER clobbered!
define internal i1 @solve_wave(i32 %tid_in, i32 %dim) alwaysinline {
entry:
  %tid = call i32 @vbar(i32 %tid_in)
  %dim1 = add i32 %dim, 1
  br label %elim

elim:
  %col = phi i32 [ 0, %entry ], [ %coln, %elim_sync ]
  %cdone = icmp uge i32 %col, %dim
  br i1 %cdone, label %back_par, label %piv_step

piv_step:
  %t_pv = call i32 @vbar(i32 %tid_in)
  %is0 = icmp eq i32 %t_pv, 0
  br i1 %is0, label %piv_do, label %piv_sync
piv_do:
  br label %piv_search
piv_search:
  %pr = phi i32 [ %col, %piv_do ], [ %prn, %piv_search ]
  %best_r = phi i32 [ %col, %piv_do ], [ %best_rn, %piv_search ]
  %best_v = phi float [ -1.0, %piv_do ], [ %best_vn, %piv_search ]
  %pr7 = mul i32 %pr, 7
  %pr_idx = add i32 %pr7, %col
  %prv = call float @ld_mat(i32 %pr_idx)
  %aprv = call float @llvm.fabs.f32(float %prv)
  %pbetter = fcmp ogt float %aprv, %best_v
  %best_rn = select i1 %pbetter, i32 %pr, i32 %best_r
  %best_vn = select i1 %pbetter, float %aprv, float %best_v
  %prn = add i32 %pr, 1
  %pmore = icmp ult i32 %prn, %dim
  br i1 %pmore, label %piv_search, label %piv_chk
piv_chk:
  %pok = fcmp ogt float %best_vn, 0x3EB0C6F7A0000000
  %pok_i = zext i1 %pok to i32
  %pc2_0 = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 0
  %pc2_1 = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 1
  store i32 %pok_i,   ptr addrspace(3) %pc2_0, align 4
  store i32 %best_rn, ptr addrspace(3) %pc2_1, align 4
  br label %piv_sync

piv_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %pc2_0r = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 0
  %ok_v = load i32, ptr addrspace(3) %pc2_0r, align 4
  %ok_b = icmp ne i32 %ok_v, 0
  br i1 %ok_b, label %sw_par, label %fail_w

sw_par:
  ; Lanes 0..dim load all values + pivot BEFORE writing to @s_mat (safe under lockstep & fiber execution!)
  %t_sw = call i32 @vbar(i32 %tid_in)
  %pc2_1r = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 1
  %br_w = load i32, ptr addrspace(3) %pc2_1r, align 4
  %in_d1 = icmp ult i32 %t_sw, %dim1
  %c7_s = mul i32 %col, 7
  %br7_s = mul i32 %br_w, 7
  %ic_s0 = add i32 %c7_s, %t_sw
  %ib_s0 = add i32 %br7_s, %t_sw
  %ic_s = select i1 %in_d1, i32 %ic_s0, i32 0
  %ib_s = select i1 %in_d1, i32 %ib_s0, i32 0
  %vc_s = call float @ld_mat(i32 %ic_s)
  %vb_s = call float @ld_mat(i32 %ib_s)
  %ic_p = add i32 %br7_s, %col
  %piv_val = call float @ld_mat(i32 %ic_p)
  %ipiv = call float @llvm.amdgcn.rcp.f32(float %piv_val)
  %vn_s = fmul float %vb_s, %ipiv
  %same_r = icmp eq i32 %br_w, %col
  %st_b = select i1 %same_r, float %vn_s, float %vc_s
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br i1 %in_d1, label %sw_do, label %sw_sync
sw_do:
  call void @st_mat(i32 %ib_s0, float %st_b)
  call void @st_mat(i32 %ic_s0, float %vn_s)
  br label %sw_sync

sw_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; All 42 entries (row = tid / 7 in 0..dim-1, k = tid % 7 in col..dim) load before writing, then store!
  %t_el = call i32 @vbar(i32 %tid_in)
  %el_mul = mul i32 %t_el, 9363
  %erow = lshr i32 %el_mul, 16
  %erow7 = mul i32 %erow, 7
  %ek = sub i32 %t_el, %erow7
  %in_er = icmp ult i32 %erow, %dim
  %ne_col = icmp ne i32 %erow, %col
  %ge_col = icmp uge i32 %ek, %col
  %lt_d1 = icmp ult i32 %ek, %dim1
  %e_ok0 = and i1 %in_er, %ne_col
  %e_ok1 = and i1 %ge_col, %lt_d1
  %do_el = and i1 %e_ok0, %e_ok1
  %erc_i = add i32 %erow7, %col
  %erk_i = add i32 %erow7, %ek
  %c7_e = mul i32 %col, 7
  %eck_i = add i32 %c7_e, %ek
  %s_erc = select i1 %do_el, i32 %erc_i, i32 0
  %s_erk = select i1 %do_el, i32 %erk_i, i32 0
  %s_eck = select i1 %do_el, i32 %eck_i, i32 0
  %fac_e = call float @ld_mat(i32 %s_erc)
  %vrk_e = call float @ld_mat(i32 %s_erk)
  %vck_e = call float @ld_mat(i32 %s_eck)
  %prd_e = fmul float %fac_e, %vck_e
  %nvrk = fsub float %vrk_e, %prd_e
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br i1 %do_el, label %el_st, label %elim_sync
el_st:
  call void @st_mat(i32 %erk_i, float %nvrk)
  br label %elim_sync

elim_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %coln = add i32 %col, 1
  br label %elim

back_par:
  %t_bk = call i32 @vbar(i32 %tid_in)
  %in_bk = icmp ult i32 %t_bk, %dim
  br i1 %in_bk, label %bk_do, label %bk_sync
bk_do:
  %bk7 = mul i32 %t_bk, 7
  %bkrhs = add i32 %bk7, %dim
  %xval = call float @ld_mat(i32 %bkrhs)
  %bk42 = add i32 42, %t_bk
  call void @st_mat(i32 %bk42, float %xval)
  br label %bk_sync
bk_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret i1 true

fail_w:
  ret i1 false
}

define internal i1 @solve_slice(ptr addrspace(3) %mp, i32 %dim) alwaysinline {
entry:
  %dim1 = add i32 %dim, 1
  br label %elim
elim:
  %col = phi i32 [ 0, %entry ], [ %coln, %elim_next ]
  %cdone = icmp uge i32 %col, %dim
  br i1 %cdone, label %back_init, label %piv_search_init
piv_search_init:
  br label %piv_search
piv_search:
  %pr = phi i32 [ %col, %piv_search_init ], [ %prn, %piv_search ]
  %best_r = phi i32 [ %col, %piv_search_init ], [ %best_rn, %piv_search ]
  %best_v = phi float [ -1.0, %piv_search_init ], [ %best_vn, %piv_search ]
  %pr7 = mul i32 %pr, 7
  %pr_idx = add i32 %pr7, %col
  %ppr = getelementptr float, ptr addrspace(3) %mp, i32 %pr_idx
  %prv = load float, ptr addrspace(3) %ppr, align 4
  %aprv = call float @llvm.fabs.f32(float %prv)
  %pbetter = fcmp ogt float %aprv, %best_v
  %best_rn = select i1 %pbetter, i32 %pr, i32 %best_r
  %best_vn = select i1 %pbetter, float %aprv, float %best_v
  %prn = add i32 %pr, 1
  %pmore = icmp ult i32 %prn, %dim
  br i1 %pmore, label %piv_search, label %piv_chk
piv_chk:
  %pok = fcmp ogt float %best_vn, 0x3EB0C6F7A0000000
  br i1 %pok, label %swap_chk, label %fail
swap_chk:
  %c7 = mul i32 %col, 7
  %need_sw = icmp ne i32 %best_rn, %col
  br i1 %need_sw, label %swap_init, label %norm_row_init
swap_init:
  %br7 = mul i32 %best_rn, 7
  br label %swap_loop
swap_loop:
  %sc = phi i32 [ %col, %swap_init ], [ %scn, %swap_loop ]
  %i_c = add i32 %c7, %sc
  %i_b = add i32 %br7, %sc
  %p_c = getelementptr float, ptr addrspace(3) %mp, i32 %i_c
  %p_b = getelementptr float, ptr addrspace(3) %mp, i32 %i_b
  %v_c = load float, ptr addrspace(3) %p_c, align 4
  %v_b = load float, ptr addrspace(3) %p_b, align 4
  store float %v_b, ptr addrspace(3) %p_c, align 4
  store float %v_c, ptr addrspace(3) %p_b, align 4
  %scn = add i32 %sc, 1
  %smore = icmp ult i32 %scn, %dim1
  br i1 %smore, label %swap_loop, label %norm_row_init
norm_row_init:
  %pdiag = add i32 %c7, %col
  %ppd = getelementptr float, ptr addrspace(3) %mp, i32 %pdiag
  %dv = load float, ptr addrspace(3) %ppd, align 4
  %idv = call float @llvm.amdgcn.rcp.f32(float %dv)
  br label %norm_row
norm_row:
  %j = phi i32 [ %col, %norm_row_init ], [ %jn, %norm_row ]
  %pj = add i32 %c7, %j
  %ppj = getelementptr float, ptr addrspace(3) %mp, i32 %pj
  %vj = load float, ptr addrspace(3) %ppj, align 4
  %vjn = fmul float %vj, %idv
  store float %vjn, ptr addrspace(3) %ppj, align 4
  %jn = add i32 %j, 1
  %jmore = icmp ult i32 %jn, %dim1
  br i1 %jmore, label %norm_row, label %rloop_init
rloop_init:
  br label %rloop
rloop:
  %row = phi i32 [ 0, %rloop_init ], [ %rown, %rloop_next ]
  %rdone = icmp uge i32 %row, %dim
  br i1 %rdone, label %elim_next, label %rchk
rchk:
  %same = icmp eq i32 %row, %col
  br i1 %same, label %rloop_next, label %relim_init
relim_init:
  %r7 = mul i32 %row, 7
  %prc = add i32 %r7, %col
  %pprc = getelementptr float, ptr addrspace(3) %mp, i32 %prc
  %fac = load float, ptr addrspace(3) %pprc, align 4
  br label %relim
relim:
  %k = phi i32 [ %col, %relim_init ], [ %kn, %relim ]
  %prk = add i32 %r7, %k
  %pck = add i32 %c7, %k
  %pprk = getelementptr float, ptr addrspace(3) %mp, i32 %prk
  %ppck = getelementptr float, ptr addrspace(3) %mp, i32 %pck
  %vrk = load float, ptr addrspace(3) %pprk, align 4
  %vck = load float, ptr addrspace(3) %ppck, align 4
  %prd = fmul float %fac, %vck
  %vrkn = fsub float %vrk, %prd
  store float %vrkn, ptr addrspace(3) %pprk, align 4
  %kn = add i32 %k, 1
  %kmore = icmp ult i32 %kn, %dim1
  br i1 %kmore, label %relim, label %rloop_next
rloop_next:
  %rown = add i32 %row, 1
  br label %rloop
elim_next:
  %coln = add i32 %col, 1
  br label %elim
back_init:
  br label %back
back:
  %bi = phi i32 [ 0, %back_init ], [ %bin, %back ]
  %bi7 = mul i32 %bi, 7
  %prhs = add i32 %bi7, %dim
  %pprhs = getelementptr float, ptr addrspace(3) %mp, i32 %prhs
  %xr = load float, ptr addrspace(3) %pprhs, align 4
  %pxo = add i32 42, %bi
  %ppxo = getelementptr float, ptr addrspace(3) %mp, i32 %pxo
  store float %xr, ptr addrspace(3) %ppxo, align 4
  %bin = add i32 %bi, 1
  %bmore = icmp ult i32 %bin, %dim
  br i1 %bmore, label %back, label %ok_out
ok_out:
  ret i1 true
fail:
  ret i1 false
}

define internal float @robust_cost(float %r2, float %mag, i1 %huber) alwaysinline {
  br i1 %huber, label %do_hub, label %do_tuk
do_hub:
  %r = call float @fast_sqrt(float %r2)
  %kh0 = fmul float %mag, 0x3F9EB851E0000000
  %kh = fadd float 2.0, %kh0
  %inh = fcmp ole float %r, %kh
  %c_in = fmul float 0.5, %r2
  %hkh = fmul float 0.5, %kh
  %rmh = fsub float %r, %hkh
  %c_out = fmul float %kh, %rmh
  %ch = select i1 %inh, float %c_in, float %c_out
  ret float %ch
do_tuk:
  %ct0 = fmul float %mag, 0x3FAEB851E0000000
  %ct = fadd float 4.0, %ct0
  %ct2 = fmul float %ct, %ct
  %intk = fcmp olt float %r2, %ct2
  %ict2 = call float @llvm.amdgcn.rcp.f32(float %ct2)
  %u = fmul float %r2, %ict2
  %q = fsub float 1.0, %u
  %q2 = fmul float %q, %q
  %q3 = fmul float %q2, %q
  %omq3 = fsub float 1.0, %q3
  %csix = fmul float %ct2, 0x3FC5555560000000
  %ct_in = fmul float %csix, %omq3
  %ct_res = select i1 %intk, float %ct_in, float %csix
  ret float %ct_res
}

; Parallel 6-step butterfly sum of float across all 64 lanes into @s_f[0]
define internal float @reduce64_sumf(i32 %tid_in, float %val) alwaysinline {
entry:
  %tid = call i32 @vbar(i32 %tid_in)
  %pf = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %tid
  store float %val, ptr addrspace(3) %pf, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br label %rloop
rloop:
  %st = phi i32 [ 32, %entry ], [ %stn, %rsync ]
  %t_r = call i32 @vbar(i32 %tid_in)
  %act = icmp ult i32 %t_r, %st
  br i1 %act, label %rdo, label %rsync
rdo:
  %pfr = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_r
  %ot = add i32 %t_r, %st
  %pfo = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %ot
  %v0 = load float, ptr addrspace(3) %pfr, align 4
  %v1 = load float, ptr addrspace(3) %pfo, align 4
  %vs = fadd float %v0, %v1
  store float %vs, ptr addrspace(3) %pfr, align 4
  br label %rsync
rsync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %stn = lshr i32 %st, 1
  %rmore = icmp ugt i32 %stn, 0
  br i1 %rmore, label %rloop, label %rdone
rdone:
  %res = load float, ptr addrspace(3) @s_f, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret float %res
}

; Parallel 16-lane sum of float across sub-groups of 16 lanes (tid & 15 == 0 holds result)
define internal float @reduce16_sumf(i32 %tid_in, float %val) alwaysinline {
entry:
  %tid = call i32 @vbar(i32 %tid_in)
  %pf = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %tid
  store float %val, ptr addrspace(3) %pf, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br label %rloop
rloop:
  %st = phi i32 [ 8, %entry ], [ %stn, %rsync ]
  %t_r = call i32 @vbar(i32 %tid_in)
  %lt = and i32 %t_r, 15
  %act = icmp ult i32 %lt, %st
  br i1 %act, label %rdo, label %rsync
rdo:
  %pfr = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_r
  %ot = add i32 %t_r, %st
  %pfo = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %ot
  %v0 = load float, ptr addrspace(3) %pfr, align 4
  %v1 = load float, ptr addrspace(3) %pfo, align 4
  %vs = fadd float %v0, %v1
  store float %vs, ptr addrspace(3) %pfr, align 4
  br label %rsync
rsync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %stn = lshr i32 %st, 1
  %rmore = icmp ugt i32 %stn, 0
  br i1 %rmore, label %rloop, label %rdone
rdone:
  %t_d = call i32 @vbar(i32 %tid_in)
  %base = and i32 %t_d, 48
  %pfb = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %base
  %res = load float, ptr addrspace(3) %pfb, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret float %res
}

; Score 4 hypotheses stored at @s_R[0..47] (stride 12) in parallel across 4 sub-groups of 16 lanes on %npts points!
; Writes the 4 mean scores into @s_cf[0..3].
define internal void @score4_hyps_parallel(i32 %tid_in, float %fx, float %fy) alwaysinline {
entry:
  %t_e = call i32 @vbar(i32 %tid_in)
  %pf_acc = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_e
  store float 0.0, ptr addrspace(3) %pf_acc, align 4
  br label %scloop
scloop:
  %si_k = phi i32 [ 0, %entry ], [ %si_kn, %sc_next ]
  %t_v = call i32 @vbar(i32 %tid_in)
  %lt_v = and i32 %t_v, 15
  %si = add i32 %si_k, %lt_v
  %sb = lshr i32 %t_v, 4
  %rb = mul i32 %sb, 12
  %pctl7s = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %npts = load i32, ptr addrspace(3) %pctl7s, align 4
  %r22_chk = call float @ld_sR(i32 %rb, i32 8)
  %r_sane = fcmp ogt float %r22_chk, 0.75
  %in_p = icmp ult i32 %si, %npts
  %do_p = and i1 %in_p, %r_sane
  br i1 %do_p, label %sc_pt, label %sc_next
sc_pt:
  %fx_s = call float @fbar(float %fx)
  %fy_s = call float @fbar(float %fy)
  %sx_s = fmul float %fx_s, 960.0
  %sy_s = fmul float %fy_s, 540.0
  %psrx = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %si
  %psry = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %si
  %psrh = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %si
  %rx = load float, ptr addrspace(3) %psrx, align 4
  %ry = load float, ptr addrspace(3) %psry, align 4
  %srho = load float, ptr addrspace(3) %psrh, align 4
  %r20 = call float @ld_sR(i32 %rb, i32 6)
  %r21 = call float @ld_sR(i32 %rb, i32 7)
  %r22 = call float @ld_sR(i32 %rb, i32 8)
  %ht2 = call float @ld_sR(i32 %rb, i32 11)
  %pz0 = fmul float %r20, %rx
  %pz1 = fmul float %r21, %ry
  %pzt = fmul float %srho, %ht2
  %pzs = fadd float %pz0, %pz1
  %pzs2 = fadd float %r22, %pzt
  %pz = fadd float %pzs, %pzs2
  %pzok = fcmp ogt float %pz, 0x3F50624DE0000000
  %ipz = call float @llvm.amdgcn.rcp.f32(float %pz)

  %r00 = call float @ld_sR(i32 %rb, i32 0)
  %r01 = call float @ld_sR(i32 %rb, i32 1)
  %r02 = call float @ld_sR(i32 %rb, i32 2)
  %ht0 = call float @ld_sR(i32 %rb, i32 9)
  %px0_h = fmul float %r00, %rx
  %px1_h = fmul float %r01, %ry
  %pxt_h = fmul float %srho, %ht0
  %pxs_h = fadd float %px0_h, %px1_h
  %pxs2_h = fadd float %r02, %pxt_h
  %px_h = fadd float %pxs_h, %pxs2_h
  %qxh = fmul float %px_h, %ipz
  %dxr = fsub float %qxh, %rx
  %uh = fmul float %dxr, %sx_s

  %r10 = call float @ld_sR(i32 %rb, i32 3)
  %r11 = call float @ld_sR(i32 %rb, i32 4)
  %r12 = call float @ld_sR(i32 %rb, i32 5)
  %ht1 = call float @ld_sR(i32 %rb, i32 10)
  %py0_h = fmul float %r10, %rx
  %py1_h = fmul float %r11, %ry
  %pyt_h = fmul float %srho, %ht1
  %pys_h = fadd float %py0_h, %py1_h
  %pys2_h = fadd float %r12, %pyt_h
  %py_h = fadd float %pys_h, %pys2_h
  %qyh = fmul float %py_h, %ipz
  %dyr = fsub float %ry, %qyh
  %vh = fmul float %dyr, %sy_s

  %psu = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %si
  %psv = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %si
  %psitl = getelementptr [192 x float], ptr addrspace(3) @s_itl2, i32 0, i32 %si
  %u = load float, ptr addrspace(3) %psu, align 4
  %v = load float, ptr addrspace(3) %psv, align 4
  %itl2 = load float, ptr addrspace(3) %psitl, align 4
  %eu = fsub float %u, %uh
  %ev = fsub float %v, %vh
  %eu2 = fmul float %eu, %eu
  %ev2 = fmul float %ev, %ev
  %e2 = fadd float %eu2, %ev2
  %q0 = fmul float %e2, %itl2
  %q1 = call float @llvm.minnum.f32(float %q0, float 1.0)
  %q = select i1 %pzok, float %q1, float 1.0
  %pf_cur = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_v
  %sc_old = load float, ptr addrspace(3) %pf_cur, align 4
  %sc_new = fadd float %sc_old, %q
  store float %sc_new, ptr addrspace(3) %pf_cur, align 4
  br label %sc_next
sc_next:
  %si_kn = add i32 %si_k, 16
  %smore = icmp ult i32 %si_kn, 192
  br i1 %smore, label %scloop, label %sc_red
sc_red:
  %t_rd = call i32 @vbar(i32 %tid_in)
  %pf_rd = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_rd
  %sc_tot = load float, ptr addrspace(3) %pf_rd, align 4
  %sum16 = call float @reduce16_sumf(i32 %tid_in, float %sc_tot)
  %t_st = call i32 @vbar(i32 %tid_in)
  %lt_st = and i32 %t_st, 15
  %is_lt0 = icmp eq i32 %lt_st, 0
  br i1 %is_lt0, label %sc_st, label %sc_sync
sc_st:
  %sb_st = lshr i32 %t_st, 4
  %rb_st = mul i32 %sb_st, 12
  %r22_s = call float @ld_sR(i32 %rb_st, i32 8)
  %rs_ok = fcmp ogt float %r22_s, 0.75
  %pctl7_st = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %np_st = load i32, ptr addrspace(3) %pctl7_st, align 4
  %npf = uitofp i32 %np_st to float
  %inpf = call float @llvm.amdgcn.rcp.f32(float %npf)
  %mean = fmul float %sum16, %inpf
  %msel = select i1 %rs_ok, float %mean, float 1000.0
  %pcf = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 %sb_st
  store float %msel, ptr addrspace(3) %pcf, align 4
  br label %sc_sync
sc_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

; Helper: precompute per-point itl2 = 1 / (2.5 + 0.08 * sqrt(u^2 + v^2))^2 across compacted points [0..npts-1]
define internal void @precompute_itl2(i32 %tid, i32 %npts) alwaysinline {
entry:
  br label %ploop
ploop:
  %pi = phi i32 [ %tid, %entry ], [ %pin, %pnext ]
  %in_p = icmp ult i32 %pi, %npts
  br i1 %in_p, label %pdo, label %pnext
pdo:
  %pu = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %pi
  %pv = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %pi
  %pit = getelementptr [192 x float], ptr addrspace(3) @s_itl2, i32 0, i32 %pi
  %u = load float, ptr addrspace(3) %pu, align 4
  %v = load float, ptr addrspace(3) %pv, align 4
  %u2 = fmul float %u, %u
  %v2 = fmul float %v, %v
  %uv2 = fadd float %u2, %v2
  %mag = call float @fast_sqrt(float %uv2)
  %tl0 = fmul float %mag, 0x3FB47AE140000000
  %tl = fadd float %tl0, 2.5
  %tl2 = fmul float %tl, %tl
  %itl2 = call float @llvm.amdgcn.rcp.f32(float %tl2)
  store float %itl2, ptr addrspace(3) %pit, align 4
  br label %pnext
pnext:
  %pin = add i32 %pi, 64
  %pmore = icmp ult i32 %pin, 192
  br i1 %pmore, label %ploop, label %pdone
pdone:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

; Generate 1 exact 2-ray SO(3) triad hypothesis for hyp_id in [0..63] (0 -> Identity) into @s_R[dst_slot * 12 .. +11]
define internal void @gen_hyp3_one(i32 %hyp_id, i32 %dst_slot, i32 %npts0, float %fx, float %fy) alwaysinline {
entry:
  %rb_t = mul i32 %dst_slot, 12
  %is0 = icmp eq i32 %hyp_id, 0
  br i1 %is0, label %hyp_id_set, label %hyp_pair

hyp_pair:
  %hm0 = mul i32 %hyp_id, -1640531527
  %r0_0 = xor i32 %hm0, %npts0
  %r0_1s = shl i32 %r0_0, 13
  %r0_1 = xor i32 %r0_0, %r0_1s
  %r0_2s = lshr i32 %r0_1, 17
  %r0_2 = xor i32 %r0_1, %r0_2s
  %r0_3s = shl i32 %r0_2, 5
  %rng_a = xor i32 %r0_2, %r0_3s
  %ra64 = zext i32 %rng_a to i64
  %np3_64 = zext i32 %npts0 to i64
  %pa64 = mul i64 %ra64, %np3_64
  %ia64 = lshr i64 %pa64, 32
  %i0c = trunc i64 %ia64 to i32

  %r1_1s = shl i32 %rng_a, 13
  %r1_1 = xor i32 %rng_a, %r1_1s
  %r1_2s = lshr i32 %r1_1, 17
  %r1_2 = xor i32 %r1_1, %r1_2s
  %r1_3s = shl i32 %r1_2, 5
  %rng_b = xor i32 %r1_2, %r1_3s
  %rb64 = zext i32 %rng_b to i64
  %npm1 = add i32 %npts0, -1
  %npm1_64 = zext i32 %npm1 to i64
  %pb64 = mul i64 %rb64, %npm1_64
  %ib64 = lshr i64 %pb64, 32
  %i1_raw = trunc i64 %ib64 to i32
  %ge_i0 = icmp uge i32 %i1_raw, %i0c
  %i1_inc = add i32 %i1_raw, 1
  %i1c = select i1 %ge_i0, i32 %i1_inc, i32 %i1_raw
  br label %w1done
w1done:
  %jb18 = mul i32 %dst_slot, 18
  %p_rx0 = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %i0c
  %p_ry0 = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %i0c
  %p_rx1 = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %i1c
  %p_ry1 = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %i1c
  %rx0 = load float, ptr addrspace(3) %p_rx0, align 4
  %ry0 = load float, ptr addrspace(3) %p_ry0, align 4
  %rx1 = load float, ptr addrspace(3) %p_rx1, align 4
  %ry1 = load float, ptr addrspace(3) %p_ry1, align 4
  %db0_a = insertelement <3 x float> undef, float %rx0, i32 0
  %db0_b = insertelement <3 x float> %db0_a, float %ry0, i32 1
  %db0_c = insertelement <3 x float> %db0_b, float 1.0, i32 2
  %b0 = call <3 x float> @v3_norm(<3 x float> %db0_c)
  %db1_a = insertelement <3 x float> undef, float %rx1, i32 0
  %db1_b = insertelement <3 x float> %db1_a, float %ry1, i32 1
  %db1_c = insertelement <3 x float> %db1_b, float 1.0, i32 2
  %cb = call <3 x float> @v3_cross(<3 x float> %b0, <3 x float> %db1_c)
  %cbx = extractelement <3 x float> %cb, i32 0
  %cby = extractelement <3 x float> %cb, i32 1
  %cbz = extractelement <3 x float> %cb, i32 2
  %cb2a = fmul float %cbx, %cbx
  %cb2b = fmul float %cby, %cby
  %cb2c = fmul float %cbz, %cbz
  %cb2s = fadd float %cb2a, %cb2b
  %cb2 = fadd float %cb2s, %cb2c
  %ok_cb = fcmp ogt float %cb2, 0x3F1A36E2E0000000
  br i1 %ok_cb, label %tri_a, label %hyp_id_set

tri_a:
  %b2 = call <3 x float> @v3_norm(<3 x float> %cb)
  %b1 = call <3 x float> @v3_cross(<3 x float> %b2, <3 x float> %b0)
  call void @st_v3_jac(i32 %jb18, <3 x float> %b0)
  %jb18_3 = add i32 %jb18, 3
  call void @st_v3_jac(i32 %jb18_3, <3 x float> %b1)
  %jb18_6 = add i32 %jb18, 6
  call void @st_v3_jac(i32 %jb18_6, <3 x float> %b2)

  %sx_t = fmul float %fx, 960.0
  %sy_t = fmul float %fy, 540.0
  %isx = call float @llvm.amdgcn.rcp.f32(float %sx_t)
  %isy = call float @llvm.amdgcn.rcp.f32(float %sy_t)
  %p_u0 = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %i0c
  %p_v0 = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %i0c
  %u0 = load float, ptr addrspace(3) %p_u0, align 4
  %v0 = load float, ptr addrspace(3) %p_v0, align 4
  %dux0 = fmul float %u0, %isx
  %dvy0 = fmul float %v0, %isy
  %qx0 = fadd float %rx0, %dux0
  %qy0 = fsub float %ry0, %dvy0
  %da0_a = insertelement <3 x float> undef, float %qx0, i32 0
  %da0_b = insertelement <3 x float> %da0_a, float %qy0, i32 1
  %da0_c = insertelement <3 x float> %da0_b, float 1.0, i32 2
  %a0 = call <3 x float> @v3_norm(<3 x float> %da0_c)

  %p_u1 = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %i1c
  %p_v1 = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %i1c
  %u1 = load float, ptr addrspace(3) %p_u1, align 4
  %v1 = load float, ptr addrspace(3) %p_v1, align 4
  %dux1 = fmul float %u1, %isx
  %dvy1 = fmul float %v1, %isy
  %qx1 = fadd float %rx1, %dux1
  %qy1 = fsub float %ry1, %dvy1
  %da1_a = insertelement <3 x float> undef, float %qx1, i32 0
  %da1_b = insertelement <3 x float> %da1_a, float %qy1, i32 1
  %da1_c = insertelement <3 x float> %da1_b, float 1.0, i32 2
  %ca = call <3 x float> @v3_cross(<3 x float> %a0, <3 x float> %da1_c)
  %cax = extractelement <3 x float> %ca, i32 0
  %cay = extractelement <3 x float> %ca, i32 1
  %caz = extractelement <3 x float> %ca, i32 2
  %ca2a = fmul float %cax, %cax
  %ca2b = fmul float %cay, %cay
  %ca2c = fmul float %caz, %caz
  %ca2s = fadd float %ca2a, %ca2b
  %ca2 = fadd float %ca2s, %ca2c
  %ok_ca = fcmp ogt float %ca2, 0x3F1A36E2E0000000
  br i1 %ok_ca, label %tri_store, label %hyp_id_set

tri_store:
  %a2 = call <3 x float> @v3_norm(<3 x float> %ca)
  %a1 = call <3 x float> @v3_cross(<3 x float> %a2, <3 x float> %a0)
  %jb18_9 = add i32 %jb18, 9
  call void @st_v3_jac(i32 %jb18_9, <3 x float> %a0)
  %jb18_12 = add i32 %jb18, 12
  call void @st_v3_jac(i32 %jb18_12, <3 x float> %a1)
  %jb18_15 = add i32 %jb18, 15
  call void @st_v3_jac(i32 %jb18_15, <3 x float> %a2)
  br label %tmat_loop
tmat_loop:
  %mi = phi i32 [ 0, %tri_store ], [ %min_t, %tmat_loop ]
  %mr = phi i32 [ 0, %tri_store ], [ %mrn, %tmat_loop ]
  %mc = phi i32 [ 0, %tri_store ], [ %mcn, %tmat_loop ]
  %ia0 = add i32 %jb18_9, %mr
  %ib0 = add i32 %jb18, %mc
  %ia1 = add i32 %jb18_12, %mr
  %ib1 = add i32 %jb18_3, %mc
  %ia2 = add i32 %jb18_15, %mr
  %ib2 = add i32 %jb18_6, %mc
  %pa0r = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ia0
  %pb0c = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ib0
  %pa1r = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ia1
  %pb1c = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ib1
  %pa2r = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ia2
  %pb2c = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ib2
  %a0r = load float, ptr addrspace(3) %pa0r, align 4
  %b0c = load float, ptr addrspace(3) %pb0c, align 4
  %a1r = load float, ptr addrspace(3) %pa1r, align 4
  %b1c = load float, ptr addrspace(3) %pb1c, align 4
  %a2r = load float, ptr addrspace(3) %pa2r, align 4
  %b2c = load float, ptr addrspace(3) %pb2c, align 4
  %t00 = fmul float %a0r, %b0c
  %t11 = fmul float %a1r, %b1c
  %t22 = fmul float %a2r, %b2c
  %ts0 = fadd float %t00, %t11
  %trv = fadd float %ts0, %t22
  %rbi = add i32 %rb_t, %mi
  %prbi = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rbi
  store float %trv, ptr addrspace(3) %prbi, align 4
  %mc1 = add i32 %mc, 1
  %mcw = icmp uge i32 %mc1, 3
  %mcn = select i1 %mcw, i32 0, i32 %mc1
  %mr1 = add i32 %mr, 1
  %mrn = select i1 %mcw, i32 %mr1, i32 %mr
  %min_t = add i32 %mi, 1
  %tmore = icmp ult i32 %min_t, 9
  br i1 %tmore, label %tmat_loop, label %zero_t_hyp
zero_t_hyp:
  %rb_t9 = add i32 %rb_t, 9
  %rb_t10 = add i32 %rb_t, 10
  %rb_t11 = add i32 %rb_t, 11
  %prt9 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb_t9
  %prt10 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb_t10
  %prt11 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb_t11
  store float 0.0, ptr addrspace(3) %prt9, align 4
  store float 0.0, ptr addrspace(3) %prt10, align 4
  store float 0.0, ptr addrspace(3) %prt11, align 4
  ret void

hyp_id_set:
  br label %id_loop
id_loop:
  %ii = phi i32 [ 0, %hyp_id_set ], [ %iin, %id_loop ]
  %isd = icmp eq i32 %ii, 0
  %isd4 = icmp eq i32 %ii, 4
  %isd8 = icmp eq i32 %ii, 8
  %is04 = or i1 %isd, %isd4
  %isdg = or i1 %is04, %isd8
  %idv_f = select i1 %isdg, float 1.0, float 0.0
  %rbii = add i32 %rb_t, %ii
  %prbii = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rbii
  store float %idv_f, ptr addrspace(3) %prbii, align 4
  %iin = add i32 %ii, 1
  %imore = icmp ult i32 %iin, 12
  br i1 %imore, label %id_loop, label %id_done
id_done:
  ret void
}

; Generate 4 minimal 4-point 6-DoF DLT hypotheses (h6_base + 0..3) in parallel across 4 sub-groups of 16 lanes!
; Sub-group sb = tid >> 4 (0..3), local lane lt = tid & 15 (0..15) builds @s_jac[sb*240 .. +47] in parallel,
; then lanes 0, 16, 32, 48 solve the 4 independent 6x6 systems simultaneously!
define internal void @gen_hyp6_four_par(i32 %tid_in, i32 %h6_base, i32 %npts_d6, float %isx_d6, float %isy_d6) alwaysinline {
entry:
  %tid = call i32 @vbar(i32 %tid_in)
  %sb = lshr i32 %tid, 4
  %lt = and i32 %tid, 15
  %h6 = add i32 %h6_base, %sb
  %m48 = mul i32 %sb, 240
  %pm48 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %m48

  ; 16 lanes zero pm48[0..47] in 3 parallel stores (lt, lt+16, lt+32)
  %lt16 = add i32 %lt, 16
  %lt32 = add i32 %lt, 32
  %pz0 = getelementptr float, ptr addrspace(3) %pm48, i32 %lt
  %pz1 = getelementptr float, ptr addrspace(3) %pm48, i32 %lt16
  %pz2 = getelementptr float, ptr addrspace(3) %pm48, i32 %lt32
  store float 0.0, ptr addrspace(3) %pz0, align 4
  store float 0.0, ptr addrspace(3) %pz1, align 4
  store float 0.0, ptr addrspace(3) %pz2, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Lanes lt=0..3 load the 4 sampled points for sub-group sb into pm48[64 + lt*16 .. +13]
  %in4 = icmp ult i32 %lt, 4
  br i1 %in4, label %ld4_pts, label %ld4_sync
ld4_pts:
  %hmul = mul i32 %h6, -2048144789
  %rng0 = xor i32 %hmul, %npts_d6
  %rng_init = xor i32 %rng0, -1640531527
  br label %rng_step
rng_step:
  %ri = phi i32 [ 0, %ld4_pts ], [ %rin, %rng_step ]
  %rng = phi i32 [ %rng_init, %ld4_pts ], [ %rng3, %rng_step ]
  %rs1 = shl i32 %rng, 13
  %rx1_r = xor i32 %rng, %rs1
  %rs2 = lshr i32 %rx1_r, 17
  %rx2_r = xor i32 %rx1_r, %rs2
  %rs3 = shl i32 %rx2_r, 5
  %rng3 = xor i32 %rx2_r, %rs3
  %rin = add i32 %ri, 1
  %rmore = icmp ule i32 %rin, %lt
  br i1 %rmore, label %rng_step, label %rng_done
rng_done:
  %rng64 = zext i32 %rng3 to i64
  %np64 = zext i32 %npts_d6 to i64
  %prd64 = mul i64 %rng64, %np64
  %idx64 = lshr i64 %prd64, 32
  %pidx = trunc i64 %idx64 to i32
  %p_drx = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %pidx
  %p_dry = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %pidx
  %p_du  = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %pidx
  %p_dv  = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %pidx
  %p_drh = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %pidx
  %drx = load float, ptr addrspace(3) %p_drx, align 4
  %dry = load float, ptr addrspace(3) %p_dry, align 4
  %du_v = load float, ptr addrspace(3) %p_du, align 4
  %dv_v = load float, ptr addrspace(3) %p_dv, align 4
  %drh = load float, ptr addrspace(3) %p_drh, align 4
  %dux_d = fmul float %du_v, %isx_d6
  %dvy_d = fmul float %dv_v, %isy_d6
  %dqx = fadd float %drx, %dux_d
  %dqy = fsub float %dry, %dvy_d
  %qx_ry = fmul float %dqx, %dry
  %r0_0 = fsub float 0.0, %qx_ry
  %qx_rx = fmul float %dqx, %drx
  %r0_1 = fadd float 1.0, %qx_rx
  %r0_2 = fsub float 0.0, %dry
  %qx_rh = fmul float %dqx, %drh
  %r0_5 = fsub float 0.0, %qx_rh
  %qy_ry = fmul float %dqy, %dry
  %op_qyry = fadd float 1.0, %qy_ry
  %r1_0 = fsub float 0.0, %op_qyry
  %r1_1 = fmul float %dqy, %drx
  %qy_rh = fmul float %dqy, %drh
  %r1_5 = fsub float 0.0, %qy_rh
  %y1_v = fsub float 0.0, %dvy_d
  %row_b0 = shl i32 %lt, 4
  %row_b = add i32 %row_b0, 64
  %prw = getelementptr float, ptr addrspace(3) %pm48, i32 %row_b
  %prw1  = getelementptr float, ptr addrspace(3) %prw, i32 1
  %prw2  = getelementptr float, ptr addrspace(3) %prw, i32 2
  %prw3  = getelementptr float, ptr addrspace(3) %prw, i32 3
  %prw4  = getelementptr float, ptr addrspace(3) %prw, i32 4
  %prw5  = getelementptr float, ptr addrspace(3) %prw, i32 5
  %prw6  = getelementptr float, ptr addrspace(3) %prw, i32 6
  %prw7  = getelementptr float, ptr addrspace(3) %prw, i32 7
  %prw8  = getelementptr float, ptr addrspace(3) %prw, i32 8
  %prw9  = getelementptr float, ptr addrspace(3) %prw, i32 9
  %prw10 = getelementptr float, ptr addrspace(3) %prw, i32 10
  %prw11 = getelementptr float, ptr addrspace(3) %prw, i32 11
  %prw12 = getelementptr float, ptr addrspace(3) %prw, i32 12
  %prw13 = getelementptr float, ptr addrspace(3) %prw, i32 13
  store float %r0_0,  ptr addrspace(3) %prw,   align 4
  store float %r0_1,  ptr addrspace(3) %prw1,  align 4
  store float %r0_2,  ptr addrspace(3) %prw2,  align 4
  store float %drh,   ptr addrspace(3) %prw3,  align 4
  store float 0.0,    ptr addrspace(3) %prw4,  align 4
  store float %r0_5,  ptr addrspace(3) %prw5,  align 4
  store float %r1_0,  ptr addrspace(3) %prw6,  align 4
  store float %r1_1,  ptr addrspace(3) %prw7,  align 4
  store float %drx,   ptr addrspace(3) %prw8,  align 4
  store float 0.0,    ptr addrspace(3) %prw9,  align 4
  store float %drh,   ptr addrspace(3) %prw10, align 4
  store float %r1_5,  ptr addrspace(3) %prw11, align 4
  store float %dux_d, ptr addrspace(3) %prw12, align 4
  store float %y1_v,  ptr addrspace(3) %prw13, align 4
  br label %ld4_sync

ld4_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; All 16 lanes per sub-group compute the 27 upper-triangle + RHS entries of AtA|Aty in 2 passes (e = lt, lt+16)!
  br label %ata_pass
ata_pass:
  %ep = phi i32 [ 0, %ld4_sync ], [ %epn, %ata_nx ]
  %t_a = call i32 @vbar(i32 %tid_in)
  %sb_a = lshr i32 %t_a, 4
  %lt_a = and i32 %t_a, 15
  %m48_a = mul i32 %sb_a, 240
  %pm_a = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %m48_a
  %ep16 = shl i32 %ep, 4
  %ei = add i32 %ep16, %lt_a
  %in27 = icmp ult i32 %ei, 27
  br i1 %in27, label %ata_do, label %ata_nx
ata_do:
  %is_h = icmp ult i32 %ei, 21
  %hi_s = select i1 %is_h, i32 %ei, i32 0
  %ha_d = call i32 @get_ha(i32 %hi_s)
  %hb_d = call i32 @get_hb(i32 %hi_s)
  %ga_d = sub i32 %ei, 21
  %ca = select i1 %is_h, i32 %ha_d, i32 %ga_d
  %cb = select i1 %is_h, i32 %hb_d, i32 12
  %ca6 = add i32 %ca, 6
  %cb_add = select i1 %is_h, i32 6, i32 1
  %cb6 = add i32 %cb, %cb_add
  br label %pt4_sum
pt4_sum:
  %pk = phi i32 [ 0, %ata_do ], [ %pkn, %pt4_sum ]
  %acc = phi float [ 0.0, %ata_do ], [ %accn, %pt4_sum ]
  %pk16 = shl i32 %pk, 4
  %rb_k = add i32 %pk16, 64
  %i_u0 = add i32 %rb_k, %ca
  %i_u1 = add i32 %rb_k, %cb
  %i_v0 = add i32 %rb_k, %ca6
  %i_v1 = add i32 %rb_k, %cb6
  %pu0 = getelementptr float, ptr addrspace(3) %pm_a, i32 %i_u0
  %pu1 = getelementptr float, ptr addrspace(3) %pm_a, i32 %i_u1
  %pv0 = getelementptr float, ptr addrspace(3) %pm_a, i32 %i_v0
  %pv1 = getelementptr float, ptr addrspace(3) %pm_a, i32 %i_v1
  %vu0 = load float, ptr addrspace(3) %pu0, align 4
  %vu1 = load float, ptr addrspace(3) %pu1, align 4
  %vv0 = load float, ptr addrspace(3) %pv0, align 4
  %vv1 = load float, ptr addrspace(3) %pv1, align 4
  %pru = fmul float %vu0, %vu1
  %prv = fmul float %vv0, %vv1
  %pr_uv = fadd float %pru, %prv
  %accn = fadd float %acc, %pr_uv
  %pkn = add i32 %pk, 1
  %mp4 = icmp ult i32 %pkn, 4
  br i1 %mp4, label %pt4_sum, label %ata_st
ata_st:
  br i1 %is_h, label %st_h_sym, label %st_rhs_d
st_h_sym:
  %is_dg = icmp eq i32 %ca, %cb
  %is_tr = icmp uge i32 %ca, 3
  %reg_v = select i1 %is_tr, float 0x3EE4F8B580000000, float 0x3EB0C6F7A0000000
  %reg_s = select i1 %is_dg, float %reg_v, float 0.0
  %hval = fadd float %accn, %reg_s
  %ca7 = mul i32 %ca, 7
  %mab_d = add i32 %ca7, %cb
  %cb7 = mul i32 %cb, 7
  %mba_d = add i32 %cb7, %ca
  %pmab_d = getelementptr float, ptr addrspace(3) %pm_a, i32 %mab_d
  %pmba_d = getelementptr float, ptr addrspace(3) %pm_a, i32 %mba_d
  store float %hval, ptr addrspace(3) %pmab_d, align 4
  store float %hval, ptr addrspace(3) %pmba_d, align 4
  br label %ata_nx
st_rhs_d:
  %ga7 = mul i32 %ca, 7
  %mrhs_d = add i32 %ga7, 6
  %pmrhs_d = getelementptr float, ptr addrspace(3) %pm_a, i32 %mrhs_d
  store float %accn, ptr addrspace(3) %pmrhs_d, align 4
  br label %ata_nx
ata_nx:
  %epn = add i32 %ep, 1
  %mep = icmp ult i32 %epn, 2
  br i1 %mep, label %ata_pass, label %ata_sync

ata_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Lanes lt == 0 (4 sub-groups in parallel: tid = 0, 16, 32, 48) solve their 6x6 DLT system and write @s_R[sb*12..+11]
  %t_s = call i32 @vbar(i32 %tid_in)
  %lt_s = and i32 %t_s, 15
  %is_lt0 = icmp eq i32 %lt_s, 0
  br i1 %is_lt0, label %slv_one, label %dlt_done
slv_one:
  %sb_s = lshr i32 %t_s, 4
  %rb6 = mul i32 %sb_s, 12
  %h6_s = add i32 %h6_base, %sb_s
  %h_is0 = icmp eq i32 %h6_s, 0
  br i1 %h_is0, label %dlt_set_id, label %dlt_call_slv

dlt_call_slv:
  %m48_s = mul i32 %sb_s, 240
  %pm48_s = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %m48_s
  %ok6_s = call i1 @solve_slice(ptr addrspace(3) %pm48_s, i32 6)
  br i1 %ok6_s, label %dlt_chk_w, label %dlt_set_id

dlt_chk_w:
  %pt42 = getelementptr float, ptr addrspace(3) %pm48_s, i32 42
  %pt43 = getelementptr float, ptr addrspace(3) %pm48_s, i32 43
  %pt44 = getelementptr float, ptr addrspace(3) %pm48_s, i32 44
  %pt45 = getelementptr float, ptr addrspace(3) %pm48_s, i32 45
  %pt46 = getelementptr float, ptr addrspace(3) %pm48_s, i32 46
  %pt47 = getelementptr float, ptr addrspace(3) %pm48_s, i32 47
  %xw0 = load float, ptr addrspace(3) %pt42, align 4
  %xw1 = load float, ptr addrspace(3) %pt43, align 4
  %xw2 = load float, ptr addrspace(3) %pt44, align 4
  %xw0_2 = fmul float %xw0, %xw0
  %xw1_2 = fmul float %xw1, %xw1
  %xw2_2 = fmul float %xw2, %xw2
  %xws = fadd float %xw0_2, %xw1_2
  %xwn2 = fadd float %xws, %xw2_2
  %w6_ok = fcmp ole float %xwn2, 0x3FD99999A0000000
  br i1 %w6_ok, label %dlt_store_rt, label %dlt_set_id

dlt_store_rt:
  %prb6_0 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb6
  call void @rodrigues_to_lds(float %xw0, float %xw1, float %xw2, ptr addrspace(3) %prb6_0)
  %xt0 = load float, ptr addrspace(3) %pt45, align 4
  %xt1 = load float, ptr addrspace(3) %pt46, align 4
  %xt2 = load float, ptr addrspace(3) %pt47, align 4
  %rb6_9 = add i32 %rb6, 9
  %rb6_10 = add i32 %rb6, 10
  %rb6_11 = add i32 %rb6, 11
  %prb6_9 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb6_9
  %prb6_10 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb6_10
  %prb6_11 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb6_11
  store float %xt0, ptr addrspace(3) %prb6_9, align 4
  store float %xt1, ptr addrspace(3) %prb6_10, align 4
  store float %xt2, ptr addrspace(3) %prb6_11, align 4
  br label %dlt_done

dlt_set_id:
  br label %dlt_id_l
dlt_id_l:
  %dii = phi i32 [ 0, %dlt_set_id ], [ %diin, %dlt_id_l ]
  %d_0 = icmp eq i32 %dii, 0
  %d_4 = icmp eq i32 %dii, 4
  %d_8 = icmp eq i32 %dii, 8
  %d_04 = or i1 %d_0, %d_4
  %d_dg = or i1 %d_04, %d_8
  %d_val = select i1 %d_dg, float 1.0, float 0.0
  %rb6_i = add i32 %rb6, %dii
  %prb6_i = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %rb6_i
  store float %d_val, ptr addrspace(3) %prb6_i, align 4
  %diin = add i32 %dii, 1
  %dimore = icmp ult i32 %diin, 12
  br i1 %dimore, label %dlt_id_l, label %dlt_done

dlt_done:
  ret void
}

; Collect up to 192 spatially uniform static samples across ALL 3600 blocks (192 contiguous stride-1 strips of 18..19
; blocks, 0 skipped blocks!) into @s_rx/@s_ry/@s_u/@s_v/@s_rho/@s_ok[0..npts-1], store npts in @s_ctl[7],
; outlier-resistant irscale in @s_cf[7], rscale in @s_cf[6], and 0 in @s_vzero.
; Parallel 64-lane prefix-sum compaction replaces the 128-step serial lane-0 loop!
define internal void @load_192_samples(<4 x i32> %vsmp, float %fx, float %fy, i32 %tid) alwaysinline {
entry:
  br label %cnt_loop
cnt_loop:
  %ci = phi i32 [ 0, %entry ], [ %cin, %cnt_loop ]
  %nvm_l = phi i32 [ 0, %entry ], [ %nvm_ln, %cnt_loop ]
  %npr_l = phi i32 [ 0, %entry ], [ %npr_ln, %cnt_loop ]
  %rm_l = phi float [ 0.0, %entry ], [ %rm_ln, %cnt_loop ]
  %rs_l = phi float [ 0.0, %entry ], [ %rs_ln, %cnt_loop ]
  %ci64 = shl i32 %ci, 6
  %sidx = add i32 %ci64, %tid
  %bidx = mul i32 %sidx, 11
  %inb = icmp ult i32 %bidx, 3600
  %boff = shl i32 %bidx, 4
  %bo_s = select i1 %inb, i32 %boff, i32 0
  %bo_r = add i32 %bo_s, 8
  %bo_w = add i32 %bo_s, 12
  %sr_i = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vsmp, i32 %bo_r, i32 0, i32 0)
  %sw_i = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vsmp, i32 %bo_w, i32 0, i32 0)
  %sr = bitcast i32 %sr_i to float
  %sw = bitcast i32 %sw_i to float
  %vok0 = fcmp ogt float %sw, 0.5
  %vok = and i1 %inb, %vok0
  %mok0 = fcmp ogt float %sw, 0x3FF051EB80000000
  %mok = and i1 %inb, %mok0
  %rpos0 = fcmp ogt float %sr, 0x3EB0C6F7A0000000
  %pok_r = and i1 %vok, %rpos0
  %add_v = zext i1 %vok to i32
  %add_m0 = zext i1 %mok to i32
  %add_m = shl i32 %add_m0, 16
  %add_vm = or i32 %add_v, %add_m
  %add_p = zext i1 %pok_r to i32
  %nvm_ln = add i32 %nvm_l, %add_vm
  %npr_ln = add i32 %npr_l, %add_p
  %rsel = select i1 %vok, float %sr, float 0.0
  %rm_ln = call float @llvm.maxnum.f32(float %rm_l, float %rsel)
  %rs_ln = fadd float %rs_l, %rsel
  %cin = add i32 %ci, 1
  %cmore = icmp ult i32 %cin, 5
  br i1 %cmore, label %cnt_loop, label %cnt_red

cnt_red:
  %pc1_0 = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %tid
  %pc2_0 = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 %tid
  %prf_0 = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %tid
  %prs_0 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %tid
  store i32 %nvm_ln, ptr addrspace(3) %pc1_0, align 4
  store i32 %npr_ln, ptr addrspace(3) %pc2_0, align 4
  store float %rm_ln, ptr addrspace(3) %prf_0, align 4
  store float %rs_ln, ptr addrspace(3) %prs_0, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br label %cr_tree
cr_tree:
  %cst = phi i32 [ 32, %cnt_red ], [ %cstn, %cr_sync ]
  %cact = icmp ult i32 %tid, %cst
  br i1 %cact, label %cr_do, label %cr_sync
cr_do:
  %cot = add i32 %tid, %cst
  %pc1_o = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %cot
  %pc2_o = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 %cot
  %prf_o = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %cot
  %prs_o = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %cot
  %lv0 = load i32, ptr addrspace(3) %pc1_0, align 4
  %lv1 = load i32, ptr addrspace(3) %pc1_o, align 4
  %lm0 = load i32, ptr addrspace(3) %pc2_0, align 4
  %lm1 = load i32, ptr addrspace(3) %pc2_o, align 4
  %lr0 = load float, ptr addrspace(3) %prf_0, align 4
  %lr1 = load float, ptr addrspace(3) %prf_o, align 4
  %ls0 = load float, ptr addrspace(3) %prs_0, align 4
  %ls1 = load float, ptr addrspace(3) %prs_o, align 4
  %lvs = add i32 %lv0, %lv1
  %lms = add i32 %lm0, %lm1
  %lrm = call float @llvm.maxnum.f32(float %lr0, float %lr1)
  %lss = fadd float %ls0, %ls1
  store i32 %lvs, ptr addrspace(3) %pc1_0, align 4
  store i32 %lms, ptr addrspace(3) %pc2_0, align 4
  store float %lrm, ptr addrspace(3) %prf_0, align 4
  store float %lss, ptr addrspace(3) %prs_0, align 4
  br label %cr_sync
cr_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %cstn = lshr i32 %cst, 1
  %cmr = icmp ugt i32 %cstn, 0
  br i1 %cmr, label %cr_tree, label %cnt_st

cnt_st:
  %is0_a = icmp eq i32 %tid, 0
  br i1 %is0_a, label %cnt_fin, label %sync_cnt
cnt_fin:
  %tvmn = load i32, ptr addrspace(3) @s_c1, align 4
  %tvn = and i32 %tvmn, 65535
  %tmn = lshr i32 %tvmn, 16
  %tprn = load i32, ptr addrspace(3) @s_c2, align 4
  %rmxn = load float, ptr addrspace(3) @s_f, align 4
  %rsum = load float, ptr addrspace(3) @s_R, align 4
  %tm4 = shl i32 %tmn, 2
  %mov_ge = icmp uge i32 %tm4, %tvn
  %mov_6 = icmp uge i32 %tmn, 6
  %is_mov = and i1 %mov_ge, %mov_6
  %wthr = select i1 %is_mov, float 0x3FF0189380000000, float 0.5
  ; Outlier-resistant rscale over positive-depth (non-sky) blocks: min(0.75 * max_rho, 2.0 * mean_pos_rho), floored at 1e-5!
  %tpr_nz = icmp ugt i32 %tprn, 0
  %tpr_s = select i1 %tpr_nz, i32 %tprn, i32 1
  %tpr_f = uitofp i32 %tpr_s to float
  %itpr = call float @llvm.amdgcn.rcp.f32(float %tpr_f)
  %rmean = fmul float %rsum, %itpr
  %rmean20 = fmul float %rmean, 2.0
  %rmx075 = fmul float %rmxn, 0.75
  %rs_rob = call float @llvm.minnum.f32(float %rmx075, float %rmean20)
  %rs_sel = select i1 %tpr_nz, float %rs_rob, float 1.0
  %rscale = call float @llvm.maxnum.f32(float %rs_sel, float 0x3EE4F8B580000000)
  %irscale = call float @llvm.amdgcn.rcp.f32(float %rscale)
  %pcf5 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 5
  %pcf6 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 6
  %pcf7 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 7
  store float %wthr, ptr addrspace(3) %pcf5, align 4
  store float %rscale, ptr addrspace(3) %pcf6, align 4
  store float %irscale, ptr addrspace(3) %pcf7, align 4
  store i32 0, ptr addrspace(3) @s_vzero, align 4
  br label %sync_cnt

sync_cnt:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %pcf5r = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 5
  %pcf7r = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 7
  %wmin = load float, ptr addrspace(3) %pcf5r, align 4
  %irs0 = load float, ptr addrspace(3) %pcf7r, align 4
  %ifx = call float @llvm.amdgcn.rcp.f32(float %fx)
  %ify = call float @llvm.amdgcn.rcp.f32(float %fy)
  br label %strip_loop

strip_loop:
  %st = phi i32 [ 0, %sync_cnt ], [ %stn, %strip_end ]
  %t_st = call i32 @vbar(i32 %tid)
  %st64 = shl i32 %st, 6
  %slot = add i32 %st64, %t_st
  %psok0 = getelementptr [192 x i32], ptr addrspace(3) @s_ok, i32 0, i32 %slot
  store i32 0, ptr addrspace(3) %psok0, align 4
  ; Exact partition of 3600 blocks across 192 slots: [ (slot*75)>>2 .. ((slot+1)*75)>>2 )
  %sl75 = mul i32 %slot, 75
  %base_b = lshr i32 %sl75, 2
  %sl1_75 = add i32 %sl75, 75
  %end_b = lshr i32 %sl1_75, 2
  %bmul = mul i32 %base_b, 3277
  %iy0 = lshr i32 %bmul, 18
  %iy80 = mul i32 %iy0, 80
  %ix0 = sub i32 %base_b, %iy80
  br label %scan_s

scan_s:
  %bi = phi i32 [ %base_b, %strip_loop ], [ %bin_s, %scan_nx ]
  %ixc = phi i32 [ %ix0, %strip_loop ], [ %ixn, %scan_nx ]
  %iyc = phi i32 [ %iy0, %strip_loop ], [ %iyn, %scan_nx ]
  %fnd = phi i32 [ 0, %strip_loop ], [ %fndn, %scan_nx ]
  %need = icmp eq i32 %fnd, 0
  br i1 %need, label %scan_chk, label %scan_nx

scan_chk:
  %bi16 = shl i32 %bi, 4
  %bi_w = add i32 %bi16, 12
  %lw_i = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vsmp, i32 %bi_w, i32 0, i32 0)
  %lw = bitcast i32 %lw_i to float
  %lok = fcmp ogt float %lw, %wmin
  br i1 %lok, label %take_blk, label %scan_nx

take_blk:
  %ldv = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vsmp, i32 %bi16, i32 0, i32 0)
  %lu = extractelement <4 x float> %ldv, i32 0
  %lvv = extractelement <4 x float> %ldv, i32 1
  %lrh = extractelement <4 x float> %ldv, i32 2
  %ixf = uitofp i32 %ixc to float
  %iyf = uitofp i32 %iyc to float
  %px0 = fmul float %ixf, 24.0
  %py0 = fmul float %iyf, 24.0
  %px = fadd float %px0, 12.0
  %py = fadd float %py0, 12.0
  %xn0 = fmul float %px, 0x3F51111120000000
  %xn = fadd float %xn0, -1.0
  %yn0 = fmul float %py, 0x3F5E573AC0000000
  %yn = fsub float 1.0, %yn0
  %rx_c = fmul float %xn, %ifx
  %ry_c = fmul float %yn, %ify
  %rh_s = fmul float %lrh, %irs0
  %iy_sh = shl i32 %iyc, 8
  %xy_pk = or i32 %ixc, %iy_sh
  %xy_tag = add i32 %xy_pk, 1
  %psok = getelementptr [192 x i32], ptr addrspace(3) @s_ok, i32 0, i32 %slot
  %psrx = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %slot
  %psry = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %slot
  %psu  = getelementptr [192 x float], ptr addrspace(3) @s_u,  i32 0, i32 %slot
  %psv  = getelementptr [192 x float], ptr addrspace(3) @s_v,  i32 0, i32 %slot
  %psrh = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %slot
  store i32 %xy_tag,  ptr addrspace(3) %psok, align 4
  store float %rx_c,  ptr addrspace(3) %psrx, align 4
  store float %ry_c,  ptr addrspace(3) %psry, align 4
  store float %lu,    ptr addrspace(3) %psu,  align 4
  store float %lvv,   ptr addrspace(3) %psv,  align 4
  store float %rh_s,  ptr addrspace(3) %psrh, align 4
  br label %scan_nx

scan_nx:
  %fndn = phi i32 [ %fnd, %scan_s ], [ %fnd, %scan_chk ], [ 1, %take_blk ]
  %ix1 = add i32 %ixc, 1
  %wrap = icmp eq i32 %ix1, 80
  %ixn = select i1 %wrap, i32 0, i32 %ix1
  %iy1 = add i32 %iyc, 1
  %iyn = select i1 %wrap, i32 %iy1, i32 %iyc
  %bin_s = add i32 %bi, 1
  %smore19 = icmp ult i32 %bin_s, %end_b
  br i1 %smore19, label %scan_s, label %strip_end

strip_end:
  %stn = add i32 %st, 1
  %stmore = icmp ult i32 %stn, 3
  br i1 %stmore, label %strip_loop, label %sync_comp

sync_comp:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Parallel 64-lane compaction of 192 slots (each lane owns contiguous slots 3*tid .. 3*tid+2):
  %t_cp = call i32 @vbar(i32 %tid)
  %s0 = mul i32 %t_cp, 3
  %s1 = add i32 %s0, 1
  %s2 = add i32 %s0, 2
  %pok0 = getelementptr [192 x i32], ptr addrspace(3) @s_ok, i32 0, i32 %s0
  %pok1 = getelementptr [192 x i32], ptr addrspace(3) @s_ok, i32 0, i32 %s1
  %pok2 = getelementptr [192 x i32], ptr addrspace(3) @s_ok, i32 0, i32 %s2
  %tg0 = load i32, ptr addrspace(3) %pok0, align 4
  %tg1 = load i32, ptr addrspace(3) %pok1, align 4
  %tg2 = load i32, ptr addrspace(3) %pok2, align 4
  %c0b = icmp ne i32 %tg0, 0
  %c1b = icmp ne i32 %tg1, 0
  %c2b = icmp ne i32 %tg2, 0
  %c0i = zext i1 %c0b to i32
  %c1i = zext i1 %c1b to i32
  %c2i = zext i1 %c2b to i32
  %c01 = add i32 %c0i, %c1i
  %cnt3 = add i32 %c01, %c2i
  %psc1 = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %t_cp
  store i32 %cnt3, ptr addrspace(3) %psc1, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Hillis-Steele inclusive prefix sum across @s_c1[0..63] in 6 parallel steps
  br label %pfx_loop
pfx_loop:
  %poff = phi i32 [ 1, %sync_comp ], [ %poffn, %pfx_sync ]
  %t_pf = call i32 @vbar(i32 %tid)
  %pcur = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %t_pf
  %vcur = load i32, ptr addrspace(3) %pcur, align 4
  %has_p = icmp uge i32 %t_pf, %poff
  %p_idx = sub i32 %t_pf, %poff
  %p_safe = select i1 %has_p, i32 %p_idx, i32 0
  %pprv = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %p_safe
  %vprv = load i32, ptr addrspace(3) %pprv, align 4
  %vadd = select i1 %has_p, i32 %vprv, i32 0
  %vsum = add i32 %vcur, %vadd
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  store i32 %vsum, ptr addrspace(3) %pcur, align 4
  br label %pfx_sync
pfx_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %poffn = shl i32 %poff, 1
  %pmore = icmp ult i32 %poffn, 64
  br i1 %pmore, label %pfx_loop, label %pfx_scatter

pfx_scatter:
  %t_sc = call i32 @vbar(i32 %tid)
  %pend = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %t_sc
  %end_pos = load i32, ptr addrspace(3) %pend, align 4
  %base_pos = sub i32 %end_pos, %cnt3
  %is63 = icmp eq i32 %t_sc, 63
  br i1 %is63, label %st_npts, label %rd_slots
st_npts:
  %pctl7 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  store i32 %end_pos, ptr addrspace(3) %pctl7, align 4
  br label %rd_slots

rd_slots:
  ; Load all 3 slots into @s_jac[tid*16 .. +14] BEFORE scattering in-place into @s_rx..@s_ok!
  %jb_cp = shl i32 %t_sc, 4
  br label %cp_rd_l
cp_rd_l:
  %ck = phi i32 [ 0, %rd_slots ], [ %ckn, %cp_rd_l ]
  %sl_k = add i32 %s0, %ck
  %prx_k = getelementptr [192 x float], ptr addrspace(3) @s_rx,  i32 0, i32 %sl_k
  %pry_k = getelementptr [192 x float], ptr addrspace(3) @s_ry,  i32 0, i32 %sl_k
  %pu_k  = getelementptr [192 x float], ptr addrspace(3) @s_u,   i32 0, i32 %sl_k
  %pv_k  = getelementptr [192 x float], ptr addrspace(3) @s_v,   i32 0, i32 %sl_k
  %prh_k = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %sl_k
  %vrx_k = load float, ptr addrspace(3) %prx_k, align 4
  %vry_k = load float, ptr addrspace(3) %pry_k, align 4
  %vu_k  = load float, ptr addrspace(3) %pu_k,  align 4
  %vv_k  = load float, ptr addrspace(3) %pv_k,  align 4
  %vrh_k = load float, ptr addrspace(3) %prh_k, align 4
  %ck5 = mul i32 %ck, 5
  %jo0 = add i32 %jb_cp, %ck5
  %jo1 = add i32 %jo0, 1
  %jo2 = add i32 %jo0, 2
  %jo3 = add i32 %jo0, 3
  %jo4 = add i32 %jo0, 4
  %pjo0 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %jo0
  %pjo1 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %jo1
  %pjo2 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %jo2
  %pjo3 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %jo3
  %pjo4 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %jo4
  store float %vrx_k, ptr addrspace(3) %pjo0, align 4
  store float %vry_k, ptr addrspace(3) %pjo1, align 4
  store float %vu_k,  ptr addrspace(3) %pjo2, align 4
  store float %vv_k,  ptr addrspace(3) %pjo3, align 4
  store float %vrh_k, ptr addrspace(3) %pjo4, align 4
  %ckn = add i32 %ck, 1
  %mck = icmp ult i32 %ckn, 3
  br i1 %mck, label %cp_rd_l, label %cp_sync_mid

cp_sync_mid:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  br label %cp_wr_l
cp_wr_l:
  %wk = phi i32 [ 0, %cp_sync_mid ], [ %wkn, %cp_wr_nx ]
  %wpos = phi i32 [ %base_pos, %cp_sync_mid ], [ %wposn, %cp_wr_nx ]
  %is_k0 = icmp eq i32 %wk, 0
  %is_k1 = icmp eq i32 %wk, 1
  %tg_s01 = select i1 %is_k0, i32 %tg0, i32 %tg1
  %tg_cur = select i1 %is_k1, i32 %tg1, i32 %tg2
  %tg_w = select i1 %is_k0, i32 %tg0, i32 %tg_cur
  %wok = icmp ne i32 %tg_w, 0
  br i1 %wok, label %cp_wr_do, label %cp_wr_nx
cp_wr_do:
  %wk5 = mul i32 %wk, 5
  %wo0 = add i32 %jb_cp, %wk5
  %wo1 = add i32 %wo0, 1
  %wo2 = add i32 %wo0, 2
  %wo3 = add i32 %wo0, 3
  %wo4 = add i32 %wo0, 4
  %pwo0 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %wo0
  %pwo1 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %wo1
  %pwo2 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %wo2
  %pwo3 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %wo3
  %pwo4 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %wo4
  %wrx = load float, ptr addrspace(3) %pwo0, align 4
  %wry = load float, ptr addrspace(3) %pwo1, align 4
  %wu  = load float, ptr addrspace(3) %pwo2, align 4
  %wv  = load float, ptr addrspace(3) %pwo3, align 4
  %wrh = load float, ptr addrspace(3) %pwo4, align 4
  %d_ok = getelementptr [192 x i32],   ptr addrspace(3) @s_ok,  i32 0, i32 %wpos
  %d_rx = getelementptr [192 x float], ptr addrspace(3) @s_rx,  i32 0, i32 %wpos
  %d_ry = getelementptr [192 x float], ptr addrspace(3) @s_ry,  i32 0, i32 %wpos
  %d_u  = getelementptr [192 x float], ptr addrspace(3) @s_u,   i32 0, i32 %wpos
  %d_v  = getelementptr [192 x float], ptr addrspace(3) @s_v,   i32 0, i32 %wpos
  %d_rh = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %wpos
  %xy_raw = add i32 %tg_w, -1
  store i32 %xy_raw, ptr addrspace(3) %d_ok, align 4
  store float %wrx,  ptr addrspace(3) %d_rx, align 4
  store float %wry,  ptr addrspace(3) %d_ry, align 4
  store float %wu,   ptr addrspace(3) %d_u,  align 4
  store float %wv,   ptr addrspace(3) %d_v,  align 4
  store float %wrh,  ptr addrspace(3) %d_rh, align 4
  %wpos1 = add i32 %wpos, 1
  br label %cp_wr_nx
cp_wr_nx:
  %wposn = phi i32 [ %wpos1, %cp_wr_do ], [ %wpos, %cp_wr_l ]
  %wkn = add i32 %wk, 1
  %mwk = icmp ult i32 %wkn, 3
  br i1 %mwk, label %cp_wr_l, label %sync_n

sync_n:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %pc = getelementptr i8, ptr addrspace(4) %tbl, i64 112
  %cn = load <4 x i32>, ptr addrspace(4) %pc, align 16, !invariant.load !0
  %psmp = getelementptr i8, ptr addrspace(4) %tbl, i64 192
  %vsmp = load <4 x i32>, ptr addrspace(4) %psmp, align 16, !invariant.load !0
  %pp = getelementptr i8, ptr addrspace(4) %tbl, i64 208
  %vp = load <4 x i32>, ptr addrspace(4) %pp, align 16, !invariant.load !0

  %fxi = extractelement <4 x i32> %cn, i32 2
  %fyi = extractelement <4 x i32> %cn, i32 3
  %fx = bitcast i32 %fxi to float
  %fy = bitcast i32 %fyi to float

  %vp_sz = extractelement <4 x i32> %vp, i32 2
  %multi_ok = icmp uge i32 %vp_sz, 10240
  %is_gy1 = icmp eq i32 %gy, 1
  br i1 %multi_ok, label %chk_still_slv, label %exit

chk_still_slv:
  %ran_slv = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp, i32 10224, i32 0, i32 0)
  %mov_slv = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp, i32 10228, i32 0, i32 0)
  %ran_s = icmp eq i32 %ran_slv, 1
  %mov_s = icmp eq i32 %mov_slv, 0
  %still_s = and i1 %ran_s, %mov_s
  br i1 %still_s, label %still_slv_do, label %normal_slv

still_slv_do:
  br i1 %is_gy1, label %still_gy1_sync, label %exit

still_gy1_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %is0_sts = icmp eq i32 %tid, 0
  br i1 %is0_sts, label %write_still_pose, label %exit

write_still_pose:
  %st_p3a = insertelement <4 x float> undef, float %fx, i32 0
  %st_p3b = insertelement <4 x float> %st_p3a, float %fy, i32 1
  %st_p3c = insertelement <4 x float> %st_p3b, float 1.0, i32 2
  %st_p3d = insertelement <4 x float> %st_p3c, float 0.0, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> <float 1.0, float 0.0, float 0.0, float 0.0>, <4 x i32> %vp, i32 0, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> <float 1.0, float 0.0, float 0.0, float 0.0>, <4 x i32> %vp, i32 16, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> <float 1.0, float 0.0, float 0.0, float 0.0>, <4 x i32> %vp, i32 32, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %st_p3d, <4 x i32> %vp, i32 48, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 1, <4 x i32> %vp, i32 60, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> zeroinitializer, <4 x i32> %vp, i32 10224, i32 0, i32 0)
  br label %exit

normal_slv:
  %do_ph1 = and i1 %multi_ok, %is_gy1
  br i1 %do_ph1, label %ph1_entry, label %chk_ph0
chk_ph0:
  %is_gy0 = icmp eq i32 %gy, 0
  %gid = add i32 %gx, -1
  %gid_lt16 = icmp ult i32 %gid, 16
  %do_ph0_a = and i1 %multi_ok, %is_gy0
  %do_ph0 = and i1 %do_ph0_a, %gid_lt16
  br i1 %do_ph0, label %ph0_or_single, label %exit

; ====================================================================================
; Phase 0 (gy=0, gx=1..16 -> gid=0..15 across 16 CUs; gx=0 exits immediately so
; Phase 1's (1u, 2u) dispatch has zero (0, 0) overlap):
; Collects <= 128 samples, generates & scores group slice of 3-DoF + 6-DoF hypotheses!
; ====================================================================================
ph0_or_single:
  %fl_p0 = extractelement <4 x i32> %cn, i32 0
  %lt_p0 = and i32 %fl_p0, 2
  %is_lt0 = icmp ne i32 %lt_p0, 0
  %cl_p0 = and i32 %fl_p0, 4
  %ncl_p0 = icmp eq i32 %cl_p0, 0
  %pok_p0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp, i32 60, i32 0, i32 0)
  %hok_p0 = icmp eq i32 %pok_p0, 1
  %wrm_p0 = and i1 %ncl_p0, %hok_p0
  %hlf_p0 = or i1 %wrm_p0, %is_lt0
  %hi8_p0 = icmp uge i32 %gid, 8
  %sk8_p0 = and i1 %hlf_p0, %hi8_p0
  br i1 %sk8_p0, label %ph0_write_empty, label %ph0_do_load

ph0_do_load:
  call void @load_192_samples(<4 x i32> %vsmp, float %fx, float %fy, i32 %tid)
  %pctl7_0 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %npts0 = load i32, ptr addrspace(3) %pctl7_0, align 4
  %enough0 = icmp uge i32 %npts0, 16
  br i1 %enough0, label %ph0_prep, label %ph0_not_enough

ph0_not_enough:
  br label %ph0_write_empty

ph0_write_empty:
  %is0_em = icmp eq i32 %tid, 0
  br i1 %is0_em, label %ph0_st_em, label %exit
ph0_st_em:
  %em_off0 = shl i32 %gid, 8
  %em_off = add i32 %em_off0, 256
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> <float 1000.0, float 1000.0, float 0.0, float 1.0>, <4 x i32> %vp, i32 %em_off, i32 0, i32 0)
  %is_gx0_em = icmp eq i32 %gid, 0
  br i1 %is_gx0_em, label %ph0_st_zero_hdr, label %exit
ph0_st_zero_hdr:
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> zeroinitializer, <4 x i32> %vp, i32 4352, i32 0, i32 0)
  br label %exit

ph0_prep:
  call void @precompute_itl2(i32 %tid, i32 %npts0)
  br label %ph0_map

; ---- Multi-group Phase 0 (16 groups in parallel across 16 CUs!):
;      Group gid evaluates 5 3-DoF hypotheses (gid*5 + 0..4 = 80 total) and 4 6-DoF DLT hypotheses (gid*4 + 0..3 = 64 total)
;      collaboratively across all 64 lanes, and gid==0 exports the <=192 compacted points as 16 B packets to vp+0x1110!
ph0_map:
  %t_m0 = call i32 @vbar(i32 %tid)
  %in4_3 = icmp ult i32 %t_m0, 4
  br i1 %in4_3, label %ph0_gen3, label %ph0_sync3
ph0_gen3:
  %gx5 = mul i32 %gid, 5
  %hid3 = add i32 %gx5, %t_m0
  %pctl7_g3 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %np_g3 = load i32, ptr addrspace(3) %pctl7_g3, align 4
  call void @gen_hyp3_one(i32 %hid3, i32 %t_m0, i32 %np_g3, float %fx, float %fy)
  br label %ph0_sync3
ph0_sync3:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  call void @score4_hyps_parallel(i32 %tid, float %fx, float %fy)

  ; Lane 0 picks best of the first 4 3-DoF hypotheses into @s_r3[0..11] and @s_cf[4], then generates 5th 3-DoF hypothesis into slot 0!
  %is0_m3 = icmp eq i32 %tid, 0
  br i1 %is0_m3, label %ph0_pick3, label %ph0_sync_p3
ph0_pick3:
  br label %p3_l
p3_l:
  %p3k = phi i32 [ 0, %ph0_pick3 ], [ %p3kn, %p3_l ]
  %p3bs = phi float [ 1000.0, %ph0_pick3 ], [ %p3bsn, %p3_l ]
  %p3bi = phi i32 [ 0, %ph0_pick3 ], [ %p3bin, %p3_l ]
  %pp3c = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 %p3k
  %vp3c = load float, ptr addrspace(3) %pp3c, align 4
  %win_p3 = fcmp olt float %vp3c, %p3bs
  %p3bsn = select i1 %win_p3, float %vp3c, float %p3bs
  %p3bin = select i1 %win_p3, i32 %p3k, i32 %p3bi
  %p3kn = add i32 %p3k, 1
  %mp3 = icmp ult i32 %p3kn, 4
  br i1 %mp3, label %p3_l, label %p3_cp
p3_cp:
  %pcf4_p3 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  store float %p3bsn, ptr addrspace(3) %pcf4_p3, align 4
  %p3rb = mul i32 %p3bin, 12
  br label %p3_cpl
p3_cpl:
  %p3ci = phi i32 [ 0, %p3_cp ], [ %p3cin, %p3_cpl ]
  %p3si = add i32 %p3rb, %p3ci
  %ps3s = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %p3si
  %ps3d = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 %p3ci
  %vs3m = load float, ptr addrspace(3) %ps3s, align 4
  store float %vs3m, ptr addrspace(3) %ps3d, align 4
  %p3cin = add i32 %p3ci, 1
  %mp3c = icmp ult i32 %p3cin, 12
  br i1 %mp3c, label %p3_cpl, label %p3_chk5
p3_chk5:
  br i1 %hlf_p0, label %ph0_sync_p3, label %p3_gen5
p3_gen5:
  ; Generate 5th 3-DoF hypothesis (gid*5 + 4) into @s_b6[0..11] via @s_R[0..11]
  %gx5_b = mul i32 %gid, 5
  %hid3_5 = add i32 %gx5_b, 4
  %pctl7_g35 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %np_g35 = load i32, ptr addrspace(3) %pctl7_g35, align 4
  call void @gen_hyp3_one(i32 %hid3_5, i32 0, i32 %np_g35, float %fx, float %fy)
  br label %p3_cp5
p3_cp5:
  %c5i = phi i32 [ 0, %p3_gen5 ], [ %c5in, %p3_cp5 ]
  %pr5s = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %c5i
  %pb6d = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %c5i
  %vr5v = load float, ptr addrspace(3) %pr5s, align 4
  store float %vr5v, ptr addrspace(3) %pb6d, align 4
  %c5in = add i32 %c5i, 1
  %mc5 = icmp ult i32 %c5in, 12
  br i1 %mc5, label %p3_cp5, label %ph0_sync_p3

ph0_sync_p3:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Score 5th 3-DoF hypothesis across sub-group 0 while also generating ALL 4 6-DoF DLT hypotheses (gid*4 + 0..3) in parallel!
  %pctl7_g6 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %np_g6 = load i32, ptr addrspace(3) %pctl7_g6, align 4
  %sx_0 = fmul float %fx, 960.0
  %sy_0 = fmul float %fy, 540.0
  %isx_0 = call float @llvm.amdgcn.rcp.f32(float %sx_0)
  %isy_0 = call float @llvm.amdgcn.rcp.f32(float %sy_0)
  %gx4_6 = shl i32 %gid, 2
  call void @gen_hyp6_four_par(i32 %tid, i32 %gx4_6, i32 %np_g6, float %isx_0, float %isy_0)

  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  call void @score4_hyps_parallel(i32 %tid, float %fx, float %fy)

  ; Score 5th 3-DoF hypothesis stored in @s_b6 by copying to @s_R[0..11] after saving best of the 4 6-DoF hypotheses!
  %is0_s6 = icmp eq i32 %tid, 0
  br i1 %is0_s6, label %ph0_pick6, label %ph0_sync_p6
ph0_pick6:
  br label %p6_l
p6_l:
  %p6k = phi i32 [ 0, %ph0_pick6 ], [ %p6kn, %p6_l ]
  %p6bs = phi float [ 1000.0, %ph0_pick6 ], [ %p6bsn, %p6_l ]
  %p6bi = phi i32 [ 0, %ph0_pick6 ], [ %p6bin, %p6_l ]
  %pp6c = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 %p6k
  %vp6c = load float, ptr addrspace(3) %pp6c, align 4
  %win_p6 = fcmp olt float %vp6c, %p6bs
  %p6bsn = select i1 %win_p6, float %vp6c, float %p6bs
  %p6bin = select i1 %win_p6, i32 %p6k, i32 %p6bi
  %p6kn = add i32 %p6k, 1
  %mp6 = icmp ult i32 %p6kn, 4
  br i1 %mp6, label %p6_l, label %p6_cp
p6_cp:
  %pcf5_p6 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 5
  store float %p6bsn, ptr addrspace(3) %pcf5_p6, align 4
  %p6rb = mul i32 %p6bin, 12
  br label %p6_cpl
p6_cpl:
  %p6ci = phi i32 [ 0, %p6_cp ], [ %p6cin, %p6_cpl ]
  %p6si = add i32 %p6rb, %p6ci
  %ps6s = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %p6si
  %ps6d = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 %p6ci
  %pb6s = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %p6ci
  %pr0d = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %p6ci
  %vs6m = load float, ptr addrspace(3) %ps6s, align 4
  %vb6m = load float, ptr addrspace(3) %pb6s, align 4
  store float %vs6m, ptr addrspace(3) %ps6d, align 4
  store float %vb6m, ptr addrspace(3) %pr0d, align 4
  %p6cin = add i32 %p6ci, 1
  %mp6c = icmp ult i32 %p6cin, 12
  br i1 %mp6c, label %p6_cpl, label %p6_z123
p6_z123:
  %pz_s1 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 20
  %pz_s2 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 32
  %pz_s3 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 44
  store float 0.0, ptr addrspace(3) %pz_s1, align 4
  store float 0.0, ptr addrspace(3) %pz_s2, align 4
  store float 0.0, ptr addrspace(3) %pz_s3, align 4
  store float 1000.0, ptr addrspace(3) @s_cf, align 16
  br label %ph0_sync_p6

ph0_sync_p6:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br i1 %hlf_p0, label %ph0_after_s5, label %ph0_do_s5
ph0_do_s5:
  call void @score4_hyps_parallel(i32 %tid, float %fx, float %fy)
  br label %ph0_after_s5
ph0_after_s5:

  ; Group gid writes its 256 B record at vp + 0x100 + gid*256:
  ;   +0x00: {best3_sc, best6_sc, npts_f, irscale}
  ;   +0x10..+0x3F: best3_rt[12] (3 x v4f32)
  ;   +0x40..+0x6F: best6_rt[12] (3 x v4f32)
  %is0_out0 = icmp eq i32 %tid, 0
  br i1 %is0_out0, label %ph0_emit_rec, label %ph0_exp_pts

ph0_emit_rec:
  %pcf0_35 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 0
  %pcf4_3  = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  %pcf5_6  = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 5
  %pcf7_i  = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 7
  %s3_5 = load float, ptr addrspace(3) %pcf0_35, align 4
  %b3_0 = load float, ptr addrspace(3) %pcf4_3, align 4
  %b6_sc = load float, ptr addrspace(3) %pcf5_6, align 4
  %irs_g = load float, ptr addrspace(3) %pcf7_i, align 4
  %w3_5 = fcmp olt float %s3_5, %b3_0
  %b3_sc = select i1 %w3_5, float %s3_5, float %b3_0
  %pctl7_em = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %np0_em = load i32, ptr addrspace(3) %pctl7_em, align 4
  %np0_f = uitofp i32 %np0_em to float

  %goff0 = shl i32 %gid, 8
  %goff = add i32 %goff0, 256
  %hdr_a = insertelement <4 x float> undef, float %b3_sc, i32 0
  %hdr_b = insertelement <4 x float> %hdr_a, float %b6_sc, i32 1
  %hdr_c = insertelement <4 x float> %hdr_b, float %np0_f, i32 2
  %hdr_d = insertelement <4 x float> %hdr_c, float %irs_g, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %hdr_d, <4 x i32> %vp, i32 %goff, i32 0, i32 0)

  br label %st_g_rt
st_g_rt:
  %gi_v = phi i32 [ 0, %ph0_emit_rec ], [ %gi_vn, %st_g_rt ]
  %gi4 = shl i32 %gi_v, 2
  %gi4_1 = or i32 %gi4, 1
  %gi4_2 = or i32 %gi4, 2
  %gi4_3 = or i32 %gi4, 3
  %pr3_0 = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 %gi4
  %pr3_1 = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 %gi4_1
  %pr3_2 = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 %gi4_2
  %pr3_3 = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 %gi4_3
  %pb5_0 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %gi4
  %pb5_1 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %gi4_1
  %pb5_2 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %gi4_2
  %pb5_3 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %gi4_3
  %vr3_a0 = load float, ptr addrspace(3) %pr3_0, align 4
  %vr3_a1 = load float, ptr addrspace(3) %pr3_1, align 4
  %vr3_a2 = load float, ptr addrspace(3) %pr3_2, align 4
  %vr3_a3 = load float, ptr addrspace(3) %pr3_3, align 4
  %vr3_b0 = load float, ptr addrspace(3) %pb5_0, align 4
  %vr3_b1 = load float, ptr addrspace(3) %pb5_1, align 4
  %vr3_b2 = load float, ptr addrspace(3) %pb5_2, align 4
  %vr3_b3 = load float, ptr addrspace(3) %pb5_3, align 4
  %vr3_0 = select i1 %w3_5, float %vr3_b0, float %vr3_a0
  %vr3_1 = select i1 %w3_5, float %vr3_b1, float %vr3_a1
  %vr3_2 = select i1 %w3_5, float %vr3_b2, float %vr3_a2
  %vr3_3 = select i1 %w3_5, float %vr3_b3, float %vr3_a3
  %v3p_a = insertelement <4 x float> undef, float %vr3_0, i32 0
  %v3p_b = insertelement <4 x float> %v3p_a, float %vr3_1, i32 1
  %v3p_c = insertelement <4 x float> %v3p_b, float %vr3_2, i32 2
  %v3p_d = insertelement <4 x float> %v3p_c, float %vr3_3, i32 3
  %off_r3_0 = shl i32 %gi_v, 4
  %off_r3_1 = add i32 %goff, 16
  %off_r3 = add i32 %off_r3_1, %off_r3_0
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %v3p_d, <4 x i32> %vp, i32 %off_r3, i32 0, i32 0)

  %pr6_0 = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 %gi4
  %pr6_1 = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 %gi4_1
  %pr6_2 = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 %gi4_2
  %pr6_3 = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 %gi4_3
  %vr6_0 = load float, ptr addrspace(3) %pr6_0, align 4
  %vr6_1 = load float, ptr addrspace(3) %pr6_1, align 4
  %vr6_2 = load float, ptr addrspace(3) %pr6_2, align 4
  %vr6_3 = load float, ptr addrspace(3) %pr6_3, align 4
  %v6p_a = insertelement <4 x float> undef, float %vr6_0, i32 0
  %v6p_b = insertelement <4 x float> %v6p_a, float %vr6_1, i32 1
  %v6p_c = insertelement <4 x float> %v6p_b, float %vr6_2, i32 2
  %v6p_d = insertelement <4 x float> %v6p_c, float %vr6_3, i32 3
  %off_r6 = add i32 %off_r3, 48
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %v6p_d, <4 x i32> %vp, i32 %off_r6, i32 0, i32 0)
  %gi_vn = add i32 %gi_v, 1
  %mgi = icmp ult i32 %gi_vn, 3
  br i1 %mgi, label %st_g_rt, label %ph0_hdr_chk

ph0_hdr_chk:
  %is_gx0_h = icmp eq i32 %gid, 0
  br i1 %is_gx0_h, label %ph0_st_hdr, label %ph0_exp_pts
ph0_st_hdr:
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %hdr_d, <4 x i32> %vp, i32 4352, i32 0, i32 0)
  br label %ph0_exp_pts

ph0_exp_pts:
  ; Group 0 exports the compacted points [0..npts0-1] to vp + 0x1110 as compact 16 B packets (<= 192 * 16 = 3072 B, fits in 0x2800!):
  ;   { u, v, rho_scaled, bitcast(ix | (iy << 16)) } -> halves Onion write/read traffic!
  %is_gx0_p = icmp eq i32 %gid, 0
  br i1 %is_gx0_p, label %exp_init, label %exit
exp_init:
  %t_ep0 = call i32 @vbar(i32 %tid)
  %pctl7_ep = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %np0_ep = load i32, ptr addrspace(3) %pctl7_ep, align 4
  br label %exp_loop
exp_loop:
  %epi0 = phi i32 [ %t_ep0, %exp_init ], [ %epin0, %exp_nx ]
  %in_ep = icmp ult i32 %epi0, %np0_ep
  br i1 %in_ep, label %exp_do, label %exp_nx
exp_do:
  %peu  = getelementptr [192 x float], ptr addrspace(3) @s_u,   i32 0, i32 %epi0
  %pev  = getelementptr [192 x float], ptr addrspace(3) @s_v,   i32 0, i32 %epi0
  %perh = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %epi0
  %peok = getelementptr [192 x i32],   ptr addrspace(3) @s_ok,  i32 0, i32 %epi0
  %veu  = load float, ptr addrspace(3) %peu,  align 4
  %vev  = load float, ptr addrspace(3) %pev,  align 4
  %verh = load float, ptr addrspace(3) %perh, align 4
  %veix = load i32,   ptr addrspace(3) %peok, align 4
  %vexf = uitofp i32 %veix to float
  %epv0a = insertelement <4 x float> undef, float %veu,  i32 0
  %epv0b = insertelement <4 x float> %epv0a, float %vev,  i32 1
  %epv0c = insertelement <4 x float> %epv0b, float %verh, i32 2
  %epv0d = insertelement <4 x float> %epv0c, float %vexf, i32 3
  %ep_sh = shl i32 %epi0, 4
  %ep_o0 = add i32 %ep_sh, 4368
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %epv0d, <4 x i32> %vp, i32 %ep_o0, i32 0, i32 0)
  br label %exp_nx
exp_nx:
  %epin0 = add i32 %epi0, 64
  %epm0 = icmp ult i32 %epin0, 192
  br i1 %epm0, label %exp_loop, label %exit

; ====================================================================================
; Phase 1 (gy=1, 1x1 group of 64 lanes):
; Loads compacted points from vp+0x1110, reduces 16 group 3-DoF & 6-DoF winners from
; vp+0x100..+0x10FF, runs 3 iters 3-DoF IRLS + 3 iters 6-DoF IRLS, writes ego_pose_t!
; ====================================================================================
ph1_entry:
  %hdr_v = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 4352, i32 0, i32 0)
  %np1_f = extractelement <4 x float> %hdr_v, i32 2
  %irs_1 = extractelement <4 x float> %hdr_v, i32 3
  %npts1 = fptoui float %np1_f to i32
  %is0_p1 = icmp eq i32 %tid, 0
  br i1 %is0_p1, label %ph1_init_ctl, label %ph1_sync0
ph1_init_ctl:
  %pctl7_1 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %pcf7_1 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 7
  store i32 %npts1, ptr addrspace(3) %pctl7_1, align 4
  store float %irs_1, ptr addrspace(3) %pcf7_1, align 4
  store i32 0, ptr addrspace(3) @s_vzero, align 4
  br label %ph1_sync0
ph1_sync0:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %enough1 = icmp uge i32 %npts1, 16
  br i1 %enough1, label %ph1_ld_pts, label %fail_pose

ph1_ld_pts:
  %ifx1 = call float @llvm.amdgcn.rcp.f32(float %fx)
  %ify1 = call float @llvm.amdgcn.rcp.f32(float %fy)
  br label %p1_ploop
p1_ploop:
  %p1i = phi i32 [ %tid, %ph1_ld_pts ], [ %p1in, %p1_pnx ]
  %in_p1 = icmp ult i32 %p1i, %npts1
  br i1 %in_p1, label %p1_pdo, label %p1_pnx
p1_pdo:
  %p1_sh = shl i32 %p1i, 4
  %p1_o0 = add i32 %p1_sh, 4368
  %pv0 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 %p1_o0, i32 0, i32 0)
  %vu1  = extractelement <4 x float> %pv0, i32 0
  %vv1  = extractelement <4 x float> %pv0, i32 1
  %vrh1 = extractelement <4 x float> %pv0, i32 2
  %vxyf = extractelement <4 x float> %pv0, i32 3
  %vxyi = fptoui float %vxyf to i32
  %vix  = and i32 %vxyi, 255
  %viy  = lshr i32 %vxyi, 8
  %vixf = uitofp i32 %vix to float
  %viyf = uitofp i32 %viy to float
  %p1x0 = fmul float %vixf, 24.0
  %p1y0 = fmul float %viyf, 24.0
  %p1x  = fadd float %p1x0, 12.0
  %p1y  = fadd float %p1y0, 12.0
  %x1n0 = fmul float %p1x, 0x3F51111120000000
  %x1n  = fadd float %x1n0, -1.0
  %y1n0 = fmul float %p1y, 0x3F5E573AC0000000
  %y1n  = fsub float 1.0, %y1n0
  %vrx1 = fmul float %x1n, %ifx1
  %vry1 = fmul float %y1n, %ify1
  %u1_2 = fmul float %vu1, %vu1
  %v1_2 = fmul float %vv1, %vv1
  %uv1_2 = fadd float %u1_2, %v1_2
  %mag1 = call float @fast_sqrt(float %uv1_2)
  %tl1_0 = fmul float %mag1, 0x3FB47AE140000000
  %tl1   = fadd float %tl1_0, 2.5
  %tl1_2 = fmul float %tl1, %tl1
  %vit1  = call float @llvm.amdgcn.rcp.f32(float %tl1_2)
  %psrx1 = getelementptr [192 x float], ptr addrspace(3) @s_rx,   i32 0, i32 %p1i
  %psry1 = getelementptr [192 x float], ptr addrspace(3) @s_ry,   i32 0, i32 %p1i
  %psu1  = getelementptr [192 x float], ptr addrspace(3) @s_u,    i32 0, i32 %p1i
  %psv1  = getelementptr [192 x float], ptr addrspace(3) @s_v,    i32 0, i32 %p1i
  %psrh1 = getelementptr [192 x float], ptr addrspace(3) @s_rho,  i32 0, i32 %p1i
  %psit1 = getelementptr [192 x float], ptr addrspace(3) @s_itl2, i32 0, i32 %p1i
  store float %vrx1, ptr addrspace(3) %psrx1, align 4
  store float %vry1, ptr addrspace(3) %psry1, align 4
  store float %vu1,  ptr addrspace(3) %psu1,  align 4
  store float %vv1,  ptr addrspace(3) %psv1,  align 4
  store float %vrh1, ptr addrspace(3) %psrh1, align 4
  store float %vit1, ptr addrspace(3) %psit1, align 4
  br label %p1_pnx
p1_pnx:
  %p1in = add i32 %p1i, 64
  %mp1_l = icmp ult i32 %p1in, 192
  br i1 %mp1_l, label %p1_ploop, label %ph1_red_hyps

ph1_red_hyps:
  ; Lanes 0..n_gh-1 load the group headers (vp + 256 + tid*256; 8 in lite mode, 16 normal) and pick global best 3-DoF & 6-DoF!
  %fl_gh = extractelement <4 x i32> %cn, i32 0
  %lt_gh = and i32 %fl_gh, 2
  %is_lt_gh = icmp ne i32 %lt_gh, 0
  %n_gh = select i1 %is_lt_gh, i32 8, i32 16
  %t_gh = call i32 @vbar(i32 %tid)
  %in16_g = icmp ult i32 %t_gh, %n_gh
  br i1 %in16_g, label %ph1_ld_gh, label %ph1_pad_gh
ph1_ld_gh:
  %gh_sh = shl i32 %t_gh, 8
  %gh_off = add i32 %gh_sh, 256
  %gh_v = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 %gh_off, i32 0, i32 0)
  %gs3 = extractelement <4 x float> %gh_v, i32 0
  %gs6 = extractelement <4 x float> %gh_v, i32 1
  br label %ph1_st_gh
ph1_pad_gh:
  br label %ph1_st_gh
ph1_st_gh:
  %gs3_v = phi float [ %gs3, %ph1_ld_gh ], [ 1000.0, %ph1_pad_gh ]
  %gs6_v = phi float [ %gs6, %ph1_ld_gh ], [ 1000.0, %ph1_pad_gh ]
  %t_gh2 = call i32 @vbar(i32 %tid)
  %pf_g3 = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_gh2
  %pf_g6 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %t_gh2
  store float %gs3_v, ptr addrspace(3) %pf_g3, align 4
  store float %gs6_v, ptr addrspace(3) %pf_g6, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %is0_rg = icmp eq i32 %tid, 0
  br i1 %is0_rg, label %ph1_pick16, label %irls_start_3
ph1_pick16:
  br label %pk16_l
pk16_l:
  %pki = phi i32 [ 0, %ph1_pick16 ], [ %pkin, %pk16_l ]
  %b3s = phi float [ 1000.0, %ph1_pick16 ], [ %b3sn, %pk16_l ]
  %b3g = phi i32 [ 0, %ph1_pick16 ], [ %b3gn, %pk16_l ]
  %b6s = phi float [ 1000.0, %ph1_pick16 ], [ %b6sn, %pk16_l ]
  %b6g = phi i32 [ 0, %ph1_pick16 ], [ %b6gn, %pk16_l ]
  %pfg3 = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %pki
  %pfg6 = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %pki
  %vg3 = load float, ptr addrspace(3) %pfg3, align 4
  %vg6 = load float, ptr addrspace(3) %pfg6, align 4
  %w_3 = fcmp olt float %vg3, %b3s
  %b3sn = select i1 %w_3, float %vg3, float %b3s
  %b3gn = select i1 %w_3, i32 %pki, i32 %b3g
  %w_6 = fcmp olt float %vg6, %b6s
  %b6sn = select i1 %w_6, float %vg6, float %b6s
  %b6gn = select i1 %w_6, i32 %pki, i32 %b6g
  %pkin = add i32 %pki, 1
  %mpk = icmp ult i32 %pkin, 16
  br i1 %mpk, label %pk16_l, label %pk16_ld

pk16_ld:
  ; Load winning 3-DoF hypothesis into @s_cur[0..11], and stash winning 6-DoF DLT hypothesis in @s_b6[0..11] + score in @s_cf[3]
  %pcf3_s6 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 3
  %pcf4_lm = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  store float %b6sn, ptr addrspace(3) %pcf3_s6, align 4
  store float 0x3F50624DE0000000, ptr addrspace(3) %pcf4_lm, align 4
  %w3_sh = shl i32 %b3gn, 8
  %w3_base = add i32 %w3_sh, 272
  %w6_sh = shl i32 %b6gn, 8
  %w6_base = add i32 %w6_sh, 320
  br label %pk16_cp
pk16_cp:
  %pkv = phi i32 [ 0, %pk16_ld ], [ %pkvn, %pk16_cp ]
  %pk_off = shl i32 %pkv, 4
  %o3_ld = add i32 %w3_base, %pk_off
  %o6_ld = add i32 %w6_base, %pk_off
  %rv3 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 %o3_ld, i32 0, i32 0)
  %rv6 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 %o6_ld, i32 0, i32 0)
  %pk4 = shl i32 %pkv, 2
  %pk4_1 = or i32 %pk4, 1
  %pk4_2 = or i32 %pk4, 2
  %pk4_3 = or i32 %pk4, 3
  %e3_0 = extractelement <4 x float> %rv3, i32 0
  %e3_1 = extractelement <4 x float> %rv3, i32 1
  %e3_2 = extractelement <4 x float> %rv3, i32 2
  %e3_3 = extractelement <4 x float> %rv3, i32 3
  call void @st_cur(i32 %pk4, float %e3_0)
  call void @st_cur(i32 %pk4_1, float %e3_1)
  call void @st_cur(i32 %pk4_2, float %e3_2)
  call void @st_cur(i32 %pk4_3, float %e3_3)
  %e6_0 = extractelement <4 x float> %rv6, i32 0
  %e6_1 = extractelement <4 x float> %rv6, i32 1
  %e6_2 = extractelement <4 x float> %rv6, i32 2
  %e6_3 = extractelement <4 x float> %rv6, i32 3
  %pr6_s0 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %pk4
  %pr6_s1 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %pk4_1
  %pr6_s2 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %pk4_2
  %pr6_s3 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %pk4_3
  store float %e6_0, ptr addrspace(3) %pr6_s0, align 4
  store float %e6_1, ptr addrspace(3) %pr6_s1, align 4
  store float %e6_2, ptr addrspace(3) %pr6_s2, align 4
  store float %e6_3, ptr addrspace(3) %pr6_s3, align 4
  %pkvn = add i32 %pkv, 1
  %mpkv = icmp ult i32 %pkvn, 3
  br i1 %mpkv, label %pk16_cp, label %pk16_ctl_init

pk16_ctl_init:
  %fl_p1 = extractelement <4 x i32> %cn, i32 0
  %lt_p1 = and i32 %fl_p1, 2
  %is_lt1 = icmp ne i32 %lt_p1, 0
  %def_it = select i1 %is_lt1, i32 2, i32 3
  call void @st_ctl(i32 0, i32 0)
  call void @st_ctl(i32 1, i32 %def_it)
  br label %irls_start_3

fail_pose:
  %is0_f = icmp eq i32 %tid, 0
  br i1 %is0_f, label %write_fail, label %exit
write_fail:
  %id3a = insertelement <4 x float> undef, float %fx, i32 0
  %id3b = insertelement <4 x float> %id3a, float %fy, i32 1
  %id3c = insertelement <4 x float> %id3b, float 0.0, i32 2
  %id3d = insertelement <4 x float> %id3c, float 0.0, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> <float 1.0, float 0.0, float 0.0, float 0.0>, <4 x i32> %vp, i32 0, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> <float 1.0, float 0.0, float 0.0, float 0.0>, <4 x i32> %vp, i32 16, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> <float 1.0, float 0.0, float 0.0, float 0.0>, <4 x i32> %vp, i32 32, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %id3d, <4 x i32> %vp, i32 48, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> zeroinitializer, <4 x i32> %vp, i32 10224, i32 0, i32 0)
  br label %exit

irls_start_3:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; Warm consecutive frame check: score prior ego_pose alongside best_3dof & best_dlt6; if smooth, run 1+2=3 IRLS steps instead of 9!
  %fl_w1 = extractelement <4 x i32> %cn, i32 0
  %cl_w1 = and i32 %fl_w1, 4
  %ncl_w1 = icmp eq i32 %cl_w1, 0
  %pok_w1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vp, i32 60, i32 0, i32 0)
  %hok_w1 = icmp eq i32 %pok_w1, 1
  %try_w1 = and i1 %ncl_w1, %hok_w1
  br i1 %try_w1, label %warm_prep_sc, label %phase_irls

warm_prep_sc:
  %tw_s = call i32 @vbar(i32 %tid)
  %in12_w = icmp ult i32 %tw_s, 12
  br i1 %in12_w, label %w_cp01, label %w_chk_pr
w_cp01:
  %vc_w = call float @ld_cur(i32 %tw_s)
  %pb6_w = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %tw_s
  %vb6_w = load float, ptr addrspace(3) %pb6_w, align 4
  %pr0_w = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %tw_s
  %tw_p12 = add i32 %tw_s, 12
  %pr1_w = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %tw_p12
  store float %vc_w, ptr addrspace(3) %pr0_w, align 4
  store float %vb6_w, ptr addrspace(3) %pr1_w, align 4
  br label %w_sync_sc
w_chk_pr:
  %is16_w = icmp eq i32 %tw_s, 16
  br i1 %is16_w, label %w_ld_prev, label %w_sync_sc
w_ld_prev:
  %w_v0 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 0, i32 0, i32 0)
  %w_v1 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 16, i32 0, i32 0)
  %w_v2 = call <4 x float> @llvm.amdgcn.raw.buffer.load.v4f32(<4 x i32> %vp, i32 32, i32 0, i32 0)
  %pcf7_w = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 7
  %irs_wv = load float, ptr addrspace(3) %pcf7_w, align 4
  %rs_wv = call float @llvm.amdgcn.rcp.f32(float %irs_wv)
  %wr0_p = extractelement <4 x float> %w_v0, i32 0
  %wr1_p = extractelement <4 x float> %w_v0, i32 1
  %wr2_p = extractelement <4 x float> %w_v0, i32 2
  %wr3_p = extractelement <4 x float> %w_v0, i32 3
  %wr4_p = extractelement <4 x float> %w_v1, i32 0
  %wr5_p = extractelement <4 x float> %w_v1, i32 1
  %wr6_p = extractelement <4 x float> %w_v1, i32 2
  %wr7_p = extractelement <4 x float> %w_v1, i32 3
  %wr8_p = extractelement <4 x float> %w_v2, i32 0
  %wt0_r = extractelement <4 x float> %w_v2, i32 1
  %wt1_r = extractelement <4 x float> %w_v2, i32 2
  %wt2_r = extractelement <4 x float> %w_v2, i32 3
  %wt0_s = fmul float %wt0_r, %rs_wv
  %wt1_s = fmul float %wt1_r, %rs_wv
  %wt2_s = fmul float %wt2_r, %rs_wv

  ; Slot 2 (@s_R[24..35]): Hybrid (R = fresh best_3dof, t = t_prev); Slot 3 (@s_R[36..47]): (R_prev, t_prev)
  %b3_0w = call float @ld_cur(i32 0)
  %b3_1w = call float @ld_cur(i32 1)
  %b3_2w = call float @ld_cur(i32 2)
  %b3_3w = call float @ld_cur(i32 3)
  %b3_4w = call float @ld_cur(i32 4)
  %b3_5w = call float @ld_cur(i32 5)
  %b3_6w = call float @ld_cur(i32 6)
  %b3_7w = call float @ld_cur(i32 7)
  %b3_8w = call float @ld_cur(i32 8)

  ; Store Frobenius inner product tr(R_prev * R3^T) in @s_cf[6] to detect sudden camera snaps (< 2.94 => > 9.9 deg jump!)
  %dp0 = fmul float %wr0_p, %b3_0w
  %dp1 = fmul float %wr1_p, %b3_1w
  %dp2 = fmul float %wr2_p, %b3_2w
  %dp3 = fmul float %wr3_p, %b3_3w
  %dp4 = fmul float %wr4_p, %b3_4w
  %dp5 = fmul float %wr5_p, %b3_5w
  %dp6 = fmul float %wr6_p, %b3_6w
  %dp7 = fmul float %wr7_p, %b3_7w
  %dp8 = fmul float %wr8_p, %b3_8w
  %dps0 = fadd float %dp0, %dp1
  %dps1 = fadd float %dp2, %dp3
  %dps2 = fadd float %dp4, %dp5
  %dps3 = fadd float %dp6, %dp7
  %dps01 = fadd float %dps0, %dps1
  %dps23 = fadd float %dps2, %dps3
  %dps03 = fadd float %dps01, %dps23
  %r_dot = fadd float %dps03, %dp8
  store float %r_dot, ptr addrspace(3) getelementptr inbounds ([8 x float], ptr addrspace(3) @s_cf, i32 0, i32 6), align 8

  store float %b3_0w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 24), align 16
  store float %b3_1w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 25), align 4
  store float %b3_2w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 26), align 8
  store float %b3_3w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 27), align 4
  store float %b3_4w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 28), align 16
  store float %b3_5w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 29), align 4
  store float %b3_6w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 30), align 8
  store float %b3_7w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 31), align 4
  store float %b3_8w, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 32), align 16
  store float %wt0_s, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 33), align 4
  store float %wt1_s, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 34), align 8
  store float %wt2_s, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 35), align 4

  store float %wr0_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 36), align 16
  store float %wr1_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 37), align 4
  store float %wr2_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 38), align 8
  store float %wr3_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 39), align 4
  store float %wr4_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 40), align 16
  store float %wr5_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 41), align 4
  store float %wr6_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 42), align 8
  store float %wr7_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 43), align 4
  store float %wr8_p, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 44), align 16
  store float %wt0_s, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 45), align 4
  store float %wt1_s, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 46), align 8
  store float %wt2_s, ptr addrspace(3) getelementptr inbounds ([256 x float], ptr addrspace(3) @s_R, i32 0, i32 47), align 4
  br label %w_sync_sc

w_sync_sc:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  call void @score4_hyps_parallel(i32 %tid, float %fx, float %fy)
  %is0_wd = icmp eq i32 %tid, 0
  br i1 %is0_wd, label %w_decide, label %w_done_sync
w_decide:
  %w_sc3 = load float, ptr addrspace(3) getelementptr inbounds ([8 x float], ptr addrspace(3) @s_cf, i32 0, i32 0), align 16
  %w_scd = load float, ptr addrspace(3) getelementptr inbounds ([8 x float], ptr addrspace(3) @s_cf, i32 0, i32 1), align 4
  %w_sch = load float, ptr addrspace(3) getelementptr inbounds ([8 x float], ptr addrspace(3) @s_cf, i32 0, i32 2), align 8
  %w_scp0 = load float, ptr addrspace(3) getelementptr inbounds ([8 x float], ptr addrspace(3) @s_cf, i32 0, i32 3), align 4
  %w_rdot = load float, ptr addrspace(3) getelementptr inbounds ([8 x float], ptr addrspace(3) @s_cf, i32 0, i32 6), align 8
  %w_p_lt_h = fcmp olt float %w_scp0, %w_sch
  %w_scp = select i1 %w_p_lt_h, float %w_scp0, float %w_sch
  %w_src_b = select i1 %w_p_lt_h, i32 36, i32 24
  %w_min3d = call float @llvm.minnum.f32(float %w_sc3, float %w_scd)
  %w_min_all = call float @llvm.minnum.f32(float %w_min3d, float %w_scp)
  %w_ok_r0 = fcmp ogt float %w_rdot, 0x4005333340000000
  %w_ok_r1 = fcmp olt float %w_scp0, 0x3FEAE147A0000000
  %w_ok_rot = or i1 %w_ok_r0, %w_ok_r1
  %w_ok_sc  = fcmp olt float %w_min_all, 0x3FECCCCCC0000000
  %w_fast = and i1 %w_ok_rot, %w_ok_sc
  br i1 %w_fast, label %w_set_fast, label %w_done_sync
w_set_fast:
  call void @st_ctl(i32 0, i32 1)
  call void @st_ctl(i32 1, i32 1)
  %w_sd105 = fmul float %w_scd, 0x3FF0CCCCC0000000
  %w_use_p = fcmp ole float %w_scp, %w_sd105
  br i1 %w_use_p, label %w_cp_prev_b6, label %w_done_sync
w_cp_prev_b6:
  br label %w_cpb_l
w_cpb_l:
  %wcbi = phi i32 [ 0, %w_cp_prev_b6 ], [ %wcbin, %w_cpb_l ]
  %wcb24 = add i32 %wcbi, %w_src_b
  %pw_s = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %wcb24
  %pw_d = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %wcbi
  %vw_v = load float, ptr addrspace(3) %pw_s, align 4
  store float %vw_v, ptr addrspace(3) %pw_d, align 4
  %wcbin = add i32 %wcbi, 1
  %mwcb = icmp ult i32 %wcbin, 12
  br i1 %mwcb, label %w_cpb_l, label %w_done_sync

w_done_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br label %phase_irls

; ====================================================================================
; Fast 3-iteration LM-IRLS (it=0 Huber, it=1,2 Tukey biweight; <=2 batches of 64 pts;
; <=2 LM trials; parallel 6-step butterfly cost reductions!)
; ====================================================================================
phase_irls:
  %is0_phr = icmp eq i32 %tid, 0
  br i1 %is0_phr, label %st_phr0, label %sync_phr
st_phr0:
  %pctl3_ph0 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 3
  store i32 0, ptr addrspace(3) %pctl3_ph0, align 4
  br label %sync_phr
sync_phr:
  %is0_it0 = icmp eq i32 %tid, 0
  br i1 %is0_it0, label %st_it0, label %gn_iter
st_it0:
  %pctl4_it0 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 4
  store i32 0, ptr addrspace(3) %pctl4_it0, align 4
  br label %gn_iter

gn_iter:
  %t_zhg = call i32 @vbar(i32 %tid)
  %in32_hg = icmp ult i32 %t_zhg, 32
  br i1 %in32_hg, label %zero_hg, label %sync_zhg
zero_hg:
  %phg0 = getelementptr [32 x float], ptr addrspace(3) @s_Hg, i32 0, i32 %t_zhg
  store float 0.0, ptr addrspace(3) %phg0, align 4
  br label %sync_zhg
sync_zhg:
  %pf_lc0_z = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_zhg
  store float 0.0, ptr addrspace(3) %pf_lc0_z, align 4
  %is0_bt0 = icmp eq i32 %tid, 0
  br i1 %is0_bt0, label %st_bt0, label %sync_bt0
st_bt0:
  %pctl2_b0 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 2
  store i32 0, ptr addrspace(3) %pctl2_b0, align 4
  br label %sync_bt0
sync_bt0:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  br label %batch_loop
batch_loop:
  %tj_v = call i32 @vbar(i32 %tid)
  %bt = call i32 @ld_ctl(i32 2)
  %bt64 = shl i32 %bt, 6
  %pi_raw = add i32 %bt64, %tj_v
  %jb = shl i32 %tj_v, 4
  %it_j = call i32 @ld_ctl(i32 4)
  %huber_j = icmp eq i32 %it_j, 0
  %npts_j = call i32 @ld_ctl(i32 7)
  %gt128_j = icmp ugt i32 %npts_j, 128
  %n_irls_j = select i1 %gt128_j, i32 128, i32 %npts_j
  %valid_p = icmp ult i32 %pi_raw, %n_irls_j
  %pmul_j = mul i32 %pi_raw, %npts_j
  %psub_j = lshr i32 %pmul_j, 7
  %pi_g = select i1 %gt128_j, i32 %psub_j, i32 %pi_raw
  %pi_s = select i1 %valid_p, i32 %pi_g, i32 0

  %jrxp = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %pi_s
  %jryp = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %pi_s
  %jrhp = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %pi_s
  %jrx0 = load float, ptr addrspace(3) %jrxp, align 4
  %jry0 = load float, ptr addrspace(3) %jryp, align 4
  %jrh0 = load float, ptr addrspace(3) %jrhp, align 4
  %cr6 = call float @ld_cur(i32 6)
  %cr7 = call float @ld_cur(i32 7)
  %cr8 = call float @ld_cur(i32 8)
  %ct2_c = call float @ld_cur(i32 11)
  %rrz0 = fmul float %cr6, %jrx0
  %rrz1 = fmul float %cr7, %jry0
  %rrzs = fadd float %rrz0, %rrz1
  %Rr2 = fadd float %rrzs, %cr8
  %rt2 = fmul float %jrh0, %ct2_c
  %P2 = fadd float %Rr2, %rt2
  call void @st_j(i32 %jb, i32 14, float %Rr2)
  %jpok = fcmp ogt float %P2, 0x3F50624DE0000000
  %do_jac = and i1 %valid_p, %jpok
  br i1 %do_jac, label %jac_store, label %jac_zero_c

jac_zero_c:
  %bad_p2_only = and i1 %valid_p, true
  %c_badp2 = select i1 %huber_j, float 20.0, float 8.0
  %c_add_z = select i1 %valid_p, float %c_badp2, float 0.0
  %pf_lcb = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %tj_v
  %lc0_b0 = load float, ptr addrspace(3) %pf_lcb, align 4
  %lc0_bad = fadd float %lc0_b0, %c_add_z
  store float %lc0_bad, ptr addrspace(3) %pf_lcb, align 4
  br label %jzloop
jzloop:
  %jzi = phi i32 [ 0, %jac_zero_c ], [ %jzin, %jzloop ]
  %jzo = add i32 %jb, %jzi
  %pjz = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %jzo
  store float 0.0, ptr addrspace(3) %pjz, align 4
  %jzin = add i32 %jzi, 1
  %jzmore = icmp ult i32 %jzin, 14
  br i1 %jzmore, label %jzloop, label %sync_jac

jac_store:
  %tj_s = call i32 @vbar(i32 %tid)
  %jb_s = shl i32 %tj_s, 4
  %pctl2_js = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 2
  %bt_js = load i32, ptr addrspace(3) %pctl2_js, align 4
  %bt64_js = shl i32 %bt_js, 6
  %pir_s2 = add i32 %bt64_js, %tj_s
  %npts_js = call i32 @ld_ctl(i32 7)
  %gt128_js = icmp ugt i32 %npts_js, 128
  %pmul_js = mul i32 %pir_s2, %npts_js
  %psub_js = lshr i32 %pmul_js, 7
  %pi_s2 = select i1 %gt128_js, i32 %psub_js, i32 %pir_s2
  %iP2 = call float @llvm.amdgcn.rcp.f32(float %P2)
  %jrxp_s = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %pi_s2
  %jryp_s = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %pi_s2
  %jrhp_s = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %pi_s2
  %jrx_s = load float, ptr addrspace(3) %jrxp_s, align 4
  %jry_s = load float, ptr addrspace(3) %jryp_s, align 4
  %jrh_s = load float, ptr addrspace(3) %jrhp_s, align 4

  %cr0 = call float @ld_cur(i32 0)
  %cr1 = call float @ld_cur(i32 1)
  %cr2 = call float @ld_cur(i32 2)
  %ct0_c = call float @ld_cur(i32 9)
  %rrx0 = fmul float %cr0, %jrx_s
  %rrx1 = fmul float %cr1, %jry_s
  %rrxs = fadd float %rrx0, %rrx1
  %Rr0 = fadd float %rrxs, %cr2
  %rt0 = fmul float %jrh_s, %ct0_c
  %P0 = fadd float %Rr0, %rt0
  %jqx = fmul float %P0, %iP2
  call void @st_j(i32 %jb, i32 15, float %Rr0)

  %cr3 = call float @ld_cur(i32 3)
  %cr4 = call float @ld_cur(i32 4)
  %cr5 = call float @ld_cur(i32 5)
  %ct1_c = call float @ld_cur(i32 10)
  %rry0 = fmul float %cr3, %jrx_s
  %rry1 = fmul float %cr4, %jry_s
  %rrys = fadd float %rry0, %rry1
  %Rr1 = fadd float %rrys, %cr5
  %rt1 = fmul float %jrh_s, %ct1_c
  %P1 = fadd float %Rr1, %rt1
  %jqy = fmul float %P1, %iP2

  %fx_j = call float @fbar(float %fx)
  %fy_j = call float @fbar(float %fy)
  %sx_j = fmul float %fx_j, 960.0
  %sy_j = fmul float %fy_j, 540.0
  %jdx = fsub float %jqx, %jrx_s
  %jdy = fsub float %jry_s, %jqy
  %juh = fmul float %jdx, %sx_j
  %jvh = fmul float %jdy, %sy_j
  %jup = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %pi_s2
  %jvp = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %pi_s2
  %ju = load float, ptr addrspace(3) %jup, align 4
  %jv = load float, ptr addrspace(3) %jvp, align 4
  %ru = fsub float %juh, %ju
  %rv = fsub float %jvh, %jv
  %ru2 = fmul float %ru, %ru
  %rv2 = fmul float %rv, %rv
  %re2 = fadd float %ru2, %rv2
  %ju2_m = fmul float %ju, %ju
  %jv2_m = fmul float %jv, %jv
  %juv2 = fadd float %ju2_m, %jv2_m
  %jmag = call float @fast_sqrt(float %juv2)

  %re = call float @fast_sqrt(float %re2)
  %kh0_j = fmul float %jmag, 0x3F9EB851E0000000
  %kh_j = fadd float 2.0, %kh0_j
  %in_hub = fcmp ole float %re, %kh_j
  %ire = call float @llvm.amdgcn.rcp.f32(float %re)
  %hw0 = fmul float %kh_j, %ire
  %sw_h0 = call float @fast_sqrt(float %hw0)
  %sw_hub = select i1 %in_hub, float 1.0, float %sw_h0

  %ct0_j = fmul float %jmag, 0x3FAEB851E0000000
  %ct_j = fadd float 4.0, %ct0_j
  %ct2_j = fmul float %ct_j, %ct_j
  %in_tuk = fcmp olt float %re2, %ct2_j
  %ict2_j = call float @llvm.amdgcn.rcp.f32(float %ct2_j)
  %utk = fmul float %re2, %ict2_j
  %qtk = fsub float 1.0, %utk
  %sw_tuk = select i1 %in_tuk, float %qtk, float 0.0

  %sw_w = select i1 %huber_j, float %sw_hub, float %sw_tuk
  %pt_cost = call float @robust_cost(float %re2, float %jmag, i1 %huber_j)
  %pf_lcok = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %tj_v
  %lc0_o0 = load float, ptr addrspace(3) %pf_lcok, align 4
  %lc0_ok = fadd float %lc0_o0, %pt_cost
  store float %lc0_ok, ptr addrspace(3) %pf_lcok, align 4

  %nru = fsub float 0.0, %ru
  %wru = fmul float %sw_w, %nru
  call void @st_j(i32 %jb, i32 12, float %wru)
  %nrv = fsub float 0.0, %rv
  %wrv = fmul float %sw_w, %nrv
  call void @st_j(i32 %jb, i32 13, float %wrv)

  %jrh = load float, ptr addrspace(3) %jrhp_s, align 4

  %ksx = fmul float %sx_j, %iP2
  %w_ksx = fmul float %sw_w, %ksx
  %jqx_r1 = fmul float %jqx, %Rr1
  %ju0_r = fsub float 0.0, %jqx_r1
  %ju0 = fmul float %w_ksx, %ju0_r
  call void @st_j(i32 %jb, i32 0, float %ju0)

  %Rr0_l = call float @ld_j(i32 %jb, i32 15)
  %Rr2_l = call float @ld_j(i32 %jb, i32 14)
  %nRr0 = fsub float 0.0, %Rr0_l
  %jqx_nr0 = fmul float %jqx, %nRr0
  %ju1_r = fsub float %Rr2_l, %jqx_nr0
  %ju1 = fmul float %w_ksx, %ju1_r
  call void @st_j(i32 %jb, i32 1, float %ju1)

  %nRr1 = fsub float 0.0, %Rr1
  %ju2 = fmul float %w_ksx, %nRr1
  call void @st_j(i32 %jb, i32 2, float %ju2)

  %ju3 = fmul float %w_ksx, %jrh
  call void @st_j(i32 %jb, i32 3, float %ju3)
  call void @st_j(i32 %jb, i32 4, float 0.0)

  %jqx_rh = fmul float %jqx, %jrh
  %ju5_r = fsub float 0.0, %jqx_rh
  %ju5 = fmul float %w_ksx, %ju5_r
  call void @st_j(i32 %jb, i32 5, float %ju5)

  %ksy = fmul float %sy_j, %iP2
  %nw_ksy = fsub float 0.0, %ksy
  %w_nksy = fmul float %sw_w, %nw_ksy
  %nRr2 = fsub float 0.0, %Rr2_l
  %jqy_r1 = fmul float %jqy, %Rr1
  %jv0_r = fsub float %nRr2, %jqy_r1
  %jv0 = fmul float %w_nksy, %jv0_r
  call void @st_j(i32 %jb, i32 6, float %jv0)

  %jqy_nr0 = fmul float %jqy, %nRr0
  %jv1_r = fsub float 0.0, %jqy_nr0
  %jv1 = fmul float %w_nksy, %jv1_r
  call void @st_j(i32 %jb, i32 7, float %jv1)

  %jv2 = fmul float %w_nksy, %Rr0_l
  call void @st_j(i32 %jb, i32 8, float %jv2)
  call void @st_j(i32 %jb, i32 9, float 0.0)

  %jv4 = fmul float %w_nksy, %jrh
  call void @st_j(i32 %jb, i32 10, float %jv4)

  %jqy_rh = fmul float %jqy, %jrh
  %jv5_r = fsub float 0.0, %jqy_rh
  %jv5 = fmul float %w_nksy, %jv5_r
  call void @st_j(i32 %jb, i32 11, float %jv5)
  br label %sync_jac

sync_jac:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  ; 2x faster parallel 54-lane Hessian accumulation (lanes 0..26 sum k=0..31, lanes 32..58 sum k=32..63!) using @s_R[0..63] so @s_f[0..63] keeps lc0!
  %t_ac = call i32 @vbar(i32 %tid)
  %half_id = lshr i32 %t_ac, 5
  %rem32 = and i32 %t_ac, 31
  %in27_h = icmp ult i32 %rem32, 27
  br i1 %in27_h, label %acc27, label %acc_sync1
acc27:
  %ta_v = call i32 @vbar(i32 %rem32)
  %is_h = icmp ult i32 %ta_v, 21
  %ht_idx = select i1 %is_h, i32 %ta_v, i32 0
  %ha = call i32 @get_ha(i32 %ht_idx)
  %hb = call i32 @get_hb(i32 %ht_idx)
  %ga = sub i32 %ta_v, 21
  %ca_idx = select i1 %is_h, i32 %ha, i32 %ga
  %cb_idx = select i1 %is_h, i32 %hb, i32 12
  %ca_v = add i32 %ca_idx, 6
  %cb_v = select i1 %is_h, i32 6, i32 1
  %cb_v2 = add i32 %cb_idx, %cb_v
  %k_start = shl i32 %half_id, 5
  %k_end = add i32 %k_start, 32
  br label %k32_loop
k32_loop:
  %kk = phi i32 [ %k_start, %acc27 ], [ %kkn, %k32_loop ]
  %hgs = phi float [ 0.0, %acc27 ], [ %hgsn, %k32_loop ]
  %kk16 = shl i32 %kk, 4
  %ou_a = add i32 %kk16, %ca_idx
  %ou_b = add i32 %kk16, %cb_idx
  %ov_a = add i32 %kk16, %ca_v
  %ov_b = add i32 %kk16, %cb_v2
  %pua = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ou_a
  %pub = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ou_b
  %pva = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ov_a
  %pvb = getelementptr [1024 x float], ptr addrspace(3) @s_jac, i32 0, i32 %ov_b
  %vua = load float, ptr addrspace(3) %pua, align 4
  %vub = load float, ptr addrspace(3) %pub, align 4
  %vva = load float, ptr addrspace(3) %pva, align 4
  %vvb = load float, ptr addrspace(3) %pvb, align 4
  %pu_ab = fmul float %vua, %vub
  %pv_ab = fmul float %vva, %vvb
  %p_ab = fadd float %pu_ab, %pv_ab
  %hgsn = fadd float %hgs, %p_ab
  %kkn = add i32 %kk, 1
  %kkmore = icmp ult i32 %kkn, %k_end
  br i1 %kkmore, label %k32_loop, label %acc27_tmp
acc27_tmp:
  %t_at = call i32 @vbar(i32 %tid)
  %t_at64 = add i32 %t_at, 64
  %pf_ht = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %t_at64
  store float %hgsn, ptr addrspace(3) %pf_ht, align 4
  br label %acc_sync1

acc_sync1:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %t_af = call i32 @vbar(i32 %tid)
  %in27_fin = icmp ult i32 %t_af, 27
  br i1 %in27_fin, label %acc27_fin, label %batch_end
acc27_fin:
  %t_af64 = add i32 %t_af, 64
  %pf_h0 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %t_af64
  %tid_p96 = add i32 %t_af, 96
  %pf_h1 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %tid_p96
  %phgt = getelementptr [32 x float], ptr addrspace(3) @s_Hg, i32 0, i32 %t_af
  %vh0 = load float, ptr addrspace(3) %pf_h0, align 4
  %vh1 = load float, ptr addrspace(3) %pf_h1, align 4
  %vhg_old = load float, ptr addrspace(3) %phgt, align 4
  %vh01 = fadd float %vh0, %vh1
  %vhg_new = fadd float %vhg_old, %vh01
  store float %vhg_new, ptr addrspace(3) %phgt, align 4
  br label %batch_end

batch_end:
  %is0_bn = icmp eq i32 %tid, 0
  br i1 %is0_bn, label %inc_bt, label %sync_bn
inc_bt:
  %pctl2_bi = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 2
  %bt_o = load i32, ptr addrspace(3) %pctl2_bi, align 4
  %bt_n = add i32 %bt_o, 1
  store i32 %bt_n, ptr addrspace(3) %pctl2_bi, align 4
  br label %sync_bn
sync_bn:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %pctl2_bc = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 2
  %btn = load i32, ptr addrspace(3) %pctl2_bc, align 4
  %npts_bc = call i32 @ld_ctl(i32 7)
  %nirls_bc = call i32 @llvm.umin.i32(i32 %npts_bc, i32 128)
  %btn64 = shl i32 %btn, 6
  %btmore = icmp ult i32 %btn64, %nirls_bc
  br i1 %btmore, label %batch_loop, label %cost0_red

cost0_red:
  %t_c0r = call i32 @vbar(i32 %tid)
  %pf_c0r = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_c0r
  %lc0_fin = load float, ptr addrspace(3) %pf_c0r, align 4
  %c0sn = call float @reduce64_sumf(i32 %tid, float %lc0_fin)
  %pctl3_r = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 3
  %phr_v = load i32, ptr addrspace(3) %pctl3_r, align 4
  %is6_ph = icmp ne i32 %phr_v, 0
  %dim = select i1 %is6_ph, i32 6, i32 3
  %pctl4_r = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 4
  %it_r = load i32, ptr addrspace(3) %pctl4_r, align 4
  %huber = icmp eq i32 %it_r, 0
  %is0_c0 = icmp eq i32 %tid, 0
  br i1 %is0_c0, label %c0_fin, label %sync_c0
c0_fin:
  %ct0_0 = call float @ld_cur(i32 9)
  %ct1_0 = call float @ld_cur(i32 10)
  %ct2_0 = call float @ld_cur(i32 11)
  %tt0 = fmul float %ct0_0, %ct0_0
  %tt1 = fmul float %ct1_0, %ct1_0
  %tt2 = fmul float %ct2_0, %ct2_0
  %tts0 = fadd float %tt0, %tt1
  %ttn2 = fadd float %tts0, %tt2
  %treg0 = fmul float %ttn2, 0x3F947AE140000000
  %treg0_s = select i1 %is6_ph, float %treg0, float 0.0
  %cost0_tot = fadd float %c0sn, %treg0_s
  %pcf5_0 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 5
  store float %cost0_tot, ptr addrspace(3) %pcf5_0, align 4
  br label %sync_c0

sync_c0:
  %is0_tr0 = icmp eq i32 %tid, 0
  br i1 %is0_tr0, label %st_tr0, label %sync_tr0
st_tr0:
  %pctl2_tr0 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 2
  store i32 0, ptr addrspace(3) %pctl2_tr0, align 4
  br label %sync_tr0
sync_tr0:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  br label %lm_trial
lm_trial:
  ; Wave-parallel matrix fill + Gauss-Jordan solve_wave across all 64 lanes!
  %t_lm = call i32 @vbar(i32 %tid)
  %phr_ds = call i32 @ld_ctl(i32 3)
  %is6_ds = icmp ne i32 %phr_ds, 0
  %dim_ds = select i1 %is6_ds, i32 6, i32 3
  %pcf4_l = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  %lam_cur = load float, ptr addrspace(3) %pcf4_l, align 4
  %in48_z = icmp ult i32 %t_lm, 48
  br i1 %in48_z, label %zm_par, label %zm_sync
zm_par:
  call void @st_mat(i32 %t_lm, float 0.0)
  br label %zm_sync
zm_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %t_fh = call i32 @vbar(i32 %tid)
  %in21_fh = icmp ult i32 %t_fh, 21
  br i1 %in21_fh, label %fh_par, label %fh_chk_g
fh_par:
  %fa = call i32 @get_ha(i32 %t_fh)
  %fb = call i32 @get_hb(i32 %t_fh)
  %fb_in = icmp ult i32 %fb, %dim_ds
  br i1 %fb_in, label %fh_st, label %fh_sync
fh_st:
  %phgf = getelementptr [32 x float], ptr addrspace(3) @s_Hg, i32 0, i32 %t_fh
  %hv = load float, ptr addrspace(3) %phgf, align 4
  %is_dg = icmp eq i32 %fa, %fb
  %is_tr = icmp uge i32 %fa, 3
  %prior_d = select i1 %is_tr, float 0x3FA47AE140000000, float 0.0
  %hv_pr = fadd float %hv, %prior_d
  %lm_sc = fmul float %hv_pr, %lam_cur
  %lm_add = fadd float %lm_sc, 0x3F1A36E2E0000000
  %hvd = fadd float %hv_pr, %lm_add
  %hvf = select i1 %is_dg, float %hvd, float %hv
  %fa7 = mul i32 %fa, 7
  %mab = add i32 %fa7, %fb
  %fb7 = mul i32 %fb, 7
  %mba = add i32 %fb7, %fa
  call void @st_mat(i32 %mab, float %hvf)
  call void @st_mat(i32 %mba, float %hvf)
  br label %fh_sync

fh_chk_g:
  %fgi = sub i32 %t_fh, 32
  %in_fg = icmp ult i32 %fgi, %dim_ds
  br i1 %in_fg, label %fg_par, label %fh_sync
fg_par:
  %hg_gi = add i32 21, %fgi
  %phgg = getelementptr [32 x float], ptr addrspace(3) @s_Hg, i32 0, i32 %hg_gi
  %gv0 = load float, ptr addrspace(3) %phgg, align 4
  %is_trg = icmp uge i32 %fgi, 3
  %tc_idx = add i32 6, %fgi
  %tc_val = call float @ld_cur(i32 %tc_idx)
  %gpr_sub = fmul float %tc_val, 0x3FA47AE140000000
  %gv_tr = fsub float %gv0, %gpr_sub
  %gv = select i1 %is_trg, float %gv_tr, float %gv0
  %fgi7 = mul i32 %fgi, 7
  %mrhs = add i32 %fgi7, %dim_ds
  call void @st_mat(i32 %mrhs, float %gv)
  br label %fh_sync

fh_sync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %slv_ok = call i1 @solve_wave(i32 %tid, i32 %dim_ds)
  %t_ps = call i32 @vbar(i32 %tid)
  %is0_lm = icmp eq i32 %t_ps, 0
  br i1 %is0_lm, label %post_slv0, label %sync_cand
post_slv0:
  br i1 %slv_ok, label %build_cand, label %slv_fail

slv_fail:
  %lam_f8 = fmul float %lam_cur, 8.0
  store float %lam_f8, ptr addrspace(3) %pcf4_l, align 4
  call void @st_ctl(i32 5, i32 0)
  %tr_sf = call i32 @ld_ctl(i32 2)
  %tr_sfn = add i32 %tr_sf, 1
  call void @st_ctl(i32 2, i32 %tr_sfn)
  br label %sync_cand

build_cand:
  %pmat0 = getelementptr [48 x float], ptr addrspace(3) @s_mat, i32 0, i32 0
  %dw0 = call float @ld_mat(i32 42)
  %dw1 = call float @ld_mat(i32 43)
  %dw2 = call float @ld_mat(i32 44)
  call void @rodrigues_to_lds(float %dw0, float %dw1, float %dw2, ptr addrspace(3) %pmat0)
  br label %rmul_loop
rmul_loop:
  %rmi = phi i32 [ 0, %build_cand ], [ %rmin, %rmul_loop ]
  %rmr = phi i32 [ 0, %build_cand ], [ %rmrn, %rmul_loop ]
  %rmc = phi i32 [ 0, %build_cand ], [ %rmcn, %rmul_loop ]
  %rmr3 = mul i32 %rmr, 3
  %rmr3_1 = add i32 %rmr3, 1
  %rmr3_2 = add i32 %rmr3, 2
  %dr_0 = call float @ld_mat(i32 %rmr3)
  %dr_1 = call float @ld_mat(i32 %rmr3_1)
  %dr_2 = call float @ld_mat(i32 %rmr3_2)
  %rc_3 = add i32 %rmc, 3
  %rc_6 = add i32 %rmc, 6
  %or_0 = call float @ld_cur(i32 %rmc)
  %or_1 = call float @ld_cur(i32 %rc_3)
  %or_2 = call float @ld_cur(i32 %rc_6)
  %mp0 = fmul float %dr_0, %or_0
  %mp1 = fmul float %dr_1, %or_1
  %mp2 = fmul float %dr_2, %or_2
  %mps = fadd float %mp0, %mp1
  %mpr = fadd float %mps, %mp2
  call void @st_cand(i32 %rmi, float %mpr)
  %rmc1 = add i32 %rmc, 1
  %rmcw = icmp uge i32 %rmc1, 3
  %rmcn = select i1 %rmcw, i32 0, i32 %rmc1
  %rmr1 = add i32 %rmr, 1
  %rmrn = select i1 %rmcw, i32 %rmr1, i32 %rmr
  %rmin = add i32 %rmi, 1
  %rmmore = icmp ult i32 %rmin, 9
  br i1 %rmmore, label %rmul_loop, label %cand_t

cand_t:
  %pctl3_ct = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 3
  %phr_ct = load i32, ptr addrspace(3) %pctl3_ct, align 4
  %is6_ct = icmp ne i32 %phr_ct, 0
  br label %ct_loop
ct_loop:
  %cti = phi i32 [ 0, %cand_t ], [ %ctin, %ct_loop ]
  %ct_m = add i32 45, %cti
  %ct_c = add i32 9, %cti
  %dtv = call float @ld_mat(i32 %ct_m)
  %otv = call float @ld_cur(i32 %ct_c)
  %ntv0 = fadd float %otv, %dtv
  %ntv = select i1 %is6_ct, float %ntv0, float 0.0
  call void @st_cand(i32 %ct_c, float %ntv)
  %ctin = add i32 %cti, 1
  %ctmore = icmp ult i32 %ctin, 3
  br i1 %ctmore, label %ct_loop, label %cand_rdy
cand_rdy:
  %pctl5_t = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 5
  store i32 1, ptr addrspace(3) %pctl5_t, align 4
  br label %sync_cand

sync_cand:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %pctl5_r = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 5
  %cand_ok = load i32, ptr addrspace(3) %pctl5_r, align 4
  %cok_b = icmp ne i32 %cand_ok, 0
  br i1 %cok_b, label %eval_cand_init, label %cand_rejected

cand_rejected:
  %is0_cr = icmp eq i32 %tid, 0
  br i1 %is0_cr, label %mark_rej, label %sync_lm_dec
mark_rej:
  %pctl6_rj = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 6
  store i32 0, ptr addrspace(3) %pctl6_rj, align 4
  br label %sync_lm_dec

eval_cand_init:
  %npts_c = call i32 @ld_ctl(i32 7)
  %gt128_c = icmp ugt i32 %npts_c, 128
  %nirls_c = select i1 %gt128_c, i32 128, i32 %npts_c
  %it_ec = call i32 @ld_ctl(i32 4)
  %huber_ec = icmp eq i32 %it_ec, 0
  %fx_ec = call float @fbar(float %fx)
  %fy_ec = call float @fbar(float %fy)
  %sx_c = fmul float %fx_ec, 960.0
  %sy_c = fmul float %fy_ec, 540.0
  br label %ec_loop
ec_loop:
  %ecb = phi i32 [ 0, %eval_cand_init ], [ %ecbn, %ec_next ]
  %lc1 = phi float [ 0.0, %eval_cand_init ], [ %lc1_nx, %ec_next ]
  %tec = call i32 @vbar(i32 %tid)
  %ecb64 = shl i32 %ecb, 6
  %cpir_g = add i32 %ecb64, %tec
  %cin_b = icmp ult i32 %cpir_g, %nirls_c
  %cpmul = mul i32 %cpir_g, %npts_c
  %cpsub = lshr i32 %cpmul, 7
  %cpi_g = select i1 %gt128_c, i32 %cpsub, i32 %cpir_g
  br i1 %cin_b, label %ec_pt, label %ec_next

ec_pt:
  %crxp = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %cpi_g
  %cryp = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %cpi_g
  %crhp = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %cpi_g
  %crx = load float, ptr addrspace(3) %crxp, align 4
  %cry = load float, ptr addrspace(3) %cryp, align 4
  %crh = load float, ptr addrspace(3) %crhp, align 4
  %nr6 = call float @ld_cand(i32 6)
  %nr7 = call float @ld_cand(i32 7)
  %nr8 = call float @ld_cand(i32 8)
  %nt2 = call float @ld_cand(i32 11)
  %cz0 = fmul float %nr6, %crx
  %cz1 = fmul float %nr7, %cry
  %czt = fmul float %crh, %nt2
  %czs0 = fadd float %cz0, %cz1
  %czs1 = fadd float %nr8, %czt
  %cP2 = fadd float %czs0, %czs1
  %cpok = fcmp ogt float %cP2, 0x3F50624DE0000000
  %ciP2 = call float @llvm.amdgcn.rcp.f32(float %cP2)

  %nr0_c = call float @ld_cand(i32 0)
  %nr1_c = call float @ld_cand(i32 1)
  %nr2_c = call float @ld_cand(i32 2)
  %nt0 = call float @ld_cand(i32 9)
  %cx0 = fmul float %nr0_c, %crx
  %cx1 = fmul float %nr1_c, %cry
  %cxt = fmul float %crh, %nt0
  %cxs0 = fadd float %cx0, %cx1
  %cxs1 = fadd float %nr2_c, %cxt
  %cP0 = fadd float %cxs0, %cxs1
  %cqx = fmul float %cP0, %ciP2
  %cdx = fsub float %cqx, %crx
  %cuh = fmul float %cdx, %sx_c

  %nr3_c = call float @ld_cand(i32 3)
  %nr4_c = call float @ld_cand(i32 4)
  %nr5_c = call float @ld_cand(i32 5)
  %nt1 = call float @ld_cand(i32 10)
  %cy0 = fmul float %nr3_c, %crx
  %cy1 = fmul float %nr4_c, %cry
  %cyt = fmul float %crh, %nt1
  %cys0 = fadd float %cy0, %cy1
  %cys1 = fadd float %nr5_c, %cyt
  %cP1 = fadd float %cys0, %cys1
  %cqy = fmul float %cP1, %ciP2
  %cdy = fsub float %cry, %cqy
  %cvh = fmul float %cdy, %sy_c

  %cup = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %cpi_g
  %cvp = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %cpi_g
  %cu = load float, ptr addrspace(3) %cup, align 4
  %cv = load float, ptr addrspace(3) %cvp, align 4
  %cru = fsub float %cuh, %cu
  %crv = fsub float %cvh, %cv
  %cru2 = fmul float %cru, %cru
  %crv2 = fmul float %crv, %crv
  %cre2 = fadd float %cru2, %crv2
  %cu2 = fmul float %cu, %cu
  %cv2 = fmul float %cv, %cv
  %cuv2 = fadd float %cu2, %cv2
  %cmag = call float @fast_sqrt(float %cuv2)
  %cc_ok = call float @robust_cost(float %cre2, float %cmag, i1 %huber_ec)
  %cc_bd = select i1 %huber_ec, float 20.0, float 8.0
  %cc_pt = select i1 %cpok, float %cc_ok, float %cc_bd
  %lc1_add = fadd float %lc1, %cc_pt
  br label %ec_next

ec_next:
  %lc1_nx = phi float [ %lc1, %ec_loop ], [ %lc1_add, %ec_pt ]
  %ecbn = add i32 %ecb, 1
  %ecbn64 = shl i32 %ecbn, 6
  %ecbmore = icmp ult i32 %ecbn64, %nirls_c
  br i1 %ecbmore, label %ec_loop, label %cost1_red

cost1_red:
  %c1sn = call float @reduce64_sumf(i32 %tid, float %lc1_nx)
  %is0_c1 = icmp eq i32 %tid, 0
  br i1 %is0_c1, label %c1_decide, label %sync_lm_dec
c1_decide:
  %pctl3_c1 = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 3
  %phr_c1 = load i32, ptr addrspace(3) %pctl3_c1, align 4
  %is6_c1 = icmp ne i32 %phr_c1, 0
  %nt0_d = call float @ld_cand(i32 9)
  %nt1_d = call float @ld_cand(i32 10)
  %nt2_d = call float @ld_cand(i32 11)
  %ntt0 = fmul float %nt0_d, %nt0_d
  %ntt1 = fmul float %nt1_d, %nt1_d
  %ntt2 = fmul float %nt2_d, %nt2_d
  %ntts = fadd float %ntt0, %ntt1
  %nttn2 = fadd float %ntts, %ntt2
  %treg1 = fmul float %nttn2, 0x3F947AE140000000
  %treg1_s = select i1 %is6_c1, float %treg1, float 0.0
  %cost1_tot = fadd float %c1sn, %treg1_s

  %pcf5_r = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 5
  %cost0_v = load float, ptr addrspace(3) %pcf5_r, align 4
  %cost0_tol = fadd float %cost0_v, 0x3EE4F8B580000000
  %accept = fcmp ole float %cost1_tot, %cost0_tol
  %pcf4_d = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  %lam_d = load float, ptr addrspace(3) %pcf4_d, align 4
  br i1 %accept, label %do_accept, label %do_reject

do_accept:
  br label %acc_cp
acc_cp:
  %aci = phi i32 [ 0, %do_accept ], [ %acin, %acc_cp ]
  %vcnd = call float @ld_cand(i32 %aci)
  call void @st_cur(i32 %aci, float %vcnd)
  %acin = add i32 %aci, 1
  %acmore = icmp ult i32 %acin, 12
  br i1 %acmore, label %acc_cp, label %acc_lam
acc_lam:
  %lam_dn0 = fmul float %lam_d, 0x3FD3333340000000
  %lam_dn = call float @llvm.maxnum.f32(float %lam_dn0, float 0x3EE4F8B580000000)
  store float %lam_dn, ptr addrspace(3) %pcf4_d, align 4
  %it_ac = call i32 @ld_ctl(i32 4)
  %phr_ac = call i32 @ld_ctl(i32 3)
  %is6_ac = icmp ne i32 %phr_ac, 0
  %dw0_a = call float @ld_mat(i32 42)
  %dw1_a = call float @ld_mat(i32 43)
  %dw2_a = call float @ld_mat(i32 44)
  %dw0_2 = fmul float %dw0_a, %dw0_a
  %dw1_2 = fmul float %dw1_a, %dw1_a
  %dw2_2 = fmul float %dw2_a, %dw2_a
  %dws01 = fadd float %dw0_2, %dw1_2
  %dws   = fadd float %dws01, %dw2_2
  %dt0_a = call float @ld_mat(i32 45)
  %dt1_a = call float @ld_mat(i32 46)
  %dt2_a = call float @ld_mat(i32 47)
  %dt0_2 = fmul float %dt0_a, %dt0_a
  %dt1_2 = fmul float %dt1_a, %dt1_a
  %dt2_2 = fmul float %dt2_a, %dt2_a
  %dts01 = fadd float %dt0_2, %dt1_2
  %dts0  = fadd float %dts01, %dt2_2
  %dts   = select i1 %is6_ac, float %dts0, float 0.0
  %in_tuk_ac = icmp uge i32 %it_ac, 1
  %w_conv = fcmp olt float %dws, 0x3E40000000000000
  %t_conv = fcmp olt float %dts, 0x3E80000000000000
  %wt_conv = and i1 %w_conv, %t_conv
  %is_conv = and i1 %in_tuk_ac, %wt_conv
  %acc_code = select i1 %is_conv, i32 2, i32 1
  %pctl6_ok = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 6
  store i32 %acc_code, ptr addrspace(3) %pctl6_ok, align 4
  br label %sync_lm_dec

do_reject:
  %lam_up = fmul float %lam_d, 8.0
  store float %lam_up, ptr addrspace(3) %pcf4_d, align 4
  call void @st_ctl(i32 6, i32 0)
  %tr_old = call i32 @ld_ctl(i32 2)
  %tr_new = add i32 %tr_old, 1
  call void @st_ctl(i32 2, i32 %tr_new)
  br label %sync_lm_dec

sync_lm_dec:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %pctl6_r = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 6
  %acc_v = load i32, ptr addrspace(3) %pctl6_r, align 4
  %lm_stop = icmp ne i32 %acc_v, 0
  br i1 %lm_stop, label %sync_gn, label %lm_next
lm_next:
  %pctl2_trc = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 2
  %trn = load i32, ptr addrspace(3) %pctl2_trc, align 4
  %trmore = icmp ult i32 %trn, 2
  br i1 %trmore, label %lm_trial, label %sync_gn

sync_gn:
  %is0_itn = icmp eq i32 %tid, 0
  br i1 %is0_itn, label %inc_it, label %sync_gn2
inc_it:
  %pctl4_iti = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 4
  %it_old = load i32, ptr addrspace(3) %pctl4_iti, align 4
  %max_it_i = call i32 @ld_ctl(i32 1)
  %it_p1 = add i32 %it_old, 1
  %conv_hit = icmp eq i32 %acc_v, 2
  %it_new = select i1 %conv_hit, i32 %max_it_i, i32 %it_p1
  store i32 %it_new, ptr addrspace(3) %pctl4_iti, align 4
  br label %sync_gn2
sync_gn2:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %pctl4_itc = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 4
  %itn = load i32, ptr addrspace(3) %pctl4_itc, align 4
  %max_it_c = call i32 @ld_ctl(i32 1)
  %itmore = icmp ult i32 %itn, %max_it_c
  br i1 %itmore, label %gn_iter, label %phase_done

phase_done:
  %pctl3_pd = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 3
  %phr_pd = load i32, ptr addrspace(3) %pctl3_pd, align 4
  %is_ph0 = icmp eq i32 %phr_pd, 0
  br i1 %is_ph0, label %save_3dof, label %chk_ph1_6

chk_ph1_6:
  %is_ph1 = icmp eq i32 %phr_pd, 1
  br i1 %is_ph1, label %after_ref3_6, label %final_eval

save_3dof:
  ; Save 3-DoF refined pose in @s_r3[0..11], copy @s_b6[0..11] -> @s_R[0..11] and @s_r3[0..11] -> @s_R[12..23],
  ; score both in parallel to see if DLT6 is competitive (< sc_ref3 * 1.15), and ALWAYS refine @s_r3 in 6-DoF first (phr=1)!
  %t_s3 = call i32 @vbar(i32 %tid)
  %in12_s3 = icmp ult i32 %t_s3, 12
  br i1 %in12_s3, label %do_save3_par, label %chk_z23
do_save3_par:
  %vs3 = call float @ld_cur(i32 %t_s3)
  %ps3d_s = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 %t_s3
  %pb6_ld = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %t_s3
  %vb6_s  = load float, ptr addrspace(3) %pb6_ld, align 4
  %pr0_s  = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %t_s3
  %s3i_p12 = add i32 %t_s3, 12
  %pr12_3 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %s3i_p12
  store float %vs3,   ptr addrspace(3) %ps3d_s, align 4
  store float %vb6_s, ptr addrspace(3) %pr0_s,  align 4
  store float %vs3,   ptr addrspace(3) %pr12_3, align 4
  br label %sync_s3
chk_z23:
  %is20 = icmp eq i32 %t_s3, 20
  %is32 = icmp eq i32 %t_s3, 32
  %is2032 = or i1 %is20, %is32
  br i1 %is2032, label %z_slot23, label %sync_s3
z_slot23:
  %off_z23 = add i32 %t_s3, 12
  %prz8 = getelementptr [256 x float], ptr addrspace(3) @s_R, i32 0, i32 %off_z23
  store float 0.0, ptr addrspace(3) %prz8, align 4
  br label %sync_s3

sync_s3:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  call void @score4_hyps_parallel(i32 %tid, float %fx, float %fy)
  %is0_cs6 = icmp eq i32 %tid, 0
  br i1 %is0_cs6, label %rst_lam6_p1, label %seed6_ready
rst_lam6_p1:
  ; Keep @s_cur = refined @s_r3 as seed for phr=1 (6-DoF from R3), or seed from warm @s_b6 when warm_fast==1 and @s_b6 <= @s_r3*1.05
  %pcf0_s6 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 0
  %pcf1_s6 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 1
  %sc_dlt6 = load float, ptr addrspace(3) %pcf0_s6, align 4
  %sc_ref3 = load float, ptr addrspace(3) %pcf1_s6, align 4
  %wf_flag = call i32 @ld_ctl(i32 0)
  %is_wf1  = icmp ne i32 %wf_flag, 0
  %sc_r3_115 = fmul float %sc_ref3, 0x3FF2666660000000
  %sc_thr = call float @llvm.minnum.f32(float %sc_r3_115, float 0x3FEFAE1480000000)
  %try_dlt0 = fcmp olt float %sc_dlt6, %sc_thr
  %try_dlt  = select i1 %is_wf1, i1 false, i1 %try_dlt0
  %try_f   = select i1 %try_dlt, float 1.0, float 0.0
  %pcf2_tr = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 2
  store float %try_f, ptr addrspace(3) %pcf2_tr, align 4
  %pcf4_r6 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  store float 0x3F50624DE0000000, ptr addrspace(3) %pcf4_r6, align 4
  call void @st_ctl(i32 3, i32 1)
  call void @st_ctl(i32 4, i32 0)
  br i1 %is_wf1, label %wf_seed_p1, label %seed6_ready

wf_seed_p1:
  call void @st_ctl(i32 1, i32 2)
  %sc_r3_105 = fmul float %sc_ref3, 0x3FF0CCCCC0000000
  %take_wb6 = fcmp ole float %sc_dlt6, %sc_r3_105
  br i1 %take_wb6, label %wf_cp_b6, label %seed6_ready
wf_cp_b6:
  br label %wf_cp_l
wf_cp_l:
  %wfci = phi i32 [ 0, %wf_cp_b6 ], [ %wfcin, %wf_cp_l ]
  %pwfb = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %wfci
  %vwfb = load float, ptr addrspace(3) %pwfb, align 4
  call void @st_cur(i32 %wfci, float %vwfb)
  %wfcin = add i32 %wfci, 1
  %mwfc = icmp ult i32 %wfcin, 12
  br i1 %mwfc, label %wf_cp_l, label %seed6_ready

after_ref3_6:
  ; Completed phr=1 (6-DoF refined from R3 -> currently in @s_cur). Check if DLT6 was competitive:
  %pcf2_ck = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 2
  %try_v   = load float, ptr addrspace(3) %pcf2_ck, align 4
  %do_dlt6 = fcmp ogt float %try_v, 0.5
  br i1 %do_dlt6, label %prep_dlt6_irls, label %final_eval

prep_dlt6_irls:
  ; Swap @s_cur (6-DoF from R3) <-> @s_b6 (DLT6 seed), so @s_b6 holds 6-DoF-from-R3 and @s_cur gets DLT6 for phr=2!
  %t_sw6 = call i32 @vbar(i32 %tid)
  %in12_sw = icmp ult i32 %t_sw6, 12
  br i1 %in12_sw, label %sw6_do, label %sw6_ctl
sw6_do:
  %v_r36 = call float @ld_cur(i32 %t_sw6)
  %pb6_sw = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 %t_sw6
  %v_dlt = load float, ptr addrspace(3) %pb6_sw, align 4
  store float %v_r36, ptr addrspace(3) %pb6_sw, align 4
  call void @st_cur(i32 %t_sw6, float %v_dlt)
  br label %sw6_ctl
sw6_ctl:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %is0_sw6 = icmp eq i32 %tid, 0
  br i1 %is0_sw6, label %rst_lam6_p2, label %seed6_ready
rst_lam6_p2:
  %pcf2_clr = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 2
  store float 0.0, ptr addrspace(3) %pcf2_clr, align 4
  %pcf4_p2 = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  store float 0x3F50624DE0000000, ptr addrspace(3) %pcf4_p2, align 4
  call void @st_ctl(i32 3, i32 2)
  call void @st_ctl(i32 4, i32 0)
  br label %seed6_ready

seed6_ready:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br label %gn_iter

; ====================================================================================
; Stage 4: Parallel comparison of 3-DoF (@s_r3) vs 6-DoF (@s_cur) + parallel tree reduce
; ====================================================================================
final_eval:
  %pctl7e = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %npts_e = load i32, ptr addrspace(3) %pctl7e, align 4
  %phr_fe = call i32 @ld_ctl(i32 3)
  %has_m2 = icmp eq i32 %phr_fe, 2
  %n_md   = select i1 %has_m2, i32 3, i32 2
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %fx_e = call float @fbar(float %fx)
  %fy_e = call float @fbar(float %fy)
  %sx_e = fmul float %fx_e, 960.0
  %sy_e = fmul float %fy_e, 540.0
  br label %m_loop
m_loop:
  %md = phi i32 [ 0, %final_eval ], [ %mdn, %m_done ]
  %is_m1 = icmp eq i32 %md, 1
  %is_m2 = icmp eq i32 %md, 2
  %p3_0 = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 0
  %p6_0 = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 0
  %pb_0 = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 0
  %b_ptr01 = select i1 %is_m1, ptr addrspace(3) %p6_0, ptr addrspace(3) %p3_0
  %b_ptr0  = select i1 %is_m2, ptr addrspace(3) %pb_0, ptr addrspace(3) %b_ptr01
  br label %ev_loop
ev_loop:
  %eb = phi i32 [ 0, %m_loop ], [ %ebn, %ev_loop ]
  %esc = phi float [ 0.0, %m_loop ], [ %escn, %ev_loop ]
  %einl = phi i32 [ 0, %m_loop ], [ %einln, %ev_loop ]
  %empz = phi float [ 10.0, %m_loop ], [ %empzn, %ev_loop ]
  %tev = call i32 @vbar(i32 %tid)
  %bz = call i32 @vbar(i32 0)
  %b_ptr = getelementptr float, ptr addrspace(3) %b_ptr0, i32 %bz
  %eb64 = shl i32 %eb, 6
  %epi = add i32 %eb64, %tev
  %eok = icmp ult i32 %epi, %npts_e
  %epi_s = select i1 %eok, i32 %epi, i32 0

  %erxp = getelementptr [192 x float], ptr addrspace(3) @s_rx, i32 0, i32 %epi_s
  %eryp = getelementptr [192 x float], ptr addrspace(3) @s_ry, i32 0, i32 %epi_s
  %erhp = getelementptr [192 x float], ptr addrspace(3) @s_rho, i32 0, i32 %epi_s
  %erx = load float, ptr addrspace(3) %erxp, align 4
  %ery = load float, ptr addrspace(3) %eryp, align 4
  %erh = load float, ptr addrspace(3) %erhp, align 4

  %ep6 = getelementptr float, ptr addrspace(3) %b_ptr, i32 6
  %ep7 = getelementptr float, ptr addrspace(3) %b_ptr, i32 7
  %ep8 = getelementptr float, ptr addrspace(3) %b_ptr, i32 8
  %ep11 = getelementptr float, ptr addrspace(3) %b_ptr, i32 11
  %er6 = load float, ptr addrspace(3) %ep6, align 4
  %er7 = load float, ptr addrspace(3) %ep7, align 4
  %er8 = load float, ptr addrspace(3) %ep8, align 4
  %et2 = load float, ptr addrspace(3) %ep11, align 4
  %ez0 = fmul float %er6, %erx
  %ez1 = fmul float %er7, %ery
  %ezt = fmul float %erh, %et2
  %ezs0 = fadd float %ez0, %ez1
  %ezs1 = fadd float %er8, %ezt
  %ePz = fadd float %ezs0, %ezs1
  %epzok = fcmp ogt float %ePz, 0x3F50624DE0000000
  %eiPz = call float @llvm.amdgcn.rcp.f32(float %ePz)

  %er0 = load float, ptr addrspace(3) %b_ptr, align 4
  %ep1 = getelementptr float, ptr addrspace(3) %b_ptr, i32 1
  %er1 = load float, ptr addrspace(3) %ep1, align 4
  %ep2 = getelementptr float, ptr addrspace(3) %b_ptr, i32 2
  %er2 = load float, ptr addrspace(3) %ep2, align 4
  %ep9 = getelementptr float, ptr addrspace(3) %b_ptr, i32 9
  %et0 = load float, ptr addrspace(3) %ep9, align 4
  %ex0 = fmul float %er0, %erx
  %ex1 = fmul float %er1, %ery
  %ext = fmul float %erh, %et0
  %exs0 = fadd float %ex0, %ex1
  %exs1 = fadd float %er2, %ext
  %ePx = fadd float %exs0, %exs1
  %eqx = fmul float %ePx, %eiPz
  %edx = fsub float %eqx, %erx
  %euh = fmul float %edx, %sx_e

  %ep3 = getelementptr float, ptr addrspace(3) %b_ptr, i32 3
  %er3 = load float, ptr addrspace(3) %ep3, align 4
  %ep4 = getelementptr float, ptr addrspace(3) %b_ptr, i32 4
  %er4 = load float, ptr addrspace(3) %ep4, align 4
  %ep5 = getelementptr float, ptr addrspace(3) %b_ptr, i32 5
  %er5 = load float, ptr addrspace(3) %ep5, align 4
  %ep10 = getelementptr float, ptr addrspace(3) %b_ptr, i32 10
  %et1 = load float, ptr addrspace(3) %ep10, align 4
  %ey0 = fmul float %er3, %erx
  %ey1 = fmul float %er4, %ery
  %eyt = fmul float %erh, %et1
  %eys0 = fadd float %ey0, %ey1
  %eys1 = fadd float %er5, %eyt
  %ePy = fadd float %eys0, %eys1
  %eqy = fmul float %ePy, %eiPz
  %edy = fsub float %ery, %eqy
  %evh = fmul float %edy, %sy_e

  %eup = getelementptr [192 x float], ptr addrspace(3) @s_u, i32 0, i32 %epi_s
  %evp = getelementptr [192 x float], ptr addrspace(3) @s_v, i32 0, i32 %epi_s
  %eu_v = load float, ptr addrspace(3) %eup, align 4
  %ev_v = load float, ptr addrspace(3) %evp, align 4
  %edu = fsub float %eu_v, %euh
  %edv = fsub float %ev_v, %evh
  %edu2 = fmul float %edu, %edu
  %edv2 = fmul float %edv, %edv
  %ee2 = fadd float %edu2, %edv2
  %euu2 = fmul float %eu_v, %eu_v
  %evv2 = fmul float %ev_v, %ev_v
  %euv2 = fadd float %euu2, %evv2
  %emag = call float @fast_sqrt(float %euv2)
  %etl0 = fmul float %emag, 0x3FA99999A0000000
  %etl = fadd float %etl0, 3.0
  %etl2 = fmul float %etl, %etl
  %eitl2 = call float @llvm.amdgcn.rcp.f32(float %etl2)
  %eq0 = fmul float %ee2, %eitl2
  %eq1 = call float @llvm.minnum.f32(float %eq0, float 1.0)
  %eq_v = select i1 %epzok, float %eq1, float 1.0
  %eq_s = select i1 %eok, float %eq_v, float 0.0
  %escn = fadd float %esc, %eq_s
  %isin = fcmp olt float %eq0, 1.0
  %isin2 = and i1 %isin, %epzok
  %isin3 = and i1 %isin2, %eok
  %iadd = zext i1 %isin3 to i32
  %einln = add i32 %einl, %iadd
  %pz_s = select i1 %eok, float %ePz, float 10.0
  %empzn = call float @llvm.minnum.f32(float %empz, float %pz_s)
  %ebn = add i32 %eb, 1
  %ebn64 = shl i32 %ebn, 6
  %ebmore = icmp ult i32 %ebn64, %npts_e
  br i1 %ebmore, label %ev_loop, label %ev_red

ev_red:
  %t_ev = call i32 @vbar(i32 %tid)
  %prf_e = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_ev
  %pc1_e = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %t_ev
  %pc2_e = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 %t_ev
  %empz_i = bitcast float %empzn to i32
  store float %escn, ptr addrspace(3) %prf_e, align 4
  store i32 %einln, ptr addrspace(3) %pc1_e, align 4
  store i32 %empz_i, ptr addrspace(3) %pc2_e, align 4
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  br label %ev_tree
ev_tree:
  %est = phi i32 [ 32, %ev_red ], [ %estn, %ev_tsync ]
  %t_evt = call i32 @vbar(i32 %tid)
  %eact = icmp ult i32 %t_evt, %est
  br i1 %eact, label %ev_tdo, label %ev_tsync
ev_tdo:
  %prf_et = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %t_evt
  %pc1_et = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %t_evt
  %pc2_et = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 %t_evt
  %eot = add i32 %t_evt, %est
  %prf_eo = getelementptr [64 x float], ptr addrspace(3) @s_f, i32 0, i32 %eot
  %pc1_eo = getelementptr [64 x i32], ptr addrspace(3) @s_c1, i32 0, i32 %eot
  %pc2_eo = getelementptr [64 x i32], ptr addrspace(3) @s_c2, i32 0, i32 %eot
  %ef0 = load float, ptr addrspace(3) %prf_et, align 4
  %ef1 = load float, ptr addrspace(3) %prf_eo, align 4
  %ei0 = load i32, ptr addrspace(3) %pc1_et, align 4
  %ei1 = load i32, ptr addrspace(3) %pc1_eo, align 4
  %ep0i = load i32, ptr addrspace(3) %pc2_et, align 4
  %ep1i = load i32, ptr addrspace(3) %pc2_eo, align 4
  %ep0f = bitcast i32 %ep0i to float
  %ep1f = bitcast i32 %ep1i to float
  %efs = fadd float %ef0, %ef1
  %eis = add i32 %ei0, %ei1
  %epm = call float @llvm.minnum.f32(float %ep0f, float %ep1f)
  %epmi = bitcast float %epm to i32
  store float %efs, ptr addrspace(3) %prf_et, align 4
  store i32 %eis, ptr addrspace(3) %pc1_et, align 4
  store i32 %epmi, ptr addrspace(3) %pc2_et, align 4
  br label %ev_tsync
ev_tsync:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %estn = lshr i32 %est, 1
  %emrt = icmp ugt i32 %estn, 0
  br i1 %emrt, label %ev_tree, label %ev_st0

ev_st0:
  %is0_e = icmp eq i32 %tid, 0
  br i1 %is0_e, label %es_st, label %m_done
es_st:
  %st_scn = load float, ptr addrspace(3) @s_f, align 4
  %st_inn = load i32, ptr addrspace(3) @s_c1, align 4
  %st_pzi = load i32, ptr addrspace(3) @s_c2, align 4
  %st_pzn = bitcast i32 %st_pzi to float
  %md2 = shl i32 %md, 1
  %md2_1 = or i32 %md2, 1
  %pcf_sc = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 %md2
  %pcf_pz = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 %md2_1
  %pctl_in = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 %md
  store float %st_scn, ptr addrspace(3) %pcf_sc, align 4
  store float %st_pzn, ptr addrspace(3) %pcf_pz, align 4
  store i32 %st_inn, ptr addrspace(3) %pctl_in, align 4
  br label %m_done

m_done:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %mdn = add i32 %md, 1
  %mdmore = icmp ult i32 %mdn, %n_md
  br i1 %mdmore, label %m_loop, label %write_pose

write_pose:
  %phr_w  = call i32 @ld_ctl(i32 3)
  %has_m2_w = icmp eq i32 %phr_w, 2
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire
  %is0_w = icmp eq i32 %tid, 0
  br i1 %is0_w, label %emit_out, label %exit
emit_out:
  %ps3_sc = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 0
  %ps6_sc = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 2
  %ps6_pz = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 3
  %psb_sc = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 4
  %psb_pz = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 5
  %pi3_in = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 0
  %pi6_in = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 1
  %pib_in = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 2
  %pctl7w = getelementptr [8 x i32], ptr addrspace(3) @s_ctl, i32 0, i32 7
  %sc3_v  = load float, ptr addrspace(3) %ps3_sc, align 4
  %sc6_a  = load float, ptr addrspace(3) %ps6_sc, align 4
  %pz6_a  = load float, ptr addrspace(3) %ps6_pz, align 4
  %sc6_b  = load float, ptr addrspace(3) %psb_sc, align 4
  %pz6_b  = load float, ptr addrspace(3) %psb_pz, align 4
  %in3_v  = load i32, ptr addrspace(3) %pi3_in, align 4
  %in6_a  = load i32, ptr addrspace(3) %pi6_in, align 4
  %in6_b  = load i32, ptr addrspace(3) %pib_in, align 4
  %npts_w = load i32, ptr addrspace(3) %pctl7w, align 4

  ; Pick better valid 6-DoF candidate between md=1 (@s_cur) and md=2 (@s_b6, when has_m2)
  %pza_ok = fcmp ogt float %pz6_a, 0x3FB99999A0000000
  %pzb_ok0 = fcmp ogt float %pz6_b, 0x3FB99999A0000000
  %pzb_ok = and i1 %has_m2_w, %pzb_ok0
  %b_lt_a = fcmp olt float %sc6_b, %sc6_a
  %not_a  = xor i1 %pza_ok, true
  %b_bet0 = or i1 %b_lt_a, %not_a
  %use_b6 = and i1 %pzb_ok, %b_bet0
  %sc6_v  = select i1 %use_b6, float %sc6_b, float %sc6_a
  %pz6_v  = select i1 %use_b6, float %pz6_b, float %pz6_a
  %in6_v  = select i1 %use_b6, i32 %in6_b, i32 %in6_a

  %npf = uitofp i32 %npts_w to float
  %inpf = call float @llvm.amdgcn.rcp.f32(float %npf)
  %mrg = fmul float %npf, 0x3F50624DE0000000
  %sc3_m = fsub float %sc3_v, %mrg
  %win6_sc = fcmp olt float %sc6_v, %sc3_m
  %win6_pz = fcmp ogt float %pz6_v, 0x3FB99999A0000000
  %pick6 = and i1 %win6_sc, %win6_pz
  %win_in = select i1 %pick6, i32 %in6_v, i32 %in3_v
  %win_inf = uitofp i32 %win_in to float
  %inl_r = fmul float %win_inf, %inpf

  %p_w3 = getelementptr [12 x float], ptr addrspace(3) @s_r3, i32 0, i32 0
  %p_wa = getelementptr [16 x float], ptr addrspace(3) @s_cur, i32 0, i32 0
  %p_wb = getelementptr [12 x float], ptr addrspace(3) @s_b6, i32 0, i32 0
  %p_w6 = select i1 %use_b6, ptr addrspace(3) %p_wb, ptr addrspace(3) %p_wa
  %w_ptr = select i1 %pick6, ptr addrspace(3) %p_w6, ptr addrspace(3) %p_w3

  %wr0 = load float, ptr addrspace(3) %w_ptr, align 4
  %wp1 = getelementptr float, ptr addrspace(3) %w_ptr, i32 1
  %wr1 = load float, ptr addrspace(3) %wp1, align 4
  %wp2 = getelementptr float, ptr addrspace(3) %w_ptr, i32 2
  %wr2 = load float, ptr addrspace(3) %wp2, align 4
  %wp3 = getelementptr float, ptr addrspace(3) %w_ptr, i32 3
  %wr3 = load float, ptr addrspace(3) %wp3, align 4
  %vo0a = insertelement <4 x float> undef, float %wr0, i32 0
  %vo0b = insertelement <4 x float> %vo0a, float %wr1, i32 1
  %vo0c = insertelement <4 x float> %vo0b, float %wr2, i32 2
  %vo0d = insertelement <4 x float> %vo0c, float %wr3, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %vo0d, <4 x i32> %vp, i32 0, i32 0, i32 0)

  %wp4 = getelementptr float, ptr addrspace(3) %w_ptr, i32 4
  %wr4 = load float, ptr addrspace(3) %wp4, align 4
  %wp5 = getelementptr float, ptr addrspace(3) %w_ptr, i32 5
  %wr5 = load float, ptr addrspace(3) %wp5, align 4
  %wp6 = getelementptr float, ptr addrspace(3) %w_ptr, i32 6
  %wr6 = load float, ptr addrspace(3) %wp6, align 4
  %wp7 = getelementptr float, ptr addrspace(3) %w_ptr, i32 7
  %wr7 = load float, ptr addrspace(3) %wp7, align 4
  %vo1a = insertelement <4 x float> undef, float %wr4, i32 0
  %vo1b = insertelement <4 x float> %vo1a, float %wr5, i32 1
  %vo1c = insertelement <4 x float> %vo1b, float %wr6, i32 2
  %vo1d = insertelement <4 x float> %vo1c, float %wr7, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %vo1d, <4 x i32> %vp, i32 16, i32 0, i32 0)

  %pcf7w = getelementptr [8 x float], ptr addrspace(3) @s_cf, i32 0, i32 7
  %irs_w = load float, ptr addrspace(3) %pcf7w, align 4
  %wp8 = getelementptr float, ptr addrspace(3) %w_ptr, i32 8
  %wr8 = load float, ptr addrspace(3) %wp8, align 4
  %wp9 = getelementptr float, ptr addrspace(3) %w_ptr, i32 9
  %wt0_n = load float, ptr addrspace(3) %wp9, align 4
  %wp10 = getelementptr float, ptr addrspace(3) %w_ptr, i32 10
  %wt1_n = load float, ptr addrspace(3) %wp10, align 4
  %wp11 = getelementptr float, ptr addrspace(3) %w_ptr, i32 11
  %wt2_n = load float, ptr addrspace(3) %wp11, align 4
  %wt0 = fmul float %wt0_n, %irs_w
  %wt1 = fmul float %wt1_n, %irs_w
  %wt2 = fmul float %wt2_n, %irs_w
  %vo2a = insertelement <4 x float> undef, float %wr8, i32 0
  %vo2b = insertelement <4 x float> %vo2a, float %wt0, i32 1
  %vo2c = insertelement <4 x float> %vo2b, float %wt1, i32 2
  %vo2d = insertelement <4 x float> %vo2c, float %wt2, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %vo2d, <4 x i32> %vp, i32 32, i32 0, i32 0)

  %ok_inl = fcmp oge float %inl_r, 0x3FC1EB8520000000
  %ok_r22 = fcmp ogt float %wr8, 0.75
  %ok_fin = and i1 %ok_inl, %ok_r22
  %ok_u32 = zext i1 %ok_fin to i32
  %vo3a = insertelement <4 x float> undef, float %fx, i32 0
  %vo3b = insertelement <4 x float> %vo3a, float %fy, i32 1
  %vo3c = insertelement <4 x float> %vo3b, float %inl_r, i32 2
  %vo3d = insertelement <4 x float> %vo3c, float 0.0, i32 3
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %vo3d, <4 x i32> %vp, i32 48, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %ok_u32, <4 x i32> %vp, i32 60, i32 0, i32 0)
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> zeroinitializer, <4 x i32> %vp, i32 10224, i32 0, i32 0)
  br label %exit

exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "amdgpu-num-vgpr"="24" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
