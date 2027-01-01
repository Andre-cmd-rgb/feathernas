# Parts from others, and their licences

What is in an image of featherNAS besides our own code. The versions are those of 25 December 2026. Those of a release are in its
`packages.json` and `build-info.txt`.

**Where the source is:** every release has a file `feathernas-NAME-sources.tar` beside the image, for example `feathernas-v1.0.0-sources.tar`. It holds the source
and the licence texts of everything in this list, our patches, all settings, and the scripts that build the image from it. `.github/scripts/sources.sh` makes it, and
`scripts/release-sign.sh` publishes no release without it. Whoever passes an image on has to pass this file on as well, or say where it is.

| Part | What it does here | Licence |
|---|---|---|
| Linux 6.18.71, with [our patches](../kernel/patches/README.md) | the kernel, with the file server ksmbd | GPL-2.0 only |
| BusyBox 1.37.0 | start, shell, small programs | GPL-2.0, one part bzip2-1.0.6 |
| ksmbd-tools 3.5.7, with [our patches](../rootfs/README.md#decisions) | accounts and settings of the file server | GPL-2.0 or later |
| GLib 2.82.5 | library in ksmbd-tools | LGPL-2.1 or later |
| libnl 3.11.0 | the same | LGPL-2.1 or later |
| PCRE2 10.49 | the same | BSD-3-Clause |
| mdadm 4.3 | mirrors | GPL-2.0 or later |
| e2fsprogs 1.47.2 | makes and checks the file system | GPL-2.0, parts MIT-like |
| util-linux 2.40.4 | only its libraries libblkid and libuuid | LGPL-2.1 or later, BSD-3-Clause |
| nftables 1.1.0 | firewall | GPL-2.0 |
| libnftnl 1.2.7 | library in nftables | GPL-2.0 or later |
| libmnl 1.0.5 | the same | LGPL-2.1 or later |
| Dropbear 2026.93 | SSH | MIT, parts BSD-2-Clause and others as free |
| wsdd2 1.8.7, with our patches | Windows finds the NAS | GPL-3.0 |
| mdnsd 0.12 | Macs and others find the NAS | BSD-3-Clause |
| Monocypher 4.0.2 | signature of updates | BSD-2-Clause or CC0-1.0 |
| musl 1.2.6 | C library | MIT |
| libgcc of GCC 14.4.0 | small helpers of the compiler | GPL-3.0 with the GCC exception |
| Start scripts of Buildroot 2025.02.21 | a few files | GPL-2.0 or later |
| Rust's standard library 1.100.1 | in the two web programs | MIT or Apache-2.0 |
| Geist and Geist Mono, a part of their letters | the font of the web page | OFL-1.1, its text is [beside them](../web/featherd/ui/fonts/OFL.txt) |
| Rust crates: scrypt, sha2, hmac, pbkdf2, salsa20, digest, cipher, block-buffer, crypto-common, hybrid-array, inout, typenum, cpufeatures, cfg-if, cmov, ctutils, libc | passwords, calls to Linux | MIT or Apache-2.0 |

**In the part for Downloads**, which only a NAS loads where somebody switches it on. Its source is in `feathernas-torrents-NAME-sources.tar`:

| Part | What it does here | Licence |
|---|---|---|
| Transmission 4.1.5, with our patches | loads torrents | GPL-2.0 or GPL-3.0. The small libraries that come with it have their own free licences, their texts are in its source |
| curl, zlib | web addresses of trackers | curl, Zlib |
| Mbed TLS | encryption | Apache-2.0 or GPL-2.0 or later |
| C++ library of GCC | | GPL-3.0 with the GCC exception |
| list of certificate authorities of Mozilla | whom to trust | MPL-2.0 |

**In the part for Tailscale**, which only a NAS loads where somebody switches it on. Its source is in `feathernas-tailscale-NAME-sources.tar`:

| Part | What it does here | Licence |
|---|---|---|
| Tailscale 1.106.8 | reaches the NAS from anywhere | BSD-3-Clause |
| WireGuard in Go, in the version of Tailscale | the encryption | MIT |
| Go's standard library 1.27.5 | | BSD-3-Clause |
| the other modules that Tailscale needs | | each with its licence in [the list of the part](../parts/tailscale/README.md) |
| list of certificate authorities of Mozilla | whom to trust | MPL-2.0 |

Tailscale is a service of Tailscale Inc.; featherNAS is not made or endorsed by them. Only the code in this list is theirs, the program around it is ours.

**Only used to build**, not in the image: Buildroot with its compiler, the compiler of Go, and the crates zopfli (Apache-2.0), simd-adler32 (MIT), bumpalo, crc32fast, log and const-oid (MIT or Apache-2.0).

**Not from us and not in here:** U-Boot, the start program in the flash memory of your NAS, and QTS, which featherNAS replaces. They are QNAP's, and nothing of them is in this repository or in a release.

Our own code is GPL-2.0 or later, the kernel patches are GPL-2.0 only, see the [README](../README.md#licence).
