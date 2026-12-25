// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Directories with rules of their own in a share with "force user".
 *
 * With "force user" all files of a share belong to one account, and the file
 * system lets every user of the share do everything.  What a user may do is
 * decided for the whole share, by "write list" and the like.
 *
 * A directory in such a share that belongs to somebody else decides for itself
 * and for everything below it, up to the next directory of that kind.  The
 * account of the share is not its owner, so its mode and its ACL count.  ACL
 * entries for groups tell users apart: ksmbd gives each request the
 * supplementary groups of its user, also with "force user".
 *
 * Who may not search such a directory cannot get at anything below it.  The VFS
 * takes care of that whenever it walks a path.  The rest is done here: the files
 * below belong to the account of the share, so nothing in the file system says
 * that somebody may only read them.
 *
 * Nothing has to be stored in the files.  So new rules hold at once for a
 * directory of any size, and what is moved has the rules of its new place.
 */

#include <linux/cred.h>
#include <linux/dcache.h>
#include <linux/fs.h>
#include <linux/jiffies.h>
#include <linux/moduleparam.h>
#include <linux/mount.h>
#include <linux/namei.h>
#include <linux/path.h>

#include "glob.h"
#include "ksmbd_work.h"
#include "rules.h"
#include "vfs_cache.h"
#include "mgmt/share_config.h"
#include "mgmt/tree_connect.h"

/* What only looks at the attributes of a file is allowed with its name */
#define RULES_LOOK_ACCESS	(FILE_READ_ATTRIBUTES_LE | FILE_READ_CONTROL_LE | \
				 FILE_SYNCHRONIZE_LE | FILE_ACCESS_SYSTEM_SECURITY_LE)

/* How long an open file may be used until the rules are looked up again */
#define RULES_MAX_AGE		HZ

/* So that others can find out whether this kernel knows such directories */
static bool folder_rules = true;
module_param(folder_rules, bool, 0444);
MODULE_PARM_DESC(folder_rules, "Directories in a share can have rules of their own");

bool ksmbd_share_has_rules(struct ksmbd_share_config *share)
{
	return share->force_uid != KSMBD_SHARE_INVALID_UID &&
	       !test_share_config_flag(share, KSMBD_SHARE_FLAG_PIPE);
}

/*
 * Go up from @from to the root of the share.  The nearest rules decide about
 * writing.  A share can also lie inside a directory with rules, then these count
 * as well.  So go on to the root of the file system, which has none.
 */
static int rules_walk(struct ksmbd_share_config *share, bool writable,
		      const struct path *from, bool write)
{
	kuid_t account = make_kuid(&init_user_ns, share->force_uid);
	struct path path = *from;
	bool decided = false, inside = true;
	int err = 0;

	path_get(&path);
	for (;;) {
		struct inode *inode = d_inode(path.dentry);
		struct dentry *parent;

		if (inode && S_ISDIR(inode->i_mode) &&
		    !uid_eq(inode->i_uid, account) &&
		    (inside || path.dentry != path.mnt->mnt_root)) {
			int mask = MAY_READ | MAY_EXEC;

			if (write && !decided)
				mask |= MAY_WRITE;
			err = inode_permission(mnt_idmap(path.mnt), inode, mask);
			if (err)
				break;
			decided = true;
		}

		if (inside && path_equal(&path, &share->vfs_path)) {
			inside = false;
			if (write && !decided && !writable) {
				err = -EACCES;
				break;
			}
		}
		if (path.dentry == path.mnt->mnt_root) {
			if (!inside)
				break;
			/* Something is mounted in the share, or this has left it */
			if (!follow_up(&path)) {
				err = -EACCES;
				break;
			}
			continue;
		}
		/* It was moved out of what is mounted here */
		if (IS_ROOT(path.dentry)) {
			err = -EACCES;
			break;
		}
		parent = dget_parent(path.dentry);
		dput(path.dentry);
		path.dentry = parent;
	}
	path_put(&path);
	return err;
}

static int rules_check(struct ksmbd_share_config *share, bool writable,
		       const struct path *path, bool write)
{
	unsigned int seq;
	int err;

	do {
		seq = read_seqbegin(&rename_lock);
		err = rules_walk(share, writable, path, write);
	} while (read_seqretry(&rename_lock, seq));
	return err;
}

/**
 * ksmbd_rules_allow() - check if the current user may use a file like this
 * @tcon:	tree connect of the request
 * @path:	file or directory.  To add something to a directory, the directory
 * @daccess:	what the user wants to do, without generic rights
 *
 * To remove or rename something, one must be allowed to change the directory that
 * it is in, too.  This makes a difference if it is a directory with rules.
 *
 * Return:	0 if it is allowed, otherwise error
 */
int ksmbd_rules_allow(struct ksmbd_tree_connect *tcon, const struct path *path,
		      __le32 daccess)
{
	return ksmbd_rules_allow_share(tcon->share_conf, tcon->writable, path,
				       daccess);
}

/* The same after the tree connect is gone.  @writable is what it said about the share */
int ksmbd_rules_allow_share(struct ksmbd_share_config *share, bool writable,
			    const struct path *path, __le32 daccess)
{
	bool look = !(daccess & ~RULES_LOOK_ACCESS);
	int err;

	if (!ksmbd_share_has_rules(share))
		return 0;

	if ((look || daccess & FILE_DELETE_LE) &&
	    !path_equal(path, &share->vfs_path)) {
		struct path parent = {
			.mnt = path->mnt,
			.dentry = dget_parent(path->dentry),
		};

		err = rules_check(share, writable, &parent, !look);
		dput(parent.dentry);
		if (err || look)
			return err;
	}
	return rules_check(share, writable, path, daccess & KSMBD_RULES_WRITE_ACCESS);
}

/**
 * ksmbd_rules_still_allow() - check if an open file may still be used
 * @tcon:	tree connect that the handle belongs to
 * @fp:		handle
 *
 * The rules may have changed since the file was opened, or it was moved to
 * another directory.  Nobody has to tell the server.  Looking only once per second
 * keeps this away from the transfer of large files.
 *
 * Return:	false if the handle has to be closed
 */
bool ksmbd_rules_still_allow(struct ksmbd_tree_connect *tcon,
			     struct ksmbd_file *fp)
{
	const struct cred *saved_cred;
	int err;

	if (time_is_after_jiffies(READ_ONCE(fp->rules_checked) + RULES_MAX_AGE))
		return true;

	saved_cred = override_creds(fp->filp->f_cred);
	err = ksmbd_rules_allow(tcon, &fp->filp->f_path, fp->daccess);
	revert_creds(saved_cred);
	/* These two say nothing about the rules.  Any other error means no */
	if (err && err != -EROFS && err != -ENOMEM)
		return false;
	WRITE_ONCE(fp->rules_checked, jiffies);
	return true;
}
