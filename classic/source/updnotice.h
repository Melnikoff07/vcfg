// updnotice.h - "VCFG update may be available - open the launcher": at most one small request per day, from the
// plugin's IO thread (main.c io_thread), never on a game thread. Included into main.c after debug_hooks.h
// (ph_syscall6 of physhm_probe.h: raw BSD syscalls, no new library import in the prx).
//
// What it does, once per game session at most, and only when every gate is open:
//   - the kill switch /data/bb_probe/upd_check holds "0" / "off" -> nothing (default: no file = on);
//   - the dev marker /data/bb_probe/dev_plugins exists (a PC push is active) -> nothing;
//   - /data/bb_probe/upd_notice.ini (written by the launcher: installed seq, host, port, path incl. the update.ini
//     override, check=0 for never-check / turned off / dev / no key) is missing, malformed or check=0 -> nothing;
//   - the game has run UN_MIN_RUN_US (3 min) and the last request is >= 24 h old (/data/bb_probe/upd_check.state,
//     written BEFORE the request, so a failure also waits a day);
// then GET <path>/manifest.json from <host>:<port> (IPv4) with a fixed request: no console id, no title, a fixed
// User-Agent; connect <= 2 s, read <= 2 s; a failure is one log line, nothing is retried this session. The answer is
// a HINT only: the signature is not checked here and nothing is installed (the launcher is the only installer, it
// verifies Ed25519 + SHA-256). Strictly parsed: HTTP 200 + Content-Length <= 16 KiB, no chunked / encoded body, the
// manifest's "seq" (digits) and "version" ([0-9A-Za-z._-]{1,31}) once each. seq above the installed one and not shown
// before -> one notice (vnotify VN_UPD, once per session); the shown seq is remembered in the state file.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>

#define UN_MAX_BODY     16384u
#define UN_MAX_RESP     (UN_MAX_BODY + 4096u)
#define UN_DAY_S        86400ull
#define UN_MIN_RUN_US   180000000ull   // the game has run 3 min (never during boot)
#define UN_CONNECT_MS   2000
#define UN_READ_MS      2000
#ifndef UN_SYSARG
#define UN_SYSARG long   // syscall argument type of ph_syscall6 (pointer-sized on the PS4; the host test widens it)
#endif
#ifndef UN_DIR
#define UN_DIR          "/data/bb_probe"
#endif

typedef struct {
    uint64_t seq;        // installed seq (launcher)
    char host[16];       // dotted IPv4
    int port;
    char path[64];       // "/vcfg/beta"
    int check;           // 0 = the launcher says no checks (never-check / off / dev / no key)
} un_cfg_t;

typedef struct {
    uint64_t last_t;     // unix time of the last request (0 = never)
    uint64_t shown_seq;  // the manifest seq the notice was shown for (0 = none)
} un_state_t;

enum { UN_GO = 0, UN_OFF_FLAG, UN_OFF_DEV, UN_OFF_CFG, UN_BOOT, UN_TOO_SOON };

/* ---- pure core (host-tested with the plugin part: tools/tests/test_updnotice.py) ---- */
static int un_u64(const char *s, size_t n, uint64_t *out)
{
    if (n == 0 || n > 20) return 0;
    uint64_t v = 0;
    for (size_t i = 0; i < n; i++) {
        if (s[i] < '0' || s[i] > '9') return 0;
        uint64_t d = (uint64_t)(s[i] - '0');
        if (v > (UINT64_MAX - d) / 10ull) return 0;
        v = v * 10ull + d;
    }
    *out = v;
    return 1;
}

// value of "key=" at a line start; 1 = found and copied whole (no truncation)
static int un_kv(const char *t, const char *key, char *out, size_t cap)
{
    size_t kl = strlen(key);
    for (const char *p = t; p && *p; ) {
        if (strncmp(p, key, kl) == 0 && p[kl] == '=') {
            const char *v = p + kl + 1;
            size_t n = 0;
            while (v[n] && v[n] != '\r' && v[n] != '\n') n++;
            if (n + 1 > cap) return 0;
            memcpy(out, v, n);
            out[n] = 0;
            return 1;
        }
        p = strchr(p, '\n');
        if (p) p++;
    }
    return 0;
}

static int un_ipv4(const char *h, uint8_t ip[4])
{
    int part = 0, nd = 0;
    unsigned v = 0;
    for (const char *p = h;; p++) {
        if (*p >= '0' && *p <= '9') {
            v = v * 10u + (unsigned)(*p - '0');
            if (++nd > 3 || v > 255u) return 0;
        } else if (*p == '.' || *p == 0) {
            if (nd == 0 || part > 3) return 0;
            ip[part++] = (uint8_t)v;
            v = 0; nd = 0;
            if (*p == 0) break;
        } else return 0;
    }
    return part == 4;
}

// launcher's upd_notice.ini -> cfg; 1 = usable
static int un_parse_cfg(const char *t, un_cfg_t *c)
{
    memset(c, 0, sizeof(*c));
    char v[80];
    uint8_t ip[4];
    uint64_t u = 0;
    if (!un_kv(t, "seq", v, sizeof(v)) || !un_u64(v, strlen(v), &c->seq) || c->seq == 0) return 0;
    if (!un_kv(t, "host", c->host, sizeof(c->host)) || !un_ipv4(c->host, ip)) return 0;
    if (!un_kv(t, "port", v, sizeof(v)) || !un_u64(v, strlen(v), &u) || u == 0 || u > 65535u) return 0;
    c->port = (int)u;
    if (!un_kv(t, "path", c->path, sizeof(c->path)) || c->path[0] != '/' || strlen(c->path) > 48) return 0;
    for (const char *p = c->path; *p; p++)
        if (!((*p >= '0' && *p <= '9') || (*p >= 'A' && *p <= 'Z') || (*p >= 'a' && *p <= 'z') ||
              *p == '/' || *p == '_' || *p == '-' || *p == '.')) return 0;
    if (strstr(c->path, "..")) return 0;
    if (!un_kv(t, "check", v, sizeof(v)) || (strcmp(v, "0") && strcmp(v, "1"))) return 0;
    c->check = v[0] == '1';
    return 1;
}

static void un_parse_state(const char *t, un_state_t *s)
{
    memset(s, 0, sizeof(*s));
    char v[32];
    if (!t) return;
    if (!un_kv(t, "last", v, sizeof(v)) || !un_u64(v, strlen(v), &s->last_t)) s->last_t = 0;
    if (!un_kv(t, "shown", v, sizeof(v)) || !un_u64(v, strlen(v), &s->shown_seq)) s->shown_seq = 0;
}

static size_t un_format_state(char *out, size_t cap, const un_state_t *s)
{
    int n = snprintf(out, cap, "last=%llu\nshown=%llu\n", (unsigned long long)s->last_t,
                     (unsigned long long)s->shown_seq);
    return (n > 0 && (size_t)n < cap) ? (size_t)n : 0;
}

// kill switch file text: "0" / "off" (any case, surrounding blanks) = off
static int un_flag_off(const char *t, size_t n)
{
    size_t a = 0;
    while (a < n && (t[a] == ' ' || t[a] == '\t' || t[a] == '\r' || t[a] == '\n')) a++;
    size_t b = a;
    while (b < n && t[b] != ' ' && t[b] != '\t' && t[b] != '\r' && t[b] != '\n') b++;
    if (b - a == 1 && t[a] == '0') return 1;
    if (b - a == 3 && (t[a] | 32) == 'o' && (t[a + 1] | 32) == 'f' && (t[a + 2] | 32) == 'f') return 1;
    return 0;
}

static int un_should_check(int kill_off, int dev_marker, int cfg_ok, const un_cfg_t *c, const un_state_t *st,
                           uint64_t now_unix, uint64_t run_us)
{
    if (kill_off) return UN_OFF_FLAG;
    if (dev_marker) return UN_OFF_DEV;
    if (!cfg_ok || !c->check) return UN_OFF_CFG;
    if (run_us < UN_MIN_RUN_US) return UN_BOOT;
    // a day since the last request; a last time far in the future (clock reset) does not block for ever
    if (st->last_t && now_unix < st->last_t + UN_DAY_S && st->last_t <= now_unix + UN_DAY_S) return UN_TOO_SOON;
    return UN_GO;
}

static size_t un_request(char *out, size_t cap, const un_cfg_t *c)
{
    int n = c->port == 80
        ? snprintf(out, cap, "GET %s/manifest.json HTTP/1.1\r\nHost: %s\r\nUser-Agent: VCFG\r\nConnection: close\r\n\r\n",
                   c->path, c->host)
        : snprintf(out, cap, "GET %s/manifest.json HTTP/1.1\r\nHost: %s:%d\r\nUser-Agent: VCFG\r\nConnection: close\r\n\r\n",
                   c->path, c->host, c->port);
    return (n > 0 && (size_t)n < cap) ? (size_t)n : 0;
}

static int un_ci_prefix(const char *s, const char *e, const char *p)
{
    size_t n = strlen(p);
    if ((size_t)(e - s) < n) return 0;
    for (size_t i = 0; i < n; i++) if ((s[i] | 32) != (p[i] | 32)) return 0;
    return 1;
}

// whole HTTP response -> body; 1 = "HTTP/1.x 200", one Content-Length == body length <= UN_MAX_BODY, no
// Transfer-Encoding / Content-Encoding, headers < 4 KiB
static int un_http_body(const char *r, size_t n, const char **body, size_t *blen)
{
    if (n < 16 || (memcmp(r, "HTTP/1.1 200", 12) && memcmp(r, "HTTP/1.0 200", 12))) return 0;
    const char *end = NULL;
    for (size_t i = 0; i + 3 < n && i < 4096; i++)
        if (r[i] == '\r' && r[i + 1] == '\n' && r[i + 2] == '\r' && r[i + 3] == '\n') { end = r + i; break; }
    if (!end) return 0;
    int ncl = 0;
    uint64_t cl = 0;
    for (const char *l = r; l < end; ) {
        const char *e = l;
        while (e < end && *e != '\r') e++;
        if (memchr(l, 0, (size_t)(e - l))) return 0;
        if (un_ci_prefix(l, e, "transfer-encoding:") || un_ci_prefix(l, e, "content-encoding:")) return 0;
        if (un_ci_prefix(l, e, "content-length:")) {
            const char *v = l + 15;
            while (v < e && *v == ' ') v++;
            const char *w = e;
            while (w > v && w[-1] == ' ') w--;
            if (++ncl > 1 || !un_u64(v, (size_t)(w - v), &cl)) return 0;
        }
        l = (e < end) ? e + 2 : end;
    }
    if (ncl != 1 || cl > UN_MAX_BODY) return 0;
    const char *b = end + 4;
    if ((uint64_t)(r + n - b) != cl) return 0;
    *body = b;
    *blen = (size_t)cl;
    return 1;
}

// the one occurrence of "key" followed by ':'; NULL when absent or repeated
static const char *un_json_key(const char *b, size_t n, const char *key)
{
    const char *hit = NULL;
    size_t kl = strlen(key);
    for (size_t i = 0; i + kl <= n; i++) {
        if (memcmp(b + i, key, kl) != 0) continue;
        size_t j = i + kl;
        while (j < n && (b[j] == ' ' || b[j] == '\t' || b[j] == '\r' || b[j] == '\n')) j++;
        if (j >= n || b[j] != ':') continue;
        if (hit) return NULL;
        j++;
        while (j < n && (b[j] == ' ' || b[j] == '\t' || b[j] == '\r' || b[j] == '\n')) j++;
        hit = b + j;
    }
    return hit;
}

// manifest body -> seq + version (a hint: the signature is the launcher's job). 1 = both found, well formed
static int un_parse_manifest(const char *b, size_t n, uint64_t *seq, char *ver, size_t vcap)
{
    if (!b || n == 0 || n > UN_MAX_BODY || memchr(b, 0, n) || vcap < 32) return 0;
    const char *s = un_json_key(b, n, "\"seq\"");
    if (!s) return 0;
    size_t d = 0;
    while (s + d < b + n && s[d] >= '0' && s[d] <= '9') d++;
    if (!d || s + d >= b + n || !(s[d] == ',' || s[d] == '}' || s[d] == ' ' || s[d] == '\r' || s[d] == '\n') ||
        (d > 1 && s[0] == '0') || !un_u64(s, d, seq) || *seq == 0)
        return 0;
    const char *v = un_json_key(b, n, "\"version\"");
    if (!v || *v != '"') return 0;
    v++;
    size_t k = 0;
    while (v + k < b + n && v[k] != '"') {
        char c = v[k];
        if (!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '.' || c == '_' || c == '-'))
            return 0;
        if (++k > 31) return 0;
    }
    if (k == 0 || v + k >= b + n) return 0;
    memcpy(ver, v, k);
    ver[k] = 0;
    return 1;
}

// 1 = say it: newer than the installed set and not said for this seq before
static int un_decide(uint64_t remote_seq, const un_cfg_t *c, const un_state_t *st)
{
    return remote_seq > c->seq && remote_seq != st->shown_seq;
}

/* ---- plugin part: IO thread only (host test: the syscalls and sceKernel* are shims) ---- */
static const char *un_path(const char *name)   // UN_DIR "/" name (one call at a time: IO thread only)
{
    static char p[128];
    snprintf(p, sizeof(p), "%s/%s", UN_DIR, name);
    return p;
}

static int un_read_file(const char *path, char *buf, size_t cap)   // -1 = absent; else bytes (NUL-terminated)
{
    int fd = sceKernelOpen(path, 0 /*O_RDONLY*/, 0);
    if (fd < 0) return -1;
    long n = (long)sceKernelRead(fd, buf, cap - 1);
    sceKernelClose(fd);
    if (n < 0) n = 0;
    buf[n] = 0;
    return (int)n;
}

static void un_write_file(const char *path, const char *buf, size_t n)
{
    int fd = sceKernelOpen(path, 0x601 /*O_WRONLY|O_CREAT|O_TRUNC*/, 0666);
    if (fd < 0) return;
    sceKernelWrite(fd, buf, n);
    sceKernelClose(fd);
}

static uint64_t un_unix_now(void)
{
    struct { int64_t sec, usec; } tv = { 0, 0 };
    int err = 0;
    if (ph_syscall6(116 /*gettimeofday*/, (UN_SYSARG)(uintptr_t)&tv, 0, 0, 0, 0, 0, &err) < 0 || tv.sec <= 0) return 0;
    return (uint64_t)tv.sec;
}

// one GET with raw syscalls (socket 97, fcntl 92, connect 98, poll 209, getsockopt 118, setsockopt 105, sendto 133,
// recvfrom 29, close 6): connect <= UN_CONNECT_MS, the whole answer <= UN_READ_MS. Returns bytes or -1 (why set).
static int un_fetch(const un_cfg_t *c, char *resp, size_t cap, char *why, int whyn)
{
    uint8_t ip[4];
    char req[192];
    size_t rl = un_request(req, sizeof(req), c);
    if (!un_ipv4(c->host, ip) || !rl) { snprintf(why, (size_t)whyn, "bad config"); return -1; }
    int err = 0, got = 0, rc = 0;
    long s = ph_syscall6(97, 2, 1, 0, 0, 0, 0, &err);
    if (s < 0) { snprintf(why, (size_t)whyn, "socket errno %d", err); return -1; }
    struct { uint8_t len, family; uint8_t port[2]; uint8_t addr[4]; uint8_t zero[8]; } sa;
    memset(&sa, 0, sizeof(sa));
    sa.len = 16; sa.family = 2;
    sa.port[0] = (uint8_t)(c->port >> 8); sa.port[1] = (uint8_t)c->port;
    memcpy(sa.addr, ip, 4);
    int one = 1;
    ph_syscall6(105, s, 0xffff, 0x0800 /*SO_NOSIGPIPE*/, (UN_SYSARG)(uintptr_t)&one, (long)sizeof(one), 0, &err);
    long fl = ph_syscall6(92, s, 3 /*F_GETFL*/, 0, 0, 0, 0, &err);
    if (fl < 0 || ph_syscall6(92, s, 4 /*F_SETFL*/, fl | 4 /*O_NONBLOCK*/, 0, 0, 0, &err) < 0) {
        snprintf(why, (size_t)whyn, "fcntl errno %d", err); rc = -1;
    }
    if (!rc) {
        long r = ph_syscall6(98, s, (UN_SYSARG)(uintptr_t)&sa, 16, 0, 0, 0, &err);
        if (r < 0 && err == 36 /*EINPROGRESS*/) {
            struct { int fd; short events, revents; } pfd = { (int)s, 4 /*POLLOUT*/, 0 };
            long pr = ph_syscall6(209, (UN_SYSARG)(uintptr_t)&pfd, 1, UN_CONNECT_MS, 0, 0, 0, &err);
            int soerr = 0, slen = (int)sizeof(soerr);
            if (pr <= 0) { snprintf(why, (size_t)whyn, "connect timeout (%ld errno %d)", pr, err); rc = -1; }
            else if (ph_syscall6(118, s, 0xffff, 0x1007, (UN_SYSARG)(uintptr_t)&soerr, (UN_SYSARG)(uintptr_t)&slen, 0, &err) < 0 || soerr) {
                snprintf(why, (size_t)whyn, "connect SO_ERROR %d", soerr); rc = -1;
            }
        } else if (r < 0) { snprintf(why, (size_t)whyn, "connect errno %d", err); rc = -1; }
    }
    for (size_t off = 0; !rc && off < rl;) {
        long w = ph_syscall6(133, s, (UN_SYSARG)(uintptr_t)(req + off), (long)(rl - off), 0x20000 /*MSG_NOSIGNAL*/, 0, 0, &err);
        if (w <= 0) { snprintf(why, (size_t)whyn, "send errno %d", err); rc = -1; }
        else off += (size_t)w;
    }
    uint64_t t_end = sceKernelGetProcessTime() + (uint64_t)UN_READ_MS * 1000ull;
    while (!rc) {
        uint64_t now = sceKernelGetProcessTime();
        if (now >= t_end) { snprintf(why, (size_t)whyn, "read timeout after %d bytes", got); rc = -1; break; }
        struct { int fd; short events, revents; } pfd = { (int)s, 1 /*POLLIN*/, 0 };
        long pr = ph_syscall6(209, (UN_SYSARG)(uintptr_t)&pfd, 1, (long)((t_end - now) / 1000ull) + 1, 0, 0, 0, &err);
        if (pr <= 0) { snprintf(why, (size_t)whyn, "read timeout after %d bytes", got); rc = -1; break; }
        if ((size_t)got >= cap) { snprintf(why, (size_t)whyn, "answer over %u bytes", (unsigned)cap); rc = -1; break; }
        long n = ph_syscall6(29, s, (UN_SYSARG)(uintptr_t)(resp + got), (long)(cap - (size_t)got), 0, 0, 0, &err);
        if (n == 0) break;   // the server closed: the answer is complete
        if (n < 0) { if (err == 35 /*EAGAIN*/ || err == 4 /*EINTR*/) continue; snprintf(why, (size_t)whyn, "recv errno %d", err); rc = -1; break; }
        got += (int)n;
        const char *bb; size_t bn;
        if (un_http_body(resp, (size_t)got, &bb, &bn)) break;   // complete by Content-Length: no wait for the close
    }
    ph_syscall6(6, s, 0, 0, 0, 0, 0, &err);
    return rc ? -1 : got;
}

// main.c io_thread, every pass; does work at most once per session
static int g_un_done = 0;
static void un_io_tick(uint64_t run_us)
{
    if (g_un_done || run_us < UN_MIN_RUN_US) return;
    g_un_done = 1;
    static char cfgb[512], stb[128], flb[32], resp[UN_MAX_RESP];
    int fln = un_read_file(un_path("upd_check"), flb, sizeof(flb));
    int kill_off = fln > 0 && un_flag_off(flb, (size_t)fln);
    int dev = un_read_file(un_path("dev_plugins"), flb, sizeof(flb)) >= 0;
    un_cfg_t c;
    int cfg_ok = un_read_file(un_path("upd_notice.ini"), cfgb, sizeof(cfgb)) > 0 && un_parse_cfg(cfgb, &c);
    if (!cfg_ok) memset(&c, 0, sizeof(c));
    un_state_t st;
    un_parse_state(un_read_file(un_path("upd_check.state"), stb, sizeof(stb)) > 0 ? stb : NULL, &st);
    uint64_t now = un_unix_now();
    int g = now ? un_should_check(kill_off, dev, cfg_ok, &c, &st, now, run_us) : UN_OFF_CFG;
    if (g != UN_GO) {
        lg("updnotice: no check (%s)\n", g == UN_OFF_FLAG ? "upd_check 0" : g == UN_OFF_DEV ? "dev_plugins" :
           g == UN_TOO_SOON ? "checked < 24 h ago" : "no launcher settings / check off");
        return;
    }
    st.last_t = now;   // counted before the request: a failure also waits a day
    char sb[64];
    size_t sn = un_format_state(sb, sizeof(sb), &st);
    if (sn) un_write_file(un_path("upd_check.state"), sb, sn);
    char why[64] = "";
    int n = un_fetch(&c, resp, sizeof(resp), why, (int)sizeof(why));
    const char *body = NULL;
    size_t bl = 0;
    uint64_t seq = 0;
    char ver[32] = "";
    if (n < 0 || !un_http_body(resp, (size_t)n, &body, &bl) || !un_parse_manifest(body, bl, &seq, ver, sizeof(ver))) {
        lg("updnotice: check failed (%s), not retried this session\n", n < 0 ? why : "bad answer");
        return;
    }
    if (!un_decide(seq, &c, &st)) {
        lg("updnotice: server seq %llu (%s), installed %llu, shown %llu: no notice\n", (unsigned long long)seq, ver,
           (unsigned long long)c.seq, (unsigned long long)st.shown_seq);
        return;
    }
    st.shown_seq = seq;
    sn = un_format_state(sb, sizeof(sb), &st);
    if (sn) un_write_file(un_path("upd_check.state"), sb, sn);
    vn_event_s(VN_UPD, ver);
    lg("updnotice: server seq %llu (%s) > installed %llu: notice queued (hint only, unsigned here)\n",
       (unsigned long long)seq, ver, (unsigned long long)c.seq);
}
