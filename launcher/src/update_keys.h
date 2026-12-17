// Compiled-in Ed25519 public keys and default endpoint for VCFG beta self-update.
//
// KEY POLICY:
// - Private keys NEVER enter this repository (guarded by .gitignore and tools/update/keygen.py).
// - All-zero public key slots are ALWAYS rejected by vcfg_ed25519_verify() (fail-closed).
// - Slot 0 (k_update_pk_primary): active release signing key.
// - Slot 1 (k_update_pk_next):    offline standby key for emergency rotation if Slot 0 leaks.
//   To populate both slots before building the open-beta PKG, run:
//     python tools/update/keygen.py --out-dir <OUTSIDE_REPO_KEY_DIR> --c-header
//   and paste the generated arrays below.
#pragma once
#include <stdint.h>

#ifndef VCFG_ENABLE_SELF_UPDATE
#define VCFG_ENABLE_SELF_UPDATE 1
#endif

// Default static update server (plain HTTP; security relies exclusively on Ed25519 + SHA-256).
#ifndef VCFG_UPDATE_DEFAULT_HOST
#define VCFG_UPDATE_DEFAULT_HOST "62.60.230.108"
#endif

#ifndef VCFG_UPDATE_DEFAULT_PORT
#define VCFG_UPDATE_DEFAULT_PORT 80
#endif

#ifndef VCFG_UPDATE_DEFAULT_PATH
#define VCFG_UPDATE_DEFAULT_PATH "/vcfg/beta"
#endif

#if defined(__PS4__) && (defined(VCFG_HOST_TEST) || defined(VCFG_TEST_KEYS_HEADER))
#  error "Host test defines and test Ed25519 keys are forbidden on PS4 builds!"
#endif

#if defined(VCFG_TEST_KEYS_HEADER)
#  if !defined(VCFG_HOST_TEST)
#    error "VCFG_TEST_KEYS_HEADER requires VCFG_HOST_TEST and is forbidden in release builds!"
#  endif
#  include VCFG_TEST_KEYS_HEADER
#else
// Slot 0: Primary Ed25519 public key (32 bytes). All-zero = unconfigured (fails closed).
static const uint8_t k_update_pk_primary[32] = {
    0xaf, 0xea, 0x8f, 0x90, 0xff, 0x10, 0x69, 0x0e,
    0xb1, 0x31, 0x6a, 0xfb, 0x09, 0x02, 0x49, 0x87,
    0x81, 0x90, 0xf4, 0xfe, 0x17, 0xc3, 0x98, 0x3b,
    0x84, 0x1d, 0xc8, 0x97, 0x00, 0x32, 0xc0, 0x17
};

// Slot 1: Standby "next" Ed25519 public key (32 bytes) for key rotation on primary key leak.
// Keep its private key offline. All-zero = slot disabled.
static const uint8_t k_update_pk_next[32] = {
    0xf5, 0xa2, 0xdb, 0x4e, 0x6c, 0x88, 0xf1, 0x88,
    0x89, 0x32, 0xa2, 0x6b, 0x7c, 0xc1, 0x59, 0x62,
    0x1d, 0x8b, 0xf6, 0x0e, 0x29, 0xee, 0xa1, 0xca,
    0xd3, 0x09, 0xdb, 0xe3, 0xe3, 0x20, 0xf7, 0x3e
};
#endif
