#!/usr/bin/env python3
"""Verify Ed25519 update public key & Monocypher verifier for public PKG builds.

Checks enforced by launcher/build_pkg.ps1:
  1. Pre-compile:
     - launcher/src/update_keys.h release branch (#else) defines a 32-byte non-zero k_update_pk_primary.
     - All 4 Monocypher v4.0.2 files exist in launcher/third_party/.
  2. Post-link (--elf <launcher.elf> --llvm-nm <llvm-nm.exe>):
     - `crypto_ed25519_check` is a defined symbol in launcher.elf (verifier actually linked).
     - Exact 32 bytes of k_update_pk_primary (and k_update_pk_next if non-zero) appear in launcher.elf.
     - Prints packaged key hex and SHA-256 fingerprint.
"""
from __future__ import annotations

import argparse
import hashlib
import pathlib
import re
import subprocess
import sys

MONOCYPHER_FILES = (
    "monocypher.h",
    "monocypher.c",
    "monocypher-ed25519.h",
    "monocypher-ed25519.c",
)

ARRAY_RE = re.compile(
    r"static\s+const\s+uint8_t\s+(k_update_pk_(?:primary|next))\s*\[\s*32\s*\]\s*=\s*\{([^}]+)\}",
    re.MULTILINE,
)


def parse_key_arrays(header_text: str) -> dict[str, bytes]:
    # Inspect the release (#else) branch when guarded by VCFG_TEST_KEYS_HEADER.
    else_idx = header_text.find("#else")
    section = header_text[else_idx:] if else_idx >= 0 else header_text
    found: dict[str, bytes] = {}
    for m in ARRAY_RE.finditer(section):
        name = m.group(1)
        tokens = [t.strip() for t in m.group(2).split(",") if t.strip()]
        vals = []
        for tok in tokens:
            # Strip inline comments if any
            tok = re.sub(r"//.*", "", tok).strip()
            tok = re.sub(r"/\*.*?\*/", "", tok).strip()
            if not tok:
                continue
            v = int(tok, 0)
            if v < 0 or v > 255:
                raise RuntimeError(f"{name}: byte value out of range: {tok}")
            vals.append(v)
        if len(vals) != 32:
            raise RuntimeError(f"{name}: expected 32 bytes, got {len(vals)}")
        found[name] = bytes(vals)
    return found


def check_pre(keys_header: pathlib.Path, third_party: pathlib.Path) -> tuple[bytes, bytes]:
    if not keys_header.is_file():
        raise RuntimeError(f"Missing keys header: {keys_header}")
    keys = parse_key_arrays(keys_header.read_text(encoding="utf-8"))
    if "k_update_pk_primary" not in keys:
        raise RuntimeError(f"k_update_pk_primary[32] not found in {keys_header}")
    pk_primary = keys["k_update_pk_primary"]
    pk_next = keys.get("k_update_pk_next", bytes(32))
    if pk_primary == bytes(32):
        raise RuntimeError(
            "Refusing to build public PKG with all-zero k_update_pk_primary in launcher/src/update_keys.h.\n"
            "Generate keys outside git (`python tools/update/keygen.py --out-dir C:\\vcfg-keys`) "
            "and paste k_update_pk_primary / k_update_pk_next into launcher/src/update_keys.h."
        )
    missing = [f for f in MONOCYPHER_FILES if not (third_party / f).is_file()]
    if missing:
        raise RuntimeError(
            f"Refusing to build public PKG without Monocypher Ed25519 verifier in {third_party}: "
            f"missing {', '.join(missing)}"
        )
    return pk_primary, pk_next


def check_linked_elf(elf_path: pathlib.Path, llvm_nm: pathlib.Path, pk_primary: bytes, pk_next: bytes) -> None:
    if not elf_path.is_file():
        raise RuntimeError(f"Linked ELF not found: {elf_path}")
    if not llvm_nm.is_file():
        raise RuntimeError(f"llvm-nm not found: {llvm_nm}")
    r = subprocess.run([str(llvm_nm), "--defined-only", str(elf_path)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"llvm-nm failed on {elf_path}: {r.stderr.strip()}")
    defined_syms = set()
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            defined_syms.add(parts[2])
    if "crypto_ed25519_check" not in defined_syms:
        raise RuntimeError(
            f"Verifier symbol 'crypto_ed25519_check' is NOT linked into {elf_path}!"
        )
    elf_bytes = elf_path.read_bytes()
    if pk_primary not in elf_bytes:
        raise RuntimeError(f"k_update_pk_primary bytes were NOT found inside {elf_path}!")
    if pk_next != bytes(32) and pk_next not in elf_bytes:
        raise RuntimeError(f"k_update_pk_next bytes were NOT found inside {elf_path}!")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate packaged Ed25519 update keys & verifier")
    ap.add_argument("--keys-header", required=True, help="Path to launcher/src/update_keys.h")
    ap.add_argument("--third-party", required=True, help="Path to launcher/third_party")
    ap.add_argument("--elf", default="", help="Optional linked launcher.elf to verify symbol + key embedding")
    ap.add_argument("--llvm-nm", default="", help="Path to llvm-nm executable (required with --elf)")
    args = ap.parse_args(argv)

    try:
        pk0, pk1 = check_pre(pathlib.Path(args.keys_header), pathlib.Path(args.third_party))
        if args.elf:
            if not args.llvm_nm:
                raise RuntimeError("--llvm-nm is required when --elf is specified")
            check_linked_elf(pathlib.Path(args.elf), pathlib.Path(args.llvm_nm), pk0, pk1)
    except Exception as exc:
        print(f"PKG UPDATE KEY CHECK FAILED: {exc}", file=sys.stderr)
        return 1

    fp0 = hashlib.sha256(pk0).hexdigest()
    print(f"[PKG UPDATE KEY] primary pub={pk0.hex()}")
    print(f"[PKG UPDATE KEY] primary sha256={fp0}")
    if pk1 != bytes(32):
        fp1 = hashlib.sha256(pk1).hexdigest()
        print(f"[PKG UPDATE KEY] next    pub={pk1.hex()}")
        print(f"[PKG UPDATE KEY] next    sha256={fp1}")
    else:
        print("[PKG UPDATE KEY] next    disabled (all-zero)")
    if args.elf:
        print(f"[PKG UPDATE KEY] verifier=crypto_ed25519_check linked in {pathlib.Path(args.elf).name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
