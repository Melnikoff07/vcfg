"""Lower canvas gfx700 kernels (LLVM IR from classic/canvas/emit.py) to x86-64.

The kernel body is compiled unchanged by clang. Only the AMDGPU entry ABI,
the address spaces and the amdgcn intrinsics are replaced: the intrinsics
become small IR wrappers that call the bounds-checked runtime in rt.c.
A construct this lowering does not know fails the build (fail closed).
"""
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LLVM = Path('C:/vcfg-work/toolchain_22_1_8_codex/llvm/bin')
HERE = Path(__file__).resolve().parent
WIN = os.name == 'nt'
CLANG = str(LLVM / 'clang.exe') if WIN else (shutil.which('clang-22') or shutil.which('clang') or 'clang')
TRIPLE = 'x86_64-pc-windows-msvc' if WIN else subprocess.run([CLANG, '-dumpmachine'], capture_output=True, text=True, check=True).stdout.strip()

PRELUDE = r'''
declare i32 @rt_ld16(i32,i32,i32,i32)
declare i32 @rt_ld32(i32,i32,i32,i32)
declare void @rt_st16(i32,i32,i32,i32,i32)
declare void @rt_st32(i32,i32,i32,i32,i32)
declare i32 @rt_ld8(i32,i32,i32,i32)
declare void @rt_st8(i32,i32,i32,i32,i32)
declare i32 @rt_sld(i32,i32,i32)
declare void @rt_img_load(i32,i32,i32,i32,ptr)
declare void @rt_img_sample(i32,float,float,i32,ptr)
declare void @rt_img_store(float,float,float,float,i32,i32,i32,i32)
declare void @rt_barrier()
declare i32 @rt_atomax(i32,i32,i32,i32,i32)
declare i32 @rt_swizzle(i32,i32)
define internal i16 @w.raw.buffer.load.i16(<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %r = call i32 @rt_ld16(i32 %b,i32 %n,i32 %v,i32 %s)
  %t = trunc i32 %r to i16
  ret i16 %t
}
define internal float @w.raw.buffer.load.f32(<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %r = call i32 @rt_ld32(i32 %b,i32 %n,i32 %v,i32 %s)
  %t = bitcast i32 %r to float
  ret float %t
}
define internal i32 @w.raw.buffer.load.i32(<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %r = call i32 @rt_ld32(i32 %b,i32 %n,i32 %v,i32 %s)
  ret i32 %r
}
define internal void @w.raw.buffer.store.i32(i32 %x,<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  call void @rt_st32(i32 %x,i32 %b,i32 %n,i32 %v,i32 %s)
  ret void
}
define internal i32 @w.raw.buffer.atomic.umax.i32(i32 %x,<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %r = call i32 @rt_atomax(i32 %x,i32 %b,i32 %n,i32 %v,i32 %s)
  ret i32 %r
}
define internal void @w.raw.buffer.store.i16(i16 %x,<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %z = zext i16 %x to i32
  call void @rt_st16(i32 %z,i32 %b,i32 %n,i32 %v,i32 %s)
  ret void
}
define internal i8 @w.raw.buffer.load.i8(<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %r = call i32 @rt_ld8(i32 %b,i32 %n,i32 %v,i32 %s)
  %t = trunc i32 %r to i8
  ret i8 %t
}
define internal void @w.raw.buffer.store.i8(i8 %x,<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %z = zext i8 %x to i32
  call void @rt_st8(i32 %z,i32 %b,i32 %n,i32 %v,i32 %s)
  ret void
}
define internal void @w.raw.buffer.store.f32(float %x,<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %z = bitcast float %x to i32
  call void @rt_st32(i32 %z,i32 %b,i32 %n,i32 %v,i32 %s)
  ret void
}
define internal void @w.raw.buffer.store.v4f32(<4 x float> %x,<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %xi = bitcast <4 x float> %x to <4 x i32>
  %x0 = extractelement <4 x i32> %xi,i32 0
  %x1 = extractelement <4 x i32> %xi,i32 1
  %x2 = extractelement <4 x i32> %xi,i32 2
  %x3 = extractelement <4 x i32> %xi,i32 3
  %v1 = add i32 %v,4
  %v2 = add i32 %v,8
  %v3 = add i32 %v,12
  call void @rt_st32(i32 %x0,i32 %b,i32 %n,i32 %v,i32 %s)
  call void @rt_st32(i32 %x1,i32 %b,i32 %n,i32 %v1,i32 %s)
  call void @rt_st32(i32 %x2,i32 %b,i32 %n,i32 %v2,i32 %s)
  call void @rt_st32(i32 %x3,i32 %b,i32 %n,i32 %v3,i32 %s)
  ret void
}
define internal <2 x i32> @w.raw.buffer.load.v2i32(<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %v1 = add i32 %v,4
  %x0 = call i32 @rt_ld32(i32 %b,i32 %n,i32 %v,i32 %s)
  %x1 = call i32 @rt_ld32(i32 %b,i32 %n,i32 %v1,i32 %s)
  %p0 = insertelement <2 x i32> poison,i32 %x0,i32 0
  %p1 = insertelement <2 x i32> %p0,i32 %x1,i32 1
  ret <2 x i32> %p1
}
define internal void @w.raw.buffer.store.v2i32(<2 x i32> %x,<4 x i32> %d,i32 %v,i32 %s,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %x0 = extractelement <2 x i32> %x,i32 0
  %x1 = extractelement <2 x i32> %x,i32 1
  %v1 = add i32 %v,4
  call void @rt_st32(i32 %x0,i32 %b,i32 %n,i32 %v,i32 %s)
  call void @rt_st32(i32 %x1,i32 %b,i32 %n,i32 %v1,i32 %s)
  ret void
}
define internal i32 @w.s.buffer.load.i32(<4 x i32> %d,i32 %o,i32 %c) #9 {
  %b = extractelement <4 x i32> %d,i32 0
  %n = extractelement <4 x i32> %d,i32 2
  %r = call i32 @rt_sld(i32 %b,i32 %n,i32 %o)
  ret i32 %r
}
define internal float @w.s.buffer.load.f32(<4 x i32> %d,i32 %o,i32 %c) #9 {
  %r = call i32 @w.s.buffer.load.i32(<4 x i32> %d,i32 %o,i32 %c)
  %t = bitcast i32 %r to float
  ret float %t
}
@@VECTOR_LOADS@@
define internal <4 x float> @w.image.load.2d.v4f32.i32(i32 %m,i32 %x,i32 %y,<8 x i32> %t,i32 %a,i32 %b) #9 {
  %p = alloca <4 x float>,align 16
  %id = extractelement <8 x i32> %t,i32 0
  call void @rt_img_load(i32 %m,i32 %x,i32 %y,i32 %id,ptr %p)
  %r = load <4 x float>,ptr %p,align 16
  ret <4 x float> %r
}
define internal <4 x float> @w.image.sample.lz.2d.v4f32.f32(i32 %m,float %u,float %v,<8 x i32> %t,<4 x i32> %s,i1 %w,i32 %a,i32 %b) #9 {
  %p = alloca <4 x float>,align 16
  %id = extractelement <8 x i32> %t,i32 0
  call void @rt_img_sample(i32 %m,float %u,float %v,i32 %id,ptr %p)
  %r = load <4 x float>,ptr %p,align 16
  ret <4 x float> %r
}
define internal void @w.image.store.2d.v4f32.i32(<4 x float> %c,i32 %m,i32 %x,i32 %y,<8 x i32> %t,i32 %a,i32 %b) #9 {
  %id = extractelement <8 x i32> %t,i32 0
  %c0 = extractelement <4 x float> %c,i32 0
  %c1 = extractelement <4 x float> %c,i32 1
  %c2 = extractelement <4 x float> %c,i32 2
  %c3 = extractelement <4 x float> %c,i32 3
  call void @rt_img_store(float %c0,float %c1,float %c2,float %c3,i32 %m,i32 %x,i32 %y,i32 %id)
  ret void
}
; v_mad_f32: product rounded to FP32, then the sum; FTZ/DAZ come from MXCSR (rt_run).
define internal float @w.fmad.ftz.f32(float %a,float %b,float %c) #9 {
  %m = fmul float %a,%b
  %r = fadd float %m,%c
  ret float %r
}
define internal float @w.rcp.f32(float %x) #9 {
  %r = fdiv float 1.0,%x
  ret float %r
}
define internal i32 @w.ds.swizzle(i32 %v,i32 %p) #9 {
  %r = call i32 @rt_swizzle(i32 %v,i32 %p)
  ret i32 %r
}
define internal void @w.s.barrier() #9 {
  call void @rt_barrier()
  ret void
}
attributes #9 = { alwaysinline nounwind "denormal-fp-math-f32"="preserve-sign,preserve-sign" }
'''

def vector_loads():
    out = []
    for n in (2, 4, 8, 16):
        lines = [f'define internal <{n} x float> @w.s.buffer.load.v{n}f32(<4 x i32> %d,i32 %o,i32 %c) #9 {{']
        prev = 'poison'
        for j in range(n):
            lines.append(f'  %o{j} = add i32 %o,{4*j}')
            lines.append(f'  %e{j} = call float @w.s.buffer.load.f32(<4 x i32> %d,i32 %o{j},i32 %c)')
            lines.append(f'  %q{j} = insertelement <{n} x float> {prev},float %e{j},i32 {j}')
            prev = f'%q{j}'
        lines += [f'  ret <{n} x float> {prev}', '}']
        out += lines
    return '\n'.join(out)

KNOWN = {'raw.buffer.load.i16', 'raw.buffer.load.f32', 'raw.buffer.store.i16', 'raw.buffer.store.f32',
         'raw.buffer.store.v4f32', 's.buffer.load.i32', 's.buffer.load.f32', 's.buffer.load.v2f32',
         's.buffer.load.v4f32', 's.buffer.load.v8f32', 's.buffer.load.v16f32', 'image.load.2d.v4f32.i32',
         'image.sample.lz.2d.v4f32.f32', 'image.store.2d.v4f32.i32', 'fmad.ftz.f32', 'rcp.f32', 's.barrier',
         'raw.buffer.load.i32', 'raw.buffer.store.i32', 'raw.buffer.load.v2i32', 'raw.buffer.store.v2i32',
         'raw.buffer.atomic.umax.i32',
         'raw.buffer.load.i8', 'raw.buffer.store.i8', 'ds.swizzle'}

def lower(text, name):
    out = []
    for line in text.splitlines():
        if line.startswith(';') or line.startswith('target triple'):
            continue
        if line.startswith('declare') and '@llvm.amdgcn.' in line:
            continue
        if line.startswith('attributes #0'):
            out.append('attributes #0 = { nounwind ' + ('"no-stack-arg-probe" ' if WIN else '') +
                       '"denormal-fp-math-f32"="preserve-sign,preserve-sign" }')
            continue
        if line.startswith('@norms'):
            m = re.match(r'@norms = internal addrspace\(3\) global \[(\d+) x float\] undef', line)
            assert m and int(m.group(1)) <= 8192, line                 # rt.c norms[8192]
            out.append(f'@norms = external global [{m.group(1)} x float], align 16')
            continue
        if line.startswith('define amdgpu_cs void @main('):
            assert line == 'define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {', line
            exp = 'dllexport ' if WIN else ''
            out.append(f'define {exp}void @k_{name}(ptr %tbl, i32 %gx, i32 %gy, i32 %tid) #0 {{')
            continue
        for used in re.findall(r'@llvm\.amdgcn\.([\w.]+)\(', line):
            if used not in KNOWN:
                raise ValueError(f'{name}: unsupported intrinsic {used}')
        line = line.replace('@llvm.amdgcn.', '@w.')
        line = line.replace('ptr addrspace(4)', 'ptr').replace('ptr addrspace(3)', 'ptr')
        if 'addrspace' in line or 'amdgpu' in line:
            raise ValueError(f'{name}: unsupported construct: {line}')
        out.append(line)
    return f'target triple = "{TRIPLE}"\n' + '\n'.join(out) + '\n' + PRELUDE.replace('@@VECTOR_LOADS@@', vector_loads())

def clang(args):
    isa = ('-msse4.1', '-mf16c') if 'x86_64' in TRIPLE else ()
    pic = () if WIN else ('-fPIC',)
    subprocess.run([CLANG, f'--target={TRIPLE}', '-O2', *isa, *pic,
                    '-fno-builtin', '-ffp-contract=off', '-Wno-override-module', *args], check=True, capture_output=True, text=True)

def build_dll(ir_dir, names, out, linker, jobs=2):
    """Lower each named kernel, compile and link them with rt.c into out/kernels.dll (.so on POSIX)."""
    out.mkdir(parents=True, exist_ok=True)
    def one(name):
        src = out / f'{name}.ll'
        src.write_text(lower((ir_dir / f'{name}.ll').read_text(), name))
        clang(['-c', str(src), '-o', str(out / f'{name}.obj')])
    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(one, names))
    clang(['-ffreestanding', '-c', str(HERE / 'rt.c'), '-o', str(out / 'rt.obj')])
    objs = [str(out / 'rt.obj'), *[str(out / f'{n}.obj') for n in names]]
    if WIN:
        dll = out / 'kernels.dll'
        subprocess.run([str(linker), '/dll', '/noentry', '/nodefaultlib', f'/out:{dll}', *objs], check=True)
    else:
        dll = out / 'kernels.so'
        subprocess.run([CLANG, f'--target={TRIPLE}', '-shared', '-Wl,-Bsymbolic', '-nostdlib', '-o', str(dll), *objs], check=True)
    return dll
