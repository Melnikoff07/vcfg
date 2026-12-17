# Builds vctl (tools/vctl/vctl.c) as own code, no SDK and no libc: a raw flat binary with the entry at file offset 0
# for the GoldHEN BinLoader on port 9090. Same recipe as tools/physhm_creator; the build asserts no relocations / GOT.
$ErrorActionPreference = 'Stop'
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$cfg = Get-Content (Join-Path $root 'config.json') -Raw | ConvertFrom-Json
$ll = $cfg.llvm_bin
$out = Join-Path $root 'build/vctl'
New-Item -ItemType Directory -Path $out -Force | Out-Null
function Run([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe exited with $LASTEXITCODE" }
}
Run "$ll/clang.exe" @('--target=x86_64-pc-freebsd12-elf', '-O1', '-fPIE', '-ffreestanding', '-fno-builtin', '-nostdlib',
    '-fno-stack-protector', '-fno-asynchronous-unwind-tables', '-fvisibility=hidden', '-Wall', '-Wextra', '-Werror',
    '-c', "$PSScriptRoot/vctl.c", '-o', "$out/vctl.o")
Run "$ll/ld.lld.exe" @("$out/vctl.o", '-o', "$out/vctl.elf", '-m', 'elf_x86_64', '-pie', '--no-dynamic-linker',
    '-static', '-e', '_start', '-z', 'max-page-size=0x4000', '--build-id=none')
$rel = & "$ll/llvm-readelf.exe" @('-r', "$out/vctl.elf") 2>&1 | Out-String
if ($rel -match 'R_X86_64_RELATIVE' -or $rel -match 'R_X86_64_GLOB_DAT' -or $rel -match 'R_X86_64_JUMP_SLOT') {
    throw "vctl has runtime relocations - raw .bin would not load:`n$rel"
}
$sec = & "$ll/llvm-readelf.exe" @('-S', "$out/vctl.elf") 2>&1 | Out-String
if ($sec -match '\.got' -or $sec -match '\.rela\.dyn') { throw "vctl has a GOT or .rela.dyn:`n$sec" }
Write-Host "reloc check: no R_X86_64_RELATIVE / GOT / .rela.dyn"
Run "$ll/ld.lld.exe" @("$out/vctl.o", '-o', "$out/vctl.bin", '-m', 'elf_x86_64', '-e', '_start',
    '--oformat', 'binary', '-T', (Join-Path $root 'tools/physhm_creator/raw.ld'), '--build-id=none')
# the command slot (vc_slot in vctl.c): its marker must be in the flat image EXACTLY once; the PC writes the command
# over it at this offset in its in-memory copy of the verified bytes
$bytes = [IO.File]::ReadAllBytes("$out/vctl.bin")
$mark = [Text.Encoding]::ASCII.GetBytes('@VCTL-COMMAND-SLOT@')
$hits = @()
for ($p = 0; $p -le $bytes.Length - $mark.Length; $p++) {
    $ok = $true
    for ($q = 0; $q -lt $mark.Length; $q++) { if ($bytes[$p + $q] -ne $mark[$q]) { $ok = $false; break } }
    if ($ok) { $hits += $p }
}
if ($hits.Count -ne 1) { throw "the command slot marker occurs $($hits.Count) times in vctl.bin (must be exactly once)" }
$slot = $hits[0]
if ($slot + 128 -gt $bytes.Length) { throw "the command slot at $slot does not fit in vctl.bin ($($bytes.Length) bytes)" }
for ($q = $mark.Length; $q -lt 128; $q++) { if ($bytes[$slot + $q] -ne 0) { throw "the command slot at $slot is not marker + zeros" } }
Write-Host "command slot: marker once, at offset $slot"
# both hashes and the slot go to a TRACKED file: a reviewer can rebuild and compare, the test and the PC refuse any
# other set
$hs = (Get-FileHash "$PSScriptRoot/vctl.c" -Algorithm SHA256).Hash.ToLower()
$hb = (Get-FileHash "$out/vctl.bin" -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$PSScriptRoot/BUILD.sha256", "$hs  vctl.c`n$hb  vctl.bin`n$slot  slot`n")
$i = Get-Item "$out/vctl.bin"
Write-Host ("{0}  {1} bytes  SHA256 {2}" -f $i.Name, $i.Length, (Get-FileHash "$out/vctl.bin" -Algorithm SHA256).Hash)
