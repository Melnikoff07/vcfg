# Builds the physhm creator (stage B) as own code, no SDK and no libc (creator.c only).
# Outputs in build/physhm_creator/:
#   physhm_creator.elf  - ELF for an ELF loader that runs payloads as separate processes (ps4-payload-dev/elfldr, 9021)
#   physhm_creator.bin  - raw flat binary, entry at file offset 0, for the GoldHEN BinLoader on port 9090 (recommended)
# The build asserts the object emits no relocations (empty .rela.dyn, no GOT), so the .bin needs no runtime fixups.
$ErrorActionPreference = 'Stop'
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$cfg = Get-Content (Join-Path $root 'config.json') -Raw | ConvertFrom-Json
$ll = $cfg.llvm_bin
$out = Join-Path $root 'build/physhm_creator'
New-Item -ItemType Directory -Path $out -Force | Out-Null
function Run([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe exited with $LASTEXITCODE" }
}

Run "$ll/clang.exe" @('--target=x86_64-pc-freebsd12-elf', '-O1', '-fPIE', '-ffreestanding', '-fno-builtin', '-nostdlib',
    '-fno-stack-protector', '-fno-asynchronous-unwind-tables', '-fvisibility=hidden', '-Wall', '-Wextra', '-Werror',
    '-c', "$PSScriptRoot/creator.c", '-o', "$out/creator.o")

# ELF (elfldr path)
Run "$ll/ld.lld.exe" @("$out/creator.o", '-o', "$out/physhm_creator.elf", '-m', 'elf_x86_64', '-pie', '--no-dynamic-linker',
    '-static', '-e', '_start', '-z', 'max-page-size=0x4000', '--build-id=none')

# Assert no relocations and no GOT: the raw .bin needs none, and a static ops table would have forced one.
$rel = & "$ll/llvm-readelf.exe" @('-r', "$out/physhm_creator.elf") 2>&1 | Out-String
if ($rel -match 'R_X86_64_RELATIVE' -or $rel -match 'R_X86_64_GLOB_DAT' -or $rel -match 'R_X86_64_JUMP_SLOT') {
    throw "creator has runtime relocations - raw .bin would not load:`n$rel"
}
$sec = & "$ll/llvm-readelf.exe" @('-S', "$out/physhm_creator.elf") 2>&1 | Out-String
if ($sec -match '\.got' -or $sec -match '\.rela\.dyn') { throw "creator has a GOT or .rela.dyn:`n$sec" }
Write-Host "reloc check: no R_X86_64_RELATIVE / GOT / .rela.dyn"

# Raw flat binary (GoldHEN BinLoader path): entry at offset 0.
Run "$ll/ld.lld.exe" @("$out/creator.o", '-o', "$out/physhm_creator.bin", '-m', 'elf_x86_64', '-e', '_start',
    '--oformat', 'binary', '-T', "$PSScriptRoot/raw.ld", '--build-id=none')

# whereami (step 0): same own-code, relocation-free recipe; raw .bin only (entry at offset 0).
Run "$ll/clang.exe" @('--target=x86_64-pc-freebsd12-elf', '-O1', '-fPIE', '-ffreestanding', '-fno-builtin', '-nostdlib',
    '-fno-stack-protector', '-fno-asynchronous-unwind-tables', '-fvisibility=hidden', '-Wall', '-Wextra', '-Werror',
    '-c', "$PSScriptRoot/whereami.c", '-o', "$out/whereami.o")
Run "$ll/ld.lld.exe" @("$out/whereami.o", '-o', "$out/whereami.elf", '-m', 'elf_x86_64', '-pie', '--no-dynamic-linker',
    '-static', '-e', '_start', '-z', 'max-page-size=0x4000', '--build-id=none')
$relw = & "$ll/llvm-readelf.exe" @('-r', "$out/whereami.elf") 2>&1 | Out-String
if ($relw -match 'R_X86_64_RELATIVE' -or $relw -match 'R_X86_64_GLOB_DAT' -or $relw -match 'R_X86_64_JUMP_SLOT') {
    throw "whereami has runtime relocations:`n$relw"
}
Run "$ll/ld.lld.exe" @("$out/whereami.o", '-o', "$out/whereami.bin", '-m', 'elf_x86_64', '-e', '_start',
    '--oformat', 'binary', '-T', "$PSScriptRoot/raw.ld", '--build-id=none')

foreach ($f in @("$out/physhm_creator.elf", "$out/physhm_creator.bin", "$out/whereami.bin")) {
    $i = Get-Item $f
    Write-Host ("{0}  {1} bytes  SHA256 {2}" -f $i.Name, $i.Length, (Get-FileHash $f -Algorithm SHA256).Hash)
}
