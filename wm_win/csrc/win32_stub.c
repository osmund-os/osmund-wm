/*
 * Portable POSIX stub for `osmund_wm_win` so full workspace `blood check` & unit tests
 * pass cleanly on Linux as well as Windows (where `win32_wm.c` is linked instead).
 */

#ifndef _WIN32

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "keys.h"

static volatile sig_atomic_t g_quit = 0;
static void on_sig(int s) { (void)s; g_quit = 1; }

void osw_win_install_ctrl_handler(void) {
    signal(SIGPIPE, SIG_IGN);
    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    g_quit = 0;
}

uint32_t osw_win_quit_requested(void) { return g_quit ? 1u : 0u; }
void osw_win_sleep_ms(uint32_t ms) { usleep(ms * 1000u); }
uint32_t osw_win_install_event_hooks(void) { return 1u; }
void osw_win_uninstall_event_hooks(void) {}
uint32_t osw_win_take_event_dirty(void) { return 0u; }
uint32_t osw_win_poll_drag(uint64_t *hwnd_out, int32_t *out, size_t out_len) {
    (void)out; (void)out_len;
    if (hwnd_out) *hwnd_out = 0u;
    return 0u;
}
uint32_t osw_win_get_visual_rect(uint64_t hwnd_raw, int32_t *out, size_t out_len) {
    (void)hwnd_raw; (void)out; (void)out_len; return 0u;
}
uint32_t osw_win_window_state(uint64_t hwnd_raw) { (void)hwnd_raw; return 2u; }
void osw_win_set_minimized(uint64_t hwnd_raw, uint32_t minimized) { (void)hwnd_raw; (void)minimized; }
void osw_win_unmaximize(uint64_t hwnd_raw) { (void)hwnd_raw; }
void osw_win_set_overlay_pipe(const uint8_t *name, size_t len) { (void)name; (void)len; }
void osw_win_qs_post(uint32_t slot, const uint8_t *data, size_t len) { (void)slot; (void)data; (void)len; }
uint32_t osw_win_get_dpi_for_window(uint64_t hwnd_raw) { (void)hwnd_raw; return 96u; }

uint64_t osw_win_get_monitors(int32_t *out_rects, size_t out_len) {
    if (!out_rects || out_len < 7u) return 0u;
    out_rects[0] = 0; out_rects[1] = 0;
    out_rects[2] = 1920; out_rects[3] = 1040;
    out_rects[4] = 1920; out_rects[5] = 1080;
    out_rects[6] = 1;
    return 1u;
}

uint64_t osw_win_enum_windows(uint64_t *hwnds_out, size_t hwnds_len,
                              uint32_t *pids_out, size_t pids_len,
                              int32_t *rects_out, size_t rects_len) {
    (void)hwnds_out; (void)hwnds_len;
    (void)pids_out; (void)pids_len;
    (void)rects_out; (void)rects_len;
    return 0u;
}

void osw_win_get_window_meta(uint64_t hwnd_raw,
                             uint8_t *title_buf, size_t title_cap, uint64_t *title_len,
                             uint8_t *class_buf, size_t class_cap, uint64_t *class_len) {
    (void)hwnd_raw; (void)title_buf; (void)title_cap; (void)class_buf; (void)class_cap;
    if (title_len) *title_len = 0u;
    if (class_len) *class_len = 0u;
}

uint64_t osw_win_app_windows(uint64_t *out, size_t len) { (void)out; (void)len; return 0u; }
void osw_win_hide_minimized(void) {}
uint32_t osw_win_window_pid(uint64_t hwnd_raw) { (void)hwnd_raw; return 0u; }
uint64_t osw_win_window_program(uint64_t hwnd_raw, uint8_t *buf, size_t cap) { (void)hwnd_raw; (void)buf; (void)cap; return 0u; }
void osw_win_minimize_window(uint64_t hwnd_raw) { (void)hwnd_raw; }
uint32_t osw_win_serve_shell(uint16_t ipc_port, const uint8_t *name, size_t len) { (void)ipc_port; (void)name; (void)len; return 0u; }

uint64_t osw_win_get_foreground(void) { return 0u; }
void osw_win_focus_window(uint64_t hwnd_raw) { (void)hwnd_raw; }
void osw_win_close_window(uint64_t hwnd_raw) { (void)hwnd_raw; }
void osw_win_show_window(uint64_t hwnd_raw, uint32_t visible) { (void)hwnd_raw; (void)visible; }
void osw_win_set_window_rect(uint64_t hwnd_raw, int32_t x, int32_t y, int32_t w, int32_t h) {
    (void)hwnd_raw; (void)x; (void)y; (void)w; (void)h;
}
void osw_win_set_dwm_theme(uint64_t hwnd_raw, uint32_t argb_color, uint32_t corner_pref) {
    (void)hwnd_raw; (void)argb_color; (void)corner_pref;
}
static osw_keys g_keys;
uint32_t osw_win_keys_set(const uint32_t *mods, size_t n_mods, const uint32_t *vks, size_t n_vks,
                          const uint32_t *repeat, size_t n_repeat) {
    (void)n_vks; (void)n_repeat;
    return osw_keys_load(&g_keys, mods, vks, repeat, n_mods);
}
uint32_t osw_win_keys_start(void) { return 1u; }
void osw_win_keys_stop(void) {}
int32_t osw_win_keys_poll(void) { return -1; }
void osw_win_keys_pause(uint32_t ms) { g_keys.paused_from = 0u; g_keys.paused_ms = ms; }
uint32_t osw_win_keys_event(uint32_t vk, uint32_t down, uint32_t held, uint32_t win_down, uint32_t now) {
    return osw_keys_step(&g_keys, vk, down, held, win_down, now);
}
int32_t osw_win_spawn_cmd(const uint8_t *cmd, size_t cmd_len) { (void)cmd; (void)cmd_len; return -1; }

int64_t osw_win_ipc_listen(uint16_t port, uint16_t *bound_port_out) {
    if (bound_port_out) *bound_port_out = 0u;
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    int yes = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(port);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0 || listen(fd, 32) < 0) {
        close(fd);
        return -1;
    }
    socklen_t alen = sizeof(addr);
    if (getsockname(fd, (struct sockaddr *)&addr, &alen) == 0 && bound_port_out) {
        *bound_port_out = ntohs(addr.sin_port);
    }
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl >= 0) fcntl(fd, F_SETFL, fl | O_NONBLOCK);
    return (int64_t)fd;
}

int32_t osw_win_ipc_accept_cmd(int64_t listen_sock, int64_t *client_out,
                               uint8_t *buf, size_t cap, uint64_t *len_out) {
    if (len_out) *len_out = 0u;
    if (client_out) *client_out = -1;
    if (listen_sock < 0) return 0;
    int c = accept((int)listen_sock, NULL, NULL);
    if (c < 0) return 0;
    ssize_t n = read(c, buf, cap);
    if (n <= 0) { close(c); return 0; }
    if (client_out) *client_out = (int64_t)c;
    if (len_out) *len_out = (uint64_t)n;
    return 1;
}

void osw_win_ipc_reply_close(int64_t client_sock, const uint8_t *data, size_t len) {
    if (client_sock < 0) return;
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = write((int)client_sock, data + sent, len - sent);
        if (n <= 0) break;
        sent += (size_t)n;
    }
    close((int)client_sock);
}

void osw_win_ipc_close(int64_t sock) {
    if (sock >= 0) close((int)sock);
}

void osw_win_wait_ipc(int64_t listen_sock, uint32_t timeout_ms) {
    if (listen_sock < 0) { usleep(timeout_ms * 1000u); return; }
    struct pollfd pfd;
    pfd.fd = (int)listen_sock;
    pfd.events = POLLIN;
    pfd.revents = 0;
    poll(&pfd, 1, (int)timeout_ms);
}

int32_t osw_win_exec_mcp(void) {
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

void osw_win_set_topmost(uint64_t hwnd_raw, uint32_t topmost) { (void)hwnd_raw; (void)topmost; }
void osw_win_set_titlebar(uint64_t hwnd_raw, uint32_t show) { (void)hwnd_raw; (void)show; }
void osw_win_notify_state_changed(void) {}

#endif
