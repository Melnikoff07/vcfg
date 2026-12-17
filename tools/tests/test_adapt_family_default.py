#!/usr/bin/env python3
"""Static check: the f120 self-adapt writer (save_adapt_ini) never persists an early
reg_mode (1) or partial shave (1) for the CUSA11456 family; it keeps the family default 2/2.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN_C = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")


def save_adapt_body() -> str:
    m = re.search(r"\nstatic int save_adapt_ini\(", MAIN_C)
    assert m, "save_adapt_ini not found"
    end = MAIN_C.find("\n}\n", m.end())
    assert end > 0
    return MAIN_C[m.end():end]


def main() -> None:
    body = save_adapt_body()
    guard = body.find('vcfg_in_family(g_title_id, "CUSA11456")')
    assert guard >= 0, "family guard missing in save_adapt_ini"
    block = body[guard:body.find("}", guard)]
    assert re.search(r"ac\.shave_mode\s*=\s*2;", block), "family shave_mode not forced to 2"
    assert re.search(r"ac\.reg_mode\s*=\s*2;", block), "family reg_mode not forced to 2"
    # The guard must run after every branch that may set reg_mode=1 / shave_mode, and before the write.
    for setter in ("ac.reg_mode   = (g_cfg.reg_mode > 0)", "ac.reg_mode = 1;"):
        pos = body.find(setter)
        assert 0 <= pos < guard, f"setter not before family guard: {setter}"
    write = body.find('"reg_mode = %d\\n"')
    assert write > guard, "family guard must precede the reg_mode write"
    # Other titles keep their writer: the guard must be family-only.
    assert body.count("ac.reg_mode   = 2;") == 1
    print("test_adapt_family_default: PASS")


if __name__ == "__main__":
    main()
