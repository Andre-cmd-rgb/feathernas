/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Recycle bin: files that clients delete are kept in a directory of the share.
 */

#ifndef __KSMBD_RECYCLE_H__
#define __KSMBD_RECYCLE_H__

#include <linux/types.h>

struct dentry;
struct file;
struct ksmbd_file;
struct ksmbd_recycle;
struct ksmbd_share_config;
struct ksmbd_work;
struct path;
struct qstr;

/**
 * struct ksmbd_recycle_replace - a file that a rename is about to replace
 * @bin:	recycle bin of the share, or NULL
 * @target:	file that has to be saved before the rename can be done
 * @copy:	hard link to the file in the recycle bin
 * @replaces:	the rename replaces the file that @copy is a link to
 */
struct ksmbd_recycle_replace {
	struct dentry		*bin;
	struct dentry		*target;
	struct dentry		*copy;
	bool			replaces;
};

bool ksmbd_recycle_is_bin_name(const char *name, size_t len);
bool ksmbd_recycle_hidden(struct ksmbd_share_config *share);
bool ksmbd_recycle_hides_name(struct ksmbd_share_config *share,
			      const struct dentry *dir,
			      const struct qstr *name);
bool ksmbd_recycle_hides(struct ksmbd_share_config *share,
			 struct dentry *dentry);
bool ksmbd_recycle_hides_path(struct ksmbd_share_config *share,
			      const char *name);
bool ksmbd_recycle_name_in_bin(struct ksmbd_share_config *share,
			       const char *name);
int ksmbd_recycle_prepare(struct ksmbd_work *work, struct ksmbd_file *fp,
			  bool temporary);
int ksmbd_recycle_delete(struct ksmbd_recycle *rec, struct file *filp);
void ksmbd_recycle_free(struct ksmbd_recycle *rec);
int ksmbd_recycle_rename(struct ksmbd_work *work, const struct path *old_path,
			 char *newname, int flags);
int ksmbd_recycle_check_replaced(struct ksmbd_recycle_replace *rep,
				 struct dentry *source, struct dentry *target);
int ksmbd_recycle_name(struct ksmbd_work *work, char *name, struct file *filp);
#endif /* __KSMBD_RECYCLE_H__ */
