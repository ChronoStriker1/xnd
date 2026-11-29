#include <hal/debug.h>
#include <hal/video.h>
#include <lwip/netifapi.h>
#include <lwip/sockets.h>
#include <nvnetdrv.h>
#include <nxdk/net.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <xboxkrnl/xboxkrnl.h>

#include "nlr1.h"

#ifndef NLR1_SERVER_IP
#error "Build with NLR1_SERVER_IP set, for example make NLR1_SERVER=192.0.2.10"
#endif
#ifndef NLR1_SERVER_PORT
#define NLR1_SERVER_PORT 37100
#endif

#define IO_TIMEOUT_MS 5000
#define RANDOM_READS 256
#define SEQUENTIAL_LIMIT (64u * 1024u * 1024u)

extern struct netif *g_pnetif;

static uint8_t g_buffer[NLR1_MAX_READ];
static char g_log[NLR1_MAX_LOG];
static size_t g_log_used;
static uint32_t g_next_id = 1;

static void note(const char *format, ...)
{
    char line[256];
    va_list args;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n < 0) {
        return;
    }
    debugPrint("%s", line);
    size_t len = strlen(line);
    if (g_log_used + len < sizeof g_log) {
        memcpy(g_log + g_log_used, line, len);
        g_log_used += len;
    }
}

static uint64_t now_us(void)
{
    static ULONGLONG frequency;
    if (!frequency) {
        frequency = KeQueryPerformanceFrequency();
    }
    ULONGLONG ticks = KeQueryPerformanceCounter();
    return (ticks / frequency) * 1000000u + (ticks % frequency) * 1000000u / frequency;
}

static bool send_all(int sock, const void *data, size_t length)
{
    const uint8_t *p = data;
    while (length) {
        int n = lwip_send(sock, p, length, 0);
        if (n <= 0) {
            return false;
        }
        p += n;
        length -= (size_t)n;
    }
    return true;
}

static bool recv_all(int sock, void *data, size_t length)
{
    uint8_t *p = data;
    while (length) {
        fd_set readable;
        FD_ZERO(&readable);
        FD_SET(sock, &readable);
        struct timeval timeout = {IO_TIMEOUT_MS / 1000, (IO_TIMEOUT_MS % 1000) * 1000};
        if (lwip_select(sock + 1, &readable, NULL, NULL, &timeout) <= 0) {
            return false;
        }
        int n = lwip_recv(sock, p, length, 0);
        if (n <= 0) {
            return false;
        }
        p += n;
        length -= (size_t)n;
    }
    return true;
}

typedef struct {
    bool transport_ok;
    int32_t status;
    uint32_t length;
} reply_t;

static reply_t call(int sock, uint32_t op, uint32_t length, uint64_t offset, const void *payload)
{
    reply_t reply = {false, -1, 0};
    uint8_t header[24];
    uint32_t id = g_next_id++;
    nlr1_request(header, op, id, length, offset);
    if (!send_all(sock, header, sizeof header) || (payload && !send_all(sock, payload, length))) {
        return reply;
    }
    uint8_t response[16];
    if (!recv_all(sock, response, sizeof response)) {
        return reply;
    }
    uint32_t size = nlr1_get32(response + 12);
    if (nlr1_get32(response) != NLR1_MAGIC || nlr1_get32(response + 4) != id || size > sizeof g_buffer) {
        return reply;
    }
    if (size && !recv_all(sock, g_buffer, size)) {
        return reply;
    }
    reply.transport_ok = true;
    reply.status = (int32_t)nlr1_get32(response + 8);
    reply.length = size;
    return reply;
}

static bool read_range(int sock, uint64_t offset, uint32_t length)
{
    reply_t r = call(sock, NLR1_OP_READ, length, offset, NULL);
    if (!r.transport_ok || r.status != NLR1_OK || r.length != length) {
        note("READ %llu+%u failed: transport=%d status=%d length=%u\n",
             (unsigned long long)offset, length, r.transport_ok, (int)r.status, r.length);
        return false;
    }
    return true;
}

static uint32_t xorshift(uint32_t *state)
{
    uint32_t x = *state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return *state = x;
}

static void report_baseline(void)
{
    MM_STATISTICS mm = {.Length = sizeof mm};
    MmQueryStatistics(&mm);
    note("netprobe NLR1\n");
    note("kernel %u.%u.%u.%u gpu %02x mcp %02x flags %08lx\n",
         XboxKrnlVersion.Major, XboxKrnlVersion.Minor, XboxKrnlVersion.Build, XboxKrnlVersion.Qfe,
         XboxHardwareInfo.GpuRevision, XboxHardwareInfo.McpRevision, XboxHardwareInfo.Flags);
    note("ram %lu KiB total, %lu KiB free\n", mm.TotalPhysicalPages * 4, mm.AvailablePages * 4);
    note("image %.*s\n", XeImageFileName->Length, XeImageFileName->Buffer);
}

static bool run_tests(int sock)
{
    reply_t info = call(sock, NLR1_OP_INFO, 0, 0, NULL);
    if (!info.transport_ok || info.status != NLR1_OK || info.length != 16) {
        note("INFO failed: transport=%d status=%d\n", info.transport_ok, (int)info.status);
        return false;
    }
    uint64_t size = (uint64_t)nlr1_get32(g_buffer) | (uint64_t)nlr1_get32(g_buffer + 4) << 32;
    uint32_t kind = nlr1_get32(g_buffer + 8);
    uint32_t server_crc = nlr1_get32(g_buffer + 12);
    bool pattern = kind == NLR1_KIND_PATTERN;
    note("server image %llu bytes, kind %lu, crc32 %08lx\n", (unsigned long long)size, kind, server_crc);
    if (size == 0) {
        note("empty image\n");
        return false;
    }

    uint64_t limit = size < SEQUENTIAL_LIMIT ? size : SEQUENTIAL_LIMIT;
    uint32_t crc = 0;
    uint64_t check_us = 0;
    uint64_t start = now_us();
    for (uint64_t offset = 0; offset < limit;) {
        uint32_t length = limit - offset < NLR1_MAX_READ ? (uint32_t)(limit - offset) : NLR1_MAX_READ;
        if (!read_range(sock, offset, length)) {
            return false;
        }
        uint64_t check_start = now_us();
        if (pattern && nlr1_pattern_mismatch(offset, g_buffer, length) != length) {
            note("pattern mismatch in sequential read at %llu\n", (unsigned long long)offset);
            return false;
        }
        crc = nlr1_crc32(crc, g_buffer, length);
        check_us += now_us() - check_start;
        offset += length;
    }
    uint64_t elapsed = now_us() - start;
    uint64_t transfer = elapsed - check_us;
    note("sequential %llu bytes in %llu ms (%llu ms checking), transfer %llu KiB/s\n", (unsigned long long)limit,
         (unsigned long long)(elapsed / 1000), (unsigned long long)(check_us / 1000),
         (unsigned long long)(limit * 1000000u / 1024u / (transfer ? transfer : 1)));
    if (limit == size && crc != server_crc) {
        note("whole-image crc32 %08lx does not match server %08lx\n", crc, server_crc);
        return false;
    }
    note("sequential crc32 %08lx%s\n", crc, limit == size ? " matches server" : " (partial image)");

    if (pattern) {
        uint32_t state = 0x2545F491u;
        for (int i = 0; i < RANDOM_READS; i++) {
            uint32_t length = xorshift(&state) % NLR1_MAX_READ + 1;
            if (length > size) {
                length = (uint32_t)size;
            }
            uint64_t offset = ((uint64_t)xorshift(&state) << 32 | xorshift(&state)) % (size - length + 1);
            if (!read_range(sock, offset, length)) {
                return false;
            }
            if (nlr1_pattern_mismatch(offset, g_buffer, length) != length) {
                note("pattern mismatch in random read %d at %llu+%u\n", i, (unsigned long long)offset, length);
                return false;
            }
        }
        note("%d random unaligned reads verified\n", RANDOM_READS);
    }

    reply_t past_end = call(sock, NLR1_OP_READ, 1, size, NULL);
    if (!past_end.transport_ok || past_end.status != NLR1_OUT_OF_RANGE || past_end.length != 0) {
        note("read past end was not rejected: status=%d\n", (int)past_end.status);
        return false;
    }
    note("read past end rejected\n");
    return true;
}

static int connect_server(void)
{
    int sock = lwip_socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (sock < 0) {
        return -1;
    }
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_port = lwip_htons(NLR1_SERVER_PORT)};
    if (!inet_aton(NLR1_SERVER_IP, &address.sin_addr) ||
        lwip_connect(sock, (struct sockaddr *)&address, sizeof address) < 0) {
        lwip_close(sock);
        return -1;
    }
    return sock;
}

static void send_log(int sock)
{
    if (g_log_used) {
        call(sock, NLR1_OP_LOG, (uint32_t)g_log_used, 0, g_log);
    }
}

static void pause_seconds(int seconds)
{
    LARGE_INTEGER delay = {.QuadPart = (LONGLONG)seconds * -10000000};
    KeDelayExecutionThread(KernelMode, FALSE, &delay);
}

int main(void)
{
    XVideoSetMode(640, 480, 32, REFRESH_DEFAULT);
    report_baseline();

    int net = nxNetInit(NULL);
    if (net != 0) {
        note("nxNetInit failed: %d\n", net);
        note("RESULT FAIL\n");
        pause_seconds(30);
        HalReturnToFirmware(HalQuickRebootRoutine);
    }
    note("ip %s\n", ip4addr_ntoa(netif_ip4_addr(g_pnetif)));

    bool passed = false;
    int sock = connect_server();
    if (sock < 0) {
        note("connect to %s:%d failed\n", NLR1_SERVER_IP, NLR1_SERVER_PORT);
    } else {
        send_log(sock);
        g_log_used = 0;
        passed = run_tests(sock);
        note("RESULT %s\n", passed ? "PASS" : "FAIL");
        send_log(sock);
        lwip_close(sock);
    }

    netifapi_netif_set_down(g_pnetif);
    nvnetdrv_stop();
    debugPrint("NIC stopped. Returning to the dashboard in 20 s.\n");
    pause_seconds(20);
    HalReturnToFirmware(HalQuickRebootRoutine);
    return 0;
}
