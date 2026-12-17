"""RIFE lite schedule. Tensor dimensions are CHW.

Architecture and parameters: Practical-RIFE, 4.25 lite model pack, MIT.
Residual skips and fields stay FP32. Convolution operands cross FP16 storage.
"""
from dataclasses import dataclass

W, H = 256, 128
FULL_W, FULL_H = 1920, 1080

@dataclass
class Buffer:
    name: str
    shape: tuple
    itemsize: int
    first: int
    last: int
    offset: int = 0
    signed: bool = False      # itemsize 1 only: SNORM8 instead of UNORM8 (emit.py read8 / pack8)

    @property
    def count(self):
        c,h,w=self.shape
        return c*h*w

    @property
    def size(self):
        return self.count*self.itemsize

# lowbit (build.py --lowbit): narrower storage of the buffers whose range allows it. Masks UNORM8 (still_history4 SNORM8:
# the -1 sentinel of the hud pass), a4 / b4 RGBA8 UNORM, the flow fields and the RIFE state FP16. ga4 / gb4 (unbounded),
# flowtex and changed8 (signed, +-1.1) keep their formats.
LOWBIT={**{n:1 for n in ('protect4','zero_cost4','lk_confidence','zero_evidence4','zero_weight','masktex','static4',
                         'previous_static4','still_history4','a4','b4')},
        **{n:2 for n in ('corrected_flow','half0','half1','half2','state')}}
LOWBIT_SIGNED=('still_history4',)

def make_graph(widths=(192,128,96,64,24), residuals=(8,8,8,8,8), steady=False, edge_history=False, depth=None, mv=False,
               pc=False, lowbit=False):
    buffers={}
    steps=[]
    def tensor(name,shape,itemsize=4):
        buffers[name]=Buffer(name,shape,itemsize,len(steps),len(steps))
        return name
    def step(name,kind,inputs,outputs,**params):
        for t in (*inputs,*outputs):
            buffers[t].last=len(steps)
        steps.append(dict(name=name,kind=kind,inputs=inputs,outputs=outputs,**params))
    def convolution(name,key,inp,c,*,stride=1,deconv=False,relu=True,half=True,skip=None,fp32=False):
        _,h,w=buffers[inp].shape
        if deconv:
            h,w=h*2,w*2
        else:
            h,w=(h+stride-1)//stride,(w+stride-1)//stride
        outputs=[]
        if half:
            outputs.append(tensor(name+'_half',(c,h,w),2))
        if fp32 or not half:
            outputs.append(tensor(name+'_float',(c,h,w)))
        step(name,'conv',[inp]+([skip] if skip else []),outputs,key=key,stride=stride,deconv=deconv,relu=relu,skip=skip)
        return outputs

    pool=tensor('pool8',(6,135,240))
    lum=tensor('lum4',(1,270,480))
    static=tensor('static4',(1,270,480),2)
    changed=tensor('changed8',(1,135,240))
    a4=tensor('a4',(4,270,480),2)
    b4=tensor('b4',(4,270,480),2)
    step('box8','box',[],[pool,lum,static,changed,a4,b4],steady=steady)
    tiles=tensor('tiles32',(4,33,60))
    step('tiles32','tiles',[pool,changed],[tiles])
    partial=tensor('hist_partial',(4,1,32))
    step('hist32','hist',[tiles],[partial])
    reset=tensor('reset_flag',(1,1,3 if edge_history else 2))
    step('cut_pause','control',[partial],[reset],edge_history=edge_history)
    protect=tensor('protect4',(4 if steady else 1,270,512),2)
    previous=tensor('previous_static4',(1,270,480),2)
    credit=tensor('still_history4',(1,270,480),2) if edge_history else None
    history=[credit] if credit else []
    step('hud_anchor' if steady else 'hud','hud',[lum,static,previous,reset]+([a4,b4] if steady else [])+history,
         [protect,previous]+history,steady=steady,edge_history=edge_history)
    rgb=tensor('rgb_canvas',(6,H,W))
    enc_in=tensor('enc_rgb_half',(6,H,W),2)
    step('canvas_resize','resize',[pool,reset],[rgb,enc_in])
    enc=[]
    for source in range(2):
        x=enc_in
        for layer in range(4):
            name=f'encode_{source}_{layer}'
            o=convolution(name,f'encode.cnn{layer}',x,16 if layer<3 else 4,
                          stride=2 if layer==0 else 1,deconv=layer==3,relu=layer<3,half=layer<3)
            if layer==0:
                steps[-1]['input_channels']=3
                steps[-1]['input_start']=3*source
            x=o[0]
        enc.append(x)
    state=None
    for level,(scale,c) in enumerate(zip((16,8,4,2,1),widths,strict=True)):
        old=state
        x=tensor(f'block_input{level}',(15 if not old else 28,H//scale,W//scale),2)
        if old:
            # warp (channels 0-13) and prepare (14-27) are independent: one dispatch.
            step(f'warp_prepare{level}','warp_prepare',[rgb,*enc,old,reset],[x],scale=scale)
        else:
            step(f'prepare{level}','prepare',[rgb,*enc,reset],[x],scale=scale,first=True)
        x,=convolution(f'block{level}_down0',f'block{level}.conv0.0.0',x,c//2,stride=2)
        x,skip=convolution(f'block{level}_down1',f'block{level}.conv0.1.0',x,c,stride=2,fp32=True)
        for layer in range(residuals[level]):
            x,skip=convolution(f'block{level}_res{layer}',f'block{level}.convblock.{layer}.conv',x,c,skip=skip,fp32=True)
        deconv,=convolution(f'block{level}_head',f'block{level}.lastconv.0',x,20 if scale==1 else 52,deconv=True,relu=False,half=False)
        if not old:
            state=tensor('state',(13,H,W))
        # Each lane updates only its own field element. All reads of the old
        # neighborhood finished in warp/prepare before any channel is replaced.
        step(f'field{level}','field',[deconv]+([old] if old else [])+[reset],[state],
             scale=scale,first=old is None,channels=5 if scale==1 else 13)
    flowtex=tensor('flowtex',(4,H,W))
    masktex=tensor('masktex',(1,H,W))
    step('texture_fields','texture',[state,enc[1],reset],[flowtex,masktex,enc[0]])
    ga=tensor('ga4',(4,270,480),2)
    gb=tensor('gb4',(4,270,480),2)
    zcost=tensor('zero_cost4',(4,270,480),2)
    zev=tensor('zero_evidence4',(1,270,480),2)
    step('lk_features','lk_features',[a4,b4,reset],[ga,gb,zcost],zero=True)
    half=tensor('half0',(2,270,480))
    step('lk_seed','lk_seed',[flowtex,reset],[half])
    for i in range(2):
        new=tensor(f'half{i+1}',(2,270,480))
        step(f'lk_step{i+1}','lk_step',[ga,gb,half,reset],[new],robust=True)
        half=new
    costs=tensor('lk_costs',(2,270,480),2)
    step('lk_cost','lk_cost',[a4,b4,half,flowtex,reset],[costs])
    row=tensor('lk_cost_row',(2,270,480),2)
    step('lk_cost_h','lk_cost_h',[costs,reset],[row])
    confidence=tensor('lk_confidence',(1,270,480),2)
    step('lk_confidence','lk_confidence',[row,reset],[confidence])
    corrected=tensor('corrected_flow',(4,270,480))
    guide=tensor('edge_guide4',(4,270,480),2) if edge_history else None
    # Zero-motion candidate on the quarter grid: lk_features writes the gradient level, lk_mix
    # |A-B| and |A(x+fA)-B(x+fB)|; zero_q chooses zero where it explains A/B clearly better, then opens 3x3.
    step('lk_mix','lk_mix',[confidence,half,flowtex,reset,a4,b4]+([masktex] if guide else [])+[zev],
         [corrected]+([guide] if guide else [])+[zcost],edge_history=edge_history,zero=True)
    if depth is not None:
        # depth_fg: the game's near depth (runtime buffers 'depth_a' / 'depth_b', added after the weights so the
        # other passes keep their descriptor indices), then the guarded same-layer block search on the flow.
        # No outputs declared: both passes write in place and nothing new is allocated, so the pool layout of
        # the other buffers is unchanged.
        step('depth_near','depth_near',[reset],[],**depth)
        step('depth_mbs','depth_mbs',[a4,b4,zcost,corrected,reset],[],**depth)
    zweight=tensor('zero_weight',(1,270,480))
    step('zero_q','zero_q',[zcost,corrected,reset],[zweight,zev])
    step('screen_gather','gather',[corrected,masktex,protect]+([guide] if guide else [])+[zweight,reset],
         [],steady=steady,edge_history=edge_history)
    # f4x: a4 / b4 (box8) live until screen_gather, so the shadow (canvas_live.h cv_shadow_build) runs gmv_resolve on
    # them without a second box8, whose outputs (pool8 / lum4 / static4 / changed8) share bytes with corrected_flow, the
    # own flow gmv_resolve reads for gvfit (NP13). The lifetime only: screen_gather's code and descriptors are unchanged.
    buffers[a4].last=buffers[b4].last=buffers[corrected].last
    step('retain_b','retain',[],[])
    buffers[previous].first=0
    buffers[previous].last=len(steps)
    buffers[enc[0]].first=0
    buffers[enc[0]].last=len(steps)
    buffers[reset].first=0
    buffers[reset].last=len(steps)
    buffers[zev].first=0
    buffers[zev].last=len(steps)
    if credit:
        buffers[credit].first=0
        buffers[credit].last=len(steps)
    if mv:
        # mv_fg (classic/canvas/gmv.py): appended after everything else, so every other pass keeps its index, code
        # offset and buffers; the runtime dispatches them (after depth_near) only in mv mode. Their own buffers live
        # in pool bytes of the passes mv mode skips (build.py places them), nothing is declared here.
        assert depth is not None
        for name in ('gmv_clear','gmv_splat','gmv_resolve','gmv_post'):
            step(name,name,[],[],edge_history=edge_history)
        # screen_gather + the v2.36 HUD guard (gmv.py hud236); reads screen_gather's buffers, declares none
        step('gmv_gather','gmv_gather',[],[],steady=steady,edge_history=edge_history)
    if pc:
        # pcnet vq (classic/canvas/pcnet.py): appended after the gmv passes, same rules (no declared buffers; build.py
        # places them in pool bytes the mv-mode orders do not use)
        assert mv
        from pcnet import PASSES as PC_PASSES
        from c2 import PASSES as C2_PASSES
        from tiers import PASSES as TR_PASSES
        for name in PC_PASSES:
            step(name,name,[],[])
        for name in C2_PASSES:
            step(name,name,[],[])
        for name in TR_PASSES:
            step(name,name,[],[],steady=steady)
    if lowbit:
        for name,itemsize in LOWBIT.items():
            if name in buffers:
                buffers[name].itemsize=itemsize
                buffers[name].signed=name in LOWBIT_SIGNED
    return buffers,steps

def allocate(buffers):
    """Pack the largest live intervals first with 256-byte texture alignment."""
    placed=[]
    for b in sorted(buffers.values(),key=lambda v:(-v.size,v.first)):
        offset=0
        alive=sorted((v for v in placed if b.first<=v.last and v.first<=b.last),key=lambda v:v.offset)
        for v in alive:
            if offset+b.size<=v.offset:
                break
            offset=max(offset,(v.offset+v.size+255)&~255)
        b.offset=offset
        placed.append(b)
    return (max(v.offset+v.size for v in placed)+65535)&~65535
