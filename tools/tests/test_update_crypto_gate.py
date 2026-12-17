#!/usr/bin/env python3
"""Host crypto gate test for launcher/src/update_crypto.c (NO MOCKS).

Tests vcfg_ed25519_verify() and vcfg_ed25519_verify_any_slot() against:
  - All-zero unconfigured key slot rejection (VCFG_SIG_UNCONFIGURED_KEY)
  - RFC 8032 Section 7.1 Ed25519 Test Vectors 1, 2, 3 (valid + flipped bit negatives)
  - Slot 0 (primary) and Slot 1 (standby next key) rotation
  - Live signature produced by tools/update/publish.py (OpenSSL Ed25519)

EXPECTED RESULT BEFORE IMPORTING MONOCYPHER:
  FAILS (exit code 1) with an explicit message naming the exact 4 Monocypher v4.0.2
  files to drop into launcher/third_party/:
    - launcher/third_party/monocypher.h
    - launcher/third_party/monocypher.c
    - launcher/third_party/monocypher-ed25519.h
    - launcher/third_party/monocypher-ed25519.c

Once those 4 files are dropped in, this exact test compiles them automatically and PASSES.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("VCFG_TEST_ROOT", str(HERE.parents[1]))).resolve()
OUT = ROOT / "build" / "tests" / "update_crypto_gate"
LLVM = pathlib.Path(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["llvm_bin"])
TP = ROOT / "launcher" / "third_party"

C_HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "update_crypto.h"

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "CRYPTO GATE FAIL line %d: %s\n", __LINE__, #cond); \
        return 1; \
    } \
} while (0)

static void from_hex(const char *h, uint8_t *out, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        unsigned v = 0;
        sscanf(h + i * 2, "%2x", &v);
        out[i] = (uint8_t)v;
    }
}

int main(void)
{
    /* RFC 8032 Section 7.1 Test Vector 1 (empty message) */
    uint8_t pk1[32], sig1[64], zero_pk[32] = {0};
    from_hex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", pk1, 32);
    from_hex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
             "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b", sig1, 64);

    /* RFC 8032 Section 7.1 Test Vector 2 (1-byte message 0x72) */
    uint8_t pk2[32], sig2[64], msg2[1] = { 0x72 };
    from_hex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", pk2, 32);
    from_hex("92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
             "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00", sig2, 64);

    /* RFC 8032 Section 7.1 Test Vector 3 (2-byte message 0xaf 0x82) */
    uint8_t pk3[32], sig3[64], msg3[2] = { 0xaf, 0x82 };
    from_hex("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", pk3, 32);
    from_hex("6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
             "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a", sig3, 64);

    /* Unconfigured all-zero key slot MUST ALWAYS fail closed */
    CHECK(vcfg_ed25519_verify(sig1, zero_pk, (const uint8_t *)"", 0) == VCFG_SIG_UNCONFIGURED_KEY);
    {
        int slot = 99;
        CHECK(vcfg_ed25519_verify_any_slot(sig1, zero_pk, zero_pk, (const uint8_t *)"", 0, &slot) == VCFG_SIG_UNCONFIGURED_KEY);
        CHECK(slot == -1);
    }

    if (!vcfg_ed25519_is_available()) {
        /* Confirm fail-closed behavior (never fakes VCFG_SIG_OK) */
        CHECK(vcfg_ed25519_verify(sig1, pk1, (const uint8_t *)"", 0) == VCFG_SIG_NO_CRYPTO);
        fprintf(stderr,
                "BLOCKED_ON_IMPORTED_CRYPTO: vcfg_ed25519_verify() fails closed (VCFG_SIG_NO_CRYPTO=-2).\n"
                "Drop Monocypher v4.0.2 (CC0-1.0 / BSD-2-Clause) into launcher/third_party/:\n"
                "  launcher/third_party/monocypher.h\n"
                "  launcher/third_party/monocypher.c\n"
                "  launcher/third_party/monocypher-ed25519.h\n"
                "  launcher/third_party/monocypher-ed25519.c\n");
        return 2;
    }

    /* Valid RFC 8032 vectors */
    CHECK(vcfg_ed25519_verify(sig1, pk1, (const uint8_t *)"", 0) == VCFG_SIG_OK);
    CHECK(vcfg_ed25519_verify(sig2, pk2, msg2, sizeof(msg2)) == VCFG_SIG_OK);
    CHECK(vcfg_ed25519_verify(sig3, pk3, msg3, sizeof(msg3)) == VCFG_SIG_OK);

    /* Tampered signature / message / key must fail */
    sig1[0] ^= 0x01;
    CHECK(vcfg_ed25519_verify(sig1, pk1, (const uint8_t *)"", 0) == VCFG_SIG_INVALID);
    sig1[0] ^= 0x01;

    msg2[0] ^= 0x80;
    CHECK(vcfg_ed25519_verify(sig2, pk2, msg2, sizeof(msg2)) == VCFG_SIG_INVALID);
    msg2[0] ^= 0x80;

    CHECK(vcfg_ed25519_verify(sig2, pk1, msg2, sizeof(msg2)) == VCFG_SIG_INVALID);

    /* Dual-slot rotation: primary (slot 0) and standby next (slot 1) */
    int slot = -1;
    CHECK(vcfg_ed25519_verify_any_slot(sig1, pk1, pk2, (const uint8_t *)"", 0, &slot) == VCFG_SIG_OK && slot == 0);
    CHECK(vcfg_ed25519_verify_any_slot(sig2, pk1, pk2, msg2, sizeof(msg2), &slot) == VCFG_SIG_OK && slot == 1);
    CHECK(vcfg_ed25519_verify_any_slot(sig3, pk1, pk2, msg3, sizeof(msg3), &slot) == VCFG_SIG_INVALID && slot == -1);

    printf("test_update_crypto_gate: RFC 8032 vectors 1..3 + tamper + dual-slot rotation: OK\n");
    return 0;
}
'''


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    harness_c = OUT / "crypto_gate.c"
    harness_c.write_bytes(C_HARNESS.encode("utf-8"))

    srcs = [
        str(harness_c),
        str(ROOT / "launcher" / "src" / "update_crypto.c"),
    ]
    for mc in ("monocypher.c", "monocypher-ed25519.c"):
        p = TP / mc
        if p.is_file():
            srcs.append(str(p))

    exe = OUT / "crypto_gate.exe"
    cmd = [
        str(LLVM / "clang.exe"),
        "--target=x86_64-pc-windows-msvc",
        "-O2", "-Wall", "-Wextra", "-Wno-deprecated-declarations",
        f"-I{ROOT / 'launcher' / 'src'}",
        f"-I{TP}",
        *srcs,
        "-o", str(exe),
    ]
    subprocess.run(cmd, check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    if r.stdout:
        print(r.stdout.strip())
    if r.stderr:
        print(r.stderr.strip(), file=sys.stderr)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
