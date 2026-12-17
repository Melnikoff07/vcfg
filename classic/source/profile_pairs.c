// profile_pairs.c - see profile_pairs.h (pure: no PS4 calls; host tests tools/tests/test_pairs.py)
#include "profile_pairs.h"
#include <string.h>

_Static_assert(sizeof(pp_pair_hdr_t) == 80, "PAIR header");
_Static_assert(sizeof(pp_cap_hdr_t) == 64, "PAIR capture header");
_Static_assert(sizeof(pp_scene_hdr_t) == 80, "SCENE header");

void pp_cfg_default(pp_cfg_t *c)
{
    memset(c, 0, sizeof(*c));
    c->on = 1; c->n = 5; c->gap_s = 10; c->hunt_ms = 1000; c->probes = 900; c->k = 3;
    c->mad_lo = 2.0f; c->mad_hi = 30.0f; c->move_frac = 0.25f; c->ystd_min = 12.0f; c->dmean_max = 12.0f;
    c->full = 0; c->scenes = 15; c->full_cap_mb = 200;
}

static int pp_sep(char ch) { return ch == ' ' || ch == ',' || ch == '\t' || ch == '\r' || ch == '\n' || ch == ';'; }
static uint32_t pp_u(const char *s, uint32_t n, int *ok)   // decimal digits only
{
    uint32_t v = 0;
    *ok = n > 0;
    for (uint32_t i = 0; i < n; i++) {
        if (s[i] < '0' || s[i] > '9' || v > 100000u) { *ok = 0; return 0; }
        v = v * 10u + (uint32_t)(s[i] - '0');
    }
    return v;
}
static float pp_f(const char *s, uint32_t n, int *ok)   // d[.d]
{
    float v = 0, sc = 0;
    *ok = n > 0;
    for (uint32_t i = 0; i < n; i++) {
        if (s[i] == '.' && sc == 0) { sc = 1; continue; }
        if (s[i] < '0' || s[i] > '9') { *ok = 0; return 0; }
        if (sc > 0) { sc *= 0.1f; v += sc * (float)(s[i] - '0'); } else v = v * 10.0f + (float)(s[i] - '0');
    }
    return v;
}
static int pp_key(const char *s, uint32_t n, const char *k, const char **val, uint32_t *vn)
{
    uint32_t kl = (uint32_t)strlen(k);
    if (n <= kl || memcmp(s, k, kl) != 0) return 0;
    *val = s + kl; *vn = n - kl;
    return 1;
}
static uint32_t pp_clampu(uint32_t v, uint32_t lo, uint32_t hi) { return v < lo ? lo : v > hi ? hi : v; }

void pp_cfg_pairs(pp_cfg_t *c, const char *text)
{
    if (!text) return;
    for (const char *p = text; *p;) {
        while (*p && pp_sep(*p)) p++;
        if (!*p) break;
        const char *s = p;
        while (*p && !pp_sep(*p)) p++;
        uint32_t n = (uint32_t)(p - s), vn;
        const char *v;
        int ok;
        char low[8] = { 0 };
        for (uint32_t i = 0; i < n && i < 7u; i++) low[i] = (char)(s[i] >= 'A' && s[i] <= 'Z' ? s[i] - 'A' + 'a' : s[i]);
        if ((n == 3u && !strcmp(low, "off")) || (n == 1u && s[0] == '0')) { c->on = 0; continue; }
        if (pp_key(s, n, "n=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok) c->n = pp_clampu(u, 1u, 6u); }
        else if (pp_key(s, n, "gap=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok) c->gap_s = pp_clampu(u, 10u, 600u); }
        else if (pp_key(s, n, "hunt=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok) c->hunt_ms = pp_clampu(u, 250u, 5000u); }
        else if (pp_key(s, n, "probes=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok) c->probes = pp_clampu(u, 1u, 5000u); }
        else if (pp_key(s, n, "grid=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok && (u == 160u || u == 240u)) c->k = u == 240u ? 2u : 3u; }
        else if (pp_key(s, n, "lo=", &v, &vn)) { float f = pp_f(v, vn, &ok); if (ok && f > 0.1f && f < 60.0f) c->mad_lo = f; }
        else if (pp_key(s, n, "hi=", &v, &vn)) { float f = pp_f(v, vn, &ok); if (ok && f > 1.0f && f < 120.0f) c->mad_hi = f; }
        else if (pp_key(s, n, "move=", &v, &vn)) { float f = pp_f(v, vn, &ok); if (ok && f <= 1.0f) c->move_frac = f; }
    }
    if (c->mad_hi <= c->mad_lo) c->mad_hi = c->mad_lo + 1.0f;
}

int pp_cfg_full(pp_cfg_t *c, const char *text, const char *title, int (*same)(const char *a, const char *b))
{
    c->full = 0;
    if (!text || !title) return 0;
    for (const char *p = text; *p;) {
        while (*p && pp_sep(*p)) p++;
        if (!*p) break;
        const char *s = p;
        while (*p && !pp_sep(*p)) p++;
        uint32_t n = (uint32_t)(p - s), vn;
        const char *v;
        int ok;
        if (n == 1u && s[0] == '*') { c->full = 1; continue; }
        if (pp_key(s, n, "scenes=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok) c->scenes = pp_clampu(u, 1u, 24u); continue; }
        if (pp_key(s, n, "cap=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok) c->full_cap_mb = pp_clampu(u, 16u, 400u); continue; }
        if (pp_key(s, n, "gap=", &v, &vn)) { uint32_t u = pp_u(v, vn, &ok); if (ok) c->gap_s = pp_clampu(u, 10u, 600u); continue; }
        if (n == 9u && s[0] == 'C' && s[1] == 'U' && s[2] == 'S' && s[3] == 'A') {
            char id[10];
            memcpy(id, s, 9); id[9] = 0;
            if (!strcmp(id, title) || (same && same(id, title))) c->full = 1;
        }
    }
    return c->full;
}

int pp_grid(uint32_t k, pp_grid_t *g)
{
    memset(g, 0, sizeof(*g));
    if (k != 2u && k != 3u) return 0;
    g->k = k;
    g->gw = 480u / k;
    g->gh = (270u + k - 1u) / k;
    g->gx = (g->gw + 7u) / 8u;
    g->gy = (g->gh + 7u) / 8u;
    g->rows = g->gy * 8u;
    g->per_block = k;                              // 480 / gw
    g->blk4 = 480u * g->rows * 4u;
    g->blk8 = 480u * g->rows * 8u;
    g->n4max = 1u + PP_MAXVEL;                     // colour + velocity
    uint32_t nb4 = (g->n4max + g->per_block - 1u) / g->per_block;
    g->slot_bytes = nb4 * g->blk4 + g->blk8;       // one 8-byte block: up to k depth-sized captures (we use 1)
    return 1;
}
uint32_t pp_cap_off(const pp_grid_t *g, uint32_t bpc, uint32_t j)
{
    uint32_t nb4 = (g->n4max + g->per_block - 1u) / g->per_block;
    if (bpc == 8u) return nb4 * g->blk4 + (j % g->per_block) * g->gw * 8u;
    return (j / g->per_block) * g->blk4 + (j % g->per_block) * g->gw * 4u;
}
uint32_t pp_cap_bytes(const pp_grid_t *g, uint32_t bpc, uint32_t j)
{
    return bpc == 8u ? g->blk8 - (j % g->per_block) * g->gw * 8u : g->blk4 - (j % g->per_block) * g->gw * 4u;
}

void pp_luma(const uint32_t *rgba, uint32_t stride_cells, uint32_t w, uint32_t h, uint8_t *y)
{
    for (uint32_t r = 0; r < h; r++)
        for (uint32_t x = 0; x < w; x++) {
            uint32_t v = rgba[(size_t)r * stride_cells + x];
            y[(size_t)r * w + x] = (uint8_t)((54u * (v & 0xFFu) + 183u * ((v >> 8) & 0xFFu) + 19u * ((v >> 16) & 0xFFu) + 128u) >> 8);
        }
}

const char *pp_why_name(int why)
{
    static const char *n[] = { "ok", "static", "cut", "flat", "local" };
    return why >= 0 && why <= 4 ? n[why] : "?";
}

static float pp_sqrt(float x)   // no libm in the host harness; Newton from a bit-level guess
{
    if (x <= 0) return 0;
    union { float f; uint32_t u; } v = { x };
    v.u = (v.u >> 1) + 0x1FC00000u;
    float r = v.f;
    for (int i = 0; i < 4; i++) r = 0.5f * (r + x / r);
    return r;
}

int pp_motion(const uint8_t *y0, const uint8_t *y1, uint32_t w, uint32_t h, const pp_cfg_t *c, pp_motion_t *m)
{
    memset(m, 0, sizeof(*m));
    uint32_t n = w * h;
    if (!n) { m->why = PP_FLAT; return m->why; }
    uint64_t s0 = 0, s1 = 0, q0 = 0, q1 = 0, sad = 0, mv = 0;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t a = y0[i], b = y1[i], d = a > b ? a - b : b - a;
        s0 += a; s1 += b; q0 += a * a; q1 += b * b; sad += d;
        mv += d > (uint32_t)PP_MOVE_DY;
    }
    float fn = (float)n;
    m->mean0 = (float)s0 / fn; m->mean1 = (float)s1 / fn;
    float v0 = (float)q0 / fn - m->mean0 * m->mean0, v1 = (float)q1 / fn - m->mean1 * m->mean1;
    m->ystd0 = pp_sqrt(v0); m->ystd1 = pp_sqrt(v1);
    m->mad = (float)sad / fn;
    m->moving = (float)mv / fn;
    float dm = m->mean1 - m->mean0;
    if (dm < 0) dm = -dm;
    if (m->ystd0 < c->ystd_min || m->ystd1 < c->ystd_min) m->why = PP_FLAT;
    else if (dm > c->dmean_max || m->mad > c->mad_hi) m->why = PP_CUT;
    else if (m->mad < c->mad_lo) m->why = PP_STATIC;
    else if (m->moving < c->move_frac) m->why = PP_LOCAL;
    else m->why = PP_OK;
    return m->why;
}

void pp_ycocg_y_row(const uint32_t *pk, uint32_t w, uint8_t *y)
{
    for (uint32_t x = 0; x + 1u < w; x += 2u) {
        uint32_t v = pk[x >> 1];
        y[x] = (uint8_t)v; y[x + 1u] = (uint8_t)(v >> 8);
    }
    if (w & 1u) y[w - 1u] = (uint8_t)pk[(w - 1u) >> 1];
}
void pp_ycocg_c_row(const uint32_t *pk, uint32_t w, uint8_t *cocg)
{
    for (uint32_t i = 0; i < w / 2u; i++) {
        uint32_t v = pk[i];
        cocg[2u * i] = (uint8_t)(v >> 16); cocg[2u * i + 1u] = (uint8_t)(v >> 24);
    }
}
void pp_depth24_row(const uint32_t *fbits, uint32_t w, uint8_t *out)
{
    for (uint32_t x = 0; x < w; x++) {
        uint32_t v = fbits[x];
        out[3u * x] = (uint8_t)(v >> 8); out[3u * x + 1u] = (uint8_t)(v >> 16); out[3u * x + 2u] = (uint8_t)(v >> 24);
    }
}

uint64_t pp_scene_bytes(uint32_t w, uint32_t h, uint32_t zw, uint32_t zh)
{
    uint64_t col = (uint64_t)w * h + (uint64_t)(w / 2u) * ((h + 1u) / 2u) * 2u;
    uint64_t b = sizeof(pp_scene_hdr_t) + 2u * col + (uint64_t)zw * zh * 3u;
    return (b + 3u) & ~(uint64_t)3u;
}

int pp_pool_tail(uint64_t va, uint64_t size, uint64_t used, uint64_t *tail_va, uint64_t *tail_bytes)
{
    if (!va || used >= size) return 0;
    uint64_t end = (va + used + 0xFFFFull) & ~0xFFFFull;
    if (end < va + used || end >= va + size) return 0;
    *tail_va = end;
    *tail_bytes = va + size - end;
    return 1;
}
