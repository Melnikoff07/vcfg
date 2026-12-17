"""Static: the Docker build passes the host's source git sha into the PRX as -DVCFG_GIT_SHA (the work copy has no .git)."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def rd(*p: str) -> str:
    return ROOT.joinpath(*p).read_text(encoding="utf-8")


class TestDockerBuildGitSha(unittest.TestCase):
    def test_build_all_resolves_and_passes_sha(self) -> None:
        s = rd("tools", "docker-build", "build_all.sh")
        self.assertIn('git -C "$SRC" rev-parse --short=12 HEAD', s)
        self.assertIn("-dirty", s)
        self.assertIn('GITSHA=${GITSHA:-unknown}', s)
        self.assertIn('-e "VCFG_GIT_SHA=$GITSHA"', s)

    def test_build_inner_defines_sha_for_plugin_and_classic(self) -> None:
        s = rd("tools", "docker-build", "build_inner.sh")
        self.assertIn("GITSHA=${VCFG_GIT_SHA:-unknown}", s)
        self.assertEqual(s.count('"-DVCFG_GIT_SHA=$GITSHA"'), 2)   # plugin DEF + classic FL (dev classic reuses FL)
        self.assertLess(s.index('"-DVCFG_GIT_SHA=$GITSHA"'), s.index("# 2. Classic engine"))

    def test_windows_scripts_and_header_keep_the_define(self) -> None:
        self.assertIn("-DVCFG_GIT_SHA=$gitSha", rd("build.ps1"))
        self.assertIn("-DVCFG_GIT_SHA=$gitSha", rd("classic", "build.ps1"))
        h = rd("overlay", "vcfg_build.h")
        self.assertIn("VCFG_BSTR(VCFG_GIT_SHA)", h)


if __name__ == "__main__":
    unittest.main()
