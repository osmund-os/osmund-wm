/*
 * Native Win32 + DWM + Winsock2 Platform Shim for `osmund-wm` on Windows 10/11.
 * Links strictly built-in Windows OS libraries (user32, dwmapi, gdi32, shell32, ws2_32).
 * All layout, Hyprland 0.53 config/regex/mods, workspace/group state, and IPC
 * dispatch logic runs in 100% pure zero-unsafe Bloodlang (`osmund_wm_core` + `osmund_wm_win`).
 */

#ifdef _WIN32

#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <dwmapi.h>
#include <sddl.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#include "keys.h"

#ifndef DWMWA_WINDOW_CORNER_PREFERENCE
#define DWMWA_WINDOW_CORNER_PREFERENCE 33
#endif
#ifndef DWMWA_BORDER_COLOR
#define DWMWA_BORDER_COLOR 34
#endif
#ifndef DWMWA_CLOAK
#define DWMWA_CLOAK 13
#endif
#ifndef DWMWA_CLOAKED
#define DWMWA_CLOAKED 14
#endif
#ifndef DWMWA_EXTENDED_FRAME_BOUNDS
#define DWMWA_EXTENDED_FRAME_BOUNDS 9
#endif

static volatile LONG g_win_quit = 0;
static volatile LONG g_win_event_dirty = 0;
static HWINEVENTHOOK g_hook_fg = NULL;
static HWINEVENTHOOK g_hook_obj = NULL;
static HWINEVENTHOOK g_hook_drag = NULL;
static int g_wsa_ready = 0;

/* Track every window cloaked by osmund-wm-win so exit or unhandled crash restores them all. */
#define OSW_CLOAK_MAX 256u
static SRWLOCK g_cloak_lock = SRWLOCK_INIT;
static HWND g_cloaked[OSW_CLOAK_MAX];
static size_t g_cloaked_count = 0u;
static int g_cloak_atexit_ready = 0;

static void cloak_track_add(HWND hwnd) {
    AcquireSRWLockExclusive(&g_cloak_lock);
    for (size_t i = 0; i < g_cloaked_count; i++) {
        if (g_cloaked[i] == hwnd) {
            ReleaseSRWLockExclusive(&g_cloak_lock);
            return;
        }
    }
    if (g_cloaked_count < OSW_CLOAK_MAX) {
        g_cloaked[g_cloaked_count++] = hwnd;
    }
    ReleaseSRWLockExclusive(&g_cloak_lock);
}

static void cloak_track_remove(HWND hwnd) {
    AcquireSRWLockExclusive(&g_cloak_lock);
    for (size_t i = 0; i < g_cloaked_count; i++) {
        if (g_cloaked[i] == hwnd) {
            g_cloaked[i] = g_cloaked[--g_cloaked_count];
            break;
        }
    }
    ReleaseSRWLockExclusive(&g_cloak_lock);
}

static void uncloak_all_windows(void) {
    HWND copy[OSW_CLOAK_MAX];
    size_t n = 0u;
    AcquireSRWLockExclusive(&g_cloak_lock);
    n = g_cloaked_count;
    for (size_t i = 0; i < n; i++) copy[i] = g_cloaked[i];
    g_cloaked_count = 0u;
    ReleaseSRWLockExclusive(&g_cloak_lock);
    BOOL uncloak = FALSE;
    for (size_t i = 0; i < n; i++) {
        if (IsWindow(copy[i])) {
            DwmSetWindowAttribute(copy[i], DWMWA_CLOAK, &uncloak, sizeof(uncloak));
            if (!IsWindowVisible(copy[i])) ShowWindow(copy[i], SW_SHOWNA);
        }
    }
}

static LONG WINAPI on_unhandled_exception(EXCEPTION_POINTERS *info) {
    (void)info;
    uncloak_all_windows();
    return EXCEPTION_CONTINUE_SEARCH;
}

/* ---------------- Real title-bar / border drags (EVENT_SYSTEM_MOVESIZESTART/END) ----------------
 * WINEVENT_OUTOFCONTEXT callbacks run on the WM thread while it pumps messages, so this state is
 * only ever touched by one thread. */
#define OSW_DRAG_STARTED 1u
#define OSW_DRAG_ACTIVE  2u
#define OSW_DRAG_ENDED   4u
#define OSW_DRAG_KIND_UNKNOWN 0
#define OSW_DRAG_KIND_MOVE    1
#define OSW_DRAG_KIND_RESIZE  2

static HWND g_drag_hwnd = NULL;
static uint32_t g_drag_flags = 0u;
static int32_t g_drag_kind = OSW_DRAG_KIND_UNKNOWN;
static RECT g_drag_start = {0, 0, 0, 0};
static RECT g_drag_end = {0, 0, 0, 0};
static POINT g_drag_end_pt = {0, 0};
static uint32_t g_drag_end_mods = 0u;

/* Visible frame, without the invisible DWM resize margins. */
static BOOL visual_rect(HWND hwnd, RECT *out) {
    if (SUCCEEDED(DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, out, sizeof(*out)))) return TRUE;
    return GetWindowRect(hwnd, out);
}

static uint32_t held_mods(void) {
    uint32_t m = 0u;
    if (GetAsyncKeyState(VK_SHIFT) & 0x8000) m |= 1u;
    if (GetAsyncKeyState(VK_CONTROL) & 0x8000) m |= 2u;
    if (GetAsyncKeyState(VK_MENU) & 0x8000) m |= 4u;
    return m;
}

/* Esc ends a drag with the mouse button still down; a drop ends it with the button up. */
static BOOL drag_cancelled(void) {
    int button = GetSystemMetrics(SM_SWAPBUTTON) ? VK_RBUTTON : VK_LBUTTON;
    return ((GetAsyncKeyState(button) | GetAsyncKeyState(VK_ESCAPE)) & 0x8000) != 0;
}

static int32_t hit_kind(HWND hwnd) {
    POINT pt;
    DWORD_PTR hit = 0;
    if (!GetCursorPos(&pt)) return OSW_DRAG_KIND_UNKNOWN;
    if (!SendMessageTimeoutW(hwnd, WM_NCHITTEST, 0, MAKELPARAM(pt.x, pt.y), SMTO_ABORTIFHUNG, 15, &hit)) {
        return OSW_DRAG_KIND_UNKNOWN;
    }
    if (hit >= HTLEFT && hit <= HTBOTTOMRIGHT) return OSW_DRAG_KIND_RESIZE;
    return hit == HTCAPTION ? OSW_DRAG_KIND_MOVE : OSW_DRAG_KIND_UNKNOWN;
}

static void CALLBACK on_drag_event(HWINEVENTHOOK hook, DWORD event, HWND hwnd,
                                   LONG id_obj, LONG id_child, DWORD thread_id, DWORD time_ms) {
    (void)hook; (void)id_child; (void)thread_id; (void)time_ms;
    if (id_obj != OBJID_WINDOW || !hwnd) return;
    if (event == EVENT_SYSTEM_MOVESIZESTART) {
        g_drag_hwnd = hwnd;
        g_drag_flags = OSW_DRAG_STARTED | OSW_DRAG_ACTIVE;
        g_drag_kind = hit_kind(hwnd);
        if (!visual_rect(hwnd, &g_drag_start)) SetRectEmpty(&g_drag_start);
    } else if (event == EVENT_SYSTEM_MOVESIZEEND && hwnd == g_drag_hwnd) {
        g_drag_flags = (g_drag_flags & OSW_DRAG_STARTED) | OSW_DRAG_ENDED;
        /* On a cancel Windows has not put the window back yet, so its current rect is not where it ends up. */
        if (drag_cancelled() || !visual_rect(hwnd, &g_drag_end)) g_drag_end = g_drag_start;
        GetCursorPos(&g_drag_end_pt);
        g_drag_end_mods = held_mods();
    }
}

static void put_rect(int32_t *out, const RECT *r) {
    out[0] = (int32_t)r->left;
    out[1] = (int32_t)r->top;
    out[2] = (int32_t)(r->right - r->left);
    out[3] = (int32_t)(r->bottom - r->top);
}

/* out: start x,y,w,h | current x,y,w,h | cursor x,y | modifiers | kind. Returns OSW_DRAG_* flags. */
uint32_t osw_win_poll_drag(uint64_t *hwnd_out, int32_t *out, size_t out_len) {
    if (hwnd_out) *hwnd_out = 0u;
    if (!out || out_len < 12u || g_drag_flags == 0u) return 0u;
    uint32_t flags = g_drag_flags;
    if (!IsWindow(g_drag_hwnd)) {
        /* Closed mid-drag: report the end so previews are cleared. */
        flags = OSW_DRAG_ENDED;
        g_drag_end = g_drag_start;
    }
    if (hwnd_out) *hwnd_out = (uint64_t)(uintptr_t)g_drag_hwnd;
    put_rect(out, &g_drag_start);
    if (flags & OSW_DRAG_ENDED) {
        put_rect(out + 4, &g_drag_end);
        out[8] = (int32_t)g_drag_end_pt.x;
        out[9] = (int32_t)g_drag_end_pt.y;
        out[10] = (int32_t)g_drag_end_mods;
    } else {
        RECT cur;
        POINT pt = {0, 0};
        if (!visual_rect(g_drag_hwnd, &cur)) cur = g_drag_start;
        GetCursorPos(&pt);
        put_rect(out + 4, &cur);
        out[8] = (int32_t)pt.x;
        out[9] = (int32_t)pt.y;
        out[10] = (int32_t)held_mods();
    }
    out[11] = g_drag_kind;
    if (flags & OSW_DRAG_ENDED) {
        g_drag_flags = 0u;
        g_drag_hwnd = NULL;
    } else {
        g_drag_flags &= ~OSW_DRAG_STARTED;
    }
    return flags;
}

/* Visible frame of a window that is on screen; 0 if it is gone, hidden or minimized. */
uint32_t osw_win_get_visual_rect(uint64_t hwnd_raw, int32_t *out, size_t out_len) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    RECT r;
    if (!out || out_len < 4u || !IsWindow(hwnd) || !IsWindowVisible(hwnd) || IsIconic(hwnd)) return 0u;
    if (!visual_rect(hwnd, &r)) return 0u;
    put_rect(out, &r);
    return 1u;
}

/* 0 = closed, 1 = hidden, 2 = on screen, 3 = minimized. */
uint32_t osw_win_window_state(uint64_t hwnd_raw) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (!IsWindow(hwnd)) return 0u;
    if (!IsWindowVisible(hwnd)) return 1u;
    return IsIconic(hwnd) ? 3u : 2u;
}

void osw_win_set_minimized(uint64_t hwnd_raw, uint32_t minimized) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (IsWindow(hwnd)) ShowWindow(hwnd, minimized ? SW_SHOWMINNOACTIVE : SW_SHOWNOACTIVATE);
}

/* Windows' own Aero Snap may have maximized the window on drop; a sized rect needs it restored. */
void osw_win_unmaximize(uint64_t hwnd_raw) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (IsWindow(hwnd) && IsZoomed(hwnd)) ShowWindow(hwnd, SW_SHOWNOACTIVATE);
}

/* ---------------- Overlay updates to the shell (named pipe, see `--overlay-pipe`) ----------------
 * Sent from a worker so a slow shell can never stall window management. One slot per overlay,
 * latest message wins. */
#define OSW_QS_SLOTS 2u
#define OSW_QS_CAP 8192u
static SRWLOCK g_qs_lock = SRWLOCK_INIT;
static HANDLE g_qs_event = NULL;
static wchar_t g_qs_pipe[96] = L"\\\\.\\pipe\\osmund-qs-ipc";
static char g_qs_msg[OSW_QS_SLOTS][OSW_QS_CAP];
static DWORD g_qs_len[OSW_QS_SLOTS];

static void qs_send(const char *msg, DWORD len) {
    HANDLE h = CreateFileW(g_qs_pipe, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) return;
    DWORD n = 0;
    char reply[512];
    if (WriteFile(h, msg, len, &n, NULL)) ReadFile(h, reply, sizeof(reply), &n, NULL);
    CloseHandle(h);
}

static DWORD WINAPI qs_worker(LPVOID arg) {
    static char local[OSW_QS_CAP];
    (void)arg;
    for (;;) {
        WaitForSingleObject(g_qs_event, INFINITE);
        for (uint32_t i = 0; i < OSW_QS_SLOTS; i++) {
            AcquireSRWLockExclusive(&g_qs_lock);
            DWORD len = g_qs_len[i];
            if (len) memcpy(local, g_qs_msg[i], len);
            g_qs_len[i] = 0;
            ReleaseSRWLockExclusive(&g_qs_lock);
            if (len) qs_send(local, len);
        }
    }
}

/* Call before the first post. Letters, digits, '-', '_' and '.' only, so it can only name a local pipe. */
void osw_win_set_overlay_pipe(const uint8_t *name, size_t len) {
    static const wchar_t prefix[] = L"\\\\.\\pipe\\";
    size_t base = sizeof(prefix) / sizeof(prefix[0]) - 1u;
    if (!name || len == 0u || len > 64u) return;
    for (size_t i = 0; i < len; i++) {
        uint8_t c = name[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
              c == '-' || c == '_' || c == '.')) return;
    }
    memcpy(g_qs_pipe, prefix, base * sizeof(wchar_t));
    for (size_t i = 0; i < len; i++) g_qs_pipe[base + i] = (wchar_t)name[i];
    g_qs_pipe[base + len] = L'\0';
}

void osw_win_qs_post(uint32_t slot, const uint8_t *data, size_t len) {
    if (slot >= OSW_QS_SLOTS || !data || len == 0u || len >= OSW_QS_CAP) return;
    if (!g_qs_event) {
        g_qs_event = CreateEventW(NULL, FALSE, FALSE, NULL);
        if (!g_qs_event) return;
        HANDLE t = CreateThread(NULL, 0, qs_worker, NULL, 0, NULL);
        if (!t) { CloseHandle(g_qs_event); g_qs_event = NULL; return; }
        CloseHandle(t);
    }
    AcquireSRWLockExclusive(&g_qs_lock);
    memcpy(g_qs_msg[slot], data, len);
    g_qs_msg[slot][len] = '\n';
    g_qs_len[slot] = (DWORD)len + 1u;
    ReleaseSRWLockExclusive(&g_qs_lock);
    SetEvent(g_qs_event);
}

static void CALLBACK on_win_event(HWINEVENTHOOK hook, DWORD event, HWND hwnd,
                                  LONG id_obj, LONG id_child, DWORD thread_id, DWORD time_ms) {
    (void)hook; (void)hwnd; (void)id_child; (void)thread_id; (void)time_ms;
    if (id_obj != OBJID_WINDOW) return;
    if (event == EVENT_SYSTEM_FOREGROUND) {
        InterlockedOr(&g_win_event_dirty, 1L);
    } else if (event == EVENT_OBJECT_CREATE || event == EVENT_OBJECT_DESTROY ||
               event == EVENT_OBJECT_SHOW || event == EVENT_OBJECT_HIDE) {
        InterlockedOr(&g_win_event_dirty, 2L);
    } else if (event == EVENT_OBJECT_LOCATIONCHANGE) {
        InterlockedOr(&g_win_event_dirty, 4L);
    } else if (event == EVENT_OBJECT_NAMECHANGE) {
        InterlockedOr(&g_win_event_dirty, 8L);
    }
}

uint32_t osw_win_install_event_hooks(void) {
    if (!g_hook_fg) {
        g_hook_fg = SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND,
                                    NULL, on_win_event, 0, 0,
                                    WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS);
    }
    if (!g_hook_obj) {
        g_hook_obj = SetWinEventHook(EVENT_OBJECT_CREATE, EVENT_OBJECT_NAMECHANGE,
                                     NULL, on_win_event, 0, 0,
                                     WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS);
    }
    if (!g_hook_drag) {
        g_hook_drag = SetWinEventHook(EVENT_SYSTEM_MOVESIZESTART, EVENT_SYSTEM_MOVESIZEEND,
                                      NULL, on_drag_event, 0, 0,
                                      WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS);
    }
    return (g_hook_fg != NULL || g_hook_obj != NULL) ? 1u : 0u;
}

void osw_win_uninstall_event_hooks(void) {
    if (g_hook_fg) { UnhookWinEvent(g_hook_fg); g_hook_fg = NULL; }
    if (g_hook_obj) { UnhookWinEvent(g_hook_obj); g_hook_obj = NULL; }
    if (g_hook_drag) { UnhookWinEvent(g_hook_drag); g_hook_drag = NULL; }
}

uint32_t osw_win_take_event_dirty(void) {
    MSG msg;
    while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    return (uint32_t)InterlockedExchange(&g_win_event_dirty, 0L);
}

uint32_t osw_win_get_dpi_for_window(uint64_t hwnd_raw) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (!hwnd) return 96u;
    UINT dpi = GetDpiForWindow(hwnd);
    return dpi > 0u ? (uint32_t)dpi : 96u;
}

static BOOL WINAPI on_console_ctrl(DWORD ctrl_type) {
    (void)ctrl_type;
    InterlockedExchange(&g_win_quit, 1);
    return TRUE;
}

void osw_win_install_ctrl_handler(void) {
    InterlockedExchange(&g_win_quit, 0);
    SetConsoleCtrlHandler(on_console_ctrl, TRUE);
    if (!g_cloak_atexit_ready) {
        g_cloak_atexit_ready = 1;
        atexit(uncloak_all_windows);
        SetUnhandledExceptionFilter(on_unhandled_exception);
    }
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    if (!g_wsa_ready) {
        WSADATA wsa;
        if (WSAStartup(MAKEWORD(2, 2), &wsa) == 0) g_wsa_ready = 1;
    }
}

uint32_t osw_win_quit_requested(void) {
    return InterlockedCompareExchange(&g_win_quit, 0, 0) ? 1u : 0u;
}

void osw_win_sleep_ms(uint32_t ms) {
    Sleep(ms);
}

/* ---------------- Multi-Monitor Enumeration ---------------- */

typedef struct {
    int32_t *out;
    uint64_t cap;
    uint64_t count;
} MonEnumCtx;

static BOOL CALLBACK enum_mon_cb(HMONITOR hmon, HDC hdc, LPRECT lprc, LPARAM data) {
    (void)hdc;
    (void)lprc;
    MonEnumCtx *ctx = (MonEnumCtx *)data;
    if (ctx->count >= ctx->cap) return FALSE;
    MONITORINFO mi;
    memset(&mi, 0, sizeof(mi));
    mi.cbSize = sizeof(mi);
    if (!GetMonitorInfoW(hmon, &mi)) return TRUE;
    int32_t *dst = ctx->out + ctx->count * 7u;
    dst[0] = (int32_t)mi.rcWork.left;
    dst[1] = (int32_t)mi.rcWork.top;
    dst[2] = (int32_t)(mi.rcWork.right - mi.rcWork.left);
    dst[3] = (int32_t)(mi.rcWork.bottom - mi.rcWork.top);
    dst[4] = (int32_t)(mi.rcMonitor.right - mi.rcMonitor.left);
    dst[5] = (int32_t)(mi.rcMonitor.bottom - mi.rcMonitor.top);
    dst[6] = (mi.dwFlags & MONITORINFOF_PRIMARY) ? 1 : 0;
    ctx->count++;
    return TRUE;
}

/* Writes 7 i32s per monitor: work_x, work_y, work_w, work_h, full_w, full_h, is_primary */
uint64_t osw_win_get_monitors(int32_t *out_rects, size_t out_len) {
    if (!out_rects || out_len < 7u) return 0u;
    MonEnumCtx ctx = { out_rects, (uint64_t)(out_len / 7u), 0u };
    EnumDisplayMonitors(NULL, NULL, enum_mon_cb, (LPARAM)&ctx);
    return ctx.count;
}

/* ---------------- Top-Level Window Enumeration ---------------- */

typedef struct {
    uint64_t *hwnds;
    uint32_t *pids;
    int32_t *rects;
    uint64_t cap;
    uint64_t count;
} WinEnumCtx;

static int is_app_window(HWND hwnd, int minimized_too) {
    if (!IsWindowVisible(hwnd)) return 0;
    if (IsIconic(hwnd) && !minimized_too) return 0;
    HWND owner = GetWindow(hwnd, GW_OWNER);
    if (owner != NULL) return 0;

    LONG_PTR ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
    if (ex & WS_EX_TOOLWINDOW) return 0;
    if (ex & WS_EX_NOACTIVATE) return 0;

    LONG_PTR style = GetWindowLongPtrW(hwnd, GWL_STYLE);
    if (style & WS_CHILD) return 0;

    DWORD cloaked = 0;
    if (SUCCEEDED(DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, &cloaked, sizeof(cloaked))) && cloaked != 0) {
        return 0;
    }

    wchar_t cls[128];
    int clen = GetClassNameW(hwnd, cls, 127);
    if (clen <= 0) return 0;
    cls[clen] = L'\0';
    if (wcscmp(cls, L"Progman") == 0 ||
        wcscmp(cls, L"WorkerW") == 0 ||
        wcscmp(cls, L"Shell_TrayWnd") == 0 ||
        wcscmp(cls, L"Shell_SecondaryTrayWnd") == 0 ||
        wcscmp(cls, L"Windows.UI.Core.CoreWindow") == 0) {
        return 0;
    }

    int tlen = GetWindowTextLengthW(hwnd);
    if (tlen <= 0) return 0;

    if (IsIconic(hwnd)) return 1; /* parked off the screen, with no size of its own */
    RECT rc;
    if (!GetWindowRect(hwnd, &rc)) return 0;
    if ((rc.right - rc.left) < 40 || (rc.bottom - rc.top) < 30) return 0;
    return 1;
}

static int is_manageable_window(HWND hwnd) { return is_app_window(hwnd, 0); }

static BOOL CALLBACK enum_win_cb(HWND hwnd, LPARAM data) {
    WinEnumCtx *ctx = (WinEnumCtx *)data;
    if (ctx->count >= ctx->cap) return FALSE;
    if (!is_manageable_window(hwnd)) return TRUE;

    RECT rc;
    if (!GetWindowRect(hwnd, &rc)) return TRUE;
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);

    uint64_t idx = ctx->count;
    ctx->hwnds[idx] = (uint64_t)(uintptr_t)hwnd;
    ctx->pids[idx] = (uint32_t)pid;
    ctx->rects[idx * 4u + 0u] = (int32_t)rc.left;
    ctx->rects[idx * 4u + 1u] = (int32_t)rc.top;
    ctx->rects[idx * 4u + 2u] = (int32_t)(rc.right - rc.left);
    ctx->rects[idx * 4u + 3u] = (int32_t)(rc.bottom - rc.top);
    ctx->count++;
    return TRUE;
}

uint64_t osw_win_enum_windows(uint64_t *hwnds_out, size_t hwnds_len,
                              uint32_t *pids_out, size_t pids_len,
                              int32_t *rects_out, size_t rects_len) {
    if (!hwnds_out || !pids_out || !rects_out) return 0u;
    size_t cap = hwnds_len;
    if (pids_len < cap) cap = pids_len;
    if (rects_len / 4u < cap) cap = rects_len / 4u;
    if (cap == 0u) return 0u;
    WinEnumCtx ctx = { hwnds_out, pids_out, rects_out, (uint64_t)cap, 0u };
    EnumWindows(enum_win_cb, (LPARAM)&ctx);
    return ctx.count;
}

/* ---------------- What the shell's dock lists ---------------- */

typedef struct { uint64_t *out; uint64_t cap; uint64_t count; } AppEnumCtx;

static BOOL CALLBACK enum_app_cb(HWND hwnd, LPARAM data) {
    AppEnumCtx *ctx = (AppEnumCtx *)data;
    if (ctx->count >= ctx->cap) return FALSE;
    if (is_app_window(hwnd, 1)) ctx->out[ctx->count++] = (uint64_t)(uintptr_t)hwnd;
    return TRUE;
}

/* Every open app window, minimised ones too. */
uint64_t osw_win_app_windows(uint64_t *out, size_t len) {
    if (!out || len == 0u) return 0u;
    AppEnumCtx ctx = { out, (uint64_t)len, 0u };
    EnumWindows(enum_app_cb, (LPARAM)&ctx);
    return ctx.count;
}

static BOOL CALLBACK put_away_cb(HWND hwnd, LPARAM data) {
    (void)data;
    RECT rc;
    if (is_app_window(hwnd, 1) && IsIconic(hwnd) && GetWindowRect(hwnd, &rc) && rc.left > -30000) {
        SetWindowPos(hwnd, NULL, -32000, -32000, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS);
    }
    return TRUE;
}

/* Explorer tells Windows to keep minimised windows out of sight. Without it each becomes a small title bar in a corner
 * of the desktop. Their icons in the dock bring them back. Windows only listens (ARW_HIDE) when some program has said
 * that it lists the windows, which is the "task window": a window of ours that is never seen and lives as long as we do.
 * With Explorer running there is one already, and nothing is changed. Nothing is written to the user's settings. */
void osw_win_hide_minimized(void) {
    typedef HWND (WINAPI *GetTaskman)(void);
    typedef BOOL (WINAPI *SetTaskman)(HWND);
    HMODULE user = GetModuleHandleW(L"user32.dll");
    GetTaskman get = user ? (GetTaskman)(void *)GetProcAddress(user, "GetTaskmanWindow") : NULL;
    SetTaskman set = user ? (SetTaskman)(void *)GetProcAddress(user, "SetTaskmanWindow") : NULL;
    if (!get || !set || get()) return;
    HWND ours = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, L"STATIC", L"", WS_POPUP, 0, 0, 0, 0, NULL, NULL,
                                GetModuleHandleW(NULL), NULL);
    if (!ours) return;
    MINIMIZEDMETRICS mm;
    memset(&mm, 0, sizeof(mm));
    mm.cbSize = sizeof(mm);
    if (SystemParametersInfoW(SPI_GETMINIMIZEDMETRICS, sizeof(mm), &mm, 0)) {
        mm.iArrange |= ARW_HIDE;
        SystemParametersInfoW(SPI_SETMINIMIZEDMETRICS, sizeof(mm), &mm, 0);
    }
    if (!set(ours)) {
        DestroyWindow(ours);
        return;
    }
    EnumWindows(put_away_cb, 0); /* those that lie about already */
}

uint32_t osw_win_window_pid(uint64_t hwnd_raw) {
    DWORD pid = 0;
    GetWindowThreadProcessId((HWND)(uintptr_t)hwnd_raw, &pid);
    return (uint32_t)pid;
}

static BOOL CALLBACK other_process_cb(HWND child, LPARAM data) {
    DWORD *pid = (DWORD *)data, its = 0;
    GetWindowThreadProcessId(child, &its);
    if (its == 0 || its == *pid) return TRUE;
    *pid = its;
    return FALSE;
}

static uint64_t wide_to_utf8(const wchar_t *src, uint8_t *dst, size_t cap);

/* "zen.exe". A Store app's frame belongs to ApplicationFrameHost; the app itself is the window inside it. */
uint64_t osw_win_window_program(uint64_t hwnd_raw, uint8_t *buf, size_t cap) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    wchar_t cls[64];
    if (GetClassNameW(hwnd, cls, 64) > 0 && wcscmp(cls, L"ApplicationFrameWindow") == 0) {
        EnumChildWindows(hwnd, other_process_cb, (LPARAM)&pid);
    }
    if (pid == 0) return 0u;
    HANDLE p = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!p) return 0u;
    wchar_t path[1024];
    DWORD n = 1024;
    BOOL ok = QueryFullProcessImageNameW(p, 0, path, &n);
    CloseHandle(p);
    if (!ok) return 0u;
    wchar_t *slash = wcsrchr(path, L'\\');
    return wide_to_utf8(slash ? slash + 1 : path, buf, cap);
}

void osw_win_minimize_window(uint64_t hwnd_raw) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (IsWindow(hwnd)) ShowWindowAsync(hwnd, SW_MINIMIZE);
}

static uint64_t wide_to_utf8(const wchar_t *src, uint8_t *dst, size_t cap) {
    if (!src || !dst || cap == 0u) return 0u;
    int n = WideCharToMultiByte(CP_UTF8, 0, src, -1, (char *)dst, (int)cap, NULL, NULL);
    if (n <= 1) return 0u;
    return (uint64_t)(n - 1);
}

void osw_win_get_window_meta(uint64_t hwnd_raw,
                             uint8_t *title_buf, size_t title_cap, uint64_t *title_len,
                             uint8_t *class_buf, size_t class_cap, uint64_t *class_len) {
    if (title_len) *title_len = 0u;
    if (class_len) *class_len = 0u;
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (!IsWindow(hwnd)) return;

    wchar_t tbuf[256];
    tbuf[0] = L'\0';
    GetWindowTextW(hwnd, tbuf, 255);
    if (title_len) *title_len = wide_to_utf8(tbuf, title_buf, title_cap);

    wchar_t cbuf[128];
    cbuf[0] = L'\0';
    GetClassNameW(hwnd, cbuf, 127);
    if (class_len) *class_len = wide_to_utf8(cbuf, class_buf, class_cap);
}

uint64_t osw_win_get_foreground(void) {
    return (uint64_t)(uintptr_t)GetForegroundWindow();
}

void osw_win_focus_window(uint64_t hwnd_raw) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (!IsWindow(hwnd)) return;
    ShowWindow(hwnd, IsIconic(hwnd) ? SW_RESTORE : SW_SHOWNA);
    SetForegroundWindow(hwnd);
    BringWindowToTop(hwnd);
}

void osw_win_close_window(uint64_t hwnd_raw) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (IsWindow(hwnd)) PostMessageW(hwnd, WM_CLOSE, 0, 0);
}

void osw_win_show_window(uint64_t hwnd_raw, uint32_t visible) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (!IsWindow(hwnd)) {
        cloak_track_remove(hwnd);
        return;
    }
    BOOL cloak = visible ? FALSE : TRUE;
    if (SUCCEEDED(DwmSetWindowAttribute(hwnd, DWMWA_CLOAK, &cloak, sizeof(cloak)))) {
        if (visible) {
            cloak_track_remove(hwnd);
            if (!IsWindowVisible(hwnd)) ShowWindow(hwnd, SW_SHOWNA);
        } else {
            cloak_track_add(hwnd);
        }
        return;
    }
    ShowWindow(hwnd, visible ? SW_SHOWNA : SW_HIDE);
}

/* Sets exact visual tiled rect compensating for Windows 10/11 DWM invisible frame margins. */
void osw_win_set_window_rect(uint64_t hwnd_raw, int32_t x, int32_t y, int32_t w, int32_t h) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (!IsWindow(hwnd) || w < 40 || h < 30) return;

    RECT wr, fr;
    int32_t pad_l = 0, pad_t = 0, pad_r = 0, pad_b = 0;
    if (GetWindowRect(hwnd, &wr) &&
        SUCCEEDED(DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, &fr, sizeof(fr)))) {
        pad_l = (int32_t)(fr.left - wr.left);
        pad_t = (int32_t)(fr.top - wr.top);
        pad_r = (int32_t)(wr.right - fr.right);
        pad_b = (int32_t)(wr.bottom - fr.bottom);
    }

    SetWindowPos(
        hwnd,
        NULL,
        x - pad_l,
        y - pad_t,
        w + pad_l + pad_r,
        h + pad_t + pad_b,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS
    );
}

/* Native Windows 11 DWM border color (`0xAARRGGBB` -> `COLORREF 0x00BBGGRR`) & corner preference. */
void osw_win_set_dwm_theme(uint64_t hwnd_raw, uint32_t argb_color, uint32_t corner_pref) {
    HWND hwnd = (HWND)(uintptr_t)hwnd_raw;
    if (!IsWindow(hwnd)) return;
    uint32_t r = (argb_color >> 16) & 0xFFu;
    uint32_t g = (argb_color >> 8) & 0xFFu;
    uint32_t b = argb_color & 0xFFu;
    COLORREF cref = (COLORREF)((b << 16) | (g << 8) | r);
    DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, &cref, sizeof(cref));
    DWORD pref = (DWORD)corner_pref;
    DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, &pref, sizeof(pref));
}

/* ---------------- Keyboard shortcuts ----------------
 * A hook, because Windows keeps many Win+key combinations from RegisterHotKey. It has its own thread:
 * Windows waits for the hook on every key press, so it must never wait for window management. */
static SRWLOCK g_keys_lock = SRWLOCK_INIT;
static osw_keys g_keys;
static HHOOK g_key_hook = NULL;
static DWORD g_key_thread = 0;
static volatile LONG g_fired[32];
static volatile LONG g_fired_head = 0, g_fired_tail = 0;
#define OSW_INJECTED 0x4F534D44u /* marks our own key press */
#define OSW_WM_MASK_WIN (WM_APP + 1)

static LRESULT CALLBACK on_key(int code, WPARAM wp, LPARAM lp) {
    const KBDLLHOOKSTRUCT *e = (const KBDLLHOOKSTRUCT *)lp;
    if (code != HC_ACTION || e->dwExtraInfo == OSW_INJECTED) return CallNextHookEx(NULL, code, wp, lp);
    uint32_t down = (wp == WM_KEYDOWN || wp == WM_SYSKEYDOWN) ? 1u : 0u;
    uint32_t win = ((GetAsyncKeyState(VK_LWIN) | GetAsyncKeyState(VK_RWIN)) & 0x8000) ? 1u : 0u;
    AcquireSRWLockExclusive(&g_keys_lock);
    uint32_t r = osw_keys_step(&g_keys, e->vkCode, down, held_mods(), win, e->time);
    uint32_t win_held = g_keys.win_keys;
    ReleaseSRWLockExclusive(&g_keys_lock);
    if (r & OSW_KEY_FIRE) {
        LONG head = g_fired_head;
        if (head - g_fired_tail < 32) {
            g_fired[head & 31] = (LONG)(r >> 16);
            InterlockedIncrement(&g_fired_head);
        }
        if (win_held) PostThreadMessageW(GetCurrentThreadId(), OSW_WM_MASK_WIN, 0, 0);
    }
    return (r & OSW_KEY_SWALLOW) ? 1 : CallNextHookEx(NULL, code, wp, lp);
}

static DWORD WINAPI key_thread(LPVOID ready) {
    MSG msg;
    PeekMessageW(&msg, NULL, WM_USER, WM_USER, PM_NOREMOVE); /* creates the message queue */
    g_key_hook = SetWindowsHookExW(WH_KEYBOARD_LL, on_key, GetModuleHandleW(NULL), 0);
    SetEvent((HANDLE)ready);
    if (!g_key_hook) return 1;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        if (msg.message == OSW_WM_MASK_WIN) {
            /* A key Windows knows nothing about, so releasing Win does not open the Start menu. */
            INPUT in[2];
            memset(in, 0, sizeof(in));
            in[0].type = in[1].type = INPUT_KEYBOARD;
            in[0].ki.wVk = in[1].ki.wVk = 0xE8;
            in[1].ki.dwFlags = KEYEVENTF_KEYUP;
            in[0].ki.dwExtraInfo = in[1].ki.dwExtraInfo = OSW_INJECTED;
            SendInput(2, in, sizeof(INPUT));
        }
    }
    UnhookWindowsHookEx(g_key_hook);
    g_key_hook = NULL;
    return 0;
}

/* Replaces the shortcuts; returns how many are active. */
uint32_t osw_win_keys_set(const uint32_t *mods, size_t n_mods, const uint32_t *vks, size_t n_vks,
                          const uint32_t *repeat, size_t n_repeat) {
    size_t n = n_mods < n_vks ? n_mods : n_vks;
    if (n_repeat < n) n = n_repeat;
    AcquireSRWLockExclusive(&g_keys_lock);
    uint32_t active = osw_keys_load(&g_keys, mods, vks, repeat, n);
    ReleaseSRWLockExclusive(&g_keys_lock);
    InterlockedExchange(&g_fired_tail, g_fired_head); /* their numbers belonged to the old list */
    return active;
}

uint32_t osw_win_keys_start(void) {
    if (g_key_thread) return 1u;
    HANDLE ready = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!ready) return 0u;
    HANDLE t = CreateThread(NULL, 0, key_thread, ready, 0, &g_key_thread);
    if (t) {
        SetThreadPriority(t, THREAD_PRIORITY_HIGHEST);
        WaitForSingleObject(ready, 3000);
        CloseHandle(t);
    }
    CloseHandle(ready);
    if (!g_key_hook) g_key_thread = 0;
    return g_key_hook ? 1u : 0u;
}

void osw_win_keys_stop(void) {
    if (g_key_thread) PostThreadMessageW(g_key_thread, WM_QUIT, 0, 0);
    g_key_thread = 0;
}

/* Index of the next shortcut that was pressed, or -1. */
int32_t osw_win_keys_poll(void) {
    LONG tail = g_fired_tail;
    if (tail == g_fired_head) return -1;
    int32_t i = (int32_t)g_fired[tail & 31];
    InterlockedIncrement(&g_fired_tail);
    return i;
}

/* While the user records a new shortcut in Settings, every key goes to Settings. */
void osw_win_keys_pause(uint32_t ms) {
    AcquireSRWLockExclusive(&g_keys_lock);
    g_keys.paused_from = GetTickCount();
    g_keys.paused_ms = ms;
    ReleaseSRWLockExclusive(&g_keys_lock);
}

/* For tests: one key event, without a keyboard. Pass now == 0 to use GetTickCount(). */
uint32_t osw_win_keys_event(uint32_t vk, uint32_t down, uint32_t held, uint32_t win_down, uint32_t now) {
    uint32_t t = now ? now : GetTickCount();
    AcquireSRWLockExclusive(&g_keys_lock);
    uint32_t r = osw_keys_step(&g_keys, vk, down, held, win_down, t);
    ReleaseSRWLockExclusive(&g_keys_lock);
    return r;
}

/* ---------------- Process Spawn ---------------- */

int32_t osw_win_spawn_cmd(const uint8_t *cmd, size_t cmd_len) {
    if (!cmd || cmd_len == 0u || cmd_len > 2048u) return -1;
    char full_u8[2100];
    /* /S and the outer quotes keep the quotes inside the command, as in "C:\\Program Files\\x.exe" "a b". */
    snprintf(full_u8, sizeof(full_u8), "cmd.exe /S /C \"%.*s\"", (int)cmd_len, (const char *)cmd);
    wchar_t full_w[2100];
    int wn = MultiByteToWideChar(CP_UTF8, 0, full_u8, -1, full_w, 2099);
    if (wn <= 0) return -1;

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    memset(&pi, 0, sizeof(pi));
    si.cb = sizeof(si);
    if (!CreateProcessW(NULL, full_w, NULL, NULL, FALSE, CREATE_NO_WINDOW | DETACHED_PROCESS, NULL, NULL, &si, &pi)) {
        return -1;
    }
    DWORD pid = pi.dwProcessId;
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int32_t)pid;
}

/* ---------------- Winsock2 Nonblocking TCP Loopback Hyprland IPC ---------------- */

int64_t osw_win_ipc_listen(uint16_t port, uint16_t *bound_port_out) {
    if (bound_port_out) *bound_port_out = 0u;
    if (!g_wsa_ready) {
        WSADATA wsa;
        if (WSAStartup(MAKEWORD(2, 2), &wsa) == 0) g_wsa_ready = 1;
    }
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return -1;
    int yes = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, (const char *)&yes, sizeof(yes));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(port);
    if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(s, 32) != 0) {
        closesocket(s);
        return -1;
    }
    int alen = sizeof(addr);
    if (getsockname(s, (struct sockaddr *)&addr, &alen) == 0 && bound_port_out) {
        *bound_port_out = ntohs(addr.sin_port);
    }
    u_long nb = 1;
    ioctlsocket(s, FIONBIO, &nb);
    return (int64_t)s;
}

int32_t osw_win_ipc_accept_cmd(int64_t listen_sock, int64_t *client_out,
                               uint8_t *buf, size_t cap, uint64_t *len_out) {
    if (len_out) *len_out = 0u;
    if (client_out) *client_out = -1;
    if (listen_sock < 0) return 0;

    SOCKET c = accept((SOCKET)listen_sock, NULL, NULL);
    if (c == INVALID_SOCKET) return 0;

    /* Set brief receive timeout so client commands finish cleanly */
    DWORD tv = 500;
    setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tv, sizeof(tv));
    u_long blocking = 0;
    ioctlsocket(c, FIONBIO, &blocking);

    int n = recv(c, (char *)buf, (int)cap, 0);
    if (n <= 0) {
        closesocket(c);
        return 0;
    }
    if (client_out) *client_out = (int64_t)c;
    if (len_out) *len_out = (uint64_t)n;
    return 1;
}

void osw_win_ipc_reply_close(int64_t client_sock, const uint8_t *data, size_t len) {
    if (client_sock < 0) return;
    SOCKET c = (SOCKET)client_sock;
    size_t sent = 0;
    while (sent < len) {
        int n = send(c, (const char *)(data + sent), (int)(len - sent), 0);
        if (n <= 0) break;
        sent += (size_t)n;
    }
    closesocket(c);
}

void osw_win_ipc_close(int64_t sock) {
    if (sock >= 0) closesocket((SOCKET)sock);
}

/* ---------------- The shell's pipe ----------------
 * The shell asks for open windows and workspaces on this pipe, one JSON line each way. Two threads pass each line to
 * the loopback IPC above, so only the main loop touches the window manager's state. Lines that are no JSON object are
 * dropped: the pipe is not a way to the other commands. Only the signed-in user and the system can open it, and no
 * other computer. */

static wchar_t g_shell_pipe[96] = L"\\\\.\\pipe\\";
static uint16_t g_ipc_port = 0;

static void pass_on(HANDLE pipe) {
    char line[4096];
    DWORD got = 0, n = 0;
    while (got < sizeof(line)) {
        if (!ReadFile(pipe, line + got, (DWORD)sizeof(line) - got, &n, NULL) || n == 0) return;
        got += n;
        if (line[got - 1] == '\n') break;
    }
    if (line[0] != '{' || line[got - 1] != '\n') return;
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return;
    DWORD patience = 2000;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&patience, sizeof(patience));
    struct sockaddr_in a;
    memset(&a, 0, sizeof(a));
    a.sin_family = AF_INET;
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a.sin_port = htons(g_ipc_port);
    if (connect(s, (struct sockaddr *)&a, sizeof(a)) == 0 && send(s, line, (int)got, 0) == (int)got) {
        char buf[16384];
        int r;
        while ((r = recv(s, buf, sizeof(buf), 0)) > 0) {
            if (!WriteFile(pipe, buf, (DWORD)r, &n, NULL)) break;
        }
        WriteFile(pipe, "\n", 1, &n, NULL);
        FlushFileBuffers(pipe);
    }
    closesocket(s);
}

static DWORD WINAPI shell_pipe_thread(LPVOID pipe_raw) {
    HANDLE pipe = (HANDLE)pipe_raw;
    for (;;) {
        if (ConnectNamedPipe(pipe, NULL) || GetLastError() == ERROR_PIPE_CONNECTED) pass_on(pipe);
        else Sleep(50);
        DisconnectNamedPipe(pipe);
    }
}

/* The signed-in user and the system, nobody else. NULL when Windows doesn't say who that is: then there is no pipe. */
static PSECURITY_DESCRIPTOR only_this_user(void) {
    PSECURITY_DESCRIPTOR sd = NULL;
    HANDLE token = NULL;
    union { TOKEN_USER user; BYTE room[256]; } who;
    DWORD n = 0;
    LPWSTR sid = NULL;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return NULL;
    if (GetTokenInformation(token, TokenUser, &who, sizeof(who), &n) && ConvertSidToStringSidW(who.user.User.Sid, &sid)) {
        wchar_t rule[256];
        if (swprintf(rule, 256, L"D:P(A;;GA;;;SY)(A;;GA;;;%ls)", sid) > 0) {
            if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(rule, SDDL_REVISION_1, &sd, NULL)) sd = NULL;
        }
        LocalFree(sid);
    }
    CloseHandle(token);
    return sd;
}

/* 1 when it listens. 0 when another window manager already has the pipe, or the name is no plain one: letters, digits,
 * '-', '_' and '.' only, so it can't be a pipe of another computer. */
uint32_t osw_win_serve_shell(uint16_t ipc_port, const uint8_t *name, size_t len) {
    const size_t at = wcslen(g_shell_pipe);
    if (!name || len == 0u || at + len >= sizeof(g_shell_pipe) / sizeof(g_shell_pipe[0])) return 0u;
    for (size_t i = 0; i < len; i++) {
        uint8_t ch = name[i];
        if (!((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '-' || ch == '_' || ch == '.')) return 0u;
    }
    for (size_t i = 0; i < len; i++) g_shell_pipe[at + i] = (wchar_t)name[i];
    g_shell_pipe[at + len] = L'\0';
    g_ipc_port = ipc_port;
    SECURITY_ATTRIBUTES who = { sizeof(who), only_this_user(), FALSE };
    if (!who.lpSecurityDescriptor) return 0u;
    uint32_t listening = 0u;
    for (int i = 0; i < 2; i++) {
        HANDLE pipe = CreateNamedPipeW(g_shell_pipe, PIPE_ACCESS_DUPLEX | (i == 0 ? FILE_FLAG_FIRST_PIPE_INSTANCE : 0),
                                       PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
                                       2, 16384, 8192, 0, &who);
        if (pipe == INVALID_HANDLE_VALUE) break;
        HANDLE t = CreateThread(NULL, 0, shell_pipe_thread, (LPVOID)pipe, 0, NULL);
        if (!t) { CloseHandle(pipe); break; }
        CloseHandle(t);
        listening = 1u;
    }
    LocalFree(who.lpSecurityDescriptor);
    return listening;
}

/* Blocks cleanly up to `timeout_ms` waiting for IPC readability (near-0.0% idle CPU, instant IPC wake!). */
void osw_win_wait_ipc(int64_t listen_sock, uint32_t timeout_ms) {
    if (listen_sock < 0) {
        Sleep(timeout_ms);
        return;
    }
    fd_set rfds;
    FD_ZERO(&rfds);
    FD_SET((SOCKET)listen_sock, &rfds);
    struct timeval tv;
    tv.tv_sec = (long)(timeout_ms / 1000u);
    tv.tv_usec = (long)((timeout_ms % 1000u) * 1000u);
    select(0, &rfds, NULL, NULL, &tv);
}

/* Zero-bloat handoff for `osmund-wm-win.exe mcp`: launches sibling `osmund-wm-mcp.exe` inheriting stdio! */
int32_t osw_win_exec_mcp(void) {
    wchar_t path[MAX_PATH];
    DWORD n = GetModuleFileNameW(NULL, path, MAX_PATH);
    wchar_t cmd[MAX_PATH + 32];
    const wchar_t *exe = L"osmund-wm-mcp.exe";
    size_t exe_len = wcslen(exe);
    if (n > 0 && n < MAX_PATH) {
        wchar_t *slash = wcsrchr(path, L'\\');
        if (slash) {
            size_t dir_len = (size_t)(slash - path) + 1;
            cmd[0] = L'"';
            memcpy(cmd + 1, path, dir_len * sizeof(wchar_t));
            memcpy(cmd + 1 + dir_len, exe, exe_len * sizeof(wchar_t));
            cmd[1 + dir_len + exe_len] = L'"';
            cmd[2 + dir_len + exe_len] = L'\0';
        } else {
            memcpy(cmd, exe, (exe_len + 1) * sizeof(wchar_t));
        }
    } else {
        memcpy(cmd, exe, (exe_len + 1) * sizeof(wchar_t));
    }
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    memset(&si, 0, sizeof(si));
    memset(&pi, 0, sizeof(pi));
    si.cb = sizeof(si);
    if (!CreateProcessW(NULL, cmd, NULL, NULL, TRUE, 0, NULL, NULL, &si, &pi)) {
        return 127;
    }
    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exit_code = 0;
    GetExitCodeProcess(pi.hProcess, &exit_code);
    CloseHandle(pi.hProcess);
    CloseHandle(pi.hThread);
    return (int32_t)exit_code;
}

void osw_win_set_topmost(uint64_t hwnd_raw, uint32_t topmost) {
    HWND h = (HWND)(uintptr_t)hwnd_raw;
    if (!h || !IsWindow(h)) return;
    SetWindowPos(h, topmost ? HWND_TOPMOST : HWND_NOTOPMOST, 0, 0, 0, 0,
                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
}

void osw_win_set_titlebar(uint64_t hwnd_raw, uint32_t show) {
    HWND h = (HWND)(uintptr_t)hwnd_raw;
    if (!h || !IsWindow(h)) return;
    LONG_PTR style = GetWindowLongPtrW(h, GWL_STYLE);
    LONG_PTR next = show ? (style | (LONG_PTR)WS_CAPTION) : (style & ~(LONG_PTR)WS_CAPTION);
    if (next != style) {
        SetWindowLongPtrW(h, GWL_STYLE, next);
        SetWindowPos(h, NULL, 0, 0, 0, 0,
                     SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
    }
}

static HANDLE g_state_changed_ev = NULL;

void osw_win_notify_state_changed(void) {
    if (!g_state_changed_ev) {
        g_state_changed_ev = CreateEventW(NULL, FALSE, FALSE, L"Local\\OSmundWmStateChanged");
    }
    if (g_state_changed_ev) {
        SetEvent(g_state_changed_ev);
    }
}

#endif /* _WIN32 */
