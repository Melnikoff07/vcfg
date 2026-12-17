; user_sgprs=2
; tgid_y=1
; ORDGPU A2 (2.36 canvas tier only, c236tr "ordA" / "ord"): the order map of ns.py EPO.run (ord_bins, ord_blur 5): per
; 16 px block the 10 event channels of ev8 summed over the 5x5 blocks around it (outside = 0), then
;   n = S0, mf = (S1, S2) / 16 / n, mb = (S3, S4) / 16 / n (n clamped to >= 1e-6), sf = sqrt(max(S5 / n - |mf|^2, 0)),
;   sb likewise (S6), agree = |(S7, S8) / 16| / max(S9 / 256, 1e-6),
;   ordok = n >= 1 & |mf - mb| > 2 tol(mf) & agree >= .5 & sf <= max(4, .3 |mf|) & sb <= max(4, .3 |mb|)
; -> V#ORD + 0x54000 + 16 b: (mf.x, mf.y, mb.x, mb.y) float4, V#ORD + 0x74000 + b: ordok byte.
; One thread per block, 128 x 1 groups (8160 blocks); a block without events in its 5x5 stops after channel 0.
; table: +0x2D0 V#ORD (bins at 0, x 4 bytes, channel k at k x 8160)
target triple = "amdgcn--"
declare i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float>, <4 x i32>, i32, i32, i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i8(i32, <4 x i32>, i32, i32, i32 immarg)
declare i32 @llvm.smax.i32(i32, i32)
declare i32 @llvm.smin.i32(i32, i32)
declare float @llvm.maxnum.f32(float, float)
declare float @llvm.sqrt.f32(float)

define internal float @hyp(float %x, float %y) alwaysinline {
  %xx = fmul float %x, %x
  %yy = fmul float %y, %y
  %ss = fadd float %xx, %yy
  %h = call float @llvm.sqrt.f32(float %ss)       ; sum of squares >= 0
  ret float %h
}

; a / b, b >= 1e-6 (the model's division)
define internal float @dv(float %a, float %b) alwaysinline {
  %r = fdiv float %a, %b
  ret float %r
}

; channel k summed over the in-image blocks of the 5x5 around (bx, by)
define internal i32 @box(<4 x i32> %vor, i32 %k, i32 %bx, i32 %by) alwaysinline {
entry:
  %x0a = sub i32 %bx, 2
  %x0 = call i32 @llvm.smax.i32(i32 %x0a, i32 0)
  %x1a = add i32 %bx, 2
  %x1 = call i32 @llvm.smin.i32(i32 %x1a, i32 119)
  %y0a = sub i32 %by, 2
  %y0 = call i32 @llvm.smax.i32(i32 %y0a, i32 0)
  %y1a = add i32 %by, 2
  %y1 = call i32 @llvm.smin.i32(i32 %y1a, i32 67)
  %kb = mul i32 %k, 8160
  br label %ly
ly:
  %y = phi i32 [ %y0, %entry ], [ %yn, %lxe ]
  %sy = phi i32 [ 0, %entry ], [ %sxn, %lxe ]
  %yr = mul i32 %y, 120
  %ybase = add i32 %kb, %yr
  br label %lx
lx:
  %x = phi i32 [ %x0, %ly ], [ %xn, %lx ]
  %sx = phi i32 [ %sy, %ly ], [ %sxa, %lx ]
  %i = add i32 %ybase, %x
  %o = shl i32 %i, 2
  %v = call i32 @llvm.amdgcn.raw.buffer.load.i32(<4 x i32> %vor, i32 %o, i32 0, i32 0)
  %sxa = add i32 %sx, %v
  %xn = add i32 %x, 1
  %xm = icmp sle i32 %xn, %x1
  br i1 %xm, label %lx, label %lxe
lxe:
  %sxn = phi i32 [ %sxa, %lx ]
  %yn = add i32 %y, 1
  %ym = icmp sle i32 %yn, %y1
  br i1 %ym, label %ly, label %done
done:
  %r = phi i32 [ %sxn, %lxe ]
  ret i32 %r
}

; block (bx, by) -> (mf.x, mf.y, mb.x, mb.y), ordok in the result's second member
define internal { <4 x float>, i32 } @omb(<4 x i32> %vor, i32 %bx, i32 %by) alwaysinline {
entry:
  %S0 = call i32 @box(<4 x i32> %vor, i32 0, i32 %bx, i32 %by)
  %none = icmp eq i32 %S0, 0                         ; no event near: every channel is 0 -> mf = mb = 0, not valid
  br i1 %none, label %zero, label %go
zero:
  ret { <4 x float>, i32 } zeroinitializer
go:
  %S1 = call i32 @box(<4 x i32> %vor, i32 1, i32 %bx, i32 %by)
  %S2 = call i32 @box(<4 x i32> %vor, i32 2, i32 %bx, i32 %by)
  %S3 = call i32 @box(<4 x i32> %vor, i32 3, i32 %bx, i32 %by)
  %S4 = call i32 @box(<4 x i32> %vor, i32 4, i32 %bx, i32 %by)
  %S5 = call i32 @box(<4 x i32> %vor, i32 5, i32 %bx, i32 %by)
  %S6 = call i32 @box(<4 x i32> %vor, i32 6, i32 %bx, i32 %by)
  %S7 = call i32 @box(<4 x i32> %vor, i32 7, i32 %bx, i32 %by)
  %S8 = call i32 @box(<4 x i32> %vor, i32 8, i32 %bx, i32 %by)
  %S9 = call i32 @box(<4 x i32> %vor, i32 9, i32 %bx, i32 %by)
  %n = sitofp i32 %S0 to float
  %f1 = sitofp i32 %S1 to float
  %f2 = sitofp i32 %S2 to float
  %f3 = sitofp i32 %S3 to float
  %f4 = sitofp i32 %S4 to float
  %f5 = sitofp i32 %S5 to float
  %f6 = sitofp i32 %S6 to float
  %f7 = sitofp i32 %S7 to float
  %f8 = sitofp i32 %S8 to float
  %f9 = sitofp i32 %S9 to float
  %s1 = fmul float %f1, 0x3FB0000000000000 ; / 16
  %s2 = fmul float %f2, 0x3FB0000000000000
  %s3 = fmul float %f3, 0x3FB0000000000000
  %s4 = fmul float %f4, 0x3FB0000000000000
  %s7 = fmul float %f7, 0x3FB0000000000000
  %s8 = fmul float %f8, 0x3FB0000000000000
  %s9 = fmul float %f9, 0x3F70000000000000 ; / 256
  %n_ = call float @llvm.maxnum.f32(float %n, float 0x3EB0C6F7A0000000) ; 1e-6
  %mfx = call float @dv(float %s1, float %n_)
  %mfy = call float @dv(float %s2, float %n_)
  %mbx = call float @dv(float %s3, float %n_)
  %mby = call float @dv(float %s4, float %n_)
  %q5 = call float @dv(float %f5, float %n_)
  %q6 = call float @dv(float %f6, float %n_)
  %mfxx = fmul float %mfx, %mfx
  %mfyy = fmul float %mfy, %mfy
  %mf2 = fadd float %mfxx, %mfyy
  %mbxx = fmul float %mbx, %mbx
  %mbyy = fmul float %mby, %mby
  %mb2 = fadd float %mbxx, %mbyy
  %vf0 = fsub float %q5, %mf2
  %vf = call float @llvm.maxnum.f32(float %vf0, float 0.0)
  %vb0 = fsub float %q6, %mb2
  %vb = call float @llvm.maxnum.f32(float %vb0, float 0.0)
  %sf = call float @llvm.sqrt.f32(float %vf)       ; >= 0
  %sb = call float @llvm.sqrt.f32(float %vb)       ; >= 0
  %ag0 = call float @hyp(float %s7, float %s8)
  %s9c = call float @llvm.maxnum.f32(float %s9, float 0x3EB0C6F7A0000000)
  %agree = call float @dv(float %ag0, float %s9c)
  %dx = fsub float %mfx, %mbx
  %dy = fsub float %mfy, %mby
  %dfb = call float @hyp(float %dx, float %dy)
  %nf = call float @hyp(float %mfx, float %mfy)
  %nb = call float @hyp(float %mbx, float %mby)
  %t15 = fmul float %nf, 0x3FC3333340000000 ; .15
  %tol = call float @llvm.maxnum.f32(float %t15, float 2.0)
  %tol2 = fmul float %tol, 2.0
  %tf30 = fmul float %nf, 0x3FD3333340000000 ; .3
  %tf = call float @llvm.maxnum.f32(float %tf30, float 4.0)
  %tb30 = fmul float %nb, 0x3FD3333340000000
  %tb = call float @llvm.maxnum.f32(float %tb30, float 4.0)
  %c0 = fcmp oge float %n, 1.0
  %c1 = fcmp ogt float %dfb, %tol2
  %c2 = fcmp oge float %agree, 0.5
  %c3 = fcmp ole float %sf, %tf
  %c4 = fcmp ole float %sb, %tb
  %a01 = and i1 %c0, %c1
  %a23 = and i1 %c2, %c3
  %a = and i1 %a01, %a23
  %ok = and i1 %a, %c4
  %oki = zext i1 %ok to i32
  %r0 = insertelement <4 x float> undef, float %mfx, i32 0
  %r1 = insertelement <4 x float> %r0, float %mfy, i32 1
  %r2 = insertelement <4 x float> %r1, float %mbx, i32 2
  %r3 = insertelement <4 x float> %r2, float %mby, i32 3
  %v0 = insertvalue { <4 x float>, i32 } undef, <4 x float> %r3, 0
  %v1 = insertvalue { <4 x float>, i32 } %v0, i32 %oki, 1
  ret { <4 x float>, i32 } %v1
}

define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {
entry:
  %g64 = shl i32 %gx, 6
  %t = add i32 %g64, %tid
  %in = icmp ult i32 %t, 8160
  br i1 %in, label %work, label %exit
work:
  %por = getelementptr i8, ptr addrspace(4) %tbl, i64 720
  %vor = load <4 x i32>, ptr addrspace(4) %por, align 16, !invariant.load !0
  %by = udiv i32 %t, 120
  %br = mul i32 %by, 120
  %bx = sub i32 %t, %br
  %r = call { <4 x float>, i32 } @omb(<4 x i32> %vor, i32 %bx, i32 %by)
  %m = extractvalue { <4 x float>, i32 } %r, 0
  %ok = extractvalue { <4 x float>, i32 } %r, 1
  %t16 = shl i32 %t, 4
  %om = add i32 %t16, 344064                          ; 0x54000
  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> %m, <4 x i32> %vor, i32 %om, i32 0, i32 0)
  %oo = add i32 %t, 475136                            ; 0x74000
  call void @llvm.amdgcn.raw.buffer.store.i8(i32 %ok, <4 x i32> %vor, i32 %oo, i32 0, i32 0)
  br label %exit
exit:
  ret void
}

attributes #0 = { "amdgpu-flat-work-group-size"="64,64" "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
!0 = !{}
