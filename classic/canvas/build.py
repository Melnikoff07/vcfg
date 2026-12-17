"""Build the gfx700 canvas headers with the branch's raw-ELF checks."""
import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

sys.dont_write_bytecode=True
os.environ['CUDA_VISIBLE_DEVICES']=''
os.environ.setdefault('OMP_NUM_THREADS','2')
os.environ.setdefault('OPENBLAS_NUM_THREADS','2')
if os.name=='nt':
    import ctypes
    kernel=ctypes.WinDLL('kernel32')
    kernel.GetCurrentProcess.restype=ctypes.c_void_p
    kernel.SetPriorityClass.argtypes=[ctypes.c_void_p,ctypes.c_uint32]
    kernel.SetPriorityClass(kernel.GetCurrentProcess(),0x40)

import re
import numpy as np
from emit import IR,EMITTERS,BUFFER_BASE
from depth import EMITTERS as DEPTH_EMITTERS
EMITTERS.update(DEPTH_EMITTERS)
import gmv as GMV
EMITTERS.update(GMV.EMITTERS)
import pcnet as PC
EMITTERS.update(PC.EMITTERS)
import c2 as C2
EMITTERS.update(C2.EMITTERS)
import tiers as TR
EMITTERS.update(TR.EMITTERS)
from graph import Buffer,make_graph,allocate

# passes that write the middle frame: a 720p variant of each (emit.IR.mid720) for the canvas_720 flag
V720=('screen_gather','gmv_gather','pc_out','c2_out','tr_gather_fast')
# pc-lite (canvas_live.h g_cv_lite 3): the passes of the net order that touch frame A, in a variant that keeps A as Y
# 1920x1080 8 bit (T# a) + CoCg 960x540 8 bit x 2 (T# history) instead of RGBA8 1920x1080 (emit.IR.ay); pc_out also
# in its 720p form. Compiled after the 720p variants (CV_CODE_ALL_BYTES), every other pass keeps its code.
VHY=('box8','pc_feat','pc_out','retain_b')

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from gen_shaders import text_words,stat,resources

def load_weights(checkpoint):
    if Path(checkpoint).suffix=='.npz':
        z=np.load(checkpoint)
        return {k.replace('__','.').removeprefix('module.'):z[k] for k in z.files}
    import torch
    loaded=torch.load(checkpoint,map_location='cpu',weights_only=True)
    return {key.removeprefix('module.'):value for key,value in loaded.get('sd',loaded).items()}

def _as_np(v):
    return v.numpy() if hasattr(v,'numpy') else np.asarray(v)

def architecture(weights):
    widths=[]
    residuals=[]
    for level in range(5):
        prefix=f'block{level}.'
        width=int(weights[prefix+'conv0.1.0.weight'].shape[0])
        assert 0<width<=192 and width%2==0,(level,width)
        layers=sum(key.startswith(prefix+'convblock.') and key.endswith('.conv.weight') for key in weights)
        assert layers<=8,(level,layers)
        widths.append(width)
        residuals.append(layers)
    return widths,residuals

def pack_torch(buffers,steps,loaded,full_last_head):
    offsets={}
    chunks=[]
    total=0
    def put(key,value):
        nonlocal total
        if key not in offsets:
            offsets[key]=total
            chunk=np.ascontiguousarray(value,dtype='<f2').ravel().view('<u2')
            if len(chunk)%2:
                chunk=np.pad(chunk,(0,1))
            chunks.append(chunk)
            total+=len(chunk)
        return offsets[key]
    for step in steps:
        if step['kind']!='conv':
            continue
        key=step['key']
        weight=_as_np(loaded[key+'.weight'])
        ci=step.get('input_channels',buffers[step['inputs'][0]].shape[0])
        co=buffers[step['outputs'][0]].shape[0]
        if full_last_head and key=='block4.lastconv.0':
            co=52
        if step['deconv']:
            weight=weight.transpose(1,0,2,3)
            assert weight.shape[0]==co or (key=='block4.lastconv.0' and weight.shape[0]==52),(key,weight.shape)
            weight=weight[:co]
        tap=4 if step['deconv'] else 3
        assert weight.shape==(co,ci,tap,tap),(key,weight.shape,ci,co)
        bias=_as_np(loaded[key+'.bias'])[:co]
        assert bias.shape==(co,),(key,bias.shape,co)
        step['weight']=put(key+'.weight',weight)
        step['bias']=put(key+'.bias',bias)
        if step['skip']:
            beta=key.removesuffix('.conv')+'.beta'
            value=_as_np(loaded[beta])
            assert value.shape==(1,co,1,1),(beta,value.shape,co)
            step['beta']=put(beta,value)
    unexpected=set(loaded)-set(offsets)
    assert all(key.startswith(('teacher.','caltime.')) for key in unexpected),unexpected
    return np.concatenate(chunks)

def repack32_already(buffers,steps,raw):
    from emit import conv_plan,conv_dims
    total=0
    def adv(n_u16):
        nonlocal total
        at=total
        total+=n_u16
        total+=(-total)%32
        return at
    small={}
    for step in steps:
        if step['kind']!='conv':
            continue
        co=conv_dims(buffers,step)[3]
        for key in ('bias','beta'):
            if key in step:
                old=step[key]
                if old not in small:
                    small[old]=adv(co)
                step[key]=small[old]
    large={}
    for step in steps:
        if step['kind']!='conv':
            continue
        ci,_,_,co,_,_=conv_dims(buffers,step)
        kk=16 if step['deconv'] else 9
        plan=conv_plan(buffers,step)
        old=step.pop('weight')
        key=(old,plan['M'],plan['phases'])
        if key not in large:
            large[key]=adv(co*ci*kk*2)*2
        step['w32']=large[key]
    assert total==len(raw),(total,len(raw))
    return raw

def pack_raw(steps,checkpoint,buffers,full_last_head):
    raw=np.fromfile(checkpoint,dtype='<u2') if Path(checkpoint).suffix=='.fp16' else np.array([int(x,16) for x in re.findall(r'0x[0-9a-fA-F]+',Path(checkpoint).read_text())],dtype='<u2')
    offsets={}
    total=0
    def put_n(key,count):
        nonlocal total
        if key not in offsets:
            offsets[key]=total
            total+=count+(count&1)
        return offsets[key]
    for step in steps:
        if step['kind']!='conv':
            continue
        key=step['key']
        ci=step.get('input_channels',buffers[step['inputs'][0]].shape[0])
        co=52 if full_last_head and key=='block4.lastconv.0' else buffers[step['outputs'][0]].shape[0]
        k=4 if step['deconv'] else 3
        step['weight']=put_n(key+'.weight',co*ci*k*k)
        step['bias']=put_n(key+'.bias',co)
        if step['skip']:
            beta=key.removesuffix('.conv')+'.beta'
            step['beta']=put_n(beta,co)
    if total!=len(raw):
        return repack32_already(buffers,steps,raw),True
    return raw,False

def repack32(buffers,steps,blob,int8w=False):
    """Convolution weights become FP32 in the scalar-load order of emit.conv_plan.

    FP16 -> FP32 is exact, so the kernels multiply by the same values. Bias and
    beta stay FP16 in front. Steps that share a tensor (encode_0/encode_1) share
    one copy.

    int8w (--int8w): small-path convs (LDS-staged weights) store int8 per output
    channel instead, symmetric, scale = FP16(amax / 127) kept as FP32, one scale per
    (phase, co) group; emit.py decodes them during the LDS fill. Big-path convs
    (s_buffer_load) stay FP32."""
    from emit import conv_plan,conv_weights32,conv_dims
    chunks=[]
    total=0
    def put(values):
        nonlocal total
        at=total
        values=np.ascontiguousarray(values).view('<u2')
        chunks.append(values)
        total+=len(values)
        pad=(-total)%32           # 64-byte alignment for the next section
        chunks.append(np.zeros(pad,dtype='<u2'))
        total+=pad
        return at
    small={}
    for step in steps:
        if step['kind']!='conv':
            continue
        co=conv_dims(buffers,step)[3]
        for key in ('bias','beta'):
            if key in step:
                old=step[key]
                if old not in small:
                    small[old]=put(blob[old:old+co])
                step[key]=small[old]
    large={}
    for step in steps:
        if step['kind']!='conv':
            continue
        ci,_,_,co,_,_=conv_dims(buffers,step)
        kk=16 if step['deconv'] else 9
        plan=conv_plan(buffers,step)
        old=step.pop('weight')
        key=(old,plan['M'],plan['phases'])+((plan['small'],) if int8w else ())
        if key not in large:
            weight=blob[old:old+co*ci*kk].view('<f2').reshape(co,ci,kk)
            w32=conv_weights32(weight,plan,step).astype('<f4')
            if int8w and plan['small']:
                assert plan['M']==1
                w=w32.reshape(plan['phases'],co,-1)
                scale=(np.abs(w).max(axis=(0,2))/127).astype('<f2').astype('<f4')
                scale[scale==0]=1
                q=np.clip(np.rint(w/scale[None,:,None]),-128,127).astype('i1').ravel()
                large[key]=('w8',put(np.pad(q,(0,len(q)&1)).view('<u2'))*2,
                            put(np.tile(scale,plan['phases']).astype('<f4'))*2)
            else:
                large[key]=('w32',put(w32)*2)
        if large[key][0]=='w8':
            step['w8'],step['w8s']=large[key][1:]
        else:
            step['w32']=large[key][1]
    return np.concatenate(chunks)

def check_disjoint(buffers,steps):
    """Every pair of different buffers one step touches lies in disjoint pool bytes.

    The allocator shares bytes between buffers whose lifetimes do not meet, so
    names alone do not prove that a merged pass (warp_prepare) reads nothing it
    writes; the offsets do."""
    for s in steps:
        used=sorted({*s['inputs'],*s['outputs']},key=lambda n:buffers[n].offset)
        for a,b in zip(used,used[1:]):
            assert buffers[a].offset+buffers[a].size<=buffers[b].offset,(s['name'],a,b)
        if s['kind']=='warp_prepare':
            out,=s['outputs']
            c,_,_=buffers[out].shape
            assert c==28 and out not in s['inputs'],(s['name'],c)   # warp writes 0-13, prepare 14-27

def round64(size):return (size+0xffff)&~0xffff

GMV_SIZES=(('gmv_key',270*480*4),('gmv_vec',270*480*8),('gmv_mask',270*480*4),('gmv_stats',64*48))

def mv_order(steps):
    """pass indices the runtime dispatches in mv mode: the kept passes in schedule order, the gmv passes after
    depth_near (gmv_gather last: screen_gather + the v2.36 HUD guard), with pcnet pc_vcopy (A's vectors for the next
    frame), then retain"""
    names=[s['name'] for s in steps]
    order=[i for i,n in enumerate(names) if n in GMV.KEEP]
    assert names[order[-1]]=='depth_near',names[order[-1]]
    order+=[names.index(n) for n in GMV.PASSES]
    if 'pc_vcopy' in names:
        order.append(names.index('pc_vcopy'))
    order+=[names.index(n) for n in GMV.TAIL]
    return order

def pc_order(steps):
    """the net order (pcnet on): kept passes, gmv_clear / splat / resolve (B's splat, the photometric check), the
    pcnet passes (pc_out writes the middle frame, after the flip wait), pc_vcopy, retain"""
    names=[s['name'] for s in steps]
    order=[i for i,n in enumerate(names) if n in GMV.KEEP]
    order+=[names.index(n) for n in ('gmv_clear','gmv_splat','gmv_resolve')]
    order+=[names.index(n) for n in PC.PASSES]
    order+=[names.index(n) for n in GMV.TAIL]
    return order

def base_count(steps):
    """passes dispatched outside mv mode (everything before the appended gmv / pcnet passes)"""
    names=[s['name'] for s in steps]
    return names.index('gmv_clear') if 'gmv_clear' in names else len(steps)

def _uses(steps,order,extra):
    """pool buffer -> (first, last) position in a dispatch order (graph buffers, gmv / pcnet buffers by name)"""
    span={}
    def use(n,k):
        a,b=span.get(n,(k,k))
        span[n]=(min(a,k),max(b,k))
    for k,i in enumerate(order):
        s=steps[i]
        for n in (*s['inputs'],*s['outputs']):
            use(n,k)
        for n in extra.get(s['name'],()):
            use(n,k)
    return span

GMV_USES={'depth_near':('zidx',),'gmv_clear':('gmv_key',),'gmv_splat':('gmv_key','gmv_vec','zidx'),
          'gmv_resolve':('gmv_key','gmv_vec','gmv_mask','gmv_stats','corrected_flow','edge_guide4','a4','b4','reset_flag'),
          'gmv_post':('zero_weight',),'gmv_gather':GMV.GATHER_INPUTS+('gmv_mask','a4','b4')}

def place_pc(buffers,steps,work,gmv,floor=0):
    """pcnet buffers in work-region bytes (first fit, persistent first, then largest first). A within-frame buffer may
    share bytes with a buffer whose live span in the net order does not meet its own; persistent ones (graph buffers
    live across frames, gmv_stats read by the CPU after the frame, vprev) are never shared, and vprev also avoids every
    buffer either mv order touches."""
    base=base_count(steps)
    sizes={k:b.size for k,b in buffers.items() if b.offset<work}
    offs={k:b.offset for k,b in buffers.items() if b.offset<work}
    for g,(o,b) in gmv.items():
        sizes[g],offs[g]=b,o
    persistent={k for k,b in buffers.items() if b.first==0 and b.last>=base and b.offset<work}|{'gmv_stats'}
    porder=pc_order(steps)
    uses=dict(GMV_USES); uses.update(PC.USES)
    span=_uses(steps,porder,uses)
    gspan=_uses(steps,mv_order(steps),uses)
    # zidx (the F1q index, speed3) last: every buffer placed before it keeps its bytes
    order=sorted(PC.PC_BUFFERS,key=lambda v:(v[0]=='zidx',not v[2],-v[1]))
    def fixed_busy(name,keep,lo_,hi_):
        busy=[]
        for k in offs:
            if k in persistent:
                hit=True
            elif keep:
                hit=k in span or k in gspan
            else:
                a,z=span.get(k,(None,None))
                hit=a is not None and a<=hi_ and lo_<=z
            if hit:
                busy.append((offs[k],offs[k]+sizes[k]))
        return busy
    out={}
    def solve(j):
        """depth-first over the gaps (first fit order): the first assignment that places every buffer"""
        if j==len(order):
            return True
        name,b,keep=order[j]
        lo_,hi_=(0,len(porder)) if keep else span[name]
        busy=fixed_busy(name,keep,lo_,hi_)
        for k,(o,bb,(a,z)) in out.items():
            if keep or k=='vprev' or (a<=hi_ and lo_<=z):
                busy.append((o,o+bb))
        busy.sort()
        starts=[0]+[(hi+255)&~255 for _,hi in busy]
        for at in sorted(set(starts)):
            if keep and at<floor:      # lowbit: persistent ones above the egomo scratch (EGOMO_FLOOR)
                continue
            if at+b>work or any(lo<at+b and at<hi for lo,hi in busy):
                continue
            out[name]=(at,b,(lo_,hi_))
            if solve(j+1):
                return True
            del out[name]
        return False
    assert solve(0),'no room for the pcnet buffers'
    names=[x[0] for x in PC.PC_BUFFERS]
    return {k:(out[k][0],out[k][1]) for k in names}

def place_pcl(buffers,steps,gmv,pcb):
    """pc-lite layout: every pool buffer the net order (pc_order) touches, packed from 0 for a pool that holds only the
    net order (canvas_live.h g_cv_lite 3 / 4). Persistent first and never shared: reset_flag at 0 (cut_pause reads the
    previous flag, the CPU reads it after the frame), gmv_stats (CPU), vprev (next frame), the graph buffers that live
    across frames; then the within-frame buffers largest first, first fit, sharing bytes only with buffers whose live
    span in the net order does not meet their own. Same byte sizes as the full layout. Returns name -> (offset, bytes)
    and the scratch size (64 KB rounded)."""
    porder=pc_order(steps)
    uses=dict(GMV_USES); uses.update(PC.USES)
    span=_uses(steps,porder,uses)
    base=base_count(steps)
    sizes={k:b.size for k,b in buffers.items() if k not in ('weights','depth_a','depth_b')}
    for g,(o,b) in gmv.items():
        sizes[g]=b
    for g,(o,b) in pcb.items():
        sizes[g]=b
    names=[n for n in span if n in sizes]
    persistent={n for n in names if n in buffers and buffers[n].first==0 and buffers[n].last>=base}
    persistent|={'reset_flag','gmv_stats','vprev'}
    first=['reset_flag','gmv_stats','vprev']
    order=first+sorted((n for n in names if n in persistent and n not in first),key=lambda n:(-sizes[n],n))
    order+=sorted((n for n in names if n not in persistent),key=lambda n:(n=='zidx',-sizes[n],n))
    out={}
    for n in order:
        b=sizes[n]
        lo_,hi_=span[n]
        busy=sorted((o,o+bb) for k,(o,bb) in out.items()
                    if n in persistent or k in persistent or (span[k][0]<=hi_ and lo_<=span[k][1]))
        at=0
        for lo,hi in busy:
            if at+b<=lo:
                break
            at=max(at,(hi+255)&~255)
        out[n]=(at,b)
    scratch=(max(o+b for o,b in out.values())+65535)&~65535
    for a,(oa,ba) in out.items():      # the same rule once more over every pair
        for c,(oc,bc) in out.items():
            if a<c and (a in persistent or c in persistent or (span[a][0]<=span[c][1] and span[c][0]<=span[a][1])):
                assert oa+ba<=oc or oc+bc<=oa,('pcl overlap',a,c)
    return out,scratch

def place_gmv(buffers,steps,work,floor=0):
    """gmv buffers in work-region bytes no buffer of an mv-mode pass (or a persistent one) uses"""
    order=mv_order(steps)
    live=set()
    for i in order:
        live.update(steps[i]['inputs']); live.update(steps[i]['outputs'])
    live.update(n for n,b in buffers.items() if b.first==0 and b.last>=base_count(steps))
    live.update(('corrected_flow','zero_weight','edge_guide4','a4','b4','reset_flag','protect4'))
    live.update(GMV.GATHER_INPUTS)
    live&=set(buffers)
    # f4x: gmv_key may share bytes with zero_weight: gmv_key lives gmv_clear..gmv_resolve (mv order; pc_cell..pc_resolve
    # in the pc order, which never touches zero_weight), zero_weight gmv_post..gmv_gather (mv order) and zero_q..
    # screen_gather (net order and the shadow, before gmv_clear)
    share={('gmv_key','zero_weight')}
    used=[(n,buffers[n].offset,buffers[n].offset+buffers[n].size) for n in live if buffers[n].offset<work]
    out={}
    for n,b in sorted(GMV_SIZES,key=lambda v:-v[1]):      # first fit, largest first
        at=floor
        for lo,hi in sorted((lo,hi) for m,lo,hi in used if (n,m) not in share):
            if at+b<=lo:
                break
            at=max(at,(hi+255)&~255)
        assert at+b<=work,('no room for the gmv buffers',n,at,b,work)
        out[n]=(at,b)
        used.append((n,at,at+b))
    out={n:out[n] for n,_ in GMV_SIZES}
    for n in live:
        o,e=buffers[n].offset,buffers[n].offset+buffers[n].size
        for g,(go,gb) in out.items():
            assert e<=go or go+gb<=o or (g,n) in share,(n,g)
    return out

# canvas_live.h egomo: its pyramids and raw vectors use pool bytes [0, 0xC8000) before box8 in the same frame (garlic
# scratch); nothing that lives across frames may sit there, nor HUD / A4 / gmv_vec (its _Static_assert)
EGOMO_FLOOR=0xC8000
LOWBIT_PRIVATE=(C2.C2_VBUF_SPEC,C2.C2_PC_BUF,(*TR.TR_VBUF_SPEC,TR.TR_LOWBIT_BASE_Q))     # place_private's input

def allocate_lowbit(buffers,steps):
    """lowbit layout: graph.allocate's first fit with the persistent buffers first (they pin the low end, the
    within-frame ones pack around them), those and protect4 / a4 at or above EGOMO_FLOOR"""
    base=base_count(steps)
    persist=lambda v:v.first==0 and v.last>=base
    placed=[]
    for b in sorted(buffers.values(),key=lambda v:(not persist(v),-v.size,v.first)):
        offset=EGOMO_FLOOR if persist(b) or b.name in ('protect4','a4') else 0
        for v in sorted((v for v in placed if b.first<=v.last and v.first<=b.last),key=lambda v:v.offset):
            if v.offset+v.size<=offset:
                continue
            if offset+b.size<=v.offset:
                break
            offset=max(offset,(v.offset+v.size+255)&~255)
        b.offset=offset
        placed.append(b)
    return (max(v.offset+v.size for v in placed)+65535)&~65535

def place_private(buffers,steps,work,gmv,pcb):
    """lowbit: offsets of the C2 / tiers private V#s (C2_VBUF_SPEC, C2_PC_BUF, TR_VBUF_SPEC + base_q), hand-placed in
    the default layout. Greedy first fit (persistent first, then largest first) over the offsets where a placed region
    starts or ends, each accepted by C2.check_c2_layout / TR.check_tiers_layout; an unplaced entry waits at `work`
    with 0 bytes. Sets the module specs (same names and order, so every descriptor index is unchanged); False if one
    does not fit."""
    fake=dict(buffers)
    fake['depth_a']=Buffer('depth_a',(1,270,480),2,0,len(steps),1<<30)       # qfp_by keeps the depth tail
    sizes={}
    specs={key:[(n,o,sz,k) if o=='depth_a' else (n,work,0,k) for n,o,sz,k in src] for key,src in zip(('c2v','c2p','tr'),LOWBIT_PRIVATE)}
    for key,src in zip(('c2v','c2p','tr'),LOWBIT_PRIVATE):
        for j,(n,o,sz,k) in enumerate(src):
            if o!='depth_a':
                sizes[(key,j)]=(sz,k)
    def install():
        C2.C2_VBUF_SPEC,C2.C2_PC_BUF,TR.TR_VBUF_SPEC=tuple(specs['c2v']),tuple(specs['c2p']),tuple(specs['tr'])
    def ok(key):
        install()
        try:
            if key=='tr':
                TR.check_tiers_layout(buffers,steps,work,gmv,pcb)
            else:
                C2.check_c2_layout(fake,steps,work,1<<31)
            return True
        except AssertionError:
            return False
    regions=[(b.offset,b.size) for b in buffers.values() if b.offset<work]+list(gmv.values())+list(pcb.values())
    order=sorted(sizes,key=lambda kj:(not sizes[kj][1],-sizes[kj][0]))
    budget=[400000]
    deepest=[-1,None]
    def solve(d):
        """depth-first over the candidate offsets (first fit order), as place_pc"""
        if d==len(order):
            return True
        key,j=order[d]
        sz,keep=sizes[(key,j)]
        n=specs[key][j][0]
        if key=='c2p' and n=='zidx':
            specs[key][j]=(n,pcb['zidx'][0],sz,keep)       # the same V# slot as PC_BUFFERS zidx
            return solve(d+1)
        placed=[(o,s) for spec in specs.values() for _,o,s,_ in spec if o!='depth_a' and s]
        for at in sorted({0,EGOMO_FLOOR}|{o for o,_ in regions+placed}|{(o+s+255)&~255 for o,s in regions+placed}):
            if at+sz>work or (keep and at<EGOMO_FLOOR) or budget[0]<=0:
                continue
            budget[0]-=1
            specs[key][j]=(n,at,sz,keep)
            if ok(key) and solve(d+1):
                return True
        specs[key][j]=(n,work,0,keep)
        if d>deepest[0]:
            deepest[:]=[d,(n,sz,work)]
        return False
    ok_all=solve(0)
    place_private.failed=None if ok_all else deepest[1]     # the deepest entry the search could not place
    if not ok_all:
        install()
        return False
    install()
    return ok('c2v') and ok('tr')

def lowbit_layout(buffers,steps,work):
    """lowbit: the graph layout grown by 64 KB until gmv, pcnet, zidx, pc-lite and the private V#s fit"""
    while True:
        try:
            gmv=place_gmv(buffers,steps,work,EGOMO_FLOOR)
            pcb=place_pc(buffers,steps,work,gmv,EGOMO_FLOOR)
            gend=max(v.offset+v.size for v in buffers.values() if v.offset<work)
            if pcb['zidx'][0]>=gend and pcb['zidx'][0]+pcb['zidx'][1]<=work and place_pcl(buffers,steps,gmv,pcb)[1]<=work:
                if place_private(buffers,steps,work,gmv,pcb):
                    return work
        except AssertionError:
            pass
        work+=65536

def build(args):
    PC.PCFEAT_OPTS.update(
        geom1=bool(getattr(args,'pcfeat_geom1',False)),
        batch=bool(getattr(args,'pcfeat_batch',False)),
        wg4=bool(getattr(args,'pcfeat_wg4',False)),
    )
    widths=(192,128,96,64,24)
    residuals=(8,8,8,8,8)
    if args.thin_mid:
        widths=(64,72,56,40,24)
        residuals=(4,8,8,8,8)
    packed=args.weights.suffix in ('.h','.fp16')
    if not packed:
        loaded=load_weights(args.weights)
        actual=architecture(loaded)
        if args.thin_mid and (tuple(actual[0]),tuple(actual[1]))!=(widths,residuals):
            raise ValueError('--thin-mid does not match the checkpoint')
        widths,residuals=actual
    if args.edge_history and not args.stationary:
        raise ValueError('--edge-history requires --stationary')
    depth=None
    if args.depth_fg:
        # guard picked on tools/depth_eval (zmbs.py): see the work-zfg commit message
        depth=dict(K=args.depth_k,M=args.depth_m,NW=(args.depth_nw0,args.depth_nw1) if args.depth_nw0>0 else None,
                   win=args.depth_win,step=args.depth_step)
    if args.mv_fg and depth is None:
        raise ValueError('--mv-fg requires --depth-fg')
    if args.pcnet and not args.mv_fg:
        raise ValueError('--pcnet requires --mv-fg')
    lowbit=bool(getattr(args,'lowbit',False))
    if lowbit and not args.pcnet:
        raise SystemExit('--lowbit needs --pcnet')
    buffers,steps=make_graph(widths,residuals,args.stationary,args.edge_history,depth,args.mv_fg,args.pcnet,lowbit=lowbit)
    work=lowbit_layout(buffers,steps,allocate_lowbit(buffers,steps)) if lowbit else allocate(buffers)
    floor=EGOMO_FLOOR if lowbit else 0
    check_disjoint(buffers,steps)
    full_last_head=tuple(widths)==(192,128,96,64,24) and tuple(residuals)==(8,8,8,8,8)
    int8w=bool(getattr(args,'int8w',False))
    if packed:
        weights,already=pack_raw(steps,args.weights,buffers,full_last_head)
        if already and int8w:
            raise SystemExit('--int8w needs unpacked weights (FP16 source), not an already repacked blob')
        if not already:
            weights=repack32(buffers,steps,weights,int8w)
    else:
        weights=repack32(buffers,steps,pack_torch(buffers,steps,loaded,full_last_head),int8w)
    if args.pack_only:
        args.out.parent.mkdir(parents=True,exist_ok=True)
        weights.tofile(args.out)
        print(f'packed {weights.nbytes} bytes -> {args.out}',flush=True)
        return
    buffers['weights']=Buffer('weights',(1,1,len(weights)),2,0,len(steps),work)
    if depth is not None:
        # after the weights: every other pass keeps its descriptor index (byte-identical code); placed after the
        # code in the pool (offsets below)
        for name in ('depth_a','depth_b'):
            buffers[name]=Buffer(name,(1,270,480),2,0,len(steps),0)
    idx={name:i for i,name in enumerate(buffers)}
    table=BUFFER_BASE+16*len(buffers)
    if depth is not None:
        zflags=(table+15)&~15
        ztex=(zflags+16+31)&~31
        table=ztex+32
        for s in steps:
            if s['kind'] in ('depth_near','depth_mbs'):
                s.update(zflags=zflags,ztex=ztex)
    gmv=None
    if args.mv_fg:
        # after the depth descriptors (every other pass keeps its table offsets): gflags 16 B, velocity T# 32 B at +32,
        # V#s of gmv_key / gmv_vec / gmv_mask / gmv_stats at +64
        gtable=(table+31)&~31
        table=gtable+160                      # + gflags2 (gmv_gather runtime flags) at +128, gwide (gv_wide decode) at +144
        for s in steps:
            if s['kind'].startswith('gmv_'):
                s['gtable']=gtable
                s['gwide']=gtable+144
            if s['kind']=='gmv_gather':
                s['mvflags']=gtable+128
                s['subflags']=gtable+128
            if s['kind'] in ('hud','zero_q','gather','tr_mix_mask','tr_gather_fast'):
                s['subflags']=gtable+128
            if s['kind']=='gmv_splat':
                # F1q (depth.f1q_sample): the nearest depth sample from the game depth T# (gflags2.y, zflags.x)
                s.update(f1q=True,zflags=zflags,ztex=ztex)
        gmv=place_gmv(buffers,steps,work,floor)
    pcb=None
    if args.pcnet:
        # after gflags2: flags 16 B, the 3 logit T#s at +32, V#s of PC_BUFFERS at +128, V# of pc_wb after them,
        # then C2-private V#s (ctable)
        ptable=(table+31)&~31
        pcwb=ptable+128+16*len(PC.PC_BUFFERS)
        ctable=pcwb+16
        otable=ctable+16*len(C2.C2_VBUF_SPEC)
        table=otable+16*(1+len(TR.TR_VBUF_SPEC))
        for s in steps:
            if s['kind'].startswith('pc_'):
                # F4: the passes that read the game vector decode a gv_wide target themselves (pcnet._vel, ptable flags.z)
                s.update(gtable=gtable,ptable=ptable,ztex=ztex,zflags=zflags,gwide=gtable+144,pcwb=pcwb)
            if s['kind'].startswith('c2_'):
                s.update(gtable=gtable,ptable=ptable,pcwb=pcwb,ctable=ctable)
            if s['kind'].startswith('tr_'):
                s.update(otable=otable)
            if s['kind']=='pc_vcopy':
                s['f1q']=True
            if s['kind'] in ('pc_vcopy','gmv_splat','depth_near'):
                # speed3: the F1q index buffer (depth_near stores in mv frames, gmv_splat(_w) / pc_vcopy load;
                # depth.f1q_sample)
                s['zidx']=ptable+128+16*[n for n,_,_ in PC.PC_BUFFERS].index('zidx')
                s.setdefault('gtable',gtable)
        pcb=place_pc(buffers,steps,work,gmv,floor)
        # depth_near writes zidx in every mv frame, the shadow too (base order, net buffers live): only past every graph buffer
        gend=max(v.offset+v.size for k_,v in buffers.items() if v.offset<work)
        assert pcb['zidx'][0]>=gend and pcb['zidx'][0]+pcb['zidx'][1]<=work,('zidx inside the graph buffers',pcb['zidx'],gend)
        pcl,pcl_scratch=place_pcl(buffers,steps,gmv,pcb)
        assert pcl_scratch<=work,(pcl_scratch,work)
    assert table<=4096
    out=args.out
    out.mkdir(parents=True,exist_ok=True)
    ir_dir=out/'ir'
    ir_dir.mkdir(exist_ok=True)
    shader_lines=['/* generated by classic/canvas/build.py */','#pragma once','#include <stdint.h>']
    sizes=0
    # 720p variants (V720) of the passes that write the middle frame: compiled after every other pass, their code
    # follows the main code (CV_CODE_ALL_BYTES); CV_POOL_BYTES and every other pass keep their values
    variants=[dict(s,name=s['name']+'_720',of=i,m720=True) for i,s in enumerate(steps) if s['name'] in V720]
    # gv_wide: gmv_splat_w (instead of gmv_splat for a gv_wide target) right after the main code, counted in it (the full
    # canvas copies only the main code region; round64 keeps the pool and the depth offsets)
    wvars=[dict(s,name='gmv_splat_w',kind='gmv_splat_w',of=i) for i,s in enumerate(steps) if s['name']=='gmv_splat']
    yvars=[]
    if args.pcnet:
        for i,s in enumerate(steps):
            if s['name'] in VHY:
                yvars.append(dict(s,name=s['name']+'_y',of=i,ay=True))
                if s['name'] in V720:
                    yvars.append(dict(s,name=s['name']+'_720_y',of=i,ay=True,m720=True))
    main_sizes=None
    v720_sizes=None
    extra=[*wvars,*variants,*yvars]
    for i,step in [*enumerate(steps),*((len(steps)+j,v) for j,v in enumerate(extra))]:
        if i==len(steps)+len(wvars):
            main_sizes=sizes
        if i==len(steps)+len(wvars)+len(variants):
            v720_sizes=sizes
        ir=IR(buffers,idx)
        ir.mid720=step.get('m720',False)
        ir.ay=step.get('ay',False)
        EMITTERS[step['kind']](ir,step)
        path=ir_dir/(step['name']+'.ll')
        ir_txt=ir.finish()
        wg=getattr(ir,'wg_size',64)
        if wg!=64:
            ir_txt=ir_txt.replace('"amdgpu-flat-work-group-size"="64,64"',f'"amdgpu-flat-work-group-size"="{wg},{wg}"')
        path.write_text(ir_txt)
        # Convolutions are emitted in the order "load channel c+1, compute
        # channel c"; the machine scheduler would regroup the loads and add a
        # full wait per loop, so they keep the emitted order when it fits.
        order=[['-enable-misched=0'],[]] if step['kind']=='conv' else [[],['-enable-misched=0']]
        # speed3: the pcnet passes take the other schedule when it gives the pass more waves per SIMD (VGPR
        # granule 4, 256 per lane: pc_out 56 -> 48 VGPRs = 4 -> 5 waves); same instructions, only their order
        best=step['name'].startswith(('pc_','c2_','tr_')) or step['name'] in ('gmv_resolve','screen_gather','screen_gather_720')
        # waves per SIMD: VGPRs (granule 4, 256) and SGPRs (512 per SIMD, resources() allocates one spare granule of 8);
        # a tie keeps the first schedule of 'order'
        waves=lambda v,s_:min(10,256//((v+3)&~3),512//(((s_+7)//8+1)*8))
        pick=None
        # HUDFIX: a pcnet pass that fits neither schedule (pc_out_720_y: 64 VGPRs + scratch) tries the min-register
        # scheduler last; passes that fit keep exactly the code of before
        minreg=['-amdgpu-sched-strategy=iterative-minreg']
        order=order+[minreg]
        # SUB3: also allow minreg to compete for higher wave occupancy on tr_gather_fast / screen_gather
        try_minreg=step['name'].startswith(('tr_gather_fast','screen_gather'))
        for flags in order:
            if flags is minreg and not try_minreg and (pick is not None if best else (nv<=64 and scratch==0 and ns<=96)):
                break
            cmd=[str(args.llc),'-mcpu=gfx700','-O2',*flags]
            asm=subprocess.run([*cmd,'-filetype=asm',str(path),'-o','-'],capture_output=True,text=True,check=True).stdout
            nv=stat(asm,'NumVgprs')
            scratch=stat(asm,'ScratchSize')
            ns=stat(asm,'TotalNumSgprs','NumSgprs')
            # resources() keeps one spare SGPR granule: at most 96 SGPRs.
            if nv<=64 and scratch==0 and ns<=96:
                if not best:
                    break
                if pick is None or waves(nv,ns)>waves(pick[1],pick[3]):
                    pick=(flags,nv,scratch,ns,asm)
        if best and pick is not None:
            flags,nv,scratch,ns,asm=pick
            cmd=[str(args.llc),'-mcpu=gfx700','-O2',*flags]
        assert nv<=64 and scratch==0 and ns<=96,(step['name'],nv,scratch,ns)
        assert '0x7fc00000' not in asm,(step['name'],'compiled qNaN literal in gfx700 asm (check dmask / undef)')
        r1,r2=resources(nv,ns,2,stat(asm,'LDSByteSize'),scratch,True)
        obj=subprocess.run([*cmd,'-filetype=obj',str(path),'-o','-'],capture_output=True,check=True).stdout
        words=text_words(obj)
        words += [0xBF810000]*((-(len(words)+16))%64+16)
        (ir_dir/(step['name']+'.s')).write_text(asm)
        shader_lines.append(f'static const uint32_t cv_{step["name"]}[] = {{')
        shader_lines.extend('    '+','.join(f'0x{v:08x}' for v in words[j:j+8])+',' for j in range(0,len(words),8))
        shader_lines.append('};')
        step.update(gx=ir.gx,gy=ir.gy,vgpr=nv,sgpr=ns,scratch=scratch,rsrc1=r1,rsrc2=r2,nwords=len(words),code_offset=sizes,flags=flags)
        if wg!=64:
            step['wg']=wg
        sizes+=len(words)*4
        print(f'{i:02d} {step["name"]}: VGPR={nv} scratch={scratch}',flush=True)
    all_sizes=sizes
    if main_sizes is not None:
        sizes=main_sizes
    history=round64(work+weights.nbytes)
    code=history+round64(1920*1088*4)
    pool=code+round64(sizes)
    if args.pcnet:
        wb_vq=PC.pack_pc_wb()
        wb_c2=C2.pack_c2_wb()
        assert wb_vq.nbytes==PC.PC_WB_BYTES and wb_c2.nbytes==PC.PC_WB_BYTES
        pc_wb_vq_off=(weights.nbytes+255)&~255
        pc_wb_c2_off=pc_wb_vq_off+PC.PC_WB_BYTES
        assert work+pc_wb_c2_off+PC.PC_WB_BYTES<=history,(pc_wb_c2_off,PC.PC_WB_BYTES,history-work)
        pc_wb_pcl_off=(all_sizes+255)&~255
        for arr_name,arr in (('pc_wb_vq',wb_vq),('pc_wb_c2',wb_c2)):
            shader_lines.append(f'static const uint32_t {arr_name}[] = {{')
            shader_lines.extend('    '+','.join(f'0x{int(v):08x}' for v in arr[j:j+8])+',' for j in range(0,len(arr),8))
            shader_lines.append('};')
            arr.tofile(out/f'{arr_name}.bin')
    if depth is not None:
        zbytes=(270*480*2+255)&~255
        buffers['depth_a'].offset=pool
        buffers['depth_b'].offset=pool+zbytes
        pool+=round64(2*zbytes)
    if args.pcnet:
        C2.check_c2_layout(buffers,steps,work,pool)
        c2vb=C2.c2_vbuf(buffers,pool)
        TR.check_tiers_layout(buffers,steps,work,gmv,pcb)
    plan=['/* generated by classic/canvas/build.py */','#pragma once','#include "canvas_shaders.h"',
          f'#define CV_COUNT {len(steps)}u',f'#define CV_TABLE_BYTES {table}u',
          f'#define CV_BUFFER_BASE {BUFFER_BASE}u',
          f'#define CV_STEADY_ANCHOR {int(args.stationary)}u',
          f'#define CV_EDGE_HISTORY {int(args.edge_history)}u',
          f'#define CV_LOWBIT {int(lowbit)}u',
          f'#define CV_INT8W {int(int8w)}u',
          f'#define CV_GUIDE_OFFSET {buffers["edge_guide4"].offset if args.edge_history else 0}u',
          f'#define CV_HISTORY_OFFSET {history}u',f'#define CV_CODE_OFFSET {code}u',f'#define CV_POOL_BYTES {pool}u',
          f'#define CV_WEIGHT_OFFSET {work}u',f'#define CV_WEIGHT_BYTES {weights.nbytes}u',
          f'#define CV_FLOW_OFFSET {buffers["flowtex"].offset}u',f'#define CV_MASK_OFFSET {buffers["masktex"].offset}u',
          f'#define CV_HUD_OFFSET {buffers["protect4"].offset}u',f'#define CV_RESET_OFFSET {buffers["reset_flag"].offset}u',
          *[f'#define CV_{name.upper()}_OFFSET {buffers[name].offset}u' for name in ('a4','b4','ga4','gb4','corrected_flow','zero_weight')],
          f'#define CV_WAIT_PASS {next(i for i,s in enumerate(steps) if s["kind"]=="gather")}u',
          *([f'#define CV_DEPTH_FG 1u',f'#define CV_ZFLAGS {zflags}u',f'#define CV_ZTEX {ztex}u',
             f'#define CV_DEPTH_A_INDEX {idx["depth_a"]}u',f'#define CV_DEPTH_B_INDEX {idx["depth_b"]}u',
             f'#define CV_DEPTH_A_OFFSET {buffers["depth_a"].offset}u',f'#define CV_DEPTH_B_OFFSET {buffers["depth_b"].offset}u',
             f'#define CV_DEPTH_BYTES {buffers["depth_a"].size}u']
            if depth is not None else []),
          *([f'#define CV_MV_FG 1u',f'#define CV_GTABLE {gtable}u',f'#define CV_BASE_COUNT {base_count(steps)}u',
             *[f'#define CV_{n.upper()}_OFFSET {o}u' for n,(o,_) in gmv.items()],
             *[f'#define CV_{n.upper()}_BYTES {b}u' for n,(_,b) in gmv.items()],
             f'#define CV_GFLAGS2 {gtable+128}u',f'#define CV_F1Q 1u',
             f'#define CV_MV_COUNT {len(mv_order(steps))}u',
             f'#define CV_MV_WAIT {mv_order(steps).index(next(i for i,s in enumerate(steps) if s["kind"]=="gmv_gather"))}u',
             'static const uint8_t cv_mv_order[] = { '+', '.join(str(i) for i in mv_order(steps))+' };']
            if gmv is not None else []),
          *([f'#define CV_PC 1u',f'#define CV_PTABLE {ptable}u',f'#define CV_PC_WB {pcwb}u',
             f'#define CV_PC_WB_BYTES {PC.PC_WB_BYTES}u',f'#define CV_PC_WB_VQ_OFFSET {pc_wb_vq_off}u',
             f'#define CV_PC_WB_PCL_OFFSET {pc_wb_pcl_off}u',
             *[f'#define CV_PC_{n.upper()}_OFFSET {o}u' for n,(o,_) in pcb.items()],
             *[f'#define CV_PC_{n.upper()}_BYTES {b}u' for n,(_,b) in pcb.items()],
             f'#define CV_PC_NBUF {len(pcb)}u',
             'static const uint32_t cv_pc_buf[][2] = { '+', '.join(f'{{ {o}u, {b}u }}' for o,b in pcb.values())+' };',
             f'#define CV_PC_COUNT {len(pc_order(steps))}u',
             f'#define CV_PC_WAIT {pc_order(steps).index(next(i for i,s in enumerate(steps) if s["kind"]=="pc_out"))}u',
             'static const uint8_t cv_pc_order[] = { '+', '.join(str(i) for i in pc_order(steps))+' };']
            if pcb is not None else []),
          'static const struct { uint32_t offset, bytes; } cv_buffer[] = {']
    plan += [f'    {{ {v.offset}u, {v.size}u }}, /* {n} */' for n,v in buffers.items()]
    plan += ['};','static const struct { const char *name; const uint32_t *code; uint32_t bytes, r1, r2, gx, gy, offset; } cv_pass[] = {']
    for step in steps:
        name=step['name']
        plan.append(f'    {{ "{name}", cv_{name}, {step["nwords"]*4}u, 0x{step["rsrc1"]:08x}u, 0x{step["rsrc2"]:08x}u, {step["gx"]}u, {step["gy"]}u, {step["code_offset"]}u }},')
    plan+=['};']
    # ring mode (canvas_live.h, g_cv_lite 2) drops the last pass of the dispatch order: it must be retain_b in all three
    retain=next(i for i,s in enumerate(steps) if s['name']=='retain_b')
    assert base_count(steps)-1==retain,('retain_b not last in the base order',base_count(steps),retain)
    if args.mv_fg:
        assert mv_order(steps)[-1]==retain,('retain_b not last in cv_mv_order',mv_order(steps)[-1])
    if args.pcnet:
        assert pc_order(steps)[-1]==retain,('retain_b not last in cv_pc_order',pc_order(steps)[-1])
        assert C2.c2_order(steps)[-1]==retain,('retain_b not last in cv_c2_order',C2.c2_order(steps)[-1])
        assert TR.lite_order(steps)[-1]==retain,('retain_b not last in cv_lite_order',TR.lite_order(steps)[-1])
        assert TR.cheap_order(steps)[-1]==retain,('retain_b not last in cv_cheap_order',TR.cheap_order(steps)[-1])
    plan+=[f'#define CV_RETAIN_PASS {retain}u']
    if variants:
        plan+=[f'#define CV_720_COUNT {len(variants)}u',f'#define CV_CODE_ALL_BYTES {v720_sizes if yvars else all_sizes}u',
               'static const uint8_t cv_720_of[] = { '+', '.join(str(v["of"]) for v in variants)+' };',
               'static const struct { const char *name; const uint32_t *code; uint32_t bytes, r1, r2, gx, gy, offset; } cv_pass720[] = {']
        for step in variants:
            name=step['name']
            plan.append(f'    {{ "{name}", cv_{name}, {step["nwords"]*4}u, 0x{step["rsrc1"]:08x}u, 0x{step["rsrc2"]:08x}u, {step["gx"]}u, {step["gy"]}u, {step["code_offset"]}u }},')
        plan+=['};']
    if wvars:
        plan+=[f'#define CV_GWIDE {gtable+144}u',f'#define CV_W_COUNT {len(wvars)}u',
               'static const struct { const char *name; const uint32_t *code; uint32_t bytes, r1, r2, gx, gy, offset, of; } cv_passw[] = {']
        for step in wvars:
            name=step['name']
            plan.append(f'    {{ "{name}", cv_{name}, {step["nwords"]*4}u, 0x{step["rsrc1"]:08x}u, 0x{step["rsrc2"]:08x}u, {step["gx"]}u, {step["gy"]}u, {step["code_offset"]}u, {step["of"]}u }},')
        plan+=['};']
    if yvars:
        # pc-lite (g_cv_lite 3 / 4): the net order alone, its own compact scratch layout (place_pcl) and the Y + CoCg
        # history variants; appended after every table above, so the full / lite runtime reads the same lines as before
        def po(n):
            return pcl[n][0] if n in pcl else 0
        named={'RESET':'reset_flag','HUD':'protect4','A4':'a4','B4':'b4','GA4':'ga4','GB4':'gb4',
               'CORRECTED_FLOW':'corrected_flow','ZERO_WEIGHT':'zero_weight','GUIDE':'edge_guide4','FLOW':'flowtex',
               'MASK':'masktex','GMV_KEY':'gmv_key','GMV_VEC':'gmv_vec','GMV_MASK':'gmv_mask','GMV_STATS':'gmv_stats'}
        hy_bytes=(pc_wb_pcl_off+PC.PC_WB_BYTES-v720_sizes) if args.pcnet else (all_sizes-v720_sizes)
        plan+=[f'#define CV_PCL_SCRATCH_BYTES {pcl_scratch}u',
               *[f'#define CV_PCL_{k}_OFFSET {po(n)}u' for k,n in named.items()],
               *[f'#define CV_PCL_PC_{n.upper()}_OFFSET {pcl[n][0]}u' for n in pcb],
               '/* pc-lite V#s: bytes 0 = not touched by the net order (no records) */',
               'static const struct { uint32_t offset, bytes; } cv_buffer_pcl[] = {']
        for n,v in buffers.items():
            if n in ('depth_a','depth_b'):
                plan.append(f'    {{ {v.offset}u, {v.size}u }}, /* {n} (cv_addr: after the pc-lite scratch) */')
            elif n in pcl:
                plan.append(f'    {{ {pcl[n][0]}u, {pcl[n][1]}u }}, /* {n} */')
            else:
                plan.append(f'    {{ 0u, 0u }}, /* {n} */')
        plan+=['};','static const uint32_t cv_pc_buf_pcl[][2] = { '+', '.join(f'{{ {pcl[n][0]}u, {pcl[n][1]}u }}' for n in pcb)+' };',
               f'#define CV_HY_COUNT {len(yvars)}u',f'#define CV_CODE_HY_BYTES {hy_bytes}u',
               'static const struct { const char *name; const uint32_t *code; uint32_t bytes, r1, r2, gx, gy, offset, of, m720; } cv_passy[] = {']
        for step in yvars:
            name=step['name']
            plan.append(f'    {{ "{name}", cv_{name}, {step["nwords"]*4}u, 0x{step["rsrc1"]:08x}u, 0x{step["rsrc2"]:08x}u, {step["gx"]}u, {step["gy"]}u, {step["code_offset"]}u, {step["of"]}u, {int(step.get("m720",False))}u }},')
        plan+=['};']
    if args.pcnet:
        c2ord=C2.c2_order(steps)
        plan+=[f'#define CV_C2 1u',f'#define CV_CTABLE {ctable}u',f'#define CV_PC_WB_C2_OFFSET {pc_wb_c2_off}u',
               f'#define CV_C2_NVBUF {len(c2vb)}u',
               'static const uint32_t cv_c2_vbuf[][2] = { '+', '.join(f'{{ {o}u, {b}u }}' for _,o,b,_ in c2vb)+' };',
               'static const uint32_t cv_pc_buf_c2[][2] = { '+', '.join(f'{{ {o}u, {b}u }}' for _,o,b,_ in C2.C2_PC_BUF)+' };',
               f'#define CV_C2_COUNT {len(c2ord)}u',
               f'#define CV_C2_WAIT {c2ord.index(next(i for i,s in enumerate(steps) if s["kind"]=="c2_out"))}u',
               'static const uint8_t cv_c2_order[] = { '+', '.join(str(i) for i in c2ord)+' };']
        lord=TR.lite_order(steps)
        cord=TR.cheap_order(steps)
        gfast=next(i for i,s in enumerate(steps) if s['kind']=='tr_gather_fast')
        plan+=[f'#define CV_OTABLE {otable}u',
               f'#define CV_TR_NVBUF {len(TR.TR_VBUF_SPEC)}u',
               'static const uint32_t cv_tr_vbuf[][2] = { '+', '.join(f'{{ {o}u, {b}u }}' for _,o,b,_ in TR.TR_VBUF_SPEC)+' };',
               f'#define CV_LITE_COUNT {len(lord)}u',
               f'#define CV_LITE_WAIT {lord.index(gfast)}u',
               'static const uint8_t cv_lite_order[] = { '+', '.join(str(i) for i in lord)+' };',
               f'#define CV_CHEAP_COUNT {len(cord)}u',
               f'#define CV_CHEAP_WAIT {cord.index(gfast)}u',
               'static const uint8_t cv_cheap_order[] = { '+', '.join(str(i) for i in cord)+' };']
    if args.pcnet and PC.PCFEAT_OPTS.get('wg4'):
        pfi=next(i for i,s in enumerate(steps) if s['name']=='pc_feat')
        plan+=[f'#define CV_PCFEAT_PASS {pfi}u',f'#define CV_PCFEAT_WG {steps[pfi].get("wg",64)}u']
    for name,data in [('canvas_plan.h',plan),('canvas_shaders.h',shader_lines)]:
        (out/name).write_text('\n'.join(data)+'\n',newline='\n')
    if args.pcnet and getattr(args,'pcfeat_ab',False):
        pfi=next(i for i,s in enumerate(steps) if s['name']=='pc_feat')
        pf_step=steps[pfi]
        ab_specs=(
            ('geom1',dict(geom1=True,batch=False,wg4=False)),
            ('geom1_batch',dict(geom1=True,batch=True,wg4=False)),
            ('wg4',dict(geom1=False,batch=False,wg4=True)),
            ('geom1_batch_wg4',dict(geom1=True,batch=True,wg4=True)),
        )
        ab_off=v720_sizes if v720_sizes is not None else sizes
        ab_start=ab_off
        ab_lines=['/* generated by classic/canvas/build.py --pcfeat-ab */','#pragma once','#include <stdint.h>']
        ab_entries=[]
        saved_opts=dict(PC.PCFEAT_OPTS)
        try:
            for vname,vopts in ab_specs:
                PC.PCFEAT_OPTS.update(vopts)
                ir=IR(buffers,idx)
                PC.pc_feat(ir,pf_step)
                wg=getattr(ir,'wg_size',64)
                ir_txt=ir.finish()
                if wg!=64:
                    ir_txt=ir_txt.replace('"amdgpu-flat-work-group-size"="64,64"',f'"amdgpu-flat-work-group-size"="{wg},{wg}"')
                llp=ir_dir/(f'pc_feat_ab_{vname}.ll')
                llp.write_text(ir_txt)
                waves_fn=lambda v,s_:min(10,256//((v+3)&~3),512//(((s_+7)//8+1)*8))
                pick=None
                for flags in ([],['-enable-misched=0'],['-amdgpu-sched-strategy=iterative-minreg']):
                    if flags==['-amdgpu-sched-strategy=iterative-minreg'] and pick is not None:
                        break
                    cmd=[str(args.llc),'-mcpu=gfx700','-O2',*flags]
                    asm=subprocess.run([*cmd,'-filetype=asm',str(llp),'-o','-'],capture_output=True,text=True,check=True).stdout
                    nv=stat(asm,'NumVgprs'); sc=stat(asm,'ScratchSize'); ns=stat(asm,'TotalNumSgprs','NumSgprs')
                    if nv<=64 and sc==0 and ns<=96:
                        if pick is None or waves_fn(nv,ns)>waves_fn(pick[1],pick[3]):
                            pick=(flags,nv,sc,ns,asm)
                assert pick is not None,(vname,nv,sc,ns)
                flags,nv,sc,ns,asm=pick
                lds=stat(asm,'LDSByteSize')
                r1,r2=resources(nv,ns,2,lds,sc,True)
                cmd=[str(args.llc),'-mcpu=gfx700','-O2',*flags]
                obj=subprocess.run([*cmd,'-filetype=obj',str(llp),'-o','-'],capture_output=True,check=True).stdout
                words=text_words(obj)
                words+=[0xBF810000]*((-(len(words)+16))%64+16)
                (ir_dir/(f'pc_feat_ab_{vname}.s')).write_text(asm)
                ab_lines.append(f'static const uint32_t cv_pcfeat_ab_{vname}[] = {{')
                ab_lines.extend('    '+','.join(f'0x{v:08x}' for v in words[j:j+8])+',' for j in range(0,len(words),8))
                ab_lines.append('};')
                nb=len(words)*4
                ab_entries.append((vname,nb,r1,r2,ir.gx,ir.gy,wg,ab_off,nv,ns,lds))
                print(f'AB pc_feat_{vname}: wg={wg} gx={ir.gx} VGPR={nv} SGPR={ns} LDS={lds} bytes={nb} off={ab_off}',flush=True)
                ab_off+=nb
        finally:
            PC.PCFEAT_OPTS.update(saved_opts)
        assert ab_off<=round64(sizes),(ab_off,round64(sizes))
        assert ab_off<=round64(v720_sizes),(ab_off,round64(v720_sizes))
        ab_lines+=[
            f'#define CV_PCFEAT_AB_OF {pfi}u',
            f'#define CV_PCFEAT_AB_COUNT {len(ab_entries)}u',
            f'#define CV_PCFEAT_AB_START {ab_start}u',
            f'#define CV_PCFEAT_AB_END {ab_off}u',
            f'#define CV_PCFEAT_AB_BYTES {ab_off-ab_start}u',
            'static const struct { const char *name; const uint32_t *code; uint32_t bytes, r1, r2, gx, gy, wg, offset; } cv_pcfeat_ab[] = {',
        ]
        for vname,nb,r1,r2,gx,gy,wg,off,_,_,_ in ab_entries:
            ab_lines.append(f'    {{ "{vname}", cv_pcfeat_ab_{vname}, {nb}u, 0x{r1:08x}u, 0x{r2:08x}u, {gx}u, {gy}u, {wg}u, {off}u }},')
        ab_lines.append('};')
        (out/'canvas_pcfeat_ab.h').write_text('\n'.join(ab_lines)+'\n',newline='\n')
    with (out/'canvas_weights.h').open('w',newline='\n') as file:
        file.write('/* RIFE 4.25 lite MIT weights, packed little-endian FP16. See canvas/LICENSE.rife. */\n#pragma once\n#include <stdint.h>\nstatic const uint16_t cv_weights[] = {\n')
        for i in range(0,len(weights),32):
            file.write('    '+','.join(f'0x{x:04x}' for x in weights[i:i+32])+',\n')
        file.write('};\n')
    weights.tofile(out/'weights.fp16')
    (out/'manifest.json').write_text(json.dumps(dict(widths=widths,residuals=residuals,steps=steps,buffers={n:asdict(v) for n,v in buffers.items()},
                                                      pc_buffers=pcb,gmv_buffers=gmv,
                                                      pcl_buffers=pcl if args.pcnet else None,
                                                      weight_bytes=weights.nbytes,work_bytes=work,code_bytes=sizes,
                                                      history_offset=history,code_offset=code,pool_bytes=pool),indent=2))
    print(f'{len(steps)} passes, {pool} pool bytes, {work} scratch bytes',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--llc',type=Path,default=Path('llc-22'))
    p.add_argument('--weights',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--pack-only',action='store_true',help='repack weights to --out (.fp16) without compiling shaders')
    p.add_argument('--thin-mid',action='store_true',help='shape of packed review20 weights')
    p.add_argument('--stationary',action='store_true',help='anchor a confirmed stationary layer in the gather')
    p.add_argument('--edge-history',action='store_true',help='full-resolution edge guide and stationary history')
    p.add_argument('--depth-fg',action='store_true',help='game depth passes (depth_near, depth_mbs), gated at runtime')
    p.add_argument('--depth-k',type=float,default=.45)
    p.add_argument('--depth-m',type=float,default=.004)
    p.add_argument('--depth-nw0',type=float,default=1.0)
    p.add_argument('--depth-nw1',type=float,default=0.0)
    p.add_argument('--depth-win',type=int,default=1)
    p.add_argument('--depth-step',type=int,default=4)
    p.add_argument('--mv-fg',action='store_true',help='game motion vector passes (gmv_*), dispatched only in mv mode')
    p.add_argument('--pcnet',action='store_true',help='pcnet vq passes (pc_*) on the game vectors, mv mode, runtime flag')
    p.add_argument('--pcfeat-geom1',action='store_true',help='pc_feat: compute geometry() once per pixel via LDS coord cache + dword vprev')
    p.add_argument('--pcfeat-batch',action='store_true',help='pc_feat: batch stream() colour texture fetches')
    p.add_argument('--pcfeat-wg4',action='store_true',help='pc_feat: 4-wave workgroup (256 thr = 64 cells) for 64/64-lane l0')
    p.add_argument('--pcfeat-ab',action='store_true',help='emit canvas_pcfeat_ab.h with runtime-selectable pc_feat variants in free code tail')
    p.add_argument('--lowbit',action='store_true',help='UNORM8 masks / a4 / b4, FP16 flow fields and RIFE state (graph.LOWBIT)')
    p.add_argument('--int8w',action='store_true',help='int8 per-output-channel weights for small-path convs (LDS fill decode)')
    build(p.parse_args())
