// SPDX-License-Identifier: GPL-2.0-only
// The flash memory of the twin (README.md): memory that the emulator shares with a file, behaving like the chip. Only
// tests/twin/build.sh puts this into a kernel, and only into that of the twin.
//
// It has the name, the size and the erase blocks of the chip on the emulated ARM board, so the same "mtdparts=" fits. Like a real
// chip, writing can only turn ones into zeros: who forgets to erase gets damaged data.

#include <linux/init.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/mtd/mtd.h>
#include <linux/pci.h>
#include <linux/sizes.h>

// So many times faster does the clock of this kernel go. The watchdog is outside, see build.sh
unsigned int twin_warp = 1;
static int __init set_warp(char *s) { return kstrtouint(s, 0, &twin_warp); }
early_param("twin_warp", set_warp);

static int flash_erase(struct mtd_info *mtd, struct erase_info *e)
{
	memset(mtd->priv + e->addr, 0xff, e->len);
	return 0;
}

static int flash_read(struct mtd_info *mtd, loff_t from, size_t len, size_t *done, u_char *to)
{
	memcpy(to, mtd->priv + from, len);
	*done = len;
	return 0;
}

static int flash_write(struct mtd_info *mtd, loff_t to, size_t len, size_t *done, const u_char *from)
{
	u8 *p = mtd->priv + to;
	size_t i;

	for (i = 0; i < len; i++)
		p[i] &= from[i];
	*done = len;
	return 0;
}

static struct mtd_info flash = {
	.name = "34000000.flash",
	.type = MTD_NORFLASH,
	.flags = MTD_CAP_NORFLASH,
	.erasesize = SZ_256K,
	.writesize = 1,
	.writebufsize = SZ_1K,
	._erase = flash_erase,
	._read = flash_read,
	._write = flash_write,
	.owner = THIS_MODULE,
};

static int flash_probe(struct pci_dev *dev, const struct pci_device_id *id)
{
	int r = pcim_enable_device(dev);

	if (r)
		return r;
	flash.size = pci_resource_len(dev, 2);
	flash.priv = devm_memremap(&dev->dev, pci_resource_start(dev, 2), flash.size, MEMREMAP_WB);
	if (IS_ERR(flash.priv))
		return PTR_ERR(flash.priv);
	flash.dev.parent = &dev->dev;
	return mtd_device_register(&flash, NULL, 0);
}

static const struct pci_device_id flash_ids[] = { { PCI_DEVICE(0x1af4, 0x1110) }, {} }; // QEMU's "ivshmem"
static struct pci_driver flash_driver = { .name = "twin-flash", .id_table = flash_ids, .probe = flash_probe };
builtin_pci_driver(flash_driver);

// Some tests count the starts by the first words of the kernel for ARM
static int __init say(void)
{
	pr_info("Booting Linux on the twin\n");
	return 0;
}
early_initcall(say);
