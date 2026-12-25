/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Signing of SMB3 messages
 */

#ifndef __KSMBD_SIGN_H__
#define __KSMBD_SIGN_H__

#include <linux/types.h>

struct kvec;

int ksmbd_sign_cmac_async(const char *key, struct kvec *iov, int n_vec,
			  char *sig);
bool ksmbd_sign_check_due(void);
void ksmbd_sign_engine_wrong(void);
void ksmbd_sign_init(void);
void ksmbd_sign_exit(void);

#endif /* __KSMBD_SIGN_H__ */
