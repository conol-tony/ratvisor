/* The foreign half of the hypervisor image: the assembly layer and the stubs that `rattle imports`
 * writes. `rattle link` then adds the Rattle code after it. */
ENTRY(rv_entry)
SECTIONS
{
  . = 0x10000000;
  .text : { *(.text.entry) *(.text .text.*) }
  .rattle.imports : { KEEP(*(.rattle.imports)) }
  . = ALIGN(4096);
  .rodata : { *(.rodata .rodata.*) }
  .init_array : {
    __init_array_start = .;
    KEEP(*(SORT_BY_NAME(.init_array.*)))
    KEEP(*(.init_array))
    __init_array_end = .;
  }
  . = ALIGN(4096);
  .data : { *(.data .data.*) }
  .bss : { *(.bss .bss.*) *(COMMON) }
  /DISCARD/ : { *(.note.*) *(.comment) *(.eh_frame*) }
}
