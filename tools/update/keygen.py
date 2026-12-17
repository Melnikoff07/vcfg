#!/usr/bin/env python3
"""Generate Ed25519 signing keypairs for VCFG beta self-update.

Generates TWO keypairs by default:
  1. primary - active release signing key (used by tools/update/publish.py)
  2. next    - offline standby key compiled into Slot 1 of launcher/src/update_keys.h
               for emergency rotation if the primary private key ever leaks.

SECURITY RULES:
  - Private keys MUST NEVER be stored inside a git repository. This script refuses
    any --out-dir located inside a git working tree.
  - Keep `vcfg_update_next_priv.pem` OFFLINE (encrypted USB / password manager, not
    on the build host).
  - Copy ONLY the generated 32-byte PUBLIC key arrays into launcher/src/update_keys.h.

Uses Python `cryptography` if installed, otherwise the system `openssl` 3.x CLI
(zero hand-rolled cryptography).
"""
from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")


def is_inside_git_repo(path: Path) -> bool:
    cur = path.resolve()
    for p in (cur, *cur.parents):
        if (p / ".git").exists():
            return True
    return False


def _find_openssl() -> str:
    exe = shutil.which("openssl")
    if exe:
        return exe
    for cand in (
        r"C:\Program Files\Git\mingw64\bin\openssl.exe",
        r"C:\Program Files\Git\usr\bin\openssl.exe",
    ):
        if Path(cand).is_file():
            return cand
    raise RuntimeError("Neither Python 'cryptography' nor 'openssl' CLI was found")


def generate_ed25519_keypair() -> tuple[bytes, bytes, bytes]:
    """Return (priv_pem_bytes, pub_pem_bytes, raw_pub_32_bytes)."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        priv = Ed25519PrivateKey.generate()
        pub = priv.public_key()
        priv_pem = priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        pub_pem = pub.public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        raw_pub = pub.public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        assert len(raw_pub) == 32
        return priv_pem, pub_pem, raw_pub
    except ImportError:
        pass

    openssl = _find_openssl()
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        priv_p = td_p / "priv.pem"
        pub_p = td_p / "pub.pem"
        pub_der_p = td_p / "pub.der"
        subprocess.run(
            [openssl, "genpkey", "-algorithm", "ED25519", "-out", str(priv_p)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [openssl, "pkey", "-in", str(priv_p), "-pubout", "-out", str(pub_p)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [openssl, "pkey", "-in", str(priv_p), "-pubout", "-outform", "DER", "-out", str(pub_der_p)],
            check=True,
            capture_output=True,
        )
        der = pub_der_p.read_bytes()
        if len(der) != 44 or not der.startswith(ED25519_SPKI_PREFIX):
            raise RuntimeError(f"Unexpected Ed25519 SPKI DER length/prefix ({len(der)} bytes)")
        raw_pub = der[12:]
        return priv_p.read_bytes(), pub_p.read_bytes(), raw_pub


def format_c_array(name: str, raw: bytes) -> str:
    rows = []
    for i in range(0, 32, 8):
        rows.append("    " + ", ".join(f"0x{b:02x}" for b in raw[i : i + 8]))
    return f"static const uint8_t {name}[32] = {{\n" + ",\n".join(rows) + "\n};"


def write_private_file(path: Path, data: bytes) -> None:
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite existing key file: {path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate Ed25519 signing keys for VCFG beta self-update")
    ap.add_argument("--out-dir", required=True, help="Directory OUTSIDE any git repo to store key files")
    ap.add_argument("--single", action="store_true", help="Generate only the primary key (omit standby next key)")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir).resolve()
    if is_inside_git_repo(out_dir):
        print(f"ERROR: refusing to write private keys inside a git repository: {out_dir}", file=sys.stderr)
        print("Choose an external directory such as C:\\vcfg-keys or ~/vcfg-keys.", file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    slots = ["primary"] if args.single else ["primary", "next"]
    pubs: dict[str, bytes] = {}

    for slot in slots:
        priv_pem, pub_pem, raw_pub = generate_ed25519_keypair()
        priv_path = out_dir / f"vcfg_update_{slot}_priv.pem"
        pub_path = out_dir / f"vcfg_update_{slot}_pub.pem"
        hex_path = out_dir / f"vcfg_update_{slot}_pub.hex"
        write_private_file(priv_path, priv_pem)
        pub_path.write_bytes(pub_pem)
        hex_path.write_bytes((raw_pub.hex() + "\n").encode("ascii"))
        pubs[slot] = raw_pub
        print(f"[KEYGEN OK] {slot}: pub={raw_pub.hex()}")
        print(f"            priv={priv_path}")

    next_raw = pubs.get("next", bytes(32))
    snippet = (
        "// Generated by tools/update/keygen.py - paste into launcher/src/update_keys.h\n"
        + format_c_array("k_update_pk_primary", pubs["primary"])
        + "\n\n"
        + format_c_array("k_update_pk_next", next_raw)
        + "\n"
    )
    snip_path = out_dir / "update_keys_snippet.h"
    snip_path.write_bytes(snippet.encode("ascii"))

    print("\n=== PASTE INTO launcher/src/update_keys.h ===")
    print(snippet)
    print("=== KEY HANDLING & LEAK PLAYBOOK ===")
    print("1. NEVER copy *_priv.pem into the repository (.gitignore blocks *.pem / *.key).")
    if os.name == "nt":
        print(f'2. Lock NTFS ACLs: icacls "{out_dir}" /inheritance:r /grant:r "%USERNAME%:(OI)(CI)F"')
    else:
        print(f"2. Verify permissions: chmod 700 {out_dir} && chmod 600 {out_dir}/*_priv.pem")
    print("3. Move vcfg_update_next_priv.pem OFFLINE (USB / password manager); keep only primary on the release PC.")
    print("4. If primary leaks: sign the next release with vcfg_update_next_priv.pem, then ship a new PKG")
    print("   replacing k_update_pk_primary with next and installing a fresh offline next key.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
