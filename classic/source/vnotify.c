// vnotify.c - see vnotify.h. English on-screen notifications; pure ASCII (UTF-8 safe truncation kept in vn_copy_utf8).
#include "vnotify.h"
#include <string.h>
#include <stdio.h>
#ifndef VN_HOST
#include "plugin_common.h"
static uint64_t vn_now(void) { return sceKernelGetProcessTime(); }
#else
uint64_t vn_now(void);
void vn_host_send(const char *text);
int vn_host_flag(char *b, int cap);
#endif

// ---------------------------------------------------------------------------------------------------------------
// pure part
_Static_assert(VN_KINDS <= 32, "vn_queue_t.once bitmask fits in uint32_t");

static const char *vn_reason_en(const char *s)
{
    if (!s || !s[0]) return "unsupported";
    if (strstr(s, "LOWMEM") || strstr(s, "DISPLAY MEM") || strstr(s, "WORK MEM") || strstr(s, "GPU MEM") ||
        strstr(s, "POOL") || strstr(s, "BUDGET"))
        return "low memory";
    if (strstr(s, "HDR") || strstr(s, "PQ") || strstr(s, "8874")) return "HDR PQ";
    if (strstr(s, "NEO")) return "PS4 Pro";
    if (strstr(s, "RES")) return "resolution";
    if (strstr(s, "FORMAT") || strstr(s, "FMT")) return "frame format";
    return "unsupported";
}

uint32_t vn_utf8_chars(const char *s)
{
    uint32_t n = 0;
    for (; *s; s++) n += ((unsigned char)*s & 0xC0u) != 0x80u;
    return n;
}

size_t vn_copy_utf8(char *dst, size_t cap, const char *src)
{
    if (!cap) return 0;
    size_t i = 0; uint32_t chars = 0;
    while (src[i] && i + 1 < cap) {
        unsigned char c = (unsigned char)src[i];
        size_t len = c < 0x80u ? 1u : (c & 0xE0u) == 0xC0u ? 2u : (c & 0xF0u) == 0xE0u ? 3u : (c & 0xF8u) == 0xF0u ? 4u : 1u;
        if (chars >= VN_MAX_CHARS || i + len + 1 > cap) break;
        size_t k = 1;
        while (k < len && ((unsigned char)src[i + k] & 0xC0u) == 0x80u) k++;
        if (k < len) break;                       // a broken sequence: stop before it
        memcpy(dst + i, src + i, len); i += len; chars++;
    }
    dst[i] = 0;
    return i;
}

static int vn_trylock(vn_queue_t *q) { return !__atomic_exchange_n(&q->lock, 1u, __ATOMIC_ACQUIRE); }
static void vn_unlock(vn_queue_t *q) { __atomic_store_n(&q->lock, 0u, __ATOMIC_RELEASE); }

int vn_q_push(vn_queue_t *q, uint32_t kind, const char *text, uint64_t now, uint64_t min_gap_us, int once)
{
    if (kind >= VN_KINDS || !text || !text[0]) return 0;
    if (!vn_trylock(q)) { __atomic_add_fetch(&q->lost, 1u, __ATOMIC_RELAXED); return 0; }   // never wait
    int ok = 0;
    char m[VN_LEN];
    vn_copy_utf8(m, sizeof(m), text);
    if (once && (q->once & (1u << kind))) goto out;
    if (min_gap_us && q->kind_t[kind] && now - q->kind_t[kind] < min_gap_us) goto out;
    if (!strcmp(m, q->last)) goto out;                                   // just sent
    for (uint32_t i = q->tail; i != q->head; i++) if (!strcmp(q->msg[i % VN_N], m)) goto out;   // already queued
    if (q->head - q->tail >= VN_N) { q->lost++; goto out; }
    memcpy(q->msg[q->head % VN_N], m, sizeof(m));
    q->kindq[q->head % VN_N] = (uint8_t)kind;
    q->head++;
    q->kind_t[kind] = now ? now : 1u;
    if (once) q->once |= 1u << kind;
    ok = 1;
out:
    vn_unlock(q);
    return ok;
}

int vn_q_pop(vn_queue_t *q, uint64_t now, char *out, size_t cap)
{
    if (now < q->next_ok) return 0;
    if (__atomic_load_n(&q->head, __ATOMIC_ACQUIRE) == q->tail) return 0;   // nothing (no lock on the idle path)
    if (!vn_trylock(q)) return 0;
    int ok = 0;
    if (q->head != q->tail) {
        const char *m = q->msg[q->tail % VN_N];
        vn_copy_utf8(out, cap, m);
        memcpy(q->last, m, sizeof(q->last));
        q->tail++; q->sent++;
        q->next_ok = now + VN_GAP_US;
        ok = 1;
    }
    vn_unlock(q);
    return ok;
}

uint32_t vn_q_purge(vn_queue_t *q, uint32_t mask)
{
    if (!vn_trylock(q)) return 0;
    uint32_t w = q->tail, n = 0;
    for (uint32_t r = q->tail; r != q->head; r++) {
        uint8_t k = q->kindq[r % VN_N];
        if (k < 32u && (mask & (1u << k))) { n++; q->once &= ~(1u << k); continue; }   /* N4: never said: may come again */
        if (w != r) { memcpy(q->msg[w % VN_N], q->msg[r % VN_N], VN_LEN); q->kindq[w % VN_N] = k; }
        w++;
    }
    q->head = w;
    vn_unlock(q);
    return n;
}

int vn_fg_kind(uint32_t k)
{
    return k == VN_CACHE || k == VN_SEARCH || k == VN_WALK_STUCK || k == VN_WALK_CHANGED || k == VN_CAND || k == VN_TRUST ||
           k == VN_NONE_CACHE;   /* N4: said at gv load, before the frame-120 decision */
}

size_t vn_format(char *out, size_t cap, uint32_t kind, uint32_t a, uint32_t b, const char *s)
{
    char t[VN_LEN];
    t[0] = 0;
    switch (kind) {
    case VN_INERT_LOWMEM:  snprintf(t, sizeof(t), "VCFG: FG off - low memory"); break;
    case VN_INERT_FORMAT:  snprintf(t, sizeof(t), "VCFG: FG off - unsupported frame format"); break;
    case VN_INERT_60:      snprintf(t, sizeof(t), "VCFG: FG off - already running at 60 fps"); break;
    case VN_INERT_RES:     snprintf(t, sizeof(t), "VCFG: FG off - unsupported resolution"); break;
    case VN_INERT_OTHER:   snprintf(t, sizeof(t), "VCFG: FG off (%.40s)", s ? s : "?"); break;
    case VN_CACHE:         snprintf(t, sizeof(t), "VCFG: cached vectors - verifying..."); break;
    case VN_SEARCH:        snprintf(t, sizeof(t), "VCFG: searching for motion vectors..."); break;
    case VN_WALK_STUCK:    snprintf(t, sizeof(t), "VCFG: scanner budget tight - frame incomplete"); break;
    case VN_WALK_CHANGED:  snprintf(t, sizeof(t), "VCFG: scanner retrying - frame layout changing"); break;
    case VN_CAND:          snprintf(t, sizeof(t), "VCFG: testing candidate %ux%u", a, b); break;
    case VN_TRUST:         snprintf(t, sizeof(t), "VCFG: FOUND vectors - enabling"); break;
    case VN_CONF:          snprintf(t, sizeof(t), "VCFG: vectors confirmed and saved"); break;
    case VN_LOST:          snprintf(t, sizeof(t), "VCFG: vectors lost - using optical flow"); break;
    case VN_NONE_TIME:     snprintf(t, sizeof(t), "VCFG: no vectors found in %u min", a); break;
    case VN_NONE_CPU:      snprintf(t, sizeof(t), "VCFG: no vectors found - scanner CPU limit reached"); break;
    case VN_NONE_DEC:      snprintf(t, sizeof(t), "VCFG: no vectors found - no candidate matched"); break;
    case VN_NONE_OFF:      snprintf(t, sizeof(t), "VCFG: vectors disabled - validation failed"); break;
    case VN_NONE_CACHE:    snprintf(t, sizeof(t), "VCFG: skipping search - none found previously"); break;
    case VN_LADDER_CV_GAME:
        snprintf(t, sizeof(t), a ? "VCFG: canvas (lite) active in game memory"
                                 : "VCFG: canvas active in game memory");
        break;
    case VN_LADDER_CV_POOL:
        // b = the memory check said tight (main.c g_mem_tight, the 'tight N' of 'canvas memory at frame'): a ready pool
        // takes the canvas first whatever the game memory, so the pool alone says nothing about tight (betafix A)
        snprintf(t, sizeof(t), a == 10u ? "VCFG: 10-bit canvas active via external pool"
                               : b ? "VCFG: game memory tight - canvas via external pool"
                                   : "VCFG: canvas active via external pool");
        break;
    case VN_LADDER_CV_10BIT:
        snprintf(t, sizeof(t), "VCFG: 10-bit format (0x88000000) - canvas enabled");
        break;
    case VN_LADDER_CLASSIC:
        if (s && strstr(s, "PLUGIN_LOAD")) {
            snprintf(t, sizeof(t), a ? "VCFG: classic 2.36 active (saved from last run)"
                                     : "VCFG: classic 2.36 active");
        } else if (s && (strstr(s, "LOWMEM") || strstr(s, "DISPLAY MEM") || strstr(s, "WORK MEM") ||
                         strstr(s, "GPU MEM") || strstr(s, "POOL") || strstr(s, "BUDGET"))) {
            if (a > 0u) snprintf(t, sizeof(t), "VCFG: canvas short %u.%u MB - classic next launch", a / 10u, a % 10u);
            else snprintf(t, sizeof(t), "VCFG: canvas low memory - classic next launch");
        } else if ((s && (strstr(s, "HDR") || strstr(s, "PQ"))) || b == 0x88740000u) {
            snprintf(t, sizeof(t), "VCFG: HDR PQ (0x%08x) - classic next launch", b ? b : 0x88740000u);
        } else if (s && strstr(s, "GPU BUSY")) {   // GOVBUSY3: the canvas could not generate (busy-skip rule)
            snprintf(t, sizeof(t), "VCFG: GPU too busy - classic 2.36 next launch");
        } else if (s && strstr(s, "NEO")) {
            snprintf(t, sizeof(t), "VCFG: PS4 Pro - classic next launch");
        } else if (s && strstr(s, "RES") && a > 0u && b > 0u) {
            snprintf(t, sizeof(t), "VCFG: %ux%u - classic next launch", a, b);
        } else if (s && (strstr(s, "FORMAT") || strstr(s, "FMT"))) {
            snprintf(t, sizeof(t), "VCFG: format 0x%08x - classic next launch", b);
        } else {
            snprintf(t, sizeof(t), "VCFG: canvas off (%s) - classic next launch", vn_reason_en(s));
        }
        break;
    case VN_LADDER_NATIVE_60:   // a = 1: late60 armed for this launch (main.c ladder_finish_frame120)
        snprintf(t, sizeof(t), a ? "VCFG: already 60 fps - FG starts if it drops to 30" : "VCFG: already 60 fps - FG not needed");
        break;
    case VN_LADDER_SCAN_ONLY:
        // "... RESTART": this launch learned that the next one must reserve display memory before the game's arenas
        // (scanout-<title>.early written). The player can act on it; "native, scanning vectors" told him nothing and
        // nobody in open beta 14 started such a title a second time (4 titles, 2026-11-18).
        if (s && strstr(s, "RESTART")) {
            snprintf(t, sizeof(t), "VCFG: low memory - restart the game to retry FG");
        } else if (s && (strstr(s, "LOWMEM") || strstr(s, "DISPLAY MEM") || strstr(s, "WORK MEM") ||
                  strstr(s, "GPU MEM") || strstr(s, "POOL") || strstr(s, "BUDGET")) && a > 0u) {
            snprintf(t, sizeof(t), "VCFG: low memory (-%u.%u MB) - native, scanning vectors", a / 10u, a % 10u);
        } else if ((s && (strstr(s, "HDR") || strstr(s, "PQ"))) || b == 0x88740000u) {
            snprintf(t, sizeof(t), "VCFG: HDR PQ (0x%08x) - FG off, scanning vectors", b ? b : 0x88740000u);
        } else if (s && strstr(s, "RES") && a > 0u && b > 0u) {
            snprintf(t, sizeof(t), "VCFG: %ux%u - FG off, scanning vectors", a, b);
        } else if (s && (strstr(s, "FORMAT") || strstr(s, "FMT")) && b > 0u) {
            snprintf(t, sizeof(t), "VCFG: format 0x%08x - FG off, scanning vectors", b);
        } else {
            snprintf(t, sizeof(t), "VCFG: FG off (%s) - native, scanning vectors", vn_reason_en(s));
        }
        break;
    case VN_CAM:           snprintf(t, sizeof(t), "VCFG: camera found"); break;
    case VN_PRO:
        // PROTRY: the codes are prodiag.h PRO_G_* (2 OFF .. 7 FMT); only what the code can back is said, the setting to
        // change is named as a thing to try (the canvas takes 1920x1080 SDR frames, the console setting decides
        // what the game hands over - READ IN CODE canvas_build_locked; the setting's effect is the game's).
        switch (a & 0xffu) {
        // PROPATH: 2-7 come from the canvas try under FG PATH NEW (AUTO takes classic 2.36 instead), 8-10 from classic
        case 2u: snprintf(t, sizeof(t), "VCFG: PS4 Pro - FG off (06 BETA: R2 sets the FG PATH)"); break;
        case 3u: snprintf(t, sizeof(t), "VCFG: Pro new mode paused here - ended early (06 BETA: R2 resets)"); break;
        case 4u: snprintf(t, sizeof(t), "VCFG: Pro %ux%u - new mode needs 1080p (FG PATH AUTO: classic)", b >> 16, b & 0xffffu); break;
        case 5u: snprintf(t, sizeof(t), "VCFG: Pro %ux%u HDR - new mode needs 1080p SDR (AUTO: classic)", b >> 16, b & 0xffffu); break;
        case 6u: snprintf(t, sizeof(t), "VCFG: Pro HDR frame - new mode needs SDR (FG PATH AUTO: classic)"); break;
        case 7u: snprintf(t, sizeof(t), "VCFG: Pro format 0x%08x - new mode off (FG PATH AUTO: classic)", b); break;
        case 8u: snprintf(t, sizeof(t), "VCFG: Pro classic failed here before - FG off (06 BETA: R2 resets)"); break;
        case 9u: snprintf(t, sizeof(t), "VCFG: PS4 Pro - new mode failed here before: classic 2.36"); break;
        case 10u: snprintf(t, sizeof(t), "VCFG: Pro classic picture check failed - FG off, paused here"); break;
        default: snprintf(t, sizeof(t), "VCFG: PS4 Pro - FG off"); break;
        }
        break;
    case VN_NP_OFF:        snprintf(t, sizeof(t), "VCFG: memory pool off - turn on GoldHEN BinLoader (port 9090)"); break;
    case VN_UPD:           snprintf(t, sizeof(t), "VCFG: update may be available (%s) - open the launcher", s && s[0] ? s : "new"); break;
    case VN_CAM_LOST:      snprintf(t, sizeof(t), "VCFG: camera motion off for this session - standard frames"); break;
    case VN_LADDER_LATE60:
        if (a == 0u)
            snprintf(t, sizeof(t), "VCFG: 30 fps now - FG could not start (%s)", vn_reason_en(s));
        else if (a == 2u)
            snprintf(t, sizeof(t), b == 10u ? "VCFG: 30 fps now - 10-bit FG started (external pool)"
                                            : "VCFG: 30 fps now - FG started (external pool)");
        else if (a == 3u)
            snprintf(t, sizeof(t), "VCFG: 30 fps now - 10-bit FG started");
        else
            snprintf(t, sizeof(t), b ? "VCFG: 30 fps now - FG started (lite)" : "VCFG: 30 fps now - FG started");
        break;
    default: break;
    }
    return vn_copy_utf8(out, cap, t);
}

int vn_inert_kind(const char *r)
{
    if (!r || !r[0]) return -1;
    if (strstr(r, "LOWMEM")) return VN_INERT_LOWMEM;
    if (strstr(r, "FORMAT") || strstr(r, "HDR/FMT")) return VN_INERT_FORMAT;
    if (strstr(r, "60FPS")) return VN_INERT_60;
    if (strstr(r, "INERT: RES")) return VN_INERT_RES;
    return VN_INERT_OTHER;
}

// ---------------------------------------------------------------------------------------------------------------
// plugin part
static vn_queue_t g_vn;
static volatile int g_vn_state = 0;   // 0 flag not read yet (events are queued), 1 on, 2 off (nothing queued / sent)

static int vn_once(uint32_t k) { return k <= VN_INERT_OTHER || k == VN_SEARCH || k == VN_WALK_STUCK || k == VN_WALK_CHANGED ||
                                        k == VN_CAM || k == VN_PRO || k == VN_LADDER_LATE60 || k == VN_NP_OFF || k == VN_UPD || k == VN_CAM_LOST || (k >= VN_NONE_TIME && k <= VN_NONE_CACHE) ||
                                        (k >= VN_LADDER_CV_GAME && k <= VN_LADDER_SCAN_ONLY); }
static uint64_t vn_gap(uint32_t k) { return k == VN_CAND ? VN_CAND_GAP_US : k == VN_LOST ? VN_LOST_GAP_US : 0; }

// FG gate (vnotify.h): 0 open, 1 holding (frame-120 decision ahead), 2 FG live, 3 FG not live
static volatile uint32_t g_vn_fg = 0;
static uint32_t g_vn_pend = 0, g_vn_pa[VN_KINDS], g_vn_pb[VN_KINDS];   // held FG kinds and their numbers (under g_vn.lock)

void vn_fg_hold(void)
{
    uint32_t st = __atomic_load_n(&g_vn_fg, __ATOMIC_ACQUIRE);
    if (st == 0u) __atomic_store_n(&g_vn_fg, 1u, __ATOMIC_RELEASE);
}

int vn_fg_state(void) { return (int)__atomic_load_n(&g_vn_fg, __ATOMIC_ACQUIRE); }

void vn_fg_decide(int live)
{
    if (live < 0) return;
    uint32_t st = __atomic_load_n(&g_vn_fg, __ATOMIC_ACQUIRE), want = live ? 2u : 3u;
    if (st == 0u || st == want) return;          // no gate, or nothing changed
    uint32_t fgmask = 0;
    for (uint32_t k = 0; k < VN_KINDS; k++) if (vn_fg_kind(k)) fgmask |= 1u << k;
    if (!vn_trylock(&g_vn)) return;               // contended: decided on the next IO tick
    uint32_t pend = g_vn_pend, pa[VN_KINDS], pb[VN_KINDS];
    memcpy(pa, g_vn_pa, sizeof(pa)); memcpy(pb, g_vn_pb, sizeof(pb));
    g_vn_pend = 0;
    __atomic_store_n(&g_vn_fg, want, __ATOMIC_RELEASE);
    vn_unlock(&g_vn);
    if (!live) { vn_q_purge(&g_vn, fgmask); return; }
    if (g_vn_state == 2) return;
    for (uint32_t k = 0; k < VN_KINDS; k++) {     // released in kind order (search before candidate before trust)
        if (!(pend & (1u << k))) continue;
        char t[VN_LEN];
        if (vn_format(t, sizeof(t), k, pa[k], pb[k], NULL)) vn_q_push(&g_vn, k, t, vn_now(), vn_gap(k), vn_once(k));
    }
}

static void vn_put(uint32_t kind, uint32_t a, uint32_t b, const char *s)
{
    if (g_vn_state == 2 || kind >= VN_KINDS) return;
    if (vn_fg_kind(kind)) {
        uint32_t st = __atomic_load_n(&g_vn_fg, __ATOMIC_ACQUIRE);
        if (st == 3u) return;                     // FG not live: the search is not for FG, nothing to say
        if (st == 1u) {                           // decision ahead: hold (the latest numbers of each kind)
            if (!vn_trylock(&g_vn)) { __atomic_add_fetch(&g_vn.lost, 1u, __ATOMIC_RELAXED); return; }
            if (__atomic_load_n(&g_vn_fg, __ATOMIC_ACQUIRE) == 1u) {
                g_vn_pend |= 1u << kind; g_vn_pa[kind] = a; g_vn_pb[kind] = b;
                vn_unlock(&g_vn);
                return;
            }
            vn_unlock(&g_vn);
            if (__atomic_load_n(&g_vn_fg, __ATOMIC_ACQUIRE) == 3u) return;
        }
    }
    char t[VN_LEN];
    if (!vn_format(t, sizeof(t), kind, a, b, s)) return;
    vn_q_push(&g_vn, kind, t, vn_now(), vn_gap(kind), vn_once(kind));
}
void vn_event(uint32_t kind, uint32_t a, uint32_t b) { vn_put(kind, a, b, NULL); }
void vn_event_s(uint32_t kind, const char *s) { vn_put(kind, 0, 0, s); }
void vn_event_full(uint32_t kind, uint32_t a, uint32_t b, const char *s) { vn_put(kind, a, b, s); }

static int vn_flag_off(void)
{
    char b[32];
    int n;
#ifndef VN_HOST
    n = -1;
    int fd = sceKernelOpen("/data/bb_probe/notify", 0 /*O_RDONLY*/, 0);
    if (fd >= 0) { n = (int)sceKernelRead(fd, b, sizeof(b) - 1u); sceKernelClose(fd); }
#else
    n = vn_host_flag(b, (int)sizeof(b));
#endif
    if (n <= 0) return 0;
    b[n] = 0;
    for (int i = 0; b[i]; i++) if (b[i] >= 'A' && b[i] <= 'Z') b[i] = (char)(b[i] - 'A' + 'a');
    return strstr(b, "off") != NULL;
}

int vn_io_tick(uint64_t now, char *sent, size_t cap)
{
    if (g_vn_state == 0) g_vn_state = vn_flag_off() ? 2 : 1;
    if (g_vn_state != 1) return 0;
    char m[VN_LEN];
    if (!vn_q_pop(&g_vn, now, m, sizeof(m))) return 0;
#ifndef VN_HOST
    NotifyStatic(TEX_ICON_SYSTEM, m);
#else
    vn_host_send(m);
#endif
    if (sent && cap) vn_copy_utf8(sent, cap, m);
    return 1;
}
int vn_enabled(void) { return g_vn_state != 2; }
uint32_t vn_lost(void) { return __atomic_load_n(&g_vn.lost, __ATOMIC_RELAXED); }
