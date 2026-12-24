# SPDX-License-Identifier: GPL-2.0-or-later
# Netgear no longer publishes the source; Debian keeps it
WSDD2_VERSION = 1.8.7+dfsg
WSDD2_SOURCE = wsdd2_$(WSDD2_VERSION).orig.tar.xz
WSDD2_SITE = https://deb.debian.org/debian/pool/main/w/wsdd2
WSDD2_LICENSE = GPL-3.0
WSDD2_LICENSE_FILES = LICENSE

define WSDD2_BUILD_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) -C $(@D) $(TARGET_CONFIGURE_OPTS) wsdd2
endef

define WSDD2_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/wsdd2 $(TARGET_DIR)/usr/sbin/wsdd2
endef

$(eval $(generic-package))
