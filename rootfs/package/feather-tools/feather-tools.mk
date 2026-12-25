# SPDX-License-Identifier: GPL-2.0-or-later
# Our own programs in src/. What is downloaded is Monocypher: Ed25519 for the signature of updates, one
# C file, BSD-2-Clause or CC0
FEATHER_TOOLS_VERSION = 4.0.2
FEATHER_TOOLS_SOURCE = monocypher-$(FEATHER_TOOLS_VERSION).tar.gz
FEATHER_TOOLS_SITE = https://monocypher.org/download
FEATHER_TOOLS_LICENSE = BSD-2-Clause or CC0-1.0 (Monocypher)
FEATHER_TOOLS_LICENSE_FILES = LICENCE.md
FEATHER_TOOLS_SRC = $(BR2_EXTERNAL_FEATHER_PATH)/package/feather-tools/src

define FEATHER_TOOLS_BUILD_CMDS
	$(TARGET_CC) $(TARGET_CFLAGS) -Wall -Wno-format-truncation -std=gnu11 -o $(@D)/feather-board $(FEATHER_TOOLS_SRC)/board.c $(TARGET_LDFLAGS)
	$(TARGET_CC) $(TARGET_CFLAGS) -Wall -Wno-format-truncation -std=gnu11 -I$(@D)/src -I$(@D)/src/optional -o $(@D)/feather-tool \
		$(FEATHER_TOOLS_SRC)/tool.c $(FEATHER_TOOLS_SRC)/usb.c $(@D)/src/monocypher.c $(@D)/src/optional/monocypher-ed25519.c $(TARGET_LDFLAGS)
endef

define FEATHER_TOOLS_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/feather-board $(TARGET_DIR)/usr/lib/feather/feather-board
	$(INSTALL) -D -m 0755 $(@D)/feather-tool $(TARGET_DIR)/usr/lib/feather/feather-tool
endef

$(eval $(generic-package))
