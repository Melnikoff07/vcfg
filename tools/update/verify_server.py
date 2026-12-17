#!/usr/bin/env python3
"""Check a published VCFG update channel the way a console sees it (read only, plain HTTP GET).

  python tools/update/verify_server.py --url http://<host>/vcfg/beta --pubkey-hex <64 hex> [--pubkey-hex <next>]
      [--expect-version 2.37-beta17] [--min-seq N]

Fetches manifest.json + manifest.sig + every blob, checks: HTTP 200 with Content-Length and no redirect /
chunked / content-encoding (the launcher refuses those), Ed25519 signature against one of the given public
keys, schema/channel/seq/files, each blob's size + SHA-256 + FSELF magic. Exit 0 = a console would accept it.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import sys
import tempfile
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish as pub  # noqa: E402


def get(url: str, limit: int) -> bytes:
    u = urllib.parse.urlsplit(url)
    if u.scheme != "http":
        raise RuntimeError("the launcher speaks plain HTTP only")
    c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=20)
    c.request("GET", u.path, headers={"Connection": "close"})
    r = c.getresponse()
    body = r.read(limit + 1)
    te, ce, cl = r.getheader("Transfer-Encoding"), r.getheader("Content-Encoding"), r.getheader("Content-Length")
    c.close()
    if r.status != 200:
        raise RuntimeError(f"{u.path}: HTTP {r.status} (the launcher follows no redirects)")
    if te or ce or cl is None:
        raise RuntimeError(f"{u.path}: needs Content-Length, no Transfer-Encoding/Content-Encoding (got {te}/{ce}/{cl})")
    if len(body) > limit or int(cl) != len(body):
        raise RuntimeError(f"{u.path}: size {len(body)} (limit {limit}, Content-Length {cl})")
    return body


def verify_sig(pub_hex: str, msg: bytes, sig: bytes) -> bool:
    raw = bytes.fromhex(pub_hex)
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        try:
            Ed25519PublicKey.from_public_bytes(raw).verify(sig, msg)
            return True
        except Exception:
            return False
    except ImportError:
        pass
    import subprocess
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        (t / "pub.der").write_bytes(pub.ED25519_SPKI_PREFIX + raw)
        (t / "m").write_bytes(msg)
        (t / "s").write_bytes(sig)
        r = subprocess.run([pub._find_openssl(), "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey",
                            str(t / "pub.der"), "-rawin", "-in", str(t / "m"), "-sigfile", str(t / "s")],
                           capture_output=True)
        return r.returncode == 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--pubkey-hex", action="append", required=True)
    ap.add_argument("--expect-version", default="")
    ap.add_argument("--min-seq", type=int, default=0)
    a = ap.parse_args(argv)
    base = a.url.rstrip("/")
    try:
        man = get(base + "/manifest.json", pub.MAX_MANIFEST)
        sig = get(base + "/manifest.sig", 64)
        if len(sig) != 64 or not any(verify_sig(k, man, sig) for k in a.pubkey_hex):
            raise RuntimeError("signature does not verify with the given public key(s)")
        m = json.loads(man)
        if m.get("schema") != "vcfg-update-v1" or m.get("channel") != "beta":
            raise RuntimeError("schema/channel")
        seq = int(m.get("seq") or 0)
        if seq <= 0 or seq <= a.min_seq:
            raise RuntimeError(f"seq {seq} (must be > {a.min_seq}): consoles would not take it")
        if a.expect_version and m.get("version") != a.expect_version:
            raise RuntimeError(f"version {m.get('version')!r} != {a.expect_version!r}")
        names = sorted(f["name"] for f in m["files"])
        if names != sorted(n for n, _ in pub.FILE_MAP):
            raise RuntimeError(f"files {names}")
        for f in m["files"]:
            data = get(f"{base}/blobs/{f['sha256']}", pub.MAX_BLOB)
            if len(data) != f["size"] or hashlib.sha256(data).hexdigest() != f["sha256"] or not data.startswith(pub.FSELF_MAGIC):
                raise RuntimeError(f"blob {f['name']} does not match the manifest")
    except Exception as exc:
        print(f"VERIFY FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"[VERIFY OK] version={m['version']} seq={seq} min_launcher_build={m['min_launcher_build']} "
          f"files={[(f['name'], f['size']) for f in m['files']]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
