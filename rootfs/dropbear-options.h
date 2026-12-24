/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Keys only. "ssh -L" stays: it is the safe way to the web page from a network that is not trusted */
#define DROPBEAR_SVR_PASSWORD_AUTH 0
#define DROPBEAR_SVR_PAM_AUTH 0
#define DROPBEAR_SVR_REMOTETCPFWD 0
#define DROPBEAR_SVR_AGENTFWD 0
#define DROPBEAR_X11FWD 0
#define DROPBEAR_SFTPSERVER 0
/* ChaCha20 is the fastest cipher on ARMv5; AES stays for clients without it */
#define DROPBEAR_AES256 0
