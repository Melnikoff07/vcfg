/* Flat raw-.bin layout for the GoldHEN BinLoader path: the entry (_start, in .text.start) sits at file offset 0, so
   a loader that jumps to the first byte lands on it. No dynamic sections; the code is position-independent through
   RIP-relative addressing only (the build asserts .rela.dyn is empty), so no runtime relocation is needed. */
ENTRY(_start)
SECTIONS {
  . = 0;
  .text : {
    *(.text.start)
    *(.text .text.*)
  }
  .rodata : { *(.rodata .rodata.*) }
  .data : { *(.data .data.* .data.rel.ro .data.rel.ro.*) }
  .bss : { *(.bss .bss.*) *(COMMON) }
  /DISCARD/ : {
    *(.note .note.*) *(.comment) *(.eh_frame .eh_frame_hdr) *(.interp)
    *(.dynsym) *(.dynstr) *(.hash) *(.gnu.hash) *(.dynamic) *(.gnu.version*)
  }
}
