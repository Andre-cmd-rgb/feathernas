# SPDX-License-Identifier: GPL-2.0-or-later
# Never older than 4.1.5: before it, a stranger could crash 32-bit builds with one packet, or write into their memory
TRANSMISSION_FEATHER_VERSION = 4.1.5
TRANSMISSION_FEATHER_SOURCE = transmission-$(TRANSMISSION_FEATHER_VERSION).tar.xz
TRANSMISSION_FEATHER_SITE = https://github.com/transmission/transmission/releases/download/$(TRANSMISSION_FEATHER_VERSION)
TRANSMISSION_FEATHER_LICENSE = GPL-2.0 or GPL-3.0
TRANSMISSION_FEATHER_LICENSE_FILES = COPYING
TRANSMISSION_FEATHER_DEPENDENCIES = host-pkgconf libcurl zlib
TRANSMISSION_FEATHER_CONF_OPTS = \
	-DENABLE_DAEMON=ON -DENABLE_UTILS=OFF -DENABLE_CLI=OFF -DENABLE_GTK=OFF -DENABLE_QT=OFF -DENABLE_MAC=OFF \
	-DENABLE_TESTS=OFF -DENABLE_NLS=OFF -DINSTALL_WEB=OFF -DREBUILD_WEB=OFF -DINSTALL_DOC=OFF -DRUN_CLANG_TIDY=OFF \
	-DWITH_INOTIFY=OFF -DWITH_SYSTEMD=OFF -DWITH_APPINDICATOR=OFF \
	-DUSE_SYSTEM_EVENT2=OFF -DUSE_SYSTEM_DEFLATE=OFF -DUSE_SYSTEM_DHT=OFF -DUSE_SYSTEM_MINIUPNPC=OFF \
	-DUSE_SYSTEM_NATPMP=OFF -DUSE_SYSTEM_UTP=OFF -DUSE_SYSTEM_B64=OFF -DUSE_SYSTEM_PSL=OFF

ifeq ($(BR2_PACKAGE_LIBCURL_MBEDTLS),y)
TRANSMISSION_FEATHER_DEPENDENCIES += mbedtls
TRANSMISSION_FEATHER_CONF_OPTS += -DWITH_CRYPTO=mbedtls
TRANSMISSION_FEATHER_TLS = -lmbedtls -lmbedx509 -lmbedcrypto
else
TRANSMISSION_FEATHER_DEPENDENCIES += openssl
TRANSMISSION_FEATHER_CONF_OPTS += -DWITH_CRYPTO=openssl
TRANSMISSION_FEATHER_TLS = -lssl -lcrypto
endif

# One static program: the part does not care which libraries the system has. CMake does not know what libcurl.a needs
TRANSMISSION_FEATHER_CONF_OPTS += -DCMAKE_CXX_STANDARD_LIBRARIES="-lcurl $(TRANSMISSION_FEATHER_TLS) -lz -latomic"

# The flags of Buildroot say "-static" also for libraries. The compiler has no "-static-pie" for ARM, so the linker is told itself.
# Another address at every start needs a compiler whose own libraries can do that: --enable-default-pie
ifneq ($(findstring default-pie,$(BR2_EXTRA_GCC_CONFIG_OPTIONS)),)
TRANSMISSION_FEATHER_LINK = -static-pie -Wl,-pie,--no-dynamic-linker,-z,text
else
TRANSMISSION_FEATHER_LINK = -static
endif
TRANSMISSION_FEATHER_CONF_OPTS += \
	-DCMAKE_C_FLAGS="$(filter-out -static,$(TARGET_CFLAGS))" \
	-DCMAKE_CXX_FLAGS="$(filter-out -static,$(TARGET_CXXFLAGS))" \
	-DCMAKE_EXE_LINKER_FLAGS="$(TRANSMISSION_FEATHER_LINK) -Wl,--gc-sections -Wl,-z,relro -Wl,-z,now"

$(eval $(cmake-package))
