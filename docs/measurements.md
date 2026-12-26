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

Later versions of the same day needed 40 to 51 s for a restart. Which ones, and how often it was measured, was not written down.

Two things to keep in mind:
- The memory is not a fair comparison: featherNAS had no disks set up and nothing to share yet.
- Raw TCP has no disks and no file sharing in it. It is the most that a file copy could ever reach.

## Copying files, 24 December 2026
From and to Windows 11, which requires signed transfers. One file of 600 MB, copied like in Explorer, with the first
copy of the mirror paused. The memory of the NAS was emptied before each read. Every file came back identical (SHA-256).

| | To the NAS | From the NAS |
|---|---|---|
| Kernel with `fixes/` only, signing on the processor | 15 MB/s | 16 MB/s |
| All patch series, signing with the crypto chip | 50 to 56 MB/s | 64 to 71 MB/s |
| The same as an installed image (2026.12.24.7, after a restart, nothing set by hand) | 54 to 56 MB/s | 70 to 73 MB/s |

The first number is limited by the processor, which was busy all the time. With the patches it is 10 to 35 % idle.

Later the same day, version 2026.12.24.1642, one file of 3.2 GB, copied twice each way, all copies identical. "Work" is the time
that the processor of the NAS was busy, for each GB. For the second line Windows was told not to ask for signing.

| | To the NAS | Work | From the NAS | Work |
|---|---|---|---|---|
| Signed, as Windows 11 does it | 55.8 and 54.5 MB/s | 16.4 s, 91 % busy | 72.8 and 72.9 MB/s | 9.8 s, 72 % busy |
| Without signing | 70.8 and 72.2 MB/s | 13.8 s, 99 % busy | 108.7 and 109.6 MB/s | 4.4 s, 48 % busy |

10,000 files of 4 KB with robocopy, one after the other, version 2026.12.24.10: 131.7 s to the NAS (50.4 s of work) and 70.2 s from it (24.4 s). Ten folders
deep and with rules for single folders 141.5 s and 71.5 s.

- Without signing nobody notices if somebody in the network changes a file on its way. The switch in Windows counts for all servers.
- `ksmbd.recv_batch` has to be 0: with its default value larger copies to the NAS stopped for ever.
- `marvell_cesa.tdma_outstanding_reads=1` passed the check on 3006 messages and is on.
- With signing, 77 MB/s is the most the crypto chip can do, measured alone. Reading is close to that.
- A busy PC makes reading slower: with its processor at 90 %, runs between 32 and 69 MB/s were seen.
- About 2 to 3 % of what the NAS sends is lost on the way to this PC's USB network adapter and sent again. That holds
  the reading back, and is being worked on.
- The cache test found no wrong byte with the patches. Without cache maintenance 81 % were wrong, so it does see mistakes.

## Version 1.0.0, 26 December 2026
The published image, after an update from 2026.12.25.714 and a restart, nothing set by hand. One file of 1.6 GB, signed, copied twice each way from
Windows 11, all copies identical.

| | Result |
|---|---|
| To the NAS | 49.4 and 54.3 MB/s |
| From the NAS | 72.7 and 71.9 MB/s |
| From the start of Linux until this start is confirmed | 54 s |
| From "restart" until somebody can sign in again and the start is confirmed | 81 s |
| "Undo update", until the version before is confirmed | 91 s |
| Other rights for a person | 1.4 s |
| Memory in use, of 494 MB | 22 MB |

On the same day, an image with four switches for copying that are not in 1.0.0, the same file once each way in each round. They save the processor work, but
copies are not faster with them, so they stayed out. What limits them is below.

| | To the NAS | Idle | From the NAS | Idle |
|---|---|---|---|---|
| All off, first and last round | 56.2 and 54.9 MB/s | 7 and 6 % | 72.8 and 72.2 MB/s | 21 and 24 % |
| `rx_build_skb`, `read_pages`, `write_dontcache` and `direct_write_signed`, two rounds | 57.0 and 55.8 MB/s | 20 and 29 % | 72.6 and 72.3 MB/s | 32 and 29 % |
| The same without `write_dontcache` | 57.2 MB/s | 29 % | 72.4 MB/s | 29 % |
| The same without `direct_write_signed`, two rounds | 50.2 and 43.3 MB/s | 23 and 25 % | 72.4 and 72.4 MB/s | 31 and 26 % |

What limits a copy was measured the same day, with that image and three of the four switches (without `write_dontcache`), in the order of the lines.
Every copy that was read back was identical. Without signatures was only a setting for the measurement, 1.0.0 always signs.

| | To the NAS | Idle | From the NAS | Idle |
|---|---|---|---|---|
| Three switches and fewer interrupts (`ethtool -C eth0 tx-usecs 250 rx-usecs 500`), two rounds | 57.1 and 58.8 MB/s | 17 and 25 % | 72.2 and 71.6 MB/s | 18 and 21 % |
| + `vm.min_free_kbytes=32768`, `vm.swappiness=10` | 61.7 MB/s | 22 % | 71.5 MB/s | 22 % |
| The same with the standard of `vm.swappiness`, 100, two rounds | 61.3 and 61.4 MB/s | 21 and 20 % | | |
| The same with the interrupts as the driver sets them (0 and 250), two rounds | 54.0 and 59.7 MB/s | 28 and 20 % | | |
| + packets of 2,076 bytes from the PC, two rounds | 57.9 and 63.2 MB/s | 31 and 24 % | 72.3 and 72.2 MB/s | 25 and 23 % |
| The same **without signatures**, two rounds | 72.8 and 87.2 MB/s | 13 and 1 % | 107.6 and 109.0 MB/s | 23 and 29 % |
| **Without signatures**, ordinary packets, two rounds | 72.1 and 81.0 MB/s | 12 and 1 % | 107.9 and 106.2 MB/s | 21 and 32 % |

- With signatures the limit is the crypto engine and not the processor or the disks. Without them it is the processor on the way to the NAS and the
  network on the way from it.
- 70 to 220 packets of each signed copy to the NAS were lost on arrival, and none without signatures. The network card probably waits too long for the memory
  that it shares with the crypto engine.
- The first copy after a break or a restart of file sharing is slower than the second. Nobody knows why yet. It is not the second look at the first 64
  signatures: without it the first copy was as slow.
- The network adapter of the PC (Realtek, USB) cannot cut packets with more than 2,047 bytes of data by itself. With 2,100 it sent very small ones. A limit
  of 2,036 (`advmss`) works.

Then an image with the best of these as its defaults (2026.12.26.839), nothing set by hand. Signatures were switched off and on with the setting "Sign copies":

| | To the NAS | Idle | From the NAS | Idle |
|---|---|---|---|---|
| Signed, first copy after a break, two rounds | 55.1 and 54.1 MB/s | 29 and 29 % | 72.5 and 71.7 MB/s | 23 and 22 % |
| Signed, after that, five rounds | 60.6 to 62.1 MB/s | 21 to 24 % | 70.9 to 72.9 MB/s | 21 to 25 % |
| Without signatures, first copy and second | 70.4 and 78.7 MB/s | 12 and 0 % | 109.0 and 109.4 MB/s | 41 and 17 % |

- In two of the five rounds the crypto engine kept its descriptor for a whole signature instead of loading it for every 1920 bytes. That made no difference,
  so it was taken out again.
- 1,680 signatures of 260 files of all sizes and one of 384 MB were computed a second time by the processor. All were the same, and so was every hash.
- Seen with such an image: 82 s from "restart" until the start is confirmed.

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
- Copying with other computers than one Windows 11 PC, and with many at once.
- Each patch series alone. The speeds named in `kernel/patches/` and `bench/` are estimates.
- Login time, power use, noise, and starting from the wall switch.

## Measure it yourself
[bench/transfer](../bench/transfer/README.md) goes from the bottom up: memory, disks, network, then file copies. It also
checks that every byte arrives. [bench/crypto](../bench/crypto/README.md) tests the crypto engine.
