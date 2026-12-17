"""classic/gen_shaders.py on the net's shaders, with the instruction scheduler off: it spills the largest ones otherwise."""
import subprocess, sys, pathlib, runpy
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import gen_shaders
real = subprocess.run
def run(cmd, **kw):
    if "-filetype=asm" in cmd or "-filetype=obj" in cmd:
        cmd = cmd[:1] + ["-enable-misched=0"] + cmd[1:]
    return real(cmd, **kw)
gen_shaders.subprocess.run = run
gen_shaders.build(sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
