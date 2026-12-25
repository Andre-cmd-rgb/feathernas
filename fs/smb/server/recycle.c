// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Recycle bin: files that clients delete are kept in a directory of the share.
 *
 * A share has a recycle bin if there is a directory with the name RECYCLE_BIN
 * at its root.  A file that is deleted, or replaced by a rename or by a hard
 * link, is moved to the same path below that directory.  A file that a client
 * deletes in the bin is gone.  See Documentation/filesystems/smb/ksmbd.rst.
 */

#include <linux/cred.h>
#include <linux/ctype.h>
#include <linux/fs.h>
#include <linux/fs_struct.h>
#include <linux/moduleparam.h>
#include <linux/mount.h>
#include <linux/namei.h>
#include <linux/posix_acl.h>
#include <linux/sched.h>
#include <linux/sizes.h>
#include <linux/slab.h>
#include <linux/unicode.h>
#include <linux/xattr.h>

#include "glob.h"
#include "ksmbd_work.h"
#include "oplock.h"
#include "recycle.h"
#include "rules.h"
#include "vfs.h"
#include "vfs_cache.h"
#include "mgmt/share_config.h"
#include "mgmt/tree_connect.h"

#define RECYCLE_BIN		"Recycle bin"

/* A recycle bin with this attribute is hidden from clients */
#define RECYCLE_HIDDEN		XATTR_TRUSTED_PREFIX "feather-hidden"

/* Who has deleted a file, see struct recycle_mark */
#define RECYCLE_MARK		XATTR_TRUSTED_PREFIX "feather"

/* What follows the last dot is kept as the extension up to this length */
#define RECYCLE_EXT_MAX		16

/* Directories with the same name and different permissions, or in the way */
#define RECYCLE_DIRS_MAX	1000

/* How often to start again because somebody else changed the directories */
#define RECYCLE_TRIES_MAX	100

/* Read a directory for each file only up to this size, some 4000 names */
#define RECYCLE_SCAN_MAX	SZ_128K

static bool recycle_bin = true;
module_param(recycle_bin, bool, 0644);
MODULE_PARM_DESC(recycle_bin,
		 "Move deleted files to \"" RECYCLE_BIN "\" in shares that have this directory");

enum recycle_op {
	RECYCLE_PREPARE,	/* only make sure that there is a place */
	RECYCLE_MOVE,		/* move the file */
	RECYCLE_LINK,		/* add a hard link, the caller removes the file */
};

/**
 * struct recycle_mark - value of the attribute RECYCLE_MARK
 * @who:	highest supplementary group of the user, see recycle_who()
 * @day:	time of the deletion in seconds
 * @at:		time when this was written, the same
 *
 * It is small enough to find room in the inode of the file.
 */
struct recycle_mark {
	__be32	who;
	__be32	day;
	__be32	at;
};

/* A directory between the root of the share and the file */
struct recycle_dir {
	struct list_head	list;
	struct dentry		*dentry;
};

struct recycle_ctx {
	struct ksmbd_share_config *share;
	struct mnt_idmap	*idmap;
	struct dentry		*root;
	struct dentry		*bin;
	struct dentry		*file;
	struct list_head	dirs;
	unsigned int		first;		/* number to begin with, usually 1 */
	char			name[NAME_MAX + 1];
	char			spelling[NAME_MAX + 1];
};

/* Looks for names that are the same for Windows, but not on the disk */
struct recycle_scan {
	struct dir_context	dir;
	struct unicode_map	*um;
	const char		*name;
	int			len;
	int			ext_len;
	unsigned int		last;		/* highest number that is in use */
	char			*spelling;	/* first name that was found */
	bool			more;
};

/**
 * struct ksmbd_recycle - how to delete a file that is marked for deletion
 * @share:	share through which the deletion was requested
 * @cred:	credentials of the handle that requested it
 * @from_bin:	the handle was opened in the recycle bin
 * @temporary:	the file was only made to be deleted, do not keep it
 * @writable:	what the share says, see struct ksmbd_tree_connect
 */
struct ksmbd_recycle {
	struct ksmbd_share_config *share;
	const struct cred	*cred;
	bool			from_bin;
	bool			temporary;
	bool			writable;
};

/*
 * Return the recycle bin of the share, or NULL if it has none.  An error means
 * that there may be one, so nothing must be deleted.
 */
static struct dentry *recycle_get_bin(struct ksmbd_share_config *share)
{
	struct dentry *root = share->vfs_path.dentry;
	struct dentry *bin;

	if (!READ_ONCE(recycle_bin) || !d_can_lookup(root))
		return NULL;

	bin = lookup_noperm_unlocked(&QSTR(RECYCLE_BIN), root);
	if (IS_ERR(bin))
		return bin;
	/* A symlink is not followed, it could lead out of the share */
	if (!d_is_dir(bin)) {
		dput(bin);
		return NULL;
	}
	if (d_mountpoint(bin)) {
		dput(bin);
		return ERR_PTR(-EXDEV);
	}
	return bin;
}

/**
 * ksmbd_recycle_is_bin_name() - check if this is the name of the recycle bin
 * @name:	name
 * @len:	its length
 *
 * Return:	true if it is exactly that name
 */
bool ksmbd_recycle_is_bin_name(const char *name, size_t len)
{
	return len == strlen(RECYCLE_BIN) && !memcmp(name, RECYCLE_BIN, len);
}

/* What a client could take for the recycle bin */
static bool recycle_is_like(const char *name, size_t len)
{
	return len == strlen(RECYCLE_BIN) &&
	       !strncasecmp(name, RECYCLE_BIN, len);
}

static bool recycle_is_hidden(struct dentry *bin)
{
	bool hidden;

	if (!d_is_dir(bin))
		return false;
	scoped_with_kernel_creds()
		hidden = vfs_getxattr(&nop_mnt_idmap, bin, RECYCLE_HIDDEN,
				      NULL, 0) > 0;
	return hidden;
}

/**
 * ksmbd_recycle_hidden() - check if a share has a hidden recycle bin
 * @share:	share
 *
 * Whoever sets the attribute has another way to show and to restore what is in
 * there.  Without it, clients see the recycle bin as a directory.
 *
 * Return:	true if clients must not see it
 */
bool ksmbd_recycle_hidden(struct ksmbd_share_config *share)
{
	struct dentry *bin;
	bool hidden;

	if (!share->vfs_path.dentry)
		return false;
	bin = lookup_noperm_unlocked(&QSTR(RECYCLE_BIN),
				     share->vfs_path.dentry);
	if (IS_ERR(bin))
		return false;
	hidden = recycle_is_hidden(bin);
	dput(bin);
	return hidden;
}

/**
 * ksmbd_recycle_hides_name() - check if clients must not use this name
 * @share:	share
 * @dir:	directory that would have the name in it
 * @name:	new name in this directory
 *
 * In other letters it would be the same name for the client.
 *
 * Return:	true if the name is the one of a hidden recycle bin
 */
bool ksmbd_recycle_hides_name(struct ksmbd_share_config *share,
			      const struct dentry *dir,
			      const struct qstr *name)
{
	return dir == share->vfs_path.dentry &&
	       recycle_is_like(name->name, name->len) &&
	       ksmbd_recycle_hidden(share);
}

/**
 * ksmbd_recycle_hides() - check if clients must not know a file
 * @share:	share
 * @dentry:	file or directory that was found by its name
 *
 * This looks at where the file is, not at the name that the client has sent:
 * there are many ways to write a path.
 *
 * Return:	true if it is a hidden recycle bin, or something in it
 */
bool ksmbd_recycle_hides(struct ksmbd_share_config *share,
			 struct dentry *dentry)
{
	struct dentry *root = share->vfs_path.dentry, *parent;
	bool hides = false;

	dget(dentry);
	while (dentry != root && !IS_ROOT(dentry)) {
		parent = dget_parent(dentry);
		if (parent == root) {
			struct name_snapshot name;

			take_dentry_name_snapshot(&name, dentry);
			hides = ksmbd_recycle_is_bin_name(name.name.name,
							  name.name.len) &&
				recycle_is_hidden(dentry);
			release_dentry_name_snapshot(&name);
		}
		dput(dentry);
		dentry = parent;
	}
	dput(dentry);
	return hides;
}

/* A directory with the same name in other letters is not the recycle bin */
static bool recycle_hides_component(struct ksmbd_share_config *share,
				    const char *name, size_t len)
{
	struct dentry *other;
	bool there;

	if (!recycle_is_like(name, len) || !ksmbd_recycle_hidden(share))
		return false;
	if (ksmbd_recycle_is_bin_name(name, len))
		return true;
	other = lookup_noperm_unlocked(&QSTR_LEN(name, len),
				       share->vfs_path.dentry);
	if (IS_ERR(other))
		return true;
	there = d_is_positive(other);
	dput(other);
	return !there;
}

/**
 * ksmbd_recycle_hides_path() - check if a path leads through the recycle bin
 * @share:	share
 * @name:	path relative to the share, as the client has sent it
 *
 * ksmbd_recycle_hides() finds the same, but only if there is such a file.  With
 * this, the error does not tell either whether there is one, or a directory
 * that is closed for the client.
 *
 * Return:	true if a component at the root is a hidden recycle bin
 */
bool ksmbd_recycle_hides_path(struct ksmbd_share_config *share,
			      const char *name)
{
	unsigned int depth = 0;

	while (*name) {
		size_t len = strcspn(name, "/");

		if (len == 2 && !strncmp(name, "..", 2)) {
			if (depth)
				depth--;
		} else if (len && !(len == 1 && *name == '.')) {
			if (!depth && recycle_hides_component(share, name, len))
				return true;
			depth++;
		}
		name += len;
		if (*name)
			name++;
	}
	return false;
}

/**
 * ksmbd_recycle_name_in_bin() - check if a name leads into the recycle bin
 * @share:	share
 * @name:	name relative to the share, as it was found on disk
 *
 * This has to look at the name that the client used.  By the time a handle is
 * used to delete a file, somebody else may have deleted the same file and so
 * moved it to the bin.
 *
 * Return:	true if the name is below the recycle bin
 */
bool ksmbd_recycle_name_in_bin(struct ksmbd_share_config *share,
			       const char *name)
{
	size_t len = strlen(RECYCLE_BIN "/");

	if (strstr(name, "/../"))
		return false;
	if (IS_CASEFOLDED(d_inode(share->vfs_path.dentry)))
		return !strncasecmp(name, RECYCLE_BIN "/", len);
	return !strncmp(name, RECYCLE_BIN "/", len);
}

/* Length of the extension with the dot, or 0 */
static int recycle_ext_len(const char *name, int len)
{
	int i;

	for (i = len - 1; i > 0 && len - i <= RECYCLE_EXT_MAX; i--)
		if (name[i] == '.')
			return len - i;
	return 0;
}

static bool recycle_same_letters(struct unicode_map *um, const char *a,
				 const char *b, int len)
{
	int cmp = -EINVAL;

	if (IS_ENABLED(CONFIG_UNICODE) && um)
		cmp = utf8_strncasecmp(um, &QSTR_LEN(a, len), &QSTR_LEN(b, len));
	if (cmp < 0)
		cmp = strncasecmp(a, b, len);
	return !cmp;
}

static bool recycle_scan_actor(struct dir_context *dir, const char *name,
			       int len, loff_t offset, u64 ino,
			       unsigned int d_type)
{
	struct recycle_scan *scan = container_of(dir, struct recycle_scan, dir);
	int stem = scan->len - scan->ext_len, i;
	const char *num = name + stem, *ext = name + len - scan->ext_len;
	unsigned int n = 1;

	scan->more = true;
	if (len != scan->len) {
		/* The same name with a number, from " (2)" to " (999999)" */
		if (scan->spelling || len < scan->len + 4 ||
		    len > scan->len + 9 ||
		    num[0] != ' ' || num[1] != '(' || ext[-1] != ')')
			return true;
		for (n = 0, i = 2; num + i < ext - 1; i++) {
			if (!isdigit(num[i]))
				return true;
			n = n * 10 + num[i] - '0';
		}
	}
	if (n <= scan->last ||
	    !recycle_same_letters(scan->um, name, scan->name, stem) ||
	    !recycle_same_letters(scan->um, ext, scan->name + stem,
				  scan->ext_len))
		return true;
	/* This very name is what the lookup finds, there is no need to do it */
	if (!memcmp(name, scan->name, stem) &&
	    !memcmp(ext, scan->name + stem, scan->ext_len))
		return true;

	scan->last = n;
	if (!scan->spelling)
		return true;
	memcpy(scan->spelling, name, len);
	return false;
}

/*
 * Windows takes "Letter" and "letter" for the same file.  If both were in one
 * directory, it would show the content of one of them for both, and might
 * delete the wrong one.  So look for names in @dir that differ from @name only
 * in case.  @dir must not be locked.  This is not exact if somebody changes the
 * directory at the same time, but nothing gets lost then.  It is not done for a
 * file if @dir is so large that it would make deleting slow.
 *
 * Return:	the highest number of such a name, 0 if there is none.  With
 *		@spelling, only the name without a number counts, and this
 *		returns how it is written.
 */
static unsigned int recycle_scan(struct recycle_ctx *ctx, struct dentry *dir,
				 const char *name, int len, bool is_dir,
				 char *spelling)
{
	const struct path path = {
		.mnt = ctx->share->vfs_path.mnt,
		.dentry = dir,
	};
	struct recycle_scan scan = {
		.dir.actor	= recycle_scan_actor,
		.name		= name,
		.len		= len,
		.ext_len	= is_dir ? 0 : recycle_ext_len(name, len),
		.spelling	= spelling,
	};
	struct file *file;

	if (!spelling && i_size_read(d_inode(dir)) > RECYCLE_SCAN_MAX)
		return 0;

	scoped_with_kernel_creds()
		file = dentry_open(&path, O_RDONLY | O_LARGEFILE | O_NOATIME,
				   current_cred());
	if (IS_ERR(file))
		return 0;

	if (IS_ENABLED(CONFIG_UNICODE))
		scan.um = utf8_load(UNICODE_AGE(12, 1, 0));
	if (IS_ERR(scan.um))
		scan.um = NULL;
	do {
		scan.more = false;
	} while (!iterate_dir(file, &scan.dir) && scan.more &&
		 !(spelling && scan.last));
	if (IS_ENABLED(CONFIG_UNICODE) && scan.um)
		utf8_unload(scan.um);

	fput(file);
	return scan.last;
}

/*
 * Look up name number @n for @name: "name.ext", "name (2).ext" and so on.
 * The parent @dir is locked.
 */
static struct dentry *recycle_lookup(struct recycle_ctx *ctx,
				     struct dentry *dir,
				     const struct qstr *name, unsigned int n,
				     bool is_dir)
{
	int len = name->len, ext_len, num_len;
	char num[16];

	if (len > NAME_MAX)
		return ERR_PTR(-ENAMETOOLONG);
	if (n == 1) {
		memcpy(ctx->name, name->name, len);
		return lookup_noperm(&QSTR_LEN(ctx->name, len), dir);
	}

	ext_len = is_dir ? 0 : recycle_ext_len(name->name, len);
	len -= ext_len;
	num_len = scnprintf(num, sizeof(num), " (%u)", n);
	if (len + num_len + ext_len > NAME_MAX) {
		len = NAME_MAX - num_len - ext_len;
		/* Do not cut a UTF-8 character in two */
		while (len > 1 && (name->name[len] & 0xc0) == 0x80)
			len--;
	}
	memcpy(ctx->name, name->name, len);
	memcpy(ctx->name + len, num, num_len);
	memcpy(ctx->name + len + num_len, name->name + name->len - ext_len,
	       ext_len);
	return lookup_noperm(&QSTR_LEN(ctx->name, len + num_len + ext_len), dir);
}

/*
 * Find a name in @dir that is not taken.  Try 1, 2, 4, 8 and so on, then search
 * between the last one that is taken and the first one that is free, so that
 * the thousandth file with the same name does not need a thousand lookups.
 */
static struct dentry *recycle_free_name(struct recycle_ctx *ctx,
					struct dentry *dir,
					const struct qstr *name)
{
	unsigned int n = ctx->first, taken = n - 1, free = 0;
	struct dentry *dentry, *found = NULL;

	for (;;) {
		dentry = recycle_lookup(ctx, dir, name, n, false);
		if (IS_ERR(dentry)) {
			dput(found);
			return dentry;
		}
		if (d_is_negative(dentry)) {
			dput(found);
			found = dentry;
			free = n;
		} else {
			dput(dentry);
			taken = n;
		}
		if (found) {
			if (free == taken + 1)
				return found;
			n = taken + (free - taken) / 2;
		} else {
			if (n > INT_MAX / 2)
				return ERR_PTR(-ENOSPC);
			n *= 2;
		}
	}
}

static bool recycle_same_acl(struct inode *a, struct inode *b, int type)
{
	struct posix_acl *acl_a, *acl_b;
	bool same = false;
	int i;

	if (!IS_ENABLED(CONFIG_FS_POSIX_ACL))
		return true;

	acl_a = get_inode_acl(a, type);
	if (IS_ERR(acl_a))
		return false;
	acl_b = get_inode_acl(b, type);
	if (IS_ERR(acl_b))
		goto out;

	if (!acl_a || !acl_b) {
		same = acl_a == acl_b;
		goto out_b;
	}
	if (acl_a->a_count != acl_b->a_count)
		goto out_b;
	for (i = 0; i < acl_a->a_count; i++) {
		struct posix_acl_entry *x = &acl_a->a_entries[i];
		struct posix_acl_entry *y = &acl_b->a_entries[i];

		if (x->e_tag != y->e_tag || x->e_perm != y->e_perm)
			goto out_b;
		if (x->e_tag == ACL_USER && !uid_eq(x->e_uid, y->e_uid))
			goto out_b;
		if (x->e_tag == ACL_GROUP && !gid_eq(x->e_gid, y->e_gid))
			goto out_b;
	}
	same = true;
out_b:
	posix_acl_release(acl_b);
out:
	posix_acl_release(acl_a);
	return same;
}

/* Read the Windows ACL of a file.  Having none is not an error. */
static ssize_t recycle_get_ntacl(struct recycle_ctx *ctx, struct dentry *dentry,
				 char **buf)
{
	ssize_t len;

	*buf = NULL;
	if (!test_share_config_flag(ctx->share, KSMBD_SHARE_FLAG_ACL_XATTR))
		return 0;
	len = ksmbd_vfs_getxattr(ctx->idmap, dentry, XATTR_NAME_SD, buf);
	if (len == -ENODATA || len == -EOPNOTSUPP)
		return 0;
	return len;
}

static bool recycle_same_ntacl(struct recycle_ctx *ctx, struct dentry *a,
			       struct dentry *b)
{
	char *buf_a, *buf_b = NULL;
	ssize_t len_a, len_b;
	bool same = false;

	len_a = recycle_get_ntacl(ctx, a, &buf_a);
	if (len_a >= 0) {
		len_b = recycle_get_ntacl(ctx, b, &buf_b);
		same = len_a == len_b && (!len_a || !memcmp(buf_a, buf_b, len_a));
	}
	kfree(buf_a);
	kfree(buf_b);
	return same;
}

/* Whether two directories have the same owner, mode and access control lists */
static bool recycle_same_access(struct recycle_ctx *ctx, struct dentry *a,
				struct dentry *b)
{
	struct inode *inode_a = d_inode(a), *inode_b = d_inode(b);
	bool same;

	if (!uid_eq(inode_a->i_uid, inode_b->i_uid) ||
	    !gid_eq(inode_a->i_gid, inode_b->i_gid) ||
	    ((inode_a->i_mode ^ inode_b->i_mode) & S_IALLUGO) ||
	    !recycle_same_acl(inode_a, inode_b, ACL_TYPE_ACCESS) ||
	    !recycle_same_acl(inode_a, inode_b, ACL_TYPE_DEFAULT))
		return false;

	scoped_with_kernel_creds()
		same = recycle_same_ntacl(ctx, a, b);
	return same;
}

static int recycle_copy_acl(struct recycle_ctx *ctx, struct dentry *to,
			    struct dentry *from, int type)
{
	struct posix_acl *acl;
	int err;

	if (!IS_ENABLED(CONFIG_FS_POSIX_ACL))
		return 0;

	acl = get_inode_acl(d_inode(from), type);
	if (IS_ERR(acl))
		return PTR_ERR(acl);
	err = set_posix_acl(ctx->idmap, to, type, acl);
	if (err == -EOPNOTSUPP && !acl)
		err = 0;
	posix_acl_release(acl);
	return err;
}

/* Give a new directory the owner, mode and access control lists of another */
static int recycle_copy_access(struct recycle_ctx *ctx, struct dentry *to,
			       struct dentry *from)
{
	struct inode *inode = d_inode(from);
	struct path path = {
		.mnt = ctx->share->vfs_path.mnt,
		.dentry = to,
	};
	struct iattr attr = {
		.ia_valid = ATTR_UID | ATTR_GID | ATTR_MODE,
		.ia_mode = inode->i_mode,
		.ia_vfsuid = i_uid_into_vfsuid(ctx->idmap, inode),
		.ia_vfsgid = i_gid_into_vfsgid(ctx->idmap, inode),
	};
	ssize_t len;
	char *buf;
	int err;

	inode_lock(d_inode(to));
	err = recycle_copy_acl(ctx, to, from, ACL_TYPE_ACCESS);
	if (!err)
		err = recycle_copy_acl(ctx, to, from, ACL_TYPE_DEFAULT);
	if (!err)
		err = notify_change(ctx->idmap, to, &attr, NULL);
	inode_unlock(d_inode(to));
	if (err)
		return err;

	len = recycle_get_ntacl(ctx, from, &buf);
	if (len > 0)
		len = ksmbd_vfs_setxattr(ctx->idmap, &path, XATTR_NAME_SD, buf,
					 len, 0, false);
	kfree(buf);
	return len < 0 ? len : 0;
}

/*
 * Make the directory @new in the locked directory @dir, with the permissions
 * of @like.  Nobody else can use it until they are set.
 */
static struct dentry *recycle_mkdir(struct recycle_ctx *ctx, struct dentry *dir,
				    struct dentry *new, struct dentry *like)
{
	int err;

	new = vfs_mkdir(ctx->idmap, d_inode(dir), new, 0700);
	if (IS_ERR(new))
		return new;
	if (d_is_negative(new)) {
		dput(new);
		return ERR_PTR(-ENOENT);
	}

	err = recycle_copy_access(ctx, new, like);
	/* Start again if they have changed, and fail if they do not stick */
	if (!err && !recycle_same_access(ctx, new, like))
		err = -ESTALE;
	if (err) {
		vfs_rmdir(ctx->idmap, d_inode(dir), new);
		dput(new);
		return ERR_PTR(err);
	}
	return new;
}

/*
 * Find or make the directory in @dir that stands for the directory @like.
 *
 * A directory is only used if its permissions are those of @like.  Otherwise a
 * file from a private directory could end up where others can read it, because
 * of an older directory with the same name or one that was put there on purpose.
 */
static struct dentry *recycle_subdir(struct recycle_ctx *ctx,
				     struct dentry *dir, struct dentry *like)
{
	struct name_snapshot name;
	struct dentry *sub;
	bool created = false;
	struct qstr spelling;
	unsigned int n;

	take_dentry_name_snapshot(&name, like);
	spelling = name.name;
	/* For Windows, "Docs" and "docs" are one directory */
	sub = lookup_noperm_unlocked(&spelling, dir);
	if (!IS_ERR(sub) && d_is_negative(sub) &&
	    recycle_scan(ctx, dir, name.name.name, name.name.len, true,
			 ctx->spelling))
		spelling.name = ctx->spelling;
	if (!IS_ERR(sub))
		dput(sub);

	inode_lock_nested(d_inode(dir), I_MUTEX_PARENT);
	for (n = 1; ; n++) {
		if (n > RECYCLE_DIRS_MAX) {
			sub = ERR_PTR(-ENOSPC);
			break;
		}
		sub = recycle_lookup(ctx, dir, &spelling, n, true);
		if (IS_ERR(sub))
			break;
		if (d_is_negative(sub)) {
			/* The owner may be somebody else, so do it as root */
			scoped_with_kernel_creds()
				sub = recycle_mkdir(ctx, dir, sub, like);
			created = !IS_ERR(sub);
			break;
		}
		if (d_is_dir(sub) && !d_mountpoint(sub) &&
		    recycle_same_access(ctx, sub, like))
			break;
		dput(sub);
	}
	inode_unlock(d_inode(dir));
	release_dentry_name_snapshot(&name);

	if (created)
		smb_break_dir_lease(dir);
	/* Somebody removed @dir */
	if (sub == ERR_PTR(-ENOENT))
		sub = ERR_PTR(-ESTALE);
	return sub;
}

static void recycle_put_dirs(struct recycle_ctx *ctx)
{
	struct recycle_dir *dir, *tmp;

	list_for_each_entry_safe(dir, tmp, &ctx->dirs, list) {
		list_del(&dir->list);
		dput(dir->dentry);
		kfree(dir);
	}
}

/* Collect the directories from the root of the share down to the file */
static int recycle_get_dirs(struct recycle_ctx *ctx)
{
	struct dentry *dentry = dget_parent(ctx->file);
	size_t len = strlen(RECYCLE_BIN) + 1;

	while (dentry != ctx->root) {
		struct recycle_dir *dir;

		/* Somebody else has moved it to the bin, or out of the share */
		if (dentry == ctx->bin || IS_ROOT(dentry)) {
			int err = dentry == ctx->bin ? -ESTALE : -EXDEV;

			dput(dentry);
			return err;
		}
		dir = kmalloc(sizeof(*dir), KSMBD_DEFAULT_GFP);
		if (!dir) {
			dput(dentry);
			return -ENOMEM;
		}
		dir->dentry = dentry;
		list_add(&dir->list, &ctx->dirs);
		len += READ_ONCE(dentry->d_name.len) + 1;
		dentry = dget_parent(dentry);
	}
	dput(dentry);

	/* Nobody could open the file by its path in the bin any more */
	return len > PATH_MAX - NAME_MAX - 1 ? -ENAMETOOLONG : 0;
}

/*
 * Get what a directory allows everybody (@least), and what it allows anybody
 * (@most).  ksmbd gives an ACL to each directory that it makes, so it takes more
 * than comparing the mode to see that two of them are open to the same people.
 */
static int recycle_get_access(struct inode *inode, unsigned int *least,
			      unsigned int *most)
{
	unsigned int mode = inode->i_mode, mask = 7;
	struct posix_acl_entry *entry, *end;
	struct posix_acl *acl = NULL;

	*least = (mode >> 6) & (mode >> 3) & mode & 7;
	*most = ((mode >> 6) | (mode >> 3) | mode) & 7;

	if (IS_ENABLED(CONFIG_FS_POSIX_ACL))
		acl = get_inode_acl(inode, ACL_TYPE_ACCESS);
	if (IS_ERR(acl))
		return PTR_ERR(acl);
	if (!acl)
		return 0;

	*least = 7;
	*most = 0;
	FOREACH_ACL_ENTRY(entry, acl, end)
		if (entry->e_tag == ACL_MASK)
			mask = entry->e_perm;
	FOREACH_ACL_ENTRY(entry, acl, end) {
		unsigned int perm = entry->e_perm;

		if (entry->e_tag == ACL_MASK)
			continue;
		if (entry->e_tag != ACL_USER_OBJ && entry->e_tag != ACL_OTHER)
			perm &= mask;
		*least &= perm;
		*most |= perm;
	}
	posix_acl_release(acl);
	return 0;
}

/*
 * Whether everybody who can get at a file in the bin itself could also get at
 * it where it is now
 */
static bool recycle_may_flatten(struct recycle_ctx *ctx)
{
	unsigned int bin_least, bin_most, least, most;
	struct recycle_dir *dir;

	if (recycle_get_access(d_inode(ctx->bin), &bin_least, &bin_most))
		return false;

	list_for_each_entry(dir, &ctx->dirs, list) {
		bool same;

		if (recycle_same_access(ctx, ctx->bin, dir->dentry))
			continue;
		if (recycle_get_access(d_inode(dir->dentry), &least, &most) ||
		    (bin_most & ~least & (MAY_READ | MAY_EXEC)))
			return false;
		scoped_with_kernel_creds()
			same = recycle_same_ntacl(ctx, ctx->bin, dir->dentry);
		if (!same)
			return false;
	}
	return true;
}

/*
 * Find or make the directory in the bin that the file belongs in.  @flat is the
 * error that rules out this directory and leaves only the bin itself, or 0.
 */
static struct dentry *recycle_target_dir(struct recycle_ctx *ctx, int flat)
{
	struct dentry *target = dget(ctx->bin);
	struct recycle_dir *dir;
	int err;

	err = recycle_get_dirs(ctx);
	if (err == -ENAMETOOLONG && flat)
		err = 0;
	if (!err && flat && !recycle_may_flatten(ctx))
		err = flat;
	if (err) {
		dput(target);
		return ERR_PTR(err);
	}
	if (flat)
		return target;

	list_for_each_entry(dir, &ctx->dirs, list) {
		struct dentry *sub = recycle_subdir(ctx, target, dir->dentry);

		dput(target);
		if (IS_ERR(sub))
			return sub;
		target = sub;
	}
	return target;
}

/*
 * The users of a share with "force user" all have the same uid, and a name can
 * be given to somebody else later.  So this takes a group that only this user
 * has.  If there are several, the one with the highest number.
 */
static u32 recycle_who(void)
{
	const struct group_info *gi = current_cred()->group_info;
	u32 who = 0;
	int i;

	for (i = 0; i < gi->ngroups; i++)
		who = max(who, from_kgid(&init_user_ns, gi->gid[i]));
	return who;
}

static void recycle_unmark(struct mnt_idmap *idmap, struct dentry *file)
{
	/* Mostly there is none, and nothing depends on it */
	scoped_with_kernel_creds()
		vfs_removexattr(idmap, file, RECYCLE_MARK);
}

/*
 * Note who deletes the file.  Nobody can make up a trusted attribute over the
 * network.  A file is deleted also if this does not work, but then there must
 * not be an old mark either.
 */
static void recycle_mark(struct recycle_ctx *ctx)
{
	u32 now = ktime_get_real_seconds(), who = recycle_who();
	struct recycle_mark mark = {
		.who	= cpu_to_be32(who),
		.day	= cpu_to_be32(now),
		.at	= cpu_to_be32(now),
	};
	int err = -ENODATA;

	/* With another name, it would say who has deleted that one */
	if (who && d_inode(ctx->file)->i_nlink == 1) {
		scoped_with_kernel_creds()
			err = vfs_setxattr(ctx->idmap, ctx->file, RECYCLE_MARK,
					   &mark, sizeof(mark), 0);
	}
	if (err)
		recycle_unmark(ctx->idmap, ctx->file);
}

/* Move or link the file into @target.  Both parents are locked. */
static int recycle_enter(struct recycle_ctx *ctx, struct dentry *parent,
			 struct dentry *target, enum recycle_op op,
			 struct dentry **copy)
{
	struct inode *dir = d_inode(target);
	struct name_snapshot name;
	struct dentry *new;
	int err;

	take_dentry_name_snapshot(&name, ctx->file);
	new = recycle_free_name(ctx, target, &name.name);
	release_dentry_name_snapshot(&name);
	if (IS_ERR(new))
		return PTR_ERR(new);

	recycle_mark(ctx);
	if (op == RECYCLE_LINK) {
		err = vfs_link(ctx->file, ctx->idmap, dir, new, NULL);
		if (!err)
			*copy = dget(new);
		/* No hard links here, or no more for this file */
		if (err == -EMLINK || (err == -EPERM && !dir->i_op->link))
			op = RECYCLE_MOVE;
	}
	if (op == RECYCLE_MOVE) {
		struct renamedata rd = {
			.mnt_idmap	= ctx->idmap,
			.old_parent	= parent,
			.old_dentry	= ctx->file,
			.new_parent	= target,
			.new_dentry	= new,
		};

		err = vfs_rename(&rd);
	}
	if (err)
		recycle_unmark(ctx->idmap, ctx->file);
	dput(new);
	return err;
}

static int recycle_try(struct recycle_ctx *ctx, enum recycle_op op, int flat,
		       struct dentry **copy)
{
	struct dentry *target, *parent, *trap, *expected;
	struct name_snapshot name;
	int err;

	/* Somebody else has deleted it before */
	if (d_unhashed(ctx->file) || is_subdir(ctx->file, ctx->bin))
		return 0;

	target = recycle_target_dir(ctx, flat);
	if (IS_ERR(target)) {
		err = PTR_ERR(target);
		goto out_dirs;
	}
	if (op == RECYCLE_PREPARE) {
		err = inode_permission(ctx->idmap, d_inode(target),
				       MAY_WRITE | MAY_EXEC);
		goto out;
	}

	take_dentry_name_snapshot(&name, ctx->file);
	ctx->first = recycle_scan(ctx, target, name.name.name, name.name.len,
				  false, NULL) + 1;
	release_dentry_name_snapshot(&name);

	trap = lock_rename_child(ctx->file, target);
	if (IS_ERR(trap)) {
		err = PTR_ERR(trap);
		goto out;
	}

	/*
	 * No directory can get a new parent now, and nothing can happen to
	 * the file.  Check what may have changed before.
	 */
	parent = dget(ctx->file->d_parent);
	expected = list_empty(&ctx->dirs) ? ctx->root :
		list_last_entry(&ctx->dirs, struct recycle_dir, list)->dentry;
	if (d_unhashed(ctx->file) || d_is_negative(ctx->file))
		err = 0;
	else if (parent != expected || IS_DEADDIR(d_inode(target)) ||
		 ctx->bin->d_parent != ctx->root ||
		 !is_subdir(target, ctx->bin) ||
		 is_subdir(ctx->file, ctx->bin))
		err = -ESTALE;
	else
		err = recycle_enter(ctx, parent, target, op, copy);
	unlock_rename(parent, target);
	dput(parent);
	if (!err)
		smb_break_dir_lease(target);
out:
	dput(target);
out_dirs:
	recycle_put_dirs(ctx);
	return err;
}

/*
 * Move a file to the bin, or add a link to it there, or only make sure that
 * this can be done.
 *
 * Return:	0 on success, or if somebody else has deleted the file before,
 *		-ENOSPC or -EACCES if the file must stay where it is
 */
static int recycle_file(struct ksmbd_share_config *share, struct dentry *bin,
			const struct path *path, enum recycle_op op,
			struct dentry **copy)
{
	struct recycle_ctx *ctx;
	int flat = 0, tries = 0, err;

	/* The file is on another file system, and this is not going to copy it */
	if (path->mnt != share->vfs_path.mnt)
		return -EACCES;

	ctx = kmalloc(sizeof(*ctx), KSMBD_DEFAULT_GFP);
	if (!ctx)
		return -EACCES;
	ctx->share = share;
	ctx->idmap = mnt_idmap(path->mnt);
	ctx->root = share->vfs_path.dentry;
	ctx->bin = bin;
	ctx->file = path->dentry;
	INIT_LIST_HEAD(&ctx->dirs);

	err = mnt_want_write(path->mnt);
	if (err)
		goto out;
	do {
		cond_resched();
		err = recycle_try(ctx, op, flat, copy);
		/*
		 * If there is no room for the directories, put the file into
		 * the bin itself.  There always is room for a name in an empty
		 * bin, and if it is not empty, deleting from it frees some.
		 */
		if (!flat && (err == -ENOSPC || err == -EDQUOT ||
			      err == -ENAMETOOLONG)) {
			flat = err;
			err = -ESTALE;
		}
	} while (err == -ESTALE && ++tries < RECYCLE_TRIES_MAX);
	mnt_drop_write(path->mnt);
out:
	kfree(ctx);
	if (!err)
		return 0;
	pr_warn_ratelimited("cannot move %pd4 to the recycle bin, err %d\n",
			    path->dentry, err);
	return err == -ENOSPC || err == -EDQUOT ? -ENOSPC : -EACCES;
}

/*
 * Delete a file that is in the bin.
 *
 * Return:	0 on success, -ESTALE if the file is not in the bin any more
 */
static int recycle_unlink(struct dentry *bin, const struct path *path)
{
	struct dentry *parent, *trap, *file = path->dentry;
	int err;

	err = mnt_want_write(path->mnt);
	if (err)
		return err;

	/* As long as this is locked, nothing can be moved out of the bin */
	trap = lock_rename_child(file, bin);
	if (IS_ERR(trap)) {
		err = PTR_ERR(trap);
		goto out;
	}
	parent = dget(file->d_parent);
	/* The file is still open, so the dentry must not become negative */
	dget(file);
	if (d_unhashed(file) || d_is_negative(file))
		err = 0;
	else if (!is_subdir(file, bin))
		err = -ESTALE;
	else
		err = vfs_unlink(mnt_idmap(path->mnt), d_inode(parent), file,
				 NULL);
	dput(file);
	unlock_rename(parent, bin);
	dput(parent);
out:
	mnt_drop_write(path->mnt);
	return err;
}

void ksmbd_recycle_free(struct ksmbd_recycle *rec)
{
	if (!rec)
		return;
	ksmbd_share_config_put(rec->share);
	put_cred(rec->cred);
	kfree(rec);
}

/**
 * ksmbd_recycle_prepare() - get ready to delete the file of a handle
 * @work:	smb work of the request to delete
 * @fp:		handle that is about to be marked for deletion
 * @temporary:	really delete the file
 *
 * The file is moved when the last handle is closed, which is too late to tell
 * the client about a problem.  So look for the usual ones now, and make the
 * directories that will be needed.
 *
 * Return:	0 on success, -ENOSPC or -EACCES if the file must not be marked
 */
int ksmbd_recycle_prepare(struct ksmbd_work *work, struct ksmbd_file *fp,
			  bool temporary)
{
	struct ksmbd_share_config *share = work->tcon->share_conf;
	const struct path *path = &fp->filp->f_path;
	struct dentry *bin = NULL, *parent;
	struct inode *inode = file_inode(fp->filp);
	struct ksmbd_recycle *rec;
	int err = 0;

	/* Named streams are deleted without the file */
	if (ksmbd_stream_fd(fp))
		return 0;

	if (!temporary)
		bin = recycle_get_bin(share);
	if (IS_ERR(bin))
		return -EACCES;
	if (!bin)
		goto remember;
	if (d_is_dir(path->dentry)) {
		/* Only an administrator can switch the bin off */
		err = path->dentry == bin ? -EACCES : 0;
		if (err)
			goto out;
		goto remember;
	}

	err = -EACCES;
	if (IS_IMMUTABLE(inode) || IS_APPEND(inode))
		goto out;
	parent = dget_parent(path->dentry);
	if (!check_sticky(mnt_idmap(path->mnt), d_inode(parent), inode))
		err = recycle_file(share, bin, path, RECYCLE_PREPARE, NULL);
	dput(parent);
	if (err)
		goto out;

remember:
	rec = kmalloc(sizeof(*rec), KSMBD_DEFAULT_GFP);
	if (!rec) {
		err = -EACCES;
		goto out;
	}
	atomic_inc(&share->refcount);
	rec->share = share;
	rec->cred = get_cred(fp->filp->f_cred);
	rec->from_bin = fp->from_recycle_bin;
	rec->temporary = temporary;
	rec->writable = work->tcon->writable;

	down_write(&fp->f_ci->m_lock);
	swap(rec, fp->f_ci->m_recycle);
	up_write(&fp->f_ci->m_lock);
	ksmbd_recycle_free(rec);
out:
	dput(bin);
	return err;
}

/**
 * ksmbd_recycle_delete() - delete a file after its last handle was closed
 * @rec:	what ksmbd_recycle_prepare() has found out, or NULL
 * @filp:	the file
 *
 * If the file cannot be moved to the recycle bin, it stays where it is.
 *
 * Return:	0 on success, otherwise error
 */
int ksmbd_recycle_delete(struct ksmbd_recycle *rec, struct file *filp)
{
	const struct cred *saved_cred;
	struct dentry *bin;
	int err = -ESTALE;

	if (!rec)
		return ksmbd_vfs_unlink(filp);

	/* The rules may have changed since then, and so may the file */
	saved_cred = override_creds(rec->cred);
	err = ksmbd_rules_allow_share(rec->share, rec->writable, &filp->f_path,
				      FILE_DELETE_LE);
	revert_creds(saved_cred);
	if (err)
		return err;
	if (rec->temporary || d_is_dir(filp->f_path.dentry))
		return ksmbd_vfs_unlink(filp);

	err = -ESTALE;
	bin = recycle_get_bin(rec->share);
	/* Switched off in the meantime */
	if (!bin)
		return ksmbd_vfs_unlink(filp);

	saved_cred = override_creds(rec->cred);
	if (IS_ERR(bin)) {
		err = PTR_ERR(bin);
	} else {
		if (rec->from_bin)
			err = recycle_unlink(bin, &filp->f_path);
		if (err == -ESTALE)
			err = recycle_file(rec->share, bin, &filp->f_path,
					   RECYCLE_MOVE, NULL);
		dput(bin);
	}
	revert_creds(saved_cred);

	return err;
}

/**
 * ksmbd_recycle_check_replaced() - check if a rename may replace its target
 * @rep:	state of ksmbd_recycle_rename()
 * @source:	file that is renamed
 * @target:	what has the new name now, may be negative
 *
 * Called with the parents of both locked.
 *
 * Return:	0 to go on, -EAGAIN if the target has to be saved first,
 *		otherwise error
 */
int ksmbd_recycle_check_replaced(struct ksmbd_recycle_replace *rep,
				 struct dentry *source, struct dentry *target)
{
	rep->replaces = false;
	if (!rep->bin)
		return 0;
	/* Only an administrator can switch the bin off */
	if (source == rep->bin || target == rep->bin)
		return -EACCES;
	if (d_is_negative(target) || d_is_dir(target) ||
	    d_inode(target) == d_inode(source))
		return 0;
	/* The link in the bin was made for this very file, and is still there */
	if (rep->copy && !d_unhashed(rep->copy) &&
	    d_inode(rep->copy) == d_inode(target)) {
		rep->replaces = true;
		return 0;
	}
	if (is_subdir(target, rep->bin))
		return 0;

	rep->target = dget(target);
	return -EAGAIN;
}

/*
 * Remove the link in the bin again, the file was not replaced.  Leave it alone
 * if somebody has moved it out of the bin, or if it is the only one now.
 */
static void recycle_undo_link(struct vfsmount *mnt,
			      struct ksmbd_recycle_replace *rep)
{
	struct dentry *parent;

	if (!rep->copy)
		return;

	if (!mnt_want_write(mnt)) {
		parent = dget_parent(rep->copy);
		if (!ksmbd_vfs_lock_parent(parent, rep->copy)) {
			if (!d_unhashed(rep->copy) &&
			    is_subdir(rep->copy, rep->bin) &&
			    d_inode(rep->copy)->i_nlink > 1) {
				recycle_unmark(mnt_idmap(mnt), rep->copy);
				vfs_unlink(mnt_idmap(mnt), d_inode(parent),
					   rep->copy, NULL);
			}
			inode_unlock(d_inode(parent));
		}
		dput(parent);
		mnt_drop_write(mnt);
	}
	dput(rep->copy);
	rep->copy = NULL;
}

/**
 * ksmbd_recycle_rename() - rename a file, keep a file that this replaces
 * @work:	smb work
 * @old_path:	file to rename
 * @newname:	new name relative to the share
 * @flags:	flags for ksmbd_vfs_rename()
 *
 * The file that is replaced gets a hard link in the recycle bin first.  So the
 * rename is still a single step for everybody else, and also if the power
 * fails: the new name always is either the old or the new file.
 *
 * Return:	0 on success, otherwise error
 */
int ksmbd_recycle_rename(struct ksmbd_work *work, const struct path *old_path,
			 char *newname, int flags)
{
	struct ksmbd_share_config *share = work->tcon->share_conf;
	struct ksmbd_recycle_replace rep = {};
	int tries = 0, err;

	rep.bin = recycle_get_bin(share);
	if (IS_ERR(rep.bin))
		return -EACCES;

	for (;;) {
		struct path target;

		err = ksmbd_vfs_rename(work, old_path, newname, flags, &rep);
		if (!rep.target)
			break;

		/* It is not the file that has been linked any more */
		recycle_undo_link(old_path->mnt, &rep);

		target.mnt = old_path->mnt;
		target.dentry = rep.target;
		err = recycle_file(share, rep.bin, &target, RECYCLE_LINK,
				   &rep.copy);
		dput(rep.target);
		rep.target = NULL;
		if (err)
			break;
		if (++tries >= RECYCLE_TRIES_MAX) {
			err = -EACCES;
			break;
		}
	}
	/* If somebody else has deleted the file meanwhile, it is there twice */
	if (err || !rep.replaces)
		recycle_undo_link(old_path->mnt, &rep);
	dput(rep.copy);
	dput(rep.bin);
	return err;
}

/**
 * ksmbd_recycle_name() - move a file away that a new hard link will replace
 * @work:	smb work
 * @name:	name relative to the share
 * @filp:	file that the link is for
 *
 * Return:	0 if the caller may delete what it finds under this name,
 *		1 if it must not, because it was moved or did not exist,
 *		otherwise error
 */
int ksmbd_recycle_name(struct ksmbd_work *work, char *name, struct file *filp)
{
	struct ksmbd_share_config *share = work->tcon->share_conf;
	struct dentry *bin;
	struct path path;
	int err;

	bin = recycle_get_bin(share);
	if (!bin)
		return 0;
	if (IS_ERR(bin))
		return -EACCES;

	err = ksmbd_vfs_kern_path(work, name, LOOKUP_NO_SYMLINKS, &path, false);
	if (err) {
		err = err == -ENOENT ? 1 : err;
		goto out;
	}
	if (path.dentry == bin) {
		err = -EACCES;
	} else if (d_inode(path.dentry) == file_inode(filp)) {
		err = 1;
	} else if (d_is_dir(path.dentry) || is_subdir(path.dentry, bin)) {
		err = 0;
	} else {
		err = recycle_file(share, bin, &path, RECYCLE_MOVE, NULL);
		if (!err)
			err = 1;
	}
	path_put(&path);
out:
	dput(bin);
	return err;
}
