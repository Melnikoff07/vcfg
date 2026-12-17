"""Emit the table-pointer gfx700 kernels for the canvas schedule."""
import re
import struct

from graph import H,W,FULL_H,FULL_W

TEXTURES={'a':0,'b':32,'mid':64,'history':96,'flow':128,'mask':160,'hud':192,
          'a4':256,'b4':288,'ga4':320,'gb4':352,'corrected':384,'edge_guide':416,'zero':448}
SAMPLER=224
FLAGS=240
BUFFER_BASE=480

DECLS="""target triple = "amdgcn--"
declare i16 @llvm.amdgcn.raw.buffer.load.i16(<4 x i32>,i32,i32,i32 immarg)
declare float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32>,i32,i32,i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.i16(i16,<4 x i32>,i32,i32,i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.f32(float,<4 x i32>,i32,i32,i32 immarg)
declare void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float>,<4 x i32>,i32,i32,i32 immarg)
declare i32 @llvm.amdgcn.s.buffer.load.i32(<4 x i32>,i32,i32 immarg)
declare float @llvm.amdgcn.s.buffer.load.f32(<4 x i32>,i32,i32 immarg)
declare <2 x float> @llvm.amdgcn.s.buffer.load.v2f32(<4 x i32>,i32,i32 immarg)
declare <4 x float> @llvm.amdgcn.s.buffer.load.v4f32(<4 x i32>,i32,i32 immarg)
declare <8 x float> @llvm.amdgcn.s.buffer.load.v8f32(<4 x i32>,i32,i32 immarg)
declare <16 x float> @llvm.amdgcn.s.buffer.load.v16f32(<4 x i32>,i32,i32 immarg)
declare float @llvm.amdgcn.fmad.ftz.f32(float,float,float)
declare float @llvm.amdgcn.rcp.f32(float)
declare float @llvm.exp2.f32(float)
declare float @llvm.floor.f32(float)
declare float @llvm.fabs.f32(float)
declare float @llvm.sqrt.f32(float)
declare void @llvm.amdgcn.s.barrier()
declare float @llvm.minnum.f32(float,float)
declare float @llvm.maxnum.f32(float,float)
declare i32 @llvm.smin.i32(i32,i32)
declare i32 @llvm.smax.i32(i32,i32)
declare <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 immarg,i32,i32,<8 x i32>,i32 immarg,i32 immarg)
declare void @llvm.amdgcn.image.store.2d.v4f32.i32(<4 x float>,i32 immarg,i32,i32,<8 x i32>,i32 immarg,i32 immarg)
declare <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 immarg,float,float,<8 x i32>,<4 x i32>,i1 immarg,i32 immarg,i32 immarg)
"""
LOWBIT_DECLS={
    'llvm.amdgcn.raw.buffer.load.i8':'declare i8 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32>,i32,i32,i32 immarg)',
    'llvm.amdgcn.raw.buffer.store.i8':'declare void @llvm.amdgcn.raw.buffer.store.i8(i8,<4 x i32>,i32,i32,i32 immarg)',
    'llvm.amdgcn.raw.buffer.store.i32':'declare void @llvm.amdgcn.raw.buffer.store.i32(i32,<4 x i32>,i32,i32,i32 immarg)',
    'llvm.rint.f32':'declare float @llvm.rint.f32(float)',
}

def f(value):
    v=struct.unpack('<f',struct.pack('<f',value))[0]
    return '0x'+struct.pack('>d',v).hex().upper()

class IR:
    def __init__(self,buffers,idx):
        self.buffers=buffers
        self.idx=idx
        self.entry=[]
        self.code=[]
        self.cached={}
        self.n=0
        self.gx=self.gy=1

    def e(self,line):
        self.code.append(line)

    def v(self,expr):
        self.n+=1
        name=f'%v{self.n}'
        self.e(f'  {name} = {expr}')
        return name

    def op(self,op,a,b,typ='i32'):return self.v(f'{op} {typ} {a},{b}')
    def fa(self,a,b):return self.op('fadd',a,b,'float')
    def fs(self,a,b):return self.op('fsub',a,b,'float')
    def fm(self,a,b):return self.op('fmul',a,b,'float')
    def fn(self,op,a):return self.v(f'call float @llvm.{op}.f32(float {a})')
    def cast(self,op,x,t1,t2):return self.v(f'{op} {t1} {x} to {t2}')
    def cf(self,x):return self.cast('sitofp',x,'i32','float')
    def compare(self,op,a,b,typ='i32'):return self.op(('f' if typ=='float' else 'i')+'cmp '+op,a,b,typ)
    def sel(self,p,a,b,t='float'):return self.v(f'select i1 {p},{t} {a},{t} {b}')
    def clip(self,x,lo,hi):
        y=self.v(f'call i32 @llvm.smax.i32(i32 {x},i32 {lo})')
        return self.v(f'call i32 @llvm.smin.i32(i32 {y},i32 {hi})')

    def desc(self,off,n=4):
        key=(off,n)
        if key not in self.cached:
            self.n+=1
            name=f'%d{self.n}'
            self.entry.extend([f'  {name}p = getelementptr i8,ptr addrspace(4) %tbl,i64 {off}',
                               f'  {name} = load <{n} x i32>,ptr addrspace(4) {name}p,align 16,!invariant.load !0'])
            self.cached[key]=name
        return self.cached[key]

    def flag(self,index):return self.v(f'extractelement <4 x i32> {self.desc(FLAGS)},i32 {index}')
    def vd(self,name):return self.desc(BUFFER_BASE+self.idx[name]*16)

    def read(self,name,index):
        if self.buffers[name].itemsize==1:
            return self.read8(name,index)
        half=self.buffers[name].itemsize==2
        d=self.vd(name)
        offset=self.op('shl',index,1 if half else 2)
        if not half:
            return self.v(f'call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> {d},i32 {offset},i32 0,i32 0)')
        bits=self.v(f'call i16 @llvm.amdgcn.raw.buffer.load.i16(<4 x i32> {d},i32 {offset},i32 0,i32 0)')
        return self.cast('fpext',self.cast('bitcast',bits,'i16','half'),'half','float')

    def store(self,name,index,value):
        if self.buffers[name].itemsize==1:
            d=self.vd(name)
            self.e(f'  call void @llvm.amdgcn.raw.buffer.store.i8(i8 {self.pack8(name,value)},<4 x i32> {d},i32 {index},i32 0,i32 0)')
            return
        half=self.buffers[name].itemsize==2
        d=self.vd(name)
        offset=self.op('shl',index,1 if half else 2)
        if half:
            bits=self.cast('bitcast',self.cast('fptrunc',value,'float','half'),'half','i16')
            self.e(f'  call void @llvm.amdgcn.raw.buffer.store.i16(i16 {bits},<4 x i32> {d},i32 {offset},i32 0,i32 0)')
        else:
            self.e(f'  call void @llvm.amdgcn.raw.buffer.store.f32(float {value},<4 x i32> {d},i32 {offset},i32 0,i32 0)')

    # lowbit (build.py --lowbit): 1-byte buffers, UNORM8 (x * 255 in [0, 1]) or SNORM8 (x * 127 in [-1, 1], signed); the
    # same values the RGBA8 / R8 UNORM T# of a texture-read buffer (canvas_live.h CV_LOWBIT) returns
    def read8(self,name,index):
        signed=self.buffers[name].signed
        bits=self.v(f'call i8 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> {self.vd(name)},i32 {index},i32 0,i32 0)')
        x=self.cast('sext' if signed else 'zext',bits,'i8','i32')
        x=self.cast('sitofp' if signed else 'uitofp',x,'i32','float')
        return self.fm(x,f(1/127 if signed else 1/255))

    def pack8(self,name,value,width='i8'):
        signed=self.buffers[name].signed
        q=self.fn('rint',self.fm(self.clampf(value,-1 if signed else 0,1),f(127 if signed else 255)))
        return self.cast('fptosi' if signed else 'fptoui',q,'float',width)

    def tex(self,name,x,y,sample=False,mask=15):
        assert mask in (1,3,7,15),f'non-contiguous dmask {mask} shifts packed channel indices'
        if name=='a' and getattr(self,'ay',False):
            return self.tex_ay(x,y,sample)
        d=self.desc(TEXTURES[name],8)
        if sample:
            sam=self.desc(SAMPLER)
            return self.v(f'call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 {mask},float {x},float {y},<8 x i32> {d},<4 x i32> {sam},i1 false,i32 0,i32 0)')
        return self.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 {mask},i32 {x},i32 {y},<8 x i32> {d},i32 0,i32 0)')

    def tex_ay(self,x,y,sample):
        """pc-lite variant (build.py VHY): frame A kept as Y (T# a: R8 1920x1080) + CoCg (T# history: RG8 960x540, each
        + .5), YCoCg -> RGB clamped to [0, 1]. A point load (x, y) reads Y exactly and samples CoCg at the pixel centre
        (bilinear chroma), a sample (u, v) samples both. self.ay_y = the raw Y of the last call."""
        sam=self.desc(SAMPLER)
        ty=self.desc(TEXTURES['a'],8)
        tc=self.desc(TEXTURES['history'],8)
        if sample:
            u,v=x,y
            yc=self.v(f'call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 1,float {u},float {v},<8 x i32> {ty},<4 x i32> {sam},i1 false,i32 0,i32 0)')
        else:
            yc=self.v(f'call <4 x float> @llvm.amdgcn.image.load.2d.v4f32.i32(i32 1,i32 {x},i32 {y},<8 x i32> {ty},i32 0,i32 0)')
            u=self.fm(self.fa(self.cf(x),f(.5)),f(1/FULL_W))
            v=self.fm(self.fa(self.cf(y),f(.5)),f(1/FULL_H))
        cc=self.v(f'call <4 x float> @llvm.amdgcn.image.sample.lz.2d.v4f32.f32(i32 3,float {u},float {v},<8 x i32> {tc},<4 x i32> {sam},i1 false,i32 0,i32 0)')
        yy=self.channel(yc,0)
        co=self.fs(self.channel(cc,0),f(.5))
        cg=self.fs(self.channel(cc,1),f(.5))
        t=self.fs(yy,cg)
        rgb=[self.clampf(self.fa(t,co),0,1),self.clampf(self.fa(yy,cg),0,1),self.clampf(self.fs(t,co),0,1)]
        self.ay_y=yy
        return self.vec(rgb+[f(1)])

    def tstore(self,name,x,y,color):
        d=self.desc(TEXTURES[name],8)
        if name=='mid' and getattr(self,'mid720',False):
            # 720p variant (build.py V720): the 1080p pixel (x, y) with x % 3 != 2 and y % 3 != 2 goes to
            # (x - x / 3, y - y / 3) of the 1280x720 surface (nearest decimation 3:2), the other 5 of 9 are not stored
            self.n+=1
            tag=self.n
            keep=self.op('and',self.compare('ne',self.op('urem',x,3),2),self.compare('ne',self.op('urem',y,3),2),'i1')
            x=self.op('sub',x,self.op('udiv',x,3))
            y=self.op('sub',y,self.op('udiv',y,3))
            self.e(f'  br i1 {keep},label %m720s{tag},label %m720e{tag}')
            self.e(f'm720s{tag}:')
            self.e(f'  call void @llvm.amdgcn.image.store.2d.v4f32.i32(<4 x float> {color},i32 15,i32 {x},i32 {y},<8 x i32> {d},i32 0,i32 0)')
            self.e(f'  br label %m720e{tag}')
            self.e(f'm720e{tag}:')
            return
        self.e(f'  call void @llvm.amdgcn.image.store.2d.v4f32.i32(<4 x float> {color},i32 15,i32 {x},i32 {y},<8 x i32> {d},i32 0,i32 0)')

    def channel(self,color,c):return self.v(f'extractelement <4 x float> {color},i32 {c}')
    def vec(self,values):
        x='poison'
        for j,y in enumerate(values):x=self.v(f'insertelement <4 x float> {x},float {y},i32 {j}')
        return x

    def clampf(self,v,lo,hi):
        lo=self.v(f'call float @llvm.maxnum.f32(float {v},float {f(lo)})')
        return self.v(f'call float @llvm.minnum.f32(float {lo},float {f(hi)})')

    def store_vector(self,name,id,values):
        if self.buffers[name].itemsize==1:
            word=None
            for c,val in enumerate(values):
                b=self.op('and',self.pack8(name,val,'i32'),255)
                b=self.op('shl',b,8*c) if c else b
                word=self.op('or',word,b) if word else b
            self.e(f'  call void @llvm.amdgcn.raw.buffer.store.i32(i32 {word},<4 x i32> {self.vd(name)},i32 {self.op("shl",id,2)},i32 0,i32 0)')
            return
        if self.buffers[name].itemsize==2:
            for c,val in enumerate(values):
                self.store(name,self.op('add',self.op('shl',id,2),c),val)
            return
        d=self.vd(name)
        p=self.op('shl',id,4)
        value=self.vec(values)
        self.e(f'  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> {value},<4 x i32> {d},i32 {p},i32 0,i32 0)')

    def index(self,c,x,y,w,h):
        return self.op('add',self.op('add',self.op('mul',c,w*h),self.op('mul',y,w)),x)

    def lerp(self,a,b,t):return self.fa(a,self.fm(self.fs(b,a),t))
    def bilinear(self,name,c,x,y,w,h,raw=None):
        xx=self.fn('floor',x)
        yy=self.fn('floor',y)
        fx=self.fs(x,xx)
        fy=self.fs(y,yy)
        x0=self.cast('fptosi',xx,'float','i32')
        y0=self.cast('fptosi',yy,'float','i32')
        x1=self.clip(self.op('add',x0,1),0,w-1)
        y1=self.clip(self.op('add',y0,1),0,h-1)
        x0=self.clip(x0,0,w-1)
        y0=self.clip(y0,0,h-1)
        def tap(px,py):
            return raw(px,py) if raw else self.read(name,self.index(c,px,py,w,h))
        return self.lerp(self.lerp(tap(x0,y0),tap(x1,y0),fx),self.lerp(tap(x0,y1),tap(x1,y1),fx),fy)

    def gray(self,xyz):
        r,g,b=xyz
        return self.fa(self.fa(self.fm(r,f(.299)),self.fm(g,f(.587))),self.fm(b,f(.114)))

    def lds_store(self,off,value):
        self.lds=True
        p=self.v(f'getelementptr [720 x float],ptr addrspace(3) @norms,i32 0,i32 {off}')
        self.e(f'  store float {value},ptr addrspace(3) {p},align 4')

    def lds_load(self,off):
        self.lds=True
        p=self.v(f'getelementptr [720 x float],ptr addrspace(3) @norms,i32 0,i32 {off}')
        return self.v(f'load float,ptr addrspace(3) {p},align 4')

    def barrier(self):
        self.e('  call void @llvm.amdgcn.s.barrier()')

    def init(self,w,h,c=1,reset=None,reset_idx=0,label='work'):
        self.gx=(w*h+63)//64
        self.gy=c
        id=self.op('add',self.op('shl','%gx',6),'%tid')
        good=self.compare('ult',id,w*h)
        if reset:
            flag=self.read(reset,reset_idx)
            good=self.op('and',good,self.compare('oeq',flag,f(0),'float'),'i1')
        self.e(f'  br i1 {good},label %{label},label %exit')
        self.e(f'{label}:')
        return id,self.op('urem',id,w),self.op('udiv',id,w)

    def accumulate(self,tag,count,initial,body):
        """Run a bounded loop with float accumulators."""
        self.e(f'  br label %{tag}_pre')
        self.e(f'{tag}_pre:')
        self.e(f'  br label %{tag}')
        self.e(f'{tag}:')
        it=f'%{tag}_i'
        self.e(f'  {it} = phi i32 [0,%{tag}_pre],[%{tag}_next,%{tag}]')
        acc=[f'%{tag}_a{j}' for j in range(len(initial))]
        for j,(name,value) in enumerate(zip(acc,initial)):
            self.e(f'  {name} = phi float [{value},%{tag}_pre],[%{tag}_b{j},%{tag}]')
        mark=len(self.code)
        blocks=getattr(self,'blocks',0)
        new=body(it,acc)
        if getattr(self,'blocks',0)!=blocks:
            # the body opened blocks of its own (pcnet._vel on a gv_wide build): the back edge leaves from a latch
            self.e(f'  br label %{tag}_latch')
            self.e(f'{tag}_latch:')
            for j in range(mark-1-len(initial),mark):
                self.code[j]=self.code[j].replace(f',%{tag}]',f',%{tag}_latch]')
        for j,val in enumerate(new):
            self.e(f'  %{tag}_b{j} = fadd float {val},0.0')
        self.e(f'  %{tag}_next = add i32 {it},1')
        more=self.compare('ult',f'%{tag}_next',count)
        self.e(f'  br i1 {more},label %{tag},label %{tag}_done')
        self.e(f'{tag}_done:')
        return [f'%{tag}_b{j}' for j in range(len(initial))]

    def finish(self):
        size=getattr(self,'lds_floats',720)
        lds=f'@norms = internal addrspace(3) global [{size} x float] undef, align 16\n' if getattr(self,'lds',False) else ''
        decls=DECLS+getattr(self,'decls','')
        body='\n'.join(self.entry+self.code)
        # lowbit / int8w intrinsics: declared only where used, once, and only in those builds (the default .ll stays
        # byte-identical; LLVM declares the intrinsics a default kernel calls without a declare, e.g. depth_near)
        if getattr(self,'int8w',False) or any(getattr(b,'itemsize',0)==1 for b in self.buffers.values()):
            for name,line in LOWBIT_DECLS.items():
                if f'@{name}(' in body and f'@{name}(' not in decls:
                    decls+=line+'\n'
        return ('; user_sgprs=2\n; tgid_y=1\n'+decls+lds+
            'define amdgpu_cs void @main(ptr addrspace(4) inreg %tbl, i32 inreg %gx, i32 inreg %gy, i32 %tid) #0 {\nentry:\n'+
            body+
            '\n  br label %exit\nexit:\n  ret void\n}\n!0 = !{}\n'+
            'attributes #0 = { nounwind "amdgpu-flat-work-group-size"="64,64" '+
            # pc-lite Y + CoCg variants: two samples per A candidate; the 64-VGPR budget (build.py) as an allocation target
            ('"amdgpu-waves-per-eu"="4" ' if getattr(self,'ay',False) else '')+
            '"denormal-fp-math-f32"="preserve-sign,preserve-sign" }\n')

def conv_dims(buffers,s):
    ci,h,w=buffers[s['inputs'][0]].shape
    co,oh,ow=buffers[s['outputs'][0]].shape
    return s.get('input_channels',ci),h,w,co,oh,ow

WAVES_WANTED=150
LDS_SUMS=648      # partial sums of the small path follow the weights in @norms

def conv_plan(buffers,s):
    """Lane layout and FP32 weight order of one convolution.

    Every output keeps the arithmetic of the c2bf11c kernels: K partial chains
    over c = step*K + k (K = 1 on grids above 128 pixels), the taps in the same
    order, a +0.0 after every step, the same pairwise sum of the chains, bias,
    beta, skip and leaky ReLU. Only the lane that computes an output changes.

    Big grids: a wave owns an 8x8 tile (of one phase for the 4x4
    deconvolutions) and M output channels per lane; its weights are
    wave-uniform scalar loads of FP32 values laid out [phase][group][ci][tap][M].
    Small grids (<= 128 px): a wave owns one output channel (and phase), its
    lanes are T pixels x K chains as before, and the channel's FP32 weights
    [phase][co][ci][tap] are copied once into LDS.
    """
    ci,h,w,co,oh,ow=conv_dims(buffers,s)
    phases=4 if s['deconv'] else 1
    taps=4 if s['deconv'] else 9
    if ow*oh<=128:
        K=8 if ow*oh==8 else (2 if ci%4 else 4)
        per=ow*oh//phases
        T=min(64//K,per)
        assert per%T==0 and ci*taps<=LDS_SUMS and T*K<=720-LDS_SUMS,(s['name'],per,T)
        return dict(small=True,K=K,M=1,phases=phases,taps=taps,T=T,waves=per//T,
                    gx=phases*(per//T),gy=co,ci=ci,co=co)
    pw,ph=(ow//2,oh//2) if s['deconv'] else (ow,oh)
    assert pw%8==0 and ph%8==0,(s['name'],pw,ph)
    tiles=(pw//8)*(ph//8)
    M=next((m for m in (4,2) if co%m==0 and phases*tiles*co//m>=WAVES_WANTED),1)
    return dict(small=False,K=1,M=M,phases=phases,taps=taps,tiles=tiles,tiles_x=pw//8,
                gx=phases*tiles,gy=co//M,ci=ci,co=co)

def conv_tap_order(s):
    """(dy, dx) tap order of the old kernels and the kernel index of each tap per phase."""
    if not s['deconv']:
        return [[dy*3+dx for dy in range(3) for dx in range(3)]]
    return [[((1-py)+2*dy)*4+(1-px)+2*dx for dy in range(2) for dx in range(2)]
            for py in range(2) for px in range(2)]

def conv_weights32(weight,plan,s):
    """weight[co][ci][kk] (FP16 values) -> FP32 in the load order of the kernel."""
    import numpy as np
    co,ci=plan['co'],plan['ci']
    M=plan['M']
    out=[]
    for order in conv_tap_order(s):
        w=weight[:,:,order].astype(np.float32)               # co, ci, taps
        w=w.reshape(co//M,M,ci,len(order)).transpose(0,2,3,1) # group, ci, taps, M
        out.append(w.ravel())
    return np.concatenate(out)

def scalar_floats(k,desc,off,n):
    """n consecutive FP32 values at a wave-uniform byte offset, widest loads first."""
    values=[]
    at=0
    while at<n:
        width=next(p for p in (16,8,4,2,1) if p<=n-at)
        o=off if at==0 else k.op('add',off,4*at)
        if width==1:
            values.append(k.v(f'call float @llvm.amdgcn.s.buffer.load.f32(<4 x i32> {desc},i32 {o},i32 0)'))
        else:
            vec=k.v(f'call <{width} x float> @llvm.amdgcn.s.buffer.load.v{width}f32(<4 x i32> {desc},i32 {o},i32 0)')
            values.extend(k.v(f'extractelement <{width} x float> {vec},i32 {j}') for j in range(width))
        at+=width
    return values

PREFETCH=2

def pingpong(k,n,load,compute,acc_n,depth=PREFETCH):
    """Steps 0..n-1 of a convolution loop, depth+1 per iteration (plus a tail).

    The data of step s+depth (load(index) -> [(value, type)]) is loaded into a
    free one of depth+1 register sets before step s is computed, so its wait
    overlaps the arithmetic of the depth steps in between, and no register copy
    (with its full wait) sits on the loop edge. Every step ends with +0.0 on
    each accumulator, as in the old loops."""
    U=depth+1
    assert n>=U
    def clamp(i):
        return k.v(f'call i32 @llvm.smin.i32(i32 {i},i32 {n-1})')
    first=[load(i) for i in range(depth)]
    k.e('  br label %channels_pre')
    k.e('channels_pre:')
    k.e('  br label %channels')
    k.e('channels:')
    k.e('  %ch_it = phi i32 [0,%channels_pre],[%ch_next,%channels]')
    acc=[f'%ch_a{j}' for j in range(acc_n)]
    for j,a in enumerate(acc):
        k.e(f'  {a} = phi float [{f(0)},%channels_pre],[@@A{j}@@,%channels]')
    sets=[None]*U
    for i,data in enumerate(first):
        sets[i]=[]
        for j,(v,t) in enumerate(data):
            sets[i].append((f'%ch_d{i}_{j}',t))
            k.e(f'  %ch_d{i}_{j} = phi {t} [{v},%channels_pre],[@@D{i}_{j}@@,%channels]')
    s0=k.op('mul','%ch_it',U)
    vals=list(acc)
    for j in range(U):
        step=k.op('add',s0,j) if j else s0
        sets[(j+depth)%U]=load(clamp(k.op('add',step,depth)))
        vals=[k.fa(v,f(0)) for v in compute(step,[v for v,_ in sets[j]],vals)]
    fill={f'@@A{j}@@':vals[j] for j in range(acc_n)}
    for i in range(depth):
        fill.update({f'@@D{i}_{j}@@':v for j,(v,_) in enumerate(sets[i])})
    for i,line in enumerate(k.code):
        if '@@' in line:
            k.code[i]=re.sub(r'@@\w+@@',lambda m:fill[m.group(0)],line)
    k.e('  %ch_next = add i32 %ch_it,1')
    more=k.compare('ult','%ch_next',n//U)
    k.e(f'  br i1 {more},label %channels,label %channels_done')
    k.e('channels_done:')
    for i in range(n%U):
        vals=[k.fa(v,f(0)) for v in compute(n-n%U+i,[v for v,_ in sets[i]],vals)]
    return vals

def convolution(k,s):
    inp=s['inputs'][0]
    ci,h,w,co,oh,ow=conv_dims(k.buffers,s)
    plan=conv_plan(k.buffers,s)
    s['conv_plan']={n:plan[n] for n in ('small','K','M','gx','gy')}
    stride=s['stride']
    wd=k.vd('weights')
    idesc=k.vd(inp)
    taps_n=plan['taps']
    M,K=plan['M'],plan['K']
    small=plan['small']
    k.gx,k.gy=plan['gx'],plan['gy']
    r_idx=1 if s['name'].startswith('encode_0_') else 0
    flag=k.read('reset_flag',r_idx)
    good=k.compare('oeq',flag,f(0),'float')
    k.e(f'  br i1 {good},label %work,label %exit')
    k.e('work:')
    if small:
        T,waves=plan['T'],plan['waves']
        phase=k.op('udiv','%gx',waves) if plan['phases']>1 else 0
        lane_p=k.op('and','%tid',T-1)
        # T*K < 64 only for the smallest deconvolution: the extra lanes repeat
        # the first ones (same values, same LDS slots) and store nothing.
        lane_k=k.op('and',k.op('lshr','%tid',T.bit_length()-1),K-1)
        p=k.op('add',k.op('mul',k.op('urem','%gx',waves),T),lane_p) if waves>1 else lane_p
        if s['deconv']:
            X=k.op('urem',p,ow//2)
            Y=k.op('udiv',p,ow//2)
        else:
            x=k.op('urem',p,ow)
            y=k.op('udiv',p,ow)
    else:
        tiles=plan['tiles']
        tile=k.op('urem','%gx',tiles) if plan['phases']>1 else '%gx'
        phase=k.op('udiv','%gx',tiles) if plan['phases']>1 else 0
        tx=k.op('add',k.op('shl',k.op('urem',tile,plan['tiles_x']),3),k.op('and','%tid',7))
        ty=k.op('add',k.op('shl',k.op('udiv',tile,plan['tiles_x']),3),k.op('lshr','%tid',3))
        if s['deconv']:
            X,Y=tx,ty
        else:
            x,y=tx,ty
    if s['deconv']:
        px=k.op('and',phase,1) if plan['phases']>1 else 0
        py=k.op('lshr',phase,1) if plan['phases']>1 else 0
        x=k.op('add',k.op('shl',X,1),px)
        y=k.op('add',k.op('shl',Y,1),py)
    # Tap addresses: same clamped index and validity as the old kernels.
    taps=[]
    for dy in range(2 if s['deconv'] else 3):
        for dx in range(2 if s['deconv'] else 3):
            if s['deconv']:
                ix=k.op('sub',k.op('add',X,px),dx)
                iy=k.op('sub',k.op('add',Y,py),dy)
            else:
                ix=k.op('add',k.op('mul',x,stride),dx-1)
                iy=k.op('add',k.op('mul',y,stride),dy-1)
            valid=k.op('and',k.compare('ult',ix,w),k.compare('ult',iy,h),'i1')
            safe=k.op('add',k.op('mul',k.clip(iy,0,h-1),w),k.clip(ix,0,w-1))
            taps.append((valid,k.op('shl',safe,1)))
    plane=h*w*2
    start=s.get('input_start',0)
    wstride=taps_n*M*4
    groups=plan['co']//M
    group_index=k.op('add',k.op('mul',phase,groups),'%gy') if plan['phases']>1 else '%gy'
    wbase=k.op('add',k.op('mul',group_index,ci*wstride),s['w32']) if 'w32' in s else None
    def expand(bits):
        return k.cast('fpext',k.cast('bitcast',bits,'i16','half'),'half','float')
    def fmad(p,wv,a):
        return k.v(f'call float @llvm.amdgcn.fmad.ftz.f32(float {p},float {wv},float {a})')
    def load16(voff,so):
        return k.v(f'call i16 @llvm.amdgcn.raw.buffer.load.i16(<4 x i32> {idesc},i32 {voff},i32 {so},i32 0)')
    if not small:
        prefetch_w=wstride<=18*4
        def load(c):
            so=k.op('mul',k.op('add',c,start),plane) if start else k.op('mul',c,plane)
            data=[(load16(voff,so),'i16') for _,voff in taps]
            if prefetch_w:
                data+=[(v,'float') for v in scalar_floats(k,wd,k.op('add',wbase,k.op('mul',c,wstride)),taps_n*M)]
            return data
        def compute(c,cur,vals):
            wc=cur[taps_n:] if prefetch_w else scalar_floats(k,wd,k.op('add',wbase,k.op('mul',c,wstride)),taps_n*M)
            for t,((valid,_),b) in enumerate(zip(taps,cur)):
                pv=k.sel(valid,expand(b),f(0))
                vals=[fmad(pv,wc[t*M+m],vals[m]) for m in range(M)]
            return vals
        # Three register sets when the prefetched weights are at most 9 SGPRs per
        # step; 18-dword weight sets (M = 2) keep two sets to stay within 96 SGPRs.
        sums=pingpong(k,ci,load,compute,M,depth=2 if not prefetch_w or taps_n*M<=9 else 1)
        base=k.op('mul','%gy',M)
        co_ids=[base if m==0 else k.op('add',base,m) for m in range(M)]
        lanes_out=None
    else:
        # The channel's weights to LDS, every lane a share (clamped duplicates
        # write the same value to the same slot).
        nw=ci*taps_n
        if 'w8' in s:
            # build.py --int8w: int8 weights [phase][co][ci][tap] and one FP32 scale per (phase, co), decoded here
            k.int8w=True
            scale=k.v(f'call float @llvm.amdgcn.s.buffer.load.f32(<4 x i32> {wd},i32 {k.op("add",k.op("shl",group_index,2),s["w8s"])},i32 0)')
            wbase8=k.op('add',k.op('mul',group_index,nw),s['w8'])
        for j in range((nw+63)//64):
            i=k.v(f'call i32 @llvm.smin.i32(i32 {k.op("add","%tid",64*j) if j else "%tid"},i32 {nw-1})')
            if 'w8' in s:
                q=k.v(f'call i8 @llvm.amdgcn.raw.buffer.load.i8(<4 x i32> {wd},i32 {i},i32 {wbase8},i32 0)')
                v=k.fm(k.cast('sitofp',k.cast('sext',q,'i8','i32'),'i32','float'),scale)
            else:
                v=k.v(f'call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> {wd},i32 {k.op("shl",i,2)},i32 {wbase},i32 0)')
            k.lds_store(i,v)
        k.barrier()
        steps=(ci+K-1)//K
        padded=ci%K!=0
        if not padded:
            lane_off=[k.op('add',voff,k.op('mul',k.op('add',lane_k,start),plane)) for _,voff in taps]
        lane_w=k.op('mul',lane_k,taps_n)
        def channel_of(step):
            c=k.op('add',k.op('mul',step,K),lane_k)
            return c,k.compare('ult',c,ci)
        def load(step):
            if padded:
                # the last step reads channel 0 for c >= ci, masked to 0, like the old kernel
                c,ok=channel_of(step)
                cs=k.sel(ok,c,0,'i32')
                so=k.op('mul',k.op('add',cs,start),plane)
                return [(load16(k.op('add',voff,so),0),'i16') for _,voff in taps]
            so=k.op('mul',k.op('mul',step,K),plane)
            return [(load16(v,so),'i16') for v in lane_off]
        def compute(step,cur,vals):
            if padded:
                c,ok=channel_of(step)
                wi=k.op('mul',k.sel(ok,c,0,'i32'),taps_n)
            else:
                ok=None
                wi=k.op('add',lane_w,k.op('mul',step,K*taps_n))
            a=vals[0]
            for t,((valid,_),b) in enumerate(zip(taps,cur)):
                t_valid=k.op('and',valid,ok,'i1') if ok else valid
                pv=k.sel(t_valid,expand(b),f(0))
                a=fmad(pv,k.lds_load(k.op('add',wi,t) if t else wi),a)
            return [a]
        part,=pingpong(k,steps,load,compute,1)
        k.lds_store(k.op('add',k.op('add',k.op('mul',lane_k,T),lane_p),LDS_SUMS),part)
        k.barrier()
        if T<64:
            ep=k.compare('ult','%tid',T)
            k.e(f'  br i1 {ep},label %epilogue,label %exit')
            k.e('epilogue:')
        terms=[k.lds_load(k.op('add',lane_p,LDS_SUMS+ks*T)) for ks in range(K)]
        while len(terms)>1:
            terms=[k.fa(terms[2*i],terms[2*i+1]) for i in range(len(terms)//2)]
        sums=[terms[0]]
        co_ids=['%gy']
    id=k.op('add',k.op('mul',y,ow),x)
    for m,co_id in enumerate(co_ids):
        out=k.fa(sums[m],k.read('weights',k.op('add',co_id,s['bias'])))
        pos=k.op('add',k.op('mul',co_id,oh*ow),id)
        if s['skip']:
            out=k.fa(k.fm(out,k.read('weights',k.op('add',co_id,s['beta']))),k.read(s['skip'],pos))
        if s['relu']:
            out=k.sel(k.compare('olt',out,f(0),'float'),k.fm(out,f(.2)),out)
        for name in s['outputs']:k.store(name,pos,out)

def box(k,s):
    k.gx,k.gy=60,135
    pool,lum,static,changed,a4,b4=s['outputs']
    blk=k.op('lshr','%tid',4)
    q=k.op('and',k.op('lshr','%tid',2),3)
    iy=k.op('and','%tid',3)
    bx=k.op('add',k.op('add',k.op('shl','%gx',5),k.op('shl',blk,3)),k.op('shl',k.op('and',q,1),2))
    by=k.op('add',k.op('add',k.op('shl','%gy',3),k.op('shl',k.op('lshr',q,1),2)),iy)
    row=[f(0)]*6
    any_diff='false'
    native_diff=f(0)
    for ix in range(4):
        xx=bx if ix==0 else k.op('add',bx,ix)
        va=k.tex('a',xx,by)
        vb=k.tex('b',xx,by)
        aa=[k.channel(va,j) for j in range(3)]
        bb=[k.channel(vb,j) for j in range(3)]
        if getattr(k,'ay',False):
            yb=k.fa(k.fa(k.fm(bb[0],f(.25)),k.fm(bb[1],f(.5))),k.fm(bb[2],f(.25)))
            diff=k.compare('ogt',k.fn('fabs',k.fs(k.ay_y,yb)),f(.6/255),'float')
        else:
            diff=k.compare('une',aa[0],bb[0],'float')
            for j in [1,2]:diff=k.op('or',diff,k.compare('une',aa[j],bb[j],'float'),'i1')
        row=[v if ix==0 else k.fa(z,v) for z,v in zip(row,aa+bb)]
        any_diff=diff if ix==0 else k.op('or',any_diff,diff,'i1')
        if s['steady']:
            delta=[k.fn('fabs',k.fs(x,y)) for x,y in zip(aa,bb)]
            native_diff=k.fa(native_diff,k.fa(k.fa(delta[0],delta[1]),delta[2]))
    for c,v in enumerate(row+[k.sel(any_diff,f(1),f(0))]):
        k.lds_store(k.op('add','%tid',64*c),v)
    if s['steady']:
        # Separate row sums avoid colour cancellation when a moving texture is
        # averaged over the box. This LDS segment does not overlap quad sums.
        k.lds_store(k.op('add','%tid',560),native_diff)
    k.barrier()
    is_quad=k.compare('ult','%tid',16)
    k.e(f'  br i1 {is_quad},label %quad_work,label %quad_done')
    k.e('quad_work:')
    r0=k.op('shl','%tid',2)
    z=[f(0)]*7
    for r in range(4):
        rt=r0 if r==0 else k.op('add',r0,r)
        vals=[k.lds_load(k.op('add',rt,64*c)) for c in range(7)]
        z=[vals[c] if r==0 else k.fa(z[c],vals[c]) for c in range(7)]
    native_cost=f(0)
    if s['steady']:
        for r in range(4):
            native_cost=k.fa(native_cost,k.lds_load(k.op('add',r0,560+r)))
        native_cost=k.fm(native_cost,f(1/48))
    z6=k.sel(k.compare('ogt',z[6],f(0),'float'),f(1),f(0))
    qblk=k.op('lshr','%tid',2)
    qq=k.op('and','%tid',3)
    qx=k.op('add',k.op('add',k.op('shl','%gx',3),k.op('shl',qblk,1)),k.op('and',qq,1))
    qy=k.op('add',k.op('shl','%gy',1),k.op('lshr',qq,1))
    p4=k.index(0,qx,qy,480,270)
    av=[k.fm(a,f(1/16)) for a in z[:6]]
    k.store(lum,p4,k.gray(av[:3]))
    d=[k.fn('fabs',k.fs(av[j],av[j+3])) for j in range(3)]
    dd=k.fm(k.fa(k.fa(d[0],d[1]),d[2]),f(1/3))
    # Alpha was spare. Storing endpoint agreement here needs no new surface.
    k.store_vector(a4,p4,av[:3]+[native_cost])
    k.store_vector(b4,p4,av[3:]+[k.gray(av[3:]) if s['steady'] else f(0)])
    k.store(static,p4,k.sel(k.compare('olt',dd,f(.006),'float'),f(1),f(0)))
    for c,v in enumerate(z[:6]+[z6]):
        k.lds_store(k.op('add',448+16*c,'%tid'),v)
    k.e('  br label %quad_done')
    k.e('quad_done:')
    k.barrier()
    is_blk=k.compare('ult','%tid',4)
    k.e(f'  br i1 {is_blk},label %blk_work,label %exit')
    k.e('blk_work:')
    q0=k.op('shl','%tid',2)
    totals=[f(0)]*6
    same=f(0)
    for q in range(4):
        qt=q0 if q==0 else k.op('add',q0,q)
        vals=[k.lds_load(k.op('add',448+16*c,qt)) for c in range(7)]
        totals=[vals[c] if q==0 else k.fa(totals[c],vals[c]) for c in range(6)]
        same=vals[6] if q==0 else k.fa(same,vals[6])
    bx8=k.op('add',k.op('shl','%gx',2),'%tid')
    for c,v in enumerate(totals):k.store(pool,k.index(c,bx8,'%gy',240,135),k.fm(v,f(1/64)))
    k.store(changed,k.index(0,bx8,'%gy',240,135),same)

def tiles(k,s):
    _,x,y=k.init(60,33)
    pool,changed=s['inputs']
    out=s['outputs'][0]
    def body(i,a):
        xx=k.op('add',k.op('shl',x,2),k.op('and',i,3))
        yy=k.op('add',k.op('shl',y,2),k.op('lshr',i,2))
        return [k.fa(z,k.read(pool,k.index(c,xx,yy,240,135))) for c,z in enumerate(a[:6])]+[k.fa(a[6],k.read(changed,k.index(0,xx,yy,240,135)))]
    z=k.accumulate('tile',16,[f(0)]*7,body)
    def extra(i,a):
        xx=k.op('add',k.op('shl',x,2),k.op('and',i,3))
        yy=k.op('add',132,k.op('lshr',i,2))
        return [k.fa(a[0],k.read(changed,k.index(0,xx,yy,240,135)))]
    extra_change,=k.accumulate('bottom',12,[f(0)],extra)
    changes=k.fa(z[6],k.sel(k.compare('eq',y,32),extra_change,f(0)))
    av=[k.fm(a,f(1/16)) for a in z[:6]]
    da=[k.fn('fabs',k.fs(av[j],av[j+3])) for j in range(3)]
    for channel,v in enumerate([k.gray(av[:3]),k.gray(av[3:]),k.fm(k.fa(k.fa(*da[:2]),da[2]),f(1/3)),changes]):
        k.store(out,k.index(channel,x,y,60,33),v)

def hist(k,s):
    k.gx,k.gy=32,1
    src=s['inputs'][0]
    out=s['outputs'][0]
    b='%gx'
    def body(step,a):
        i=k.op('add',k.op('shl',step,6),'%tid')
        valid=k.compare('ult',i,1980)
        safe=k.sel(valid,i,0,'i32')
        values=[k.read(src,k.op('add',safe,j*1980)) for j in range(4)]
        counts=[]
        for j in range(2):
            bin=k.clip(k.cast('fptosi',k.fm(values[j],f(32)),'float','i32'),0,31)
            hit=k.op('and',valid,k.compare('eq',bin,b),'i1')
            counts.append(k.fa(a[j],k.sel(hit,f(1),f(0))))
        return counts+[k.fa(a[2],k.sel(valid,values[2],f(0))),k.fa(a[3],k.sel(valid,values[3],f(0)))]
    part=k.accumulate('histogram',31,[f(0)]*4,body)
    for j,v in enumerate(part):
        k.lds_store(k.op('add','%tid',64*j),v)
    k.barrier()
    for stride in (32,16,8,4,2,1):
        active=k.compare('ult','%tid',stride)
        k.e(f'  br i1 {active},label %red{stride},label %red{stride}_done')
        k.e(f'red{stride}:')
        for j in range(4):
            idx0=k.op('add','%tid',64*j)
            idx1=k.op('add',idx0,stride)
            k.lds_store(idx0,k.fa(k.lds_load(idx0),k.lds_load(idx1)))
        k.e(f'  br label %red{stride}_done')
        k.e(f'red{stride}_done:')
        if stride>1:k.barrier()
    first=k.compare('eq','%tid',0)
    k.e(f'  br i1 {first},label %write_out,label %exit')
    k.e('write_out:')
    for j in range(4):
        k.store(out,k.op('add',b,32*j),k.lds_load(64*j))

def control(k,s):
    k.init(1,1)
    src=s['inputs'][0]
    out=s['outputs'][0]
    def body(i,a):
        v=k.fn('fabs',k.fs(k.read(src,i),k.read(src,k.op('add',i,32))))
        return [k.fa(a[0],v)]
    hd,=k.accumulate('distance',32,[f(0)],body)
    d=k.fm(k.read(src,64),f(1/1980))
    changed=k.read(src,96)
    pause=k.compare('oeq',changed,f(0),'float')
    cut=k.op('or',k.compare('ogt',d,f(.23),'float'),k.op('and',k.compare('ogt',d,f(.12),'float'),k.compare('ogt',hd,f(1980*.65),'float'),'i1'),'i1')
    host=k.compare('ne',k.flag(0),0)
    flag=k.sel(host,f(3),k.sel(pause,f(1),k.sel(cut,f(2),f(0))))
    prev_flag=k.read(out,0)
    cold=k.compare('ne',k.flag(1),0)
    enc_stale=k.compare('ne',k.op('and',k.flag(2),1),0)
    need_enc0=k.op('or',k.op('or',cold,enc_stale,'i1'),k.compare('une',prev_flag,f(0),'float'),'i1')
    enc0_flag=k.sel(need_enc0,flag,f(1))
    k.store(out,0,flag)
    k.store(out,1,enc0_flag)
    if s['edge_history']:
        k.store(out,2,d)

def hud(k,s):
    id,x,y=k.init(480,270)
    lum,static,prev,reset=s['inputs'][:4]
    steady=s['steady']
    if steady:
        a4,b4=s['inputs'][4:6]
        def agreement(p):
            off=k.op('add',k.op('shl',p,2),3)
            delta=k.read(a4,off)
            return k.clampf(k.fm(k.fs(f(.028),delta),f(1/.018)),0,1)
    out=s['outputs'][0]
    has_sf_hist=bool(steady and s['edge_history'] and s.get('subflags') is not None)
    hist_buf=s['inputs'][-1] if has_sf_hist else None
    def body(i,a):
        xx=k.op('add',x,k.op('sub',k.op('urem',i,3),1))
        yy=k.op('add',y,k.op('sub',k.op('udiv',i,3),1))
        valid=k.op('and',k.compare('ult',xx,480),k.compare('ult',yy,270),'i1')
        p=k.index(0,k.clip(xx,0,479),k.clip(yy,0,269),480,270)
        la=k.sel(valid,k.read(lum,p),f(0))
        values=[k.fa(a[0],la),k.fa(a[1],k.sel(valid,f(1),f(0)))]
        if steady:
            off=k.op('add',k.op('shl',p,2),3)
            lb=k.sel(valid,k.read(b4,off),f(0))
            terms=[k.sel(valid,agreement(p),f(0)),lb,k.fm(la,la),k.fm(lb,lb),k.fm(la,lb)]
            values.extend(k.fa(t,v) for t,v in zip(a[2:7],terms))
            if has_sf_hist:
                hp=k.sel(valid,k.v(f'call float @llvm.maxnum.f32(float {k.read(hist_buf,p)},float {f(0)})'),f(0))
                values.append(k.v(f'call float @llvm.maxnum.f32(float {a[7]},float {hp})'))
        return values
    sums=k.accumulate('hud_window',9,[f(0)]*(8 if has_sf_hist else (7 if steady else 2)),body)
    inv=k.fn('amdgcn.rcp',sums[1])
    mean_a=k.fm(sums[0],inv)
    edge=k.fn('fabs',k.fs(k.read(lum,id),mean_a))
    good=k.compare('ogt',edge,f(.02),'float')
    cold=k.compare('ne',k.flag(1),0)
    running=k.compare('oeq',k.read(reset,0),f(0),'float')
    current=k.sel(running,k.read(static,id),f(0))
    old_prev=k.read(prev,id)
    protect=k.sel(k.op('and',good,k.op('xor',cold,'true','i1'),'i1'),k.fm(current,old_prev),f(0))
    pos=k.index(0,x,y,512,270)
    if steady:
        subfix=None
        if s.get('subflags') is not None:
            subfix=k.compare('ne',k.op('and',k.v(f'extractelement <4 x i32> {k.desc(s["subflags"])},i32 0'),256),0)
        neighbourhood=k.clampf(k.fm(k.fs(k.fm(sums[2],inv),f(.28)),f(1/.42)),0,1)
        ag_id=agreement(id)
        trust=k.sel(running,k.fm(ag_id,neighbourhood),f(0))
        # Pearson agreement on 3x3 quarter cells tolerates unequal blur.
        mean_b,aa,bb,ab=[k.fm(x,inv) for x in sums[3:7]]
        def maximum(a,b):
            return k.v(f'call float @llvm.maxnum.f32(float {a},float {b})')
        def minimum(a,b):
            return k.v(f'call float @llvm.minnum.f32(float {a},float {b})')
        va=maximum(k.fs(aa,k.fm(mean_a,mean_a)),f(0))
        vb=maximum(k.fs(bb,k.fm(mean_b,mean_b)),f(0))
        std_a=k.fn('sqrt',va)
        std_b=k.fn('sqrt',vb)
        inv_var=k.fn('amdgcn.rcp',k.fn('sqrt',maximum(k.fm(va,vb),f(1e-9))))
        corr=k.fm(k.fs(ab,k.fm(mean_a,mean_b)),inv_var)
        match=k.clampf(k.fm(k.fs(corr,f(.70)),f(1/.30)),0,1)
        contrast=k.clampf(k.fm(k.fs(minimum(std_a,std_b),f(.012)),f(1/.026)),0,1)
        colour=k.clampf(k.fm(k.fs(f(.090),k.fn('fabs',k.fs(mean_a,mean_b))),f(1/.065)),0,1)
        confidence=k.sel(running,k.fm(k.fm(match,contrast),colour),f(0))
        if s['edge_history']:
            history=s['inputs'][-1]
            continuous=k.op('and',running,k.op('xor',cold,'true','i1'),'i1')
            old_raw=k.read(history,id)
            old_clean=k.sel(subfix,maximum(old_raw,f(0)),old_raw) if subfix is not None else old_raw
            old=k.sel(continuous,old_clean,f(0))
            evidence=maximum(trust,k.fm(confidence,f(.95)))
            accumulated=k.clampf(k.fa(old,k.fs(k.fm(evidence,f(.85)),f(.35))),0,1)
            still=k.compare('oge',evidence,f(.15),'float')
            credit=k.sel(k.op('and',continuous,still,'i1'),accumulated,f(0))
            hist_out=credit
            if subfix is not None:
                # Bit 8 (subfix): record disappearing-cell sentinel (-1.0) in still_history4 ONLY when
                # the 3x3 neighborhood had textured static history (old_nbr > .10) AND frame A has local
                # contrast (std_a > .012) AND the cell changed now (a4.w > .025). Cold frames seed 0.20
                # ONLY on textured static cells (confidence > .15), never on smooth flat sky/walls.
                delta_id=k.read(a4,k.op('add',k.op('shl',id,2),3))
                old_nbr=sums[7]
                prev_was=k.op('and',k.compare('ogt',old_nbr,f(.10),'float'),k.compare('ogt',std_a,f(.012),'float'),'i1')
                changed_now=k.op('and',k.compare('ogt',delta_id,f(.025),'float'),k.compare('olt',current,f(.5),'float'),'i1')
                dis_mark=k.op('and',continuous,k.op('and',prev_was,changed_now,'i1'),'i1')
                cold_st=k.op('and',k.op('and',running,cold,'i1'),k.compare('ogt',confidence,f(.15),'float'),'i1')
                sf_hist=k.sel(dis_mark,f(-1),k.sel(cold_st,f(.20),credit))
                hist_out=k.sel(subfix,sf_hist,credit)
            k.store(history,id,hist_out)
            prior=k.clampf(k.fm(k.fs(credit,f(.55)),f(1/.40)),0,1)
            agree=k.clampf(k.fm(k.fs(evidence,f(.14)),f(1/.45)),0,1)
            scene=k.clampf(k.fm(k.fs(k.read(reset,2),f(.008)),f(1/.018)),0,1)
            boost=k.fm(k.fm(prior,agree),scene)
            trust=maximum(trust,k.fm(boost,f(.75)))
            confidence=maximum(confidence,k.fm(boost,f(.92)))
        sharp_d=k.fm(k.fs(std_a,std_b),k.fn('amdgcn.rcp',k.fa(f(.035),k.fa(std_a,std_b))))
        sharper=k.clampf(k.fa(f(.5),k.fm(f(1.1),sharp_d)),.15,.85)
        k.store_vector(out,pos,[protect,trust,confidence,sharper])
    else:
        k.store(out,pos,protect)
    k.store(prev,id,current)

def resize(k,s):
    id,x,y=k.init(W,H,6,'reset_flag')
    sx=k.fs(k.fm(k.fa(k.cf(x),f(.5)),f(240/W)),f(.5))
    sy=k.fs(k.fm(k.fa(k.cf(y),f(.5)),f(135/H)),f(.5))
    value=k.bilinear(s['inputs'][0],'%gy',sx,sy,240,135)
    i=k.op('add',k.op('mul','%gy',H*W),id)
    for out in s['outputs']:k.store(out,i,value)

def lowwarp(k,s,label='work'):
    scale=s['scale']
    w,h=W//scale,H//scale
    id,x,y=k.init(w,h,14,'reset_flag',label=label)
    rgb,ea,eb,flow,_=s['inputs']
    c='%gy'
    # Each workgroup processes one channel. Both values are in bounds.
    b=k.op('or',k.op('and',k.compare('uge',c,3),k.compare('ult',c,6),'i1'),k.compare('uge',c,10),'i1')
    j=k.sel(b,2,0,'i32')
    rgb_channel=k.compare('ult',c,6)
    channel=k.sel(rgb_channel,k.clip(c,0,5),k.op('and',k.op('sub',c,6),3),'i32')
    desc=k.sel(rgb_channel,k.vd(rgb),k.sel(b,k.vd(eb),k.vd(ea),'<4 x i32>'),'<4 x i32>')
    def tap(px,py):
        ii=k.index(channel,px,py,W,H)
        off=k.op('shl',ii,2)
        return k.v(f'call float @llvm.amdgcn.raw.buffer.load.f32(<4 x i32> {desc},i32 {off},i32 0,i32 0)')
    def warped(px,py):
        pos=k.index(j,px,py,W,H)
        xx=k.fa(k.cf(px),k.read(flow,pos))
        yy=k.fa(k.cf(py),k.read(flow,k.op('add',pos,H*W)))
        return k.bilinear(None,None,xx,yy,W,H,tap)
    # Downsampling by these even integer factors always uses the four central
    # samples with identical weights, matching bilinear align_corners=False.
    if scale==1:
        value=warped(x,y)
    else:
        xx=k.op('add',k.op('mul',x,scale),scale//2-1)
        yy=k.op('add',k.op('mul',y,scale),scale//2-1)
        xr=k.op('add',xx,1)
        yb=k.op('add',yy,1)
        v0=k.lerp(warped(xx,yy),warped(xr,yy),f(.5))
        v1=k.lerp(warped(xx,yb),warped(xr,yb),f(.5))
        value=k.lerp(v0,v1,f(.5))
    k.store(s['outputs'][0],k.op('add',k.op('mul',c,h*w),id),value)

def prepare(k,s,label='work',merged=False):
    out=s['outputs'][0]
    c,h,w=k.buffers[out].shape
    id,x,y=k.init(w,h,c if s['first'] else c-14,'reset_flag',label=label)
    # Merged with the warp, %gy already counts the 14 warped channels.
    c='%gy' if s['first'] or merged else k.op('add','%gy',14)
    scale=s['scale']
    xx=k.fa(k.fm(k.cf(x),f(scale)),f((scale-1)/2))
    yy=k.fa(k.fm(k.cf(y),f(scale)),f((scale-1)/2))
    if s['first']:
        rgb,ea,eb,_=s['inputs']
        def tap(px,py):
            value=k.read(rgb,k.index(k.clip(c,0,5),px,py,W,H))
            a=k.read(ea,k.index(k.op('and',k.op('sub',c,6),3),px,py,W,H))
            b=k.read(eb,k.index(k.op('and',k.op('sub',c,10),3),px,py,W,H))
            return k.sel(k.compare('ult',c,6),value,k.sel(k.compare('ult',c,10),a,b))
    else:
        old,_=s['inputs']
        def tap(px,py):
            c2=k.sel(k.compare('ult',c,24),k.clip(k.op('sub',c,11),0,12),k.op('sub',c,24),'i32')
            q=k.read(old,k.index(c2,px,py,W,H))
            return k.sel(k.compare('uge',c,24),k.fm(q,f(1/scale)),q)
    value=tap(x,y) if scale==1 else k.bilinear(None,None,xx,yy,W,H,tap)
    value=k.sel(k.compare('eq',c,14),f(.5),value)
    k.store(out,k.op('add',k.op('mul',c,h*w),id),value)

def warp_prepare(k,s):
    """warp{l} (channels 0-13) and prepare{l} (14-27) of one block input in one dispatch.

    Both only read rgb, the encoder features, the previous field and the reset
    flag, and write disjoint channels of block_input{l}; build.py checks that
    no read buffer overlaps the written one. Workgroups with %gy < 14 run the
    unchanged warp code, the others the unchanged prepare code."""
    pick=k.compare('ult','%gy',14)
    k.e(f'  br i1 {pick},label %warp_part,label %prepare_part')
    k.e('warp_part:')
    lowwarp(k,s,label='warp_work')
    k.e('  br label %exit')
    k.e('prepare_part:')
    prepare(k,dict(s,inputs=s['inputs'][3:5],first=False),label='prepare_work',merged=True)
    k.gy=28

def field(k,s):
    id,x,y=k.init(W,H,s['channels'],'reset_flag')
    c='%gy'
    inp=s['inputs'][0]
    _,ph,pw=k.buffers[inp].shape
    scale=s['scale']
    xx=k.fs(k.fm(k.fa(k.cf(x),f(.5)),f(1/scale)),f(.5))
    yy=k.fs(k.fm(k.fa(k.cf(y),f(.5)),f(1/scale)),f(.5))
    def shuffled(px,py):
        q=k.op('add',k.op('mul',c,4),k.op('add',k.op('mul',k.op('and',py,1),2),k.op('and',px,1)))
        return k.read(inp,k.index(q,k.op('lshr',px,1),k.op('lshr',py,1),pw,ph))
    new=shuffled(x,y) if scale==1 else k.bilinear(None,None,xx,yy,pw*2,ph*2,shuffled)
    off=k.op('add',k.op('mul',c,H*W),id)
    flow=k.fm(new,f(scale))
    if not s['first']:flow=k.fa(flow,k.read(s['inputs'][1],off))
    k.store(s['outputs'][0],off,k.sel(k.compare('ult',c,4),flow,new))

def texture(k,s):
    i,_,_=k.init(W,H,1,'reset_flag')
    src,eb,_=s['inputs']
    flow,mask,ea=s['outputs']
    values=[k.read(src,k.op('add',i,c*H*W)) for c in range(5)]
    d=k.vd(flow)
    p=k.op('shl',i,4)
    fv=k.vec(values[:4])
    k.e(f'  call void @llvm.amdgcn.raw.buffer.store.v4f32(<4 x float> {fv},<4 x i32> {d},i32 {p},i32 0,i32 0)')
    # Computing sigmoid before the full-resolution sample is intentional.
    q=k.fn('exp2',k.fm(values[4],f(-1.4426950408889634)))
    k.store(mask,i,k.fn('amdgcn.rcp',k.fa(f(1),q)))
    for c in range(4):
        off=k.op('add',i,c*H*W)
        k.store(ea,off,k.read(eb,off))

QW,QH=480,270
QN=QW*QH

def q_sample(k,name,x,y,dx=f(0),dy=f(0),mask=15):
    u=k.fm(k.fa(k.fa(k.cf(x),f(.5)),dx),f(1/QW))
    v=k.fm(k.fa(k.fa(k.cf(y),f(.5)),dy),f(1/QH))
    return k.tex(name,u,v,True,mask)

def lk_features(k,s):
    i,x,y=k.init(QW,QH,1,'reset_flag')
    level=[]
    for name,out in zip(('a4','b4'),s['outputs']):
        def value(xx,yy):
            color=k.tex(name,k.clip(xx,0,QW-1),k.clip(yy,0,QH-1),mask=7)
            return k.gray([k.channel(color,c) for c in range(3)])
        y0=value(x,y)
        dx=k.fm(k.fs(value(k.op('add',x,1),y),value(k.op('sub',x,1),y)),f(.5))
        dy=k.fm(k.fs(value(x,k.op('add',y,1)),value(x,k.op('sub',y,1))),f(.5))
        k.store_vector(out,i,[y0,dx,dy,f(0)])
        level+=[k.fn('fabs',dx),k.fn('fabs',dy)]
    if s.get('zero'):
        # Gradient level of both frames for the zero candidate's texture gate (channel 2).
        tex=k.fm(k.fa(k.fa(level[0],level[1]),k.fa(level[2],level[3])),f(.25))
        k.store(s['outputs'][2],k.op('add',i,2*QN),tex)

def q_flow(k,x,y):
    sample=q_sample(k,'flow',x,y)
    return [k.fm(k.channel(sample,c),f(QW/W if c%2==0 else QH/H)) for c in range(4)]

def lk_seed(k,s):
    i,x,y=k.init(QW,QH,1,'reset_flag')
    d=q_flow(k,x,y)
    for c in range(2):
        k.store(s['outputs'][0],k.op('add',i,c*QN),k.fm(k.fs(d[c+2],d[c]),f(.5)))

def lk_step(k,s):
    k.lds=True
    robust=s.get('robust',False)
    if robust:
        k.lds_floats=6*144
    k.gx,k.gy=60,34
    reset=k.read('reset_flag',0)
    good=k.compare('oeq',reset,f(0),'float')
    k.e(f'  br i1 {good},label %work,label %exit')
    k.e('work:')
    bx=k.op('shl','%gx',3)
    by=k.op('shl','%gy',3)
    half=s['inputs'][2]
    # Each group owns an 8x8 output tile and a radius-two halo in LDS.
    # All lanes reach the barrier even when the bottom of the tile is outside.
    for chunk in range(3):
        i=k.op('add','%tid',64*chunk)
        if chunk==2:
            valid=k.compare('ult',i,144)
            k.e(f'  br i1 {valid},label %halo,label %after_halo')
            k.e('halo:')
        rx=k.op('add',bx,k.op('sub',k.op('urem',i,12),2))
        ry=k.op('add',by,k.op('sub',k.op('udiv',i,12),2))
        x=k.clip(rx,0,QW-1)
        y=k.clip(ry,0,QH-1)
        pos=k.index(0,x,y,QW,QH)
        fx=k.read(half,pos)
        fy=k.read(half,k.op('add',pos,QN))
        a=q_sample(k,'ga4',x,y,k.fs(f(0),fx),k.fs(f(0),fy),7)
        b=q_sample(k,'gb4',x,y,fx,fy,7)
        ix=k.fa(k.channel(a,1),k.channel(b,1))
        iy=k.fa(k.channel(a,2),k.channel(b,2))
        e=k.fs(k.channel(b,0),k.channel(a,0))
        valid=k.op('and',k.compare('ult',rx,QW),k.compare('ult',ry,QH),'i1')
        terms=[k.fm(ix,ix),k.fm(ix,iy),k.fm(iy,iy),k.fm(ix,e),k.fm(iy,e)]
        if robust:
            # Cauchy weight of the brightness residual, floored so textured foliage keeps its window.
            q=k.fm(e,f(1/.03))
            w=k.fn('amdgcn.rcp',k.fa(f(1),k.fm(q,q)))
            w=k.v(f'call float @llvm.maxnum.f32(float {w},float {f(.2)})')
            terms=[k.fm(w,t) for t in terms]+[w]
        for c,term in enumerate(terms):
            off=k.op('add',i,144*c)
            p=k.v(f'getelementptr [720 x float],ptr addrspace(3) @norms,i32 0,i32 {off}')
            value=k.sel(valid,term,f(0))
            k.e(f'  store float {value},ptr addrspace(3) {p},align 4')
        if chunk==2:
            k.e('  br label %after_halo')
            k.e('after_halo:')
    k.e('  call void @llvm.amdgcn.s.barrier()')
    lx=k.op('and','%tid',7)
    ly=k.op('lshr','%tid',3)
    x=k.op('add',bx,lx)
    y=k.op('add',by,ly)
    bound=k.compare('ult',y,QH)
    k.e(f'  br i1 {bound},label %solve,label %exit')
    k.e('solve:')
    def sums(i,a):
        loc=k.op('add',k.op('add',lx,k.op('urem',i,5)),k.op('mul',k.op('add',ly,k.op('udiv',i,5)),12))
        out=[]
        for c in range(len(a)):
            off=k.op('add',loc,144*c)
            p=k.v(f'getelementptr [720 x float],ptr addrspace(3) @norms,i32 0,i32 {off}')
            value=k.v(f'load float,ptr addrspace(3) {p},align 4')
            out.append(k.fa(a[c],value))
        return out
    sums=k.accumulate('normal',25,[f(0)]*(6 if robust else 5),sums)
    xxs,xy,yys,ex,ey=sums[:5]
    if robust:
        norm=k.v(f'call float @llvm.maxnum.f32(float {sums[5]},float {f(1e-6)})')
        inv=k.fn('amdgcn.rcp',norm)
    else:
        n_x=k.op('add',1,k.op('add',k.clip(x,0,2),k.clip(k.op('sub',QW-1,x),0,2)))
        n_y=k.op('add',1,k.op('add',k.clip(y,0,2),k.clip(k.op('sub',QH-1,y),0,2)))
        inv=k.fn('amdgcn.rcp',k.cf(k.op('mul',n_x,n_y)))
    xx,xy,yy,ex,ey=[k.fm(v,inv) for v in (xxs,xy,yys,ex,ey)]
    xx=k.fa(xx,f(.00008))
    yy=k.fa(yy,f(.00008))
    det=k.v(f'call float @llvm.maxnum.f32(float {k.fs(k.fm(xx,yy),k.fm(xy,xy))},float {f(1e-8)})')
    r=k.fn('amdgcn.rcp',det)
    dx=k.clampf(k.fm(k.fs(k.fm(yy,ex),k.fm(xy,ey)),r),-.65,.65)
    dy=k.clampf(k.fm(k.fs(k.fm(xx,ey),k.fm(xy,ex)),r),-.65,.65)
    pos=k.index(0,x,y,QW,QH)
    for c,d in enumerate([dx,dy]):
        i=k.op('add',pos,c*QN)
        k.store(s['outputs'][0],i,k.fs(k.read(half,i),d))

def lk_cost(k,s):
    i,x,y=k.init(QW,QH,1,'reset_flag')
    half=s['inputs'][2]
    dx=k.read(half,i)
    dy=k.read(half,k.op('add',i,QN))
    old=q_flow(k,x,y)
    pairs=[[k.fs(f(0),dx),k.fs(f(0),dy),dx,dy],old]
    for c,(ax,ay,bx,by) in enumerate(pairs):
        a=q_sample(k,'a4',x,y,ax,ay,7)
        b=q_sample(k,'b4',x,y,bx,by,7)
        diff=[k.fn('fabs',k.fs(k.channel(a,j),k.channel(b,j))) for j in range(3)]
        cost=k.fm(k.fa(k.fa(diff[0],diff[1]),diff[2]),f(1/3))
        k.store(s['outputs'][0],k.op('add',i,c*QN),cost)

def lk_cost_h(k,s):
    i,x,y=k.init(QW,QH,2,'reset_flag')
    c='%gy'
    def body(j,a):
        p=k.op('add',x,k.op('sub',j,2))
        v=k.read(s['inputs'][0],k.index(c,k.clip(p,0,QW-1),y,QW,QH))
        return [k.fa(a[0],k.sel(k.compare('ult',p,QW),v,f(0)))]
    v,=k.accumulate('cost_row',5,[f(0)],body)
    k.store(s['outputs'][0],k.op('add',i,k.op('mul',c,QN)),v)

def lk_confidence(k,s):
    i,x,y=k.init(QW,QH,1,'reset_flag')
    def body(j,a):
        p=k.op('add',y,k.op('sub',j,2))
        q=k.index(0,x,k.clip(p,0,QH-1),QW,QH)
        valid=k.compare('ult',p,QH)
        return [k.fa(a[c],k.sel(valid,k.read(s['inputs'][0],k.op('add',q,c*QN)),f(0))) for c in range(2)]
    av,bv=k.accumulate('cost_col',5,[f(0),f(0)],body)
    nx=k.op('add',1,k.op('add',k.clip(x,0,2),k.clip(k.op('sub',QW-1,x),0,2)))
    ny=k.op('add',1,k.op('add',k.clip(y,0,2),k.clip(k.op('sub',QH-1,y),0,2)))
    norm=k.fn('amdgcn.rcp',k.cf(k.op('mul',nx,ny)))
    den=k.fa(f(.012),k.fm(k.fm(bv,norm),f(1.2)))
    t=k.clampf(k.fs(f(1),k.fm(k.fm(av,norm),k.fn('amdgcn.rcp',den))),0,1)
    k.store(s['outputs'][0],i,k.fn('sqrt',t))

def lk_mix(k,s):
    i,x,y=k.init(QW,QH,1,'reset_flag')
    def body(j,a):
        xx=k.op('add',x,k.op('sub',k.op('urem',j,3),1))
        yy=k.op('add',y,k.op('sub',k.op('udiv',j,3),1))
        good=k.op('and',k.compare('ult',xx,QW),k.compare('ult',yy,QH),'i1')
        p=k.index(0,k.clip(xx,0,QW-1),k.clip(yy,0,QH-1),QW,QH)
        return [k.fa(a[0],k.sel(good,k.read(s['inputs'][0],p),f(0))),k.fa(a[1],k.sel(good,f(1),f(0)))]
    sum,n=k.accumulate('trust',9,[f(0)]*2,body)
    t=k.fm(sum,k.fn('amdgcn.rcp',n))
    half=s['inputs'][1]
    dx=k.read(half,i)
    dy=k.read(half,k.op('add',i,QN))
    sym=[k.fs(f(0),dx),k.fs(f(0),dy),dx,dy]
    mixed=[k.lerp(a,b,t) for a,b in zip(q_flow(k,x,y),sym)]
    k.store_vector(s['outputs'][0],i,mixed)
    if s['edge_history'] or s.get('zero'):
        aa=k.tex('a4',x,y,mask=7)
        bb=k.tex('b4',x,y)
    if s['edge_history']:
        la=k.gray([k.channel(aa,c) for c in range(3)])
        mask=k.channel(q_sample(k,'mask',x,y,mask=1),0)
        k.store_vector(s['outputs'][1],i,[la,k.channel(bb,3),mask,f(0)])
    if s.get('zero'):
        # Zero-motion candidate costs on the quarter grid: |A-B| at the pixel and |A(x+fA)-B(x+fB)|
        # with the corrected field. lk_features already wrote the gradient level (channel 2).
        def mad(p,q):
            d=[k.fn('fabs',k.fs(k.channel(p,c),k.channel(q,c))) for c in range(3)]
            return k.fm(k.fa(k.fa(d[0],d[1]),d[2]),f(1/3))
        wa=q_sample(k,'a4',x,y,mixed[0],mixed[1],7)
        wb=q_sample(k,'b4',x,y,mixed[2],mixed[3],7)
        out=s['outputs'][-1]
        # Channel 3: stillness evidence left by the previous pair (zero_q writes it after this pass);
        # bit 1 of flag(2) clears stale evidence when returning to FULL from a tier that skipped zero_q.
        zev_stale=k.compare('ne',k.op('and',k.flag(2),2),0)
        prev=k.sel(zev_stale,f(0),k.read(s['inputs'][-1],i))
        for c,v in enumerate([mad(aa,bb),mad(wa,wb)]):
            k.store(out,k.op('add',i,c*QN),v)
        k.store(out,k.op('add',i,3*QN),prev)

def guided(k,x,y):
    # Quarter-grid centres share the same origin as the bilinear sampler.
    qx=k.fs(k.fm(k.cf(x),f(.25)),f(.375))
    qy=k.fs(k.fm(k.cf(y),f(.25)),f(.375))
    ox,oy=k.fn('floor',qx),k.fn('floor',qy)
    fx,fy=k.fs(qx,ox),k.fs(qy,oy)
    ix=k.cast('fptosi',ox,'float','i32')
    iy=k.cast('fptosi',oy,'float','i32')
    def native(name):
        rgb=k.tex(name,x,y,mask=7)
        return k.gray([k.channel(rgb,c) for c in range(3)])
    la,lb=native('a'),native('b')
    def tap(i,a):
        sx,sy=k.op('and',i,1),k.op('lshr',i,1)
        px=k.clip(k.op('add',ix,sx),0,QW-1)
        py=k.clip(k.op('add',iy,sy),0,QH-1)
        guide=k.tex('edge_guide',px,py,mask=7)
        d_a=k.fn('fabs',k.fs(la,k.channel(guide,0)))
        d_b=k.fn('fabs',k.fs(lb,k.channel(guide,1)))
        radial=k.fn('exp2',k.fm(k.fa(d_a,d_b),f(-13)))
        wx=k.sel(k.compare('eq',sx,0),k.fs(f(1),fx),fx)
        wy=k.sel(k.compare('eq',sy,0),k.fs(f(1),fy),fy)
        w=k.fm(k.fm(wx,wy),radial)
        field=k.tex('corrected',px,py)
        values=[k.channel(field,c) for c in range(4)]+[k.channel(guide,2)]
        return [k.fa(v,k.fm(w,t)) for v,t in zip(a,values)]+[k.fa(a[-1],w)]
    weights=k.accumulate('guided_mix',4,[f(0)]*6,tap)
    norm=k.v(f'call float @llvm.maxnum.f32(float {weights[-1]},float {f(1e-8)})')
    inv=k.fn('amdgcn.rcp',norm)
    return [k.fm(a,inv) for a in weights[:5]]

def zero_q(k,s):
    """Quarter-grid zero candidate. Margin m = box5(|A(x+fA)-B(x+fB)|) - box5(|A-B|); weight
    clamp((m-0.015)/0.010) gated by texture, zero within 4 cells of the frame edge, and allowed only
    where the previous pair left stillness evidence (its field was ~0 there or this candidate fired).
    Then a 5x5 opening. Writes the new evidence max(weight, 1-ramp(|field|,0.5,0.5)) for the next pair.
    LDS: 20x20 costs, 20x16 row sums, 16x16 weights and raw weights, 12x12 eroded values."""
    k.lds=True
    k.lds_floats=2816
    k.gx,k.gy=60,34
    bx=k.op('shl','%gx',3)
    by=k.op('shl','%gy',3)
    lx=k.op('and','%tid',7)
    ly=k.op('lshr','%tid',3)
    x=k.op('add',bx,lx)
    y=k.op('add',by,ly)
    pos=k.index(0,x,y,QW,QH)
    weight_out,evidence=s['outputs']
    reset=k.read('reset_flag',0)
    good=k.compare('oeq',reset,f(0),'float')
    k.e(f'  br i1 {good},label %work,label %clear')
    k.e('clear:')
    cbound=k.compare('ult',y,QH)
    k.e(f'  br i1 {cbound},label %cstore,label %exit')
    k.e('cstore:')
    k.store(weight_out,pos,f(0))
    k.store(evidence,pos,f(0))
    k.e('  br label %exit')
    k.e('work:')
    costs=s['inputs'][0]
    def chunks(count,tag,body):
        n_ch=(count+63)//64
        def cbody(c,a):
            i=k.op('add','%tid',k.op('shl',c,6))
            if count%64:
                k.blocks=getattr(k,'blocks',0)+1
                k.e(f'  br i1 {k.compare("ult",i,count)},label %{tag},label %after_{tag}')
                k.e(f'{tag}:')
            body(i,0)
            if count%64:
                k.e(f'  br label %after_{tag}')
                k.e(f'after_{tag}:')
            return a
        k.accumulate(f'zq_{tag}',n_ch,[],cbody)
        k.barrier()
    # Costs on the 20x20 halo; points outside the frame hold zero and are not counted.
    def load(i,chunk):
        rx=k.op('add',bx,k.op('sub',k.op('urem',i,20),6))
        ry=k.op('add',by,k.op('sub',k.op('udiv',i,20),6))
        valid=k.op('and',k.compare('ult',rx,QW),k.compare('ult',ry,QH),'i1')
        p=k.index(0,k.clip(rx,0,QW-1),k.clip(ry,0,QH-1),QW,QH)
        for c in range(3):
            k.lds_store(k.op('add',i,400*c),k.sel(valid,k.read(costs,k.op('add',p,c*QN)),f(0)))
    chunks(400,'halo',load)
    # Separable box5: row sums for 20 rows x 16 centre columns.
    def rows(i,chunk):
        base=k.op('add',k.op('mul',k.op('udiv',i,16),20),k.op('urem',i,16))
        for c in range(3):
            v=f(0)
            for dx in range(5):
                v=k.fa(v,k.lds_load(k.op('add',base,400*c+dx)))
            k.lds_store(k.op('add',i,1200+320*c),v)
    chunks(320,'rows',rows)
    # Weights on 16x16 at clamped positions (replicate border for the opening).
    def weight(i,chunk):
        cx=k.clip(k.op('add',bx,k.op('sub',k.op('urem',i,16),4)),0,QW-1)
        cy=k.clip(k.op('add',by,k.op('sub',k.op('udiv',i,16),4)),0,QH-1)
        base=k.op('add',k.op('add',k.op('sub',cx,bx),4),k.op('mul',k.op('add',k.op('sub',cy,by),4),16))
        sums=[]
        for c in range(3):
            v=f(0)
            for dy in range(5):
                v=k.fa(v,k.lds_load(k.op('add',base,1200+320*c+16*dy)))
            sums.append(v)
        n_x=k.op('add',1,k.op('add',k.clip(cx,0,2),k.clip(k.op('sub',QW-1,cx),0,2)))
        n_y=k.op('add',1,k.op('add',k.clip(cy,0,2),k.clip(k.op('sub',QH-1,cy),0,2)))
        inv=k.fn('amdgcn.rcp',k.cf(k.op('mul',n_x,n_y)))
        e0,en,tex=[k.fm(v,inv) for v in sums]
        step=k.clampf(k.fm(k.fs(k.fs(en,e0),f(.015)),f(1/.010)),0,1)
        gate=k.clampf(k.fm(k.fs(tex,f(.008)),f(1/.008)),0,1)
        inside=k.op('and',k.compare('ult',k.op('sub',cx,4),QW-8),k.compare('ult',k.op('sub',cy,4),QH-8),'i1')
        raw=k.sel(inside,k.fm(step,gate),f(0))
        prev=k.read(costs,k.op('add',k.index(0,cx,cy,QW,QH),3*QN))
        w=k.v(f'call float @llvm.minnum.f32(float {raw},float {prev})')
        k.lds_store(k.op('add',i,2160),w)
        k.lds_store(k.op('add',i,2416),raw)
    chunks(256,'weights',weight)
    # Erosion 5x5 on 12x12 at clamped positions.
    def erode(i,chunk):
        cx=k.clip(k.op('add',bx,k.op('sub',k.op('urem',i,12),2)),0,QW-1)
        cy=k.clip(k.op('add',by,k.op('sub',k.op('udiv',i,12),2)),0,QH-1)
        base=k.op('add',k.op('add',k.op('sub',cx,bx),2),k.op('mul',k.op('add',k.op('sub',cy,by),2),16))
        m=f(1)
        for dy in range(5):
            for dx in range(5):
                v=k.lds_load(k.op('add',base,2160+dy*16+dx))
                m=k.v(f'call float @llvm.minnum.f32(float {m},float {v})')
        k.lds_store(k.op('add',i,2672),m)
    chunks(144,'erode',erode)
    bound=k.compare('ult',y,QH)
    k.e(f'  br i1 {bound},label %dilate,label %exit')
    k.e('dilate:')
    base=k.op('add',lx,k.op('mul',ly,12))
    m=f(0)
    for dy in range(5):
        for dx in range(5):
            v=k.lds_load(k.op('add',base,2672+dy*12+dx))
            m=k.v(f'call float @llvm.maxnum.f32(float {m},float {v})')
    k.store(weight_out,pos,m)
    # Stillness evidence for the next pair: this cell's raw weight or a near-zero field.
    raw=k.lds_load(k.op('add',k.op('add',lx,4),k.op('add',k.op('mul',k.op('add',ly,4),16),2416)))
    field=k.tex('corrected',x,y)
    mag=f(0)
    for c in range(4):
        mag=k.v(f'call float @llvm.maxnum.f32(float {mag},float {k.fn("fabs",k.channel(field,c))})')
    still=k.fs(f(1),k.clampf(k.fm(k.fs(mag,f(.5)),f(1/.5)),0,1))
    k.store(evidence,pos,k.v(f'call float @llvm.maxnum.f32(float {raw},float {still})'))
    if s.get('subflags') is not None:
        subfix=k.compare('ne',k.op('and',k.v(f'extractelement <4 x i32> {k.desc(s["subflags"])},i32 0'),256),0)
        k.e(f'  br i1 {subfix},label %zq_sf,label %exit')
        k.e('zq_sf:')
        mask_q=k.channel(k.tex('edge_guide',x,y,mask=7),2)
        d_q=[k.channel(field,c) for c in range(4)]
        da_q,db_q,nt_q=subfix_quarter_eval(k,s,x,y,d_q,mask_q,k.fs(f(1),mask_q),flow_mode='corrected',hist_ch2=True)
        sd_q=k.fs(da_q,db_q)
        sd_i=k.fn('floor',k.fa(k.fa(k.fm(k.clampf(sd_q,-1,1),f(15)),f(15)),f(.5)))
        nt_i=k.fn('floor',k.fa(k.fm(k.clampf(nt_q,0,1),f(15)),f(.5)))
        packed=k.fa(k.fm(nt_i,f(32)),sd_i)
        k.store('edge_guide4',k.op('add',k.op('shl',pos,2),3),packed)

def cell_pick(k,x,y,u,v,cell,d,mask,label):
    """mv mode: flow + mask of the pixel from ONE quarter cell instead of the bilinear mix of the 4 around it.
    cell 1: the cell of the 4 whose own flow explains the pixel best (min sum |A(x + 4 dA) - B(x + 4 dB)|), only where
    the 4 flows differ by more than 1 display px (elsewhere the bilinear value is kept); cell 2: the nearest cell."""
    def maximum(a,b):return k.v(f'call float @llvm.maxnum.f32(float {a},float {b})')
    def minimum(a,b):return k.v(f'call float @llvm.minnum.f32(float {a},float {b})')
    qx=k.fs(k.fm(k.cf(x),f(.25)),f(.375))
    qy=k.fs(k.fm(k.cf(y),f(.25)),f(.375))
    ox,oy=k.fn('floor',qx),k.fn('floor',qy)
    ix=k.cast('fptosi',ox,'float','i32')
    iy=k.cast('fptosi',oy,'float','i32')
    on=k.compare('ne',cell,0)
    k.e(f'  br i1 {on},label %cell_on,label %cell_done')
    k.e('cell_on:')
    cells=[]
    for sx,sy in ((0,0),(1,0),(0,1),(1,1)):
        px=k.clip(k.op('add',ix,sx),0,QW-1)
        py=k.clip(k.op('add',iy,sy),0,QH-1)
        fl=k.tex('corrected',px,py)
        cells.append(([k.channel(fl,c) for c in range(4)],k.channel(k.tex('mask',px,py,mask=1),0)))
    # nearest cell: fraction >= .5 -> the +1 cell
    nx=k.compare('oge',k.fs(qx,ox),f(.5),'float')
    ny=k.compare('oge',k.fs(qy,oy),f(.5),'float')
    def pick2(a,b,p):return [k.sel(p,bb,aa) for aa,bb in zip(a,b)]
    top=pick2(cells[0][0]+[cells[0][1]],cells[1][0]+[cells[1][1]],nx)
    bot=pick2(cells[2][0]+[cells[2][1]],cells[3][0]+[cells[3][1]],nx)
    near=pick2(top,bot,ny)
    best_mode=k.compare('eq',cell,1)
    spread=f(0)
    for c in range(4):
        vals=[cl[0][c] for cl in cells]
        hi=maximum(maximum(vals[0],vals[1]),maximum(vals[2],vals[3]))
        lo=minimum(minimum(vals[0],vals[1]),minimum(vals[2],vals[3]))
        spread=maximum(spread,k.fs(hi,lo))
    split=k.op('and',best_mode,k.compare('ogt',spread,f(.25),'float'),'i1')
    k.e(f'  br i1 {split},label %cell_best,label %cell_one')
    k.e('cell_best:')
    best=None
    for fl,m in cells:
        a=k.tex('a',k.fa(u,k.fm(fl[0],f(1/QW))),k.fa(v,k.fm(fl[1],f(1/QH))),True,7)
        b=k.tex('b',k.fa(u,k.fm(fl[2],f(1/QW))),k.fa(v,k.fm(fl[3],f(1/QH))),True,7)
        cost=k.fa(k.fa(k.fn('fabs',k.fs(k.channel(a,0),k.channel(b,0))),k.fn('fabs',k.fs(k.channel(a,1),k.channel(b,1)))),
                  k.fn('fabs',k.fs(k.channel(a,2),k.channel(b,2))))
        vals=fl+[m]
        if best is None:
            best,bc=vals,cost
        else:
            better=k.compare('olt',cost,bc,'float')
            best=[k.sel(better,n,o) for n,o in zip(vals,best)]
            bc=k.sel(better,cost,bc)
    k.e('  br label %cell_one')
    k.e('cell_one:')
    # cell 1 without a split: the bilinear value; cell 2: the nearest cell; cell 1 with a split: the best cell
    keep_bil=k.v(f'phi i1 [{best_mode},%cell_on],[false,%cell_best]')
    chosen=[k.v(f'phi float [{n},%cell_on],[{b},%cell_best]') for n,b in zip(near,best)]
    out=[k.sel(keep_bil,o,c) for o,c in zip([*d,mask],chosen)]
    k.e('  br label %cell_done')
    k.e('cell_done:')
    res=[k.v(f'phi float [{o},%{label}],[{n},%cell_one]') for o,n in zip([*d,mask],out)]
    return res[:4],res[4],'cell_done'

def _sf_max(k,a,b):return k.v(f'call float @llvm.maxnum.f32(float {a},float {b})')
def _sf_min(k,a,b):return k.v(f'call float @llvm.minnum.f32(float {a},float {b})')
def _sf_mad3(k,p,q):
    d=[k.fn('fabs',k.fs(a,b)) for a,b in zip(p,q)]
    return k.fm(k.fa(k.fa(d[0],d[1]),d[2]),f(1/3))

def subfix_source_drop(k,s,cf0,cf1,au,av,bu,bv,ac,bc,dab,shA,shB,w_a,w_b,*,has_hist=True,has_box4=True,has_onesided_gate=True,rgb_fn=None):
    """Generalized static-overlay source tap drop (bit 8 subfix) composed with 981c248 periodic-plank safety gates.
    Caller must be inside a conflict-gated branch (moving & dab > 0.025).
    has_box4=False avoids aliased a4/b4 in pc_out & c2_out (overwritten by h1/lg0/lg1) via 2-tap +-2px low-pass.
    981c248 gates applied to final drops:
      (R1) mutual exclusion da_me = da*(1-db), db_me = db*(1-da) suppresses periodic textures shifted by ~1 period;
      (R2) one-sided warp gate (min(w_a,w_b) <= 0.05) requires multi-frame protect4.y/z history at the dropped tap.
    Returns (drop_a, drop_b, smooth_flow)."""
    def _sample_rgb(side,su,sv):
        if rgb_fn is not None:
            return rgb_fn(side,su,sv)
        tv=k.tex(side,su,sv,True,7)
        return [k.channel(tv,c) for c in range(3)]
    b_qa=_sample_rgb('b',au,av)
    a_qb=_sample_rgb('a',bu,bv)
    sa_px=_sf_mad3(k,ac,b_qa)
    sb_px=_sf_mad3(k,bc,a_qb)
    diff_a=_sf_mad3(k,ac,a_qb)
    diff_b=_sf_mad3(k,bc,b_qa)
    if has_box4:
        a4_v=k.tex('a4',au,av,True,7)
        b4_v=k.tex('b4',bu,bv,True,7)
        a4c=[k.channel(a4_v,c) for c in range(3)]
        b4c=[k.channel(b4_v,c) for c in range(3)]
    else:
        dx2,dy2=f(2.5/FULL_W),f(1.5/FULL_H)
        a4c=_sample_rgb('a',k.fa(au,dx2),k.fa(av,dy2))
        b4c=_sample_rgb('b',k.fa(bu,dx2),k.fa(bv,dy2))
    hf_a=k.clampf(k.fm(k.fs(_sf_mad3(k,ac,a4c),f(.015)),f(1/.025)),0,1)
    hf_b=k.clampf(k.fm(k.fs(_sf_mad3(k,bc,b4c),f(.015)),f(1/.025)),0,1)
    ca_eg=k.channel(k.tex('edge_guide',au,av,True,15),3) if has_box4 else f(0)
    cb_eg=k.channel(k.tex('edge_guide',bu,bv,True,15),3) if has_box4 else f(0)
    if has_box4:
        # Subsume 981c248's 3x3 quarter-cell contrast gate (edge_guide4.w): catches thick (>=8px) solid HUD rings/icons
        # whose interior has |A - a4| == 0 while thin 1px glyphs are caught by full-res |A - a4|.
        hf_a=_sf_max(k,hf_a,ca_eg)
        hf_b=_sf_max(k,hf_b,cb_eg)
    dab_q=_sf_mad3(k,a4c,b4c)
    # 1a) High-freq steady static tap (thin text, outlines, icons, AA edges)
    lim_hi=_sf_min(k,f(.080),k.fm(dab,f(.42)))
    inv_lhi=k.fn('amdgcn.rcp',_sf_max(k,lim_hi,f(1e-4)))
    st_hi_a=k.fm(k.clampf(k.fs(f(2),k.fm(k.fm(sa_px,f(2)),inv_lhi)),0,1),hf_a)
    st_hi_b=k.fm(k.clampf(k.fs(f(2),k.fm(k.fm(sb_px,f(2)),inv_lhi)),0,1),hf_b)
    # 1b) Smooth opaque/translucent plate steady static tap (symmetric non-flatness rejects flat sky/ground)
    nf_min=_sf_min(k,diff_a,diff_b)
    nf_sym=k.clampf(k.fm(k.fs(nf_min,k.fm(dab,f(.50))),k.fn('amdgcn.rcp',_sf_max(k,f(.020),k.fm(dab,f(.25))))),0,1)
    st_pl_a=k.fm(k.fm(k.clampf(k.fs(f(2),k.fm(sa_px,f(2/.014))),0,1),
                      k.clampf(k.fm(k.fs(k.fs(sb_px,k.fm(sa_px,f(2.5))),f(.015)),f(1/.020)),0,1)),nf_sym)
    st_pl_b=k.fm(k.fm(k.clampf(k.fs(f(2),k.fm(sb_px,f(2/.014))),0,1),
                      k.clampf(k.fm(k.fs(k.fs(sa_px,k.fm(sb_px,f(2.5))),f(.015)),f(1/.020)),0,1)),nf_sym)
    st_a=_sf_max(k,st_hi_a,st_pl_a)
    st_b=_sf_max(k,st_hi_b,st_pl_b)
    conf=k.clampf(k.fm(k.fs(dab,f(.025)),f(1/.030)),0,1)
    drop_a=k.fm(k.fm(conf,st_a),shA)
    drop_b=k.fm(k.fm(conf,st_b),shB)
    smooth_flow=f(0)
    # Disappearing overlay over smooth background (B(qB) ~= A(qB) while A(qA) != B(qA)): works even without still_history4
    dis_sky=k.fm(k.clampf(k.fm(k.fs(f(.025),sb_px),f(1/.015)),0,1),
                 k.clampf(k.fm(k.fs(k.fs(sa_px,k.fm(sb_px,f(2.5))),f(.035)),f(1/.030)),0,1))
    if has_hist:
        # 1c) Transient pop-up (disappear -> drop A via signed still_history4 < 0 or dis_sky; appear -> drop B)
        # Guarded by smooth flow (cf.xy jump at qA/qB) + 4x4 box conflict + two-sided weight.
        d_qa=k.tex('corrected',au,av,True,3)
        d_qb=k.tex('corrected',bu,bv,True,3)
        df_a=k.fm(_sf_max(k,k.fn('fabs',k.fs(k.channel(d_qa,0),cf0)),k.fn('fabs',k.fs(k.channel(d_qa,1),cf1))),f(4))
        df_b=k.fm(_sf_max(k,k.fn('fabs',k.fs(k.channel(d_qb,0),cf0)),k.fn('fabs',k.fs(k.channel(d_qb,1),cf1))),f(4))
        spd=_sf_max(k,k.fm(_sf_max(k,k.fn('fabs',cf0),k.fn('fabs',cf1)),f(8)),f(1))
        lim_f=_sf_max(k,f(12),k.fm(spd,f(.35)))
        den_f=_sf_max(k,f(6),k.fm(spd,f(.15)))
        smooth_flow=k.clampf(k.fm(k.fs(lim_f,_sf_max(k,df_a,df_b)),k.fn('amdgcn.rcp',den_f)),0,1)
        two_s=k.clampf(k.fm(k.fs(_sf_min(k,w_a,w_b),f(.15)),f(1/.15)),0,1)
        conf_pop=k.fm(k.fm(k.clampf(k.fm(k.fs(dab,f(.050)),f(1/.045)),0,1),
                           k.clampf(k.fm(k.fs(dab_q,f(.025)),f(1/.030)),0,1)),k.fm(two_s,smooth_flow))
        cx=k.clip(k.cast('fptosi',k.fn('floor',k.clampf(k.fm(au,f(QW)),0,QW-1)),'float','i32'),0,QW-1)
        cy=k.clip(k.cast('fptosi',k.fn('floor',k.clampf(k.fm(av,f(QH)),0,QH-1)),'float','i32'),0,QH-1)
        h_qa=k.read('still_history4',k.op('add',k.op('mul',cy,QW),cx))
        dis_hist=k.fm(k.sel(k.compare('olt',h_qa,f(0),'float'),f(1),f(0)),
                      k.clampf(k.fm(k.fs(sa_px,f(.035)),f(1/.035)),0,1))
        dis_g=_sf_max(k,dis_hist,dis_sky)
        drop_dis_a=k.fm(k.fm(conf_pop,dis_g),k.fm(k.fs(f(1),st_b),shA))
        drop_app_b=k.fm(k.fm(conf_pop,k.fm(k.fs(f(1),st_a),k.fs(f(1),st_b))),k.fm(k.fs(f(1),dis_g),shB))
        drop_a=_sf_max(k,drop_a,drop_dis_a)
        drop_b=_sf_max(k,drop_b,drop_app_b)
    # 981c248 (R1) mutual exclusion on two-sided warps: suppress when both taps look static (periodic planks/fence).
    da_2s=k.fm(drop_a,k.fs(f(1),drop_b))
    db_2s=k.fm(drop_b,k.fs(f(1),drop_a))
    if has_onesided_gate:
        # 981c248 (R2) one-sided warp composition: on border/disocclusion warps (min(w_a,w_b) <= 0.05), dropping the
        # sole active tap collapses tot -> 0 and falls back to unwarped B(p). Therefore 981c248 wins on one-sided warps:
        # require its conservative bar (dab > 0.045..0.090, s_px < 0.035, contrast gate, multi-frame protect4.y/z).
        two_w=k.compare('ogt',_sf_min(k,w_a,w_b),f(.05),'float')
        conf_981=k.clampf(k.fm(k.fs(dab,f(.045)),f(1/.045)),0,1)
        ca_1s=ca_eg if has_box4 else hf_a
        cb_1s=cb_eg if has_box4 else hf_b
        d1a=k.fm(k.fm(conf_981,k.clampf(k.fm(k.fs(f(.035),sa_px),f(1/.020)),0,1)),k.fm(ca_1s,shA))
        d1b=k.fm(k.fm(conf_981,k.clampf(k.fm(k.fs(f(.035),sb_px),f(1/.020)),0,1)),k.fm(cb_1s,shB))
        def _hud_hist(su,sv):
            h=k.tex('hud',su,sv,True,7)
            hv=_sf_max(k,k.channel(h,1),k.channel(h,2))
            return k.clampf(k.fm(k.fs(hv,f(.05)),f(1/.15)),0,1)
        da_1s=k.fm(k.fm(d1a,k.fs(f(1),d1b)),_hud_hist(au,av))
        db_1s=k.fm(k.fm(d1b,k.fs(f(1),d1a)),_hud_hist(bu,bv))
        da_e=k.sel(two_w,da_2s,da_1s)
        db_e=k.sel(two_w,db_2s,db_1s)
    else:
        da_e,db_e=da_2s,db_2s
    return da_e,db_e,smooth_flow

def subfix_quarter_eval(k,s,x,y,q,w_a,w_b,*,flow_mode='corrected',hist_ch2=True):
    """Quarter-resolution (480x270) SUB2 precomputation for zero_q -> screen_gather and tr_mix_mask -> tr_gather_fast.
    Offloads heavy flow-continuity (smooth_flow / not_thin), still_history4 pop-up appear/disappear, and smooth-plate
    source-drop logic to 1/16th pixels so 1080p output passes keep auto's wave occupancy (5w / 9w).
    Returns (da_q, db_q, nt_q) where nt_q = not_thin * sf_mov in [0, 1]."""
    u=k.fm(k.fa(k.cf(x),f(.5)),f(1/QW))
    v=k.fm(k.fa(k.cf(y),f(.5)),f(1/QH))
    au=k.fa(u,k.fm(q[0],f(1/QW)))
    av=k.fa(v,k.fm(q[1],f(1/QH)))
    bu=k.fa(u,k.fm(q[2],f(1/QW)))
    bv=k.fa(v,k.fm(q[3],f(1/QH)))
    shA=k.clampf(k.fm(k.fs(k.fm(_sf_max(k,k.fn('fabs',q[0]),k.fn('fabs',q[1])),f(4)),f(2)),f(.5)),0,1)
    shB=k.clampf(k.fm(k.fs(k.fm(_sf_max(k,k.fn('fabs',q[2]),k.fn('fabs',q[3])),f(4)),f(2)),f(.5)),0,1)
    sf_mov=_sf_max(k,shA,shB)
    a4_qa=k.tex('a4',au,av,True,7)
    b4_qb=k.tex('b4',bu,bv,True,7)
    b4_qa=k.tex('b4',au,av,True,7)
    a4_qb=k.tex('a4',bu,bv,True,7)
    ac=[k.channel(a4_qa,c) for c in range(3)]
    bc=[k.channel(b4_qb,c) for c in range(3)]
    b_qa=[k.channel(b4_qa,c) for c in range(3)]
    a_qb=[k.channel(a4_qb,c) for c in range(3)]
    dab_q=_sf_mad3(k,ac,bc)
    sa_q=_sf_mad3(k,ac,b_qa)
    sb_q=_sf_mad3(k,bc,a_qb)
    diff_a=_sf_mad3(k,ac,a_qb)
    diff_b=_sf_mad3(k,bc,b_qa)
    # Flow continuity at qA and qB (quarter-res: corrected_flow in zero_q, lerp(zero_cost4,-half1,lk_confidence) in tr_mix_mask)
    if flow_mode=='corrected':
        d_qa=k.tex('corrected',au,av,True,3)
        d_qb=k.tex('corrected',bu,bv,True,3)
        df_a=k.fm(_sf_max(k,k.fn('fabs',k.fs(k.channel(d_qa,0),q[0])),k.fn('fabs',k.fs(k.channel(d_qa,1),q[1]))),f(4))
        df_b=k.fm(_sf_max(k,k.fn('fabs',k.fs(k.channel(d_qb,0),q[0])),k.fn('fabs',k.fs(k.channel(d_qb,1),q[1]))),f(4))
    else:
        def _q_at(su,sv):
            qx=k.clip(k.cast('fptosi',k.fn('floor',k.clampf(k.fm(su,f(QW)),0,QW-1)),'float','i32'),0,QW-1)
            qy=k.clip(k.cast('fptosi',k.fn('floor',k.clampf(k.fm(sv,f(QH)),0,QH-1)),'float','i32'),0,QH-1)
            qi=k.op('add',k.op('mul',qy,QW),qx)
            tq=k.read('lk_confidence',qi)
            hx=k.fs(f(0),k.read('half1',qi))
            hy=k.fs(f(0),k.read('half1',k.op('add',qi,QN)))
            bx=k.read('zero_cost4',qi)
            by=k.read('zero_cost4',k.op('add',qi,QN))
            return k.lerp(bx,hx,tq),k.lerp(by,hy,tq)
        ha0,ha1=_q_at(au,av)
        hb0,hb1=_q_at(bu,bv)
        df_a=k.fm(_sf_max(k,k.fn('fabs',k.fs(ha0,q[0])),k.fn('fabs',k.fs(ha1,q[1]))),f(4))
        df_b=k.fm(_sf_max(k,k.fn('fabs',k.fs(hb0,q[0])),k.fn('fabs',k.fs(hb1,q[1]))),f(4))
    spd=_sf_max(k,k.fm(_sf_max(k,k.fn('fabs',q[0]),k.fn('fabs',q[1])),f(8)),f(1))
    lim_p=_sf_max(k,f(8),k.fm(spd,f(.25)))
    inv_dp=k.fn('amdgcn.rcp',_sf_max(k,f(4),k.fm(spd,f(.12))))
    smooth_flow=k.clampf(k.fm(k.fs(lim_p,_sf_max(k,df_a,df_b)),inv_dp),0,1)
    lim_f=_sf_max(k,f(12),k.fm(spd,f(.35)))
    inv_df=k.fn('amdgcn.rcp',_sf_max(k,f(6),k.fm(spd,f(.15))))
    not_thin=k.clampf(k.fm(k.fs(lim_f,_sf_min(k,df_a,df_b)),inv_df),0,1)
    # Smooth plate steady static tap (quarter-res) + disocclusion-ratio guard (reject moving FG where s_other >> dab)
    nf_min=_sf_min(k,diff_a,diff_b)
    nf_sym=k.clampf(k.fm(k.fs(nf_min,k.fm(dab_q,f(.50))),k.fn('amdgcn.rcp',_sf_max(k,f(.020),k.fm(dab_q,f(.25))))),0,1)
    lim_dq=k.fa(k.fm(dab_q,f(2.5)),f(.10))
    dis_ok_a=k.clampf(k.fm(k.fs(lim_dq,sb_q),f(1/.06)),0,1)
    dis_ok_b=k.clampf(k.fm(k.fs(lim_dq,sa_q),f(1/.06)),0,1)
    st_pl_a=k.fm(k.fm(k.fm(k.clampf(k.fs(f(2),k.fm(sa_q,f(2/.016))),0,1),
                           k.clampf(k.fm(k.fs(k.fs(sb_q,k.fm(sa_q,f(2.5))),f(.015)),f(1/.020)),0,1)),nf_sym),dis_ok_a)
    st_pl_b=k.fm(k.fm(k.fm(k.clampf(k.fs(f(2),k.fm(sb_q,f(2/.016))),0,1),
                           k.clampf(k.fm(k.fs(k.fs(sa_q,k.fm(sb_q,f(2.5))),f(.015)),f(1/.020)),0,1)),nf_sym),dis_ok_b)
    conf_q=k.clampf(k.fm(k.fs(dab_q,f(.025)),f(1/.030)),0,1)
    drop_a=k.fm(k.fm(conf_q,st_pl_a),shA)
    drop_b=k.fm(k.fm(conf_q,st_pl_b),shB)
    # Transient pop-up appear / disappear (quarter-res)
    two_s=k.clampf(k.fm(k.fs(_sf_min(k,w_a,w_b),f(.15)),f(1/.15)),0,1)
    conf_pop=k.fm(k.clampf(k.fm(k.fs(dab_q,f(.055)),f(1/.045)),0,1),k.fm(two_s,smooth_flow))
    cx=k.clip(k.cast('fptosi',k.fn('floor',k.clampf(k.fm(au,f(QW)),0,QW-1)),'float','i32'),0,QW-1)
    cy=k.clip(k.cast('fptosi',k.fn('floor',k.clampf(k.fm(av,f(QH)),0,QH-1)),'float','i32'),0,QH-1)
    h_qa=k.read('still_history4',k.op('add',k.op('mul',cy,QW),cx))
    dis_hist=k.fm(k.sel(k.compare('olt',h_qa,f(0),'float'),f(1),f(0)),
                  k.clampf(k.fm(k.fs(sa_q,f(.030)),f(1/.030)),0,1))
    dis_sky=k.fm(k.fm(k.clampf(k.fm(k.fs(f(.025),sb_q),f(1/.015)),0,1),
                      k.clampf(k.fm(k.fs(k.fs(sa_q,k.fm(sb_q,f(2.5))),f(.035)),f(1/.030)),0,1)),dis_ok_b)
    dis_g=_sf_max(k,dis_hist,dis_sky)
    app_chg=k.clampf(k.fm(k.fs(sb_q,f(.030)),f(1/.030)),0,1)
    drop_dis_a=k.fm(k.fm(conf_pop,dis_g),k.fm(k.fs(f(1),st_pl_b),shA))
    drop_app_b=k.fm(k.fm(conf_pop,k.fm(k.fs(f(1),st_pl_a),k.fs(f(1),st_pl_b))),k.fm(k.fm(k.fs(f(1),dis_g),app_chg),shB))
    drop_a=_sf_max(k,drop_a,drop_dis_a)
    drop_b=_sf_max(k,drop_b,drop_app_b)
    # 981c248 (R1) mutual exclusion + (R2) one-sided warp protect4 gate
    da_e=k.fm(drop_a,k.fs(f(1),drop_b))
    db_e=k.fm(drop_b,k.fs(f(1),drop_a))
    two_w=k.compare('ogt',_sf_min(k,w_a,w_b),f(.05),'float')
    def _hud_h(su,sv):
        h=k.tex('hud',su,sv,True,7 if hist_ch2 else 3)
        hv=_sf_max(k,k.channel(h,1),k.channel(h,2)) if hist_ch2 else k.channel(h,1)
        return k.clampf(k.fm(k.fs(hv,f(.05)),f(1/.15)),0,1)
    pa_s=k.sel(two_w,f(1),_hud_h(au,av))
    pb_s=k.sel(two_w,f(1),_hud_h(bu,bv))
    return k.fm(da_e,pa_s),k.fm(db_e,pb_s),k.fm(not_thin,sf_mov)

def subfix_lean_source_drop(k,au,av,bu,bv,ac,bc,dab,shA,shB,w_a,w_b):
    """Ultra-lean full-res thin-glyph / sharp-edge source drop using ONLY already-loaded T# a & T# b (0 extra SGPRs).
    Composes with quarter-res subfix_quarter_eval via 981c248 mutual exclusion + two-sided gate (one-sided drops
    are handled in quarter-res with the protect4 gate)."""
    b_qa_v=k.tex('b',au,av,True,7)
    a_qb_v=k.tex('a',bu,bv,True,7)
    b_qa=[k.channel(b_qa_v,c) for c in range(3)]
    a_qb=[k.channel(a_qb_v,c) for c in range(3)]
    sa_px=_sf_mad3(k,ac,b_qa)
    sb_px=_sf_mad3(k,bc,a_qb)
    diff_a=_sf_mad3(k,ac,a_qb)
    diff_b=_sf_mad3(k,bc,b_qa)
    dx2,dy2=f(2.5/FULL_W),f(1.5/FULL_H)
    a_lp_v=k.tex('a',k.fa(au,dx2),k.fa(av,dy2),True,7)
    b_lp_v=k.tex('b',k.fa(bu,dx2),k.fa(bv,dy2),True,7)
    a_lp=[k.channel(a_lp_v,c) for c in range(3)]
    b_lp=[k.channel(b_lp_v,c) for c in range(3)]
    hf_a=k.clampf(k.fm(k.fs(_sf_mad3(k,ac,a_lp),f(.015)),f(1/.025)),0,1)
    hf_b=k.clampf(k.fm(k.fs(_sf_mad3(k,bc,b_lp),f(.015)),f(1/.025)),0,1)
    lim_hi=_sf_min(k,f(.080),k.fm(dab,f(.42)))
    inv_lhi=k.fn('amdgcn.rcp',_sf_max(k,lim_hi,f(1e-4)))
    st_hi_a=k.fm(k.clampf(k.fs(f(2),k.fm(k.fm(sa_px,f(2)),inv_lhi)),0,1),hf_a)
    st_hi_b=k.fm(k.clampf(k.fs(f(2),k.fm(k.fm(sb_px,f(2)),inv_lhi)),0,1),hf_b)
    nf_min=_sf_min(k,diff_a,diff_b)
    nf_sym=k.clampf(k.fm(k.fs(nf_min,k.fm(dab,f(.50))),k.fn('amdgcn.rcp',_sf_max(k,f(.020),k.fm(dab,f(.25))))),0,1)
    st_pl_a=k.fm(k.fm(k.clampf(k.fs(f(2),k.fm(sa_px,f(2/.014))),0,1),
                      k.clampf(k.fm(k.fs(k.fs(sb_px,k.fm(sa_px,f(2.5))),f(.015)),f(1/.020)),0,1)),nf_sym)
    st_pl_b=k.fm(k.fm(k.clampf(k.fs(f(2),k.fm(sb_px,f(2/.014))),0,1),
                      k.clampf(k.fm(k.fs(k.fs(sa_px,k.fm(sb_px,f(2.5))),f(.015)),f(1/.020)),0,1)),nf_sym)
    conf=k.clampf(k.fm(k.fs(dab,f(.025)),f(1/.030)),0,1)
    lim_df=k.fa(k.fm(dab,f(2.5)),f(.10))
    ok_da=k.clampf(k.fm(k.fs(lim_df,sb_px),f(1/.06)),0,1)
    ok_db=k.clampf(k.fm(k.fs(lim_df,sa_px),f(1/.06)),0,1)
    da=k.fm(k.fm(conf,_sf_max(k,st_hi_a,st_pl_a)),k.fm(shA,ok_da))
    db=k.fm(k.fm(conf,_sf_max(k,st_hi_b,st_pl_b)),k.fm(shB,ok_db))
    # 981c248 mutual exclusion + two-sided warp gate (min(w_a,w_b) > 0.05)
    two_w=k.compare('ogt',_sf_min(k,w_a,w_b),f(.05),'float')
    da_e=k.sel(two_w,k.fm(da,k.fs(f(1),db)),f(0))
    db_e=k.sel(two_w,k.fm(db,k.fs(f(1),da)),f(0))
    return da_e,db_e

def subfix_lean_hf_drop(k,au,av,bu,bv,ac,bc,dab,sa,sb,w_a,w_b,label_in='sf_conf'):
    """Minimal-VGPR full-res thin-glyph source drop for tr_gather_fast (keeps 9w occupancy, <=28V/<=48S).
    Smooth plates & pop-ups are already handled at quarter-res in tr_mix_mask; this handles 1px thin glyphs
    by gating low-pass fetches on sa_px < lim_hi / sb_px < lim_hi (fewer fetches + smaller VGPR live range)."""
    dx2,dy2=f(2.5/FULL_W),f(1.5/FULL_H)
    lim_hi=_sf_min(k,f(.080),k.fm(dab,f(.42)))
    inv_lhi=k.fn('amdgcn.rcp',_sf_max(k,lim_hi,f(1e-4)))
    lim_dis=k.fa(k.fm(dab,f(2.5)),f(.08))
    conf=k.clampf(k.fm(k.fs(dab,f(.025)),f(1/.030)),0,1)
    # Side A: fetch a_lp only when A(qA) ~= B(qA); keep only 1-bit sa_nondis across %sf_hfa (0 extra VGPRs)
    b_qa_v=k.tex('b',au,av,True,7)
    sa_px=_sf_mad3(k,ac,[k.channel(b_qa_v,c) for c in range(3)])
    sa_nondis=k.compare('olt',sa_px,lim_dis,'float')
    ca_ok=k.compare('olt',sa_px,lim_hi,'float')
    k.e(f'  br i1 {ca_ok},label %sf_hfa,label %sf_hfa_done')
    k.e('sf_hfa:')
    a_lp_v=k.tex('a',k.fa(au,dx2),k.fa(av,dy2),True,7)
    hf_a=k.clampf(k.fm(k.fs(_sf_mad3(k,ac,[k.channel(a_lp_v,c) for c in range(3)]),f(.015)),f(1/.025)),0,1)
    da_v=k.fm(k.fm(conf,k.fm(k.clampf(k.fs(f(2),k.fm(k.fm(sa_px,f(2)),inv_lhi)),0,1),hf_a)),sa)
    k.e('  br label %sf_hfa_done')
    k.e('sf_hfa_done:')
    da0=k.v(f'phi float [{f(0)},%{label_in}],[{da_v},%sf_hfa]')
    # Side B: fetch b_lp only when B(qB) ~= A(qB) and sa_px < lim_dis; suppress da0 if sb_px >= lim_dis
    a_qb_v=k.tex('a',bu,bv,True,7)
    sb_px=_sf_mad3(k,bc,[k.channel(a_qb_v,c) for c in range(3)])
    da=k.sel(k.compare('olt',sb_px,lim_dis,'float'),da0,f(0))
    cb_ok=k.op('and',k.compare('olt',sb_px,lim_hi,'float'),sa_nondis,'i1')
    k.e(f'  br i1 {cb_ok},label %sf_hfb,label %sf_hfb_done')
    k.e('sf_hfb:')
    b_lp_v=k.tex('b',k.fa(bu,dx2),k.fa(bv,dy2),True,7)
    hf_b=k.clampf(k.fm(k.fs(_sf_mad3(k,bc,[k.channel(b_lp_v,c) for c in range(3)]),f(.015)),f(1/.025)),0,1)
    db_v=k.fm(k.fm(conf,k.fm(k.clampf(k.fs(f(2),k.fm(k.fm(sb_px,f(2)),inv_lhi)),0,1),hf_b)),sb)
    k.e('  br label %sf_hfb_done')
    k.e('sf_hfb_done:')
    db=k.v(f'phi float [{f(0)},%sf_hfa_done],[{db_v},%sf_hfb]')
    # 981c248 mutual exclusion + two-sided gate
    two_w=k.compare('ogt',_sf_min(k,w_a,w_b),f(.05),'float')
    return k.sel(two_w,k.fm(da,k.fs(f(1),db)),f(0)),k.sel(two_w,k.fm(db,k.fs(f(1),da)),f(0))

def subfix_lean_dest_core(k,x,y,rgb,nt_q,label_in,tag=''):
    """Ultra-lean destination steady core lock using ONLY x, y, rgb, nt_q and integer T# a/b loads (0 live flow VGPRs).
    Includes opposite-slope symmetric-crossing guard (da_o * db_o >= -1e-4) to reject moving periodic planks."""
    a0_v=k.tex('a',x,y,mask=7)
    b0_v=k.tex('b',x,y,mask=7)
    a0c=[k.channel(a0_v,c) for c in range(3)]
    b0c=[k.channel(b0_v,c) for c in range(3)]
    d0=_sf_mad3(k,a0c,b0c)
    dm=_sf_mad3(k,b0c,rgb)
    run_c=k.op('and',k.compare('olt',d0,f(.045),'float'),k.compare('ogt',dm,f(.028),'float'),'i1')
    k.e(f'  br i1 {run_c},label %sf_lcore{tag},label %sf_lcore_done{tag}')
    k.e(f'sf_lcore{tag}:')
    x2=k.clip(k.op('add',x,2),0,FULL_W-1)
    y2=k.clip(k.op('add',y,1),0,FULL_H-1)
    ap_v=k.tex('a',x2,y2,mask=7)
    bp_v=k.tex('b',x2,y2,mask=7)
    apc=[k.channel(ap_v,c) for c in range(3)]
    bpc=[k.channel(bp_v,c) for c in range(3)]
    al0=k.fm(k.fa(k.fa(a0c[0],a0c[1]),a0c[2]),f(1/3))
    bl0=k.fm(k.fa(k.fa(b0c[0],b0c[1]),b0c[2]),f(1/3))
    alp=k.fm(k.fa(k.fa(apc[0],apc[1]),apc[2]),f(1/3))
    blp=k.fm(k.fa(k.fa(bpc[0],bpc[1]),bpc[2]),f(1/3))
    same_sl=k.sel(k.compare('olt',k.fm(k.fs(alp,al0),k.fs(blp,bl0)),f(-1e-4),'float'),f(0),f(1))
    hf_p=k.clampf(k.fm(k.fs(_sf_mad3(k,b0c,bpc),f(.015)),f(1/.025)),0,1)
    lim_c=_sf_min(k,f(.045),k.fm(dm,f(.30)))
    core_s=k.clampf(k.fs(f(2),k.fm(k.fm(d0,f(2)),k.fn('amdgcn.rcp',_sf_max(k,lim_c,f(1e-4))))),0,1)
    core_m=k.clampf(k.fm(k.fs(dm,f(.028)),f(1/.032)),0,1)
    w_core=k.fm(k.fm(k.fm(core_s,core_m),k.fm(hf_p,same_sl)),nt_q)
    locked=[k.lerp(rgb[c],b0c[c],w_core) for c in range(3)]
    k.e(f'  br label %sf_lcore_done{tag}')
    k.e(f'sf_lcore_done{tag}:')
    out=[k.v(f'phi float [{rgb[c]},%{label_in}],[{locked[c]},%sf_lcore{tag}]') for c in range(3)]
    return out,f'sf_lcore_done{tag}'

def subfix_dest_core(k,s,u,v,cf0,cf1,au,av,bu,bv,rgb,d0,b0,moving,label_in,tag='',*,has_box4=True,rgb_fn=None,a0=None):
    """Generalized destination steady core lock (bit 8 subfix), guarded by high-frequency local contrast
    (hf_p), min(df_a,df_b) flow continuity (0 thin-pole FG holes), and opposite-slope symmetric-crossing
    rejection (da_y*db_y >= -1e-4 & da_x*db_x >= -1e-4) so moving periodic planks never crack.
    has_box4=False avoids aliased b4 in pc_out & c2_out via 2-tap +-2px low-pass of b."""
    dm=_sf_mad3(k,b0,rgb)
    run_c=k.op('and',k.compare('olt',d0,f(.045),'float'),k.compare('ogt',dm,f(.028),'float'),'i1')
    k.e(f'  br i1 {run_c},label %sf_core{tag},label %sf_core_done{tag}')
    k.e(f'sf_core{tag}:')
    def _srgb(side,su,sv):
        if rgb_fn is not None:
            return rgb_fn(side,su,sv)
        tv=k.tex(side,su,sv,True,7)
        return [k.channel(tv,c) for c in range(3)]
    def _l3(c):
        return k.fm(k.fa(k.fa(c[0],c[1]),c[2]),f(1/3))
    a0r=a0 if a0 is not None else b0
    al0,bl0=_l3(a0r),_l3(b0)
    if has_box4:
        b4_v=k.tex('b4',u,v,True,7)
        b4c=[k.channel(b4_v,c) for c in range(3)]
        # Reject opposite-slope symmetric wave crossings along y (+2px) and x (+2px)
        ay_c=_srgb('a',u,k.fa(v,f(2/FULL_H)))
        by_c=_srgb('b',u,k.fa(v,f(2/FULL_H)))
        opp_y=k.compare('olt',k.fm(k.fs(_l3(ay_c),al0),k.fs(_l3(by_c),bl0)),f(-1e-4),'float')
        ax_c=_srgb('a',k.fa(u,f(2/FULL_W)),v)
        bx_c=_srgb('b',k.fa(u,f(2/FULL_W)),v)
        opp_x=k.compare('olt',k.fm(k.fs(_l3(ax_c),al0),k.fs(_l3(bx_c),bl0)),f(-1e-4),'float')
        same_sl=k.sel(k.op('or',opp_y,opp_x,'i1'),f(0),f(1))
    else:
        dx2,dy2=f(2.5/FULL_W),f(1.5/FULL_H)
        a4c=_srgb('a',k.fa(u,dx2),k.fa(v,dy2))
        b4c=_srgb('b',k.fa(u,dx2),k.fa(v,dy2))
        opp_o=k.compare('olt',k.fm(k.fs(_l3(a4c),al0),k.fs(_l3(b4c),bl0)),f(-1e-4),'float')
        same_sl=k.sel(opp_o,f(0),f(1))
    hf_p=k.clampf(k.fm(k.fs(_sf_mad3(k,b0,b4c),f(.015)),f(1/.025)),0,1)
    lim_c=_sf_min(k,f(.045),k.fm(dm,f(.30)))
    core_s=k.clampf(k.fs(f(2),k.fm(k.fm(d0,f(2)),k.fn('amdgcn.rcp',_sf_max(k,lim_c,f(1e-4))))),0,1)
    core_m=k.clampf(k.fm(k.fs(dm,f(.028)),f(1/.032)),0,1)
    d_qa=k.tex('corrected',au,av,True,3)
    d_qb=k.tex('corrected',bu,bv,True,3)
    df_a=k.fm(_sf_max(k,k.fn('fabs',k.fs(k.channel(d_qa,0),cf0)),k.fn('fabs',k.fs(k.channel(d_qa,1),cf1))),f(4))
    df_b=k.fm(_sf_max(k,k.fn('fabs',k.fs(k.channel(d_qb,0),cf0)),k.fn('fabs',k.fs(k.channel(d_qb,1),cf1))),f(4))
    spd=_sf_max(k,k.fm(_sf_max(k,k.fn('fabs',cf0),k.fn('fabs',cf1)),f(8)),f(1))
    not_thin=k.clampf(k.fm(k.fs(_sf_max(k,f(12),k.fm(spd,f(.35))),_sf_min(k,df_a,df_b)),
                           k.fn('amdgcn.rcp',_sf_max(k,f(6),k.fm(spd,f(.15))))),0,1)
    w_core=k.fm(k.fm(k.fm(core_s,core_m),k.fm(hf_p,same_sl)),k.fm(moving,not_thin))
    locked=[k.lerp(rgb[c],b0[c],w_core) for c in range(3)]
    k.e(f'  br label %sf_core_done{tag}')
    k.e(f'sf_core_done{tag}:')
    out=[k.v(f'phi float [{rgb[c]},%{label_in}],[{locked[c]},%sf_core{tag}]') for c in range(3)]
    return out,f'sf_core_done{tag}'

def gather(k,s,post=None):
    """post(k,s,x,y,d,rgb) -> rgb: optional last step on the generated colour (gmv_gather); None keeps the old code"""
    _,x,y=k.init(FULL_W,FULL_H)
    reset=k.read(s['inputs'][-1],0)
    paused=k.compare('une',reset,f(0),'float')
    k.e(f'  br i1 {paused},label %copy,label %infer')
    k.e('copy:')
    k.tstore('mid',x,y,k.tex('b',x,y))
    k.e('  br label %exit')
    k.e('infer:')
    u=k.fm(k.fa(k.cf(x),f(.5)),f(1/FULL_W))
    v=k.fm(k.fa(k.cf(y),f(.5)),f(1/FULL_H))
    field=k.tex('corrected',u,v,True)
    mask=k.channel(k.tex('mask',u,v,True,1),0)
    steady=s['steady']
    support=k.tex('hud',u,v,True,15 if steady else 1)
    protect=k.channel(support,0)
    zero=k.channel(k.tex('zero',u,v,True,1),0)
    d=[k.channel(field,c) for c in range(4)]
    infer_label='infer'
    guards=None
    gfix=None
    subfix=None
    if s.get('mvflags') is not None:
        # gmv_gather runtime flags (gflags2.x): bits 0-1 cell mode (0 bilinear, 1 best of the 4 cells, 2 nearest
        # cell), bit 2 stationary / edge guards (protect4 channels 1-2), bit 3 v2.36 HUD guard (gmv.hud236),
        # bit 7 gatherfix: hud-file source drop, edge valid-side / both-out -> B(p), contrast-gated guards (edge_guide4.w),
        # bit 8 subfix: generalized static-overlay source drop, pop-up handling, steady core lock
        word=k.v(f'extractelement <4 x i32> {k.desc(s["mvflags"])},i32 0')
        cell=k.op('and',word,3)
        guards=k.compare('ne',k.op('and',word,4),0)
        s['_hudflag']=k.compare('ne',k.op('and',word,8),0)
        gfix=k.compare('ne',k.op('and',word,128),0)
        subfix=k.compare('ne',k.op('and',word,256),0)
        s['_gfix_guards']=k.op('and',gfix,guards,'i1')
    elif s.get('subflags') is not None:
        word=k.v(f'extractelement <4 x i32> {k.desc(s["subflags"])},i32 0')
        subfix=k.compare('ne',k.op('and',word,256),0)
    if s.get('mvflags') is not None:
        if steady:
            ch=[k.channel(support,c) for c in range(4)]
            c1_old=k.sel(guards,ch[1],f(0))
            c2_old=k.sel(guards,ch[2],f(0))
            gf_g=s['_gfix_guards']
            k.e(f'  br i1 {gf_g},label %gfix_dst,label %gfix_dst_done')
            k.e('gfix_dst:')
            sc_d=k.channel(k.tex('edge_guide',u,v,True,15),3)
            c1_new=k.fm(ch[1],sc_d)
            c2_new=k.fm(ch[2],sc_d)
            k.e('  br label %gfix_dst_done')
            k.e('gfix_dst_done:')
            c1=k.v(f'phi float [{c1_old},%infer],[{c1_new},%gfix_dst]')
            c2=k.v(f'phi float [{c2_old},%infer],[{c2_new},%gfix_dst]')
            support=k.vec([ch[0],c1,c2,ch[3]])
            infer_label='gfix_dst_done'
        d,mask,infer_label=cell_pick(k,x,y,u,v,cell,d,mask,infer_label)
    if s['edge_history']:
        def maximum(a,b):
            return k.v(f'call float @llvm.maxnum.f32(float {a},float {b})')
        da,db,dc,dd=[k.fn('fabs',v) for v in d]
        extent=maximum(maximum(da,db),maximum(dc,dd))
        stationary=maximum(k.channel(support,1),k.channel(support,2))
        motion=k.clampf(k.fm(k.fs(extent,f(.80)),f(1/.65)),0,1)
        support_edge=k.clampf(k.fm(k.fs(stationary,f(.075)),f(1/.25)),0,1)
        strength=k.fm(motion,support_edge)
        active=k.compare('ogt',strength,f(0),'float')
        k.e(f'  br i1 {active},label %edge_guided,label %edge_done')
        k.e('edge_guided:')
        values=[k.lerp(a,b,strength) for a,b in zip([*d,mask],guided(k,x,y))]
        k.e('  br label %edge_done')
        k.e('edge_done:')
        res=[k.v(f'phi float [{a},%{infer_label}],[{b},%guided_mix_done]') for a,b in zip([*d,mask],values)]
        d,mask=res[:4],res[4]
        infer_label='edge_done'
    au=k.fa(u,k.fm(d[0],f(1/QW)))
    av=k.fa(v,k.fm(d[1],f(1/QH)))
    bu=k.fa(u,k.fm(d[2],f(1/QW)))
    bv=k.fa(v,k.fm(d[3],f(1/QH)))
    sample_label=infer_label
    use_b=None
    if steady:
        def ramp(dx,dy):
            x=k.fn('fabs',dx)
            y=k.fn('fabs',dy)
            extent=k.v(f'call float @llvm.maxnum.f32(float {x},float {y})')
            return k.clampf(k.fm(k.fs(extent,f(.80)),f(1/.65)),0,1)
        sa=ramp(d[0],d[1])
        sb=ramp(d[2],d[3])
        motion=k.v(f'call float @llvm.maxnum.f32(float {sa},float {sb})')
        anchor=k.fm(k.channel(support,1),motion)
        structure=k.fm(k.channel(support,2),motion)
        inverse_mask=k.fs(f(1),mask)
        moving=k.compare('ogt',motion,f(0),'float')
        if gfix is not None:
            enter_own=k.op('or',moving,gfix,'i1')
            k.e(f'  br i1 {enter_own},label %owners,label %sample')
            k.e('owners:')
            k.e(f'  br i1 {gfix},label %owners_gf,label %owners_old')
            k.e('owners_old:')
            def keep_old(su,sv,shift):
                src=k.channel(k.tex('hud',su,sv,True,3),1)
                src=k.sel(guards,src,f(0))
                trust=k.clampf(k.fm(k.fs(src,f(.60)),f(1/.40)),0,1)
                return k.fs(f(1),k.fm(trust,shift))
            wa_o=k.fm(mask,keep_old(au,av,sa))
            wb_o=k.fm(inverse_mask,keep_old(bu,bv,sb))
            k.e('  br label %owners_norm')
            k.e('owners_gf:')
            # (ii) Smoothstep edge fade over R = 48 px (1/40 in u, 1/22.5 in v): erases the 1-px vignette
            # rectangle border at |v|/2 while keeping pure valid-side warp outside and B(p) when both leave.
            def fmin(p,q):return k.v(f'call float @llvm.minnum.f32(float {p},float {q})')
            def fmax(p,q):return k.v(f'call float @llvm.maxnum.f32(float {p},float {q})')
            def edge_fade(su,sv):
                du=k.fm(fmin(su,k.fs(f(1),su)),f(FULL_W/48.0))
                dv=k.fm(fmin(sv,k.fs(f(1),sv)),f(FULL_H/48.0))
                t=k.clampf(fmin(du,dv),0,1)
                return k.fm(k.fm(t,t),k.fs(f(3),k.fm(f(2),t)))
            ea=edge_fade(au,av)
            eb=edge_fade(bu,bv)
            a_in=k.compare('ogt',ea,f(0),'float')
            b_in=k.compare('ogt',eb,f(0),'float')
            both_out=k.op('and',k.op('xor',a_in,'true','i1'),k.op('xor',b_in,'true','i1'),'i1')
            wa_e=k.fm(mask,ea)
            wb_e=k.fm(inverse_mask,eb)
            se=k.fa(wa_e,wb_e)
            se_ok=k.compare('ogt',se,f(1e-4),'float')
            inv_se=k.fn('amdgcn.rcp',fmax(se,f(1e-4)))
            ma0=k.sel(se_ok,k.fm(wa_e,inv_se),k.sel(a_in,f(1),f(0)))
            mb0=k.sel(se_ok,k.fm(wb_e,inv_se),k.sel(b_in,f(1),f(0)))
            # (i) HUD-file source drop (same circle r+1 / rect +1 px geometry as pcnet._hud_drop)
            hudw=k.v(f'extractelement <4 x i32> {k.desc(s["gtable"])},i32 3')
            hlive=k.op('and',s['_hudflag'],k.compare('ne',hudw,0),'i1')
            hb=[k.op('shl',k.op('and',k.op('lshr',hudw,8*j),255),3) for j in range(4)]
            hcirc=k.compare('eq',hb[3],0)
            hlc=k.op('and',hlive,hcirc,'i1')
            hlr=k.op('and',hlive,k.op('xor',hcirc,'true','i1'),'i1')
            k.e(f'  br i1 {hlc},label %gf_hc,label %gf_hq')
            k.e('gf_hq:')
            k.e(f'  br i1 {hlr},label %gf_hr,label %gf_hj')
            houts={}
            for hlab in ('gf_hc','gf_hr'):
                k.e(f'{hlab}:')
                if hlab=='gf_hc':
                    hcx,hcy=k.cf(k.op('shl',hb[0],1)),k.cf(k.op('shl',hb[1],1))
                    hd1=k.op('shl',k.op('add',hb[2],1),1)
                    hr2=k.cf(k.op('mul',hd1,hd1))
                else:
                    hcx=k.cf(k.op('add',hb[0],k.op('sub',hb[2],1)))
                    hcy=k.cf(k.op('add',hb[1],k.op('sub',hb[3],1)))
                    hhx=k.cf(k.op('add',k.op('sub',hb[2],hb[0]),2))
                    hhy=k.cf(k.op('add',k.op('sub',hb[3],hb[1]),2))
                def hbad(su,sv):
                    ex=k.fs(k.fs(k.fm(su,f(2*FULL_W)),f(1)),hcx)
                    ey=k.fs(k.fs(k.fm(sv,f(2*FULL_H)),f(1)),hcy)
                    if hlab=='gf_hc':
                        return k.compare('ole',k.fa(k.fm(ex,ex),k.fm(ey,ey)),hr2,'float')
                    return k.op('and',k.compare('ole',k.fn('fabs',ex),hhx,'float'),
                                k.compare('ole',k.fn('fabs',ey),hhy,'float'),'i1')
                houts[hlab]=(k.sel(hbad(au,av),f(0),ma0),k.sel(hbad(bu,bv),f(0),mb0))
                k.e('  br label %gf_hj')
            k.e('gf_hj:')
            wa_n=k.v(f'phi float [{ma0},%gf_hq],[{houts["gf_hc"][0]},%gf_hc],[{houts["gf_hr"][0]},%gf_hr]')
            wb_n=k.v(f'phi float [{mb0},%gf_hq],[{houts["gf_hc"][1]},%gf_hc],[{houts["gf_hr"][1]},%gf_hr]')
            k.e('  br label %owners_norm')
            k.e('owners_norm:')
            wa=k.v(f'phi float [{wa_o},%owners_old],[{wa_n},%gf_hj]')
            wb=k.v(f'phi float [{wb_o},%owners_old],[{wb_n},%gf_hj]')
            ub_o=k.v(f'phi i1 [false,%owners_old],[{both_out},%gf_hj]')
            total=k.fa(wa,wb)
            safe=k.v(f'call float @llvm.maxnum.f32(float {total},float {f(.0001)})')
            inv=k.fn('amdgcn.rcp',safe)
            na=k.fm(wa,inv)
            nb=k.fm(wb,inv)
            recheck=k.clampf(k.fm(k.fs(f(.18),total),f(1/.18)),0,1)
            k.e('  br label %sample')
            k.e('sample:')
            w_a=k.v(f'phi float [{mask},%{infer_label}],[{na},%owners_norm]')
            w_b=k.v(f'phi float [{inverse_mask},%{infer_label}],[{nb},%owners_norm]')
            fallback=k.v(f'phi float [{f(0)},%{infer_label}],[{recheck},%owners_norm]')
            use_b=k.v(f'phi i1 [false,%{infer_label}],[{ub_o},%owners_norm]')
            sample_label='sample'
        else:
            k.e(f'  br i1 {moving},label %owners,label %sample')
            k.e('owners:')
            def keep(su,sv,shift):
                src=k.channel(k.tex('hud',su,sv,True,3),1)
                if guards is not None:
                    src=k.sel(guards,src,f(0))
                trust=k.clampf(k.fm(k.fs(src,f(.60)),f(1/.40)),0,1)
                return k.fs(f(1),k.fm(trust,shift))
            wa=k.fm(mask,keep(au,av,sa))
            wb=k.fm(inverse_mask,keep(bu,bv,sb))
            total=k.fa(wa,wb)
            safe=k.v(f'call float @llvm.maxnum.f32(float {total},float {f(.0001)})')
            inv=k.fn('amdgcn.rcp',safe)
            na=k.fm(wa,inv)
            nb=k.fm(wb,inv)
            recheck=k.clampf(k.fm(k.fs(f(.18),total),f(1/.18)),0,1)
            k.e('  br label %sample')
            k.e('sample:')
            w_a=k.v(f'phi float [{mask},%{infer_label}],[{na},%owners]')
            w_b=k.v(f'phi float [{inverse_mask},%{infer_label}],[{nb},%owners]')
            fallback=k.v(f'phi float [{f(0)},%{infer_label}],[{recheck},%owners]')
            sample_label='sample'
    a=k.tex('a',au,av,True,7)
    b=k.tex('b',bu,bv,True,7)
    sf_mov=None
    if steady and (gfix is not None or subfix is not None):
        ac=[k.channel(a,c) for c in range(3)]
        bc=[k.channel(b,c) for c in range(3)]
        dab=_sf_mad3(k,ac,bc)
        if subfix is not None:
            shA=k.clampf(k.fm(k.fs(k.fm(_sf_max(k,k.fn('fabs',d[0]),k.fn('fabs',d[1])),f(4)),f(2)),f(.5)),0,1)
            shB=k.clampf(k.fm(k.fs(k.fm(_sf_max(k,k.fn('fabs',d[2]),k.fn('fabs',d[3])),f(4)),f(2)),f(.5)),0,1)
            sf_mov=_sf_max(k,shA,shB)
            sf_moving=k.compare('ogt',sf_mov,f(0),'float')
            run_sf=k.op('and',subfix,k.op('and',sf_moving,k.compare('ogt',dab,f(.025),'float'),'i1'),'i1')
            k.e(f'  br i1 {run_sf},label %sf_conf,label %sf_conf_alt')
            k.e('sf_conf:')
            if gfix is not None:
                # gmv_gather: full SUB2 source drop + 981c248 (R1) mutual exclusion & (R2) one-sided protect4 gate
                da_s,db_s,_=subfix_source_drop(k,s,d[0],d[1],au,av,bu,bv,ac,bc,dab,shA,shB,w_a,w_b,has_hist=True)
            else:
                # screen_gather (FULL): quarter-res zero_q precompute in edge_guide4.w + ultra-lean full-res thin-glyph
                # drop (keeps <=48V / 5 waves occupancy, matching auto).
                p_eg=k.channel(k.tex('edge_guide',k.op('lshr',x,2),k.op('lshr',y,2),mask=15),3)
                nt_i=k.fn('floor',k.fm(p_eg,f(1/32)))
                sd_q=k.fm(k.fs(k.fs(p_eg,k.fm(nt_i,f(32))),f(15)),f(1/15))
                da_q=_sf_max(k,sd_q,f(0))
                db_q=_sf_max(k,k.fs(f(0),sd_q),f(0))
                da_f,db_f=subfix_lean_source_drop(k,au,av,bu,bv,ac,bc,dab,shA,shB,w_a,w_b)
                da_m=_sf_max(k,da_q,da_f)
                db_m=_sf_max(k,db_q,db_f)
                da_s=k.fm(da_m,k.fs(f(1),db_m))
                db_s=k.fm(db_m,k.fs(f(1),da_m))
            wa_s=k.fm(w_a,k.fs(f(1),da_s))
            wb_s=k.fm(w_b,k.fs(f(1),db_s))
            tot_s=k.fa(wa_s,wb_s)
            inv_s=k.fn('amdgcn.rcp',_sf_max(k,tot_s,f(.0001)))
            na_s=k.fm(wa_s,inv_s)
            nb_s=k.fm(wb_s,inv_s)
            fb_s=_sf_max(k,fallback,k.clampf(k.fm(k.fs(f(.18),tot_s),f(1/.18)),0,1))
            k.e('  br label %gf_conf_done')
            k.e('sf_conf_alt:')
        if gfix is not None:
            # (iii) 981c248 bit-7 conflict-gated static drop (exact auto path when bit 8 subfix is OFF)
            no_sf=k.op('xor',subfix,'true','i1') if subfix is not None else 'true'
            run_c=k.op('and',no_sf,k.op('and',s['_gfix_guards'],k.op('and',moving,k.compare('ogt',dab,f(.045),'float'),'i1'),'i1'),'i1')
            k.e(f'  br i1 {run_c},label %gf_conf,label %gf_conf_done')
            k.e('gf_conf:')
            b_qa=k.tex('b',au,av,True,7)
            a_qb=k.tex('a',bu,bv,True,7)
            ca=k.channel(k.tex('edge_guide',au,av,True,15),3)
            cb=k.channel(k.tex('edge_guide',bu,bv,True,15),3)
            sa_px=k.fm(k.fa(k.fa(k.fn('fabs',k.fs(ac[0],k.channel(b_qa,0))),k.fn('fabs',k.fs(ac[1],k.channel(b_qa,1)))),
                            k.fn('fabs',k.fs(ac[2],k.channel(b_qa,2)))),f(1/3))
            sb_px=k.fm(k.fa(k.fa(k.fn('fabs',k.fs(bc[0],k.channel(a_qb,0))),k.fn('fabs',k.fs(bc[1],k.channel(a_qb,1)))),
                            k.fn('fabs',k.fs(bc[2],k.channel(a_qb,2)))),f(1/3))
            conf=k.clampf(k.fm(k.fs(dab,f(.045)),f(1/.045)),0,1)
            drop_a=k.fm(k.fm(conf,k.clampf(k.fm(k.fs(f(.035),sa_px),f(1/.020)),0,1)),k.fm(ca,sa))
            drop_b=k.fm(k.fm(conf,k.clampf(k.fm(k.fs(f(.035),sb_px),f(1/.020)),0,1)),k.fm(cb,sb))
            # Mutual-exclusion static drop: suppress when both taps look static (periodic planks/fence shifted by ~1 period).
            # On one-sided edge/disocclusion warps (min(w_a,w_b) <= 0.05), dropping the sole tap falls back to unwarped still,
            # so require multi-frame static history (protect4.y/z) at the dropped tap to keep edge HUD icons clean
            # without cracking moving periodic world surfaces.
            two_w=k.compare('ogt',k.v(f'call float @llvm.minnum.f32(float {w_a},float {w_b})'),f(.05),'float')
            def hud_hist(su,sv):
                h=k.tex('hud',su,sv,True,7)
                hv=k.v(f'call float @llvm.maxnum.f32(float {k.channel(h,1)},float {k.channel(h,2)})')
                return k.clampf(k.fm(k.fs(hv,f(.05)),f(1/.15)),0,1)
            pa_s=k.sel(two_w,f(1),hud_hist(au,av))
            pb_s=k.sel(two_w,f(1),hud_hist(bu,bv))
            da_e=k.fm(k.fm(drop_a,k.fs(f(1),drop_b)),pa_s)
            db_e=k.fm(k.fm(drop_b,k.fs(f(1),drop_a)),pb_s)
            wa2=k.fm(w_a,k.fs(f(1),da_e))
            wb2=k.fm(w_b,k.fs(f(1),db_e))
            tot2=k.fa(wa2,wb2)
            safe2=k.v(f'call float @llvm.maxnum.f32(float {tot2},float {f(.0001)})')
            inv2=k.fn('amdgcn.rcp',safe2)
            na2=k.fm(wa2,inv2)
            nb2=k.fm(wb2,inv2)
            fb2=k.v(f'call float @llvm.maxnum.f32(float {fallback},float {k.clampf(k.fm(k.fs(f(.18),tot2),f(1/.18)),0,1)})')
            k.e('  br label %gf_conf_done')
        else:
            k.e('  br label %gf_conf_done')
        k.e('gf_conf_done:')
        alt_lbl='sf_conf_alt' if subfix is not None else sample_label
        if subfix is not None and gfix is not None:
            w_a=k.v(f'phi float [{w_a},%{alt_lbl}],[{na_s},%sf_conf],[{na2},%gf_conf]')
            w_b=k.v(f'phi float [{w_b},%{alt_lbl}],[{nb_s},%sf_conf],[{nb2},%gf_conf]')
            fallback=k.v(f'phi float [{fallback},%{alt_lbl}],[{fb_s},%sf_conf],[{fb2},%gf_conf]')
        elif subfix is not None:
            w_a=k.v(f'phi float [{w_a},%{alt_lbl}],[{na_s},%sf_conf]')
            w_b=k.v(f'phi float [{w_b},%{alt_lbl}],[{nb_s},%sf_conf]')
            fallback=k.v(f'phi float [{fallback},%{alt_lbl}],[{fb_s},%sf_conf]')
        else:
            w_a=k.v(f'phi float [{w_a},%{alt_lbl}],[{na2},%gf_conf]')
            w_b=k.v(f'phi float [{w_b},%{alt_lbl}],[{nb2},%gf_conf]')
            fallback=k.v(f'phi float [{fallback},%{alt_lbl}],[{fb2},%gf_conf]')
        sample_label='gf_conf_done'
    if steady:
        rgb=[k.fa(k.fm(k.channel(a,c),w_a),k.fm(k.channel(b,c),w_b)) for c in range(3)]
        protect=k.v(f'call float @llvm.maxnum.f32(float {protect},float {fallback})')
    else:
        rgb=[k.lerp(k.channel(b,c),k.channel(a,c),mask) for c in range(3)]
    ui=k.op('or',k.compare('ogt',protect,f(0),'float'),k.compare('ogt',zero,f(0),'float'),'i1')
    if steady:
        ui=k.op('or',ui,k.compare('ogt',k.fa(anchor,structure),f(0),'float'),'i1')
    k.e(f'  br i1 {ui},label %hud,label %render')
    k.e('hud:')
    a=k.tex('a',x,y)
    b=k.tex('b',x,y)
    still=[k.fm(k.fa(k.channel(a,c),k.channel(b,c)),f(.5)) for c in range(3)]
    if steady:
        delta=[k.fn('fabs',k.fs(k.channel(a,c),k.channel(b,c))) for c in range(3)]
        dd=k.fm(k.fa(k.fa(delta[0],delta[1]),delta[2]),f(1/3))
        local=k.clampf(k.fm(k.fs(f(.065),dd),f(1/.040)),0,1)
        weight=k.fm(anchor,local)
        protect=k.v(f'call float @llvm.maxnum.f32(float {protect},float {weight})')
    ub_eff=use_b if gfix is not None else subfix
    fb=[k.sel(ub_eff,k.channel(b,c),still[c]) for c in range(3)] if ub_eff is not None else still
    new=[k.lerp(rgb[c],fb[c],protect) for c in range(3)]
    if steady:
        relaxed=k.clampf(k.fm(k.fs(f(.15),dd),f(1/.10)),0,1)
        blend=k.fm(structure,relaxed)
        if use_b is not None:
            blend=k.sel(use_b,f(0),blend)
        sharper=k.channel(support,3)
        new=[k.lerp(new[c],k.lerp(k.channel(b,c),k.channel(a,c),sharper),blend) for c in range(3)]
    new=[k.lerp(new[c],still[c],zero) for c in range(3)]
    k.e('  br label %render')
    k.e('render:')
    o=[k.v(f'phi float [{a},%{sample_label}],[{b},%hud]') for a,b in zip(rgb,new)]
    if steady and subfix is not None:
        if gfix is not None:
            run_d=k.op('and',subfix,k.compare('ogt',sf_mov,f(0),'float'),'i1')
            k.e(f'  br i1 {run_d},label %sf_dest_pre,label %sf_dest_done')
            k.e('sf_dest_pre:')
            a0_v=k.tex('a',x,y,mask=7)
            b0_v=k.tex('b',x,y,mask=7)
            a0c=[k.channel(a0_v,c) for c in range(3)]
            b0c=[k.channel(b0_v,c) for c in range(3)]
            d0_p=_sf_mad3(k,a0c,b0c)
            o_sf,o_lbl=subfix_dest_core(k,s,u,v,d[0],d[1],au,av,bu,bv,o,d0_p,b0c,sf_mov,'sf_dest_pre',a0=a0c)
            k.e('  br label %sf_dest_done')
            k.e('sf_dest_done:')
            o=[k.v(f'phi float [{o[c]},%render],[{o_sf[c]},%{o_lbl}]') for c in range(3)]
        else:
            # screen_gather (FULL): read quarter-res nt_q from edge_guide4.w + lean dest core (0 live flow VGPRs across %hud)
            k.e(f'  br i1 {subfix},label %sf_dest_chk,label %sf_dest_done')
            k.e('sf_dest_chk:')
            p_eg_d=k.channel(k.tex('edge_guide',k.op('lshr',x,2),k.op('lshr',y,2),mask=15),3)
            nt_d=k.fm(k.fn('floor',k.fm(p_eg_d,f(1/32))),f(1/15))
            k.e(f'  br i1 {k.compare("ogt",nt_d,f(0),"float")},label %sf_dest_pre,label %sf_dest_done')
            k.e('sf_dest_pre:')
            o_sf,o_lbl=subfix_lean_dest_core(k,x,y,o,nt_d,'sf_dest_pre')
            k.e('  br label %sf_dest_done')
            k.e('sf_dest_done:')
            o=[k.v(f'phi float [{o[c]},%render],[{o[c]},%sf_dest_chk],[{o_sf[c]},%{o_lbl}]') for c in range(3)]
    if post:
        o=post(k,s,x,y,d,o)
    k.tstore('mid',x,y,k.vec(o+[f(1)]))

def retain(k,s):
    _,x,y=k.init(FULL_W,FULL_H)
    if getattr(k,'ay',False):
        # pc-lite variant: B -> Y (T# a, every pixel) + CoCg + .5 of the 2x2 block mean (T# history 960x540, the even
        # pixel of each block: bilinear sample at the block centre = the 4-pixel mean). Last pass: A is read before.
        c=k.tex('b',x,y)
        r,g,b=[k.channel(c,j) for j in range(3)]
        yy=k.fa(k.fa(k.fm(r,f(.25)),k.fm(g,f(.5))),k.fm(b,f(.25)))
        k.tstore('a',x,y,k.vec([yy,f(0),f(0),f(1)]))
        even=k.compare('eq',k.op('and',k.op('or',x,y),1),0)
        k.e(f'  br i1 {even},label %chroma,label %exit')
        k.e('chroma:')
        u=k.fm(k.cf(k.op('add',x,1)),f(1/FULL_W))
        v=k.fm(k.cf(k.op('add',y,1)),f(1/FULL_H))
        m=k.tex('b',u,v,True,7)
        r,g,b=[k.channel(m,j) for j in range(3)]
        co=k.fa(k.fm(k.fs(r,b),f(.5)),f(.5))
        cg=k.fa(k.fs(k.fm(g,f(.5)),k.fm(k.fa(r,b),f(.25))),f(.5))
        k.tstore('history',k.op('lshr',x,1),k.op('lshr',y,1),k.vec([co,cg,f(0),f(1)]))
        return
    k.tstore('history',x,y,k.tex('b',x,y))

EMITTERS={'conv':convolution,'box':box,'tiles':tiles,'hist':hist,'control':control,'hud':hud,
          'resize':resize,'lowwarp':lowwarp,'prepare':prepare,'warp_prepare':warp_prepare,'field':field,'texture':texture,'gather':gather,'retain':retain,
          'lk_features':lk_features,'lk_seed':lk_seed,'lk_step':lk_step,'lk_cost':lk_cost,
          'lk_cost_h':lk_cost_h,'lk_confidence':lk_confidence,'lk_mix':lk_mix,
          'zero_q':zero_q}
