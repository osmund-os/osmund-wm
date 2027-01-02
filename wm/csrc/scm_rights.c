/*
 * Minimal POSIX + Linux Kernel UAPI shim for syscalls/ioctls absent from Bloodlang
 * v0.0.26 safe `std.os`:
 *   - recvmsg / sendmsg with SCM_RIGHTS fd passing + SO_PEERCRED client PID
 *   - memfd_create + SHM pool pixel copy (for zwlr_screencopy & nested Wayland client)
 *   - AF_UNIX client connect (for nested Wayland backend)
 *   - Detached /bin/sh process spawn with OSmund Wayland env (for exec / exec-once)
 *   - Direct Linux DRM/KMS dumb-buffer double-buffered scanout (zero libdrm!)
 *   - Direct Linux evdev /dev/input/event* reader (zero libinput!)
 *   - SIGINT / SIGTERM / SIGCHLD / SIGPIPE handling
 *
 * ZERO third-party libraries (links strictly libc.so.6 + ld-linux-x86-64.so.2).
 * Every single line of Wayland protocol logic, tiling/master/group layouts,
 * Hyprland 0.53 config/regex/mods/IPC, animations, and AVX2 compositing is
 * 100% pure zero-unsafe Bloodlang.
 */

#define _GNU_SOURCE
#include <drm/drm.h>
#include <drm/drm_mode.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <linux/input.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <linux/netlink.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile sig_atomic_t g_quit_flag = 0;

static volatile sig_atomic_t g_quit_signal = 0;
static volatile sig_atomic_t g_quit_sender = 0;
static void on_quit_signal(int sig, siginfo_t *info, void *ctx) {
    (void)ctx;
    g_quit_signal = sig;
    g_quit_sender = info ? (sig_atomic_t)info->si_pid : 0;
    g_quit_flag = 1;
}

/* Which signal asked us to stop, and the process that sent it (0 = the kernel or a terminal). */
int32_t osw_sys_quit_signal(void) { return (int32_t)g_quit_signal; }
int32_t osw_sys_quit_sender(void) { return (int32_t)g_quit_sender; }

static void on_sigchld(int sig) {
    (void)sig;
    int saved = errno;
    while (waitpid(-1, NULL, WNOHANG) > 0) {}
    errno = saved;
}

/* Publish OSmund session identity. HYPRLAND_INSTANCE_SIGNATURE stays as the
 * IPC socket key that hyprctl and Quickshell already use. */
void osw_sys_publish_session_identity(const uint8_t *sig, size_t sig_len) {
    setenv("XDG_CURRENT_DESKTOP", "OSmund", 1);
    setenv("XDG_SESSION_DESKTOP", "OSmund", 1);
    setenv("XDG_SESSION_TYPE", "wayland", 1);
    if (sig && sig_len > 0) {
        char sig_buf[256];
        size_t n = sig_len < 255 ? sig_len : 255;
        memcpy(sig_buf, sig, n);
        sig_buf[n] = '\0';
        setenv("OSMUND_WM_INSTANCE_SIGNATURE", sig_buf, 1);
        setenv("HYPRLAND_INSTANCE_SIGNATURE", sig_buf, 1);
    }
}

void osw_sys_install_signals(void) {
    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = on_quit_signal;
    sa.sa_flags = SA_SIGINFO;
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);

    struct sigaction sc;
    memset(&sc, 0, sizeof(sc));
    sc.sa_handler = on_sigchld;
    sc.sa_flags = SA_RESTART | SA_NOCLDSTOP;
    sigaction(SIGCHLD, &sc, NULL);

    g_quit_flag = 0;
}

uint32_t osw_sys_quit_requested(void) {
    return g_quit_flag ? 1u : 0u;
}

int32_t osw_sys_getpid(void) {
    return (int32_t)getpid();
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

/* Returns peer process PID for an AF_UNIX client socket via SO_PEERCRED (0 on error). */
int32_t osw_sys_get_peer_pid(int32_t fd) {
    struct ucred cred;
    socklen_t len = sizeof(cred);
    memset(&cred, 0, sizeof(cred));
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &len) == 0) {
        return (int32_t)cred.pid;
    }
    return 0;
}

/* Creates an anonymous memfd populated with `data[0..len]` for XKB keymap sharing. */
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

/* Creates an anonymous memfd sized to `size` bytes (for nested Wayland SHM buffers). */
int32_t osw_sys_create_memfd_sized(uint64_t size) {
    int32_t fd = (int32_t)syscall(__NR_memfd_create, "osmund-wm-shm", 0x0001u);
    if (fd < 0) return -1;
    if (ftruncate(fd, (off_t)size) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

/*
 * Copies compositor ARGB/XRGB pixels into a client or nested Wayland SHM fd
 * at `dst_offset` with `dst_stride` bytes/row. Returns 1 on success, 0 on error.
 */
uint32_t osw_sys_write_shm_fd(int32_t fd,
                              uint64_t dst_offset,
                              const uint32_t *pixels, size_t pixels_len,
                              uint32_t src_w, uint32_t src_h,
                              uint32_t src_x, uint32_t src_y,
                              uint32_t dst_w, uint32_t dst_h,
                              uint32_t dst_stride) {
    if (fd < 0 || !pixels || dst_w == 0 || dst_h == 0 || dst_stride < dst_w * 4u) return 0u;
    if ((uint64_t)src_w * (uint64_t)src_h > (uint64_t)pixels_len) return 0u;
    uint64_t map_len = dst_offset + (uint64_t)dst_h * (uint64_t)dst_stride;
    void *ptr = mmap(NULL, (size_t)map_len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (ptr == MAP_FAILED) return 0u;

    uint8_t *dst_base = (uint8_t *)ptr + dst_offset;
    uint32_t copy_w = dst_w;
    if (src_x >= src_w) copy_w = 0;
    else if (src_x + copy_w > src_w) copy_w = src_w - src_x;

    uint32_t copy_h = dst_h;
    if (src_y >= src_h) copy_h = 0;
    else if (src_y + copy_h > src_h) copy_h = src_h - src_y;

    for (uint32_t y = 0; y < copy_h; y++) {
        const uint32_t *src_row = pixels + (size_t)(src_y + y) * (size_t)src_w + (size_t)src_x;
        memcpy(dst_base + (size_t)y * (size_t)dst_stride, src_row, (size_t)copy_w * 4u);
    }
    munmap(ptr, (size_t)map_len);
    return 1u;
}

/* Connects a nonblocking AF_UNIX client socket to `path[0..len]` (returns fd >= 0 or -1). */
int32_t osw_sys_connect_unix(const uint8_t *path, size_t len) {
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    if (len == 0 || len >= sizeof(addr.sun_path)) return -1;
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path, path, len);
    addr.sun_path[len] = '\0';

    int32_t fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    return fd;
}

/* Spawns `/bin/sh -c <cmd>` detached with OSmund Wayland session environment. */
int32_t osw_sys_spawn_sh(const uint8_t *cmd, size_t cmd_len,
                         const uint8_t *wl_disp, size_t wl_len,
                         const uint8_t *hypr_sig, size_t sig_len,
                         const uint8_t *env_lines, size_t env_len) {
    if (!cmd || cmd_len == 0 || cmd_len > 4096) return -1;
    char cmd_buf[4097];
    memcpy(cmd_buf, cmd, cmd_len);
    cmd_buf[cmd_len] = '\0';

    char wl_buf[256];
    size_t wcl = wl_len < 255 ? wl_len : 255;
    if (wl_disp && wcl > 0) memcpy(wl_buf, wl_disp, wcl);
    wl_buf[wcl] = '\0';

    char sig_buf[256];
    size_t scl = sig_len < 255 ? sig_len : 255;
    if (hypr_sig && scl > 0) memcpy(sig_buf, hypr_sig, scl);
    sig_buf[scl] = '\0';

    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        setsid();
        signal(SIGPIPE, SIG_DFL);
        signal(SIGINT, SIG_DFL);
        signal(SIGTERM, SIG_DFL);
        if (wcl > 0) setenv("WAYLAND_DISPLAY", wl_buf, 1);
        osw_sys_publish_session_identity((const uint8_t *)sig_buf, scl);
        if (env_lines && env_len > 0) {
            size_t pos = 0;
            while (pos < env_len) {
                size_t nl = pos;
                while (nl < env_len && env_lines[nl] != '\n') nl++;
                size_t eq = pos;
                while (eq < nl && env_lines[eq] != '=') eq++;
                if (eq > pos && eq < nl && (nl - pos) < 512) {
                    char k[256], v[512];
                    size_t kl = eq - pos < 255 ? eq - pos : 255;
                    size_t vl = (nl - eq - 1) < 511 ? (nl - eq - 1) : 511;
                    memcpy(k, env_lines + pos, kl);
                    k[kl] = '\0';
                    memcpy(v, env_lines + eq + 1, vl);
                    v[vl] = '\0';
                    setenv(k, v, 1);
                }
                pos = nl + 1;
            }
        }
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            close(devnull);
        }
        execl("/bin/sh", "sh", "-c", cmd_buf, (char *)NULL);
        _exit(127);
    }
    return (int32_t)pid;
}

/* ============================================================================
 * Direct Linux Kernel DRM/KMS Dumb-Buffer Double-Buffered Scanout (Zero libdrm)
 * ============================================================================ */

typedef struct {
    int in_use;
    int fd;
    uint32_t crtc_id;
    uint32_t conn_id;
    struct drm_mode_modeinfo mode;
    uint32_t fb_id[2];
    uint32_t handle[2];
    uint32_t pitch[2];
    uint64_t size[2];
    uint8_t *map[2];
    int prime_fd[2];
    int front;
    uint32_t scanout_fb_id;
    uint32_t scanout_handle;
    uint32_t saved_fb_id;
    uint32_t saved_x, saved_y;
    struct drm_mode_modeinfo saved_mode;
    int has_saved;
    uint32_t type, type_id;
} DrmOutput;

/* One per screen in use. All of them share the card's descriptor. */
#define DRM_MAX 8
static DrmOutput g_drm[DRM_MAX];

static const char *drm_conn_type_name(uint32_t t) {
    switch (t) {
        case DRM_MODE_CONNECTOR_eDP: return "eDP";
        case DRM_MODE_CONNECTOR_DisplayPort: return "DP";
        case DRM_MODE_CONNECTOR_HDMIA:
        case DRM_MODE_CONNECTOR_HDMIB: return "HDMI-A";
        case DRM_MODE_CONNECTOR_VGA: return "VGA";
        case DRM_MODE_CONNECTOR_DSI: return "DSI";
        case DRM_MODE_CONNECTOR_VIRTUAL: return "Virtual";
        default: return "OUT";
    }
}

static int drm_create_dumb_fb(int fd, uint32_t w, uint32_t h,
                              uint32_t *handle_out, uint32_t *pitch_out,
                              uint64_t *size_out, uint32_t *fb_out, uint8_t **map_out) {
    struct drm_mode_create_dumb creq;
    memset(&creq, 0, sizeof(creq));
    creq.width = w;
    creq.height = h;
    creq.bpp = 32;
    if (ioctl(fd, DRM_IOCTL_MODE_CREATE_DUMB, &creq) < 0) return -1;

    struct drm_mode_fb_cmd fb;
    memset(&fb, 0, sizeof(fb));
    fb.width = w;
    fb.height = h;
    fb.pitch = creq.pitch;
    fb.bpp = 32;
    fb.depth = 24;
    fb.handle = creq.handle;
    if (ioctl(fd, DRM_IOCTL_MODE_ADDFB, &fb) < 0) {
        struct drm_mode_destroy_dumb dreq = { .handle = creq.handle };
        ioctl(fd, DRM_IOCTL_MODE_DESTROY_DUMB, &dreq);
        return -1;
    }

    struct drm_mode_map_dumb mreq;
    memset(&mreq, 0, sizeof(mreq));
    mreq.handle = creq.handle;
    if (ioctl(fd, DRM_IOCTL_MODE_MAP_DUMB, &mreq) < 0) {
        ioctl(fd, DRM_IOCTL_MODE_RMFB, &fb.fb_id);
        struct drm_mode_destroy_dumb dreq = { .handle = creq.handle };
        ioctl(fd, DRM_IOCTL_MODE_DESTROY_DUMB, &dreq);
        return -1;
    }

    void *m = mmap(NULL, (size_t)creq.size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)mreq.offset);
    if (m == MAP_FAILED) {
        ioctl(fd, DRM_IOCTL_MODE_RMFB, &fb.fb_id);
        struct drm_mode_destroy_dumb dreq = { .handle = creq.handle };
        ioctl(fd, DRM_IOCTL_MODE_DESTROY_DUMB, &dreq);
        return -1;
    }

    *handle_out = creq.handle;
    *pitch_out = creq.pitch;
    *size_out = creq.size;
    *fb_out = fb.fb_id;
    *map_out = (uint8_t *)m;
    return 0;
}

/* Explicit sync (wp_linux_drm_syncobj_v1). Timelines are plain DRM syncobjs, so any render node can wait on and
 * signal them, whichever GPU the client uses. -1 = no node supports timelines and SYNCOBJ_EVENTFD. */
static int g_sync_fd = -1;

uint32_t osw_sys_syncobj_init(void) {
    for (int n = 128; n < 144 && g_sync_fd < 0; n++) {
        char path[32];
        snprintf(path, sizeof(path), "/dev/dri/renderD%d", n);
        int fd = open(path, O_RDWR | O_CLOEXEC);
        if (fd < 0) continue;
        struct drm_get_cap cap = { .capability = DRM_CAP_SYNCOBJ_TIMELINE };
        struct drm_syncobj_eventfd probe = { .fd = -1 };
        /* An unknown ioctl fails with ENOTTY/EINVAL; a known one rejects handle 0 with ENOENT */
        if (ioctl(fd, DRM_IOCTL_GET_CAP, &cap) == 0 && cap.value == 1
            && ioctl(fd, DRM_IOCTL_SYNCOBJ_EVENTFD, &probe) < 0 && errno == ENOENT) {
            g_sync_fd = fd;
        } else {
            close(fd);
        }
    }
    return g_sync_fd >= 0 ? 1u : 0u;
}

/* Returns a syncobj handle, or 0. Does not take ownership of `fd`. */
uint32_t osw_sys_syncobj_import(int32_t fd) {
    struct drm_syncobj_handle h = { .fd = fd };
    if (g_sync_fd < 0 || fd < 0 || ioctl(g_sync_fd, DRM_IOCTL_SYNCOBJ_FD_TO_HANDLE, &h) < 0) return 0u;
    return h.handle;
}

/* A second handle to the same timeline, so a pending point outlives the client's timeline object. */
uint32_t osw_sys_syncobj_dup(uint32_t handle) {
    struct drm_syncobj_handle h = { .handle = handle, .fd = -1 };
    if (g_sync_fd < 0 || handle == 0u || ioctl(g_sync_fd, DRM_IOCTL_SYNCOBJ_HANDLE_TO_FD, &h) < 0) return 0u;
    uint32_t out = osw_sys_syncobj_import(h.fd);
    close(h.fd);
    return out;
}

void osw_sys_syncobj_destroy(uint32_t handle) {
    struct drm_syncobj_destroy d = { .handle = handle };
    if (g_sync_fd >= 0 && handle != 0u) (void)ioctl(g_sync_fd, DRM_IOCTL_SYNCOBJ_DESTROY, &d);
}

uint32_t osw_sys_syncobj_signal(uint32_t handle, uint64_t point) {
    struct drm_syncobj_timeline_array a = {
        .handles = (uintptr_t)&handle, .points = (uintptr_t)&point, .count_handles = 1
    };
    if (g_sync_fd < 0 || handle == 0u) return 0u;
    return ioctl(g_sync_fd, DRM_IOCTL_SYNCOBJ_TIMELINE_SIGNAL, &a) == 0 ? 1u : 0u;
}

/* Never blocks: 1 = the point has signalled. */
uint32_t osw_sys_syncobj_ready(uint32_t handle, uint64_t point) {
    struct drm_syncobj_timeline_wait w = {
        .handles = (uintptr_t)&handle, .points = (uintptr_t)&point, .timeout_nsec = 0,
        .count_handles = 1, .flags = DRM_SYNCOBJ_WAIT_FLAGS_WAIT_FOR_SUBMIT
    };
    if (g_sync_fd < 0 || handle == 0u) return 0u;
    return ioctl(g_sync_fd, DRM_IOCTL_SYNCOBJ_TIMELINE_WAIT, &w) == 0 ? 1u : 0u;
}

int32_t osw_sys_eventfd_create(void) {
    return eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK);
}

void osw_sys_eventfd_drain(int32_t fd) {
    uint64_t v;
    if (fd >= 0) { ssize_t n = read(fd, &v, sizeof(v)); (void)n; }
}

/* Makes `efd` readable once the point signals. */
uint32_t osw_sys_syncobj_notify(uint32_t handle, uint64_t point, int32_t efd) {
    struct drm_syncobj_eventfd e = { .handle = handle, .point = point, .fd = efd };
    if (g_sync_fd < 0 || handle == 0u || efd < 0) return 0u;
    return ioctl(g_sync_fd, DRM_IOCTL_SYNCOBJ_EVENTFD, &e) == 0 ? 1u : 0u;
}

uint64_t osw_sys_drm_render_rdev(void) {
    /* Prefer a render node on a KMS card that actually has connectors. */
    for (int card = 0; card < 8; card++) {
        char card_path[32];
        snprintf(card_path, sizeof(card_path), "/dev/dri/card%d", card);
        int fd = open(card_path, O_RDWR | O_CLOEXEC);
        if (fd < 0) continue;
        struct drm_mode_card_res res;
        memset(&res, 0, sizeof(res));
        int ok = ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res) == 0 && res.count_connectors > 0;
        close(fd);
        if (!ok) continue;
        for (int n = 128; n < 144; n++) {
            char render_path[32];
            snprintf(render_path, sizeof(render_path), "/dev/dri/renderD%d", n);
            struct stat st;
            if (stat(render_path, &st) == 0) return (uint64_t)st.st_rdev;
        }
        struct stat cst;
        if (stat(card_path, &cst) == 0) return (uint64_t)cst.st_rdev;
    }
    for (int n = 128; n < 144; n++) {
        char render_path[32];
        snprintf(render_path, sizeof(render_path), "/dev/dri/renderD%d", n);
        struct stat st;
        if (stat(render_path, &st) == 0) return (uint64_t)st.st_rdev;
    }
    return 0;
}

uint32_t osw_sys_drm_off(int32_t handle);

typedef struct {
    uint32_t conn_id, type, type_id;
    uint32_t crtcs[32]; /* those that can drive it, the one that does now first */
    int n_crtcs;
    struct drm_mode_modeinfo mode;
} DrmScreen;

/* The connected screens, and the CRTCs that can drive each. */
static int drm_screens(int fd, DrmScreen *out, int max) {
    uint32_t conns[32], crtcs[32], encs[64];
    struct drm_mode_card_res res;
    memset(&res, 0, sizeof(res));
    res.connector_id_ptr = (uint64_t)(uintptr_t)conns;
    res.crtc_id_ptr = (uint64_t)(uintptr_t)crtcs;
    res.encoder_id_ptr = (uint64_t)(uintptr_t)encs;
    res.count_connectors = 32;
    res.count_crtcs = 32;
    res.count_encoders = 64;
    if (ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res) < 0 || res.count_connectors > 32 || res.count_crtcs > 32) return 0;
    int n = 0;
    for (uint32_t ci = 0; ci < res.count_connectors && n < max; ci++) {
        struct drm_mode_get_connector conn;
        memset(&conn, 0, sizeof(conn));
        conn.connector_id = conns[ci];
        /* Asking for no modes makes the kernel look at the cable again */
        if (ioctl(fd, DRM_IOCTL_MODE_GETCONNECTOR, &conn) < 0) continue;
        if (conn.connection != 1 /* DRM_MODE_CONNECTED */ || conn.count_modes == 0) continue;
        uint32_t want = conn.count_modes, c_encs[16];
        struct drm_mode_modeinfo *modes = calloc(want, sizeof(*modes));
        if (!modes) continue;
        memset(&conn, 0, sizeof(conn));
        conn.connector_id = conns[ci];
        conn.modes_ptr = (uint64_t)(uintptr_t)modes;
        conn.count_modes = want;
        conn.encoders_ptr = (uint64_t)(uintptr_t)c_encs;
        conn.count_encoders = 16;
        int ok = ioctl(fd, DRM_IOCTL_MODE_GETCONNECTOR, &conn) == 0 && conn.count_modes > 0 && conn.count_modes <= want && conn.count_encoders <= 16;
        DrmScreen *o = &out[n];
        memset(o, 0, sizeof(*o));
        if (ok) {
            o->conn_id = conn.connector_id;
            o->type = conn.connector_type;
            o->type_id = conn.connector_type_id;
            o->mode = modes[0];
            for (uint32_t m = 0; m < conn.count_modes; m++) {
                if (modes[m].type & 8u /* DRM_MODE_TYPE_PREFERRED */) { o->mode = modes[m]; break; }
            }
            uint32_t can = 0, now = 0;
            for (uint32_t e = 0; e < conn.count_encoders; e++) {
                struct drm_mode_get_encoder enc;
                memset(&enc, 0, sizeof(enc));
                enc.encoder_id = c_encs[e];
                if (ioctl(fd, DRM_IOCTL_MODE_GETENCODER, &enc) < 0) continue;
                can |= enc.possible_crtcs;
                /* The one already driving it needs no reshuffle */
                if (enc.encoder_id == conn.encoder_id) now = enc.crtc_id;
            }
            for (uint32_t c = 0; c < res.count_crtcs; c++) {
                if ((can & (1u << c)) && crtcs[c] == now) o->crtcs[o->n_crtcs++] = now;
            }
            for (uint32_t c = 0; c < res.count_crtcs; c++) {
                if ((can & (1u << c)) && crtcs[c] != now) o->crtcs[o->n_crtcs++] = crtcs[c];
            }
        }
        free(modes);
        if (ok && o->n_crtcs) n++;
    }
    return n;
}

static void drm_release_scanout(DrmOutput *o) {
    if (o->scanout_fb_id) {
        ioctl(o->fd, DRM_IOCTL_MODE_RMFB, &o->scanout_fb_id);
        o->scanout_fb_id = 0;
    }
    if (o->scanout_handle) {
        struct drm_gem_close gc = { .handle = o->scanout_handle };
        ioctl(o->fd, DRM_IOCTL_GEM_CLOSE, &gc);
        o->scanout_handle = 0;
    }
}

static void drm_free_buffers(DrmOutput *o) {
    drm_release_scanout(o);
    for (int b = 0; b < 2; b++) {
        if (o->prime_fd[b] >= 0) { close(o->prime_fd[b]); o->prime_fd[b] = -1; }
        if (o->map[b]) munmap(o->map[b], (size_t)o->size[b]);
        if (o->fb_id[b]) ioctl(o->fd, DRM_IOCTL_MODE_RMFB, &o->fb_id[b]);
        if (o->handle[b]) {
            struct drm_mode_destroy_dumb dreq = { .handle = o->handle[b] };
            ioctl(o->fd, DRM_IOCTL_MODE_DESTROY_DUMB, &dreq);
        }
        o->map[b] = NULL;
        o->fb_id[b] = 0;
        o->handle[b] = 0;
    }
}

static int drm_light(DrmOutput *o) {
    struct drm_mode_crtc set;
    memset(&set, 0, sizeof(set));
    set.crtc_id = o->crtc_id;
    set.fb_id = o->fb_id[o->front];
    set.set_connectors_ptr = (uint64_t)(uintptr_t)&o->conn_id;
    set.count_connectors = 1;
    set.mode = o->mode;
    set.mode_valid = 1;
    return ioctl(o->fd, DRM_IOCTL_MODE_SETCRTC, &set) == 0;
}

static int drm_crtc_taken(int fd, uint32_t crtc, const DrmOutput *except) {
    for (int i = 0; i < DRM_MAX; i++) {
        if (&g_drm[i] != except && g_drm[i].in_use && g_drm[i].fd == fd && g_drm[i].crtc_id == crtc) return 1;
    }
    return 0;
}

/* Lights screen `s` through output `o`, on a CRTC no other screen uses. */
static int drm_use(DrmOutput *o, int fd, const DrmScreen *s) {
    memset(o, 0, sizeof(*o));
    o->prime_fd[0] = -1;
    o->prime_fd[1] = -1;
    o->fd = fd;
    o->conn_id = s->conn_id;
    o->type = s->type;
    o->type_id = s->type_id;
    o->mode = s->mode;
    for (int b = 0; b < 2; b++) {
        if (drm_create_dumb_fb(fd, o->mode.hdisplay, o->mode.vdisplay, &o->handle[b], &o->pitch[b], &o->size[b], &o->fb_id[b], &o->map[b]) < 0) {
            drm_free_buffers(o);
            return 0;
        }
    }
    for (int c = 0; c < s->n_crtcs; c++) {
        if (drm_crtc_taken(fd, s->crtcs[c], o)) continue;
        o->crtc_id = s->crtcs[c];
        struct drm_mode_crtc cur;
        memset(&cur, 0, sizeof(cur));
        cur.crtc_id = o->crtc_id;
        if (ioctl(fd, DRM_IOCTL_MODE_GETCRTC, &cur) == 0) {
            o->saved_fb_id = cur.fb_id;
            o->saved_x = cur.x;
            o->saved_y = cur.y;
            o->saved_mode = cur.mode;
            o->has_saved = 1;
        }
        if (drm_light(o)) {
            o->in_use = 1;
            return 1;
        }
    }
    drm_free_buffers(o);
    return 0;
}

static void drm_drop(DrmOutput *o) {
    osw_sys_drm_off((int32_t)(o - g_drm));
    drm_free_buffers(o);
    memset(o, 0, sizeof(*o));
}

/* Brings the outputs in line with the screens that are connected: drops those that have gone, lights new ones, and sets up
 * again those whose best mode changed. Outputs keep their number while their screen stays. Returns 1 if anything changed. */
uint32_t osw_sys_drm_sync(int32_t fd) {
    DrmScreen found[DRM_MAX];
    int n = drm_screens(fd, found, DRM_MAX);
    uint32_t changed = 0;
    for (int i = 0; i < DRM_MAX; i++) {
        DrmOutput *o = &g_drm[i];
        if (!o->in_use || o->fd != fd) continue;
        const DrmScreen *s = NULL;
        for (int k = 0; k < n; k++) if (found[k].conn_id == o->conn_id) s = &found[k];
        if (s && s->mode.hdisplay == o->mode.hdisplay && s->mode.vdisplay == o->mode.vdisplay && s->mode.clock == o->mode.clock) continue;
        drm_drop(o);
        changed = 1u;
    }
    for (int k = 0; k < n; k++) {
        DrmOutput *room = NULL;
        int known = 0;
        for (int i = 0; i < DRM_MAX; i++) {
            if (g_drm[i].in_use && g_drm[i].fd == fd && g_drm[i].conn_id == found[k].conn_id) known = 1;
            if (!g_drm[i].in_use && !room) room = &g_drm[i];
        }
        if (!known && room && drm_use(room, fd, &found[k])) changed = 1u;
    }
    return changed;
}

/* Describes output `i`. 0 = not in use. */
uint32_t osw_sys_drm_info(int32_t i, int32_t *w, int32_t *h, int32_t *refresh_mhz, uint8_t *name, size_t cap, uint64_t *len) {
    *len = 0;
    if (i < 0 || i >= DRM_MAX || !g_drm[i].in_use) return 0u;
    DrmOutput *o = &g_drm[i];
    *w = (int32_t)o->mode.hdisplay;
    *h = (int32_t)o->mode.vdisplay;
    *refresh_mhz = (int32_t)(o->mode.vrefresh ? o->mode.vrefresh * 1000u : 60000u);
    int n = snprintf((char *)name, cap, "%s-%u", drm_conn_type_name(o->type), o->type_id);
    *len = (n > 0 && (size_t)n < cap) ? (uint64_t)n : 0;
    return 1u;
}

/* Puts our picture back after another console or suspend: the CRTC may have been reprogrammed or switched off. */
uint32_t osw_sys_drm_restore(int32_t handle) {
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use) return 0u;
    return drm_light(&g_drm[handle]) ? 1u : 0u;
}

/* Switches the screen off: nothing drives it any more, so the panel and its backlight go off. osw_sys_drm_restore
 * switches it back on with the frame it last showed. */
uint32_t osw_sys_drm_off(int32_t handle) {
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use) return 0u;
    struct drm_mode_crtc set;
    memset(&set, 0, sizeof(set));
    set.crtc_id = g_drm[handle].crtc_id;
    return ioctl(g_drm[handle].fd, DRM_IOCTL_MODE_SETCRTC, &set) == 0 ? 1u : 0u;
}

static uint32_t drm_flip_slot(DrmOutput *o, int back) {
    struct drm_mode_crtc_page_flip flip;
    memset(&flip, 0, sizeof(flip));
    flip.crtc_id = o->crtc_id;
    flip.fb_id = o->fb_id[back];
    if (ioctl(o->fd, DRM_IOCTL_MODE_PAGE_FLIP, &flip) < 0) {
        struct drm_mode_crtc set;
        memset(&set, 0, sizeof(set));
        set.crtc_id = o->crtc_id;
        set.fb_id = o->fb_id[back];
        set.set_connectors_ptr = (uint64_t)(uintptr_t)&o->conn_id;
        set.count_connectors = 1;
        set.mode = o->mode;
        set.mode_valid = 1;
        if (ioctl(o->fd, DRM_IOCTL_MODE_SETCRTC, &set) < 0) return 0u;
    }
    o->front = back;
    drm_release_scanout(o);
    return 1u;
}

/* Exports the current DRM back dumb buffer as a PRIME dmabuf fd so the GPU can render straight into it (zero copy). */
int32_t osw_sys_drm_back_dmabuf(int32_t handle, uint32_t *out_pitch, int32_t *out_w, int32_t *out_h) {
    if (out_pitch) *out_pitch = 0u;
    if (out_w) *out_w = 0;
    if (out_h) *out_h = 0;
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use) return -1;
    DrmOutput *o = &g_drm[handle];
    int back = 1 - o->front;
    if (o->prime_fd[back] < 0) {
        struct drm_prime_handle ph;
        memset(&ph, 0, sizeof(ph));
        ph.handle = o->handle[back];
        ph.flags = DRM_CLOEXEC | DRM_RDWR;
        ph.fd = -1;
        if (ioctl(o->fd, DRM_IOCTL_PRIME_HANDLE_TO_FD, &ph) < 0 || ph.fd < 0) return -1;
        o->prime_fd[back] = ph.fd;
    }
    if (out_pitch) *out_pitch = o->pitch[back];
    if (out_w) *out_w = (int32_t)o->mode.hdisplay;
    if (out_h) *out_h = (int32_t)o->mode.vdisplay;
    return o->prime_fd[back];
}

/* Flips the DRM back buffer onto the screen without any CPU pixel copy. */
uint32_t osw_sys_drm_flip_back(int32_t handle) {
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use) return 0u;
    DrmOutput *o = &g_drm[handle];
    return drm_flip_slot(o, 1 - o->front);
}

uint32_t osw_sys_drm_present(int32_t handle, const uint32_t *pixels, size_t pixels_len,
                             uint32_t w, uint32_t h) {
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use || !pixels) return 0u;
    DrmOutput *o = &g_drm[handle];
    if ((uint64_t)w * (uint64_t)h > (uint64_t)pixels_len) return 0u;
    int back = 1 - o->front;
    uint32_t cw = w < o->mode.hdisplay ? w : o->mode.hdisplay;
    uint32_t ch = h < o->mode.vdisplay ? h : o->mode.vdisplay;
    for (uint32_t y = 0; y < ch; y++) {
        memcpy(o->map[back] + (size_t)y * (size_t)o->pitch[back],
               pixels + (size_t)y * (size_t)w,
               (size_t)cw * 4u);
    }
    return drm_flip_slot(o, back);
}

/* Gives every output of the card back as it was found, and closes the card. */
void osw_sys_drm_close(int32_t fd) {
    if (fd < 0) return;
    for (int i = 0; i < DRM_MAX; i++) {
        DrmOutput *o = &g_drm[i];
        if (!o->in_use || o->fd != fd) continue;
        if (o->has_saved && o->saved_fb_id != 0) {
            struct drm_mode_crtc set;
            memset(&set, 0, sizeof(set));
            set.crtc_id = o->crtc_id;
            set.fb_id = o->saved_fb_id;
            set.x = o->saved_x;
            set.y = o->saved_y;
            set.set_connectors_ptr = (uint64_t)(uintptr_t)&o->conn_id;
            set.count_connectors = 1;
            set.mode = o->saved_mode;
            set.mode_valid = 1;
            ioctl(fd, DRM_IOCTL_MODE_SETCRTC, &set);
        }
        drm_free_buffers(o);
        memset(o, 0, sizeof(*o));
    }
    close(fd);
}

/* ============================================================================
 * Direct Linux evdev Input (/dev/input/event*) — Zero libinput!
 * ============================================================================ */

/* Range and resolution (units per millimetre, 0 = unknown) of one axis. */
uint32_t osw_sys_evdev_axis(int32_t fd, uint32_t axis, int32_t *min, int32_t *max, int32_t *per_mm) {
    struct input_absinfo a;
    memset(&a, 0, sizeof(a));
    if (axis > 63u || ioctl(fd, EVIOCGABS(axis), &a) < 0) return 0u;
    *min = a.minimum;
    *max = a.maximum;
    *per_mm = a.resolution;
    return 1u;
}

/* A multitouch value (ABS_MT_*) of one slot, or the slot events currently refer to when code is ABS_MT_SLOT. */
int32_t osw_sys_evdev_slot(int32_t fd, uint32_t code, uint32_t slot) {
    if (code == ABS_MT_SLOT) {
        struct input_absinfo a;
        memset(&a, 0, sizeof(a));
        return ioctl(fd, EVIOCGABS(ABS_MT_SLOT), &a) < 0 ? 0 : a.value;
    }
    int32_t v[17] = {(int32_t)code};
    if (slot > 15u || ioctl(fd, EVIOCGMTSLOTS(sizeof(v)), v) < 0) return 0;
    return v[1 + slot];
}

/* A socket that becomes readable when udev has finished with a device that came or went. */
int32_t osw_sys_udev_monitor(void) {
    struct sockaddr_nl addr;
    memset(&addr, 0, sizeof(addr));
    addr.nl_family = AF_NETLINK;
    addr.nl_groups = 2; /* events as sent on by udev, once permissions and seat are set */
    int fd = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC | SOCK_NONBLOCK, NETLINK_KOBJECT_UEVENT);
    if (fd >= 0 && bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

/* Empties the udev socket. 1 = input devices changed, 2 = displays did, 3 = both. */
uint32_t osw_sys_drain(int32_t fd) {
    char buf[8192];
    uint32_t what = 0;
    ssize_t n;
    while (fd >= 0 && ((n = recv(fd, buf, sizeof(buf) - 1, MSG_DONTWAIT)) > 0 || (n < 0 && errno == ENOBUFS))) {
        if (n < 0) return 3u; /* more came than fits: look at everything */
        buf[n] = 0;
        for (ssize_t i = 0; i < n; i += (ssize_t)strlen(buf + i) + 1) {
            if (strcmp(buf + i, "SUBSYSTEM=input") == 0) what |= 1u;
            if (strcmp(buf + i, "SUBSYSTEM=drm") == 0) what |= 2u;
        }
    }
    return what;
}

/* 1 = `fd` is an input device with keys, motion or switches. */
/* 1 = sends something we handle, 2 = never will, 0 = can't tell (a device taken while another console is shown). */
uint32_t osw_sys_evdev_usable(int32_t fd) {
    unsigned long ev[2] = {0, 0};
    if (fd < 0 || ioctl(fd, EVIOCGBIT(0, sizeof(ev)), ev) < 0) return 0u;
    return (ev[0] & ((1UL << EV_KEY) | (1UL << EV_REL) | (1UL << EV_ABS) | (1UL << EV_SW))) ? 1u : 2u;
}

int32_t osw_sys_evdev_read(int32_t fd, uint16_t *type_out, uint16_t *code_out, int32_t *val_out) {
    struct input_event ev;
    ssize_t n = read(fd, &ev, sizeof(ev));
    if (n < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return 0;
        return -1;
    }
    if ((size_t)n < sizeof(ev)) return 0;
    if (type_out) *type_out = ev.type;
    if (code_out) *code_out = ev.code;
    if (val_out) *val_out = ev.value;
    return 1;
}

/* Zero-bloat handoff for `osmund-wm mcp`: execv sibling `osmund-wm-mcp` without linking MCP into the compositor binary! */
int32_t osw_sys_exec_mcp(void) {
    char exe[4096];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
    if (n > 0) {
        exe[n] = '\0';
        char *slash = strrchr(exe, '/');
        if (slash) {
            size_t dir_len = (size_t)(slash - exe) + 1;
            const char *sib = "osmund-wm-mcp";
            if (dir_len + strlen(sib) < sizeof(exe)) {
                memcpy(exe + dir_len, sib, strlen(sib) + 1);
                char *const argv[] = { exe, NULL };
                execv(exe, argv);
            }
        }
    }
    char *const fallback[] = { "osmund-wm-mcp", NULL };
    execvp("osmund-wm-mcp", fallback);
    return 127;
}

/* ============================================================================
 * Milestone 13/14/16 Kernel UAPI Helpers: Hardware Gamma LUT, Hardware Cursor,
 * Zero-Copy PRIME DMABUF Direct Scanout, Lazy XWayland Socket & VT Switching
 * (Strictly libc.so.6 + Linux UAPI ioctls — ZERO third-party libraries!)
 * ============================================================================ */

uint32_t osw_sys_drm_set_gamma(int32_t handle, const uint16_t *r, size_t r_len,
                               const uint16_t *g, size_t g_len,
                               const uint16_t *b, size_t b_len) {
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use) return 0u;
    if (!r || !g || !b || r_len == 0 || r_len != g_len || r_len != b_len) return 0u;
    struct drm_mode_crtc_lut lut;
    memset(&lut, 0, sizeof(lut));
    lut.crtc_id = g_drm[handle].crtc_id;
    lut.gamma_size = (uint32_t)r_len;
    lut.red = (uint64_t)(uintptr_t)r;
    lut.green = (uint64_t)(uintptr_t)g;
    lut.blue = (uint64_t)(uintptr_t)b;
    return ioctl(g_drm[handle].fd, DRM_IOCTL_MODE_SETGAMMA, &lut) == 0 ? 1u : 0u;
}

uint32_t osw_sys_drm_move_cursor(int32_t handle, int32_t x, int32_t y) {
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use) return 0u;
    struct drm_mode_cursor cur;
    memset(&cur, 0, sizeof(cur));
    cur.flags = DRM_MODE_CURSOR_MOVE;
    cur.crtc_id = g_drm[handle].crtc_id;
    cur.x = x;
    cur.y = y;
    return ioctl(g_drm[handle].fd, DRM_IOCTL_MODE_CURSOR, &cur) == 0 ? 1u : 0u;
}

uint32_t osw_sys_drm_scanout_dmabuf(int32_t handle, int32_t dmabuf_fd,
                                    uint32_t w, uint32_t h, uint32_t stride, uint32_t fourcc) {
    if (handle < 0 || handle >= DRM_MAX || !g_drm[handle].in_use || dmabuf_fd < 0) return 0u;
    DrmOutput *o = &g_drm[handle];
    struct drm_prime_handle prime;
    memset(&prime, 0, sizeof(prime));
    prime.fd = dmabuf_fd;
    if (ioctl(o->fd, DRM_IOCTL_PRIME_FD_TO_HANDLE, &prime) < 0) return 0u;

    struct drm_mode_fb_cmd2 fb2;
    memset(&fb2, 0, sizeof(fb2));
    fb2.width = w;
    fb2.height = h;
    fb2.pixel_format = fourcc;
    fb2.handles[0] = prime.handle;
    fb2.pitches[0] = stride;
    if (ioctl(o->fd, DRM_IOCTL_MODE_ADDFB2, &fb2) < 0) {
        struct drm_gem_close gc = { .handle = prime.handle };
        ioctl(o->fd, DRM_IOCTL_GEM_CLOSE, &gc);
        return 0u;
    }

    struct drm_mode_crtc_page_flip flip;
    memset(&flip, 0, sizeof(flip));
    flip.crtc_id = o->crtc_id;
    flip.fb_id = fb2.fb_id;
    if (ioctl(o->fd, DRM_IOCTL_MODE_PAGE_FLIP, &flip) != 0) {
        ioctl(o->fd, DRM_IOCTL_MODE_RMFB, &fb2.fb_id);
        struct drm_gem_close gc = { .handle = prime.handle };
        ioctl(o->fd, DRM_IOCTL_GEM_CLOSE, &gc);
        return 0u;
    }
    /* Keep the newly flipped fb alive until the next flip replaces it; release the previous one now. */
    drm_release_scanout(o);
    o->scanout_fb_id = fb2.fb_id;
    o->scanout_handle = prime.handle;
    return 1u;
}

/*
 * CPU mmap fallback for linear (DRM_FORMAT_MOD_LINEAR == 0) DMABUF buffers when
 * GPU/DRM direct scanout is unavailable (windowed, nested Wayland, or headless).
 * Uses DMA_BUF_IOCTL_SYNC around mmap read (ignoring ENOTTY for memfd/test fds).
 * Supports XRGB8888, ARGB8888, XBGR8888, ABGR8888. Returns 1 on success, 0 if unsupported.
 */
uint32_t osw_sys_blit_linear_dmabuf(int32_t dmabuf_fd,
                                    uint32_t src_off,
                                    uint32_t src_w, uint32_t src_h,
                                    uint32_t src_stride,
                                    uint32_t fourcc,
                                    uint64_t modifier,
                                    uint32_t *dst_fb, size_t dst_fb_len,
                                    int32_t fb_w, int32_t fb_h,
                                    int32_t dst_x, int32_t dst_y,
                                    int32_t dst_w, int32_t dst_h,
                                    int32_t clip_w, int32_t clip_h,
                                    uint8_t opa) {
    if (modifier != 0ULL || dmabuf_fd < 0 || !dst_fb) return 0u;
    if (src_w == 0u || src_h == 0u || src_stride < src_w * 4u) return 0u;
    if (fb_w <= 0 || fb_h <= 0) return 0u;
    if ((uint64_t)fb_w * (uint64_t)fb_h > (uint64_t)dst_fb_len) return 0u;

    const uint32_t XR24 = 0x34325258u;
    const uint32_t AR24 = 0x34325241u;
    const uint32_t XB24 = 0x34324258u;
    const uint32_t AB24 = 0x34324241u;
    int has_alpha = 0;
    int swap_rb = 0;
    if (fourcc == XR24) { has_alpha = 0; swap_rb = 0; }
    else if (fourcc == AR24) { has_alpha = 1; swap_rb = 0; }
    else if (fourcc == XB24) { has_alpha = 0; swap_rb = 1; }
    else if (fourcc == AB24) { has_alpha = 1; swap_rb = 1; }
    else { return 0u; }

    uint64_t rows_bytes = (uint64_t)src_h * (uint64_t)src_stride;
    if (rows_bytes > (256ULL * 1024ULL * 1024ULL)) return 0u;
    uint64_t map_len = (uint64_t)src_off + rows_bytes;
    if (map_len < rows_bytes) return 0u;

    struct stat st;
    if (fstat(dmabuf_fd, &st) == 0 && st.st_size > 0 && (uint64_t)st.st_size < map_len) {
        return 0u;
    }

    void *ptr = mmap(NULL, (size_t)map_len, PROT_READ, MAP_SHARED, dmabuf_fd, 0);
    if (ptr == MAP_FAILED) return 0u;

    struct dma_buf_sync sync_start = { .flags = DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ };
    (void)ioctl(dmabuf_fd, DMA_BUF_IOCTL_SYNC, &sync_start);

    int32_t out_w = dst_w > 0 ? dst_w : (int32_t)src_w;
    int32_t out_h = dst_h > 0 ? dst_h : (int32_t)src_h;
    int32_t x0 = dst_x < 0 ? 0 : dst_x;
    int32_t y0 = dst_y < 0 ? 0 : dst_y;
    int32_t x1 = dst_x + (clip_w > 0 && clip_w < out_w ? clip_w : out_w);
    int32_t y1 = dst_y + (clip_h > 0 && clip_h < out_h ? clip_h : out_h);
    if (x1 > fb_w) x1 = fb_w;
    if (y1 > fb_h) y1 = fb_h;

    /* Pixel-centre bilinear when scaling, exact texel copy at 1:1. Wayland
     * buffers are premultiplied, so blend as src + dst * (1 - alpha). */
    const uint8_t *src_base = (const uint8_t *)ptr + src_off;
    const int scaled = out_w != (int32_t)src_w || out_h != (int32_t)src_h;
    const int64_t step_x = ((int64_t)src_w << 16) / out_w;
    const int64_t step_y = ((int64_t)src_h << 16) / out_h;
    const int64_t max_u = ((int64_t)src_w - 1) << 16;
    const int64_t max_v = ((int64_t)src_h - 1) << 16;
    for (int32_t dy = y0; dy < y1; dy++) {
        int64_t v = (int64_t)(dy - dst_y) * step_y + (scaled ? step_y / 2 - 32768 : 0);
        v = v < 0 ? 0 : (v > max_v ? max_v : v);
        uint32_t sy = (uint32_t)(v >> 16);
        uint32_t fy = (uint32_t)(v >> 8) & 0xFFu;
        const uint8_t *row0 = src_base + (size_t)sy * src_stride;
        const uint8_t *row1 = sy + 1u < src_h ? row0 + src_stride : row0;
        uint32_t *drow = dst_fb + (size_t)dy * (size_t)fb_w;
        if (!scaled && !has_alpha && !swap_rb && opa == 255u && x1 > x0) {
            const uint8_t *sp = row0 + (size_t)(x0 - dst_x) * 4u;
            for (int32_t i = 0; i < x1 - x0; i++) {
                uint32_t px;
                memcpy(&px, sp + (size_t)i * 4u, 4u);
                drow[x0 + i] = px | 0xFF000000u;
            }
            continue;
        }
        for (int32_t dx = x0; dx < x1; dx++) {
            int64_t u = (int64_t)(dx - dst_x) * step_x + (scaled ? step_x / 2 - 32768 : 0);
            u = u < 0 ? 0 : (u > max_u ? max_u : u);
            uint32_t sx = (uint32_t)(u >> 16);
            uint32_t fx = (uint32_t)(u >> 8) & 0xFFu;
            uint32_t px;
            memcpy(&px, row0 + (size_t)sx * 4u, 4u);
            if (fx | fy) {
                uint32_t sx1 = sx + 1u < src_w ? sx + 1u : sx;
                uint32_t p10, p01, p11, mixed = 0u;
                memcpy(&p10, row0 + (size_t)sx1 * 4u, 4u);
                memcpy(&p01, row1 + (size_t)sx * 4u, 4u);
                memcpy(&p11, row1 + (size_t)sx1 * 4u, 4u);
                for (uint32_t sh = 0u; sh < 32u; sh += 8u) {
                    uint32_t top = ((px >> sh) & 0xFFu) * (256u - fx) + ((p10 >> sh) & 0xFFu) * fx;
                    uint32_t bot = ((p01 >> sh) & 0xFFu) * (256u - fx) + ((p11 >> sh) & 0xFFu) * fx;
                    mixed |= ((top * (256u - fy) + bot * fy + 32768u) >> 16) << sh;
                }
                px = mixed;
            }
            if (swap_rb) {
                px = (px & 0xFF00FF00u) | ((px & 0xFFu) << 16u) | ((px >> 16u) & 0xFFu);
            }
            if (!has_alpha) px |= 0xFF000000u;
            if (opa == 255u && (px >> 24u) == 255u) {
                drow[dx] = px;
                continue;
            }
            uint32_t inv = 255u - ((px >> 24u) * opa + 127u) / 255u;
            uint32_t bg = drow[dx];
            uint32_t out = 0xFF000000u;
            for (uint32_t sh = 0u; sh < 24u; sh += 8u) {
                uint32_t ch = (((px >> sh) & 0xFFu) * opa + ((bg >> sh) & 0xFFu) * inv + 127u) / 255u;
                out |= (ch > 255u ? 255u : ch) << sh;
            }
            drow[dx] = out;
        }
    }

    struct dma_buf_sync sync_end = { .flags = DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ };
    (void)ioctl(dmabuf_fd, DMA_BUF_IOCTL_SYNC, &sync_end);
    munmap(ptr, (size_t)map_len);
    return 1u;
}

int32_t osw_sys_xwayland_listen(int32_t *out_display) {
    if (out_display) *out_display = -1;
    (void)mkdir("/tmp/.X11-unix", 01777);
    for (int d = 1; d < 64; d++) {
        char lock_path[64], sock_path[64];
        snprintf(lock_path, sizeof(lock_path), "/tmp/.X%d-lock", d);
        snprintf(sock_path, sizeof(sock_path), "/tmp/.X11-unix/X%d", d);
        int lfd = open(lock_path, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0444);
        if (lfd < 0) continue;
        char pid_buf[16];
        int plen = snprintf(pid_buf, sizeof(pid_buf), "%10d\n", (int)getpid());
        if (plen > 0) (void)write(lfd, pid_buf, (size_t)plen);
        close(lfd);
        unlink(sock_path);
        int sfd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (sfd < 0) {
            unlink(lock_path);
            continue;
        }
        struct sockaddr_un sa;
        memset(&sa, 0, sizeof(sa));
        sa.sun_family = AF_UNIX;
        snprintf(sa.sun_path, sizeof(sa.sun_path), "%s", sock_path);
        if (bind(sfd, (struct sockaddr *)&sa, sizeof(sa)) < 0 || listen(sfd, 16) < 0) {
            close(sfd);
            unlink(sock_path);
            unlink(lock_path);
            continue;
        }
        chmod(sock_path, 0777);
        char disp_env[16];
        snprintf(disp_env, sizeof(disp_env), ":%d", d);
        setenv("DISPLAY", disp_env, 1);
        if (out_display) *out_display = d;
        return sfd;
    }
    return -1;
}

int32_t osw_sys_xwayland_launch(const uint8_t *wl_disp, size_t wl_len, int32_t display_num, int32_t listen_fd, int32_t *out_wm_fd) {
    if (out_wm_fd) *out_wm_fd = -1;
    if (listen_fd < 0 || display_num < 0) return -1;
    int sv[2] = { -1, -1 };
    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0, sv) < 0) return -1;
    char wl_buf[256];
    size_t wcl = wl_len < 255 ? wl_len : 255;
    if (wl_disp && wcl > 0) memcpy(wl_buf, wl_disp, wcl);
    wl_buf[wcl] = '\0';
    char disp_arg[32], listen_arg[32], wm_arg[32];
    snprintf(disp_arg, sizeof(disp_arg), ":%d", display_num);
    pid_t pid = fork();
    if (pid < 0) {
        close(sv[0]);
        close(sv[1]);
        return -1;
    }
    if (pid == 0) {
        setsid();
        close(sv[0]);
        int lfd = fcntl(listen_fd, F_DUPFD, 3);
        int wfd = fcntl(sv[1], F_DUPFD, 3);
        if (lfd < 0 || wfd < 0) _exit(127);
        int fl = fcntl(wfd, F_GETFL, 0);
        if (fl >= 0) (void)fcntl(wfd, F_SETFL, fl & ~O_NONBLOCK);
        snprintf(listen_arg, sizeof(listen_arg), "%d", lfd);
        snprintf(wm_arg, sizeof(wm_arg), "%d", wfd);
        if (wcl > 0) setenv("WAYLAND_DISPLAY", wl_buf, 1);
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            dup2(devnull, STDOUT_FILENO);
            dup2(devnull, STDERR_FILENO);
            close(devnull);
        }
        char lock_path[64];
        snprintf(lock_path, sizeof(lock_path), "/tmp/.X%d-lock", display_num);
        unlink(lock_path);
        execlp("Xwayland", "Xwayland", disp_arg, "-rootless", "-noreset",
               "-listenfd", listen_arg, "-wm", wm_arg, (char *)NULL);
        _exit(127);
    }
    close(sv[1]);
    if (out_wm_fd) *out_wm_fd = sv[0];
    return (int32_t)pid;
}

void osw_sys_xwayland_cleanup(int32_t display_num) {
    if (display_num < 0) return;
    char path[64];
    snprintf(path, sizeof(path), "/tmp/.X11-unix/X%d", display_num);
    unlink(path);
    snprintf(path, sizeof(path), "/tmp/.X%d-lock", display_num);
    unlink(path);
}

int32_t osw_sys_xwayland_spawn(const uint8_t *wl_disp, size_t wl_len, int32_t display_num) {
    char wl_buf[256];
    size_t wcl = wl_len < 255 ? wl_len : 255;
    if (wl_disp && wcl > 0) memcpy(wl_buf, wl_disp, wcl);
    wl_buf[wcl] = '\0';
    char disp_arg[32];
    snprintf(disp_arg, sizeof(disp_arg), ":%d", display_num);
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        setsid();
        if (wcl > 0) setenv("WAYLAND_DISPLAY", wl_buf, 1);
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            dup2(devnull, STDOUT_FILENO);
            dup2(devnull, STDERR_FILENO);
            close(devnull);
        }
        execlp("Xwayland", "Xwayland", disp_arg, "-rootless", "-noreset", "-terminate", (char *)NULL);
        _exit(127);
    }
    return (int32_t)pid;
}
