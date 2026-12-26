# The twin

The tests in [tests/](../README.md) start the real image on an emulated ARM board. Every instruction is translated, so a start takes about 50
seconds. The twin is the same system for a PC with 32 bits. KVM runs it directly on the processor of the computer.

**Every push to a pull request gets the answer of all tests from the twin, in about ten minutes** (`.github/workflows/twin.yml`). It never
replaces the tests on the ARM board: those decide whether an image can be released, and on a pull request a few of them run for what the
twin cannot see. What is red here is a fault, or a reason to correct the twin. What is green here has to be green there too.

## What is the same
- `rootfs/` with all scripts, services and settings, and the packages in the same versions with the same patches. Only the lines for the
  processor differ, see `defconfig.sed`.
- The web programs. Where their source asks for the processor of the NAS, it means "in the NAS", so `build.sh` puts the other one there.
- The kernel: same version, all of our patches, the settings of the emulated ARM board plus `twin.config`. 32 bits as on the NAS, so numbers
  overflow at the same size.
- The tests, and everything around the NAS in `emu.py`: disks, U-Boot's decisions, the board controller, the network.

## What is different
| | ARM board | Twin |
|---|---|---|
| Image | kernel and device tree in a uImage | kernel and packed system in a uImage. The scripts cannot tell |
| Flash memory | a chip of QEMU | memory shared with the same file, `twin-flash.c`. Same name, size and erase blocks |
| Names and places | command line | command line |
| Order of bytes in memory, alignment, floating point, caches | as on the NAS, without the caches | those of a PC |

So it cannot see:
- faults of the compiler for ARM, of assembler for ARM, of alignment, and code that reads bytes in memory in a wrong way
- whether the real image is small enough for the flash memory. That of the twin has another size
- whether the lists of allowed system calls in `web/common/src/kernel.rs` are complete for ARM. The other processor needs others
- the chip driver of the flash memory, and how much time and memory anything needs on the NAS

Three tests run only on the ARM board: `from_four_new`, `from_four_used` and `update_between` need the image of an older version, and none was
ever built for a PC. What else runs there for a pull request says `ARM_ONLY` in `.github/scripts/emulator-tests.py`.

## The clock
Much of a test is waiting: a start is "ready" after 30 seconds without a fault, whatever the speed of the computer. With `FEATHER_WARP=8` the
kernel of the twin believes that its processor counts eight times slower than it does. So all of its seconds pass eight times faster,
those of timers, of the disks' time limits and of the date. `twin.py` does the same with the clock of the tests, and `build.sh` with the
watchdog, a card of the emulator. A program on the twin has eight times less processor time in each of its seconds.

If the computer stands still for one second, eight are over for the NAS, and a time limit of ten is missed without any fault. So what is red runs a
second time on the same computer, with a clock that is only three times faster. What is red then as well is red. The report names each test that needed
two tries, and why.

## What a test has to know
The same tests run on both, so a test may only use what both have:
- `time.time()`, `time.sleep()` and `Event.wait()` follow the clock of the NAS. A time limit of `subprocess`, a socket or `urlopen()` is real
  time, so it allows eight times more here.
- One look at the NAS over SSH costs it nearly a second of its clock. What stands somewhere for only two seconds can be missed, so let the
  NAS write it down, as in `usb_cards`.
- Never look for words that only the kernel for ARM says, and never for numbers of its hardware.

One test, on a Linux computer with KVM and the results of the jobs System and Kernel (`gh run download RUN -p 'twin-*'`): see the steps of
the job Tests in `twin.yml`, with `run.py run "NAME NAME" ...`.

## Files
| File | What |
|---|---|
| `build.sh` | builds the parts and puts them together |
| `twin.py` | turns the command line of `emu.py` into that of a PC, and the clock |
| `twin.config`, `twin-flash.c` | what its kernel has besides |
| `run.py` | which tests run here, on which computer, and the report |
