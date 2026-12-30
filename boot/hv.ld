/* The foreign half of the hypervisor image: the assembly layer and the stubs that `rattle imports`
 * writes. `rattle link` then adds the Rattle code after it. */
ENTRY(rv_entry)
SECTIONS
{
  . = 0x10000000;
  .text : { *(.text.entry) *(.text .text.*) }
  .rattle.imports : { KEEP(*(.rattle.imports)) }
  . = ALIGN(4096);
  /* The constants, the code that runs once, before rv_main (`microcode`), and the list of constructors come
     after the tables, in the rest of their last page: elsewhere they would take a page more. The host maps
     all of the image alike, and so does the firmware, which has it in memory of one kind. */
  .data : { *(.data .data.*) *(.rodata .rodata.*) *(.microcode) }
  .init_array : {
    __init_array_start = .;
    KEEP(*(SORT_BY_NAME(.init_array.*)))
    KEEP(*(.init_array))
    __init_array_end = .;
  }
  .bss : { *(.bss .bss.*) *(COMMON) }
  /DISCARD/ : { *(.note.*) *(.comment) *(.eh_frame*) }
}
