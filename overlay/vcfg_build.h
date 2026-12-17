// Shared build provenance (git SHA + per-boot 32-bit nonce) for trace-*, scan-*, and profile-*.bin headers.
#pragma once
#include <stdint.h>

#define VCFG_BSTR2(x) #x
#define VCFG_BSTR(x) VCFG_BSTR2(x)

#if defined(VCFG_GIT_SHA)
#define VCFG_BUILD_SHA VCFG_BSTR(VCFG_GIT_SHA)
#elif defined(GIT_COMMIT)
#define VCFG_BUILD_SHA GIT_COMMIT
#else
#define VCFG_BUILD_SHA "dev"
#endif

#if defined(_MSC_VER)
__declspec(selectany) uint32_t g_vcfg_boot_nonce_ = 0;
#else
__attribute__((weak)) uint32_t g_vcfg_boot_nonce_ = 0;
#endif

static inline uint32_t vcfg_mix64_to_u32_(uint64_t x)
{
    x ^= x >> 30;
    x *= 0xbf58476d1ce4e5b9ull;
    x ^= x >> 27;
    x *= 0x94d049bb133111ebull;
    uint32_t v = (uint32_t)(x ^ (x >> 31));
    return v ? v : 1u;
}

static inline void vcfg_boot_nonce_reset(uint32_t v)
{
    __atomic_store_n(&g_vcfg_boot_nonce_, v, __ATOMIC_RELEASE);
}

static inline uint32_t vcfg_boot_nonce(void)
{
    uint32_t v = __atomic_load_n(&g_vcfg_boot_nonce_, __ATOMIC_ACQUIRE);
    if (v) return v;
    static uint32_t s_seq = 0;
    uint32_t seq = __atomic_add_fetch(&s_seq, 1u, __ATOMIC_RELAXED);
    uint64_t seed = ((uint64_t)(uintptr_t)&g_vcfg_boot_nonce_ >> 4) ^ ((uint64_t)seq * 0x9e3779b97f4a7c15ull);
#if defined(__x86_64__) || defined(_M_X64)
    uint32_t lo = 0, hi = 0;
    __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi));
    seed ^= ((uint64_t)hi << 32) | lo;
#endif
    v = vcfg_mix64_to_u32_(seed);
    uint32_t exp = 0;
    if (!__atomic_compare_exchange_n(&g_vcfg_boot_nonce_, &exp, v, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        v = exp;
    return v;
}
