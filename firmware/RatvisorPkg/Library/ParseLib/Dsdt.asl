/* A machine's one PCI bus: configuration by the ports 0xcf8 and 0xcfc, the cards' registers in ports, and their tables of interrupt messages in the 64 KiB of the
   machine's memory that are the devices'. Where those are depends on its size: the firmware puts that in place of 0xb1ab0000. */
DefinitionBlock ("Dsdt.aml", "DSDT", 2, "RATVSR", "RATVISOR", 1)
{
    Scope (\_SB)
    {
        Device (PCI0)
        {
            Name (_HID, EisaId ("PNP0A03"))
            Name (_UID, Zero)
            Name (_BBN, Zero)
            Name (_CRS, ResourceTemplate ()
            {
                WordBusNumber (ResourceProducer, MinFixed, MaxFixed, PosDecode, 0, 0, 0, 0, 1)
                IO (Decode16, 0xcf8, 0xcf8, 1, 8)
                WordIO (ResourceProducer, MinFixed, MaxFixed, PosDecode, EntireRange, 0, 0x1000, 0xffff, 0, 0xf000)
                DWordMemory (ResourceProducer, PosDecode, MinFixed, MaxFixed, NonCacheable, ReadWrite, 0, 0xb1ab0000, 0xb1abffff, 0, 0x10000)
            })
        }
    }
}
