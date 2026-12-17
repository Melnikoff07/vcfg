#!/usr/bin/env python3
"""boot-<TITLE>.txt frame stamp vs the launcher's update health check.

The launcher (update_client.c, vcfg_update_health) calls a title "did not reach its first frame" when no line of its
boot log carries a frame number above 0, and then offers a rollback of the update. A title that presents through the
video-out submit path never moves g_flips, so the stamp must be the larger of g_flips and g_vo_submit_flips
(field case 2026-12-08: CUSA01113, every line f:0 on beta16 and beta17, false rollback offer after the update).
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
bs = (ROOT / "classic" / "source" / "boot_stage.h").read_text(encoding="utf-8")
uc = (ROOT / "launcher" / "src" / "update_client.c").read_text(encoding="utf-8")
main_c = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")

fails = []


def check(name, ok):
    print(("PASS  " if ok else "FAIL  ") + name)
    if not ok:
        fails.append(name)


helper = bs[bs.index("static inline uint32_t boot_stage_flips(void)"):]
helper = helper[:helper.index("\n}\n") + 3]
check("helper reads both counters", "g_flips" in helper and "g_vo_submit_flips" in helper)
check("helper returns the larger one", re.search(r"return a > b \? a : b;", helper) is not None)

fn = bs[bs.index("static void boot_stage(const char *fmt, ...)\n{"):]
stamp = fn[fn.index('"%5llu.%03llu [t:%d f:%u] %s\\n"'):]
stamp = stamp[:stamp.index(";")]
check("the line stamp uses the helper", "boot_stage_flips()" in stamp)
check("the line stamp no longer uses g_flips alone", re.search(r"\bg_flips\b", stamp) is None)

# both counters exist before boot_stage.h is included
check("g_vo_submit_flips is declared before the include",
      main_c.index("g_vo_submit_flips = 0;") < main_c.index('#include "boot_stage.h"'))

# the launcher rule this protects: max of " f:<n>]" over the boot log, 0 = no frame
check("launcher still reads ' f:<n>]'", 'strstr(p, " f:")' in uc and "if (flips == 0) {" in uc)


def max_flips(txt):   # the launcher's upd_boot_max_flips
    return max([int(x) for x in re.findall(r" f:(\d+)\]", txt)] or [0])


old_log = "    2.093 [t:1 f:0] plugin_load enter\n    9.625 [t:1 f:0] safe mode frame 0: check\n"
new_log = "    2.093 [t:1 f:0] plugin_load enter\n    9.625 [t:1 f:120] safe mode frame 0: check\n"
check("model: the old stamp reads as no frame", max_flips(old_log) == 0)
check("model: the new stamp reads as a started game", max_flips(new_log) == 120)

print("%d checks, %d failed" % (8, len(fails)))
sys.exit(1 if fails else 0)
