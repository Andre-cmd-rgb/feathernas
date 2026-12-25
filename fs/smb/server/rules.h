/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef __KSMBD_RULES_H__
#define __KSMBD_RULES_H__

#include <linux/types.h>

#include "smb_common.h"

struct ksmbd_file;
struct ksmbd_share_config;
struct ksmbd_tree_connect;
struct path;

#define KSMBD_RULES_WRITE_ACCESS	(FILE_WRITE_DATA_LE | FILE_APPEND_DATA_LE | \
					 FILE_WRITE_EA_LE | FILE_DELETE_CHILD_LE | \
					 FILE_WRITE_ATTRIBUTES_LE | FILE_DELETE_LE | \
					 FILE_WRITE_DAC_LE | FILE_WRITE_OWNER_LE)

bool ksmbd_share_has_rules(struct ksmbd_share_config *share);
int ksmbd_rules_allow(struct ksmbd_tree_connect *tcon, const struct path *path,
		      __le32 daccess);
int ksmbd_rules_allow_share(struct ksmbd_share_config *share, bool writable,
			    const struct path *path, __le32 daccess);
bool ksmbd_rules_still_allow(struct ksmbd_tree_connect *tcon,
			     struct ksmbd_file *fp);

#endif /* __KSMBD_RULES_H__ */
