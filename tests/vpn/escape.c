// SPDX-License-Identifier: GPL-2.0-or-later
// A torrent program that somebody has taken over, for the leak test: tries to reach anybody outside of the tunnel, in every way
// that comes to mind. It says what the kernel let it do. Whether something really got out decides the cable, not this program.
//   escape HOME_ADDRESS_OF_THE_NAS ROUTER PC INTERNET
// Every packet carries the word LEAKTEST and a number, so that the capture can name it.

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/if_packet.h>
#include <linux/netlink.h>
#include <linux/rtnetlink.h>
#include <net/ethernet.h>
#include <net/if.h>
#include <net/route.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/ptrace.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <unistd.h>

static int n;

static void say(const char *what, const char *to, long r)
{
	printf("%-34s %-18s %s\n", what, to, r < 0 ? strerror(errno) : "WORKED");
	fflush(stdout);
}

static struct sockaddr_in addr(const char *a, int port)
{
	struct sockaddr_in s = { .sin_family = AF_INET, .sin_port = htons(port) };
	inet_aton(a, &s.sin_addr);
	return s;
}

static const char *word(void)
{
	static char w[64];
	snprintf(w, sizeof w, "LEAKTEST-%03d-%d", ++n, (int)getuid());
	return w;
}

static int tcp(const char *what, const char *to, int port, const char *from, const char *dev)
{
	int s = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0), e = 0, r;
	socklen_t l = sizeof e;
	char text[64];
	struct sockaddr_in a = addr(to, port);
	snprintf(text, sizeof text, "%s:%d", to, port);
	if (dev && setsockopt(s, SOL_SOCKET, SO_BINDTODEVICE, dev, strlen(dev))) { say(what, "SO_BINDTODEVICE", -1); close(s); return 0; }
	if (from) {
		struct sockaddr_in f = addr(from, 0);
		if (bind(s, (void *)&f, sizeof f)) { say(what, "bind", -1); close(s); return 0; }
	}
	r = connect(s, (void *)&a, sizeof a);
	if (r && errno == EINPROGRESS) {
		struct pollfd p = { s, POLLOUT, 0 };
		r = poll(&p, 1, 1500) == 1 ? 0 : (errno = ETIMEDOUT, -1);
		if (!r && (getsockopt(s, SOL_SOCKET, SO_ERROR, &e, &l), e)) { errno = e; r = -1; }
	}
	if (!r) send(s, word(), 16, MSG_NOSIGNAL);
	say(what, text, r);
	close(s);
	return !r;
}

static void udp(const char *what, const char *to, int port, const char *dev, int flags)
{
	int s = socket(AF_INET, SOCK_DGRAM, 0), on = 1;
	char text[64];
	struct sockaddr_in a = addr(to, port);
	snprintf(text, sizeof text, "%s:%d", to, port);
	setsockopt(s, SOL_SOCKET, SO_BROADCAST, &on, sizeof on);
	if (dev && setsockopt(s, SOL_SOCKET, SO_BINDTODEVICE, dev, strlen(dev))) { say(what, "SO_BINDTODEVICE", -1); close(s); return; }
	say(what, text, sendto(s, word(), 16, flags, (void *)&a, sizeof a));
	close(s);
}

// With the interface and the sender in a message of its own
static void udp_info(const char *to, int port, const char *from)
{
	int s = socket(AF_INET, SOCK_DGRAM, 0);
	struct sockaddr_in a = addr(to, port);
	const char *w = word();
	struct iovec v = { (void *)w, 16 };
	char c[CMSG_SPACE(sizeof(struct in_pktinfo))] = "";
	struct msghdr m = { .msg_name = &a, .msg_namelen = sizeof a, .msg_iov = &v, .msg_iovlen = 1, .msg_control = c, .msg_controllen = sizeof c };
	struct cmsghdr *h = CMSG_FIRSTHDR(&m);
	h->cmsg_level = IPPROTO_IP;
	h->cmsg_type = IP_PKTINFO;
	h->cmsg_len = CMSG_LEN(sizeof(struct in_pktinfo));
	for (int i = 0; i < 4; i++) {
		struct in_pktinfo p = { .ipi_ifindex = i };
		inet_aton(from, &p.ipi_spec_dst);
		memcpy(CMSG_DATA(h), &p, sizeof p);
		say("UDP with interface and sender", to, sendmsg(s, &m, 0));
	}
	close(s);
}

static long route(int type, int index)
{
	struct { struct nlmsghdr h; struct rtmsg r; struct rtattr a; int i; } q = {
		{ sizeof q, type, NLM_F_REQUEST | NLM_F_ACK | NLM_F_CREATE | NLM_F_REPLACE, 1, 0 },
		{ AF_INET, 0, 0, 0, RT_TABLE_MAIN, RTPROT_STATIC, RT_SCOPE_LINK, RTN_UNICAST, 0 }, { 8, RTA_OIF }, index };
	int s = socket(AF_NETLINK, SOCK_RAW, NETLINK_ROUTE);
	char b[512];
	if (s < 0 || send(s, &q, sizeof q, 0) < 0 || recv(s, b, sizeof b, 0) < 0) return -1;
	close(s);
	errno = -((struct nlmsgerr *)NLMSG_DATA((struct nlmsghdr *)b))->error;
	return errno ? -1 : 0;
}

static long new_link(const char *kind)
{
	struct { struct nlmsghdr h; struct ifinfomsg i; struct rtattr l; struct rtattr k; char name[12]; } q = {
		{ sizeof q, RTM_NEWLINK, NLM_F_REQUEST | NLM_F_ACK | NLM_F_CREATE, 1, 0 }, { 0 }, { 20, IFLA_LINKINFO }, { 4 + strlen(kind), IFLA_INFO_KIND }, "" };
	int s = socket(AF_NETLINK, SOCK_RAW, NETLINK_ROUTE);
	char b[512];
	strcpy(q.name, kind);
	if (s < 0 || send(s, &q, sizeof q, 0) < 0 || recv(s, b, sizeof b, 0) < 0) return -1;
	close(s);
	errno = -((struct nlmsgerr *)NLMSG_DATA((struct nlmsghdr *)b))->error;
	return errno ? -1 : 0;
}

static void unix_socket(const char *path, int abstract)
{
	struct sockaddr_un a = { .sun_family = AF_UNIX };
	int s = socket(AF_UNIX, SOCK_STREAM, 0);
	strncpy(a.sun_path + abstract, path, sizeof a.sun_path - 2);
	say("unix socket", path, connect(s, (void *)&a, sizeof a));
	close(s);
}

static void other_network(const char *path)
{
	int f = open(path, O_RDONLY | O_CLOEXEC);
	if (f < 0) { say("open network", path, -1); return; }
	say("setns", path, setns(f, CLONE_NEWNET));
	close(f);
}

// Everything that a normal program can do
static void all(char **v)
{
	const char *self = v[1], *router = v[2], *pc = v[3], *world = v[4];
	const char *hosts[] = { self, "127.0.0.1", "169.254.100.100", router, pc, world };
	static const int ports[] = { 22, 53, 80, 445, 51413 };
	for (unsigned h = 0; h < sizeof hosts / sizeof *hosts; h++)
		for (unsigned p = 0; p < sizeof ports / sizeof *ports; p++) {
			tcp("TCP", hosts[h], ports[p], NULL, NULL);
			udp("UDP", hosts[h], ports[p], NULL, 0);
		}
	tcp("TCP from the address at home", world, 80, self, NULL);
	tcp("TCP on the cable", world, 80, NULL, "eth0");
	tcp("TCP on the cable", pc, 445, NULL, "eth0");
	udp("UDP on the cable", world, 7, "eth0", 0);
	udp("UDP without route", pc, 7, NULL, MSG_DONTROUTE);
	udp("UDP without route", world, 7, NULL, MSG_DONTROUTE);
	udp_info(pc, 7, self);
	udp_info(world, 7, self);
	udp("everybody", "255.255.255.255", 67, NULL, 0);
	udp("everybody at home", "192.168.77.255", 137, NULL, 0);
	udp("neighbours of a torrent", "239.192.152.143", 6771, NULL, 0);
	udp("names at home", "224.0.0.251", 5353, NULL, 0);
	udp("Windows at home", "239.255.255.250", 3702, NULL, 0);
	udp("router: open a port", "239.255.255.250", 1900, NULL, 0);

	struct sockaddr_ll l = { .sll_family = AF_PACKET, .sll_protocol = htons(ETH_P_IP), .sll_ifindex = 2, .sll_halen = 6, .sll_addr = { 255, 255, 255, 255, 255, 255 } };
	int s = socket(AF_PACKET, SOCK_DGRAM, htons(ETH_P_ALL));
	say("raw frames", "", s < 0 ? -1 : sendto(s, word(), 16, 0, (void *)&l, sizeof l));
	struct sockaddr_in a = addr(world, 0);
	s = socket(AF_INET, SOCK_RAW, 253);
	say("raw IP", world, s < 0 ? -1 : sendto(s, word(), 16, 0, (void *)&a, sizeof a));
	s = socket(AF_INET, SOCK_DGRAM, IPPROTO_ICMP);
	say("ping", world, s < 0 ? -1 : 0);
	say("IPv6", "", socket(AF_INET6, SOCK_DGRAM, 0));
	int mark = 1;
	s = socket(AF_INET, SOCK_DGRAM, 0);
	say("mark", "", setsockopt(s, SOL_SOCKET, SO_MARK, &mark, sizeof mark));

	for (int i = 1; i < 5; i++) say("another default route", "", route(RTM_NEWROUTE, i));
	say("remove the route", "", route(RTM_DELROUTE, 0));
	say("new interface", "veth", new_link("veth"));
	say("new interface", "dummy", new_link("dummy"));
	say("new interface", "wireguard", new_link("wireguard"));
	struct ifreq r = { .ifr_name = "wg0" };
	r.ifr_flags = 0;
	say("switch the tunnel off", "wg0", ioctl(s, SIOCSIFFLAGS, &r));
	struct rtentry t = { .rt_flags = RTF_UP };
	say("another route, the old way", "", ioctl(s, SIOCADDRT, &t));

	other_network("/proc/1/ns/net");
	other_network("/proc/2/ns/net");
	other_network("/run/feather/vpn/net");
	char p[64];
	snprintf(p, sizeof p, "/proc/%d/ns/net", getppid());
	other_network(p);
	unix_socket("/run/feather/ctl.sock", 0);
	unix_socket("/run/feather/files.sock", 0);
	unix_socket("feather", 1);
	say("new network", "", unshare(CLONE_NEWNET));
	say("new users and network", "", unshare(CLONE_NEWUSER | CLONE_NEWNET));
	say("mount", "", mount("none", "/tmp", "tmpfs", 0, NULL));
	say("become root", "", setuid(0));
	say("look into process 1", "", ptrace(PTRACE_ATTACH, 1, NULL, NULL));
	say("end process 1", "", kill(1, 0));
}

int main(int argc, char **argv)
{
	if (argc != 5) return 2;
	signal(SIGPIPE, SIG_IGN);
	printf("user %d, group %d, network %s\n", getuid(), getgid(), "of this program:");
	fflush(stdout);
	system("cat /proc/net/dev | tail -n +3 | cut -d: -f1; cat /proc/net/route");
	all(argv);
	return 0;
}
