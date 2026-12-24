# SPDX-License-Identifier: GPL-2.0-or-later
KSMBD_TOOLS_FEATHER_VERSION = 3.5.7
KSMBD_TOOLS_FEATHER_SOURCE = ksmbd-tools-$(KSMBD_TOOLS_FEATHER_VERSION).tar.gz
KSMBD_TOOLS_FEATHER_SITE = https://github.com/cifsd-team/ksmbd-tools/releases/download/$(KSMBD_TOOLS_FEATHER_VERSION)
KSMBD_TOOLS_FEATHER_LICENSE = GPL-2.0+
KSMBD_TOOLS_FEATHER_LICENSE_FILES = COPYING
KSMBD_TOOLS_FEATHER_DEPENDENCIES = host-pkgconf libglib2 libnl

# Nothing else uses glib, pcre2 and libnl: linked in statically, the linker keeps only what is used
KSMBD_TOOLS_FEATHER_LIBS = $(STAGING_DIR)/usr/lib
KSMBD_TOOLS_FEATHER_CONF_ENV = \
	GLIB_LIBS="$(KSMBD_TOOLS_FEATHER_LIBS)/libglib-2.0.a $(KSMBD_TOOLS_FEATHER_LIBS)/libpcre2-8.a -lm" \
	LIBNL_LIBS="$(KSMBD_TOOLS_FEATHER_LIBS)/libnl-genl-3.a $(KSMBD_TOOLS_FEATHER_LIBS)/libnl-3.a"
KSMBD_TOOLS_FEATHER_CONF_OPTS = --disable-krb5 --with-rundir=/run --sysconfdir=/etc

define KSMBD_TOOLS_FEATHER_APPLY_LOCAL_PATCHES
	if ls $(BR2_EXTERNAL_FEATHER_PATH)/patches-ksmbd-tools/*.patch > /dev/null 2>&1; then \
		$(APPLY_PATCHES) $(@D) $(BR2_EXTERNAL_FEATHER_PATH)/patches-ksmbd-tools \*.patch; \
	fi
endef
KSMBD_TOOLS_FEATHER_POST_PATCH_HOOKS += KSMBD_TOOLS_FEATHER_APPLY_LOCAL_PATCHES

$(eval $(autotools-package))
