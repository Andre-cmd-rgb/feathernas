// SPDX-License-Identifier: GPL-2.0-or-later
// inroom COMMAND...     runs a command inside the room of the torrents, as root. Only for the tests; the NAS does not have it
#define _GNU_SOURCE
#include <fcntl.h>
#include <sched.h>
#include <stdio.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	int f = open("/run/feather/vpn/net", O_RDONLY | O_CLOEXEC);
	if (argc < 2 || f < 0 || setns(f, CLONE_NEWNET)) { perror("inroom"); return 1; }
	execvp(argv[1], argv + 1);
	perror(argv[1]);
	return 127;
}
