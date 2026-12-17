/* CPU runtime for canvas kernels lowered from gfx700 IR (see cpuir.py).
 * Buffers live in one pool exactly as on the console (same offsets, same
 * aliasing). Every access is bounds-checked against the descriptor size;
 * an out-of-range access is counted, loads return 0 and stores are dropped
 * like the hardware. LDS is poisoned with NaN before every workgroup.
 * Built without a C runtime: no headers, no libc. */
typedef unsigned int u32;
typedef unsigned short u16;
typedef unsigned char u8;
typedef unsigned long long u64;
#ifndef _WIN32
#define __declspec(x)
#define __stdcall
#endif

int _fltused = 0;
__declspec(dllexport) u8 *g_pool;
__declspec(dllexport) u64 g_pool_bytes;
__declspec(dllexport) u32 g_table[1024];
__declspec(dllexport) float norms[8192];
__declspec(dllexport) u64 g_oob, g_oob_first;   /* count, (base<<32)|offset of the first */
__declspec(dllexport) u64 g_loads, g_slds, g_nan_stores;

/* textures: id -> kind 0 u16 RGBA frame (unorm), 1 float RGBA surface, 2 FP16 RGBA, 3 R32F */
struct tex { void *p; u32 w, h, pitch, kind; };
static struct tex g_tex[16];
__declspec(dllexport) void rt_set_texture(u32 id, void *p, u32 w, u32 h, u32 pitch, u32 kind)
{ g_tex[id].p = p; g_tex[id].w = w; g_tex[id].h = h; g_tex[id].pitch = pitch; g_tex[id].kind = kind; }

static void oob(u32 base, u32 off)
{
    if (!g_oob) g_oob_first = ((u64)base << 32) | off;
    g_oob++;
}
static int ok(u32 base, u32 size, u32 off, u32 width)
{
    u64 end = (u64)off + width;
    if (end > size || (u64)base + end > g_pool_bytes) { oob(base, off); return 0; }
    return 1;
}
/* raw buffer: address = base + soffset + voffset; the whole access must lie in the descriptor */
__declspec(dllexport) u32 rt_ld16(u32 base, u32 size, u32 voff, u32 soff)
{
    u32 off = voff + soff; g_loads++;
    if (!ok(base, size, off, 2)) return 0;
    return *(u16 *)(g_pool + base + off);
}
__declspec(dllexport) u32 rt_ld32(u32 base, u32 size, u32 voff, u32 soff)
{
    u32 off = voff + soff; g_loads++;
    if (!ok(base, size, off, 4) || (off & 3)) return 0;
    return *(u32 *)(g_pool + base + off);
}
__declspec(dllexport) void rt_st16(u32 v, u32 base, u32 size, u32 voff, u32 soff)
{
    u32 off = voff + soff;
    if (!ok(base, size, off, 2)) return;
    *(u16 *)(g_pool + base + off) = (u16)v;
}
__declspec(dllexport) void rt_st32(u32 v, u32 base, u32 size, u32 voff, u32 soff)
{
    u32 off = voff + soff;
    if (!ok(base, size, off, 4) || (off & 3)) return;
    *(u32 *)(g_pool + base + off) = v;
}
/* bytes (F1q zidx: buffer_load_ubyte / buffer_store_byte) */
__declspec(dllexport) u32 rt_ld8(u32 base, u32 size, u32 voff, u32 soff)
{
    u32 off = voff + soff; g_loads++;
    if (!ok(base, size, off, 1)) return 0;
    return *(u8 *)(g_pool + base + off);
}
__declspec(dllexport) void rt_st8(u32 v, u32 base, u32 size, u32 voff, u32 soff)
{
    u32 off = voff + soff;
    if (!ok(base, size, off, 1)) return;
    *(u8 *)(g_pool + base + off) = (u8)v;
}
/* buffer atomic umax (lanes run one after another: plain read-modify-write), returns the old value */
__declspec(dllexport) u32 rt_atomax(u32 v, u32 base, u32 size, u32 voff, u32 soff)
{
    u32 off = voff + soff;
    if (!ok(base, size, off, 4) || (off & 3)) return 0;
    u32 *q = (u32 *)(g_pool + base + off), old = *q;
    if (v > old) *q = v;
    return old;
}
/* scalar buffer load: dword aligned (the hardware ignores the low two bits) */
__declspec(dllexport) u32 rt_sld(u32 base, u32 size, u32 off)
{
    g_slds++;
    if (off & 3) oob(base, off);
    off &= ~3u;
    if (!ok(base, size, off, 4)) return 0;
    return *(u32 *)(g_pool + base + off);
}

static float u16f(u16 v) { return (float)v * (1.0f / 65535.0f); }
static void fetch(u32 id, int x, int y, float *o)
{
    struct tex *t = &g_tex[id];
    if (!t->p || x < 0 || y < 0 || (u32)x >= t->w || (u32)y >= t->h) {
        oob(0xFFFF0000u | id, ((u32)y << 16) | ((u32)x & 0xFFFF));
        o[0] = o[1] = o[2] = o[3] = 0; return;
    }
    if (t->kind == 0) {
        u16 *p = (u16 *)t->p + ((u64)y * t->pitch + (u32)x) * 4;
        for (int i = 0; i < 4; i++) o[i] = u16f(p[i]);
    } else if (t->kind == 2) {      /* FP16 RGBA (pcnet logits) */
        __fp16 *p = (__fp16 *)t->p + ((u64)y * t->pitch + (u32)x) * 4;
        for (int i = 0; i < 4; i++) o[i] = (float)p[i];
    } else if (t->kind == 3) {      /* R32F (canvas_float_texture format 4: masktex, zero_weight): (r, 0, 0, 1) */
        o[0] = ((float *)t->p)[(u64)y * t->pitch + (u32)x];
        o[1] = o[2] = 0.0f; o[3] = 1.0f;
    } else {
        float *p = (float *)t->p + ((u64)y * t->pitch + (u32)x) * 4;
        for (int i = 0; i < 4; i++) o[i] = p[i];
    }
}
static float qnan_(void) { union { u32 u; float f; } x = { 0x7FC00000u }; return x.f; }
/* GCN IMAGE_LOAD/SAMPLE and LLVM @llvm.amdgcn.image.* pack enabled dmask channels contiguously from out[0];
 * channels >= popcount(dmask) are undef/poison (lowered to qNaN 0x7fc00000 by llc gfx700). */
__declspec(dllexport) void rt_img_load(u32 dmask, int x, int y, u32 id, float *out)
{
    float v[4]; fetch(id, x, y, v);
    int k = 0;
    for (int i = 0; i < 4; i++) if (dmask >> i & 1) out[k++] = v[i];
    while (k < 4) out[k++] = qnan_();
}
static float floorf_(float x) { float t = (float)(int)x; return t > x ? t - 1.0f : t; }
__declspec(dllexport) void rt_img_sample(u32 dmask, float u, float v, u32 id, float *out)
{
    struct tex *t = &g_tex[id];
    float x = u * (float)t->w - 0.5f, y = v * (float)t->h - 0.5f;
    float fx = floorf_(x), fy = floorf_(y);
    float ax = x - fx, ay = y - fy;
    int x0 = (int)fx, y0 = (int)fy;
    float s[4][4];
    for (int k = 0; k < 4; k++) {
        int xx = x0 + (k & 1), yy = y0 + (k >> 1);
        if (xx < 0) xx = 0; if (yy < 0) yy = 0;
        if ((u32)xx >= t->w) xx = (int)t->w - 1; if ((u32)yy >= t->h) yy = (int)t->h - 1;
        fetch(id, xx, yy, s[k]);
    }
    int n = 0;
    for (int i = 0; i < 4; i++) if (dmask >> i & 1) {
        float a = s[0][i] + (s[1][i] - s[0][i]) * ax, b = s[2][i] + (s[3][i] - s[2][i]) * ax;
        out[n++] = a + (b - a) * ay;
    }
    while (n < 4) out[n++] = qnan_();
}
__declspec(dllexport) void rt_img_store(float a, float b, float c, float d, u32 dmask, int x, int y, u32 id)
{
    struct tex *t = &g_tex[id];
    if (!t->p || t->kind != 1 || x < 0 || y < 0 || (u32)x >= t->w || (u32)y >= t->h) { oob(0xFFFF0000u | id, 0); return; }
    float *p = (float *)t->p + ((u64)y * t->pitch + (u32)x) * 4;
    float v[4] = {a, b, c, d};
    /* GCN UNORM8 image_store flushes NaN to 0.0 (black); mirror that and count it. */
    for (int i = 0; i < 4; i++) if (dmask >> i & 1) {
        if (v[i] != v[i]) { g_nan_stores++; p[i] = 0.0f; } else p[i] = v[i];
    }
}

/* exp2 for the lowered llvm.exp2.f32 (deterministic; old and new kernels share it) */
__declspec(dllexport) float exp2f(float x)
{
    if (x != x) return x;
    if (x > 128.0f) return 1.0f / 0.0f;
    if (x < -150.0f) return 0.0f;
    float fi = floorf_(x);
    float f = x - fi;
    int i = (int)fi;
    double r = 1.0, term = 1.0, lf = (double)f * 0.6931471805599453;
    for (int k = 1; k < 14; k++) { term *= lf / k; r += term; }
    double s = 1.0;
    if (i > 0) for (int k = 0; k < i; k++) s *= 2.0; else for (int k = 0; k < -i; k++) s *= 0.5;
    return (float)(r * s);
}
/* log2 for the lowered llvm.log2.f32 (pcnet lz): exponent + 2 atanh series in double, deterministic */
__declspec(dllexport) float log2f(float x)
{
    if (x != x || x < 0.0f) return 0.0f / 0.0f;
    if (x == 0.0f) return -1.0f / 0.0f;
    if (x > 3.4e38f) return x;
    union { float f; u32 u; } v = { x };
    int e = (int)((v.u >> 23) & 255u) - 127;
    if (e == -127) { v.f = x * 8388608.0f; e = (int)((v.u >> 23) & 255u) - 127 - 23; }
    v.u = (v.u & 0x007FFFFFu) | 0x3F800000u;          /* mantissa in [1, 2) */
    double m = v.f, t = (m - 1.0) / (m + 1.0), t2 = t * t, term = t, sum = 0.0;
    for (int k = 1; k < 40; k += 2) { sum += term / k; term *= t2; }
    return (float)((double)e + 2.0 * sum * 1.4426950408889634);
}
void *memset(void *d, int c, u64 n) { volatile u8 *p = d; while (n--) *p++ = (u8)c; return d; }
void *memcpy(void *d, const void *s, u64 n) { volatile u8 *p = d; const u8 *q = s; while (n--) *p++ = *q++; return d; }

/* ---- lanes: plain calls, or fibers when the kernel has barriers ---- */
typedef void (*kernel_t)(u32 *tbl, u32 gx, u32 gy, u32 tid);
typedef void *(__stdcall *ConvertThreadToFiber_t)(void *);
typedef int (__stdcall *ConvertFiberToThread_t)(void);
typedef void *(__stdcall *CreateFiber_t)(u64, void (__stdcall *)(void *), void *);
typedef void (__stdcall *SwitchToFiber_t)(void *);
typedef void (__stdcall *DeleteFiber_t)(void *);
#if !defined(_WIN32) && defined(__aarch64__)
struct a64_ctx { u64 r[22]; };
static struct a64_ctx g_a64_main, g_a64_fib[64], *g_a64_cur;
static u8 g_a64_stk[64][65536] __attribute__((aligned(16)));
static u32 g_a64_used;
__attribute__((naked)) static void a64_tramp(void)
{ __asm__ volatile("mov x0, x20\n\tbr x19\n"); }
__attribute__((naked, noinline)) void a64_ctx_sw(struct a64_ctx *from, struct a64_ctx *to)
{
    __asm__ volatile(
        "stp x19, x20, [x0, #0]\n\tstp x21, x22, [x0, #16]\n\t"
        "stp x23, x24, [x0, #32]\n\tstp x25, x26, [x0, #48]\n\t"
        "stp x27, x28, [x0, #64]\n\tstp x29, x30, [x0, #80]\n\t"
        "mov x9, sp\n\tstr x9, [x0, #96]\n\t"
        "stp d8, d9, [x0, #104]\n\tstp d10, d11, [x0, #120]\n\t"
        "stp d12, d13, [x0, #136]\n\tstp d14, d15, [x0, #152]\n\t"
        "ldp x19, x20, [x1, #0]\n\tldp x21, x22, [x1, #16]\n\t"
        "ldp x23, x24, [x1, #32]\n\tldp x25, x26, [x1, #48]\n\t"
        "ldp x27, x28, [x1, #64]\n\tldp x29, x30, [x1, #80]\n\t"
        "ldr x9, [x1, #96]\n\tmov sp, x9\n\t"
        "ldp d8, d9, [x1, #104]\n\tldp d10, d11, [x1, #120]\n\t"
        "ldp d12, d13, [x1, #136]\n\tldp d14, d15, [x1, #152]\n\t"
        "ret\n");
}
static void *a64_convert(void *p) { (void)p; g_a64_used = 0; g_a64_cur = &g_a64_main; return &g_a64_main; }
static int a64_back(void) { g_a64_used = 0; g_a64_cur = 0; return 1; }
static void *a64_create(u64 sz, void (*proc)(void *), void *arg)
{
    (void)sz;
    u32 i = g_a64_used++;
    struct a64_ctx *c = &g_a64_fib[i];
    memset(c, 0, sizeof(*c));
    c->r[0] = (u64)proc; c->r[1] = (u64)arg;
    c->r[11] = (u64)a64_tramp; c->r[12] = (u64)(g_a64_stk[i] + sizeof(g_a64_stk[i]) - 16);
    return c;
}
static void a64_switch(void *to) { struct a64_ctx *prev = g_a64_cur; g_a64_cur = (struct a64_ctx *)to; a64_ctx_sw(prev, g_a64_cur); }
static void a64_delete(void *f) { (void)f; }
static ConvertThreadToFiber_t pConvert = a64_convert; static ConvertFiberToThread_t pBack = a64_back;
static CreateFiber_t pCreate = a64_create; static SwitchToFiber_t pSwitch = a64_switch; static DeleteFiber_t pDelete = a64_delete;
#elif !defined(_WIN32) && defined(__x86_64__)
/* SysV x86-64: a context is its saved stack pointer; the stack holds mxcsr/x87 cw, r15..r12, rbx, rbp, return rip */
struct x64_ctx { u64 sp; };
static struct x64_ctx g_x64_main, g_x64_fib[64], *g_x64_cur;
static u8 g_x64_stk[64][65536] __attribute__((aligned(16)));
static u32 g_x64_used;
__attribute__((naked)) static void x64_tramp(void)
{ __asm__ volatile("mov %rbx, %rdi\n\tcall *%rbp\n\tud2\n"); }
__attribute__((naked, noinline)) void x64_ctx_sw(u64 *from_sp, u64 to_sp)
{
    __asm__ volatile(
        "push %rbp\n\tpush %rbx\n\tpush %r12\n\tpush %r13\n\tpush %r14\n\tpush %r15\n\t"
        "sub $8, %rsp\n\tstmxcsr (%rsp)\n\tfnstcw 4(%rsp)\n\t"
        "mov %rsp, (%rdi)\n\tmov %rsi, %rsp\n\t"
        "ldmxcsr (%rsp)\n\tfldcw 4(%rsp)\n\tadd $8, %rsp\n\t"
        "pop %r15\n\tpop %r14\n\tpop %r13\n\tpop %r12\n\tpop %rbx\n\tpop %rbp\n\t"
        "ret\n");
}
static void *x64_convert(void *p) { (void)p; g_x64_used = 0; g_x64_cur = &g_x64_main; return &g_x64_main; }
static int x64_back(void) { g_x64_used = 0; g_x64_cur = 0; return 1; }
static void *x64_create(u64 sz, void (*proc)(void *), void *arg)
{
    (void)sz;
    u32 i = g_x64_used++;
    u64 *top = (u64 *)(g_x64_stk[i] + sizeof(g_x64_stk[i]));
    u64 *s = top - 10;                       /* tramp at top - 3: rsp is 16-aligned at its call */
    u32 csr; u16 cw;
    __asm__ volatile("stmxcsr %0\n\tfnstcw %1" : "=m"(csr), "=m"(cw));
    s[0] = csr | ((u64)cw << 32);            /* the caller's mxcsr (rt_run's FTZ/DAZ), x87 control word */
    s[1] = s[2] = s[3] = s[4] = 0;           /* r15 r14 r13 r12 */
    s[5] = (u64)arg; s[6] = (u64)proc;       /* rbx rbp */
    s[7] = (u64)x64_tramp;
    g_x64_fib[i].sp = (u64)s;
    return &g_x64_fib[i];
}
static void x64_switch(void *to) { struct x64_ctx *prev = g_x64_cur; g_x64_cur = (struct x64_ctx *)to; x64_ctx_sw(&prev->sp, g_x64_cur->sp); }
static void x64_delete(void *f) { (void)f; }
static ConvertThreadToFiber_t pConvert = x64_convert; static ConvertFiberToThread_t pBack = x64_back;
static CreateFiber_t pCreate = x64_create; static SwitchToFiber_t pSwitch = x64_switch; static DeleteFiber_t pDelete = x64_delete;
#else
static ConvertThreadToFiber_t pConvert; static ConvertFiberToThread_t pBack;
static CreateFiber_t pCreate; static SwitchToFiber_t pSwitch; static DeleteFiber_t pDelete;
#endif
__declspec(dllexport) void rt_fiber_api(void *a, void *b, void *c, void *d, void *e)
{ pConvert = a; pBack = b; pCreate = c; pSwitch = d; pDelete = e; }

enum { RUN = 0, BARRIER = 1, DONE = 2 };
static void *g_main, *g_fiber[64];
static volatile int g_state[64];
static int g_lane;
static kernel_t g_kernel; static u32 g_gx, g_gy;
__declspec(dllexport) u64 g_barriers;
static void __stdcall lane_proc(void *arg)
{
    u32 tid = (u32)(u64)arg;
    for (;;) {
        g_kernel(g_table, g_gx, g_gy, tid);
        g_state[tid] = DONE;
        pSwitch(g_main);
    }
}
__declspec(dllexport) void rt_barrier(void)
{
    g_barriers++;
    if (!g_main) return;           /* plain mode: a barrier in a lane-by-lane run is an error */
    g_state[g_lane] = BARRIER;
    pSwitch(g_main);
}
/* ds_swizzle_b32 (bit-mask mode only: offset bit 15 clear; and / or / xor masks inside each 32-lane half): every lane
   of the wave must take part (fiber mode); a lane that reads a lane which did not reach the same swizzle, or a quad
   pattern, counts as out of bounds (fail closed) */
static u32 g_xchg[64], g_swz_n[64];
__declspec(dllexport) u32 rt_swizzle(u32 v, u32 pat)
{
    if (!g_main || (pat & 0x8000u)) { g_oob++; return 0; }
    int me = g_lane;
    g_xchg[me] = v;
    u32 n = ++g_swz_n[me];
    rt_barrier();
    u32 j = (u32)me & 31u, src = ((u32)me & 32u) | ((((j & (pat & 31u)) | ((pat >> 5) & 31u)) ^ ((pat >> 10) & 31u)) & 31u);
    u32 r = g_xchg[src];
    if (g_swz_n[src] != n) g_oob++;
    rt_barrier();
    return r;
}
#if defined(__aarch64__)
static u64 fpstate_save_ftz(void)
{
    u64 v; __asm__ volatile("mrs %0, fpcr" : "=r"(v));
    u64 n = (v & ~(3ull << 22)) | (1ull << 24);   /* FZ + round to nearest: gfx700 FLOAT_MODE 0xc0 */
    __asm__ volatile("msr fpcr, %0" :: "r"(n));
    return v;
}
static void fpstate_restore(u64 v) { __asm__ volatile("msr fpcr, %0" :: "r"(v)); }
#else
static u64 fpstate_save_ftz(void)
{
    u32 v; __asm__ volatile("stmxcsr %0" : "=m"(v));
    u32 n = (v & ~0x6000u) | 0x8040u;             /* FTZ + DAZ, round to nearest: gfx700 FLOAT_MODE 0xc0 */
    __asm__ volatile("ldmxcsr %0" : : "m"(n));
    return v;
}
static void fpstate_restore(u64 v) { u32 m = (u32)v; __asm__ volatile("ldmxcsr %0" : : "m"(m)); }
#endif

/* returns 0, or -1 when lanes disagree about a barrier */
__declspec(dllexport) int rt_run(kernel_t k, u32 ngx, u32 ngy, int fibers)
{
    u64 saved = fpstate_save_ftz();
    int status = 0;
    g_kernel = k;
    if (fibers) {
        g_main = pConvert(0);
        for (u32 i = 0; i < 64; i++) g_fiber[i] = pCreate(1 << 16, lane_proc, (void *)(u64)i);
    }
    u64 bar0 = g_barriers;
    for (u32 gy = 0; gy < ngy && !status; gy++)
        for (u32 gx = 0; gx < ngx && !status; gx++) {
            u32 nan = 0x7FC00001u;
            for (int i = 0; i < 8192; i++) ((u32 *)norms)[i] = nan;
            g_gx = gx; g_gy = gy;
            if (!fibers) {
                for (u32 t = 0; t < 64; t++) k(g_table, gx, gy, t);
                if (g_barriers != bar0) { status = -2; }
                continue;
            }
            for (int t = 0; t < 64; t++) g_state[t] = RUN;
            for (;;) {
                int running = 0, waiting = 0, done = 0;
                for (int t = 0; t < 64; t++) {
                    if (g_state[t] == RUN) { g_lane = t; pSwitch(g_fiber[t]); }
                }
                for (int t = 0; t < 64; t++) {
                    if (g_state[t] == BARRIER) waiting++;
                    else if (g_state[t] == DONE) done++;
                    else running++;
                }
                if (done == 64) break;
                if (running) { status = -1; break; }
                for (int t = 0; t < 64; t++) if (g_state[t] == BARRIER) g_state[t] = RUN;
            }
            if (status) break;
        }
    if (fibers) {
        /* fibers that never finished (status != 0) are abandoned with their stacks */
        for (u32 i = 0; i < 64; i++) if (!status) pDelete(g_fiber[i]);
        pBack(); g_main = 0;
    }
    fpstate_restore(saved);
    return status;
}
