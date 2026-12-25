# Watchdogs, crash restarts and kernel messages without a serial console

## `uart1 0x68` and the PIC
The board has a small controller (PIC) on the second serial port for fan, lights and power. `uart1` is a
QNAP command in U-Boot that sends one byte to it.

| Byte | Meaning | Source |
|---|---|---|
| `0x68` (104) | start a 5-minute timer; when it runs out, the PIC resets the board | QNAP's scripts: `check_bootcmd.sh` ("add pic watch dog timer 5 min, time out reboot"), `reboot` ("enable pic watch dog timer 5 min,reboot") |
| `0x67` (103) | stop that timer | `init_hardware.sh` ("disable pic watch dog"); QNAP's answer in [Debian bug 693263](https://bugs.debian.org/cgi-bin/bugreport.cgi?bug=693263): it exists to catch hangs in U-Boot, and the byte is harmless on models without it |

It is real on the TS-219P II, where it broke the Debian installer. **On the TS-219P+ it did nothing**: `pic_raw 104` was
sent under QTS on 24 December 2026, and the NAS ran on for more than 7 minutes. Somebody with another TS-219P+ reports the
same. So nothing here depends on it. We still send `0x68` first, as the stock settings do, and our system sends `0x67`
early, in case another unit has it.

One trap: U-Boot's `uart1` always reports failure. In a `run a b` list everything after it would be skipped.

## The chip's own watchdog
- A 32-bit counter at 200 MHz: 21 s at most. When it runs out, the chip pulls the same reset line as a
  normal restart. **Tested on a real NAS**: with the program that feeds it frozen under QTS, the box reset
  after about 20 s and came back by itself.
- U-Boot arms it right before the jump: timer control `f1020300` = `3`, counter `f1020324` = all ones, reset
  enable `f1020108` = `2`, timer control = `13`. The `3` is what U-Boot itself has there for its own timer.
  If `bootm` returns, it is switched off again, so QTS never inherits it.
- Linux finds it running (`orion_wdt` checks exactly these two bits) and feeds it until a program opens
  `/dev/watchdog0`, but for 120 s at most (`watchdog.open_timeout=120` on the command line). After that the
  program has to feed it.

What an image needs: `ORION_WATCHDOG=y`, `WATCHDOG_HANDLE_BOOT_ENABLED=y`, a program that opens the
watchdog within 2 minutes, and **less than 21 s until the driver runs**. The clock starts before `bootm`:

| Part | Time |
|---|---|
| U-Boot checks the image once more and copies it, byte by byte and with the data cache off | **estimate**: 0.3 to 0.5 s per MB |
| unpacking | **measured on a real NAS** with `unxz-time`: 1.3 s for a 3.4 MB kernel (11.2 MB unpacked) |
| kernel start up to the driver | estimate: 2 to 4 s |

Rule for an image: `unxz-time` result + 0.5 s per MB + 4 s must stay under 15 s. Example: 3 s + 3.5 s + 4 s for an image
of 7 MB is fine. To measure it, build the program with a kernel source and run it on the NAS, also under QTS:

    boot/tests/unxz-time/build.sh ~/.cache/feathernas/linux unxz-time
    ./unxz-time IMAGE

("One copy and one checksum" in its output is with caches, so not U-Boot's speed.) Too slow would mean a reset and then QTS,
not a dead box. If it ever gets tight: a faster compression, or `setenv verify n` in `fn_go` (`iminfo` has just checked the
image) with `setenv verify` in `fn_wo`, which saves half of the U-Boot part.

## Crash: `panic=10`
Also on the command line from U-Boot, so no image can forget it. The kernel restarts 10 s after a crash.
The marker is used up by then, so the other version follows, or QTS as long as no version was ever confirmed.

## Kernel messages over the network: netconsole
The first start is worth watching. Put this into the image's own command line (device tree), with the PC's
address and MAC, for that one image only:

    netconsole=6665@169.254.100.100/eth0,6666@169.254.100.1/aa:bb:cc:dd:ee:ff

and listen on the PC on UDP port 6666. `NETCONSOLE=y` is set and the network driver supports it. Messages
start when the network driver is up, so an earlier hang stays silent. Never add it to the U-Boot settings
without `console=` in front: depending on a jumper, U-Boot blanks out the first word that contains
"console" on its command line, and would damage it.

## Kernel messages after a crash: ramoops
RAM often survives a watchdog reset, but not a power cut. This keeps the last messages there. Needs
`PSTORE_RAM=y`, `PSTORE_CONSOLE=y` (set) and a reserved place in the device tree, away from everything
U-Boot uses (it works below 8 MB and we load between 32 and 62 MB):

```dts
reserved-memory {
	#address-cells = <1>; #size-cells = <1>; ranges;
	ramoops@1ff00000 {
		compatible = "ramoops";
		reg = <0x1ff00000 0x100000>;
		record-size = <0x20000>; console-size = <0x40000>;
	};
};
```
After the restart the messages are in `/sys/fs/pstore`, **if our own system starts next**. If QTS starts, it
overwrites that memory. Whether RAM survives the reset on this board is not tested: cause a crash on
purpose (`echo c > /proc/sysrq-trigger`) and look.
