# VCFG Beta Self-Update: Static Server Contract & Release Playbook

## 1. Static Server Layout (Plain HTTP)
Any static HTTP server (`nginx`, `Caddy`, `Apache`, `S3`, or `python -m http.server`) can serve `/vcfg/beta/`:

```text
/var/www/vcfg/beta/
  manifest.json            # UTF-8 JSON (<= 16 KiB), LF endings
  manifest.sig             # 64-byte raw Ed25519 signature over manifest.json bytes
  blobs/
    <64-char-sha256>       # Content-addressed FSELF .prx binaries (deduplicated)
```

Plain HTTP is safe against network MITM and compromised servers because the launcher verifies the Ed25519 signature over raw `manifest.json` bytes against compiled-in public keys (`launcher/src/update_keys.h`) BEFORE parsing, and verifies exact size + FSELF magic + SHA-256 of all three `.new` blobs before switching live files.

## 2. One-Time Key Generation (Outside Git!)
```powershell
python tools/update/keygen.py --out-dir C:\vcfg-keys
```
- Paste the generated `k_update_pk_primary[32]` and `k_update_pk_next[32]` arrays into `launcher/src/update_keys.h`.
- Move `C:\vcfg-keys\vcfg_update_next_priv.pem` **offline** (encrypted USB / password manager).
- Keep `C:\vcfg-keys\vcfg_update_primary_priv.pem` outside the repo and outside any publish `--out` directory.
- `launcher/build_pkg.ps1` refuses to build the public PKG if `k_update_pk_primary` is all-zero or Monocypher is not linked, and prints the packaged key fingerprint (`pub=` + `sha256=`).

## 3. Publishing a Beta Plugin Update
Build both release plugins from a clean commit first (`build.ps1` and `classic/build.ps1` write `build/build_record.json` with HEAD commit, `VERSION`, size, and SHA-256). Always upload `blobs/` **before** `manifest.json` and `manifest.sig`:
```powershell
python tools/update/publish.py `
  --tree E:\ngfg\work\release `
  --key C:\vcfg-keys\vcfg_update_primary_priv.pem `
  --min-launcher-build 1795000000 `
  --changelog "Improved pacing stability on 2-buffer titles" `
  --changelog-ru "Улучшена стабильность темпа кадров в играх с 2 буферами" `
  --out C:\vcfg-publish
```

## 4. Key-Leak Response Procedure
If `vcfg_update_primary_priv.pem` leaks:
1. Retrieve offline `vcfg_update_next_priv.pem` (already trusted by Slot 1 in existing launchers).
2. Publish a clean update signed with `next`.
3. Ship a new launcher PKG that promotes `next` to `k_update_pk_primary` and installs a brand-new offline `k_update_pk_next` (revoking the leaked primary key permanently).
