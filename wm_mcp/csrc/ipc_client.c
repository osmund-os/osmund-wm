/*
 * Cross-platform IPC client transport for `osmund-wm-mcp` (Linux + Windows).
 * Supports:
 *  - Linux AF_UNIX domain sockets (`/run/user/.../hypr/.../.socket.sock`)
 *  - Cross-platform TCP loopback (`tcp://127.0.0.1:<port>` on BOTH Windows & Linux)
 */

#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
static int g_mcp_wsa = 0;
#else
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#endif

static int parse_tcp_port(const uint8_t *ep, size_t len, uint16_t *port_out) {
    const char *prefix = "tcp://127.0.0.1:";
    size_t plen = strlen(prefix);
    if (len <= plen || memcmp(ep, prefix, plen) != 0) return 0;
    char pbuf[16];
    size_t rem = len - plen;
    if (rem >= sizeof(pbuf)) return 0;
    memcpy(pbuf, ep + plen, rem);
    pbuf[rem] = '\0';
    int p = atoi(pbuf);
    if (p <= 0 || p > 65535) return 0;
    *port_out = (uint16_t)p;
    return 1;
}

/* Returns bytes written to `out_buf` (>=0), or -1 on connection/IO failure. */
int64_t osw_mcp_ipc_query(const uint8_t *endpoint, size_t ep_len,
                          const uint8_t *cmd, size_t cmd_len,
                          uint8_t *out_buf, size_t out_cap) {
    if (!endpoint || ep_len == 0 || !cmd || cmd_len == 0 || !out_buf || out_cap == 0) return -1;

    uint16_t tcp_port = 0;
    int is_tcp = parse_tcp_port(endpoint, ep_len, &tcp_port);

#ifdef _WIN32
    if (!is_tcp) return -1;
    if (!g_mcp_wsa) {
        WSADATA wsa;
        if (WSAStartup(MAKEWORD(2, 2), &wsa) == 0) g_mcp_wsa = 1;
    }
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return -1;
    DWORD tv = 2000;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tv, sizeof(tv));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(tcp_port);
    if (connect(s, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        closesocket(s);
        return -1;
    }
    size_t sent = 0;
    while (sent < cmd_len) {
        int n = send(s, (const char *)(cmd + sent), (int)(cmd_len - sent), 0);
        if (n <= 0) { closesocket(s); return -1; }
        sent += (size_t)n;
    }
    size_t total = 0;
    while (total < out_cap) {
        int n = recv(s, (char *)(out_buf + total), (int)(out_cap - total), 0);
        if (n <= 0) break;
        total += (size_t)n;
    }
    closesocket(s);
    return (int64_t)total;
#else
    int fd = -1;
    if (is_tcp) {
        fd = socket(AF_INET, SOCK_STREAM, 0);
        if (fd < 0) return -1;
        struct sockaddr_in addr;
        memset(&addr, 0, sizeof(addr));
        addr.sin_family = AF_INET;
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        addr.sin_port = htons(tcp_port);
        if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
            close(fd);
            return -1;
        }
    } else {
        struct sockaddr_un addr;
        memset(&addr, 0, sizeof(addr));
        if (ep_len >= sizeof(addr.sun_path)) return -1;
        addr.sun_family = AF_UNIX;
        memcpy(addr.sun_path, endpoint, ep_len);
        addr.sun_path[ep_len] = '\0';
        fd = socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) return -1;
        if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
            close(fd);
            return -1;
        }
    }
    size_t sent = 0;
    while (sent < cmd_len) {
        ssize_t n = write(fd, cmd + sent, cmd_len - sent);
        if (n <= 0) { close(fd); return -1; }
        sent += (size_t)n;
    }
    size_t total = 0;
    while (total < out_cap) {
        ssize_t n = read(fd, out_buf + total, out_cap - total);
        if (n <= 0) break;
        total += (size_t)n;
    }
    close(fd);
    return (int64_t)total;
#endif
}
