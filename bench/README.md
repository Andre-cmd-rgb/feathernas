# Measuring

Tools to find out how fast the real NAS is, and why. They are not part of the image.

| Folder | Question |
|---|---|
| [transfer/](transfer/README.md) | how fast is each layer: memory, disks, network, file copies? Does every byte arrive? |
| [crypto/](crypto/README.md) | what does signing cost, on the processor and with the crypto engine? Does the engine calculate correctly? |

What came out so far is in [docs/measurements.md](../docs/measurements.md). Two rules:

- **Only numbers from the real NAS are speeds.** Both folders also have an emulator part, `transfer/emu/` and `crypto/model/`.
  It finds mistakes in the kernel patches, and says nothing about speed.
- **First the check, then the speed.** Both start with a test that every byte is right. If it fails, stop.

The kernel modules must be built against the very kernel that runs on the NAS. After `make image` that is the folder
`~/.cache/feathernas/kernel`.
