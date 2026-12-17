; user_sgprs=2
; c236fix phase 5 (2.36 canvas tier only): commit of ext8. One thread per 16-px F block (128 groups x 64, 1D, the lanes
; of a wave read 64 consecutive FT entries): FT (+0x180) holds ext8's packed block or 0xFFFFFFFF, 0xFFFFFFFF; a packed
; block is copied into F cur (+0x100), the others are left alone. After ext8 (all groups done: the barrier between the
; passes), before tr8, which reads the repaired F.
target triple = "amdgcn--"
declare <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32>, <4 x i32>, i32, i32, i32 immarg)

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 %tid) #0 {
entry:
  %g64 = shl i32 %gx, 6
  %blk = add i32 %g64, %tid
  %in = icmp ult i32 %blk, 8160
  br i1 %in, label %work, label %exit
work:
  %pf = getelementptr i8, ptr addrspace(4) %tbl, i64 256
  %vf = load <4 x i32>, ptr addrspace(4) %pf, align 16, !invariant.load !0
  %pft = getelementptr i8, ptr addrspace(4) %tbl, i64 384
  %vft = load <4 x i32>, ptr addrspace(4) %pft, align 16, !invariant.load !0
  %o = shl i32 %blk, 3
  %w = call <2 x i32> @llvm.amdgcn.raw.buffer.load.v2i32(<4 x i32> %vft, i32 %o, i32 0, i32 0)
  %wx = extractelement <2 x i32> %w, i32 0
  %ch = icmp ne i32 %wx, -1
  br i1 %ch, label %put, label %exit
put:
  call void @llvm.amdgcn.raw.buffer.store.v2i32(<2 x i32> %w, <4 x i32> %vf, i32 %o, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
