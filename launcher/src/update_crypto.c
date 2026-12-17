// Ed25519 signature verification wrapper (fails closed until Monocypher v4.0.2 is dropped in).
#include "update_crypto.h"

#if !defined(VCFG_FORCE_NO_CRYPTO) && defined(__has_include)
#  if __has_include("../third_party/monocypher-ed25519.h")
#    define VCFG_HAVE_MONOCYPHER_ED25519 1
#    include "../third_party/monocypher-ed25519.h"
#  endif
#endif

int vcfg_ed25519_key_is_zero(const uint8_t pk[32])
{
    if (!pk) return 1;
    uint8_t acc = 0;
    for (int i = 0; i < 32; i++) acc |= pk[i];
    return acc == 0;
}

int vcfg_ed25519_is_available(void)
{
#ifdef VCFG_HAVE_MONOCYPHER_ED25519
    return 1;
#else
    return 0;
#endif
}

int vcfg_update_keys_configured(const uint8_t pk_primary[32], const uint8_t pk_next[32])
{
    if (!vcfg_ed25519_is_available()) return 0;
    if (vcfg_ed25519_key_is_zero(pk_primary) && vcfg_ed25519_key_is_zero(pk_next)) return 0;
    return 1;
}

int vcfg_ed25519_verify(const uint8_t sig[64], const uint8_t pk[32],
                        const uint8_t *msg, size_t msg_len)
{
    if (!sig || !pk || (!msg && msg_len > 0)) return VCFG_SIG_INVALID;
    if (vcfg_ed25519_key_is_zero(pk)) return VCFG_SIG_UNCONFIGURED_KEY;
#ifdef VCFG_HAVE_MONOCYPHER_ED25519
    return crypto_ed25519_check(sig, pk, msg, msg_len) == 0 ? VCFG_SIG_OK : VCFG_SIG_INVALID;
#else
    (void)sig;
    (void)msg;
    (void)msg_len;
    return VCFG_SIG_NO_CRYPTO;
#endif
}

int vcfg_ed25519_verify_any_slot(const uint8_t sig[64],
                                 const uint8_t pk_primary[32],
                                 const uint8_t pk_next[32],
                                 const uint8_t *msg, size_t msg_len,
                                 int *out_slot)
{
    if (out_slot) *out_slot = -1;
    int z0 = vcfg_ed25519_key_is_zero(pk_primary);
    int z1 = vcfg_ed25519_key_is_zero(pk_next);
    if (z0 && z1) return VCFG_SIG_UNCONFIGURED_KEY;
    if (!vcfg_ed25519_is_available()) return VCFG_SIG_NO_CRYPTO;
    if (!z0) {
        int r0 = vcfg_ed25519_verify(sig, pk_primary, msg, msg_len);
        if (r0 == VCFG_SIG_OK) {
            if (out_slot) *out_slot = 0;
            return VCFG_SIG_OK;
        }
    }
    if (!z1) {
        int r1 = vcfg_ed25519_verify(sig, pk_next, msg, msg_len);
        if (r1 == VCFG_SIG_OK) {
            if (out_slot) *out_slot = 1;
            return VCFG_SIG_OK;
        }
    }
    return VCFG_SIG_INVALID;
}
