// vctl (VCFG console control): one command per run, for automated test runs from the PC.
//
// Sent to the owner's GoldHEN BinLoader (port 9090) it executes inside the loader's host process (whereami showed:
// system process NPXS21002, not a process of its own). So it is as small and as passive as it can be: it takes ONE
// command from a fixed slot inside its own image (vc_slot, see below), resolves the system's own launch service
// functions with the dynamic linker syscalls, makes the call the command asks for, writes what happened to
// /data/bb_probe/vctl.txt and RETURNS
// from the entry point. No sockets, no threads, no loops, no memory taken, never the exit syscall (it would kill the
// host). A missing symbol or a refused call is written to the log and nothing is called.
//
// Commands (one line, single spaces, nothing after it; <req> = 8 hex digits chosen by the PC run that owns the call):
//   <req> probe                                resolve the exported names; calls nothing
//   <req> appid  CUSAxxxxx <rel>               the running app id (on the owner's firmware: of the big app, whatever
//                                              it is)
//   <req> kill   CUSAxxxxx <appid hex8> <rel>  close the app ONLY when the running app id is exactly the given one
//                                              (the id the same run got from its own launch): another app in front
//                                              is never closed
//   <req> launch CUSAxxxxx <userid> <rel>      start the title for that user (the id is in /data/vcfg_launcher.log)
// <rel> (8 hex digits): where the launch utility's own launch function lies after the exported
// sceSystemServiceLaunchApp, in bytes; 00000000 = use exported names only. The log ends with 'END <req>': the PC
// accepts only the answer with its own number.
//
// The command channel: the command travels INSIDE the payload. The 128-byte slot holds the marker
// "@VCTL-COMMAND-SLOT@" in the built binary; tools/vctl/build.ps1 checks the marker occurs exactly once and records
// its file offset next to the source's and the binary's sha256 (BUILD.sha256). The PC (ps4ctl.py) reads vctl.bin
// once, checks both hashes and the marker's offset in memory, writes the line and NUL padding over the slot of that
// copy and sends exactly those bytes. No file carries the command, so nobody with FTP access to /data/bb_probe can
// replace it, and nothing is left behind to fire in a later run. A slot that still holds the marker is refused.
//
// Safety (reviews of 2026-11-18). This code reads NO byte of system code and asks the kernel nothing about the
// library's memory: the only system calls are open/write/close of its own log file (5/4/6), getpid (20), the
// process path sysctl (202), and the dynamic linker's load (594) and name lookup (591) - the ones the first console
// run made. It reads no file.
// The two functions the library does not export (the launch utility's initializer and launch) are NOT searched for
// here. The VCFG launcher finds them in ITS OWN process, where it has always done so before every launch and where
// a mistake ends only our own app, checks the byte patterns there, and writes the distance from the exported
// function to /data/bb_probe/lnc_rel. It is the same library file on the same console, so the distance is the same
// in every process; the PC passes it here as <rel>. A refused initializer ends the run with nothing else called.
//
// No SDK, no libc, no relocations (the build asserts it), like whereami.c / creator.c in tools/physhm_creator.

#ifndef VC_HOST_TEST
typedef long int64_t;
typedef unsigned long uint64_t;
typedef long intptr_t;
typedef unsigned int uint32_t;
typedef int int32_t;
typedef unsigned long uintptr_t;
#endif

/* vctl core */
#ifdef VC_HOST_TEST
typedef struct {
    int64_t (*sys)(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err);
    /* the two calls that may go to an address computed from the launcher's distance: the test sees the address */
    int (*init)(void *fn);
    int (*launch)(void *fn, const char *title, void *blk);
} VcOps;
static const VcOps *g_vc_ops;
#define VC_SYS(n, a1, a2, a3, a4, a5, a6, errp)                                                                     \
    g_vc_ops->sys((n), (int64_t)(intptr_t)(a1), (int64_t)(intptr_t)(a2), (int64_t)(intptr_t)(a3),                   \
                  (int64_t)(intptr_t)(a4), (int64_t)(intptr_t)(a5), (int64_t)(intptr_t)(a6), (errp))
#define VC_CALL_INIT(fn) g_vc_ops->init(fn)
#define VC_CALL_LAUNCH(fn, title, blk) g_vc_ops->launch((fn), (title), (blk))
#else
#define VC_CALL_INIT(fn) ((VcInitFn)(fn))()
#define VC_CALL_LAUNCH(fn, title, blk) ((VcLaunchFn)(fn))((title), 0, (blk))
static int64_t vc_raw(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err);
#define VC_SYS(n, a1, a2, a3, a4, a5, a6, errp)                                                                     \
    vc_raw((n), (int64_t)(intptr_t)(a1), (int64_t)(intptr_t)(a2), (int64_t)(intptr_t)(a3),                          \
           (int64_t)(intptr_t)(a4), (int64_t)(intptr_t)(a5), (int64_t)(intptr_t)(a6), (errp))
#endif

#define VC_LOG "/data/bb_probe/vctl.txt"
#define VC_LIB "/system/common/lib/libSceSystemService.sprx"

/* The command slot: part of this payload's own image (.data, placed into the flat binary by raw.ld). The build
   records where the marker lies (tools/vctl/BUILD.sha256, 'slot'); the PC checks the marker is there and nowhere
   else, writes the command line and NUL padding over all 128 bytes of its in-memory copy and sends exactly those
   bytes. Read only through a volatile pointer: the marker is never folded into the code. */
#define VC_SLOT 128
__attribute__((used)) static char vc_slot[VC_SLOT] = "@VCTL-COMMAND-SLOT@";

typedef struct { int64_t fd; char line[256]; int n; } VcCtx;

static void vc_s(VcCtx *c, const char *s) { while (*s && c->n < 250) c->line[c->n++] = *s++; }
static void vc_d(VcCtx *c, int64_t v)
{
    char t[24];
    int k = 0;
    uint64_t u = v < 0 ? (uint64_t)(-v) : (uint64_t)v;
    if (v < 0) vc_s(c, "-");
    do { t[k++] = (char)('0' + (int)(u % 10u)); u /= 10u; } while (u && k < 22);
    while (k > 0 && c->n < 250) c->line[c->n++] = t[--k];
}
static void vc_x(VcCtx *c, uint64_t u)
{
    vc_s(c, "0x");
    for (int sh = 28; sh >= 0; sh -= 4) {
        int d = (int)((u >> sh) & 15u);
        if (c->n < 250) c->line[c->n++] = (char)(d < 10 ? '0' + d : 'a' + d - 10);
    }
}
static void vc_end(VcCtx *c)
{
    int e = 0;
    c->line[c->n++] = '\n';
    if (c->fd >= 0) VC_SYS(4, c->fd, c->line, c->n, 0, 0, 0, &e);
    c->n = 0;
}
static int vc_eq(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }
/* does a start with p */
static int vc_pre(const char *a, const char *p) { while (*p && *a == *p) { a++; p++; } return *p == 0; }
/* a title id the launch service may be asked about: CUSA and five digits, nothing else */
static int vc_title_ok(const char *t)
{
    if (t[0] != 'C' || t[1] != 'U' || t[2] != 'S' || t[3] != 'A') return 0;
    for (int i = 4; i < 9; i++) if (t[i] < '0' || t[i] > '9') return 0;
    return t[9] == 0;
}
/* exactly eight lower-case hex digits (a request number, an app id); the value goes to *out */
static int vc_hex8(const char *t, uint32_t *out)
{
    uint32_t v = 0;
    for (int i = 0; i < 8; i++) {
        char ch = t[i];
        int d = (ch >= '0' && ch <= '9') ? ch - '0' : (ch >= 'a' && ch <= 'f') ? ch - 'a' + 10 : -1;
        if (d < 0) return 0;
        v = (v << 4) | (uint32_t)d;
    }
    if (t[8] != 0) return 0;
    *out = v;
    return 1;
}

/* A distance the launcher can have measured: its search accepts a near call at +0x28..+0x58 of the exported function
   with a displacement between 0x800 and 0x3000, and functions of the library start on 16-byte boundaries. */
static int vc_rel_ok(uint32_t rel) { return rel > 0x82du && rel < 0x305du && (rel & 15u) == 0; }

/* SceLncService takes a 24-byte packed parameter block (the launcher's working call, launcher/src/main.c) */
typedef struct __attribute__((packed)) {
    uint32_t size;
    int32_t user_id;
    uint32_t app_opt;
    uint64_t crash_report;
    uint32_t check_flag;
} VcLnc24;

typedef int (*VcInitFn)(void);
typedef int (*VcLaunchFn)(const char *, const char **, void *);
typedef int (*VcAppIdFn)(const char *);
typedef int (*VcKillFn)(int);
typedef int (*VcBigAppFn)(void);                 /* sceSystemServiceGetAppIdOfBigApp: the running game's app id */
typedef int (*VcSysKillFn)(int, int, int, int);  /* sceSystemServiceKillApp(app id, -1, 0, 0) */

#ifdef VC_HOST_TEST
static int vc_main(const VcOps *o)
{
    g_vc_ops = o;
#else
static int vc_main(void)
{
#endif
    VcCtx cx;
    VcCtx *c = &cx;
    int e = 0;
    char cmd[VC_SLOT];
    char *tok[5];
    const char *req = "-", *verb = "", *title = "", *arg = "";
    int nt = 1, bad = 0, unset = 0;
    int64_t n = 0;

    c->fd = VC_SYS(5, VC_LOG, 0x601, 0666, 0, 0, 0, &e);   /* O_WRONLY|O_CREAT|O_TRUNC */
    c->n = 0;
    vc_s(c, "vctl pid "); vc_d(c, VC_SYS(20, 0, 0, 0, 0, 0, 0, &e)); vc_end(c);
    {   /* which process the loader ran this in: sysctl kern.proc.pathname.-1 (as whereami) */
        int mib[4];
        char path[512];
        uint64_t len = sizeof(path);
        mib[0] = 1; mib[1] = 14; mib[2] = 12; mib[3] = -1;
        int64_t pr = VC_SYS(202, mib, 4, path, &len, 0, 0, &e);
        if (pr == 0 && len > 1 && len <= sizeof(path)) { path[len - 1] = 0; vc_s(c, "path "); vc_s(c, path); vc_end(c); }
        else { vc_s(c, "path unavailable"); vc_end(c); }
    }

    /* the command: from this payload's own slot (no file, no shared channel), copied once, then the WHOLE slot is
       checked: a NUL within the 128 bytes and only NULs after it; the line: printable fields divided by single
       spaces, at most five, nothing after the line end */
    {
        const volatile char *sl = vc_slot;
        for (int k = 0; k < VC_SLOT; k++) cmd[k] = sl[k];
        while (n < VC_SLOT && cmd[n]) n++;
        if (n >= VC_SLOT) { bad = 1; n = 0; }                   /* no line end in the slot: not a command */
        else for (int64_t k = n; k < VC_SLOT; k++) if (cmd[k]) bad = 1;
        if (cmd[0] == '@' && vc_pre(cmd + 1, "VCTL-COMMAND-SLOT@")) unset = 1;   /* the PC never filled it */
        cmd[n] = 0;
        tok[0] = cmd; tok[1] = tok[2] = tok[3] = tok[4] = cmd + n;
        int64_t i = 0;
        for (; i < n; i++) {
            char ch = cmd[i];
            if (ch == '\n' || (ch == '\r' && i + 1 < n && cmd[i + 1] == '\n')) break;
            if (ch == ' ') {
                cmd[i] = 0;
                if (nt < 5) tok[nt] = cmd + i + 1;
                nt++;
            } else if (ch < 0x21 || ch > 0x7e) bad = 1;
        }
        if (i < n) {
            int64_t after = i + (cmd[i] == '\r' ? 2 : 1);
            cmd[i] = 0;
            if (after != n) bad = 1;
        }
        if (nt > 5) bad = 1;
        for (int k = 0; k < nt && k < 5; k++) if (!*tok[k]) bad = 1;
    }
    uint32_t reqv = 0, want_id = 0, rel = 0;
    if (!bad && vc_hex8(tok[0], &reqv)) req = tok[0]; else bad = 1;
    if (!bad && nt >= 2) verb = tok[1];
    if (!bad && nt >= 3) title = tok[2];
    if (!bad && nt >= 4) arg = tok[3];
    vc_s(c, "req "); vc_s(c, req); vc_s(c, " command '"); vc_s(c, verb); vc_s(c, "' title '"); vc_s(c, title); vc_s(c, "'");
    vc_end(c);
    int is_probe = vc_eq(verb, "probe") && nt == 2, is_appid = vc_eq(verb, "appid") && nt == 4;
    int is_kill = vc_eq(verb, "kill") && nt == 5, is_launch = vc_eq(verb, "launch") && nt == 5;
    if (unset) {
        vc_s(c, "RESULT VCTL-REFUSED no command in this payload, nothing called"); vc_end(c);
        goto done;
    }
    if (bad || (!is_probe && !is_appid && !is_kill && !is_launch)) {
        vc_s(c, "RESULT VCTL-REFUSED not a whole known command, nothing called"); vc_end(c);
        goto done;
    }
    if (!is_probe && !vc_title_ok(title)) {
        vc_s(c, "RESULT VCTL-REFUSED bad title id, nothing called"); vc_end(c);
        goto done;
    }
    /* the last field of every command but probe: the distance measured by the launcher, or 00000000 */
    if (!is_probe && (!vc_hex8(tok[nt - 1], &rel) || (rel && !vc_rel_ok(rel)))) {
        vc_s(c, "RESULT VCTL-REFUSED the distance is not one the launcher can have measured, nothing called"); vc_end(c);
        goto done;
    }
    if (is_kill && (!vc_hex8(arg, &want_id) || (int32_t)want_id <= 0)) {
        vc_s(c, "RESULT VCTL-REFUSED kill needs the app id of the run's own launch, nothing called"); vc_end(c);
        goto done;
    }
    int32_t uid = 0;
    if (is_launch) {
        int64_t v = 0;
        int digits = 0;
        const char *p = arg;
        for (; *p >= '0' && *p <= '9' && digits < 10; p++, digits++) v = v * 10 + (*p - '0');
        if (!digits || *p || v <= 0 || v > 0x7fffffffLL) {
            vc_s(c, "RESULT VCTL-REFUSED launch needs a user id, nothing called"); vc_end(c);
            goto done;
        }
        uid = (int32_t)v;
    }

    /* the system's launch service library: a handle from the dynamic linker (594), then its functions by name (591) */
    int handle = -1;
    int64_t r = VC_SYS(594, VC_LIB, 0, &handle, 0, 0, 0, &e);
    vc_s(c, "module load -> "); vc_d(c, r); vc_s(c, " errno "); vc_d(c, e); vc_s(c, " handle "); vc_d(c, handle); vc_end(c);
    if (r != 0 || handle < 0) {
        vc_s(c, "RESULT VCTL-NOLIB the launch service library is not available here, nothing called"); vc_end(c);
        goto done;
    }
    void *p_init = 0, *p_launch = 0, *p_appid = 0, *p_kill = 0;
    /* the sceLncUtil* names are asked from this library only: no second library is loaded into the host process
       (the owner's firmware has no separate launch utility library, and a load is never undone here) */
    int hl = handle;
    int64_t r1 = VC_SYS(591, hl, "sceLncUtilInitialize", &p_init, 0, 0, 0, &e);
    int64_t r2 = VC_SYS(591, hl, "sceLncUtilLaunchApp", &p_launch, 0, 0, 0, &e);
    int64_t r3 = VC_SYS(591, hl, "sceLncUtilGetAppId", &p_appid, 0, 0, 0, &e);
    int64_t r4 = VC_SYS(591, hl, "sceLncUtilKillApp", &p_kill, 0, 0, 0, &e);
    /* the library exports the sceSystemService* names; the sceLncUtil* ones are internal on the owner's firmware
       (the first probe on the console found none of them) */
    void *p_sl = 0, *p_big = 0, *p_sk = 0;
    if (VC_SYS(591, handle, "sceSystemServiceLaunchApp", &p_sl, 0, 0, 0, &e) != 0) p_sl = 0;
    if (VC_SYS(591, handle, "sceSystemServiceGetAppIdOfBigApp", &p_big, 0, 0, 0, &e) != 0) p_big = 0;
    if (VC_SYS(591, handle, "sceSystemServiceKillApp", &p_sk, 0, 0, 0, &e) != 0) p_sk = 0;
    if (r1 != 0) p_init = 0;
    if (r2 != 0) p_launch = 0;
    /* The launch utility's initializer and launch are not exported, and without the initializer the service answers
       0x80940001 (the second console step). They are not looked for here: the launcher measured, in its own process,
       how far its launch function lies after the exported one (the initializer sits 0x20 bytes before it), and the
       command carries that distance. Only arithmetic on the exported function's address; nothing is read. */
    int derived = 0;
    if (!is_probe && rel && p_sl && (!p_launch || !p_init)) {
        uintptr_t lu = (uintptr_t)p_sl + (uintptr_t)rel;
        if (!p_launch) p_launch = (void *)lu;
        if (!p_init) p_init = (void *)(lu - 0x20);
        derived = 1;
    }
    vc_s(c, "unexported functions by the launcher's distance: ");
    if (derived) { vc_s(c, "taken, +"); vc_x(c, rel); } else vc_s(c, is_probe ? "not used by probe" : "not used");
    vc_end(c);
    if (r3 != 0) p_appid = 0;
    if (r4 != 0) p_kill = 0;
    vc_s(c, "symbols: init "); vc_s(c, p_init ? "yes" : "no"); vc_s(c, ", launch "); vc_s(c, p_launch ? "yes" : "no");
    vc_s(c, ", appid "); vc_s(c, p_appid ? "yes" : "no"); vc_s(c, ", kill "); vc_s(c, p_kill ? "yes" : "no"); vc_end(c);
    vc_s(c, "symbols: sys launch "); vc_s(c, p_sl ? "yes" : "no"); vc_s(c, ", big app id "); vc_s(c, p_big ? "yes" : "no");
    vc_s(c, ", sys kill "); vc_s(c, p_sk ? "yes" : "no"); vc_end(c);
    if (is_probe) {
        vc_s(c, p_sl && p_big && p_sk ? "RESULT VCTL-PROBE-OK" : "RESULT VCTL-PROBE-MISSING");
        vc_s(c, " (names resolved only: no memory of the system read, nothing called)"); vc_end(c);
        goto done;
    }
    if (p_init) {
        int ir = VC_CALL_INIT(p_init);
        vc_s(c, "sceLncUtilInitialize -> "); vc_x(c, (uint32_t)ir); vc_end(c);
        if (ir != 0) {
            vc_s(c, "RESULT VCTL-INIT-REFUSED the launch service client did not start, nothing else called"); vc_end(c);
            goto done;
        }
    }
    if (is_appid || is_kill) {
        if (!p_appid && !p_big) { vc_s(c, "RESULT VCTL-NOSYM app id function, nothing called"); vc_end(c); goto done; }
        int id;
        if (p_appid) { id = ((VcAppIdFn)p_appid)(title); vc_s(c, "sceLncUtilGetAppId -> "); }
        else { id = ((VcBigAppFn)p_big)(); vc_s(c, "sceSystemServiceGetAppIdOfBigApp -> "); }
        vc_x(c, (uint32_t)id); vc_end(c);
        if (is_appid) { vc_s(c, "RESULT VCTL-APPID "); vc_x(c, (uint32_t)id); vc_end(c); goto done; }
        if (id <= 0) { vc_s(c, "RESULT VCTL-NOTRUNNING the title has no running app, nothing closed"); vc_end(c); goto done; }
        if ((uint32_t)id != want_id) {
            vc_s(c, "RESULT VCTL-KILL-REFUSED the running app is not the one this run started, nothing closed"); vc_end(c);
            goto done;
        }
        if (!p_kill && !p_sk) { vc_s(c, "RESULT VCTL-NOSYM kill function, nothing called"); vc_end(c); goto done; }
        int kr;
        if (p_kill) { kr = ((VcKillFn)p_kill)(id); vc_s(c, "sceLncUtilKillApp -> "); }
        else { kr = ((VcSysKillFn)p_sk)(id, -1, 0, 0); vc_s(c, "sceSystemServiceKillApp -> "); }
        vc_x(c, (uint32_t)kr); vc_end(c);
        vc_s(c, kr == 0 ? "RESULT VCTL-KILLED" : "RESULT VCTL-KILL-REFUSED"); vc_end(c);
        goto done;
    }
    /* launch */
    if (!p_launch && !p_sl) { vc_s(c, "RESULT VCTL-NOSYM launch function, nothing called"); vc_end(c); goto done; }
    {
        VcLnc24 p;
        p.size = sizeof(p); p.user_id = uid; p.app_opt = 0; p.crash_report = 0; p.check_flag = 0;
        int lr;
        if (p_launch) { lr = VC_CALL_LAUNCH(p_launch, title, &p); vc_s(c, "sceLncUtilLaunchApp -> "); }
        else { lr = VC_CALL_LAUNCH(p_sl, title, &p); vc_s(c, "sceSystemServiceLaunchApp -> "); }
        vc_x(c, (uint32_t)lr); vc_end(c);
        /* a started app answers with its app id: the run keeps it and gives it back to kill */
        vc_s(c, lr > 0 ? "RESULT VCTL-LAUNCHED " : "RESULT VCTL-LAUNCH-REFUSED "); vc_x(c, (uint32_t)lr); vc_end(c);
    }
done:
    vc_s(c, "END "); vc_s(c, req); vc_end(c);
    if (c->fd >= 0) VC_SYS(6, c->fd, 0, 0, 0, 0, 0, &e);
    return 0;
}
/* end vctl core */

#ifndef VC_HOST_TEST
// Raw FreeBSD amd64 syscall: rax = number, rdi rsi rdx r10 r8 r9; carry set -> rax = errno.
static int64_t vc_raw(int64_t n, int64_t a1, int64_t a2, int64_t a3, int64_t a4, int64_t a5, int64_t a6, int *err)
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

// Entry from the loader. The stack is realigned to 16 bytes here: the system library functions called below use
// aligned SSE stores, and how the loader calls the entry is not ours to assume. It RETURNS, never the exit syscall.
__attribute__((used, force_align_arg_pointer, section(".text.start"))) void _start(void)
{
    (void)vc_main();
}
#endif
