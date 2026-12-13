## Summary

<!-- What does this change do, and why? Use CUSA IDs, not game names. -->

## Tested on

- CUSA IDs tested:
- Console model (Base / Slim / Pro):
- VCFG version or build:
- FG mode (Quality / Fast / Sharp):

<!-- Write "host tests only" if you did not test on a console. -->

## Checks run

- [ ] `python tools/tests/test_lowmem_valve.py`
- [ ] `python tools/tests/test_real_traces.py`
- [ ] Other host tests for the changed area (list them):
- [ ] Build: `build.ps1`, `classic/build.ps1` or the Docker build (`tools/docker-build/`)

## Checklist

- [ ] No game names. CUSA IDs only.
- [ ] No PSN IDs, IP addresses or other personal data in code, logs or screenshots.
- [ ] Shader changes are regenerated from IR. No text edits in generated shader arrays.
- [ ] Memory is freed or unregistered only after GPU, command and scanout work is retired.
- [ ] Docs and the compatibility page are updated if behavior changes (`python tools/compat_table.py`).
- [ ] Host trace results and console results are described separately.
