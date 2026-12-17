// whereami (VCFG stage B, step 0): the smallest own payload. Sent to a loader (the owner's already-installed GoldHEN
// BinLoader on port 9090, or any ELF loader), it answers one question before the creator is ever run: in what process
// does a .bin sent to that loader execute? It writes its own pid, its parent pid and - when an open sysctl works - its
// process path to /data/bb_probe/whereami.txt, then RETURNS from the entry point. It never calls the exit syscall: if
// the loader runs the .bin as a thread or a plain call inside its own process, exiting would kill that host, so a
// return is the only safe end. It creates no shared memory, maps nothing and waits for nothing.
//
// Reading the log (REPORT_PHYSHM.txt task 3): a pid that differs from any known system process, with a path like the
// loader's own eboot, means a separate process -> the creator may run its full flow (owner creates physhm-b.go). A pid
// that is a system process means the .bin runs inside a host -> do NOT run the long creator there; discuss first.
//
// No SDK, no libc, no relocations: like creator.c, production calls pc_raw directly (PcOps indirection is test-only),
// so the entry sits at file offset 0 of the raw .bin and the build asserts an empty .rela.dyn / no GOT.

#ifndef PC_HOST_TEST
typedef long int64_t;
typedef unsigned long uint64_t;
typedef long intptr_t;
#endif

/* whereami core */
#ifdef PC_HOST_TEST
typedef struct {
    int64_t (*sys)(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err);
} PcOps;
static const PcOps *g_pc_ops;
#define PC_SYS(n, a1, a2, a3, a4, a5, a6, errp)                                                                     \
    g_pc_ops->sys((n), (int64_t)(intptr_t)(a1), (int64_t)(intptr_t)(a2), (int64_t)(intptr_t)(a3),                   \
                  (int64_t)(intptr_t)(a4), (int64_t)(intptr_t)(a5), (int64_t)(intptr_t)(a6), (errp))
#else
static int64_t pc_raw(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err);
#define PC_SYS(n, a1, a2, a3, a4, a5, a6, errp)                                                                     \
    pc_raw((n), (int64_t)(intptr_t)(a1), (int64_t)(intptr_t)(a2), (int64_t)(intptr_t)(a3),                          \
           (int64_t)(intptr_t)(a4), (int64_t)(intptr_t)(a5), (int64_t)(intptr_t)(a6), (errp))
#endif

#define WH_PATH "/data/bb_probe/whereami.txt"

typedef struct {
    int64_t fd;
    char line[256];
    int n;
} WhCtx;

static void wh_s(WhCtx *c, const char *s) { while (*s && c->n < 250) c->line[c->n++] = *s++; }
static void wh_d(WhCtx *c, int64_t v)
{
    char t[24];
    int k = 0;
    uint64_t u = v < 0 ? (uint64_t)(-v) : (uint64_t)v;
    if (v < 0) wh_s(c, "-");
    do { t[k++] = (char)('0' + (int)(u % 10u)); u /= 10u; } while (u && k < 22);
    while (k > 0 && c->n < 250) c->line[c->n++] = t[--k];
}
static void wh_end(WhCtx *c)
{
    int e = 0;
    c->line[c->n++] = '\n';
    if (c->fd >= 0) PC_SYS(4, c->fd, c->line, c->n, 0, 0, 0, &e);
    c->n = 0;
}

#ifdef PC_HOST_TEST
static int wh_main(const PcOps *o)
{
    g_pc_ops = o;
#else
static int wh_main(void)
{
#endif
    WhCtx cx;
    WhCtx *c = &cx;
    int e = 0;
    c->fd = PC_SYS(5, WH_PATH, 0x601, 0666, 0, 0, 0, &e);   /* O_WRONLY|O_CREAT|O_TRUNC */
    c->n = 0;
    int64_t pid = PC_SYS(20, 0, 0, 0, 0, 0, 0, &e);
    int64_t ppid = PC_SYS(39, 0, 0, 0, 0, 0, 0, &e);
    wh_s(c, "whereami pid "); wh_d(c, pid); wh_s(c, " ppid "); wh_d(c, ppid); wh_end(c);

    /* best-effort process path: sysctl kern.proc.pathname.-1 (CTL_KERN=1, KERN_PROC=14, KERN_PROC_PATHNAME=12) */
    {
        int mib[4];
        char path[1024];
        uint64_t len = sizeof(path);
        mib[0] = 1; mib[1] = 14; mib[2] = 12; mib[3] = -1;
        int64_t r = PC_SYS(202, mib, 4, path, &len, 0, 0, &e);
        if (r == 0 && len > 1 && len <= sizeof(path)) { path[len - 1] = 0; wh_s(c, "path "); wh_s(c, path); wh_end(c); }
        else { wh_s(c, "path unavailable (sysctl -> "); wh_d(c, r); wh_s(c, " errno "); wh_d(c, e); wh_s(c, ")"); wh_end(c); }
    }
    wh_s(c, "RESULT WHEREAMI-OK (returned from entry, nothing taken)"); wh_end(c);
    if (c->fd >= 0) PC_SYS(6, c->fd, 0, 0, 0, 0, 0, &e);
    return 0;
}
/* end whereami core */

#ifndef PC_HOST_TEST
// Raw FreeBSD amd64 syscall: rax = number, rdi rsi rdx r10 r8 r9; carry set -> rax = errno.
static int64_t pc_raw(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err)
{
    int64_t rax = n, rdi = a1, rsi = a2, rdx = a3;
    register int64_t r10 __asm__("r10") = a4;
    register int64_t r8 __asm__("r8") = a5;
    register int64_t r9 __asm__("r9") = a6;
    unsigned char cf = 0;
    __asm__ __volatile__("syscall\n\tsetc %1"
                         : "+a"(rax), "=q"(cf), "+D"(rdi), "+S"(rsi), "+d"(rdx), "+r"(r10), "+r"(r8), "+r"(r9)
                         :
                         : "rcx", "r11", "memory", "cc");
    if (cf) { *err = (int)rax; return -1; }
    *err = 0;
    return rax;
}

// Entry from the loader. It RETURNS (ret): never the exit syscall, so a loader that runs this .bin as a thread or a
// call inside its own process is not killed. For a true standalone process, returning faults after the writes are
// done (no crt) - harmless.
__attribute__((used, section(".text.start"))) void _start(void)
{
    (void)wh_main();
}
#endif
