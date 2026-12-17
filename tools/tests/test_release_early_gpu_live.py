"""CUSA01004: release_early_gpu() must keep the GPU block once gpu_init() made it the live g_gpu."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN = (ROOT / "classic" / "source" / "main.c").read_text(encoding="utf-8")


def body(head):
    m = re.search(re.escape(head) + r"[^;{]*?\n\{\n(.*?)\n\}\n", MAIN, re.S)
    assert m, head
    return m.group(1)


class ReleaseEarlyGpuLive(unittest.TestCase):
    def test_live_block_kept_before_free(self):
        fn = body("static void release_early_gpu(void)")
        guard = re.search(r"if \(g_pre_gpu && \(g_gpu_state != 0 \|\| g_gpu == \(uint8_t \*\)g_pre_gpu\)\) \{\s*"
                          r'STAGE\("gpu block kept \(live\)[^\n]*\n\s*return;\s*\}', fn)
        self.assertIsNotNone(guard)
        self.assertLess(guard.start(), fn.index("free_dm_block("))

    def test_gpu_init_makes_pre_gpu_live(self):
        self.assertIn("g_gpu = (uint8_t *)addr;", MAIN)


if __name__ == "__main__":
    unittest.main()
