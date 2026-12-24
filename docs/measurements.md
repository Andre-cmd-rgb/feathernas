# Measurements

Only what was measured on the real NAS. It is one box: a TS-219P+ with two 1 TB disks, and a PC connected by cable.
MB/s means 1,000,000 bytes per second. "Idle" is the share of the processor that had nothing to do.

## featherNAS and QTS, 24 December 2026
The first image: Linux 6.18.71 with the first two patches from `kernel/patches/fixes/`. Before the setup, so without
file sharing.

| | QTS 4.1.3 | featherNAS |
|---|---|---|
| Restart until it answers | more than 3 minutes | 28 s |
| Memory in use, of 503 MB | 137 MB | 16 MB |
| Raw TCP, NAS to PC | 113 MB/s, 47 % idle (300 MB) | 118.5 MB/s, 44 % idle (600 MB) |
| Raw TCP, PC to NAS | 107 MB/s, 5 % idle | 111.7 MB/s, 1 % idle |
| Sending without copying (`sendfile`) | 106.5 MB/s, 62 % idle | 118.0 MB/s, 81 % idle |
| The web page, first byte to last | not measured | 17 ms, 21.8 KB |

Two things to keep in mind:
- The memory is not a fair comparison: featherNAS had no disks set up and nothing to share yet.
- Raw TCP has no disks and no file sharing in it. It is the most that a file copy could ever reach.

## QTS alone, 23 December 2026
An earlier run, before anything was changed.

| | Result |
|---|---|
| Reading from the disks | 104 and 121 MB/s |
| Raw TCP, NAS to PC | 112 MB/s, 55 % idle |
| Raw TCP, PC to NAS | 102 MB/s, 3 % idle |
| AES-128-CBC and SHA-256 with its OpenSSL | about 8 MB/s |

## Starting, 24 December 2026
| | Result |
|---|---|
| Unpacking a kernel of 3.4 MB (11.2 MB unpacked), under QTS | 1.3 s |
| Watchdog of the chip, under QTS, with the program that feeds it frozen | the box restarts after about 20 s |
| Watchdog of the board controller, under QTS | none on this box: nothing happened in more than 7 minutes |

## Not measured yet
- **Copying files**, in both directions, with and without signing.
- The same with the optional kernel patches. The speeds named in `kernel/patches/` and `bench/` are estimates.
- Login time, power use, noise, and starting from the wall switch.

## Measure it yourself
[bench/transfer](../bench/transfer/README.md) goes from the bottom up: memory, disks, network, then file copies. It also
checks that every byte arrives. [bench/crypto](../bench/crypto/README.md) tests the crypto engine.
