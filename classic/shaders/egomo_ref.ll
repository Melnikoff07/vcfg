; user_sgprs=2
; tgid_y=1
; EGOMO pass 5 (egomo_ref): quarter-grid (480x270) 3x3 candidate luma-SAD edge refinement (FlowRefine idea from
; VEYRA_CARBON.md, clean-room MIT implementation). Dispatch (60, 34) groups of 64 lanes.
; Stage 1 preloads ONLY the 10x10 ego_vec_raw tile (100 i32s across 2 waves, 0 B4 reads); smooth workgroups where all
; 64 lanes agree with their 8 neighbours within 1.5 px write ego_vec_out and exit immediately (~96% of workgroups).
; Only workgroups with >=1 silhouette lane lazily preload the 10x10 B4 u8 tile (30 aligned u8x4 dwords) and evaluate
; 9 candidates x 9 bilinear A4 taps using coalesced horizontal byte-pair loads (0 wasted dummy loop turns).
; Pure 7-bit ASCII, own code (MIT), 0 fdiv / 0 sqrt / 0 scratch / 0 i8 loads, <= 24 VGPRs.
; table (CV_EGO_TAB): +0x80 V# A4_y, +0x90 V# B4_y, +0xE0 V# ego_vec_raw, +0xF0 V# ego_vec_out
target triple = "amdgcn--"
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.alignbyte(i32, i32, i32)
declare void @llvm.amdgcn.s.barrier()
declare float @llvm.fabs.f32(float)
declare float @llvm.floor.f32(float)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.minnum.f32(float, float)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)

@vtile = internal addrspace(3) global [100 x i32] undef, align 16
@btile = internal addrspace(3) global [32 x i32] undef, align 16
@s_any = internal addrspace(3) global i32 undef, align 4

define internal i32 @ld_u8_clamped(<4 x i32> %v, i32 %x, i32 %y) alwaysinline {
  %xc0 = call i32 @llvm.smax.i32(i32 %x, i32 0)
  %xc = call i32 @llvm.smin.i32(i32 %xc0, i32 479)
  %yc0 = call i32 @llvm.smax.i32(i32 %y, i32 0)
  %yc = call i32 @llvm.smin.i32(i32 %yc0, i32 269)
  %row = mul i32 %yc, 480
  %off = add i32 %row, %xc
  %al = and i32 %off, -4
  %rem = and i32 %off, 3
  %sh = shl i32 %rem, 3
  %dw = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %v, i32 %al, i32 0, i32 0)
  %bs = lshr i32 %dw, %sh
  %u = and i32 %bs, 255
  ret i32 %u
}

; Horizontal pair load at clamped row %yc and columns (%ix0, min(%ix0+1, 479)), issuing 1 buffer load 75%+ of the time
define internal float @lerp_row_a4(<4 x i32> %va4, i32 %ix0, i32 %yc, float %fx) alwaysinline {
entry:
  %row = mul i32 %yc, 480
  %off0 = add i32 %row, %ix0
  %al0 = and i32 %off0, -4
  %rem0 = and i32 %off0, 3
  %dw0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va4, i32 %al0, i32 0, i32 0)
  %sh0 = shl i32 %rem0, 3
  %bs0 = lshr i32 %dw0, %sh0
  %u0 = and i32 %bs0, 255
  %at_edge = icmp sge i32 %ix0, 479
  %cross_dw = icmp eq i32 %rem0, 3
  %need_hi = and i1 %cross_dw, true
  %do_hi = select i1 %at_edge, i1 false, i1 %need_hi
  br i1 %do_hi, label %ld_hi, label %same_dw

ld_hi:
  %al1 = add i32 %al0, 4
  %dw1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %va4, i32 %al1, i32 0, i32 0)
  %u1_hi = and i32 %dw1, 255
  br label %done

same_dw:
  %sh_d = select i1 %at_edge, i32 0, i32 8
  %sh1 = add i32 %sh0, %sh_d
  %bs1 = lshr i32 %dw0, %sh1
  %u1_sm = and i32 %bs1, 255
  br label %done

done:
  %u1 = phi i32 [ %u1_hi, %ld_hi ], [ %u1_sm, %same_dw ]
  %f0 = uitofp i32 %u0 to float
  %f1 = uitofp i32 %u1 to float
  %s0 = fmul float %f0, 0x3F70101020000000
  %s1 = fmul float %f1, 0x3F70101020000000
  %dx = fsub float %s1, %s0
  %mx = fmul float %dx, %fx
  %r = fadd float %s0, %mx
  ret float %r
}

define internal float @bili_a4(<4 x i32> %va4, float %xf, float %yf) alwaysinline {
  %xc0 = call float @llvm.maxnum.f32(float %xf, float 0.0)
  %xc = call float @llvm.minnum.f32(float %xc0, float 479.0)
  %yc0 = call float @llvm.maxnum.f32(float %yf, float 0.0)
  %yc = call float @llvm.minnum.f32(float %yc0, float 269.0)
  %xfl = call float @llvm.floor.f32(float %xc)
  %yfl = call float @llvm.floor.f32(float %yc)
  %fx = fsub float %xc, %xfl
  %fy = fsub float %yc, %yfl
  %ix0 = fptosi float %xfl to i32
  %iy0 = fptosi float %yfl to i32
  %iy1_0 = add i32 %iy0, 1
  %iy1 = call i32 @llvm.smin.i32(i32 %iy1_0, i32 269)
  %r0 = call float @lerp_row_a4(<4 x i32> %va4, i32 %ix0, i32 %iy0, float %fx)
  %r1 = call float @lerp_row_a4(<4 x i32> %va4, i32 %ix0, i32 %iy1, float %fx)
  %dy = fsub float %r1, %r0
  %my = fmul float %dy, %fy
  %r = fadd float %r0, %my
  ret float %r
}

define internal float @ld_btile_f(i32 %tx, i32 %ty) alwaysinline {
  %ty3 = mul i32 %ty, 3
  %dw_x = lshr i32 %tx, 2
  %dw_i = add i32 %ty3, %dw_x
  %p = getelementptr [32 x i32], ptr addrspace(3) @btile, i32 0, i32 %dw_i
  %dw = load i32, ptr addrspace(3) %p, align 4
  %rem = and i32 %tx, 3
  %sh = shl i32 %rem, 3
  %bs = lshr i32 %dw, %sh
  %u = and i32 %bs, 255
  %f = uitofp i32 %u to float
  %n = fmul float %f, 0x3F70101020000000
  ret float %n
}

define internal <2 x float> @unpk_f16(i32 %pk) alwaysinline {
  %vh = bitcast i32 %pk to <2 x half>
  %h0 = extractelement <2 x half> %vh, i32 0
  %h1 = extractelement <2 x half> %vh, i32 1
  %f0 = fpext half %h0 to float
  %f1 = fpext half %h1 to float
  %v0 = insertelement <2 x float> undef, float %f0, i32 0
  %v1 = insertelement <2 x float> %v0, float %f1, i32 1
  ret <2 x float> %v1
}

define internal i1 @vec_ok(float %vx, float %vy) alwaysinline {
  %ax = call float @llvm.fabs.f32(float %vx)
  %ay = call float @llvm.fabs.f32(float %vy)
  %ox = fcmp ole float %ax, 512.0
  %oy = fcmp ole float %ay, 512.0
  %ok = and i1 %ox, %oy
  ret i1 %ok
}

define internal void @load_vraw_100(<4 x i32> %vraw, i32 %gx8, i32 %gy8, i32 %idx) alwaysinline {
  %m10 = mul i32 %idx, 6554
  %ty = lshr i32 %m10, 16
  %ty10 = mul i32 %ty, 10
  %tx = sub i32 %idx, %ty10
  %x0 = add i32 %gx8, -1
  %y0 = add i32 %gy8, -1
  %xr = add i32 %x0, %tx
  %yr = add i32 %y0, %ty
  %xc0 = call i32 @llvm.smax.i32(i32 %xr, i32 0)
  %xc = call i32 @llvm.smin.i32(i32 %xc0, i32 479)
  %yc0 = call i32 @llvm.smax.i32(i32 %yr, i32 0)
  %yc = call i32 @llvm.smin.i32(i32 %yc0, i32 269)
  %row = mul i32 %yc, 480
  %off = add i32 %row, %xc
  %off4 = shl i32 %off, 2
  %vp = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vraw, i32 %off4, i32 0, i32 0)
  %pv = getelementptr [100 x i32], ptr addrspace(3) @vtile, i32 0, i32 %idx
  store i32 %vp, ptr addrspace(3) %pv, align 4
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %prw = getelementptr i8, ptr addrspace(4) %tbl, i64 224
  %vraw = load <4 x i32>, ptr addrspace(4) %prw, align 16, !invariant.load !0
  %pot = getelementptr i8, ptr addrspace(4) %tbl, i64 240
  %vout = load <4 x i32>, ptr addrspace(4) %pot, align 16, !invariant.load !0

  %is0 = icmp eq i32 %tid, 0
  br i1 %is0, label %clr_any, label %ld_v0
clr_any:
  store i32 0, ptr addrspace(3) @s_any, align 4
  br label %ld_v0

ld_v0:
  %gx8 = shl i32 %gx, 3
  %gy8 = shl i32 %gy, 3
  call void @load_vraw_100(<4 x i32> %vraw, i32 %gx8, i32 %gy8, i32 %tid)
  %id1 = add i32 %tid, 64
  %in100 = icmp ult i32 %id1, 100
  br i1 %in100, label %ld_v1, label %sync_v
ld_v1:
  call void @load_vraw_100(<4 x i32> %vraw, i32 %gx8, i32 %gy8, i32 %id1)
  br label %sync_v

sync_v:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %lx = and i32 %tid, 7
  %ly = lshr i32 %tid, 3
  %cx = add i32 %gx8, %lx
  %cy = add i32 %gy8, %ly
  %iny = icmp ult i32 %cy, 270
  %lx1 = add i32 %lx, 1
  %ly1 = add i32 %ly, 1
  %ly10 = mul i32 %ly1, 10
  %t0i = add i32 %ly10, %lx1
  %pv0 = getelementptr [100 x i32], ptr addrspace(3) @vtile, i32 0, i32 %t0i
  %pk0 = load i32, ptr addrspace(3) %pv0, align 4
  %vf0 = call <2 x float> @unpk_f16(i32 %pk0)
  %vx0 = extractelement <2 x float> %vf0, i32 0
  %vy0 = extractelement <2 x float> %vf0, i32 1
  %ok0_v = call i1 @vec_ok(float %vx0, float %vy0)
  %do_scan = and i1 %iny, %ok0_v
  br i1 %do_scan, label %dloop, label %after_scan

dloop:
  %dk = phi i32 [ 0, %sync_v ], [ %dkn, %dloop ]
  %mx = phi float [ 0.0, %sync_v ], [ %mxn, %dloop ]
  %ge4 = icmp uge i32 %dk, 4
  %di_s = select i1 %ge4, i32 1, i32 0
  %di9 = add i32 %dk, %di_s
  %dm3 = mul i32 %di9, 21846
  %ddy0 = lshr i32 %dm3, 16
  %ddy3 = mul i32 %ddy0, 3
  %ddx0 = sub i32 %di9, %ddy3
  %ddx = add i32 %ddx0, -1
  %ddy = add i32 %ddy0, -1
  %ddy10 = mul i32 %ddy, 10
  %doff = add i32 %ddy10, %ddx
  %nti = add i32 %t0i, %doff
  %pvn = getelementptr [100 x i32], ptr addrspace(3) @vtile, i32 0, i32 %nti
  %pkn = load i32, ptr addrspace(3) %pvn, align 4
  %vfn = call <2 x float> @unpk_f16(i32 %pkn)
  %vxn = extractelement <2 x float> %vfn, i32 0
  %vyn = extractelement <2 x float> %vfn, i32 1
  %okn = call i1 @vec_ok(float %vxn, float %vyn)
  %dvx = fsub float %vxn, %vx0
  %dvy = fsub float %vyn, %vy0
  %avx = call float @llvm.fabs.f32(float %dvx)
  %avy = call float @llvm.fabs.f32(float %dvy)
  %dsum = fadd float %avx, %avy
  %dsel = select i1 %okn, float %dsum, float 0.0
  %mxn = call float @llvm.maxnum.f32(float %mx, float %dsel)
  %dkn = add i32 %dk, 1
  %dmore = icmp ult i32 %dkn, 8
  br i1 %dmore, label %dloop, label %dcheck

dcheck:
  %need_r0 = fcmp oge float %mxn, 1.5
  br i1 %need_r0, label %mark_any, label %after_scan

mark_any:
  store i32 1, ptr addrspace(3) @s_any, align 4
  br label %after_scan

after_scan:
  %need_ref = phi i1 [ false, %sync_v ], [ false, %dcheck ], [ true, %mark_any ]
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  %wg_any = load i32, ptr addrspace(3) @s_any, align 4
  %has_sil = icmp ne i32 %wg_any, 0
  br i1 %has_sil, label %sil_load_b4, label %fast_out

fast_out:
  br i1 %iny, label %store_fast, label %exit
store_fast:
  %orow_f = mul i32 %cy, 480
  %oidx_f = add i32 %orow_f, %cx
  %oo4_f = shl i32 %oidx_f, 2
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %pk0, <4 x i32> %vout, i32 %oo4_f, i32 0, i32 0)
  br label %exit

sil_load_b4:
  %pb4 = getelementptr i8, ptr addrspace(4) %tbl, i64 144
  %vb4 = load <4 x i32>, ptr addrspace(4) %pb4, align 16, !invariant.load !0
  %in30 = icmp ult i32 %tid, 30
  br i1 %in30, label %b4_dw_ld, label %sync_b4

b4_dw_ld:
  %bm3 = mul i32 %tid, 21846
  %bry = lshr i32 %bm3, 16
  %bry3 = mul i32 %bry, 3
  %bc3 = sub i32 %tid, %bry3
  %btx0 = shl i32 %bc3, 2
  %bx0 = add i32 %gx8, -1
  %by0 = add i32 %gy8, -1
  %xb0 = add i32 %bx0, %btx0
  %yb0 = add i32 %by0, %bry
  %yb_c0 = call i32 @llvm.smax.i32(i32 %yb0, i32 0)
  %yb_c = call i32 @llvm.smin.i32(i32 %yb_c0, i32 269)
  %x_in0 = icmp sge i32 %xb0, 0
  %x_in1 = icmp sle i32 %xb0, 476
  %x_fast = and i1 %x_in0, %x_in1
  br i1 %x_fast, label %b4_fast, label %b4_clamp

b4_fast:
  %br_off = mul i32 %yb_c, 480
  %bo_0 = add i32 %br_off, %xb0
  %bal_0 = and i32 %bo_0, -4
  %brm = and i32 %bo_0, 3
  %bdw_0 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vb4, i32 %bal_0, i32 0, i32 0)
  %bis_al = icmp eq i32 %brm, 0
  br i1 %bis_al, label %b4_st, label %b4_hi
b4_hi:
  %bal_1 = add i32 %bal_0, 4
  %bdw_1 = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vb4, i32 %bal_1, i32 0, i32 0)
  %bdw_m = call i32 @llvm.amdgcn.alignbyte(i32 %bdw_1, i32 %bdw_0, i32 %brm)
  br label %b4_st

b4_clamp:
  %xb1 = add i32 %xb0, 1
  %xb2 = add i32 %xb0, 2
  %xb3 = add i32 %xb0, 3
  %bu0 = call i32 @ld_u8_clamped(<4 x i32> %vb4, i32 %xb0, i32 %yb_c)
  %bu1 = call i32 @ld_u8_clamped(<4 x i32> %vb4, i32 %xb1, i32 %yb_c)
  %bu2 = call i32 @ld_u8_clamped(<4 x i32> %vb4, i32 %xb2, i32 %yb_c)
  %bu3 = call i32 @ld_u8_clamped(<4 x i32> %vb4, i32 %xb3, i32 %yb_c)
  %bu1s = shl i32 %bu1, 8
  %bu2s = shl i32 %bu2, 16
  %bu3s = shl i32 %bu3, 24
  %bu01 = or i32 %bu0, %bu1s
  %bu23 = or i32 %bu2s, %bu3s
  %bdw_c = or i32 %bu01, %bu23
  br label %b4_st

b4_st:
  %bdw = phi i32 [ %bdw_0, %b4_fast ], [ %bdw_m, %b4_hi ], [ %bdw_c, %b4_clamp ]
  %pbt_w = getelementptr [32 x i32], ptr addrspace(3) @btile, i32 0, i32 %tid
  store i32 %bdw, ptr addrspace(3) %pbt_w, align 4
  br label %sync_b4

sync_b4:
  fence syncscope("workgroup") release
  call void @llvm.amdgcn.s.barrier()
  fence syncscope("workgroup") acquire

  br i1 %iny, label %sil_lane, label %exit
sil_lane:
  br i1 %need_ref, label %refine, label %store_sil

refine:
  %pa4 = getelementptr i8, ptr addrspace(4) %tbl, i64 128
  %va4 = load <4 x i32>, ptr addrspace(4) %pa4, align 16, !invariant.load !0
  %cxf = uitofp i32 %cx to float
  %cyf = uitofp i32 %cy to float
  br label %cloop

cloop:
  %ci = phi i32 [ 0, %refine ], [ %cin, %cnext ]
  %bcost = phi float [ 1000.0, %refine ], [ %bcost_n, %cnext ]
  %bpk = phi i32 [ %pk0, %refine ], [ %bpk_n, %cnext ]
  %cm3 = mul i32 %ci, 21846
  %cdy0 = lshr i32 %cm3, 16
  %cdy3 = mul i32 %cdy0, 3
  %cdx0 = sub i32 %ci, %cdy3
  %cdx = add i32 %cdx0, -1
  %cdy = add i32 %cdy0, -1
  %cdy10 = mul i32 %cdy, 10
  %coff = add i32 %cdy10, %cdx
  %cti = add i32 %t0i, %coff
  %pvc = getelementptr [100 x i32], ptr addrspace(3) @vtile, i32 0, i32 %cti
  %pkc = load i32, ptr addrspace(3) %pvc, align 4
  %vfc = call <2 x float> @unpk_f16(i32 %pkc)
  %vxc = extractelement <2 x float> %vfc, i32 0
  %vyc = extractelement <2 x float> %vfc, i32 1
  %okc = call i1 @vec_ok(float %vxc, float %vyc)
  br i1 %okc, label %csad_init, label %cskip

csad_init:
  %vxc4 = fmul float %vxc, 0.25
  %vyc4 = fmul float %vyc, 0.25
  %axc = fadd float %cxf, %vxc4
  %ayc = fadd float %cyf, %vyc4
  br label %sloop

sloop:
  %si = phi i32 [ 0, %csad_init ], [ %sin, %sloop ]
  %sad = phi float [ 0.0, %csad_init ], [ %sadn, %sloop ]
  %sm3 = mul i32 %si, 21846
  %sdy0 = lshr i32 %sm3, 16
  %sdy3 = mul i32 %sdy0, 3
  %sdx0 = sub i32 %si, %sdy3
  %sdx = add i32 %sdx0, -1
  %sdy = add i32 %sdy0, -1
  %sdxf = sitofp i32 %sdx to float
  %sdyf = sitofp i32 %sdy to float
  %sx = fadd float %axc, %sdxf
  %sy = fadd float %ayc, %sdyf
  %aval = call float @bili_a4(<4 x i32> %va4, float %sx, float %sy)
  %blx = add i32 %lx1, %sdx
  %bly = add i32 %ly1, %sdy
  %bval = call float @ld_btile_f(i32 %blx, i32 %bly)
  %df = fsub float %aval, %bval
  %adf = call float @llvm.fabs.f32(float %df)
  %sadn = fadd float %sad, %adf
  %sin = add i32 %si, 1
  %smore = icmp ult i32 %sin, 9
  br i1 %smore, label %sloop, label %csad_done

csad_done:
  %iscen = icmp eq i32 %ci, 4
  %sad_b = fsub float %sadn, 0x3FA26E9780000000
  %cost = select i1 %iscen, float %sad_b, float %sadn
  %win = fcmp olt float %cost, %bcost
  %bcost_w = select i1 %win, float %cost, float %bcost
  %bpk_w = select i1 %win, i32 %pkc, i32 %bpk
  br label %cnext

cskip:
  br label %cnext

cnext:
  %bcost_n = phi float [ %bcost_w, %csad_done ], [ %bcost, %cskip ]
  %bpk_n = phi i32 [ %bpk_w, %csad_done ], [ %bpk, %cskip ]
  %cin = add i32 %ci, 1
  %cmore = icmp ult i32 %cin, 9
  br i1 %cmore, label %cloop, label %store_ref

store_ref:
  br label %store_sil

store_sil:
  %pk_final = phi i32 [ %pk0, %sil_lane ], [ %bpk_n, %store_ref ]
  %orow = mul i32 %cy, 480
  %oidx = add i32 %orow, %cx
  %oo4 = shl i32 %oidx, 2
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %pk_final, <4 x i32> %vout, i32 %oo4, i32 0, i32 0)
  br label %exit

exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "amdgpu-num-vgpr"="24" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
