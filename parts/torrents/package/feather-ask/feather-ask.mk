# SPDX-License-Identifier: GPL-2.0-or-later
# Our own program in parts/torrents/ask, one static file on the mbedTLS that Transmission uses as well
FEATHER_ASK_VERSION = 1
FEATHER_ASK_SITE = $(BR2_EXTERNAL_FEATHER_TORRENTS_PATH)/ask
FEATHER_ASK_SITE_METHOD = local
FEATHER_ASK_LICENSE = GPL-2.0-or-later
FEATHER_ASK_DEPENDENCIES = mbedtls

define FEATHER_ASK_BUILD_CMDS
	$(TARGET_CC) $(TARGET_CFLAGS) -Wall -Wextra -Wno-missing-field-initializers -std=gnu11 -o $(@D)/ask $(@D)/ask.c $(TARGET_LDFLAGS) -static -Wl,--gc-sections \
		-lmbedtls -lmbedx509 -lmbedcrypto
endef

define FEATHER_ASK_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/ask $(TARGET_DIR)/usr/bin/ask
endef

$(eval $(generic-package))
