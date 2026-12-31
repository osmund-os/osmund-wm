/*
 * EGL / OpenGL ES 3 trampolines for osmund_wm.gpu.
 *
 * Nothing here decides how anything is drawn: shaders and rendering live in wm/src/gpu.blood. Bloodlang can only call
 * a runtime-loaded function through `@indirect`, which needs std.Unsafe, so these forwards stand in for it.
 * The libraries are opened with dlopen and only when the GPU renderer is used: osmund-wm still links libc alone.
 */
#include <dlfcn.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

typedef void *Ptr;

/* X(return, name, arguments) */
#define EGL_FUNCS(X)                                                                 \
    X(Ptr, eglGetPlatformDisplay, (uint32_t, Ptr, const intptr_t *))                 \
    X(uint32_t, eglInitialize, (Ptr, int32_t *, int32_t *))                          \
    X(uint32_t, eglTerminate, (Ptr))                                                 \
    X(const char *, eglQueryString, (Ptr, int32_t))                                  \
    X(uint32_t, eglBindAPI, (uint32_t))                                              \
    X(uint32_t, eglChooseConfig, (Ptr, const int32_t *, Ptr *, int32_t, int32_t *))  \
    X(Ptr, eglCreateContext, (Ptr, Ptr, Ptr, const int32_t *))                       \
    X(uint32_t, eglMakeCurrent, (Ptr, Ptr, Ptr, Ptr))
#define EGL_EXTS(X)                                                                  \
    X(uint32_t, eglQueryDevicesEXT, (int32_t, Ptr *, int32_t *))                     \
    X(const char *, eglQueryDeviceStringEXT, (Ptr, int32_t))                         \
    X(Ptr, eglCreateImageKHR, (Ptr, Ptr, uint32_t, Ptr, const int32_t *))            \
    X(uint32_t, eglDestroyImageKHR, (Ptr, Ptr))                                      \
    X(uint32_t, eglQueryDmaBufModifiersEXT, (Ptr, int32_t, int32_t, uint64_t *, uint32_t *, int32_t *)) \
    X(void, glEGLImageTargetTexture2DOES, (uint32_t, Ptr))
#define GL_FUNCS(X)                                                                  \
    X(const uint8_t *, glGetString, (uint32_t))                                      \
    X(void, glFinish, (void))                                                        \
    X(uint32_t, glGetError, (void))                                                  \
    X(void, glGenTextures, (int32_t, uint32_t *))                                    \
    X(void, glDeleteTextures, (int32_t, const uint32_t *))                           \
    X(void, glBindTexture, (uint32_t, uint32_t))                                     \
    X(void, glTexParameteri, (uint32_t, uint32_t, int32_t))                          \
    X(void, glTexStorage2D, (uint32_t, int32_t, uint32_t, int32_t, int32_t))         \
    X(void, glTexSubImage2D, (uint32_t, int32_t, int32_t, int32_t, int32_t, int32_t, uint32_t, uint32_t, const void *)) \
    X(void, glPixelStorei, (uint32_t, int32_t))                                      \
    X(void, glGenFramebuffers, (int32_t, uint32_t *))                                \
    X(void, glDeleteFramebuffers, (int32_t, const uint32_t *))                       \
    X(void, glBindFramebuffer, (uint32_t, uint32_t))                                 \
    X(void, glFramebufferTexture2D, (uint32_t, uint32_t, uint32_t, uint32_t, int32_t)) \
    X(uint32_t, glCheckFramebufferStatus, (uint32_t))                                \
    X(void, glViewport, (int32_t, int32_t, int32_t, int32_t))                        \
    X(void, glScissor, (int32_t, int32_t, int32_t, int32_t))                         \
    X(void, glEnable, (uint32_t))                                                    \
    X(void, glDisable, (uint32_t))                                                   \
    X(void, glBlendFunc, (uint32_t, uint32_t))                                       \
    X(void, glReadPixels, (int32_t, int32_t, int32_t, int32_t, uint32_t, uint32_t, void *)) \
    X(uint32_t, glCreateShader, (uint32_t))                                          \
    X(void, glShaderSource, (uint32_t, int32_t, const char *const *, const int32_t *)) \
    X(void, glCompileShader, (uint32_t))                                             \
    X(void, glGetShaderiv, (uint32_t, uint32_t, int32_t *))                          \
    X(void, glGetShaderInfoLog, (uint32_t, int32_t, int32_t *, char *))              \
    X(void, glDeleteShader, (uint32_t))                                              \
    X(uint32_t, glCreateProgram, (void))                                             \
    X(void, glAttachShader, (uint32_t, uint32_t))                                    \
    X(void, glLinkProgram, (uint32_t))                                               \
    X(void, glGetProgramiv, (uint32_t, uint32_t, int32_t *))                         \
    X(void, glUseProgram, (uint32_t))                                                \
    X(int32_t, glGetUniformLocation, (uint32_t, const char *))                       \
    X(void, glUniform4fv, (int32_t, int32_t, const float *))                         \
    X(void, glUniform4iv, (int32_t, int32_t, const int32_t *))                       \
    X(void, glDrawArrays, (uint32_t, int32_t, int32_t))

#define DECL(r, n, a) static r (*p_##n) a;
EGL_FUNCS(DECL) EGL_EXTS(DECL) GL_FUNCS(DECL)

static Ptr g_dpy;
static char g_renderer[128];

static int load_libs(void) {
    static int state; /* 0 = untried, 1 = loaded, -1 = missing */
    if (state) return state > 0;
    state = -1;
    Ptr egl = dlopen("libEGL.so.1", RTLD_NOW | RTLD_LOCAL);
    Ptr gl = dlopen("libGLESv2.so.2", RTLD_NOW | RTLD_LOCAL);
    if (!egl || !gl) return 0;
    Ptr (*get)(const char *);
    *(Ptr *)&get = dlsym(egl, "eglGetProcAddress");
    if (!get) return 0;
#define LOAD_EGL(r, n, a) if (!(*(Ptr *)&p_##n = dlsym(egl, #n))) return 0;
#define LOAD_EXT(r, n, a) if (!(*(Ptr *)&p_##n = get(#n))) return 0;
#define LOAD_GL(r, n, a) if (!(*(Ptr *)&p_##n = dlsym(gl, #n))) return 0;
    EGL_FUNCS(LOAD_EGL) EGL_EXTS(LOAD_EXT) GL_FUNCS(LOAD_GL)
    state = 1;
    return 1;
}

/* Opens a GLES 3 context with no window. `want_rdev` picks the GPU by render node (0 = any); `software` picks Mesa's
 * CPU rasteriser, for tests. Returns 1 on success. */
uint32_t osw_sys_gl_open(uint64_t want_rdev, uint32_t software) {
    if (!load_libs()) return 0u;
    Ptr dev[16];
    int32_t n = 0;
    if (!p_eglQueryDevicesEXT(16, dev, &n)) return 0u;
    for (int32_t i = 0; i < n; i++) {
        const char *node = p_eglQueryDeviceStringEXT(dev[i], 0x3377); /* EGL_DRM_RENDER_NODE_FILE_EXT */
        struct stat st;
        if (software ? node != NULL : (!node || stat(node, &st) < 0 || (want_rdev && (uint64_t)st.st_rdev != want_rdev))) continue;
        Ptr dpy = p_eglGetPlatformDisplay(0x313F, dev[i], NULL); /* EGL_PLATFORM_DEVICE_EXT */
        if (!dpy || !p_eglInitialize(dpy, NULL, NULL)) continue;
        const char *ext = p_eglQueryString(dpy, 0x3055);
        const int32_t ctx_attr[] = { 0x3098, 3, 0x3038 };
        const int32_t cfg_attr[] = { 0x3033, 0, 0x3040, 0x40, 0x3038 };
        Ptr cfg = NULL, ctx = NULL;
        int32_t nc = 0;
        if (ext && strstr(ext, "EGL_EXT_image_dma_buf_import_modifiers") && strstr(ext, "EGL_KHR_surfaceless_context")
            && p_eglBindAPI(0x30A0) && p_eglChooseConfig(dpy, cfg_attr, &cfg, 1, &nc) && nc == 1)
            ctx = p_eglCreateContext(dpy, cfg, NULL, ctx_attr);
        if (ctx && p_eglMakeCurrent(dpy, NULL, NULL, ctx)) {
            const char *name = (const char *)p_glGetString(0x1F01);
            snprintf(g_renderer, sizeof(g_renderer), "%s", name ? name : "unknown");
            g_dpy = dpy;
            return 1u;
        }
        p_eglTerminate(dpy);
    }
    return 0u;
}

void osw_sys_gl_close(void) {
    if (!g_dpy) return;
    p_eglMakeCurrent(g_dpy, NULL, NULL, NULL);
    p_eglTerminate(g_dpy);
    g_dpy = NULL;
}

uint64_t osw_sys_gl_renderer(uint8_t *out, size_t cap) {
    size_t n = strlen(g_renderer);
    if (n > cap) n = cap;
    memcpy(out, g_renderer, n);
    return n;
}

/* Modifiers the GPU can sample for `fourcc`; `external[i]` marks ones that need samplerExternalOES. */
uint64_t osw_sys_gl_modifiers(uint32_t fourcc, uint64_t *mods, size_t cap, uint32_t *external, size_t ext_cap) {
    int32_t n = 0;
    if (!g_dpy || cap == 0 || ext_cap < cap) return 0u;
    if (!p_eglQueryDmaBufModifiersEXT(g_dpy, (int32_t)fourcc, (int32_t)cap, mods, external, &n) || n < 0) return 0u;
    return (uint64_t)n;
}

/* Imports a client buffer as a texture; 0 = the GPU refused it. The caller keeps its fds. */
uint32_t osw_sys_gl_import(const int32_t *fds, size_t nf, const uint32_t *offsets, size_t no, const uint32_t *strides, size_t ns,
                           uint64_t modifier, int32_t w, int32_t h, uint32_t fourcc, uint32_t target) {
    static const int32_t FD[4] = { 0x3272, 0x3275, 0x3278, 0x3440 };
    static const int32_t MOD[4] = { 0x3443, 0x3445, 0x3447, 0x3449 };
    if (!g_dpy || nf == 0 || nf > 4 || no < nf || ns < nf) return 0u;
    int32_t a[64];
    size_t k = 0;
    a[k++] = 0x3057; a[k++] = w;
    a[k++] = 0x3056; a[k++] = h;
    a[k++] = 0x3271; a[k++] = (int32_t)fourcc;
    for (size_t i = 0; i < nf; i++) {
        a[k++] = FD[i]; a[k++] = fds[i];
        a[k++] = FD[i] + 1; a[k++] = (int32_t)offsets[i];
        a[k++] = FD[i] + 2; a[k++] = (int32_t)strides[i];
        if (modifier != 0x00FFFFFFFFFFFFFFULL) {
            a[k++] = MOD[i]; a[k++] = (int32_t)(modifier & 0xFFFFFFFFu);
            a[k++] = MOD[i] + 1; a[k++] = (int32_t)(modifier >> 32);
        }
    }
    a[k] = 0x3038;
    Ptr img = p_eglCreateImageKHR(g_dpy, NULL, 0x3270, NULL, a); /* EGL_LINUX_DMA_BUF_EXT */
    if (!img) return 0u;
    uint32_t tex = 0;
    while (p_glGetError()) {}
    p_glGenTextures(1, &tex);
    p_glBindTexture(target, tex);
    p_glEGLImageTargetTexture2DOES(target, img);
    p_eglDestroyImageKHR(g_dpy, img); /* the texture keeps the storage alive */
    if (p_glGetError()) { p_glDeleteTextures(1, &tex); return 0u; }
    p_glTexParameteri(target, 0x2801, 0x2601);
    p_glTexParameteri(target, 0x2800, 0x2601);
    p_glTexParameteri(target, 0x2802, 0x812F);
    p_glTexParameteri(target, 0x2803, 0x812F);
    return tex;
}

/* An RGBA8 texture with linear filtering, clamped at the edges. */
uint32_t osw_sys_gl_texture(int32_t w, int32_t h) {
    uint32_t tex = 0;
    p_glGenTextures(1, &tex);
    p_glBindTexture(0x0DE1, tex);
    p_glTexStorage2D(0x0DE1, 1, 0x8058, w, h);
    p_glTexParameteri(0x0DE1, 0x2801, 0x2601);
    p_glTexParameteri(0x0DE1, 0x2800, 0x2601);
    p_glTexParameteri(0x0DE1, 0x2802, 0x812F);
    p_glTexParameteri(0x0DE1, 0x2803, 0x812F);
    return tex;
}

void osw_sys_gl_delete_texture(uint32_t tex) { p_glDeleteTextures(1, &tex); }

/* Uploads rows [y, y + h) of a `w`-pixel-wide image. `data` starts at row y. */
uint32_t osw_sys_gl_upload(uint32_t tex, int32_t y, int32_t w, int32_t h, uint32_t stride, const uint8_t *data, size_t len) {
    if (w <= 0 || h <= 0 || stride < (uint32_t)w * 4u || stride % 4u) return 0u;
    if ((uint64_t)stride * (uint64_t)(h - 1) + (uint64_t)w * 4u > len) return 0u;
    p_glBindTexture(0x0DE1, tex);
    p_glPixelStorei(0x0CF2, (int32_t)(stride / 4u));
    p_glTexSubImage2D(0x0DE1, 0, 0, y, w, h, 0x1908, 0x1401, data);
    p_glPixelStorei(0x0CF2, 0);
    return 1u;
}

/* A framebuffer that draws into `tex`; 0 = incomplete. */
uint32_t osw_sys_gl_framebuffer(uint32_t tex) {
    uint32_t fbo = 0;
    p_glGenFramebuffers(1, &fbo);
    p_glBindFramebuffer(0x8D40, fbo);
    p_glFramebufferTexture2D(0x8D40, 0x8CE0, 0x0DE1, tex, 0);
    if (p_glCheckFramebufferStatus(0x8D40) == 0x8CD5) return fbo;
    p_glDeleteFramebuffers(1, &fbo);
    return 0u;
}

void osw_sys_gl_delete_framebuffer(uint32_t fbo) { p_glDeleteFramebuffers(1, &fbo); }

void osw_sys_gl_target(uint32_t fbo, int32_t w, int32_t h) {
    p_glBindFramebuffer(0x8D40, fbo);
    p_glViewport(0, 0, w, h);
    p_glEnable(0x0C11); /* scissor */
    p_glScissor(0, 0, w, h);
}

void osw_sys_gl_scissor(int32_t x, int32_t y, int32_t w, int32_t h) { p_glScissor(x, y, w > 0 ? w : 0, h > 0 ? h : 0); }

/* Premultiplied source-over, or plain copy. */
void osw_sys_gl_blend(uint32_t on) {
    if (on) { p_glEnable(0x0BE2); p_glBlendFunc(1, 0x0303); } else { p_glDisable(0x0BE2); }
}

static uint32_t compile(uint32_t kind, const uint8_t *src, size_t len) {
    uint32_t s = p_glCreateShader(kind);
    const char *text = (const char *)src;
    int32_t n = (int32_t)len, ok = 0;
    p_glShaderSource(s, 1, &text, &n);
    p_glCompileShader(s);
    p_glGetShaderiv(s, 0x8B81, &ok);
    if (!ok) {
        char log[512] = "";
        p_glGetShaderInfoLog(s, sizeof(log), NULL, log);
        fprintf(stderr, "osmund-wm: shader: %s\n", log);
        p_glDeleteShader(s);
        return 0u;
    }
    return s;
}

uint32_t osw_sys_gl_program(const uint8_t *vs, size_t vn, const uint8_t *fs, size_t fn) {
    uint32_t v = compile(0x8B31, vs, vn), f = v ? compile(0x8B30, fs, fn) : 0u, p = 0;
    int32_t ok = 0;
    if (v && f) {
        p = p_glCreateProgram();
        p_glAttachShader(p, v);
        p_glAttachShader(p, f);
        p_glLinkProgram(p);
        p_glGetProgramiv(p, 0x8B82, &ok);
    }
    if (v) p_glDeleteShader(v);
    if (f) p_glDeleteShader(f);
    return ok ? p : 0u;
}

int32_t osw_sys_gl_uniform(uint32_t program, const uint8_t *name, size_t len) {
    char buf[32];
    if (len >= sizeof(buf)) return -1;
    memcpy(buf, name, len);
    buf[len] = '\0';
    return p_glGetUniformLocation(program, buf);
}

/* Draws one quad: `f` holds vec4 uniforms, `i` ivec4 uniforms, uploaded as arrays. */
void osw_sys_gl_quad(uint32_t program, int32_t floc, const float *f, size_t fn, int32_t iloc, const int32_t *i, size_t in,
                     uint32_t target, uint32_t tex) {
    p_glUseProgram(program);
    p_glUniform4fv(floc, (int32_t)(fn / 4), f);
    p_glUniform4iv(iloc, (int32_t)(in / 4), i);
    if (tex) p_glBindTexture(target, tex);
    p_glDrawArrays(5, 0, 4);
}

/* Waits until the GPU has finished with every client buffer it was told to read. */
void osw_sys_gl_finish(void) { p_glFinish(); }

/* Reads the current target back. Waits for the GPU, so client buffers used by the frame are free afterwards. */
uint32_t osw_sys_gl_read(int32_t w, int32_t h, uint32_t *out, size_t len) {
    if (w <= 0 || h <= 0 || (uint64_t)w * (uint64_t)h > len) return 0u;
    p_glReadPixels(0, 0, w, h, 0x1908, 0x1401, out);
    return p_glGetError() ? 0u : 1u;
}
