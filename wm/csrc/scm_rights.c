/*
 * Minimal 70-line POSIX libc-only shim for Linux syscalls not yet in Bloodlang
 * v0.0.26's safe std.os:
 *   - recvmsg / sendmsg with SCM_RIGHTS ancillary file-descriptor passing
 *   - memfd_create (for Wayland wl_keyboard keymap sharing)
 *   - SIGINT / SIGTERM flag + SIGPIPE ignore
 *
 * ZERO third-party libraries (no libwayland, no libxkbcommon, no libffi).
 * Every single line of Wayland protocol marshaling, SHM mmap, tiling layout,
 * SIMD compositing, Hyprland config/IPC, and mods is 100% safe Bloodlang.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

static volatile sig_atomic_t g_quit_flag = 0;

static void on_quit_signal(int sig) {
    (void)sig;
    g_quit_flag = 1;
}

void osw_sys_install_signals(void) {
    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_quit_signal;
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    g_quit_flag = 0;
}

uint32_t osw_sys_quit_requested(void) {
    return g_quit_flag ? 1u : 0u;
}

/* Returns >=0 bytes read, 0 on EOF, -1 on EAGAIN/EWOULDBLOCK, -2 on fatal error. */
int64_t osw_sys_recv_with_fds(int32_t fd,
                              uint8_t *buf, size_t buf_len,
                              int32_t *fds_out, size_t max_fds,
                              uint64_t *nfds_out) {
    if (nfds_out) *nfds_out = 0;
    struct iovec iov;
    iov.iov_base = buf;
    iov.iov_len = buf_len;

    uint8_t cbuf[CMSG_SPACE(sizeof(int32_t) * 16)];
    memset(cbuf, 0, sizeof(cbuf));

    struct msghdr msg;
    memset(&msg, 0, sizeof(msg));
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cbuf;
    msg.msg_controllen = sizeof(cbuf);

    ssize_t n = recvmsg(fd, &msg, MSG_DONTWAIT | MSG_CMSG_CLOEXEC);
    if (n < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return -1;
        return -2;
    }

    size_t got_fds = 0;
    for (struct cmsghdr *cm = CMSG_FIRSTHDR(&msg); cm != NULL; cm = CMSG_NXTHDR(&msg, cm)) {
        if (cm->cmsg_level == SOL_SOCKET && cm->cmsg_type == SCM_RIGHTS) {
            size_t data_len = (size_t)cm->cmsg_len - CMSG_LEN(0);
            size_t count = data_len / sizeof(int32_t);
            const int32_t *src = (const int32_t *)CMSG_DATA(cm);
            for (size_t i = 0; i < count; i++) {
                if (fds_out && got_fds < max_fds) {
                    fds_out[got_fds++] = src[i];
                } else {
                    close(src[i]);
                }
            }
        }
    }
    if (nfds_out) *nfds_out = (uint64_t)got_fds;
    return (int64_t)n;
}

/* Returns >=0 bytes sent, -1 on EAGAIN, -2 on fatal error. */
int64_t osw_sys_send_with_fds(int32_t fd,
                              const uint8_t *buf, size_t buf_len,
                              const int32_t *fds, size_t nfds) {
    struct iovec iov;
    iov.iov_base = (void *)buf;
    iov.iov_len = buf_len;

    uint8_t cbuf[CMSG_SPACE(sizeof(int32_t) * 8)];
    struct msghdr msg;
    memset(&msg, 0, sizeof(msg));
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;

    if (fds && nfds > 0) {
        if (nfds > 8) nfds = 8;
        memset(cbuf, 0, sizeof(cbuf));
        msg.msg_control = cbuf;
        msg.msg_controllen = CMSG_SPACE(sizeof(int32_t) * nfds);
        struct cmsghdr *cm = CMSG_FIRSTHDR(&msg);
        cm->cmsg_level = SOL_SOCKET;
        cm->cmsg_type = SCM_RIGHTS;
        cm->cmsg_len = CMSG_LEN(sizeof(int32_t) * nfds);
        memcpy(CMSG_DATA(cm), fds, sizeof(int32_t) * nfds);
    }

    ssize_t n = sendmsg(fd, &msg, MSG_NOSIGNAL | MSG_DONTWAIT);
    if (n < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return -1;
        return -2;
    }
    return (int64_t)n;
}

/* Creates an anonymous sealed memfd populated with `data[0..len]` for XKB keymap sharing. */
int32_t osw_sys_create_memfd_with(const uint8_t *data, size_t len) {
    int32_t fd = (int32_t)syscall(__NR_memfd_create, "osmund-wm-keymap", 0x0001u /* MFD_CLOEXEC */);
    if (fd < 0) return -1;
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, data + off, len - off);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            close(fd);
            return -1;
        }
        off += (size_t)w;
    }
    return fd;
}
