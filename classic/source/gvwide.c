// gvwide.c - see gvwide.h. Pure C: no PS4 calls, no allocation; host tests in tools/tests/test_gv_wide.py.
#include <string.h>
int sscanf(const char *, const char *, ...);
#include "gvwide.h"

#define GVW_F_ALIASED 0x0020u   // PM4RT_ALIASED
#define GVW_F_MSAA    0x0080u   // PM4RT_MSAA
#define GVW_F_DISPLAY 0x0200u   // PM4RT_DISPLAY

static int gvw_num_ok(uint32_t num) { return num == 7u || num == 1u || num == 0u; }   // FLOAT, SNORM, UNORM
// mv32: 32_32 FLOAT (2 x 32-bit float) too: the canvas reads every wide target through the game-format T#
// (image_load returns floats), mapped by the T#'s own width / height (gmv_splat_w, pcnet._vel, gmv_stats)
uint32_t gvw_bpp(uint32_t fmt, uint32_t num)
{
    if (fmt == 5u && gvw_num_ok(num)) return 4u;
    if (fmt == 11u && num == 7u) return 8u;
    return 0u;
}

int gvw_eligible(uint32_t depth, uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, uint32_t flags, int score,
                 uint32_t dw, uint32_t dh)
{
    if (depth) return GVW_DEPTH;
    if (fmt != 5u && fmt != 11u) return GVW_FMT;            // 16_16, or 32_32 (mv32)
    if (!gvw_bpp(fmt, num)) return GVW_NUM;                 // UINT / SINT: raw integers; 32_32 FLOAT only
    if (flags & (GVW_F_ALIASED | GVW_F_MSAA | GVW_F_DISPLAY)) return GVW_FLAGS;
    if (2u * w < dw || 2u * h < dh) return GVW_SMALL;       // below half the display size
    if (w > 2u * dw || h > 2u * dh) return GVW_BIG;
    if (score < GVW_MIN_SCORE) return GVW_SCORE;
    return GVW_OK;
}

const char *gvw_reason(int r)
{
    switch (r) {
    case GVW_OK: return "ok";
    case GVW_DEPTH: return "depth";
    case GVW_FMT: return "format (16_16 only)";
    case GVW_NUM: return "number type (UINT / SINT)";
    case GVW_SMALL: return "smaller than half the display";
    case GVW_BIG: return "larger than twice the display";
    case GVW_SCORE: return "score";
    case GVW_FLAGS: return "ALIASED / MSAA / display buffer";
    case GVW_WRITER: return "writer unknown (T#-only), not display size / not sampled late";
    default: return "?";
    }
}

int gvw_unknown_ok(uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, uint32_t flags, int late, uint32_t dw, uint32_t dh)
{
    int r = gvw_eligible(0, fmt, num, w, h, flags, GVW_MIN_SCORE, dw, dh);
    if (r != GVW_OK) return r;
    if (w != dw || h != dh || !(flags & 0x0100u) || !late) return GVW_WRITER;
    return GVW_OK;
}

const char *gvw_std_reason(uint32_t depth, uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, int score,
                           uint32_t dw, uint32_t dh, int min_score)
{
    if (depth || fmt != 5u) return "format";
    if (num != 7u) return "not FLOAT";
    if (w != dw || h != dh) return "not display size";
    if (score < min_score) return "score";
    return "";
}

static void gvw_set(gvw_dec_t *d, float ax, float ay, float bx, float by, const char *name)
{
    memset(d, 0, sizeof(*d));
    d->ax = ax; d->ay = ay; d->bx = bx; d->by = by;
    size_t n = strlen(name);
    if (n > sizeof(d->name) - 1u) n = sizeof(d->name) - 1u;
    memcpy(d->name, name, n);
    d->name[n] = 0;
}

int gvw_hyps(const gvw_cfg_t *c, uint32_t fmt, uint32_t num, uint32_t pitch, uint32_t dw, uint32_t dh,
             gvw_dec_t *out, int max)
{
    if (max < 1) return 0;
    if (c && c->forced) { out[0] = c->force; return 1; }
    int n = 0;
    gvw_dec_t h[GVW_MAXH + 1];
    memset(h, 0, sizeof(h));
    if (c && c->prof && c->pfmt == fmt && c->pnum == num && (!c->ppitch || !pitch || c->ppitch == pitch))
        h[n++] = c->pdec;   // the classic calibration of this title (same format, number type and CB pitch)
    float W = (float)dw, H = (float)dh;
    if (num == 7u) {                     // FLOAT: display px (CUSA08519 / CUSA03041), UV (CUSA00341 / CUSA00918), signs, NDC
        gvw_set(&h[n++], 1.f, 1.f, 0.f, 0.f, "px");
        gvw_set(&h[n++], W, H, 0.f, 0.f, "uv");
        gvw_set(&h[n++], -1.f, -1.f, 0.f, 0.f, "-px");
        gvw_set(&h[n++], -W, -H, 0.f, 0.f, "-uv");
        gvw_set(&h[n++], -.5f * W, -.5f * H, 0.f, 0.f, "-ndc");
        gvw_set(&h[n++], .5f * W, -.5f * H, 0.f, 0.f, "+ndc");   // NDC with y up: x * .5W, -y * .5H (mv_13323 5.4 B)
    } else if (num == 1u) {              // SNORM: |value| <= 1, so UV / NDC units only
        gvw_set(&h[n++], W, H, 0.f, 0.f, "uv");
        gvw_set(&h[n++], -W, -H, 0.f, 0.f, "-uv");
        gvw_set(&h[n++], .5f * W, -.5f * H, 0.f, 0.f, "ndc");
        gvw_set(&h[n++], -.5f * W, -.5f * H, 0.f, 0.f, "-ndc");
    } else if (num == 0u) {              // UNORM: centre 0.5 (uv = 2 raw - 1); scale unknown otherwise (profile / dec=)
        gvw_set(&h[n++], 2.f * W, 2.f * H, -W, -H, "u-uv");
        gvw_set(&h[n++], -2.f * W, -2.f * H, W, H, "u-uv-");
    }
    if (n > max) n = max;
    for (int i = 0; i < n; i++) out[i] = h[i];
    return n;
}

int gvw_hyps_sz(const gvw_cfg_t *c, uint32_t fmt, uint32_t num, uint32_t pitch, uint32_t tw, uint32_t th, uint32_t dw,
                uint32_t dh, gvw_dec_t *out, int max)
{
    gvw_dec_t h[GVW_MAXH + 2];
    int n = gvw_hyps(c, fmt, num, pitch, dw, dh, h, GVW_MAXH);
    if (n < 1 || num != 7u || !tw || !th || (tw == dw && th == dh) || (c && c->forced)) {
        if (n > max) n = max;
        for (int i = 0; i < n; i++) out[i] = h[i];
        return n;
    }
    int at = c && c->prof && h[0].name[0] == 'p' && h[0].name[1] == 'r' ? 1 : 0;   // after the profile, if any
    gvw_dec_t o[GVW_MAXH + 2];
    int m = 0;
    for (int i = 0; i < at; i++) o[m++] = h[i];
    float sx = (float)dw / (float)tw, sy = (float)dh / (float)th;
    gvw_set(&o[m++], sx, sy, 0.f, 0.f, "px*s");
    gvw_set(&o[m++], -sx, -sy, 0.f, 0.f, "-px*s");
    for (int i = at; i < n; i++) o[m++] = h[i];
    if (m > max) m = max;
    for (int i = 0; i < m; i++) out[i] = o[i];
    return m;
}

static int gvw_parse_float(const char *s, const char *e, float *v)
{
    while (s < e && (*s == ' ' || *s == '\t')) s++; // NOLINT(clang-analyzer-core.UndefinedBinaryOperatorResult): false positive: s is initialised before the scan
    while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r')) e--;
    if (s >= e) return 0;
    int neg = 0;
    if (*s == '-' || *s == '+') { neg = (*s == '-'); s++; }
    double m = 0.0, frac = 0.1;
    int dot = 0, digits = 0;
    for (; s < e; s++) {
        if (*s == '.' && !dot) { dot = 1; continue; }
        if (*s >= '0' && *s <= '9') {
            digits = 1;
            if (!dot) m = m * 10.0 + (double)(*s - '0');
            else { m += (double)(*s - '0') * frac; frac *= 0.1; }
        } else if (*s == 'e' || *s == 'E') {
            if (!digits) return 0;
            s++;
            int eneg = 0, expv = 0, edig = 0;
            if (s < e && (*s == '-' || *s == '+')) { eneg = (*s == '-'); s++; }
            for (; s < e; s++) {
                if (*s < '0' || *s > '9' || expv > 300) return 0;
                expv = expv * 10 + (*s - '0');
                edig = 1;
            }
            if (!edig) return 0;
            double p10 = 1.0, b10 = 10.0;
            for (int k = expv; k > 0; k >>= 1, b10 *= b10) if (k & 1) p10 *= b10;
            m = eneg ? (m / p10) : (m * p10);
            break;
        } else {
            return 0;
        }
    }
    if (!digits) return 0;
    *v = (float)(neg ? -m : m);
    return 1;
}

int gvw_token(gvw_cfg_t *c, const char *tok, uint32_t len)
{
    if (len > 4u && strncmp(tok, "dec=", 4) == 0) {
        float v[4];
        const char *s = tok + 4, *end = tok + len;
        for (int i = 0; i < 4; i++) {
            const char *e = s;
            while (e < end && *e != ':') e++;
            if (!gvw_parse_float(s, e, &v[i])) return 0;
            if (i < 3 ? e >= end : e != end) return 0;   // exactly 4 fields
            s = e + 1;
        }
        if (!(v[0] == v[0] && v[1] == v[1] && v[2] == v[2] && v[3] == v[3])) return 0;
        gvw_set(&c->force, v[0], v[1], v[2], v[3], "dec");
        c->forced = 1;
        return 1;
    }
    if (len == 4u && strncmp(tok, "diag", 4) == 0) { c->diag = 1; return 1; }
    if (len > 5u && strncmp(tok, "walk=", 5) == 0) {
        uint32_t ms = 0;
        for (uint32_t i = 5; i < len; i++) {
            if (tok[i] < '0' || tok[i] > '9' || ms > 1000u) return 0;
            ms = ms * 10u + (uint32_t)(tok[i] - '0');
        }
        c->walk_ms = ms < 10u ? 10u : ms > 40u ? 40u : ms;   // the standard budget is 10 ms; 40 ms as the mv probe
        return 1;
    }
    return 0;
}

static int gvw_title_tok(const char *t, uint32_t len)
{
    return (len == 1u && t[0] == '*') || (len == 9u && strncmp(t, "CUSA", 4) == 0);
}

int gvw_tokens(gvw_cfg_t *c, const char *text, int (*match)(const char *tok, uint32_t len, void *u), void *u)
{
    int applied = 0;
    for (const char *l = text; l && *l;) {
        const char *le = l;
        while (*le && *le != '\n') le++;
        int titles = 0, mine = 0;
        for (int pass = 0; pass < 2; pass++) {
            for (const char *p = l; p < le;) {
                while (p < le && (*p == ' ' || *p == ',' || *p == '\t' || *p == '\r')) p++;
                const char *e = p;
                while (e < le && *e != ' ' && *e != ',' && *e != '\t' && *e != '\r') e++;
                uint32_t n = (uint32_t)(e - p);
                if (n) {
                    if (pass == 0 && gvw_title_tok(p, n)) { titles = 1; mine |= match && match(p, n, u); }
                    else if (pass == 1 && !gvw_title_tok(p, n)) applied += gvw_token(c, p, n);
                }
                p = e;
            }
            if (pass == 0 && titles && !mine) break;   // a line of other titles: its tokens are theirs
        }
        l = *le ? le + 1 : le;
    }
    return applied;
}

static int gvw_parse_uint(const char *s, unsigned *out)
{
    while (*s == ' ' || *s == '\t') s++; // NOLINT(clang-analyzer-core.UndefinedBinaryOperatorResult): false positive: s is initialised before the scan
    if (*s < '0' || *s > '9') return 0;
    uint64_t v = 0;
    while (*s >= '0' && *s <= '9') {
        v = v * 10u + (uint64_t)(*s - '0');
        if (v > 0xFFFFFFFFull) return 0;
        s++;
    }
    while (*s == ' ' || *s == '\t' || *s == '\r') s++;
    if (*s != 0) return 0;
    *out = (unsigned)v;
    return 1;
}

int gvw_profile(gvw_cfg_t *c, const char *text)
{
    char st[16] = "";
    unsigned u, ver = 0, depth = 0, fmt = 99, num = 99, pitch = 0, swz = 0, swap = 0;
    float x, ax = 0, ay = 0, bx = 0, by = 0;
    int oka = 0;
    const char *p = text;
    while (p && *p) {
        char line[160];
        const char *e = p;
        while (*e && *e != '\n') e++;
        size_t n = (size_t)(e - p);
        if (n >= sizeof(line)) n = sizeof(line) - 1u;
        memcpy(line, p, n); line[n] = 0;
        p = *e ? e + 1 : e;
        if (line[0] == ';') continue;
        if (!strncmp(line, "version=", 8) && gvw_parse_uint(line + 8, &u)) ver = u;
        else if (!strncmp(line, "state=", 6)) {
            const char *s = line + 6;
            while (*s == ' ' || *s == '\t') s++; // NOLINT(clang-analyzer-core.UndefinedBinaryOperatorResult): false positive: s is initialised before the scan
            size_t k = 0;
            while (s[k] && s[k] != ' ' && s[k] != '\t' && s[k] != '\r' && k < sizeof(st) - 1u) { st[k] = s[k]; k++; }
            st[k] = 0;
        }
        else if (!strncmp(line, "vel_depth=", 10) && gvw_parse_uint(line + 10, &u)) depth = u;
        else if (!strncmp(line, "vel_fmt=", 8) && gvw_parse_uint(line + 8, &u)) fmt = u;
        else if (!strncmp(line, "vel_num=", 8) && gvw_parse_uint(line + 8, &u)) num = u;
        else if (!strncmp(line, "vel_pitch=", 10) && gvw_parse_uint(line + 10, &u)) pitch = u;
        else if (!strncmp(line, "vel_swz=", 8) && gvw_parse_uint(line + 8, &u)) swz = u;
        else if (!strncmp(line, "swap_xy=", 8) && gvw_parse_uint(line + 8, &u)) swap = u;
        else if (!strncmp(line, "ax=", 3) && gvw_parse_float(line + 3, line + strlen(line), &x)) { ax = x; oka++; }
        else if (!strncmp(line, "ay=", 3) && gvw_parse_float(line + 3, line + strlen(line), &x)) { ay = x; oka++; }
        else if (!strncmp(line, "bx=", 3) && gvw_parse_float(line + 3, line + strlen(line), &x)) bx = x;
        else if (!strncmp(line, "by=", 3) && gvw_parse_float(line + 3, line + strlen(line), &x)) by = x;
    }
    // only what the wide pass can decode: accepted, 16_16 colour, x / y in channels 0 / 1 (no .zw, no swap)
    if (ver != 1u || strcmp(st, "accepted") != 0 || oka < 2 || depth || fmt != 5u || !gvw_num_ok(num) || swz || swap)
        return 0;
    if (!(ax == ax && ay == ay && bx == bx && by == by) || ax == 0.f || ay == 0.f) return 0;
    c->prof = 1; c->pfmt = fmt; c->pnum = num; c->ppitch = pitch;
    gvw_set(&c->pdec, ax, ay, bx, by, "profile");
    return 1;
}

int gvw_target_ok(uint32_t depth, uint32_t fmt, uint32_t num, uint32_t w, uint32_t h, uint32_t pitch, uint32_t alloc_h,
                  uint32_t dw, uint32_t dh)
{
    if (depth || !gvw_bpp(fmt, num)) return 0;
    if (!w || !h || 2u * w < dw || 2u * h < dh || w > 2u * dw || h > 2u * dh) return 0;
    if (pitch < w || alloc_h < h) return 0;
    uint64_t size = (uint64_t)pitch * alloc_h * gvw_bpp(fmt, num);
    return size && size <= 0x4000000u;
}

int gvw_check(const float *st)
{
    uint32_t moving = 0, differ = 0;
    for (uint32_t j = 0; j < 64u; ++j) {
        float e0 = st[4u * j + 1u], mag = st[4u * j + 2u];
        if (e0 > .05f) differ++;
        if (mag >= .5f) moving++;
    }
    return moving < 8u && differ >= 40u;
}

int gvw_moving(const float *st)
{
    uint32_t differ = 0;
    for (uint32_t j = 0; j < 64u; ++j) differ += st[4u * j + 1u] > GVW_MOVE_E0;
    return differ >= GVW_MOVE_CELLS;
}
