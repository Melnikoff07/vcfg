// Freestanding FIPS 180-4 SHA-256 (streaming init/update/final + one-shot helper).
// Block transform and round constants match classic/source/physhm_probe.h:952-996.
#pragma once
#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint32_t h[8];
    uint64_t total_len;
    uint8_t  buf[64];
    size_t   buf_len;
} VcfgSha256Ctx;

static const uint32_t k_vcfg_sha256_k[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

static inline uint32_t vcfg_sha_ror(uint32_t x, int r)
{
    return (x >> r) | (x << (32 - r));
}

static inline void vcfg_sha256_block(uint32_t h[8], const uint8_t p[64])
{
    uint32_t w[64], a[8];
    for (int i = 0; i < 16; i++) {
        w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) |
               ((uint32_t)p[4 * i + 2] << 8) | (uint32_t)p[4 * i + 3];
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = vcfg_sha_ror(w[i - 15], 7) ^ vcfg_sha_ror(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = vcfg_sha_ror(w[i - 2], 17) ^ vcfg_sha_ror(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    for (int i = 0; i < 8; i++) a[i] = h[i];
    for (int i = 0; i < 64; i++) {
        uint32_t t1 = a[7] + (vcfg_sha_ror(a[4], 6) ^ vcfg_sha_ror(a[4], 11) ^ vcfg_sha_ror(a[4], 25)) +
                      ((a[4] & a[5]) ^ (~a[4] & a[6])) + k_vcfg_sha256_k[i] + w[i];
        uint32_t t2 = (vcfg_sha_ror(a[0], 2) ^ vcfg_sha_ror(a[0], 13) ^ vcfg_sha_ror(a[0], 22)) +
                      ((a[0] & a[1]) ^ (a[0] & a[2]) ^ (a[1] & a[2]));
        a[7] = a[6]; a[6] = a[5]; a[5] = a[4]; a[4] = a[3] + t1;
        a[3] = a[2]; a[2] = a[1]; a[1] = a[0]; a[0] = t1 + t2;
    }
    for (int i = 0; i < 8; i++) h[i] += a[i];
}

static inline void vcfg_sha256_init(VcfgSha256Ctx *ctx)
{
    ctx->h[0] = 0x6a09e667u; ctx->h[1] = 0xbb67ae85u;
    ctx->h[2] = 0x3c6ef372u; ctx->h[3] = 0xa54ff53au;
    ctx->h[4] = 0x510e527fu; ctx->h[5] = 0x9b05688cu;
    ctx->h[6] = 0x1f83d9abu; ctx->h[7] = 0x5be0cd19u;
    ctx->total_len = 0;
    ctx->buf_len = 0;
}

static inline void vcfg_sha256_update(VcfgSha256Ctx *ctx, const uint8_t *data, size_t len)
{
    if (!data || !len) return;
    ctx->total_len += (uint64_t)len;
    size_t i = 0;
    if (ctx->buf_len > 0) {
        while (i < len && ctx->buf_len < 64) ctx->buf[ctx->buf_len++] = data[i++];
        if (ctx->buf_len == 64) {
            vcfg_sha256_block(ctx->h, ctx->buf);
            ctx->buf_len = 0;
        }
    }
    while (i + 64 <= len) {
        vcfg_sha256_block(ctx->h, data + i);
        i += 64;
    }
    while (i < len) ctx->buf[ctx->buf_len++] = data[i++];
}

static inline void vcfg_sha256_final(VcfgSha256Ctx *ctx, uint8_t out[32])
{
    uint64_t bits = ctx->total_len * 8ull;
    ctx->buf[ctx->buf_len++] = 0x80u;
    if (ctx->buf_len > 56) {
        while (ctx->buf_len < 64) ctx->buf[ctx->buf_len++] = 0;
        vcfg_sha256_block(ctx->h, ctx->buf);
        ctx->buf_len = 0;
    }
    while (ctx->buf_len < 56) ctx->buf[ctx->buf_len++] = 0;
    for (int k = 0; k < 8; k++) ctx->buf[56 + k] = (uint8_t)(bits >> (56 - 8 * k));
    vcfg_sha256_block(ctx->h, ctx->buf);
    for (int k = 0; k < 32; k++) out[k] = (uint8_t)(ctx->h[k / 4] >> (24 - 8 * (k % 4)));
}

static inline void vcfg_sha256(const uint8_t *data, size_t len, uint8_t out[32])
{
    VcfgSha256Ctx ctx;
    vcfg_sha256_init(&ctx);
    vcfg_sha256_update(&ctx, data, len);
    vcfg_sha256_final(&ctx, out);
}

static inline void vcfg_sha256_to_hex(const uint8_t digest[32], char hex_out[65])
{
    static const char k_hex[] = "0123456789abcdef";
    for (int i = 0; i < 32; i++) {
        hex_out[i * 2]     = k_hex[(digest[i] >> 4) & 0xFu];
        hex_out[i * 2 + 1] = k_hex[digest[i] & 0xFu];
    }
    hex_out[64] = 0;
}

static inline int vcfg_hex_nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static inline int vcfg_hex_to_bytes(const char *hex, size_t hex_len, uint8_t *out, size_t out_len)
{
    if (!hex || !out || hex_len != out_len * 2) return -1;
    for (size_t i = 0; i < out_len; i++) {
        int hi = vcfg_hex_nibble(hex[i * 2]);
        int lo = vcfg_hex_nibble(hex[i * 2 + 1]);
        if (hi < 0 || lo < 0) return -1;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return 0;
}
