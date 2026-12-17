#!/usr/bin/env python3
"""Source-level checks: the launcher header shows the anonymous console id as "VCFG ID: XXXXXXXX" (GitHub issue #10).

Testers paste that id in Discord; tools/telemetry_server/lookup.py --cid finds their sessions and report files.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys

SRC = Path(__file__).resolve().parents[2] / "launcher" / "src"


def main() -> int:
    app_h = (SRC / "app.h").read_text()
    app_c = (SRC / "app.c").read_text()
    main_c = (SRC / "main.c").read_text()

    # appended at the end of App: host harnesses keep their layout
    assert re.search(r"char console_id\[12\];[^\n]*\n\} App;", app_h), "console_id must be the last App field"

    hdr = app_c[app_c.index("static int draw_header("):]
    hdr = hdr[:hdr.index("\n}\n")]
    assert 'char id[24] = "VCFG ID: "; cat(id, a->console_id);' in hdr, "exact 'VCFG ID: ' prefix"
    assert '"Paste this ID in Discord when you report a problem"' in hdr, "hint line"
    assert "if (a->console_id[0])" in hdr, "nothing drawn without an id"

    # filled once at start from /data/vcfg_cid, upper-cased (the file and the session JSON keep lower case)
    m = re.search(r"get_anon_console_id\(a->console_id, sizeof\(a->console_id\)\);\n(.*)\n(.*)\n", main_c)
    assert m, "main() must fill a->console_id"
    assert "*p >= 'a' && *p <= 'f'" in m.group(1) and "*p - 32" in m.group(1), "upper-case hex"
    assert 'vlog("VCFG ID: %s\\n", a->console_id);' in m.group(2), "id in the launcher log"
    assert main_c.index("get_anon_console_id(a->console_id") > main_c.index("int main(void)"), "fill in main()"
    print("test_launcher_vcfg_id: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
