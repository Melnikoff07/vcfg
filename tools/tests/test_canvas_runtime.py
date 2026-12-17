"""Exercise the real canvas C command builder with mock GPU completion labels."""
import json
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
SRC=ROOT/'classic/source'
MAIN=(SRC/'main.c').read_text(encoding='utf-8')
DESC=(SRC/'fg8_table.h').read_text(encoding='utf-8')

def macro(name):
    lines=MAIN.splitlines()
    i=next(i for i,line in enumerate(lines) if line.startswith('#define '+name+'('))
    out=[lines[i]]
    while out[-1].endswith('\\'):
        i+=1
        out.append(lines[i])
    return '\n'.join(out)+'\n'

def check_sources():
    plan=(SRC/'canvas_plan.h').read_text(encoding='utf-8')
    live=(SRC/'canvas_live.h').read_text(encoding='utf-8')
    assert 'cv_buffer_pcl[]' in plan and 'cv_passy[]' in plan, 'canvas_plan.h: pc-lite layout and Y + CoCg variants (build.py)'
    assert '#define CV_PCL_POOL_HY ' in live and '"/data/bb_probe/canvas_pcl"' in live, 'canvas_live.h: pc-lite pool and flag'
    assert 'canvas_mode_name(' in live and 'PASSES ms: mode %s' in live, 'canvas_live.h: layout name in the PASSES line'

def run():
    check_sources()
    pre=r'''
#include <stdint.h>
#include <stddef.h>
#include "canvas_plan.h"
#define GPU_SZ 0x20000u
#define SLOT0 0x1000u
#define SLOT_SZ 0x1000u
#define GNM_T6_ALT_TILE_MODE_NEO (1u << 24)
extern int printf(const char *,...);
extern void *memset(void *,int,size_t);
extern void *memcpy(void *,const void *,size_t);
extern int strcmp(const char *,const char *);
static uint32_t g_t_dfmt=10u;
static int g_t_is_neo, g_t6_bit_override=-1, g_is_neo, g_mem_hibernating;
static int g_canvas_mode=1, fail_wait=0;
static uint32_t g_hud_packed=0x00007f1au;   /* hud file circle (v2.36 packing): gmv_gather reads it from gflags.w */
static uint32_t g_bw=1920, g_bh=1080, g_gpu_sz=GPU_SZ;
static size_t g_pre_size=0xa00000u, g_pre_work_sz=CV_POOL_BYTES;
static _Alignas(256) uint8_t work[CV_POOL_BYTES], gpu[GPU_SZ], ctl[0x20000];
static uint8_t *g_gpu=gpu, *g_work=work;
static void *g_pre_work=work;
static uint32_t *wait_packet;
static uint64_t simulated_us;
static void lg(const char *msg,...) {(void)msg;}
static int snprintf(char *out,size_t n,const char *fmt,...) {
    (void)fmt;if (n) out[0]=0;return 0;
}
static uint64_t sceKernelGetProcessTime(void) { return simulated_us+=500u; }
static uint64_t sceKernelGetDirectMemorySize(void) { return 0x10000000u; }
static void sceKernelUsleep(unsigned n) { simulated_us+=n; }
static void *alloc_dm_range(long a,long b,size_t n,size_t align,int type,long *phys) {
    (void)a;(void)b;(void)align;(void)type;*phys=1;
    return n==sizeof(ctl)?ctl:0;
}
static void free_dm_block(void **p,long *a,size_t *b,const char *tag) {
    (void)tag;*p=0;*a=0;*b=0;
}
typedef struct { int dummy; } FILE;
static unsigned flags_file[5], flags_n=3; static int flags_have;
static FILE dummy_file;
static FILE *fopen(const char *path,const char *mode) { (void)path;(void)mode; return flags_have ? &dummy_file : 0; }
static int fclose(FILE *f) { (void)f; return 0; }
static const char *pcl_file_word="";   /* /data/bb_probe/canvas_pcl content for canvas_pcl_flag */
static char *fgets(char *s,int n,FILE *f) {
    (void)f; if (!flags_have) return 0;
    int i=0; for (;pcl_file_word[i] && i<n-1;i++) s[i]=pcl_file_word[i];
    s[i]=0; return s;
}
static int fscanf(FILE *f,const char *fmt,unsigned *a,unsigned *b,unsigned *c,unsigned *d,unsigned *e) {
    (void)f;(void)fmt;*a=flags_file[0];*b=flags_file[1];*c=flags_file[2];if (flags_n>3) *d=flags_file[3];
    if (flags_n>4) *e=flags_file[4];return (int)flags_n;
}
static int zfg_mode=0;
static int gv_zfg_on(void) { return zfg_mode; }
static int gv_zfg_target(uint32_t t[8], uint64_t *a, uint32_t *bytes, int *rev, uint32_t *gen) {
    if (!zfg_mode) return 0;
    for (unsigned i=0;i<8;i++) t[i]=0x5a000000u+i;
    *a=0x8a2710000ull; *bytes=2048u*1152u*4u; *rev=1; *gen=2; return 1;
}
static int zfg_invalid_calls=0;
static void gv_zfg_invalid(uint32_t gen) { zfg_invalid_calls++; }
static int mvfg_mode=0, mvfg_invalid_calls=0;
static int gv_mvfg_on(void) { return mvfg_mode; }
static int gv_mvfg_target(uint32_t t[8], uint64_t *a, uint32_t *bytes, uint32_t *gen, float *scale) {
    if (!mvfg_mode) return 0;
    for (unsigned i=0;i<8;i++) t[i]=0x6b000000u+i;
    *a=0x8c2610000ull; *bytes=1920u*1088u*4u; *gen=4; *scale=1.f; return 1;
}
static void gv_mvfg_invalid(void) { mvfg_invalid_calls++; mvfg_mode=0; }
static int mvfg_good_calls=0, zfg_good_calls=0;   /* gvcache confirmations */
static void gv_mvfg_good(void) { mvfg_good_calls++; }
static void gv_zfg_good(void) { zfg_good_calls++; }
static int mvfg_seeded=0;   /* gvcache: the target came from the cache */
static int gv_mvfg_seeded(void) { return mvfg_seeded; }
/* main.c state the lite pool reads (canvas_live.h: cv_addr, canvas_ring_a) */
static int g_ngame=2, g_runtime_2buf=0, g_mbase=15, g_dm_no_flex=0;
static char g_title_id[16]="CUSA00000";
extern char *strstr(const char *,const char *);
extern size_t strlen(const char *);
static size_t fread(void *b,size_t s,size_t n,FILE *f) { (void)b;(void)s;(void)n;(void)f; return 0; }
#define SEEK_SET 0
#define SEEK_END 2
static int fseek(FILE *f,long o,int w) { (void)f;(void)o;(void)w; return 0; }
static long ftell(FILE *f) { (void)f; return 0; }
static uint32_t g_flip_ring_hist[8], g_flip_ring_cnt=0;
static uint64_t g_buf[16];
static size_t cv_pool_need(void);
static int32_t insert_wait_flip_done(uint32_t *p,unsigned n,int32_t handle,uint32_t idx) {
    if (fail_wait || n!=7 || handle!=1 || idx!=15) return -1;
    wait_packet=p;
    p[0]=PKT3(0x10,6,0);
    for (unsigned i=1;i<7;i++) p[i]=0;
    return 0;
}
'''
    checks=r'''
#include "canvas_live.h"
#ifndef CV_BASE_COUNT
#define CV_BASE_COUNT CV_COUNT
#endif
#define CHECK(x) do { if (!(x)) { printf("canvas check line %d failed\n",__LINE__); return __LINE__; } } while (0)
static size_t cv_pool_need(void) {
    return g_cv_lite == 1 ? CV_LITE_POOL_HIST : g_cv_lite == 2 ? CV_LITE_POOL_RING : g_cv_lite == 3 ? CV_PCL_POOL_HY :
           g_cv_lite == 4 ? CV_PCL_POOL_RING : CV_POOL_BYTES;
}
static uint32_t count_dispatch(const uint32_t *dcb, uint32_t n, uint64_t *first_code) {
    uint32_t d=0, off=0;
    *first_code=0;
    while (off<n-64u) {
        uint32_t header=dcb[off], op=(header>>8)&255u;
        if (op==0x76u && dcb[off+1]==0x20Cu && !*first_code) *first_code=((uint64_t)dcb[off+3]<<40)|((uint64_t)dcb[off+2]<<8);
        if (op==0x15u) d++;
        off+=((header>>16)&0x3fffu)+2u;
    }
    return d;
}
static void finish(uint32_t seq, float reset);
static void ring(const uint32_t *idx, uint32_t n) { for (uint32_t i=0;i<n;i++) g_flip_ring_hist[(g_flip_ring_cnt++)&7u]=idx[i]; }
/* lite pool (safe_try_activate g_cv_lite): weights + code in the FlexibleMemory block, depth A/B after the scratch, the
   history after them (1) or none (2: A = the game's previous buffer on a 3-buffer ring, retain_b not dispatched) */
static int lite_checks(uint32_t *tail, uint64_t b, uint64_t mid) {
    static _Alignas(256) uint8_t flexblk[CV_LITE_FLEX_BYTES];
    uint64_t pool=(uint64_t)(uintptr_t)g_work, flex=(uint64_t)(uintptr_t)flexblk, code=flex+(CV_HISTORY_OFFSET-CV_WEIGHT_OFFSET), fc=0;
    fail_wait=0; cv_fault=0; zfg_mode=0; mvfg_mode=0; cv_pending_seq=0;
    g_cv_lite=1; g_cv_flex=flexblk; g_pre_work_sz=CV_LITE_POOL_HIST; cv_initialized_pool=0;   /* as a new pool: weights + code copied again */
    CHECK(cv_addr(0)==pool && cv_addr(CV_WEIGHT_OFFSET)==flex && cv_addr(CV_CODE_OFFSET)==code);
    CHECK(cv_addr(CV_DEPTH_A_OFFSET)==pool+CV_WEIGHT_OFFSET && cv_addr(CV_DEPTH_B_OFFSET)==pool+CV_WEIGHT_OFFSET+(CV_DEPTH_B_OFFSET-CV_DEPTH_A_OFFSET));
    CHECK(cv_addr(CV_HISTORY_OFFSET)==pool+CV_LITE_POOL_RING && cv_addr(CV_HISTORY_OFFSET)+(CV_CODE_OFFSET-CV_HISTORY_OFFSET)==pool+CV_LITE_POOL_HIST);
    uint32_t *d=0, n=canvas_build(&d,b,mid,1920,8,0,100,33333,1,1,15,tail);
    CHECK(n && cv_initialized_pool==g_work);
    for (uint32_t i=0;i<CV_WEIGHT_BYTES;i+=4093u) CHECK(flexblk[i]==((const uint8_t *)cv_weights)[i]);
    CHECK(*(uint32_t *)(code+cv_pass[0].offset)==cv_pass[0].code[0] && *(uint32_t *)(code+cv_pass720[0].offset)==cv_pass720[0].code[0]);
    uint32_t *t=(uint32_t *)ctl, wi=0;
    while (cv_buffer[wi].offset!=CV_WEIGHT_OFFSET) wi++;
    CHECK(t[CV_BUFFER_BASE/4u+wi*4u]==(uint32_t)flex && t[24]==(uint32_t)((pool+CV_LITE_POOL_RING)>>8));
    CHECK(count_dispatch(d,n,&fc)==CV_BASE_COUNT && fc==code+cv_pass[0].offset);
    finish(100,0.f);
    /* ring: B = index 2, A = index 1 (flips 0,1,2,0,1,2) */
    g_cv_lite=2; g_pre_work_sz=CV_LITE_POOL_RING; g_ngame=3; g_buf[1]=0x127000000ull; g_buf[2]=b;
    static const uint32_t r3[6]={0,1,2,0,1,2}, r2[6]={0,1,0,1,0,1};
    ring(r3,6);
    d=0; n=canvas_build(&d,b,mid,1920,8,1,101,33333,1,1,15,tail);
    t=(uint32_t *)(ctl+CV_SLOT_BYTES);
    CHECK(n && t[0]==(uint32_t)(g_buf[1]>>8) && t[61]==0);
    CHECK(count_dispatch(d,n,&fc)==CV_BASE_COUNT-1u);   /* no retain_b */
    finish(101,0.f);
    ring(r2,6);   /* not a 3-buffer rotation: cold, real B */
    d=0; n=canvas_build(&d,b,mid,1920,8,2,102,33333,1,1,15,tail);
    t=(uint32_t *)(ctl+2*CV_SLOT_BYTES);
    CHECK(n && t[0]==(uint32_t)(b>>8) && t[61]==1);
    finish(102,3.f);
    /* 720p: mid is a 1280x720 linear T#, the 3 gather passes dispatch their _720 variant */
    g_cv_720=1; g_cv_lite=1; g_pre_work_sz=CV_LITE_POOL_HIST; g_ngame=2;
    d=0; n=canvas_build(&d,b,mid,1920,8,3,103,33333,1,1,15,tail);
    t=(uint32_t *)(ctl+3*CV_SLOT_BYTES);
    CHECK(n && t[16]==(uint32_t)(mid>>8) && ((t[18]&0x3fffu)+1u)==1280u && (((t[18]>>14)&0x3fffu)+1u)==720u);
    uint32_t off=0, hit=0;
    while (off<n-64u) {
        uint32_t header=d[off], op=(header>>8)&255u;
        if (op==0x76u && d[off+1]==0x20Cu) {
            uint64_t a=((uint64_t)d[off+3]<<40)|((uint64_t)d[off+2]<<8);
            for (uint32_t v=0;v<CV_720_COUNT;v++) hit+=a==code+cv_pass720[v].offset;
            CHECK(a!=code+cv_pass[CV_WAIT_PASS].offset);
        }
        off+=((header>>16)&0x3fffu)+2u;
    }
    CHECK(hit==1u);   /* base order: screen_gather_720 only */
    finish(103,0.f);
    g_cv_720=0; g_cv_lite=0; g_cv_flex=0; g_pre_work_sz=CV_POOL_BYTES; cv_initialized_pool=0;
    return 0;
}
static void finish(uint32_t seq, float reset) {
    volatile uint64_t *t=(volatile uint64_t *)(cv_ctl+cv_pending_slot*CV_SLOT_BYTES+CV_STAMPS);
    for (unsigned i=0;i<=CV_COUNT;i++) t[i]=1000u+100u*i;
    t[CV_COUNT+1u]=t[CV_WAIT_PASS]+10u;
    *(float *)(g_work+(g_cv_lite >= 3 ? CV_PCL_RESET_OFFSET : CV_RESET_OFFSET))=reset;
    *cv_label=seq;
}
/* pc-lite (g_cv_lite 3: Y + CoCg history, 4: ring), flag canvas_pcl: the net order alone in its compact pool
   (scratch | depth A/B | code | history), no FlexibleMemory block. No game vectors: no generated frame (0). Vectors
   without valid A vectors / depth A: the net order as a cold frame (real B; pc_vcopy and depth_near set up the next).
   Then the net order with the Y + CoCg variants of box8 / pc_feat / pc_out (/ _720) / retain_b. */
static int pass_code_at(const uint32_t *d, uint32_t n, uint32_t k, uint64_t *a) {
    uint32_t off=0, j=0;
    while (off<n-64u) {
        uint32_t header=d[off], op=(header>>8)&255u;
        if (op==0x76u && d[off+1]==0x20Cu) { if (j==k) { *a=((uint64_t)d[off+3]<<40)|((uint64_t)d[off+2]<<8); return 1; } j++; }
        off+=((header>>16)&0x3fffu)+2u;
    }
    return 0;
}
static int yvar(uint32_t i, uint32_t m720) {
    for (uint32_t v=0;v<CV_HY_COUNT;v++) if (cv_passy[v].of==i && cv_passy[v].m720==m720) return (int)v;
    return -1;
}
static int pcl_checks(uint32_t *tail, uint64_t b, uint64_t mid) {
    uint64_t pool=(uint64_t)(uintptr_t)g_work, fc=0, a=0;
    fail_wait=0; cv_fault=0; cv_pending_seq=0; zfg_mode=1; mvfg_mode=1; flags_have=0; flags_n=3;
    simulated_us+=3000000u; canvas_flags_io();
    /* the PASSES line names the layout; the flag file: present 1, 'force' 2 */
    CHECK(!strcmp(canvas_mode_name(),"full"));
    g_cv_lite=1; CHECK(!strcmp(canvas_mode_name(),"lite")); g_cv_lite=4; CHECK(!strcmp(canvas_mode_name(),"pcl"));
    g_cv_lite=0;
    flags_have=1; pcl_file_word="force\n"; CHECK(canvas_pcl_flag()==2);
    pcl_file_word=""; CHECK(canvas_pcl_flag()==1);
    pcl_file_word="x"; CHECK(canvas_pcl_flag()==1);
    mvfg_mode=0; pcl_file_word="force"; CHECK(canvas_pcl_flag()==0);    /* title not in mv_fg */
    mvfg_mode=1; flags_have=0; CHECK(canvas_pcl_flag()==0);
    /* the file is there, but the net is off in gmv_flags (4th field 0): no pc-lite */
    flags_have=1; flags_n=4; flags_file[0]=0; flags_file[1]=1; flags_file[2]=0; flags_file[3]=0; pcl_file_word="force";
    CHECK(canvas_pcl_flag()==0);
    flags_file[3]=1; CHECK(canvas_pcl_flag()==2);
    flags_have=0; flags_n=3; pcl_file_word="";
    simulated_us+=3000000u; canvas_flags_io();
    g_cv_lite=3; g_cv_flex=0; g_cv_720=0; g_ngame=2; g_pre_work_sz=CV_PCL_POOL_HY; cv_initialized_pool=0;
    CHECK(CV_PCL_SCRATCH_BYTES<=CV_WEIGHT_OFFSET && CV_PCL_RESET_OFFSET==0u);
    CHECK(CV_PCL_POOL_HY<CV_LITE_POOL_HIST &&CV_PCL_POOL_RING==CV_PCL_HIST && CV_PCL_POOL_HY>=CV_PCL_HIST+CV_PCL_HIST_BYTES);
    CHECK(cv_addr(CV_DEPTH_A_OFFSET)==pool+CV_PCL_DEPTH && cv_addr(CV_CODE_OFFSET)==pool+CV_PCL_CODE && cv_addr(CV_HISTORY_OFFSET)==pool+CV_PCL_HIST);
    CHECK(CV_PCL_CODE+CV_CODE_ALL_BYTES+CV_CODE_HY_BYTES<=CV_PCL_HIST);
    uint32_t *d=0, n=canvas_build(&d,b,mid,1920,8,0,200,33333,1,1,15,tail);
    uint32_t *t=(uint32_t *)ctl;
    CHECK(n && cv_initialized_pool==g_work && t[CV_PTABLE/4u]==0 && t[60]==1 && t[61]==1);   /* no A vectors yet: cold */
    CHECK(count_dispatch(d,n,&fc)==CV_PC_COUNT && fc==pool+CV_PCL_CODE+cv_passy[yvar(0,0)].offset);
    uint64_t code=pool+CV_PCL_CODE, hist=pool+CV_PCL_HIST;
    CHECK(*(uint32_t *)(code+cv_passy[0].offset)==cv_passy[0].code[0] && *(uint32_t *)(code+cv_pass[0].offset)==cv_pass[0].code[0]);
    /* A: Y plane R8 1920x1080 (T# a), CoCg RG8 960x540 (T# history) */
    CHECK(t[0]==(uint32_t)(hist>>8) && ((t[1]>>20)&63u)==1u && ((t[2]&0x3fffu)+1u)==1920u);
    CHECK(t[24]==(uint32_t)((hist+1920u*1080u)>>8) && ((t[25]>>20)&63u)==3u && ((t[26]&0x3fffu)+1u)==960u && (((t[26]>>14)&0x3fffu)+1u)==540u);
    for (uint32_t i=0;i<sizeof(cv_buffer)/sizeof(cv_buffer[0]);i++) {
        uint32_t *v=t+CV_BUFFER_BASE/4u+i*4u;
        uint64_t va=(uint64_t)v[0]|((uint64_t)(v[1]&0xffffu)<<32);
        CHECK(v[2]==cv_buffer_pcl[i].bytes && (v[2]==0 || (va>=pool && va+v[2]<=pool+CV_PCL_POOL_HY)));
    }
    for (uint32_t j=0;j<CV_PC_NBUF;j++) CHECK(t[(CV_PTABLE+128u)/4u+j*4u]==(uint32_t)(pool+cv_pc_buf_pcl[j][0]));
    CHECK(t[CV_GTABLE/4u+16u]==(uint32_t)(pool+CV_PCL_GMV_KEY_OFFSET) && t[CV_GTABLE/4u+28u]==(uint32_t)(pool+CV_PCL_GMV_STATS_OFFSET));
    for (uint32_t k=0;k<CV_PC_COUNT;k++) {   /* the Y + CoCg variant wherever there is one */
        uint32_t i=cv_pc_order[k]; int v=yvar(i,0);
        CHECK(pass_code_at(d,n,k,&a) && a==code+(v>=0 ? cv_passy[v].offset : cv_pass[i].offset));
    }
    CHECK(yvar(cv_pc_order[0],0)>=0 && yvar(cv_pc_order[CV_PC_WAIT],0)>=0 && yvar(cv_pc_order[CV_PC_COUNT-1u],0)>=0);
    uint16_t *zz=(uint16_t *)cv_ptr(CV_DEPTH_A_OFFSET);
    for (unsigned j=0;j<2u*480u*270u+64u;j++) zz[j]=(uint16_t)(0x2000u+(j%977u));
    finish(200,3.f);
    /* A vectors (pc_vcopy above) and depth A valid: the net */
    d=0; n=canvas_build(&d,b,mid,1920,8,1,201,33333,1,1,15,tail);
    t=(uint32_t *)(ctl+CV_SLOT_BYTES);
    CHECK(n && t[CV_PTABLE/4u]==1 && t[60]==0 && t[61]==0 && count_dispatch(d,n,&fc)==CV_PC_COUNT);
    CHECK(t[(CV_PTABLE+32u)/4u]==(uint32_t)((pool+CV_PCL_PC_LG0_OFFSET)>>8) && t[40]==(uint32_t)((pool+CV_PCL_GMV_MASK_OFFSET)>>8));
    finish(201,0.f);
    /* no game vectors: no generated frame */
    mvfg_mode=0;
    d=0; n=canvas_build(&d,b,mid,1920,8,2,202,33333,1,1,15,tail);
    CHECK(!n && !cv_pending_seq);
    /* 720p: every pass that touches A in its Y + CoCg form: the _720_y variant where there is one (pc_out), else
       the 1080p _y one (box8, pc_feat, retain_b do not write mid) */
    mvfg_mode=1; g_cv_720=1;
    d=0; n=canvas_build(&d,b,mid,1920,8,2,203,33333,1,1,15,tail);
    CHECK(n && count_dispatch(d,n,&fc)==CV_PC_COUNT);   /* cold (seq gap): still the net order */
    for (uint32_t k=0;k<CV_PC_COUNT;k++) {
        uint32_t i=cv_pc_order[k]; int v=yvar(i,1), v0=yvar(i,0), w=-1;
        for (uint32_t j=0;j<CV_720_COUNT;j++) if (cv_720_of[j]==i) w=(int)j;
        uint64_t want=code+(v>=0 ? cv_passy[v].offset : v0>=0 ? cv_passy[v0].offset : w>=0 ? cv_pass720[w].offset : cv_pass[i].offset);
        CHECK(pass_code_at(d,n,k,&a) && a==want);
    }
    CHECK(yvar(cv_pc_order[0],0)>=0 && yvar(cv_pc_order[CV_PC_WAIT],1)>=0);
    finish(203,3.f);
    /* the net switched off in gmv_flags (4th field 0): pc-lite makes no frame (never a stream of cold copies) */
    g_cv_720=0;
    flags_have=1; flags_n=4; flags_file[0]=0; flags_file[1]=1; flags_file[2]=0; flags_file[3]=0;
    simulated_us+=3000000u; canvas_flags_io(); CHECK(!(cv_gmv_flags&16u));
    d=0; n=canvas_build(&d,b,mid,1920,8,3,204,33333,1,1,15,tail);
    CHECK(!n && !cv_pending_seq);
    flags_have=0; flags_n=3; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags&16u);
    d=0; n=canvas_build(&d,b,mid,1920,8,3,205,33333,1,1,15,tail);
    CHECK(n);
    finish(205,3.f);
    /* ring (4): A = the game's previous buffer, no retain_b, no Y variants */
    g_cv_720=0; g_cv_lite=4; g_pre_work_sz=CV_PCL_POOL_RING; g_ngame=3; g_buf[1]=0x127000000ull; g_buf[2]=b;
    static const uint32_t r3[6]={0,1,2,0,1,2};
    ring(r3,6);
    d=0; n=canvas_build(&d,b,mid,1920,8,0,206,33333,1,1,15,tail);
    t=(uint32_t *)ctl;
    CHECK(n && count_dispatch(d,n,&fc)==CV_PC_COUNT-1u && fc==code+cv_pass[0].offset && ((t[1]>>20)&63u)==10u);
    finish(206,0.f);
    g_cv_720=0; g_cv_lite=0; g_cv_flex=0; g_ngame=2; g_pre_work_sz=CV_POOL_BYTES; cv_initialized_pool=0; zfg_mode=0; mvfg_mode=0;
    return 0;
}
int main(void) {
    uint32_t tail[64]={PKT3(0x10,63,0)},*dcb=0;
    uint64_t b=0x123400000ull, mid=0x125000000ull;
    uint32_t n=canvas_build(&dcb,b,mid,1920,8,0,1,33333,1,1,15,tail);
    CHECK(n && n*4u<=CV_SLOT_BYTES-CV_DCB);
    CHECK(cv_pending_seq==1 && canvas_release_blocked());
    CHECK(((uint32_t *)ctl)[16]==(uint32_t)(mid>>8));
    CHECK(((uint32_t *)ctl)[0]==(uint32_t)(b>>8));
    CHECK(((uint32_t *)ctl)[60]==1 && ((uint32_t *)ctl)[61]==1);
    CHECK((((uint32_t *)ctl)[49]>>20 & 63u)==(CV_STEADY_ANCHOR ? 12u : 2u));
    if (CV_EDGE_HISTORY) CHECK((((uint32_t *)ctl)[105]>>20 & 63u)==12u);
    CHECK(((uint32_t *)ctl)[112]==(uint32_t)(((uint64_t)(uintptr_t)g_work+CV_ZERO_WEIGHT_OFFSET)>>8));
    CHECK((((uint32_t *)ctl)[113]>>20 & 63u)==4u);
    CHECK(((uint32_t *)ctl)[CV_BUFFER_BASE/4u+2u]==cv_buffer[0].bytes);
    uint32_t dispatched=0, off=0;
    while (off<n-64u) {
        uint32_t header=dcb[off], op=(header>>8)&255u;
        CHECK((header>>30)==3);
        if (dcb+off==wait_packet) CHECK(dispatched==CV_WAIT_PASS);
        if (op==0x15u) {
            CHECK(dispatched<CV_BASE_COUNT);
            CHECK(dcb[off+1]==cv_pass[dispatched].gx && dcb[off+2]==cv_pass[dispatched].gy);
            dispatched++;
        }
        off+=((header>>16)&0x3fffu)+2u;
    }
    CHECK(off==n-64 && dispatched==CV_BASE_COUNT);
    CHECK(!canvas_build(&dcb,b,mid,1920,8,1,2,33333,1,1,15,tail));
    finish(1,3.f);
    CHECK(!canvas_release_blocked());
    CHECK(canvas_build(&dcb,b,mid,1920,8,1,2,33333,1,1,15,tail));
    uint32_t *t=(uint32_t *)(ctl+CV_SLOT_BYTES);
    CHECK(t[0]==(uint32_t)(((uint64_t)(uintptr_t)g_work+CV_HISTORY_OFFSET)>>8));
    CHECK(t[60]==0 && t[61]==0);
    finish(2,0.f);
    CHECK(canvas_wait_screen(1,2));
    CHECK(canvas_build(&dcb,b,mid,1920,8,2,3,80000,1,1,15,tail));
    t=(uint32_t *)(ctl+2*CV_SLOT_BYTES);
    CHECK(t[60]==1 && t[61]==0);
    CHECK(!canvas_wait_screen(2,3));
    finish(3,3.f);
    CHECK(canvas_build(&dcb,b,mid,1920,8,3,4,33333,2,1,15,tail));
    t=(uint32_t *)(ctl+3*CV_SLOT_BYTES);
    CHECK(t[60]==1 && t[61]==1);
    finish(4,3.f);
    fail_wait=1;
    CHECK(!canvas_build(&dcb,b,mid,1920,8,0,5,33333,2,1,15,tail));
    CHECK(cv_fault && !cv_pending_seq);
    CHECK(!canvas_build(&dcb,b,mid,1920,8,1,6,33333,2,1,15,tail));
    {   /* canvas_10bit: dfmt 9 (2_10_10_10) only with the flag and not HDR10 PQ; the T# of A / B / mid / history carry
           dfmt 9; a data-format change makes the next frame cold (the history holds the old format) */
        fail_wait=0; cv_fault=0;
        uint32_t *d5=0, *t9;
        uint64_t hist=(uint64_t)(uintptr_t)g_work+CV_HISTORY_OFFSET;
        g_t_dfmt=9u; g_cv_10bit=0; g_cv_scanout_fmt=0x88000000u;
        CHECK(!canvas_build(&d5,b,mid,1920,8,0,30,33333,1,1,15,tail));
        g_cv_10bit=1; g_cv_scanout_fmt=0x88740000u;   /* HDR10 PQ */
        CHECK(!canvas_build(&d5,b,mid,1920,8,0,30,33333,1,1,15,tail));
        g_cv_scanout_fmt=0x88060000u;                 /* 0x88 family, not 0x88000000 */
        CHECK(!canvas_build(&d5,b,mid,1920,8,0,30,33333,1,1,15,tail));
        g_cv_scanout_fmt=0x88000000u; g_is_neo=1;
        CHECK(!canvas_build(&d5,b,mid,1920,8,0,30,33333,1,1,15,tail));
        g_is_neo=0;
        CHECK(canvas_build(&d5,b,mid,1920,8,0,30,33333,1,1,15,tail));
        t9=(uint32_t *)ctl;
        for (unsigned j=0;j<4u;j++) CHECK((t9[8u*j+1u]>>20 & 63u)==9u && (t9[8u*j+1u]>>26 & 15u)==0u);
        CHECK(t9[61]==1);
        finish(30,0.f);
        CHECK(canvas_build(&d5,b,mid,1920,8,1,31,33333,1,1,15,tail));
        t9=(uint32_t *)(ctl+CV_SLOT_BYTES);
        CHECK(t9[61]==0 && t9[0]==(uint32_t)(hist>>8) && t9[24]==(uint32_t)(hist>>8));
        CHECK((t9[1]>>20 & 63u)==9u && (t9[25]>>20 & 63u)==9u);
        finish(31,0.f);
        g_t_dfmt=10u;   /* back to 8888 on the next frame: the history was written as 2_10_10_10 -> cold */
        CHECK(canvas_build(&d5,b,mid,1920,8,2,32,33333,1,1,15,tail));
        t9=(uint32_t *)(ctl+2*CV_SLOT_BYTES);
        CHECK(t9[61]==1 && t9[0]==(uint32_t)(b>>8) && (t9[1]>>20 & 63u)==10u && (t9[25]>>20 & 63u)==10u);
        finish(32,0.f);
        CHECK(canvas_build(&d5,b,mid,1920,8,3,33,33333,1,1,15,tail));
        t9=(uint32_t *)(ctl+3*CV_SLOT_BYTES);
        CHECK(t9[61]==0);   /* 8888 again: warm on the next frame */
        finish(33,0.f);
        g_cv_10bit=0;
    }
#if CV_DEPTH_FG
    {   /* depth_fg: flags off for titles not listed; read + DB flush when listed, use only after a plausible frame */
        CHECK(((uint32_t *)ctl)[CV_ZFLAGS/4u]==0 && ((uint32_t *)ctl)[CV_ZFLAGS/4u+1u]==0);
        fail_wait=0; cv_fault=0; zfg_mode=1;
        uint32_t *d2=0, k2=canvas_build(&d2,b,mid,1920,8,0,10,33333,1,1,15,tail);
        CHECK(k2);
        uint32_t *zt=(uint32_t *)ctl+CV_ZFLAGS/4u;
        CHECK(zt[0]==1 && zt[1]==0 && zt[2]==1 && ((uint32_t *)ctl)[CV_ZTEX/4u]==0x5a000000u);
        int dbflush=0;
        for (uint32_t o=0;o+1<k2;o++) if (d2[o]==PKT3(0x46,1,0) && d2[o+1]==0x2Cu) dbflush=1;
        CHECK(dbflush);
        uint16_t *zb=(uint16_t *)(g_work+cv_zpend_slot);
        for (unsigned j=0;j<480u*270u;j++) zb[j]=(uint16_t)(0x2000u+(j%977u));
        finish(10,0.f);
        k2=canvas_build(&d2,b,mid,1920,8,1,11,33333,1,1,15,tail);
        zt=(uint32_t *)(ctl+CV_SLOT_BYTES)+CV_ZFLAGS/4u;
        CHECK(k2 && zt[0]==1 && zt[1]==1);
        finish(11,0.f);
        zfg_mode=0;
        k2=canvas_build(&d2,b,mid,1920,8,2,12,33333,1,1,15,tail);
        zt=(uint32_t *)(ctl+2*CV_SLOT_BYTES)+CV_ZFLAGS/4u;
        CHECK(k2 && zt[0]==0 && zt[1]==0);
        for (uint32_t o=0;o+1<k2;o++) CHECK(!(d2[o]==PKT3(0x46,1,0) && d2[o+1]==0x2Cu));
        finish(12,0.f);
    }
#endif
#if CV_MV_FG
    {   /* mv_fg: mv mode only with the target and depth; cv_mv_order dispatched, the wait before the gather, the CB
           flush over the target, gflags / T# / mask; 15 failed checks -> invalid; back to the net -> t[60] = t[61] = 1 */
        zfg_mode=1; mvfg_mode=1;
        uint32_t *d3=0, k3=canvas_build(&d3,b,mid,1920,8,0,20,33333,1,1,15,tail);
        CHECK(k3);
        uint32_t *g=(uint32_t *)ctl+CV_GTABLE/4u;
        float sc; memcpy(&sc,&g[2],4);
        CHECK(g[0]==1 && sc==1.f && g[3]==g_hud_packed && g[8]==0x6b000000u);
#ifdef CV_GFLAGS2
        CHECK(((uint32_t *)ctl)[CV_GFLAGS2/4u]==CV_GMV_FLAGS_DEFAULT);
        const uint32_t NET=CV_PC ? 16u : 0u;
        canvas_flags_io(); CHECK(cv_gmv_flags==(9u|NET));                  /* no file: best of 4, guards off, hud on (+ net) */
        flags_have=1; flags_file[0]=0; flags_file[1]=1; flags_file[2]=0;
        simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(4u|NET));   /* f2596069 gather (net default on) */
        flags_file[0]=4; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(9u|NET));   /* invalid -> default */
        flags_file[0]=2; flags_file[1]=0; flags_file[2]=1; canvas_flags_io(); CHECK(cv_gmv_flags==(9u|NET));   /* < 2 s */
        simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(10u|NET));
        flags_n=4; flags_file[0]=0; flags_file[1]=1; flags_file[2]=0; flags_file[3]=0;
        simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==4u);   /* '0 1 0 0': net off, f2596069 exactly */
        flags_file[3]=1; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(4u|NET));
        flags_n=5; flags_file[3]=1; flags_file[4]=3; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(4u|NET|(CV_PC ? 96u : 0u)));
        flags_file[4]=4; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(9u|NET));   /* invalid -> default */
        flags_n=4;
        flags_file[3]=2; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(9u|NET));   /* invalid -> default */
        flags_have=0; flags_n=3; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==(9u|NET));
#endif
#ifdef CV_F1Q
        /* F1q: gflags2.y = /data/bb_probe/f1q ('0' off, anything else or no file on), re-read with gmv_flags every 2 s */
        CHECK(cv_f1q==1u && ((uint32_t *)ctl)[CV_GFLAGS2/4u+1u]==1u);      /* no file: on */
        flags_have=1; pcl_file_word="1"; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_f1q==1u);
        pcl_file_word=" 0\n"; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_f1q==0u);
        pcl_file_word=""; simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_f1q==1u);       /* empty file: on */
        pcl_file_word="0"; canvas_flags_io(); CHECK(cv_f1q==1u);                             /* < 2 s: not re-read */
        simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_f1q==0u);
        pcl_file_word=""; flags_have=0;
        cv_gmv_flags_t=0;
        /* the gmv_flags read above saw the mocked file too: back to the defaults, f1q stays off for the next frame */
        __atomic_store_n(&cv_gmv_flags, CV_GMV_FLAGS_DEFAULT, __ATOMIC_RELEASE);
#endif
        CHECK(g[16]==(uint32_t)((uint64_t)(uintptr_t)g_work+CV_GMV_KEY_OFFSET) && g[18]==CV_GMV_KEY_BYTES);
        CHECK(g[28]==(uint32_t)((uint64_t)(uintptr_t)g_work+CV_GMV_STATS_OFFSET));
        CHECK(((uint32_t *)ctl)[40]==(uint32_t)(((uint64_t)(uintptr_t)g_work+CV_GMV_MASK_OFFSET)>>8));
        uint32_t nd=0, o3=0, cbflush=0;
        while (o3<k3-64u) {
            uint32_t header=d3[o3], op=(header>>8)&255u;
            if (d3+o3==wait_packet) CHECK(nd==CV_MV_WAIT);
            if (op==0x58u && d3[o3+1]==0x86007FC0u && d3[o3+4]==(uint32_t)(0x8c2610000ull>>8)) cbflush=1;
            if (op==0x15u) {
                CHECK(nd<CV_MV_COUNT);
                uint32_t i=cv_mv_order[nd];
                CHECK(d3[o3+1]==cv_pass[i].gx && d3[o3+2]==cv_pass[i].gy);
                nd++;
            }
            o3+=((header>>16)&0x3fffu)+2u;
        }
        CHECK(nd==CV_MV_COUNT && cbflush);
        CHECK(!strcmp(cv_pass[cv_mv_order[CV_MV_WAIT]].name,"gmv_gather"));
        CHECK(!strcmp(cv_pass[cv_mv_order[CV_MV_WAIT-1u]].name,"gmv_post"));
        CHECK(cv_mvn_used==1);
        /* failing photometric check (vectors no better than zero motion) on every frame */
        float *st=(float *)(g_work+CV_GMV_STATS_OFFSET);
        uint32_t seq=20;
        for (unsigned f=0;f<15u;f++) {
            for (unsigned j=0;j<64u;j++) { st[4*j]=.2f; st[4*j+1]=.1f; st[4*j+2]=2.f; st[4*j+3]=.5f; }
            finish(seq,0.f);
            seq++;
            CHECK(canvas_build(&d3,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
#ifdef CV_F1Q
            if (f==0u) CHECK(((uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES))[CV_GFLAGS2/4u+1u]==0u);   /* f1q off -> gflags2.y 0 */
#endif
        }
#ifdef CV_F1Q
        __atomic_store_n(&cv_f1q, 1u, __ATOMIC_RELEASE);
#endif
        CHECK(mvfg_invalid_calls==1 && !mvfg_mode);
#if CV_PC
        CHECK(cv_pc_vseq==0);                    /* back to the net: A's vectors are no longer valid */
#endif
        uint32_t *t5=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
        CHECK(t5[60]==1 && t5[61]==1 && t5[CV_GTABLE/4u]==0);
        CHECK(cv_mv_drops==1);
        /* a seeded (gvcache) target that fails: invalid as before, but no canvas drop used up (review GVP Zh1) */
        mvfg_mode=1; mvfg_seeded=1;
        for (unsigned f=0;f<16u;f++) {
            for (unsigned j=0;j<64u;j++) { st[4*j]=.2f; st[4*j+1]=.1f; st[4*j+2]=2.f; st[4*j+3]=.5f; }
            finish(seq,0.f);
            seq++;
            CHECK(canvas_build(&d3,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail));
        }
        CHECK(mvfg_invalid_calls==2 && !mvfg_mode && cv_mv_drops==1 && !cv_mv_off);
        mvfg_seeded=0;
        /* good check resets the counter */
        CHECK(canvas_mv_check(st)==-1);
        for (unsigned j=0;j<64u;j++) { st[4*j]=.02f; st[4*j+1]=.1f; }
        CHECK(canvas_mv_check(st)==1);
        for (unsigned j=0;j<64u;j++) st[4*j+2]=0.f;
        CHECK(canvas_mv_check(st)==0);
        st[0]=0.f/0.f;
        CHECK(canvas_mv_check(st)==-1);
        finish(seq,0.f);
#if CV_PC
        {   /* pcnet: the first mv frame has no A vectors (gather order + pc_vcopy), the next one (seq + 1, depth A
               valid, net flag) dispatches cv_pc_order with the wait before pc_out; net flag 0 -> the gather order */
            mvfg_mode=1;
            uint16_t *zz=(uint16_t *)(g_work+CV_DEPTH_A_OFFSET);
            for (unsigned j=0;j<480u*270u;j++) zz[j]=(uint16_t)(0x2000u+(j%977u));
            zz=(uint16_t *)(g_work+CV_DEPTH_B_OFFSET);
            for (unsigned j=0;j<480u*270u;j++) zz[j]=(uint16_t)(0x2000u+(j%977u));
            for (unsigned j=0;j<64u;j++) { st[4*j]=.02f; st[4*j+1]=.1f; st[4*j+2]=2.f; st[4*j+3]=.5f; }
            uint32_t want[3]={0,1,0}, seen=0;
            for (unsigned f=0;f<6u;f++) {
                seq++;
                if (f==4u) { flags_have=1; flags_n=4; flags_file[0]=0; flags_file[1]=1; flags_file[2]=0; flags_file[3]=0;
                             simulated_us+=3000000u; canvas_flags_io(); CHECK(cv_gmv_flags==4u); }
                uint32_t *d4=0, k4=canvas_build(&d4,b,mid,1920,8,seq%4u,seq,33333,1,1,15,tail);
                CHECK(k4);
                uint32_t *tt=(uint32_t *)(ctl+(seq%4u)*CV_SLOT_BYTES);
                uint32_t pcm=tt[CV_PTABLE/4u], zu=tt[CV_ZFLAGS/4u+1u];
                CHECK(tt[CV_GTABLE/4u]==1);
                if (f==0) CHECK(pcm==0);                     /* first mv frame: vprev not valid yet */
                if (f>0 && f<4u) CHECK(pcm==zu);             /* valid A vectors: net whenever depth A is valid */
                if (f>=4u) CHECK(pcm==0);                    /* net flag off */
                const uint8_t *ord=pcm ? cv_pc_order : cv_mv_order;
                uint32_t cnt=pcm ? CV_PC_COUNT : CV_MV_COUNT, wt=pcm ? CV_PC_WAIT : CV_MV_WAIT, nd=0, o=0;
                while (o<k4-64u) {
                    uint32_t header=d4[o], op=(header>>8)&255u;
                    if (d4+o==wait_packet) CHECK(nd==wt);
                    if (op==0x15u) { CHECK(nd<cnt); uint32_t i=ord[nd]; CHECK(d4[o+1]==cv_pass[i].gx && d4[o+2]==cv_pass[i].gy); nd++; }
                    o+=((header>>16)&0x3fffu)+2u;
                }
                CHECK(nd==cnt);
                if (pcm) {
                    seen++;
                    CHECK(!strcmp(cv_pass[cv_pc_order[CV_PC_WAIT]].name,"pc_out"));
                    CHECK(!strcmp(cv_pass[cv_pc_order[CV_PC_COUNT-2u]].name,"pc_vcopy"));
                    CHECK(tt[(CV_PTABLE+128u)/4u]==(uint32_t)((uint64_t)(uintptr_t)g_work+CV_PC_VPREV_OFFSET));
                    CHECK(tt[(CV_PTABLE+32u)/4u]==(uint32_t)(((uint64_t)(uintptr_t)g_work+CV_PC_LG0_OFFSET)>>8));
                }
                CHECK(!strcmp(cv_pass[cv_mv_order[CV_MV_COUNT-2u]].name,"pc_vcopy"));
                finish(seq,0.f);
            }
            CHECK(seen>=1);
            (void)want;
            flags_have=0; flags_n=3;
        }
#endif
        zfg_mode=0;
    }
#endif
    {
        int r=lite_checks(tail,b,mid);
        if (r) return r;
        printf("canvas lite runtime: cv_addr layout, weights/code in the FlexibleMemory block, ring A and no retain_b, 720p passes\n");
    }
#if CV_PC
    {
        int r=pcl_checks(tail,b,mid);
        if (r) return r;
        printf("canvas pc-lite runtime: compact net-order pool, Y + CoCg history variants, cold set-up frame, no frame without vectors, ring, 720p\n");
    }
#endif
    canvas_close();
    CHECK(!cv_ctl);
    printf("canvas runtime: %u dispatches, %u DCB dwords; output, fence, busy, history, hitch, route and error gates passed\n",dispatched,n);
    return 0;
}
'''
    code=macro('PKT3')+pre+DESC[DESC.index('static inline void make_t_ex'):DESC.index('static inline void fill_pcopy8_table')]
    code+=macro('PASS_BARRIER')+macro('SET_PASS')+checks
    out=ROOT/'build/tests'
    out.mkdir(parents=True,exist_ok=True)
    src=out/'test_canvas_runtime.c'
    src.write_text(code,encoding='utf-8')
    llvm=Path(json.loads((ROOT/'config.json').read_text())['llvm_bin'])
    bc=out/'test_canvas_runtime.bc'
    subprocess.run([str(llvm/'clang.exe'),'--target=x86_64-pc-windows-msvc','-O0','-fno-builtin',
                    '-I',str(SRC),'-emit-llvm','-c',str(src),'-o',str(bc)],check=True)
    subprocess.run([str(llvm/'lli.exe'),'--dlopen=msvcrt.dll',str(bc)],check=True)

if __name__=='__main__':run()
