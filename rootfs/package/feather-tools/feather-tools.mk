FEATHER_TOOLS_VERSION = 1
FEATHER_TOOLS_SITE = $(BR2_EXTERNAL_FEATHER_PATH)/package/feather-tools/src
FEATHER_TOOLS_SITE_METHOD = local
# Ed25519 for the signature of updates: one C file, BSD-2-Clause or CC0
FEATHER_TOOLS_MONOCYPHER = monocypher-4.0.2
FEATHER_TOOLS_EXTRA_DOWNLOADS = https://monocypher.org/download/$(FEATHER_TOOLS_MONOCYPHER).tar.gz

define FEATHER_TOOLS_BUILD_CMDS
	tar -C $(@D) -xf $(FEATHER_TOOLS_DL_DIR)/$(FEATHER_TOOLS_MONOCYPHER).tar.gz
	$(TARGET_CC) $(TARGET_CFLAGS) -Wall -std=gnu11 -o $(@D)/feather-board $(@D)/board.c $(TARGET_LDFLAGS)
	$(TARGET_CC) $(TARGET_CFLAGS) -Wall -std=gnu11 -I$(@D)/$(FEATHER_TOOLS_MONOCYPHER)/src \
		-I$(@D)/$(FEATHER_TOOLS_MONOCYPHER)/src/optional -o $(@D)/feather-tool $(@D)/tool.c \
		$(@D)/$(FEATHER_TOOLS_MONOCYPHER)/src/monocypher.c \
		$(@D)/$(FEATHER_TOOLS_MONOCYPHER)/src/optional/monocypher-ed25519.c $(TARGET_LDFLAGS)
endef

define FEATHER_TOOLS_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/feather-board $(TARGET_DIR)/usr/lib/feather/feather-board
	$(INSTALL) -D -m 0755 $(@D)/feather-tool $(TARGET_DIR)/usr/lib/feather/feather-tool
endef

$(eval $(generic-package))
