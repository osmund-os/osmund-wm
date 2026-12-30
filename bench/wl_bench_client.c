/*
 * Real libwayland-client + xdg_shell + wl_shm Wayland Client
 *
 * Connects to any compliant Wayland compositor via WAYLAND_DISPLAY, completes
 * the full xdg_toplevel configure handshake, allocates a real shared-memory
 * ARGB8888 buffer sized to the compositor's tiled geometry, paints an OSmund
 * surface pattern, handles wl_surface.frame callbacks, and stays mapped until
 * closed via xdg_toplevel.close or SIGTERM (or --frames N).
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <wayland-client.h>
#include "xdg-shell-client-protocol.h"

typedef struct BenchClient {
    struct wl_display *display;
    struct wl_registry *registry;
    struct wl_compositor *compositor;
    struct wl_shm *shm;
    struct xdg_wm_base *wm_base;
    struct wl_seat *seat;
    struct wl_keyboard *keyboard;

    struct wl_surface *surface;
    struct xdg_surface *xdg_surface;
    struct xdg_toplevel *xdg_toplevel;

    struct wl_shm_pool *pool;
    struct wl_buffer *buffer;
    uint32_t *pixels;
    size_t pool_size;
    int32_t buf_w;
    int32_t buf_h;
    int32_t width;
    int32_t height;

    uint32_t fill_color;
    uint32_t accent_color;
    uint32_t frames_done;
    uint32_t target_frames;
    bool configured;
    bool got_keymap;
    bool closed;
    bool wait_forever;
} BenchClient;

static volatile sig_atomic_t g_stop = 0;

static void on_sig(int sig) {
    (void)sig;
    g_stop = 1;
}

static int create_shm_fd(size_t size) {
    int fd = -1;
#ifdef __NR_memfd_create
    fd = (int)syscall(__NR_memfd_create, "osmund-bench-client", 0x0001u);
#endif
    if (fd < 0) {
        char tmpl[] = "/tmp/osmund-wl-client-XXXXXX";
        fd = mkstemp(tmpl);
        if (fd >= 0) unlink(tmpl);
    }
    if (fd < 0) return -1;
    if (ftruncate(fd, (off_t)size) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static void draw_and_commit(BenchClient *c);

static void frame_done(void *data, struct wl_callback *cb, uint32_t time_ms) {
    (void)time_ms;
    BenchClient *c = data;
    wl_callback_destroy(cb);
    c->frames_done++;
    if (c->target_frames > 0 && c->frames_done >= c->target_frames && !c->wait_forever) {
        c->closed = true;
        return;
    }
    if (!c->closed && (c->target_frames == 0 || c->frames_done < c->target_frames)) {
        draw_and_commit(c);
    }
}

static const struct wl_callback_listener g_frame_listener = {
    .done = frame_done,
};

static bool ensure_shm_buffer(BenchClient *c, int32_t w, int32_t h) {
    if (w <= 0) w = 640;
    if (h <= 0) h = 480;
    if (c->buffer && c->buf_w == w && c->buf_h == h) return true;

    if (c->buffer) { wl_buffer_destroy(c->buffer); c->buffer = NULL; }
    if (c->pool) { wl_shm_pool_destroy(c->pool); c->pool = NULL; }
    if (c->pixels && c->pixels != MAP_FAILED) { munmap(c->pixels, c->pool_size); c->pixels = NULL; }

    size_t sz = (size_t)w * (size_t)h * 4u;
    int fd = create_shm_fd(sz);
    if (fd < 0) return false;
    uint32_t *pix = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (pix == MAP_FAILED) { close(fd); return false; }

    c->pool = wl_shm_create_pool(c->shm, fd, (int32_t)sz);
    close(fd);
    c->buffer = wl_shm_pool_create_buffer(c->pool, 0, w, h, w * 4, WL_SHM_FORMAT_XRGB8888);
    c->pixels = pix;
    c->pool_size = sz;
    c->buf_w = w;
    c->buf_h = h;
    c->width = w;
    c->height = h;
    return c->buffer != NULL;
}

static void draw_and_commit(BenchClient *c) {
    if (!ensure_shm_buffer(c, c->width, c->height)) return;
    int32_t bar_h = c->height > 28 ? 28 : c->height / 4;
    for (int32_t y = 0; y < c->height; y++) {
        uint32_t col = (y < bar_h) ? c->accent_color : c->fill_color;
        uint32_t *row = c->pixels + (size_t)y * (size_t)c->width;
        for (int32_t x = 0; x < c->width; x++) {
            row[x] = col;
        }
    }
    struct wl_callback *cb = wl_surface_frame(c->surface);
    wl_callback_add_listener(cb, &g_frame_listener, c);
    wl_surface_attach(c->surface, c->buffer, 0, 0);
    wl_surface_damage_buffer(c->surface, 0, 0, c->width, c->height);
    wl_surface_commit(c->surface);
    wl_display_flush(c->display);
}

static void wm_base_ping(void *data, struct xdg_wm_base *wm, uint32_t serial) {
    (void)data;
    xdg_wm_base_pong(wm, serial);
}
static const struct xdg_wm_base_listener g_wm_base_listener = { .ping = wm_base_ping };

static void xdg_surface_configure(void *data, struct xdg_surface *xs, uint32_t serial) {
    BenchClient *c = data;
    xdg_surface_ack_configure(xs, serial);
    if (c->closed) return;
    bool first = !c->configured;
    c->configured = true;
    draw_and_commit(c);
    if (first) {
        fprintf(stdout, "CLIENT_MAPPED w=%d h=%d keymap=%d\n", c->width, c->height, c->got_keymap ? 1 : 0);
        fflush(stdout);
    }
}
static const struct xdg_surface_listener g_xdg_surface_listener = { .configure = xdg_surface_configure };

static void xdg_toplevel_configure(void *data, struct xdg_toplevel *tl,
                                   int32_t w, int32_t h, struct wl_array *states) {
    (void)tl; (void)states;
    BenchClient *c = data;
    if (w > 0) c->width = w;
    if (h > 0) c->height = h;
}
static void xdg_toplevel_close(void *data, struct xdg_toplevel *tl) {
    (void)tl;
    BenchClient *c = data;
    c->closed = true;
}
static const struct xdg_toplevel_listener g_xdg_toplevel_listener = {
    .configure = xdg_toplevel_configure,
    .close     = xdg_toplevel_close,
};

static void kbd_keymap(void *data, struct wl_keyboard *k, uint32_t fmt, int32_t fd, uint32_t sz) {
    (void)k; (void)fmt; (void)sz;
    BenchClient *c = data;
    c->got_keymap = true;
    close(fd);
}
static void kbd_enter(void *d, struct wl_keyboard *k, uint32_t s, struct wl_surface *sf, struct wl_array *ks) {
    (void)d; (void)k; (void)s; (void)sf; (void)ks;
}
static void kbd_leave(void *d, struct wl_keyboard *k, uint32_t s, struct wl_surface *sf) {
    (void)d; (void)k; (void)s; (void)sf;
}
static void kbd_key(void *d, struct wl_keyboard *k, uint32_t s, uint32_t t, uint32_t key, uint32_t st) {
    (void)d; (void)k; (void)s; (void)t; (void)key; (void)st;
}
static void kbd_mods(void *d, struct wl_keyboard *k, uint32_t s, uint32_t dep, uint32_t lat, uint32_t loc, uint32_t grp) {
    (void)d; (void)k; (void)s; (void)dep; (void)lat; (void)loc; (void)grp;
}
static void kbd_repeat(void *d, struct wl_keyboard *k, int32_t r, int32_t dl) {
    (void)d; (void)k; (void)r; (void)dl;
}
static const struct wl_keyboard_listener g_kbd_listener = {
    .keymap = kbd_keymap, .enter = kbd_enter, .leave = kbd_leave,
    .key = kbd_key, .modifiers = kbd_mods, .repeat_info = kbd_repeat,
};

static void seat_caps(void *data, struct wl_seat *seat, uint32_t caps) {
    BenchClient *c = data;
    if ((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !c->keyboard) {
        c->keyboard = wl_seat_get_keyboard(seat);
        wl_keyboard_add_listener(c->keyboard, &g_kbd_listener, c);
    }
}
static void seat_name(void *d, struct wl_seat *s, const char *n) { (void)d; (void)s; (void)n; }
static const struct wl_seat_listener g_seat_listener = { .capabilities = seat_caps, .name = seat_name };

static void reg_global(void *data, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t ver) {
    BenchClient *c = data;
    if (strcmp(iface, wl_compositor_interface.name) == 0) {
        c->compositor = wl_registry_bind(reg, name, &wl_compositor_interface, ver < 4 ? ver : 4);
    } else if (strcmp(iface, wl_shm_interface.name) == 0) {
        c->shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
    } else if (strcmp(iface, xdg_wm_base_interface.name) == 0) {
        c->wm_base = wl_registry_bind(reg, name, &xdg_wm_base_interface, ver < 2 ? ver : 2);
        xdg_wm_base_add_listener(c->wm_base, &g_wm_base_listener, c);
    } else if (strcmp(iface, wl_seat_interface.name) == 0) {
        c->seat = wl_registry_bind(reg, name, &wl_seat_interface, ver < 5 ? ver : 5);
        wl_seat_add_listener(c->seat, &g_seat_listener, c);
    }
}
static void reg_remove(void *d, struct wl_registry *r, uint32_t n) { (void)d; (void)r; (void)n; }
static const struct wl_registry_listener g_reg_listener = { .global = reg_global, .global_remove = reg_remove };

int main(int argc, char **argv) {
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);

    BenchClient c;
    memset(&c, 0, sizeof(c));
    c.width = 640;
    c.height = 480;
    c.fill_color = 0xFF06132Eu;   /* OSmund Admiralty surface */
    c.accent_color = 0xFF012169u; /* Pantone 280C Royal Navy */
    c.target_frames = 3;
    const char *title = "osmund-bench-client";

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) {
            c.target_frames = (uint32_t)strtoul(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--wait") == 0) {
            c.wait_forever = true;
        } else if (strcmp(argv[i], "--title") == 0 && i + 1 < argc) {
            title = argv[++i];
        } else if (strcmp(argv[i], "--color") == 0 && i + 1 < argc) {
            c.fill_color = (uint32_t)strtoul(argv[++i], NULL, 16);
        }
    }

    c.display = wl_display_connect(NULL);
    if (!c.display) {
        fprintf(stderr, "wl_bench_client: failed to connect to WAYLAND_DISPLAY\n");
        return 1;
    }

    c.registry = wl_display_get_registry(c.display);
    wl_registry_add_listener(c.registry, &g_reg_listener, &c);
    wl_display_roundtrip(c.display);
    wl_display_roundtrip(c.display);

    if (!c.compositor || !c.shm || !c.wm_base) {
        fprintf(stderr, "wl_bench_client: missing compositor/shm/xdg_wm_base\n");
        return 2;
    }

    c.surface = wl_compositor_create_surface(c.compositor);
    c.xdg_surface = xdg_wm_base_get_xdg_surface(c.wm_base, c.surface);
    xdg_surface_add_listener(c.xdg_surface, &g_xdg_surface_listener, &c);
    c.xdg_toplevel = xdg_surface_get_toplevel(c.xdg_surface);
    xdg_toplevel_add_listener(c.xdg_toplevel, &g_xdg_toplevel_listener, &c);
    xdg_toplevel_set_title(c.xdg_toplevel, title);
    xdg_toplevel_set_app_id(c.xdg_toplevel, "osmund.bench.client");
    wl_surface_commit(c.surface);

    while (!c.closed && !g_stop) {
        if (wl_display_dispatch(c.display) < 0) break;
    }

    if (c.buffer) wl_buffer_destroy(c.buffer);
    if (c.pool) wl_shm_pool_destroy(c.pool);
    if (c.pixels && c.pixels != MAP_FAILED) munmap(c.pixels, c.pool_size);
    if (c.xdg_toplevel) xdg_toplevel_destroy(c.xdg_toplevel);
    if (c.xdg_surface) xdg_surface_destroy(c.xdg_surface);
    if (c.surface) wl_surface_destroy(c.surface);
    if (c.keyboard) wl_keyboard_destroy(c.keyboard);
    if (c.seat) wl_seat_destroy(c.seat);
    if (c.wm_base) xdg_wm_base_destroy(c.wm_base);
    if (c.shm) wl_shm_destroy(c.shm);
    if (c.compositor) wl_compositor_destroy(c.compositor);
    if (c.registry) wl_registry_destroy(c.registry);
    wl_display_disconnect(c.display);
    return 0;
}
