; user_sgprs=8
; physhm stage C (physhm_probe.h): one 64-thread group per 16 KB page of the creator's pool (V# %pool = the plugin's
; prot 0x33 view, V# %out = plugin-owned memory). Read phase: every dword of the page is read, each thread sums its 64
; dwords; atomic add of the sum to out[0] and of 1 to out[1] (threads that ran); threads 0 and 1 copy the page's first
; two dwords (the creator's 64-bit pattern) to out[16 + 2 * page + tid]. Using the sum forces every load to complete
; before the write phase starts. Write phase: every dword of the page becomes 0x50484332 ("2CHP") ^ dword index.
target triple = "amdgcn--"
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i32(i32, <4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32, <4 x i32>, i32, i32, i32 immarg)

define amdgpu_cs void @main(<4 x i32> inreg %pool, <4 x i32> inreg %out, i32 inreg %gid, i32 %tid) #0 {
entry:
  %pbase = shl i32 %gid, 14
  %t4 = shl i32 %tid, 2
  %base = add i32 %pbase, %t4
  br label %rd

rd:
  %k = phi i32 [ 0, %entry ], [ %k1, %rd ]
  %sum = phi i32 [ 0, %entry ], [ %sum1, %rd ]
  %first = phi i32 [ 0, %entry ], [ %first1, %rd ]
  %ko = shl i32 %k, 8
  %off = add i32 %base, %ko
  %v = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %pool, i32 %off, i32 0, i32 0)
  %sum1 = add i32 %sum, %v
  %is0 = icmp eq i32 %k, 0
  %first1 = select i1 %is0, i32 %v, i32 %first
  %k1 = add i32 %k, 1
  %more = icmp ult i32 %k1, 64
  br i1 %more, label %rd, label %sums

sums:
  %a0 = call i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32 %sum1, <4 x i32> %out, i32 0, i32 0, i32 0)
  %a1 = call i32 @llvm.amdgcn.raw.buffer.atomic.add.i32(i32 1, <4 x i32> %out, i32 4, i32 0, i32 0)
  %lo = icmp ult i32 %tid, 2
  br i1 %lo, label %copy, label %wr

copy:
  %g8 = shl i32 %gid, 3
  %c0 = add i32 %g8, %t4
  %coff = add i32 %c0, 64
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %first1, <4 x i32> %out, i32 %coff, i32 0, i32 0)
  br label %wr

wr:
  %j = phi i32 [ 0, %sums ], [ 0, %copy ], [ %j1, %wr ]
  %jo = shl i32 %j, 8
  %woff = add i32 %base, %jo
  %di = lshr i32 %woff, 2
  %nv = xor i32 %di, 1346913074
  call void @llvm.amdgcn.raw.buffer.store.i32(i32 %nv, <4 x i32> %pool, i32 %woff, i32 0, i32 0)
  %j1 = add i32 %j, 1
  %wmore = icmp ult i32 %j1, 64
  br i1 %wmore, label %wr, label %end

end:
  ret void
}

attributes #0 = { "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
