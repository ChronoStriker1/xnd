#include <hal/debug.h>
#include <stdarg.h>
#include <hal/video.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <xboxkrnl/xboxkrnl.h>

#include "../netdisk/netdisk.h"
#include "../netprobe/nlr1.h"
#include "menu.h"
#include "netdisk_blob.h"

#define KERNEL_BASE 0x80010000u
#define IOCTL_VIRTUAL_CDROM_ATTACH 0x1EE7CD01
#define LAUNCH_MAGIC 0x4E4C4C44u
#define FILE_NETWORK_OPEN_INFORMATION_CLASS 34

static uint32_t cdrom_create_for_kernel(USHORT build)
{
    switch (build) {
    case 3944: return 0x80027743u;
    case 4034: return 0x80027763u;
    case 4817: return 0x800264E7u;
    case 5101: return 0x80026515u;
    case 5530:
    case 5713:
    case 5838: return 0x80026919u;
    default: return 0;
    }
}

typedef struct {
    uint32_t magic;
    uint32_t mode;
} launch_data_t;

enum { MODE_TEST = 1, MODE_VERIFY = 2, MODE_LAUNCH = 3, MODE_MENU = 4, MODE_CRC = 5 };

static char g_server[32];
static char g_ip[32];
static char g_netmask[32] = "255.255.255.0";
static char g_gateway[32];
static int g_port = 37100;
static int g_mode = MODE_MENU;
static uint32_t g_volume;
static uint32_t g_read_timeout_s = 60;
static uint32_t g_vnic_disabled;
static uint64_t g_range_start, g_range_end;
static char g_slice[260] = NETDISK_DEVICE_NAME;
static bool g_relaunch_verify;

static FILE *g_log;

static void say(const char *format, ...)
{
    char line[512];
    va_list args;
    va_start(args, format);
    vsnprintf(line, sizeof line, format, args);
    va_end(args);
    debugPrint("%s", line);
    if (!g_log) {
        g_log = fopen("D:\\netlaunch.log", "a");
    }
    if (g_log) {
        fputs(line, g_log);
        fflush(g_log);
    }
}

static void pause_seconds(int seconds)
{
    LARGE_INTEGER delay = {.QuadPart = (LONGLONG)seconds * -10000000};
    KeDelayExecutionThread(KernelMode, FALSE, &delay);
}

static void finish(int seconds)
{
    say("Returning to the dashboard in %d s.\n", seconds);
    if (g_log) {
        fclose(g_log);
        g_log = NULL;
    }
    pause_seconds(seconds);
    HalReturnToFirmware(HalQuickRebootRoutine);
}

static void read_config(void)
{
    FILE *f = fopen("D:\\netlaunch.txt", "r");
    if (!f) {
        return;
    }
    char line[128];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (strncmp(line, "server=", 7) == 0) {
            strncpy(g_server, line + 7, sizeof g_server - 1);
        } else if (strncmp(line, "ip=", 3) == 0) {
            strncpy(g_ip, line + 3, sizeof g_ip - 1);
        } else if (strncmp(line, "netmask=", 8) == 0) {
            strncpy(g_netmask, line + 8, sizeof g_netmask - 1);
        } else if (strncmp(line, "gateway=", 8) == 0) {
            strncpy(g_gateway, line + 8, sizeof g_gateway - 1);
        } else if (strncmp(line, "vnic=", 5) == 0) {
            g_vnic_disabled = (strcmp(line + 5, "0") == 0 || strcmp(line + 5, "off") == 0 || strcmp(line + 5, "false") == 0) ? 1u : 0u;
        } else if (strncmp(line, "port=", 5) == 0) {
            g_port = atoi(line + 5);
        } else if (strcmp(line, "mode=test") == 0) {
            g_mode = MODE_TEST;
        } else if (strcmp(line, "mode=launch") == 0) {
            g_mode = MODE_LAUNCH;
        } else if (strncmp(line, "crc=", 4) == 0) {
            g_mode = MODE_CRC;
            char *end;
            g_range_start = strtoull(line + 4, &end, 0);
            g_range_end = strtoull(end + 1, NULL, 0);
        } else if (strcmp(line, "mode=menu") == 0) {
            g_mode = MODE_MENU;
        } else if (strncmp(line, "read_timeout=", 13) == 0) {
            g_read_timeout_s = (uint32_t)atoi(line + 13);
        } else if (strncmp(line, "slice=", 6) == 0) {
            strncpy(g_slice, line + 6, sizeof g_slice - 1);
        } else if (strncmp(line, "volume=", 7) == 0) {
            g_volume = (uint32_t)strtoul(line + 7, NULL, 0);
        } else if (strcmp(line, "relaunch-verify") == 0) {
            g_relaunch_verify = true;
        }
    }
    fclose(f);
}

static uint32_t kernel_export(uint32_t ordinal)
{
    const uint8_t *k = (const uint8_t *)KERNEL_BASE;
    uint32_t pe = *(const uint32_t *)(k + 0x3C);
    uint32_t dir = *(const uint32_t *)(k + pe + 24 + 96);
    const uint32_t *e = (const uint32_t *)(k + dir);
    uint32_t base = e[4], count = e[5], functions = e[7];
    if (ordinal < base || ordinal - base >= count) {
        return 0;
    }
    return KERNEL_BASE + ((const uint32_t *)(k + functions))[ordinal - base];
}

static uint32_t jmp_target(uint32_t at)
{
    const uint8_t *p = (const uint8_t *)at;
    if (p[0] != 0xE9) {
        return 0;
    }
    return at + 5 + *(const int32_t *)(p + 1);
}

static netdisk_t *find_module(uint32_t stub)
{
    if (!stub) {
        return NULL;
    }
    const uint8_t *p = (const uint8_t *)stub;
    static const uint8_t prologue[] = {0x60, 0x9C, 0xFC, 0xE8};
    if (memcmp(p, prologue, sizeof prologue) != 0 || p[10] != 0xFF || p[11] != 0x25) {
        return NULL;
    }
    uint32_t next_slot = *(const uint32_t *)(p + 12);
    netdisk_t *m = (netdisk_t *)(next_slot - NETDISK_NEXT_TARGET_OFFSET);
    if (m->magic != NETDISK_MAGIC || stub < m->image_base || stub - m->image_base >= m->image_size) {
        return NULL;
    }
    return m;
}

static void write_jmp(uint32_t at, uint32_t target)
{
    uint8_t code[5] = {0xE9};
    *(int32_t *)(code + 1) = (int32_t)(target - (at + 5));
    KIRQL irql = KeRaiseIrqlToDpcLevel();
    __asm__ volatile("cli");
    uint32_t cr0;
    __asm__ volatile("mov %%cr0, %0" : "=r"(cr0));
    __asm__ volatile("mov %0, %%cr0" ::"r"(cr0 & ~0x10000u));
    memcpy((void *)at, code, sizeof code);
    __asm__ volatile("wbinvd");
    __asm__ volatile("mov %0, %%cr0" ::"r"(cr0));
    __asm__ volatile("sti");
    KfLowerIrql(irql);
}

static uint8_t *g_prealloc;

static netdisk_t *load_module(void)
{
    uint8_t *base = g_prealloc;
    g_prealloc = NULL;
    if (!base) {
        base = MmAllocateContiguousMemoryEx(NETDISK_IMAGE_SIZE, 0, 0x03FFFFFF, 0, PAGE_READWRITE);
    }
    if (!base) {
        say("contiguous allocation of %u bytes failed\n", NETDISK_IMAGE_SIZE);
        return NULL;
    }
    MmPersistContiguousMemory(base, NETDISK_IMAGE_SIZE, TRUE);
    memset(base, 0, NETDISK_IMAGE_SIZE);
    memcpy(base, netdisk_image, sizeof netdisk_image);
    uint32_t delta = (uint32_t)base - NETDISK_IMAGE_BASE;
    for (size_t i = 0; i < sizeof netdisk_relocs / sizeof *netdisk_relocs; i++) {
        *(uint32_t *)(base + netdisk_relocs[i]) += delta;
    }
    for (size_t i = 0; i < sizeof netdisk_imports / sizeof *netdisk_imports; i++) {
        uint32_t address = kernel_export(netdisk_imports[i][1]);
        if (!address) {
            say("kernel export %u missing\n", netdisk_imports[i][1]);
            return NULL;
        }
        *(uint32_t *)(base + netdisk_imports[i][0]) = address;
    }
    netdisk_t *m = (netdisk_t *)(base + NETDISK_EXPORT_RVA);
    m->image_base = (uint32_t)base;
    m->image_size = NETDISK_IMAGE_SIZE;
    return m;
}

static bool parse_ip(const char *text, uint32_t *out)
{
    unsigned a, b, c, d;
    char extra;
    if (sscanf(text, "%u.%u.%u.%u%c", &a, &b, &c, &d, &extra) != 4 || a > 255 || b > 255 || c > 255 || d > 255) {
        return false;
    }
    *out = a | b << 8 | c << 16 | d << 24;
    return true;
}

static void format_ip(uint32_t ip, char *out, size_t n)
{
    snprintf(out, n, "%u.%u.%u.%u", ip & 0xFFu, (ip >> 8) & 0xFFu, (ip >> 16) & 0xFFu, (ip >> 24) & 0xFFu);
}

static bool configure_network(netdisk_t *m)
{
    uint32_t disc_flags = 0;
    m->server_port = (uint16_t)g_port;
    if (g_ip[0] == 0 || strcmp(g_ip, "auto") == 0 || strcmp(g_ip, "dhcp") == 0) {
        disc_flags |= NETDISK_DISC_DHCP;
    } else {
        if (!parse_ip(g_ip, &m->client_ip) || !parse_ip(g_netmask, &m->netmask)) {
            say("invalid ip= or netmask= in netlaunch.txt\n");
            return false;
        }
        m->gateway = 0;
        if (g_gateway[0] && !parse_ip(g_gateway, &m->gateway)) {
            say("invalid gateway= in netlaunch.txt\n");
            return false;
        }
    }
    if (g_server[0] == 0 || strcmp(g_server, "auto") == 0) {
        disc_flags |= NETDISK_DISC_SERVER;
    } else if (!parse_ip(g_server, &m->server_ip)) {
        say("invalid server= in netlaunch.txt\n");
        return false;
    }
    if (disc_flags) {
        say("auto-configuring network (flags %x)...\n", disc_flags);
        int32_t drc = m->discover(disc_flags, &m->client_ip, &m->netmask, &m->gateway, &m->server_ip, &m->server_port);
        if (!NT_SUCCESS(drc)) {
            say("auto-discovery failed: %08x\n", drc);
            if (g_mode != MODE_MENU) {
                return false;
            }
        }
    }
    if (m->client_ip) {
        format_ip(m->client_ip, g_ip, sizeof g_ip);
        format_ip(m->netmask, g_netmask, sizeof g_netmask);
    }
    if (m->server_ip) {
        format_ip(m->server_ip, g_server, sizeof g_server);
        g_port = m->server_port;
    }
    if (m->gateway) {
        format_ip(m->gateway, g_gateway, sizeof g_gateway);
    }
    say("console %s/%s (gw %s), server %s:%d\n", g_ip[0] ? g_ip : "?", g_netmask,
        g_gateway[0] ? g_gateway : "none", g_server[0] ? g_server : "?", g_port);
    if (m->client_ip && m->server_ip && ((m->client_ip ^ m->server_ip) & m->netmask) && !m->gateway) {
        say("cross-subnet server requires gateway= (or DHCP router)\n");
        if (g_mode != MODE_MENU) {
            return false;
        }
    }
    return true;
}

static void module_log(const char *text, uint32_t value)
{
    say("  %s %08x\n", text, value);
}

static uint32_t g_cdrom_create;

static netdisk_t *install(void)
{
    g_cdrom_create = cdrom_create_for_kernel(XboxKrnlVersion.Build);
    if (!g_cdrom_create) {
        say("kernel build %u is not supported yet\n", XboxKrnlVersion.Build);
        return NULL;
    }
    uint32_t current = jmp_target(g_cdrom_create);
    if (!current) {
        say("NKPatcher's virtual DVD hook was not found at %08x (kernel %u)\n", g_cdrom_create, XboxKrnlVersion.Build);
        return NULL;
    }
    netdisk_t *old = find_module(current);
    uint32_t nkpatcher = current;
    for (netdisk_t *link; (link = find_module(nkpatcher));) {
        nkpatcher = link->next_boot_target;
    }
    netdisk_t *m;
    bool reuse = old && old->abi == NETDISK_ABI && old->build_id == NETDISK_BUILD_ID;
    if (reuse) {
        if (g_prealloc) {
            MmFreeContiguousMemory(g_prealloc);
            g_prealloc = NULL;
        }
        say("reusing resident module at %08x (boots %u)\n", old->image_base, old->stats.boots);
        m = old;
    } else {
        if (old && old->abi == NETDISK_ABI) {
            say("replacing resident module at %08x (boots %u)\n", old->image_base, old->stats.boots);
            int32_t status = old->uninstall();
            if (!NT_SUCCESS(status)) {
                say("old module uninstall failed: %08x\n", status);
                return NULL;
            }
            write_jmp(g_cdrom_create, nkpatcher);
            void *base = (void *)old->image_base;
            MmPersistContiguousMemory(base, old->image_size, FALSE);
            MmFreeContiguousMemory(base);
        } else if (old) {
            say("unhooking resident module at %08x with ABI %u; its memory stays reserved until a cold boot\n",
                old->image_base, old->abi);
            write_jmp(g_cdrom_create, nkpatcher);
        }
        m = load_module();
        if (!m) {
            say("module load failed\n");
            return NULL;
        }
        m->build_id = NETDISK_BUILD_ID;
        say("module at %08x, %u bytes (kernel %u)\n", m->image_base, m->image_size, XboxKrnlVersion.Build);
    }
    m->next_boot_target = nkpatcher;
    if (!configure_network(m)) {
        return NULL;
    }
    m->volume = g_mode == MODE_MENU ? NETDISK_CATALOG_VOLUME : g_volume;
    m->game_timeout_ms = g_read_timeout_s * 1000;
    m->vnic_disabled = g_vnic_disabled;
    m->log = module_log;
    int32_t status = (m->client_ip && m->server_ip) ? m->install() : (int32_t)0xC000009D;
    m->log = NULL;
    if (!NT_SUCCESS(status)) {
        if (g_mode == MODE_MENU && (status == (int32_t)0xC00000B5 || status == (int32_t)0xC000009D)) {
            say("catalog not ready yet (%08x); opening menu in retry mode\n", status);
        } else {
            say("module install failed: %08x (nic inits %u)\n", status, m->stats.nic_inits);
            return NULL;
        }
    }
    say("disk %llu bytes, crc32 %08x\n", m->disk_size, m->disk_crc32);
    if (!reuse) {
        write_jmp(g_cdrom_create, (uint32_t)m->boot_stub);
    }
    say("boot hook installed, NKPatcher continues at %08x\n", nkpatcher);
    return m;
}

static void unload_module_and_reboot(netdisk_t *m)
{
    say("unloading resident module at %08x...\n", m->image_base);
    uint32_t next_target = m->next_boot_target;
    void *base = (void *)m->image_base;
    uint32_t size = m->image_size;
    m->uninstall();
    if (g_cdrom_create && next_target) {
        write_jmp(g_cdrom_create, next_target);
    }
    MmPersistContiguousMemory(base, size, FALSE);
    MmFreeContiguousMemory(base);
    if (g_log) {
        fclose(g_log);
        g_log = NULL;
    }
    HalReturnToFirmware(HalQuickRebootRoutine);
}

static uint32_t xorshift(uint32_t *state)
{
    uint32_t x = *state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return *state = x;
}

static uint8_t g_buffer[65536] __attribute__((aligned(4096)));

static NTSTATUS device_read(PDEVICE_OBJECT device, void *buffer, ULONG length, uint64_t offset, ULONG *done)
{
    KEVENT event;
    KeInitializeEvent(&event, NotificationEvent, FALSE);
    IO_STATUS_BLOCK io = {0};
    LARGE_INTEGER at = {.QuadPart = (LONGLONG)offset};
    PIRP irp = IoBuildSynchronousFsdRequest(IRP_MJ_READ, device, buffer, length, &at, &event, &io);
    if (!irp) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    NTSTATUS status = IofCallDriver(device, irp);
    if (status == STATUS_PENDING) {
        KeWaitForSingleObject(&event, Executive, KernelMode, FALSE, NULL);
        status = io.Status;
    }
    *done = io.Information;
    return status;
}

static bool verify_device(netdisk_t *m)
{
    ANSI_STRING name;
    RtlInitAnsiString(&name, NETDISK_DEVICE_NAME);
    OBJECT_ATTRIBUTES attributes;
    InitializeObjectAttributes(&attributes, &name, OBJ_CASE_INSENSITIVE, NULL, NULL);
    HANDLE handle;
    IO_STATUS_BLOCK io;
    NTSTATUS status = NtCreateFile(&handle, FILE_READ_DATA | SYNCHRONIZE, &attributes, &io, NULL, 0, FILE_SHARE_READ,
                                   FILE_OPEN, FILE_SYNCHRONOUS_IO_NONALERT | FILE_NON_DIRECTORY_FILE | 0x8);
    if (!NT_SUCCESS(status)) {
        say("open %s failed: %08x\n", NETDISK_DEVICE_NAME, status);
        return false;
    }
    uint8_t info[56] = {0};
    status = NtQueryInformationFile(handle, &io, info, sizeof info, FILE_NETWORK_OPEN_INFORMATION_CLASS);
    uint64_t size = *(uint64_t *)(info + 40);
    say("query: %08x, size %llu (driver saw %u queries, class %u, length %u)\n", status, size,
               m->stats.queries, m->stats.last_query_class, m->stats.last_query_length);
    if (!NT_SUCCESS(status) || size != m->disk_size) {
        NtClose(handle);
        return false;
    }

    PFILE_OBJECT file;
    status = ObReferenceObjectByHandle(handle, &IoFileObjectType, (PVOID *)&file);
    if (!NT_SUCCESS(status)) {
        say("file object lookup failed: %08x\n", status);
        NtClose(handle);
        return false;
    }
    PDEVICE_OBJECT device = file->DeviceObject;
    ULONG done;

    bool ok = true;
    uint64_t limit = size < 16u * 1024 * 1024 ? size : 16u * 1024 * 1024;
    ULONG start = KeTickCount;
    for (uint64_t offset = 0; offset < limit && ok; offset += sizeof g_buffer) {
        uint32_t length = limit - offset < sizeof g_buffer ? (uint32_t)(limit - offset) : sizeof g_buffer;
        status = device_read(device, g_buffer, length, offset, &done);
        if (!NT_SUCCESS(status) || done != length) {
            say("read %llu+%u failed: %08x (%u bytes)\n", offset, length, status, done);
            ok = false;
        } else if (nlr1_pattern_mismatch(offset, g_buffer, length) != length) {
            say("pattern mismatch at %llu\n", offset);
            ok = false;
        }
    }
    ULONG elapsed = KeTickCount - start;
    if (ok) {
        say("sequential %llu bytes verified in %u ms\n", limit, elapsed);
    }
    uint32_t state = 0x1234567u;
    for (int i = 0; i < 128 && ok; i++) {
        uint32_t length = (xorshift(&state) % 32 + 1) * 2048;
        uint64_t offset = ((uint64_t)xorshift(&state) % (uint32_t)((size - length) / 2048)) * 2048;
        status = device_read(device, g_buffer, length, offset, &done);
        if (!NT_SUCCESS(status) || done != length ||
            nlr1_pattern_mismatch(offset, g_buffer, length) != length) {
            say("random read %d at %llu+%u failed: %08x\n", i, offset, length, status);
            ok = false;
        }
    }
    if (ok) {
        say("128 random sector reads verified\n");
    }
    ObfDereferenceObject(file);
    NtClose(handle);
    netdisk_stats_t *s = &m->stats;
    say("last irp flags %08x stack", s->last_irp_flags);
    for (int i = 0; i < 9; i++) {
        say(" %08x", s->last_stack[i]);
    }
    say("\n");
    say("boots %u nic %u reads %u req %u resend %u fail %u rx %u drop %u arp %u irql %u\n",
               s->boots, s->nic_inits, s->reads, s->requests, s->resends, s->failed_reads, s->rx_frames,
               s->rx_dropped, s->arp_replies, s->irql_rejects);
    return ok;
}

static void launch(const char *path, const launch_data_t *data)
{
    if (!LaunchDataPage) {
        LaunchDataPage = MmAllocateContiguousMemory(0x1000);
    }
    MmPersistContiguousMemory(LaunchDataPage, 0x1000, TRUE);
    memset(LaunchDataPage, 0, 0x1000);
    LaunchDataPage->Header.dwLaunchDataType = data ? LDT_TITLE : LDT_NONE;
    LaunchDataPage->Header.dwTitleId = 0;
    strcpy(LaunchDataPage->Header.szLaunchPath, path);
    if (data) {
        memcpy(LaunchDataPage->LaunchData, data, sizeof *data);
    }
    HalReturnToFirmware(HalQuickRebootRoutine);
}

static void relaunch_self(int mode)
{
    static char path[260];
    snprintf(path, sizeof path, "%.*s", XeImageFileName->Length, XeImageFileName->Buffer);
    char *slash = strrchr(path, '\\');
    if (!slash) {
        return;
    }
    *slash = ';';
    launch_data_t data = {LAUNCH_MAGIC, (uint32_t)mode};
    launch(path, &data);
}

static bool attach_netdisk(void)
{
    struct {
        ULONG num_slices;
        ANSI_STRING slice;
    } input = {.num_slices = 1};
    RtlInitAnsiString(&input.slice, g_slice);

    // Work around NKPatcher cdromimagedrv testing EAX < 0 after calling VOID IoDeleteDevice(CdRom0):
    // if CdRom0's reference count drops to 0, ExFreePool can leave a 0xD002xxxx kernel pool pointer
    // in EAX and abort attach after unlinking CdRom0. Hold a temporary reference across the IOCTL.
    ANSI_STRING cd0_name;
    RtlInitAnsiString(&cd0_name, "\\Device\\CdRom0");
    PVOID cd0_ref = NULL;
    if (!NT_SUCCESS(ObReferenceObjectByName(&cd0_name, OBJ_CASE_INSENSITIVE, &IoDeviceObjectType, NULL, &cd0_ref))) {
        cd0_ref = NULL;
    }

    ANSI_STRING name;
    RtlInitAnsiString(&name, "\\Device\\CdRom1");
    OBJECT_ATTRIBUTES attributes;
    InitializeObjectAttributes(&attributes, &name, OBJ_CASE_INSENSITIVE, NULL, NULL);
    HANDLE handle;
    IO_STATUS_BLOCK io;
    NTSTATUS status = NtOpenFile(&handle, GENERIC_READ | SYNCHRONIZE, &attributes, &io, FILE_SHARE_READ,
                                 FILE_SYNCHRONOUS_IO_NONALERT);
    if (NT_SUCCESS(status)) {
        status = NtDeviceIoControlFile(handle, NULL, NULL, NULL, &io, IOCTL_VIRTUAL_CDROM_ATTACH, &input,
                                       sizeof input, NULL, 0);
        NtClose(handle);
    }
    if (cd0_ref) {
        ObfDereferenceObject(cd0_ref);
    }
    say("attach %s: %08x\n", g_slice, status);
    return NT_SUCCESS(status);
}

int main(void)
{
    // Reserve resident module RAM before XVideoSetMode allocates the 1.2 MiB framebuffer
    // at the top of 64 MiB RAM, keeping netdisk above 0x03F00000 where titles with fixed
    // physical allocations (e.g. Burnout 2 at 0x03880000..0x03EFFFFF) do not collide.
    g_prealloc = MmAllocateContiguousMemoryEx(NETDISK_IMAGE_SIZE, 0, 0x03FFFFFF, 0, PAGE_READWRITE);

    XVideoSetMode(640, 480, 32, REFRESH_DEFAULT);
    say("XND netlaunch, tick %u\n", KeTickCount);

    const launch_data_t *incoming = NULL;
    if (LaunchDataPage && LaunchDataPage->Header.dwLaunchDataType == LDT_TITLE) {
        const launch_data_t *d = (const launch_data_t *)LaunchDataPage->LaunchData;
        if (d->magic == LAUNCH_MAGIC) {
            incoming = d;
        }
    }

    if (incoming && incoming->mode == MODE_VERIFY) {
        uint32_t hook_addr = cdrom_create_for_kernel(XboxKrnlVersion.Build);
        uint32_t target = hook_addr ? jmp_target(hook_addr) : 0;
        netdisk_t *m = target ? find_module(target) : NULL;
        if (!m) {
            say("after relaunch: resident module not found\nRESULT FAIL\n");
            finish(60);
        }
        m->device_on_every_boot = 0;
        say("after relaunch: module at %08x, boots %u\n", m->image_base, m->stats.boots);
        say("RESULT %s\n", verify_device(m) ? "PASS" : "FAIL");
        finish(60);
    }

    read_config();
    netdisk_t *m = install();
    if (!m) {
        say("RESULT FAIL\n");
        finish(60);
    }
    if (g_mode == MODE_CRC) {
        ANSI_STRING name;
        RtlInitAnsiString(&name, NETDISK_DEVICE_NAME);
        OBJECT_ATTRIBUTES attributes;
        InitializeObjectAttributes(&attributes, &name, OBJ_CASE_INSENSITIVE, NULL, NULL);
        HANDLE handle;
        IO_STATUS_BLOCK io;
        PFILE_OBJECT file;
        NTSTATUS status = NtCreateFile(&handle, FILE_READ_DATA | SYNCHRONIZE, &attributes, &io, NULL, 0,
                                       FILE_SHARE_READ, FILE_OPEN, FILE_SYNCHRONOUS_IO_NONALERT | FILE_NON_DIRECTORY_FILE);
        if (NT_SUCCESS(status)) {
            status = ObReferenceObjectByHandle(handle, &IoFileObjectType, (PVOID *)&file);
        }
        uint32_t crc = 0;
        m->log = module_log;
        for (uint64_t at = g_range_start; NT_SUCCESS(status) && at < g_range_end; at += 4096) {
            ULONG length = g_range_end - at < 4096 ? (ULONG)(g_range_end - at) : 4096, done = 0;
            status = device_read(file->DeviceObject, g_buffer, length, at, &done);
            if (NT_SUCCESS(status) && done != length) {
                status = STATUS_UNSUCCESSFUL;
            }
            crc = nlr1_crc32(crc, g_buffer, length);
            if ((at & 0xFFFFFF) == 0) {
                say("at %llx, tick %u\n", at, KeTickCount);
            }
        }
        m->log = NULL;
        say("crc32 of volume %u [%llx, %llx): %08x, status %08x\n", g_volume, g_range_start, g_range_end, crc, status);
        finish(30);
    }
    if (g_mode == MODE_TEST) {
        bool ok = verify_device(m);
        say("RESULT %s\n", ok ? "PASS" : "FAIL");
        if (ok && g_relaunch_verify) {
            say("relaunching to check the module survives a title launch\n");
            m->device_on_every_boot = 1;
            pause_seconds(5);
            relaunch_self(MODE_VERIFY);
        }
        finish(60);
    }
    if (g_mode == MODE_MENU) {
        char error[160];
        uint32_t volume = 0;
        uint32_t patch_mask = 0;
        uint32_t vnic_disabled = g_vnic_disabled;
        menu_choice_t choice = run_menu(m, g_server, &volume, &patch_mask, &vnic_disabled, error, sizeof error);
        if (choice == MENU_UNLOAD_DASHBOARD) {
            unload_module_and_reboot(m);
        }
        if (choice == MENU_DASHBOARD) {
            m->quiesce();
            HalReturnToFirmware(HalQuickRebootRoutine);
        }
        if (choice == MENU_FAILED) {
            say("%s\n", error);
            finish(30);
        }
        m->vnic_disabled = vnic_disabled;
        int32_t status = m->set_patches(volume, patch_mask);
        if (!NT_SUCCESS(status) && patch_mask == 0) {
            status = m->select(volume);
        }
        if (!NT_SUCCESS(status)) {
            say("selecting volume %u (patches %08x) failed: %08x\n", volume, patch_mask, status);
            finish(30);
        }
        say("volume %u, %llu bytes (patches %08x, mem ops %u, vnic %s)\n", volume, m->disk_size, patch_mask,
            m->cheat_count, m->vnic_disabled ? "shield" : "on");
    } else {
        m->cheat_count = 0;
    }
    if (!attach_netdisk()) {
        say("RESULT FAIL\n");
        finish(60);
    }
    if (g_mode != MODE_MENU) {
        say("launching the network disc in 3 s\n");
        pause_seconds(3);
    }
    m->quiesce();
    launch("\\Device\\CdRom0;default.xbe", NULL);
    return 0;
}
