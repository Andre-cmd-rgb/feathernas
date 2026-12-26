# scripts/

| Script | Does |
|---|---|
| `check.sh` | the quick checks, `make check` |
| `check-links.py` | do the documents name only what exists: links, files, commands of `feather-ctl` and `feather-tool`? Takes a second. `--web`: also links to the internet |
| `build-kernel.sh` | the kernel for the NAS, `make kernel` |
| `build-kernel-qemu.sh` | the kernel for the emulator, part of `make test` |
| `release-*.sh` | build, sign and publish a release, see [docs/releases.md](../docs/releases.md) |

The other steps of a build are with the part that they belong to: `web/build.sh`, `rootfs/build.sh`, `rootfs/kernel-tree.sh`,
`rootfs/image.sh`, `rootfs/sign.sh` and `tests/run.sh`. Each one says at its top what it does and which variables it reads.

## Folders and variables
Nothing is written into the project folder, except the two web programs in `web/dist/` and Rust's `web/target/`. Everything
else is in one place:

| Path | What |
|---|---|
| `WORK`, default `~/.cache/feathernas` | everything that is built or downloaded, up to 15 GB. Can be deleted at any time |
| `$WORK/out` | **the results**: image, root file system, list of sizes, report of the tests |
| `$WORK/linux` | source of the kernel with our patches |
| `$WORK/kernel`, `$WORK/kernel-qemu` | the built kernels |
| `$WORK/br` | Buildroot: compiler and programs of the image |
| `$WORK/tests` | disks and logs of the emulator tests |

These also work with `make`, in front of it (`JOBS=4 make image`) or behind it (`make image JOBS=4`):

| Variable | Default | What |
|---|---|---|
| `JOBS` | all processors | parallel jobs |
| `SERIES` | `crypto dataplane shares vpn writes fast` | kernel patches besides `fixes` |
| `VERSION` | today, like `2026.12.24` | version of the image |
| `FEATHER_SSH_KEY` | none | public key that may log in by SSH. Never for a published image |
| `UPDATE_URL` | none | where the NAS looks for updates |
| `UPDATE_KEY` | `rootfs/update.pub` | public keys whose updates the NAS accepts |
