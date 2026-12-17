; user_sgprs=2
; tgid_y=1
; ORDGPU A3 (cost fix; 2.36 canvas tier only, c236tr "ordA" / "ord"): the dilations of ORDSEL's trigger once per cell
; (ordsel.py dil_ev and the gain test's evidence ring), into the high bits of the cell's WHY byte (bits 0..3 = tgc / tge):
;   bit 4 trig = WHY & 15 != 0 or a 3x3 neighbour (inside the 240 x 135 cells) has WHY & 3
;   bit 5 ev   = a 3x3 neighbour (or the cell) has WHY & 3
; rs8 and gd8 read the two bits instead of 9 neighbours each. A thread per cell (510 x 1 groups); a thread rewrites only
; its own byte with unchanged low bits, so its neighbours' reads are not raced.
; table: +0x2E0 V#A3
target triple = "amdgcn--"
declare i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i8(i32, <4 x i32>, i32, i32, i32 immarg)

; WHY & 3 of cell (x, y) if inside the image, else 0
define internal i32 @ev(<4 x i32> %va3, i32 %x, i32 %y) alwaysinline {
entry:
  %inx = icmp ult i32 %x, 240
  %iny = icmp ult i32 %y, 135
  %in = and i1 %inx, %iny
  br i1 %in, label %rd, label %done
rd:
  %r = mul i32 %y, 240
  %c = add i32 %r, %x
  %w = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %va3, i32 %c, i32 0, i32 0)
  %e = and i32 %w, 3
  br label %done
done:
  %res = phi i32 [ 0, %entry ], [ %e, %rd ]
  ret i32 %res
}

define internal void @dil(<4 x i32> %va3, i32 %t) alwaysinline {
entry:
  %cy = udiv i32 %t, 240
  %cr = mul i32 %cy, 240
  %cx = sub i32 %t, %cr
  %in = icmp ult i32 %cy, 135
  br i1 %in, label %go, label %exit
go:
  %own = call i32 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> %va3, i32 %t, i32 0, i32 0)
  %xm = sub i32 %cx, 1
  %xp = add i32 %cx, 1
  %ym = sub i32 %cy, 1
  %yp = add i32 %cy, 1
  %e0 = call i32 @ev(<4 x i32> %va3, i32 %xm, i32 %ym)
  %e1 = call i32 @ev(<4 x i32> %va3, i32 %cx, i32 %ym)
  %e2 = call i32 @ev(<4 x i32> %va3, i32 %xp, i32 %ym)
  %e3 = call i32 @ev(<4 x i32> %va3, i32 %xm, i32 %cy)
  %e5 = call i32 @ev(<4 x i32> %va3, i32 %xp, i32 %cy)
  %e6 = call i32 @ev(<4 x i32> %va3, i32 %xm, i32 %yp)
  %e7 = call i32 @ev(<4 x i32> %va3, i32 %cx, i32 %yp)
  %e8 = call i32 @ev(<4 x i32> %va3, i32 %xp, i32 %yp)
  %e4 = and i32 %own, 3
  %o01 = or i32 %e0, %e1
  %o23 = or i32 %e2, %e3
  %o45 = or i32 %e4, %e5
  %o67 = or i32 %e6, %e7
  %oa = or i32 %o01, %o23
  %ob = or i32 %o45, %o67
  %oc = or i32 %oa, %ob
  %o = or i32 %oc, %e8
  %evb = icmp ne i32 %o, 0
  %lo = and i32 %own, 15
  %ownt = icmp ne i32 %lo, 0
  %tr = or i1 %ownt, %evb
  %trz = zext i1 %tr to i32
  %tr4 = shl i32 %trz, 4
  %evz = zext i1 %evb to i32
  %ev5 = shl i32 %evz, 5
  %h = or i32 %tr4, %ev5
  %nb = or i32 %lo, %h
  call void @llvm.amdgcn.raw.buffer.store.i8(i32 %nb, <4 x i32> %va3, i32 %t, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %pa3 = getelementptr i8, ptr addrspace(4) %tbl, i64 736
  %va3 = load <4 x i32>, ptr addrspace(4) %pa3, align 16, !invariant.load !0
  %g64 = shl i32 %gx, 6
  %t = add i32 %g64, %tid
  call void @dil(<4 x i32> %va3, i32 %t)
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
