# The kernel

Linux 6.18, a long-term series, with settings for exactly this board and patches for the file server, the network driver and
the crypto engine.

| Path | What |
|---|---|
| `ts219p.config` | settings for the NAS, on top of Linux's own `mvebu_v5_defconfig`. Each group says what it is for |
| `qemu-armv5.config` | settings for the emulator, on top of `versatile_defconfig` |
| [patches/](patches/README.md) | our patches in seven series, and what each is good for |

The version and its checksum are in [`rootfs/versions.sh`](../rootfs/versions.sh).

## Build it
```sh
make kernel                              # with all patches, as in a release
make kernel SERIES="crypto dataplane"    # "fixes" and these two
```

The result, `~/.cache/feathernas/kernel/uImage`, has no system in it. `make image` puts it in. The build says `NOT APPLIED` for
a setting that the kernel has ignored, usually because another option is missing. Without building everything:
`CONFIG_ONLY=1 scripts/build-kernel.sh`.

## Change something
**A setting:** `ts219p.config`, with a comment that says why. `rootfs/INTERFACES.md` lists
[what the image cannot do without](../rootfs/INTERFACES.md#kernel-options). The size of the image counts.

**A patch:** work in a git tree, where every patch is a commit:

```sh
git clone --depth 1 --branch v6.18.71 https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git ~/linux-git
cd ~/linux-git
for s in fixes crypto dataplane shares vpn writes fast; do git am -C2 ~/feathernas/kernel/patches/$s/*.patch; done
```

`-C2` because `writes` also applies without `shares`, and two of its places look a little different with it.

Write the change back with `git format-patch`, into the folder of its series, with the next number. The message says what was
wrong, how it shows, and how it was tested. The code follows the style of the kernel, see its `checkpatch.pl`.

**A newer 6.18:** change both lines in `rootfs/versions.sh`. If a patch no longer applies, it is often part of the new
version already. Then run `make test`.
