// Ed25519 signature verification boundary for VCFG beta self-update.
//
// Required imported upstream implementation (NOT written by hand, NOT faked):
//   Monocypher v4.0.2 (dual CC0-1.0 / BSD-2-Clause, pure C99, RFC 8032 Ed25519):
//     launcher/third_party/monocypher.h
//     launcher/third_party/monocypher.c
//     launcher/third_party/monocypher-ed25519.h
//     launcher/third_party/monocypher-ed25519.c
//
// Until those 4 files are dropped into launcher/third_party/, vcfg_ed25519_verify()
// fails closed with VCFG_SIG_NO_CRYPTO (-2).
#pragma once
#include <stddef.h>
#include <stdint.h>

enum {
    VCFG_SIG_OK               =  0,
    VCFG_SIG_INVALID          = -1,
    VCFG_SIG_NO_CRYPTO        = -2,
    VCFG_SIG_UNCONFIGURED_KEY = -3
};

// Returns 1 if the 32-byte key is all zeros (unconfigured / disabled slot).
int vcfg_ed25519_key_is_zero(const uint8_t pk[32]);

// Returns 1 if the real Monocypher Ed25519 backend is compiled in, 0 otherwise.
int vcfg_ed25519_is_available(void);

// Returns 1 ONLY if the real Ed25519 backend is compiled in AND at least one key slot is non-zero.
// Startup/release gate: refuses to enable the update feature when keys are unconfigured (all-zero)
// or when Monocypher is absent.
int vcfg_update_keys_configured(const uint8_t pk_primary[32], const uint8_t pk_next[32]);

// Single verification entry point for detached RFC 8032 Ed25519 signatures.
// Returns VCFG_SIG_OK (0) ONLY on a verified signature; negative VCFG_SIG_* otherwise.
int vcfg_ed25519_verify(const uint8_t sig[64], const uint8_t pk[32],
                        const uint8_t *msg, size_t msg_len);

// Verifies against primary (slot 0) or standby next key (slot 1).
// All-zero slots are skipped. If both slots are all-zero, returns VCFG_SIG_UNCONFIGURED_KEY.
// If the crypto backend is not yet dropped in, returns VCFG_SIG_NO_CRYPTO.
// On success returns VCFG_SIG_OK and sets *out_slot (0 or 1) if non-NULL.
int vcfg_ed25519_verify_any_slot(const uint8_t sig[64],
                                 const uint8_t pk_primary[32],
                                 const uint8_t pk_next[32],
                                 const uint8_t *msg, size_t msg_len,
                                 int *out_slot);
