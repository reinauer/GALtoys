# GAL toys

This repostitory contains some random GAL toys.

## GALex

Mount a socket on top and a PLCC plug on the bottom, or just a socket on the
bottom. This board exposes all GAL signals on pin headers surrounding the chip.

<a href="images/GALex_top.png">
<img src="images/GALex_top.png" width="256">
</a>
<a href="images/GALex_bottom.png">
<img src="images/GALex_bottom.png" width="256">
</a>

## GALpowerup

GAL interposer that connects pin 1 to VCC and 8, 15 and 22 to GND. Mount a
socket on top and a PLCC plug on the bottom.

<a href="images/GALpowerup_top.png">
<img src="images/GALpowerup_top.png" width="256">
</a>
<a href="images/GALpowerup_bottom.png">
<img src="images/GALpowerup_bottom.png" width="256">
</a>

## GALdurino-T76

Experimental standalone GAL16V8/GAL20V8 reader for the XGecu T76, using
the protected-read technique from [Galdurino](https://gitlab.com/MHeinrichs/galdurino).
Includes the TestGND FPGA image, raw capture and JEDEC export, and an
empty-socket measurement mode. Physical GAL readback is not yet validated.
See [GALdurino-T76/README.md](GALdurino-T76/README.md).

## JEDi

JEDi fixes problematic JED files so they can be used across different
programmers and programming software, including minipro and GALEP. It
converts non-standard files into compatible JEDEC formats, repairing
formatting, missing records and checksums while preserving fuse data.
See [JEDi/README.md](JEDi/README.md).

