// NIC register sequences are adapted from nxdk nvnetdrv. SPDX-FileCopyrightText: 2022 Stefan Schmidt, 2022 Ryan Wendland. SPDX-License-Identifier: MIT

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <xboxkrnl/xboxkrnl.h>

#include "netdisk.h"

#define NIC_PHYS_BASE 0xFEF00000u
static volatile uint8_t *g_real_nic;
static uint32_t g_real_nic_saved_pte;
static uint8_t *g_vnic_phys_va;
static volatile uint32_t *g_vnic_phys_pte;
static uint32_t g_vnic_phys_saved_pte;
static uint32_t g_vnic_pt[1024] __attribute__((aligned(4096)));
#define REG(offset) (*(volatile uint32_t *)(g_real_nic + (offset)))

enum {
    NvRegIrqStatus = 0x000,
    NvRegIrqMask = 0x004,
    NvRegPollingControl = 0x008,
    NvRegDuplexMode = 0x080,
    NvRegTransmitterControl = 0x084,
    NvRegTransmitterStatus = 0x088,
    NvRegPacketFilterFlags = 0x08c,
    NvRegOffloadConfig = 0x090,
    NvRegReceiverControl = 0x094,
    NvRegReceiverStatus = 0x098,
    NvRegSlotTime = 0x09c,
    NvRegTxDeferral = 0x0a0,
    NvRegRxDeferral = 0x0a4,
    NvRegMacAddrA = 0x0a8,
    NvRegMacAddrB = 0x0ac,
    NvRegMulticastAddrA = 0x0b0,
    NvRegMulticastAddrB = 0x0b4,
    NvRegMulticastMaskA = 0x0b8,
    NvRegMulticastMaskB = 0x0bc,
    NvRegTxRingPhysAddr = 0x100,
    NvRegRxRingPhysAddr = 0x104,
    NvRegRingSizes = 0x108,
    NvRegTransmitPoll = 0x10c,
    NvRegLinkSpeed = 0x110,
    NvRegTxWatermark = 0x13c,
    NvRegUnknownSetupReg7 = 0x140,
    NvRegTxRxControl = 0x144,
    NvRegMIIStatus = 0x180,
    NvRegMIIMask = 0x184,
    NvRegAdapterControl = 0x188,
    NvRegMIISpeed = 0x18c,
    NvRegWakeUpFlags = 0x200,
};

#define NVREG_TXRXCTL_KICK 0x0001
#define NVREG_TXRXCTL_GET 0x0002
#define NVREG_TXRXCTL_DISABLE 0x0004
#define NVREG_TXRXCTL_IDLE 0x0008
#define NVREG_TXRXCTL_RESET 0x0010
#define NVREG_XMITCTL_START 0x01
#define NVREG_XMITSTAT_BUSY 0x01
#define NVREG_RCVCTL_START 0x01
#define NVREG_RCVSTAT_BUSY 0x01
#define NVREG_LINKSPEED_FORCE 0x10000
#define NVREG_LINKSPEED_10MBPS 1000
#define NVREG_LINKSPEED_100MBPS 100
#define NVREG_DUPLEX_MODE_HDFLAG 0x00000002
#define NVREG_DUPLEX_MODE_FORCEH 0x003B0F3E
#define NVREG_DUPLEX_MODE_FDMASK 0xFFFFFFFD
#define NVREG_PFF_ALWAYS_MYADDR 0x7F0020
#define NVREG_OFFLOAD_NORMAL 0x5EE
#define NVREG_MCASTMASKA_NONE 0xffffffff
#define NVREG_MCASTMASKB_NONE 0xffff
#define NVREG_SLOTTIME_10_100_FULL 0x00007f00
#define NVREG_TX_DEFERRAL_RGMII_10_100 0x16070F
#define NVREG_RX_DEFERRAL_DEFAULT 0x16
#define NVREG_UNKSETUP7_VAL1 0x300010
#define NVREG_ADAPTCTL_PHYVALID 0x40000
#define NVREG_ADAPTCTL_RUNNING 0x100000
#define NVREG_ADAPTCTL_PHYSHIFT 24
#define NVREG_MIISPEED_BIT8 (1 << 8)
#define NVREG_MIIDELAY 5

#define NV_TX_LASTPACKET (1 << 0)
#define NV_TX_VALID (1 << 15)
#define NV_RX_DESCRIPTORVALID (1 << 0)
#define NV_RX_SUBTRACT1 (1 << 2)
#define NV_RX_ERROR_MASK 0x1F80
#define NV_RX_AVAIL (1 << 15)

#define RX_COUNT 48
#define TX_COUNT 8
#define BUF_LEN 2048

typedef struct __attribute__((packed)) {
    uint32_t paddr;
    uint16_t length;
    uint16_t flags;
} descriptor_t;

typedef struct {
    UCHAR MajorFunction;
    UCHAR MinorFunction;
    UCHAR Flags;
    UCHAR Control;
    union {
        struct {
            ULONG Length;
            ULONG BufferOffset;
            ULONG ByteOffsetLow;
            ULONG ByteOffsetHigh;
        } Read;
        struct {
            ULONG Length;
            ULONG FileInformationClass;
        } QueryFile;
        struct {
            ULONG OutputBufferLength;
            PVOID InputBuffer;
            ULONG InputBufferLength;
            ULONG IoControlCode;
        } DeviceIoControl;
    } Parameters;
    PDEVICE_OBJECT DeviceObject;
    PFILE_OBJECT FileObject;
    PVOID CompletionRoutine;
    PVOID Context;
} stack_location_t;
_Static_assert(__builtin_offsetof(stack_location_t, DeviceObject) == 20, "IO_STACK_LOCATION layout");

#define MJ_CREATE 0x00
#define MJ_CLOSE 0x01
#define MJ_READ 0x02
#define MJ_QUERY_INFORMATION 0x04
#define MJ_DEVICE_CONTROL 0x0a
#define MJ_CLEANUP 0x0d
#define IRP_FLAG_SCATTER_GATHER 0x400
#define STACK_FLAG_FROM_CACHE 0x80
#define SL_PENDING_RETURNED_FLAG 0x01
#define FILE_NETWORK_OPEN_INFORMATION_CLASS 34
#define FILE_STANDARD_INFORMATION_CLASS 5
#define FILE_POSITION_INFORMATION_CLASS 14
#define DEVICE_TYPE_NETDISK 0x22
#define DEVICE_FLAG_DIRECT_IO 0x04
#define DEVICE_FLAG_INITIALIZING 0x10
#define ND_STATUS_INFO_LENGTH_MISMATCH ((NTSTATUS)0xC0000004)
#define ND_STATUS_DEVICE_NOT_CONNECTED ((NTSTATUS)0xC000009D)
#define ND_STATUS_IO_TIMEOUT ((NTSTATUS)0xC00000B5)
#define ND_STATUS_INVALID_DEVICE_STATE ((NTSTATUS)0xC0000184)
#define ND_STATUS_IO_DEVICE_ERROR ((NTSTATUS)0xC0000185)
#define ND_STATUS_INVALID_USER_BUFFER ((NTSTATUS)0xC00000E8)

void *memcpy(void *dst, const void *src, size_t n)
{
    uint8_t *d = dst;
    const uint8_t *s = src;
    while (n--) {
        *d++ = *s++;
    }
    return dst;
}

void *memset(void *dst, int value, size_t n)
{
    uint8_t *d = dst;
    while (n--) {
        *d++ = (uint8_t)value;
    }
    return dst;
}

static int32_t nd_install(void);
static int32_t nd_uninstall(void);
static int32_t nd_fetch(uint32_t volume, uint64_t offset, void *buffer, uint32_t length);
static int32_t nd_select(uint32_t volume);
static int32_t nd_set_patches(uint32_t volume, uint32_t mask);
static int32_t nd_info(uint32_t volume, uint64_t *size_out);
static int32_t nd_discover(uint32_t flags, uint32_t *out_ip, uint32_t *out_mask, uint32_t *out_gw,
                           uint32_t *out_server, uint16_t *out_port);
static void nd_quiesce(void);
void netdisk_boot_stub(void);
static int32_t nd_read(uint64_t offset, void *buffer, uint32_t length);

__declspec(dllexport) netdisk_t netdisk = {
    .magic = NETDISK_MAGIC,
    .abi = NETDISK_ABI,
    .client_port = 37101,
    .server_port = 37100,
    .timeout_ms = 10000,
    .game_timeout_ms = 60000,
    .install = nd_install,
    .boot_stub = netdisk_boot_stub,
    .read = nd_read,
    .uninstall = nd_uninstall,
    .fetch = nd_fetch,
    .select = nd_select,
    .set_patches = nd_set_patches,
    .info = nd_info,
    .discover = nd_discover,
    .quiesce = nd_quiesce,
};

static volatile descriptor_t g_rx_ring[RX_COUNT] __attribute__((aligned(16)));
static volatile descriptor_t g_tx_ring[TX_COUNT] __attribute__((aligned(16)));
static uint8_t g_rx_buffers[RX_COUNT][BUF_LEN] __attribute__((aligned(4096)));
static uint8_t g_tx_buffers[TX_COUNT][BUF_LEN] __attribute__((aligned(4096)));
static uint32_t g_rx_head;
static uint32_t g_tx_next;
static uint32_t g_request_id;
static DWORD g_link;
static bool g_phy_allowed;
static bool g_server_mac_known;
static KEVENT g_lock;
static PDEVICE_OBJECT g_device;
__asm__(".globl _netdisk_boot_stub\n"
        "_netdisk_boot_stub:\n"
        "    pushal\n"
        "    pushfl\n"
        "    cld\n"
        "    call _netdisk_boot\n"
        "    popfl\n"
        "    popal\n"
        "    jmp *(_netdisk + 16)\n");

static NTSTATUS NTAPI nd_dispatch_success(PDEVICE_OBJECT device, PIRP irp);
static NTSTATUS NTAPI nd_dispatch_create(PDEVICE_OBJECT device, PIRP irp);
static NTSTATUS NTAPI nd_dispatch_read(PDEVICE_OBJECT device, PIRP irp);
static NTSTATUS NTAPI nd_dispatch_query(PDEVICE_OBJECT device, PIRP irp);
static NTSTATUS NTAPI nd_dispatch_invalid(PDEVICE_OBJECT device, PIRP irp);

static DRIVER_OBJECT g_driver = {
    .MajorFunction = {
        [0 ... IRP_MJ_MAXIMUM_FUNCTION] = nd_dispatch_invalid,
        [MJ_CREATE] = nd_dispatch_create,
        [MJ_CLOSE] = nd_dispatch_success,
        [MJ_CLEANUP] = nd_dispatch_success,
        [MJ_READ] = nd_dispatch_read,
        [MJ_QUERY_INFORMATION] = nd_dispatch_query,
    },
};

static uint32_t g_boot_reads;


static void send_log(const char *text, uint32_t value);

static void trace(const char *text, uint32_t value)
{
    if (netdisk.log) {
        netdisk.log(text, value);
    }
    send_log(text, value);
}

static inline uint16_t be16(uint16_t v)
{
    return (uint16_t)(v << 8 | v >> 8);
}

static inline uint32_t get_le32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static inline void put_le32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static bool mac_equal(const uint8_t *a, const uint8_t *b)
{
    for (int i = 0; i < 6; i++) {
        if (a[i] != b[i]) {
            return false;
        }
    }
    return true;
}

static void nic_stop(void)
{
    REG(NvRegReceiverControl) &= ~NVREG_RCVCTL_START;
    REG(NvRegTransmitterControl) &= ~NVREG_XMITCTL_START;
    for (int i = 0; i < 50000; i++) {
        if (!((REG(NvRegReceiverStatus) & NVREG_RCVSTAT_BUSY) || (REG(NvRegTransmitterStatus) & NVREG_XMITSTAT_BUSY))) {
            break;
        }
        KeStallExecutionProcessor(10);
    }
    REG(NvRegTxRxControl) = NVREG_TXRXCTL_DISABLE;
    for (int i = 0; i < 10000; i++) {
        if (REG(NvRegTxRxControl) & NVREG_TXRXCTL_IDLE) {
            break;
        }
        KeStallExecutionProcessor(50);
    }
    REG(NvRegTxRxControl) = 0;
}

static bool ensure_real_nic_map(void)
{
    if (g_real_nic) {
        return true;
    }
    // Xbox's MmMapIoSpace returns an identity address for >= 0xFD000000, which
    // would collide with the 0xFEF00000 page we trap. Allocate a fresh 4 KiB
    // system PTE by mapping a RAM page, then retarget that PTE to NIC_PHYS_BASE.
    uint32_t dummy_phys = MmGetPhysicalAddress(g_vnic_pt) & ~0xFFFu;
    uint32_t va = (uint32_t)MmMapIoSpace(dummy_phys, 0x1000u, PAGE_READWRITE | PAGE_NOCACHE);
    if (!va) {
        return false;
    }
    volatile uint32_t *pde_ptr = (volatile uint32_t *)(0xC0300000u + (va >> 22) * 4u);
    if ((*pde_ptr & 1u) && !(*pde_ptr & 0x80u) && (va & ~0xFFFu) != NIC_PHYS_BASE) {
        volatile uint32_t *pte_ptr = (volatile uint32_t *)(0xC0000000u + (va >> 12) * 4u);
        g_real_nic_saved_pte = *pte_ptr;
        *pte_ptr = NIC_PHYS_BASE | 0x01Bu; // Present | RW | PWT | PCD
        __asm__ volatile("invlpg (%0)" :: "r"(va) : "memory");
        g_real_nic = (volatile uint8_t *)va;
        // Allocate a second 4 KiB system PTE window for arbitrary physical RAM
        // access (guest TX/RX rings and packet buffers from virtual pools).
        uint32_t pva = (uint32_t)MmMapIoSpace(dummy_phys, 0x1000u, PAGE_READWRITE);
        if (pva) {
            volatile uint32_t *ppde = (volatile uint32_t *)(0xC0300000u + (pva >> 22) * 4u);
            if ((*ppde & 1u) && !(*ppde & 0x80u)) {
                volatile uint32_t *ppte = (volatile uint32_t *)(0xC0000000u + (pva >> 12) * 4u);
                g_vnic_phys_saved_pte = *ppte;
                g_vnic_phys_pte = ppte;
                g_vnic_phys_va = (uint8_t *)pva;
            } else {
                MmUnmapIoSpace((PVOID)pva, 0x1000u);
            }
        }
        return true;
    }
    MmUnmapIoSpace((PVOID)va, 0x1000u);
    g_real_nic = (volatile uint8_t *)MmMapIoSpace(NIC_PHYS_BASE, 0x1000u, PAGE_READWRITE | PAGE_NOCACHE);
    return g_real_nic != NULL;
}

static void unmap_real_nic(void)
{
    if (g_vnic_phys_va) {
        if (g_vnic_phys_pte && g_vnic_phys_saved_pte) {
            *g_vnic_phys_pte = g_vnic_phys_saved_pte;
            __asm__ volatile("invlpg (%0)" :: "r"(g_vnic_phys_va) : "memory");
        }
        MmUnmapIoSpace((PVOID)g_vnic_phys_va, 0x1000u);
        g_vnic_phys_va = NULL;
        g_vnic_phys_pte = NULL;
        g_vnic_phys_saved_pte = 0;
    }
    if (!g_real_nic) {
        return;
    }
    uint32_t va = (uint32_t)g_real_nic;
    if (g_real_nic_saved_pte) {
        volatile uint32_t *pte_ptr = (volatile uint32_t *)(0xC0000000u + (va >> 12) * 4u);
        *pte_ptr = g_real_nic_saved_pte;
        __asm__ volatile("invlpg (%0)" :: "r"(va) : "memory");
        g_real_nic_saved_pte = 0;
    }
    MmUnmapIoSpace((PVOID)va, 0x1000u);
    g_real_nic = NULL;
}

static bool nic_is_ours(void)
{
    if (!g_real_nic) {
        return false;
    }
    return REG(NvRegRxRingPhysAddr) == MmGetPhysicalAddress((PVOID)g_rx_ring) &&
           REG(NvRegTxRingPhysAddr) == MmGetPhysicalAddress((PVOID)g_tx_ring) &&
           (REG(NvRegReceiverControl) & NVREG_RCVCTL_START) && (REG(NvRegIrqMask) & ~0x0087u) == 0;
}

static void rx_give(uint32_t index)
{
    g_rx_ring[index].paddr = MmGetPhysicalAddress(g_rx_buffers[index]);
    g_rx_ring[index].length = BUF_LEN;
    __asm__ volatile("" ::: "memory");
    g_rx_ring[index].flags = NV_RX_AVAIL;
    __asm__ volatile("" ::: "memory");
}

static bool nic_init(void)
{
    if (!ensure_real_nic_map()) {
        return false;
    }
    bool phy = g_phy_allowed || !(g_link & XNET_ETHERNET_LINK_ACTIVE);
    REG(NvRegIrqMask) = 0;
    REG(NvRegMIIMask) = 0;
    REG(NvRegIrqStatus) = REG(NvRegIrqStatus);
    REG(NvRegMIIStatus) = REG(NvRegMIIStatus);
    trace("nic: irq masked, tick", KeTickCount);
    ULONG type;
    if (phy && !NT_SUCCESS(ExQueryNonVolatileSetting(XC_FACTORY_ETHERNET_ADDR, &type, netdisk.client_mac, 6, NULL))) {
        return false;
    }
    trace("nic: mac read, stopping", REG(NvRegTxRxControl));
    nic_stop();
    trace("nic: stopped", REG(NvRegTxRxControl));
    REG(NvRegTxRxControl) = NVREG_TXRXCTL_RESET;
    KeStallExecutionProcessor(10);
    REG(NvRegTxRxControl) = 0;
    KeStallExecutionProcessor(10);
    REG(NvRegMIIMask) = 0;
    REG(NvRegIrqMask) = 0;
    REG(NvRegWakeUpFlags) = 0;
    REG(NvRegPollingControl) = 0;
    REG(NvRegTxRingPhysAddr) = 0;
    REG(NvRegRxRingPhysAddr) = 0;
    REG(NvRegTransmitPoll) = 0;
    REG(NvRegLinkSpeed) = 0;
    REG(NvRegTransmitterStatus) = REG(NvRegTransmitterStatus);
    REG(NvRegReceiverStatus) = REG(NvRegReceiverStatus);
    REG(NvRegIrqStatus) = REG(NvRegIrqStatus);
    REG(NvRegMIIStatus) = REG(NvRegMIIStatus);

    memset((void *)g_tx_ring, 0, sizeof g_tx_ring);
    for (uint32_t i = 0; i < RX_COUNT; i++) {
        rx_give(i);
    }
    g_rx_head = 0;
    g_tx_next = 0;

    const uint8_t *mac = netdisk.client_mac;
    REG(NvRegMacAddrA) = mac[0] | mac[1] << 8 | mac[2] << 16 | (uint32_t)mac[3] << 24;
    REG(NvRegMacAddrB) = mac[4] | mac[5] << 8;
    REG(NvRegMulticastAddrA) = NVREG_MCASTMASKA_NONE;
    REG(NvRegMulticastAddrB) = NVREG_MCASTMASKB_NONE;
    REG(NvRegMulticastMaskA) = NVREG_MCASTMASKA_NONE;
    REG(NvRegMulticastMaskB) = NVREG_MCASTMASKB_NONE;
    REG(NvRegOffloadConfig) = NVREG_OFFLOAD_NORMAL;
    REG(NvRegPacketFilterFlags) = NVREG_PFF_ALWAYS_MYADDR;
    REG(NvRegDuplexMode) = NVREG_DUPLEX_MODE_FORCEH;
    REG(NvRegSlotTime) = (mac[5] & 0xff) | NVREG_SLOTTIME_10_100_FULL;
    REG(NvRegTxDeferral) = NVREG_TX_DEFERRAL_RGMII_10_100;
    REG(NvRegRxDeferral) = NVREG_RX_DEFERRAL_DEFAULT;
    REG(NvRegUnknownSetupReg7) = NVREG_UNKSETUP7_VAL1;
    REG(NvRegTxWatermark) = NVREG_UNKSETUP7_VAL1;
    REG(NvRegTxRingPhysAddr) = MmGetPhysicalAddress((PVOID)g_tx_ring);
    REG(NvRegRxRingPhysAddr) = MmGetPhysicalAddress((PVOID)g_rx_ring);
    REG(NvRegRingSizes) = (RX_COUNT - 1) << 16 | (TX_COUNT - 1);
    REG(NvRegAdapterControl) = (1 << NVREG_ADAPTCTL_PHYSHIFT) | NVREG_ADAPTCTL_PHYVALID;
    REG(NvRegMIISpeed) = NVREG_MIISPEED_BIT8 | NVREG_MIIDELAY;
    REG(NvRegMIIMask) = 0;
    KeStallExecutionProcessor(50);
    if (phy) {
        NTSTATUS status = PhyInitialize(FALSE, NULL);
        trace("nic: phy status", (uint32_t)status);
        if (status != STATUS_SUCCESS) {
            return false;
        }
    }
    REG(NvRegAdapterControl) |= NVREG_ADAPTCTL_RUNNING;
    KeStallExecutionProcessor(50);
    DWORD link = phy ? PhyGetLinkState(FALSE) : g_link;
    g_link = link;
    uint32_t speed = (link & XNET_ETHERNET_LINK_10MBPS) ? NVREG_LINKSPEED_10MBPS : NVREG_LINKSPEED_100MBPS;
    if (link & XNET_ETHERNET_LINK_FULL_DUPLEX) {
        REG(NvRegDuplexMode) &= NVREG_DUPLEX_MODE_FDMASK;
    } else {
        REG(NvRegDuplexMode) |= NVREG_DUPLEX_MODE_HDFLAG;
    }
    REG(NvRegIrqMask) = 0;
    REG(NvRegLinkSpeed) = speed | NVREG_LINKSPEED_FORCE;
    REG(NvRegTransmitterControl) |= NVREG_XMITCTL_START;
    REG(NvRegReceiverControl) |= NVREG_RCVCTL_START;
    REG(NvRegTxRxControl) = NVREG_TXRXCTL_KICK | NVREG_TXRXCTL_GET;
    for (int i = 0; i < 20; i++) {
        KeStallExecutionProcessor(1000);
    }
    netdisk.stats.nic_inits++;
    if (phy) {
        g_server_mac_known = false;
    }
    trace("nic: running, link", link);
    return true;
}

static bool tx_send_frame(const uint8_t *frame, uint32_t length)
{
    if (!g_real_nic || length == 0 || length > BUF_LEN) {
        return false;
    }
    KIRQL old = KeRaiseIrqlToDpcLevel();
    uint32_t i = g_tx_next;
    for (uint32_t waited = 0; g_tx_ring[i].flags & NV_TX_VALID; waited++) {
        KeStallExecutionProcessor(10);
        if (waited > 20000) {
            g_tx_ring[i].flags = 0;
            break;
        }
        REG(NvRegTxRxControl) = NVREG_TXRXCTL_KICK;
    }
    memcpy(g_tx_buffers[i], frame, length);
    if (length < 60) {
        memset(g_tx_buffers[i] + length, 0, 60 - length);
        length = 60;
    }
    g_tx_ring[i].paddr = MmGetPhysicalAddress(g_tx_buffers[i]);
    g_tx_ring[i].length = (uint16_t)(length - 1);
    __asm__ volatile("" ::: "memory");
    g_tx_ring[i].flags = NV_TX_VALID | NV_TX_LASTPACKET;
    __asm__ volatile("" ::: "memory");
    g_tx_next = (i + 1) % TX_COUNT;
    REG(NvRegTxRxControl) = NVREG_TXRXCTL_KICK;
    KfLowerIrql(old);
    return true;
}

static void eth_header(uint8_t *frame, const uint8_t *dst, uint16_t type)
{
    memcpy(frame, dst, 6);
    memcpy(frame + 6, netdisk.client_mac, 6);
    frame[12] = (uint8_t)(type >> 8);
    frame[13] = (uint8_t)type;
}

static void send_arp(uint16_t op, const uint8_t *target_mac, uint32_t target_ip)
{
    static const uint8_t broadcast[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    static const uint8_t zero[6] = {0};
    uint8_t f[60];
    eth_header(f, op == 1 ? broadcast : target_mac, 0x0806);
    uint8_t *a = f + 14;
    a[0] = 0, a[1] = 1, a[2] = 0x08, a[3] = 0, a[4] = 6, a[5] = 4, a[6] = 0, a[7] = (uint8_t)op;
    memcpy(a + 8, netdisk.client_mac, 6);
    memcpy(a + 14, &netdisk.client_ip, 4);
    memcpy(a + 18, op == 1 ? zero : target_mac, 6);
    memcpy(a + 24, &target_ip, 4);
    tx_send_frame(f, 14 + 28);
}

static uint16_t ip_checksum(const uint8_t *p, uint32_t length)
{
    uint32_t sum = 0;
    for (uint32_t i = 0; i < length; i += 2) {
        sum += (uint32_t)p[i] << 8 | p[i + 1];
    }
    while (sum >> 16) {
        sum = (sum & 0xffff) + (sum >> 16);
    }
    return (uint16_t)~sum;
}

static void send_udp(uint32_t op, uint32_t id, uint32_t length, uint64_t offset, uint32_t volume,
                     const uint8_t *extra, uint32_t extra_length)
{
    uint8_t f[320];
    eth_header(f, netdisk.server_mac, 0x0800);
    uint8_t *ip = f + 14;
    uint16_t total = (uint16_t)(20 + 8 + NLU2_REQUEST_SIZE + extra_length);
    ip[0] = 0x45, ip[1] = 0, ip[2] = (uint8_t)(total >> 8), ip[3] = (uint8_t)total;
    ip[4] = (uint8_t)(id >> 8), ip[5] = (uint8_t)id, ip[6] = 0x40, ip[7] = 0;
    ip[8] = 64, ip[9] = 17, ip[10] = 0, ip[11] = 0;
    memcpy(ip + 12, &netdisk.client_ip, 4);
    memcpy(ip + 16, &netdisk.server_ip, 4);
    uint16_t sum = ip_checksum(ip, 20);
    ip[10] = (uint8_t)(sum >> 8), ip[11] = (uint8_t)sum;
    uint8_t *udp = ip + 20;
    *(uint16_t *)udp = be16(netdisk.client_port);
    *(uint16_t *)(udp + 2) = be16(netdisk.server_port);
    *(uint16_t *)(udp + 4) = be16((uint16_t)(8 + NLU2_REQUEST_SIZE + extra_length));
    *(uint16_t *)(udp + 6) = 0;
    uint8_t *m = udp + 8;
    put_le32(m, NLU2_MAGIC);
    put_le32(m + 4, op);
    put_le32(m + 8, id);
    put_le32(m + 12, length);
    put_le32(m + 16, (uint32_t)offset);
    put_le32(m + 20, (uint32_t)(offset >> 32));
    put_le32(m + 24, volume);
    memcpy(m + NLU2_REQUEST_SIZE, extra, extra_length);
    tx_send_frame(f, 14 + total);
}

static void send_request(uint32_t op, uint32_t id, uint32_t length, uint64_t offset, uint32_t volume)
{
    send_udp(op, id, length, offset, volume, NULL, 0);
    netdisk.stats.requests++;
}

static void send_log(const char *text, uint32_t value)
{
    if (!g_server_mac_known || !nic_is_ours()) {
        return;
    }
    uint32_t length = 0;
    while (text[length] && length < 200) {
        length++;
    }
    send_udp(NLU2_OP_LOG, value, length, 0, 0, (const uint8_t *)text, length);
}

typedef struct {
    uint32_t id;
    uint32_t volume;
    uint32_t length;
    uint64_t received[(NLU2_MAX_READ / NLU2_CHUNK + 63) / 64];
    uint32_t received_bytes;
    int32_t status;
    bool status_set;
    uint8_t *linear;
    PFILE_SEGMENT_ELEMENT segments;
    uint32_t segment_start;
    uint32_t timeout_ms;
    bool direct_dst;
} transfer_t;

static bool store_page(uint8_t *destination, const uint8_t *data, uint32_t length)
{
    if (!MmIsAddressValid(destination)) {
        trace("store: unmapped destination", (uint32_t)destination);
        return false;
    }
    uint32_t physical = MmGetPhysicalAddress(destination);
    uint8_t *alias = MmMapIoSpace(physical & ~0xFFFu, 4096, PAGE_READWRITE);
    if (!alias) {
        trace("store: no mapping for page", physical);
        return false;
    }
    memcpy(alias + (physical & 0xFFFu), data, length);
    MmUnmapIoSpace(alias, 4096);
    return true;
}

#define KERNEL_BASE 0x80010000u
#define ORDINAL_KE_CONNECT_INTERRUPT 98
#define ORDINAL_KE_DISCONNECT_INTERRUPT 100
#define ORDINAL_PHY_GET_LINK_STATE 252
#define ORDINAL_PHY_INITIALIZE 253

static bool g_hooked;

static uint32_t *export_slot(uint32_t ordinal)
{
    const uint8_t *k = (const uint8_t *)KERNEL_BASE;
    uint32_t pe = *(const uint32_t *)(k + 0x3C);
    uint32_t dir = *(const uint32_t *)(k + pe + 24 + 96);
    const uint32_t *e = (const uint32_t *)(k + dir);
    return (uint32_t *)(k + e[7]) + (ordinal - e[4]);
}

static void set_export(uint32_t ordinal, void *target)
{
    uint32_t rva = (uint32_t)target - KERNEL_BASE;
    store_page((uint8_t *)export_slot(ordinal), (const uint8_t *)&rva, sizeof rva);
    __asm__ volatile("wbinvd" ::: "memory");
}

// XDK 5849+ XAPILIB lowers the GDT CS segment limit to the kernel's INIT section
// address on startup, which faults resident code allocated above the kernel.
// Renaming the already-discarded INIT section header skips that limit check.
static void patch_kernel_init_section(bool hide)
{
    uint8_t *k = (uint8_t *)KERNEL_BASE;
    uint32_t pe = *(const uint32_t *)(k + 0x3C);
    uint16_t sections = *(const uint16_t *)(k + pe + 6);
    uint16_t opt_size = *(const uint16_t *)(k + pe + 20);
    if (!sections) {
        return;
    }
    uint8_t *last = k + pe + 24 + opt_size + (uint32_t)(sections - 1) * 40;
    uint32_t expect = hide ? 0x54494E49u : 0x58494E49u; /* "INIT" vs "INIX" */
    uint32_t value = hide ? 0x58494E49u : 0x54494E49u;
    if (*(const uint32_t *)last == expect) {
        store_page(last, (const uint8_t *)&value, sizeof value);
        __asm__ volatile("wbinvd" ::: "memory");
    }
}

static void poll_rx(transfer_t *t);

#include "vnic.h"

static NTSTATUS NTAPI hook_phy_initialize(BOOLEAN force_reset, PVOID parameter)
{
    (void)force_reset;
    (void)parameter;
    if (g_vnic_active && g_real_irq_connected) {
        return STATUS_SUCCESS;
    }
    return ND_STATUS_DEVICE_NOT_CONNECTED;
}

static DWORD NTAPI hook_phy_get_link_state(BOOLEAN update)
{
    (void)update;
    if (g_vnic_active && g_real_irq_connected) {
        return g_link ? g_link
                      : (XNET_ETHERNET_LINK_ACTIVE | XNET_ETHERNET_LINK_100MBPS | XNET_ETHERNET_LINK_FULL_DUPLEX);
    }
    return 0;
}

static void hook_title_compat(bool enable)
{
    patch_kernel_init_section(enable);
    if (enable) {
        if (!netdisk.vnic_disabled && ensure_real_nic_map()) {
            vnic_trap_enable(true);
        }
        if (!g_hooked) {
            set_export(ORDINAL_PHY_INITIALIZE, (void *)hook_phy_initialize);
            set_export(ORDINAL_PHY_GET_LINK_STATE, (void *)hook_phy_get_link_state);
            set_export(ORDINAL_KE_CONNECT_INTERRUPT, (void *)hook_ke_connect_interrupt);
            set_export(ORDINAL_KE_DISCONNECT_INTERRUPT, (void *)hook_ke_disconnect_interrupt);
            g_hooked = true;
        }
    } else {
        if (g_hooked) {
            set_export(ORDINAL_PHY_INITIALIZE, (void *)PhyInitialize);
            set_export(ORDINAL_PHY_GET_LINK_STATE, (void *)PhyGetLinkState);
            set_export(ORDINAL_KE_CONNECT_INTERRUPT, (void *)KeConnectInterrupt);
            set_export(ORDINAL_KE_DISCONNECT_INTERRUPT, (void *)KeDisconnectInterrupt);
            g_hooked = false;
        }
        vnic_trap_enable(false);
    }
}

static bool store_into_target(uint8_t *linear, PFILE_SEGMENT_ELEMENT segments, uint32_t seg_start, uint32_t at,
                              const uint8_t *data, uint32_t length)
{
    while (length) {
        uint8_t *destination;
        if (linear) {
            destination = linear + at;
        } else {
            uint32_t position = seg_start + at;
            destination = (uint8_t *)(uintptr_t)segments[position >> 12].Alignment + (position & 0xfff);
        }
        uint32_t room = 4096 - ((uintptr_t)destination & 0xfff);
        uint32_t n = room < length ? room : length;
        if (!store_page(destination, data, n)) {
            return false;
        }
        at += n;
        data += n;
        length -= n;
    }
    return true;
}

static bool transfer_store(transfer_t *t, uint32_t at, const uint8_t *data, uint32_t length)
{
    if (t->direct_dst && t->linear) {
        memcpy(t->linear + at, data, length);
        return true;
    }
    return store_into_target(t->linear, t->segments, t->segment_start, at, data, length);
}

static uint32_t next_hop_ip(void)
{
    if (netdisk.gateway && netdisk.netmask &&
        ((netdisk.client_ip ^ netdisk.server_ip) & netdisk.netmask) != 0) {
        return netdisk.gateway;
    }
    return netdisk.server_ip;
}

static void handle_arp(const uint8_t *a)
{
    uint16_t op = (uint16_t)(a[6] << 8 | a[7]);
    uint32_t sender_ip, target_ip;
    memcpy(&sender_ip, a + 14, 4);
    memcpy(&target_ip, a + 24, 4);
    uint32_t hop = next_hop_ip();
    if (sender_ip == hop) {
        memcpy(netdisk.server_mac, a + 8, 6);
        g_server_mac_known = true;
    }
    if (op == 1 && target_ip == netdisk.client_ip && (!vnic_rx_ready() || sender_ip == hop)) {
        send_arp(2, a + 8, sender_ip);
        netdisk.stats.arp_replies++;
    }
}

static bool is_netdisk_udp(const uint8_t *f, uint32_t length)
{
    if (length < 14 + 20 + 8 || !mac_equal(f, netdisk.client_mac)) {
        return false;
    }
    const uint8_t *ip = f + 14;
    if ((ip[0] >> 4) != 4 || ip[9] != 17) {
        return false;
    }
    uint32_t header = (ip[0] & 0x0f) * 4u;
    if (header < 20 || 14 + header + 8 > length || (ip[6] & 0x3f) || ip[7]) {
        return false;
    }
    uint32_t src;
    memcpy(&src, ip + 12, 4);
    if (src != netdisk.server_ip) {
        return false;
    }
    const uint8_t *udp = ip + header;
    return be16(*(const uint16_t *)udp) == netdisk.server_port &&
           be16(*(const uint16_t *)(udp + 2)) == netdisk.client_port;
}

static void handle_udp(const uint8_t *ip, uint32_t length, transfer_t *t)
{
    uint32_t header = (ip[0] & 0x0f) * 4;
    uint32_t total = (uint32_t)ip[2] << 8 | ip[3];
    if (total > length || total < header + 8 + 20) {
        return;
    }
    const uint8_t *udp = ip + header;
    const uint8_t *m = udp + 8;
    uint32_t payload = total - header - 8 - 20;
    if (!t || get_le32(m) != NLU2_MAGIC || get_le32(m + 4) != t->id) {
        return;
    }
    int32_t status = (int32_t)get_le32(m + 8);
    uint32_t at = get_le32(m + 12);
    if (status != 0) {
        t->status = status;
        t->status_set = true;
        return;
    }
    if (get_le32(m + 16) != t->length || at % NLU2_CHUNK || at >= t->length || payload > NLU2_CHUNK ||
        payload != (t->length - at < NLU2_CHUNK ? t->length - at : NLU2_CHUNK)) {
        return;
    }
    uint32_t chunk = at / NLU2_CHUNK;
    uint64_t bit = 1ull << (chunk % 64);
    if (t->received[chunk / 64] & bit) {
        return;
    }
    if (!transfer_store(t, at, m + 20, payload)) {
        t->status = ND_STATUS_INVALID_USER_BUFFER;
        t->status_set = true;
        return;
    }
    t->received[chunk / 64] |= bit;
    t->received_bytes += payload;
}

static void poll_rx(transfer_t *t)
{
    for (int budget = 0; budget < RX_COUNT; budget++) {
        volatile descriptor_t *d = &g_rx_ring[g_rx_head];
        uint16_t flags = d->flags;
        if (flags & NV_RX_AVAIL) {
            break;
        }
        netdisk.stats.rx_frames++;
        if ((flags & NV_RX_DESCRIPTORVALID) && !(flags & NV_RX_ERROR_MASK)) {
            uint32_t length = d->length;
            if ((flags & NV_RX_SUBTRACT1) && length) {
                length--;
            }
            const uint8_t *f = g_rx_buffers[g_rx_head];
            uint16_t type = (uint16_t)(f[12] << 8 | f[13]);
            if (type == 0x0800 && is_netdisk_udp(f, length)) {
                handle_udp(f + 14, length - 14, t);
            } else {
                if (type == 0x0806 && length >= 14 + 28) {
                    handle_arp(f + 14);
                }
                vnic_deliver_rx(f, length);
            }
        } else {
            netdisk.stats.rx_dropped++;
        }
        rx_give(g_rx_head);
        g_rx_head = (g_rx_head + 1) % RX_COUNT;
        REG(NvRegTxRxControl) = NVREG_TXRXCTL_GET;
    }
}

static bool ensure_nic(void)
{
    if (!nic_is_ours() && !nic_init()) {
        return false;
    }
    if (g_server_mac_known) {
        return true;
    }
    uint32_t hop = next_hop_ip();
    for (int attempt = 0; attempt < 30 && !g_server_mac_known; attempt++) {
        trace("arp: request, tick", KeTickCount);
        send_arp(1, NULL, hop);
        ULONG start = KeTickCount;
        while (!g_server_mac_known && KeTickCount - start < 100) {
            poll_rx(NULL);
        }
    }
    trace("arp: resolved", g_server_mac_known);
    return g_server_mac_known;
}

static int32_t transfer_run(transfer_t *t, uint32_t op, uint64_t offset)
{
    vnic_enter_poll();
    if (!ensure_nic()) {
        vnic_leave_poll();
        return ND_STATUS_DEVICE_NOT_CONNECTED;
    }
    int32_t result = STATUS_SUCCESS;
    t->id = ++g_request_id;
    ULONG start = KeTickCount;
    ULONG wait = (op == NLU2_OP_SET_PATCH) ? 500 : (t->length >= 16384u ? 35 : 25);
    bool keep_id = (op == NLU2_OP_INFO || op == NLU2_OP_SET_PATCH);
    send_request(op, t->id, t->length, offset, t->volume);
    ULONG sent = start;
    for (;;) {
        poll_rx(t);
        if (t->status_set) {
            result = t->status == ND_STATUS_INVALID_USER_BUFFER ? t->status : ND_STATUS_IO_DEVICE_ERROR;
            break;
        }
        if (t->received_bytes == t->length) {
            result = STATUS_SUCCESS;
            break;
        }
        ULONG now = KeTickCount;
        if (now - sent >= wait) {
            if (t->timeout_ms && now - start > t->timeout_ms) {
                result = ND_STATUS_IO_TIMEOUT;
                break;
            }
            if (!nic_is_ours() && !ensure_nic()) {
                result = ND_STATUS_DEVICE_NOT_CONNECTED;
                break;
            }
            trace("resend: offset", (uint32_t)offset);
            REG(NvRegTxRxControl) = NVREG_TXRXCTL_GET;
            if (!keep_id) {
                t->id = ++g_request_id;
            }
            memset(t->received, 0, sizeof t->received);
            t->received_bytes = 0;
            send_request(op, t->id, t->length, offset, t->volume);
            netdisk.stats.resends++;
            wait = wait < 500 ? wait * 2 : 500;
            sent = KeTickCount;
        }
    }
    vnic_leave_poll();
    return result;
}

#define RCACHE_SLOTS 2u
#define RCACHE_BLOCK NLU2_MAX_READ

typedef struct {
    bool valid;
    uint32_t volume;
    uint64_t offset;
    uint32_t length;
    uint32_t age;
    uint8_t data[RCACHE_BLOCK];
} rcache_slot_t;

static rcache_slot_t g_rcache[RCACHE_SLOTS];
static uint32_t g_rcache_clock;

static void rcache_invalidate(void)
{
    for (uint32_t i = 0; i < RCACHE_SLOTS; i++) {
        g_rcache[i].valid = false;
    }
}

static void release_nic(void)
{
    if (!nic_is_ours()) {
        return;
    }
    REG(NvRegIrqMask) = 0;
    nic_stop();
    REG(NvRegLinkSpeed) = 0;
    REG(NvRegTxRingPhysAddr) = 0;
    REG(NvRegRxRingPhysAddr) = 0;
    REG(NvRegTransmitterStatus) = REG(NvRegTransmitterStatus);
    REG(NvRegReceiverStatus) = REG(NvRegReceiverStatus);
    REG(NvRegIrqStatus) = REG(NvRegIrqStatus);
    REG(NvRegMIIStatus) = REG(NvRegMIIStatus);
}

static int32_t read_into(uint32_t volume, uint64_t offset, uint32_t length, uint8_t *linear, PFILE_SEGMENT_ELEMENT segments,
                         uint32_t timeout_ms)
{
    if (volume == netdisk.volume && (offset + length > netdisk.disk_size || offset + length < offset)) {
        return STATUS_INVALID_PARAMETER;
    }
    uint32_t done = 0;
    bool use_cache = (volume == netdisk.volume && length < RCACHE_BLOCK && netdisk.disk_size > 0);
    if (use_cache) {
        while (done < length) {
            uint64_t cur = offset + done;
            uint64_t blk = cur & ~(uint64_t)(RCACHE_BLOCK - 1u);
            uint32_t in_blk = (uint32_t)(cur - blk);
            uint32_t take = RCACHE_BLOCK - in_blk;
            if (take > length - done) {
                take = length - done;
            }
            rcache_slot_t *hit = NULL;
            for (uint32_t i = 0; i < RCACHE_SLOTS; i++) {
                if (g_rcache[i].valid && g_rcache[i].volume == volume && g_rcache[i].offset == blk &&
                    in_blk + take <= g_rcache[i].length) {
                    hit = &g_rcache[i];
                    break;
                }
            }
            if (hit) {
                hit->age = ++g_rcache_clock;
                netdisk.stats.cache_hits++;
            } else {
                uint32_t victim = 0;
                for (uint32_t i = 0; i < RCACHE_SLOTS; i++) {
                    if (!g_rcache[i].valid) {
                        victim = i;
                        break;
                    }
                    if (g_rcache[i].age < g_rcache[victim].age) {
                        victim = i;
                    }
                }
                hit = &g_rcache[victim];
                hit->valid = false;
                uint64_t rem = netdisk.disk_size - blk;
                uint32_t fetch_len = rem < RCACHE_BLOCK ? (uint32_t)rem : RCACHE_BLOCK;
                transfer_t t = {0};
                t.volume = volume;
                t.timeout_ms = timeout_ms;
                t.length = fetch_len;
                t.linear = hit->data;
                t.direct_dst = true;
                int32_t status = transfer_run(&t, NLU2_OP_READ, blk);
                if (!NT_SUCCESS(status)) {
                    netdisk.stats.failed_reads++;
                    netdisk.stats.last_status = status;
                    return status;
                }
                hit->volume = volume;
                hit->offset = blk;
                hit->length = fetch_len;
                hit->age = ++g_rcache_clock;
                hit->valid = true;
            }
            if (!store_into_target(linear, segments, 0, done, hit->data + in_blk, take)) {
                netdisk.stats.failed_reads++;
                netdisk.stats.last_status = ND_STATUS_INVALID_USER_BUFFER;
                return ND_STATUS_INVALID_USER_BUFFER;
            }
            done += take;
        }
    } else {
        while (done < length) {
            transfer_t t = {0};
            t.volume = volume;
            t.timeout_ms = timeout_ms;
            t.length = length - done < NLU2_MAX_READ ? length - done : NLU2_MAX_READ;
            t.linear = linear ? linear + done : NULL;
            t.segments = segments;
            t.segment_start = done;
            int32_t status = transfer_run(&t, NLU2_OP_READ, offset + done);
            if (!NT_SUCCESS(status)) {
                netdisk.stats.failed_reads++;
                netdisk.stats.last_status = status;
                return status;
            }
            done += t.length;
        }
    }
    __asm__ volatile("wbinvd" ::: "memory");
    netdisk.stats.reads++;
    netdisk.stats.read_bytes += length;
    return STATUS_SUCCESS;
}

static bool lock(void)
{
    if (KeGetCurrentIrql() > APC_LEVEL) {
        netdisk.stats.irql_rejects++;
        return false;
    }
    KeWaitForSingleObject(&g_lock, Executive, KernelMode, FALSE, NULL);
    return true;
}

static void unlock(void)
{
    KeSetEvent(&g_lock, 0, FALSE);
}

static int32_t nd_read(uint64_t offset, void *buffer, uint32_t length)
{
    if (!lock()) {
        return ND_STATUS_INVALID_DEVICE_STATE;
    }
    int32_t status = read_into(netdisk.volume, offset, length, buffer, NULL, netdisk.timeout_ms);
    unlock();
    return status;
}

static NTSTATUS complete(PIRP irp, NTSTATUS status, ULONG information)
{
    irp->IoStatus.Status = status;
    irp->IoStatus.Information = information;
    IofCompleteRequest(irp, 0);
    return status;
}

static stack_location_t *current_stack(PIRP irp)
{
    return (stack_location_t *)irp->Tail.Overlay.CurrentStackLocation;
}

static NTSTATUS NTAPI nd_dispatch_success(PDEVICE_OBJECT device, PIRP irp)
{
    (void)device;
    return complete(irp, STATUS_SUCCESS, 0);
}

static NTSTATUS NTAPI nd_dispatch_create(PDEVICE_OBJECT device, PIRP irp)
{
    (void)device;
    PFILE_OBJECT file = current_stack(irp)->FileObject;
    if (file) {
        file->ReadAccess = TRUE;
    }
    return complete(irp, STATUS_SUCCESS, 0);
}

static NTSTATUS NTAPI nd_dispatch_invalid(PDEVICE_OBJECT device, PIRP irp)
{
    (void)device;
    return complete(irp, STATUS_INVALID_DEVICE_REQUEST, 0);
}

static void process_read(PIRP irp)
{
    stack_location_t *s = current_stack(irp);
    netdisk.stats.last_irp_flags = irp->Flags;
    memcpy(netdisk.stats.last_stack, s, sizeof netdisk.stats.last_stack);
    uint32_t length = s->Parameters.Read.Length;
    uint64_t offset = (uint64_t)s->Parameters.Read.ByteOffsetHigh << 32 | s->Parameters.Read.ByteOffsetLow;
    if (length == 0) {
        complete(irp, STATUS_SUCCESS, 0);
        return;
    }
    uint8_t *linear = NULL;
    PFILE_SEGMENT_ELEMENT segments = NULL;
    if (irp->Flags & IRP_FLAG_SCATTER_GATHER) {
        segments = irp->SegmentArray;
    } else if (s->Flags & STACK_FLAG_FROM_CACHE) {
        linear = (uint8_t *)s->Parameters.Read.BufferOffset;
    } else {
        linear = (uint8_t *)irp->UserBuffer + s->Parameters.Read.BufferOffset;
    }
    bool verbose = g_boot_reads++ < 64;
    if (verbose) {
        trace("read: flags", irp->Flags);
        trace("read: offset", (uint32_t)offset);
        trace("read: length", length);
        trace("read: stack flags", s->Flags);
        trace("read: user buffer", (uint32_t)irp->UserBuffer);
        trace("read: buffer offset", s->Parameters.Read.BufferOffset);
        trace("read: segment array", (uint32_t)irp->SegmentArray);
        trace("read: buffer", segments ? (uint32_t)segments[0].Alignment : (uint32_t)linear);
        trace("read: irql", KeGetCurrentIrql());
    }
    if (!lock()) {
        trace("read: rejected at irql", KeGetCurrentIrql());
        complete(irp, ND_STATUS_INVALID_DEVICE_STATE, 0);
        return;
    }
    PKTHREAD thread = KeGetCurrentThread();
    KPRIORITY priority = KeSetPriorityThread(thread, HIGH_PRIORITY);
    int32_t status = read_into(netdisk.volume, offset, length, linear, segments, netdisk.game_timeout_ms);
    if (status == ND_STATUS_IO_TIMEOUT) {
        status = ND_STATUS_IO_DEVICE_ERROR;
    }
    KeSetPriorityThread(thread, priority);
    if (verbose || !NT_SUCCESS(status)) {
        if (!verbose) {
            trace("read: flags", irp->Flags);
            trace("read: offset", (uint32_t)offset);
            trace("read: length", length);
            trace("read: stack flags", s->Flags);
            trace("read: user buffer", (uint32_t)irp->UserBuffer);
            trace("read: buffer offset", s->Parameters.Read.BufferOffset);
            trace("read: segment array", (uint32_t)irp->SegmentArray);
        }
        trace("read: status", (uint32_t)status);
    }
    if (g_boot_reads == 1) {
        if (netdisk.vnic_disabled) {
            trace("vnic: disabled", 1u);
        } else {
            trace("vnic: active", g_vnic_active ? (g_vnic_enable_rc | (g_real_irq_connected ? 0x100u : 0u)) : g_vnic_enable_rc);
        }
    }
    netdisk.stats.vnic_traps = g_vnic_traps;
    netdisk.stats.vnic_tx_pkts = g_vnic_tx_pkts;
    netdisk.stats.vnic_rx_pkts = g_vnic_rx_pkts;
    netdisk.stats.vnic_rx_drops = g_vnic_rx_drops;
    if (g_vnic_irq_connects && !g_vnic_last_traps_logged) {
        g_vnic_last_traps_logged = g_vnic_traps ? g_vnic_traps : 1u;
        trace("vnic: connected, traps", g_vnic_traps);
    }
    if (g_vnic_tx_pkts && !g_vnic_last_tx_logged) {
        g_vnic_last_tx_logged = g_vnic_tx_pkts;
        trace("vnic: first tx", g_vnic_tx_pkts);
    }
    if (g_vnic_rx_pkts && !g_vnic_last_rx_logged) {
        g_vnic_last_rx_logged = g_vnic_rx_pkts;
        trace("vnic: first rx", g_vnic_rx_pkts);
    }
    if (g_vnic_tx_pkts >= g_vnic_last_tx_logged + 16u || g_vnic_rx_pkts >= g_vnic_last_rx_logged + 16u) {
        g_vnic_last_tx_logged = g_vnic_tx_pkts;
        g_vnic_last_rx_logged = g_vnic_rx_pkts;
        trace("vnic: tx_rx", ((g_vnic_tx_pkts & 0xFFFFu) << 16) | (g_vnic_rx_pkts & 0xFFFFu));
    }
    if (g_vnic_unknown_ops) {
        trace("vnic: unknown op", g_vnic_last_unknown_op);
        trace("vnic: unknown eip", g_vnic_last_unknown_eip);
        g_vnic_unknown_ops = 0;
    }
    unlock();
    complete(irp, status, NT_SUCCESS(status) ? length : 0);
}

static LIST_ENTRY g_queue;
static KEVENT g_queue_event;
static bool g_worker_running;
static bool g_cheat_active;
static bool g_cheat_logged;
static ULONG g_boot_tick;
static ULONG g_last_cheat_tick;

static void apply_cheats(void);

static void NTAPI worker(PVOID context)
{
    (void)context;
    KeSetPriorityThread(KeGetCurrentThread(), LOW_REALTIME_PRIORITY);
    for (;;) {
        LARGE_INTEGER wait_50ms = {.QuadPart = -500000LL};
        KeWaitForSingleObject(&g_queue_event, Executive, KernelMode, FALSE, g_cheat_active ? &wait_50ms : NULL);
        for (;;) {
            KIRQL irql = KeRaiseIrqlToDpcLevel();
            PLIST_ENTRY entry = g_queue.Flink;
            if (entry == &g_queue) {
                KfLowerIrql(irql);
                break;
            }
            g_queue.Flink = entry->Flink;
            entry->Flink->Blink = &g_queue;
            KfLowerIrql(irql);
            process_read(CONTAINING_RECORD(entry, IRP, Tail.Overlay.ListEntry));
        }
        if (g_cheat_active && netdisk.cheat_count) {
            ULONG now = KeTickCount;
            if (now - g_boot_tick >= 3000 && now - g_last_cheat_tick >= 50) {
                g_last_cheat_tick = now;
                apply_cheats();
            }
        }
    }
}

static NTSTATUS start_worker(void)
{
    if (g_worker_running) {
        return STATUS_SUCCESS;
    }
    g_queue.Flink = g_queue.Blink = &g_queue;
    KeInitializeEvent(&g_queue_event, SynchronizationEvent, FALSE);
    HANDLE thread;
    NTSTATUS status = PsCreateSystemThread(&thread, NULL, worker, NULL, FALSE);
    if (NT_SUCCESS(status)) {
        NtClose(thread);
        g_worker_running = true;
    }
    return status;
}

static NTSTATUS NTAPI nd_dispatch_read(PDEVICE_OBJECT device, PIRP irp)
{
    (void)device;
    current_stack(irp)->Control |= SL_PENDING_RETURNED_FLAG;
    KIRQL irql = KeRaiseIrqlToDpcLevel();
    PLIST_ENTRY entry = &irp->Tail.Overlay.ListEntry;
    entry->Flink = &g_queue;
    entry->Blink = g_queue.Blink;
    g_queue.Blink->Flink = entry;
    g_queue.Blink = entry;
    KfLowerIrql(irql);
    KeSetEvent(&g_queue_event, 0, FALSE);
    return STATUS_PENDING;
}

static NTSTATUS NTAPI nd_dispatch_query(PDEVICE_OBJECT device, PIRP irp)
{
    (void)device;
    stack_location_t *s = current_stack(irp);
    uint8_t *out = irp->UserBuffer;
    ULONG information_class = s->Parameters.QueryFile.FileInformationClass;
    ULONG length = s->Parameters.QueryFile.Length;
    netdisk.stats.queries++;
    netdisk.stats.last_query_class = information_class;
    netdisk.stats.last_query_length = length;
    switch (information_class) {
    case FILE_NETWORK_OPEN_INFORMATION_CLASS:
        if (length < 56) {
            return complete(irp, ND_STATUS_INFO_LENGTH_MISMATCH, 0);
        }
        memset(out, 0, 56);
        *(uint64_t *)(out + 32) = netdisk.disk_size;
        *(uint64_t *)(out + 40) = netdisk.disk_size;
        *(uint32_t *)(out + 48) = FILE_ATTRIBUTE_READONLY;
        return complete(irp, STATUS_SUCCESS, 56);
    case FILE_STANDARD_INFORMATION_CLASS:
        if (length < 24) {
            return complete(irp, ND_STATUS_INFO_LENGTH_MISMATCH, 0);
        }
        memset(out, 0, 24);
        *(uint64_t *)out = netdisk.disk_size;
        *(uint64_t *)(out + 8) = netdisk.disk_size;
        *(uint32_t *)(out + 16) = 1;
        return complete(irp, STATUS_SUCCESS, 24);
    default:
        return complete(irp, STATUS_INVALID_PARAMETER, 0);
    }
}

static NTSTATUS create_device(void)
{
    KeInitializeEvent(&g_lock, SynchronizationEvent, TRUE);
    ANSI_STRING name;
    RtlInitAnsiString(&name, NETDISK_DEVICE_NAME);
    PDEVICE_OBJECT device;
    NTSTATUS status = IoCreateDevice(&g_driver, 0, &name, DEVICE_TYPE_NETDISK, FALSE, &device);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    device->Flags |= DEVICE_FLAG_DIRECT_IO;
    device->AlignmentRequirement = 1;
    device->SectorSize = 2048;
    device->Flags &= ~DEVICE_FLAG_INITIALIZING;
    g_device = device;
    return STATUS_SUCCESS;
}

static bool launching_disc(void)
{
    static const char prefix[] = "\\Device\\CdRom0";
    PLAUNCH_DATA_PAGE page = LaunchDataPage;
    if (!page) {
        return false;
    }
    for (size_t i = 0; i < sizeof prefix - 1; i++) {
        char c = page->Header.szLaunchPath[i];
        if ((c >= 'A' && c <= 'Z' ? c + 32 : c) != (prefix[i] >= 'A' && prefix[i] <= 'Z' ? prefix[i] + 32 : prefix[i])) {
            return false;
        }
    }
    return true;
}

static bool cheat_addr_ok(uint32_t addr, uint32_t size)
{
    if (addr < 0x00010000u || addr >= 0x08000000u || addr + size < addr || addr + size > 0x08000000u) {
        return false;
    }
    if (!MmIsAddressValid((PVOID)addr)) {
        return false;
    }
    if (((addr ^ (addr + size - 1)) & ~0xFFFu) && !MmIsAddressValid((PVOID)(addr + size - 1))) {
        return false;
    }
    uint32_t phys = MmGetPhysicalAddress((PVOID)addr);
    if (phys >= 0x04000000u) {
        return false;
    }
    return true;
}

static bool cheat_write(uint32_t addr, const void *data, uint32_t size)
{
    if (!cheat_addr_ok(addr, size)) {
        return false;
    }
    uint32_t page_left = 0x1000u - (addr & 0xFFFu);
    if (size <= page_left) {
        return store_page((uint8_t *)addr, (const uint8_t *)data, size);
    }
    return store_page((uint8_t *)addr, (const uint8_t *)data, page_left) &&
           store_page((uint8_t *)(addr + page_left), (const uint8_t *)data + page_left, size - page_left);
}

static void apply_cheats(void)
{
    uint32_t count = netdisk.cheat_count;
    if (count > NETDISK_MAX_CHEAT_OPS) {
        count = NETDISK_MAX_CHEAT_OPS;
    }
    bool log_this = !g_cheat_logged;
    if (log_this) {
        g_cheat_logged = true;
        trace("cheats: run", count);
    }
    uint32_t ptr = 0;
    bool skip_next = false;
    uint32_t writes = 0;
    for (uint32_t i = 0; i < count; i++) {
        const netdisk_cheat_op_t *c = &netdisk.cheats[i];
        if (skip_next) {
            skip_next = false;
            continue;
        }
        switch (c->op) {
        case NETDISK_CHEAT_WRITE8:
        case NETDISK_CHEAT_WRITE16:
        case NETDISK_CHEAT_WRITE32: {
            uint32_t v = c->value;
            uint32_t size = 1u << (c->op - NETDISK_CHEAT_WRITE8);
            if (cheat_write(c->addr, &v, size)) {
                writes++;
            }
            break;
        }
        case NETDISK_CHEAT_IF_EQ32:
        case NETDISK_CHEAT_IF_NE32:
        case NETDISK_CHEAT_IF_LT32:
        case NETDISK_CHEAT_IF_GT32: {
            if (!cheat_addr_ok(c->addr, 4)) {
                skip_next = true;
                break;
            }
            uint32_t cur = *(volatile uint32_t *)c->addr;
            bool ok = (c->op == NETDISK_CHEAT_IF_EQ32) ? (cur == c->value)
                      : (c->op == NETDISK_CHEAT_IF_NE32) ? (cur != c->value)
                      : (c->op == NETDISK_CHEAT_IF_LT32) ? (cur < c->value)
                                                         : (cur > c->value);
            if (!ok) {
                skip_next = true;
            }
            break;
        }
        case NETDISK_CHEAT_PTR_LOAD: {
            uint32_t base = c->addr ? c->addr : ptr;
            if (cheat_addr_ok(base, 4)) {
                uint32_t loaded = *(volatile uint32_t *)base;
                ptr = loaded ? loaded + c->extra : 0;
            } else {
                ptr = 0;
            }
            break;
        }
        case NETDISK_CHEAT_PTR_WRITE8:
        case NETDISK_CHEAT_PTR_WRITE16:
        case NETDISK_CHEAT_PTR_WRITE32: {
            uint32_t target = ptr ? ptr + c->extra : 0;
            uint32_t v = c->value;
            uint32_t size = 1u << (c->op - NETDISK_CHEAT_PTR_WRITE8);
            if (target && cheat_write(target, &v, size)) {
                writes++;
            }
            break;
        }
        default:
            break;
        }
    }
    if (log_this) {
        trace("cheats: done", writes);
    }
}

static uint32_t clear_free_memory(void)
{
    uint32_t *chunks = NULL;
    uint32_t cleared = 0;
    for (uint32_t size = 0x02000000u; size >= 0x1000u; size /= 2) {
        uint32_t *chunk;
        while ((chunk = MmAllocateContiguousMemoryEx(size, 0, 0xFFFFFFFFu, 0, PAGE_READWRITE)) != NULL) {
            memset(chunk, 0, size);
            *chunk = (uint32_t)chunks;
            chunks = chunk;
            cleared += size;
        }
    }
    while (chunks) {
        uint32_t *next = (uint32_t *)*chunks;
        *chunks = 0;
        MmFreeContiguousMemory(chunks);
        chunks = next;
    }
    __asm__ volatile("wbinvd" ::: "memory");
    return cleared;
}

#define NV2A_REG(offset) (*(volatile uint32_t *)(0xFD000000u + (offset)))
#define NV_PFIFO_CACHE1_STATUS 0x3214
#define NV_PFIFO_CACHE1_EMPTY 0x10
#define NV_PFIFO_CACHE1_DMA_PUT 0x3240
#define NV_PFIFO_CACHE1_DMA_GET 0x3244

static HAL_SHUTDOWN_REGISTRATION g_shutdown;

static bool gpu_has_commands(void)
{
    return NV2A_REG(NV_PFIFO_CACHE1_DMA_GET) != NV2A_REG(NV_PFIFO_CACHE1_DMA_PUT) ||
           !(NV2A_REG(NV_PFIFO_CACHE1_STATUS) & NV_PFIFO_CACHE1_EMPTY);
}

static VOID NTAPI drain_gpu(PHAL_SHUTDOWN_REGISTRATION registration)
{
    (void)registration;
    if (KeGetCurrentIrql() != PASSIVE_LEVEL) {
        return;
    }
    LARGE_INTEGER wait_1ms = {.QuadPart = -10000LL};
    LARGE_INTEGER wait_50ms = {.QuadPart = -500000LL};
    ULONG start = KeTickCount;
    while (gpu_has_commands() && KeTickCount - start < 500) {
        KeDelayExecutionThread(KernelMode, FALSE, &wait_1ms);
    }
    trace("quit: gpu drained, ms", KeTickCount - start);
    trace("quit: gpu commands left", gpu_has_commands());
    KeDelayExecutionThread(KernelMode, FALSE, &wait_50ms);
}

void __cdecl netdisk_boot(void)
{
    netdisk.stats.boots++;
    g_real_nic = NULL;
    g_real_nic_saved_pte = 0;
    g_vnic_phys_va = NULL;
    g_vnic_phys_pte = NULL;
    g_vnic_phys_saved_pte = 0;
    g_vnic_active = false;
    g_vnic_orig_pf = 0;
    g_real_irq_connected = false;
    g_vnic_guest_intr = NULL;
    g_polling_mode = false;
    g_vnic_tx_pending = false;
    g_cheat_active = false;
    g_cheat_logged = false;
    rcache_invalidate();
    hook_title_compat(false);
    g_device = NULL;
    g_worker_running = false;
    g_shutdown.NotificationRoutine = NULL;
    if (!netdisk.device_on_every_boot && !launching_disc()) {
        netdisk.cheat_count = 0;
        netdisk.stats.last_status = STATUS_SUCCESS;
        trace("boot: not a disc launch, no device", (uint32_t)LaunchDataPage);
        return;
    }
    uint32_t cleared = clear_free_memory();
    g_boot_tick = KeTickCount;
    g_last_cheat_tick = g_boot_tick;
    g_cheat_active = (netdisk.cheat_count > 0);
    netdisk.stats.last_status = create_device();
    if (NT_SUCCESS(netdisk.stats.last_status)) {
        netdisk.stats.last_status = start_worker();
    }
    hook_title_compat(true);
    g_shutdown.NotificationRoutine = drain_gpu;
    g_shutdown.Priority = 0x7FFFFFFF;
    HalRegisterShutdownNotification(&g_shutdown, TRUE);
    g_boot_reads = 0;
    trace("boot: device", (uint32_t)netdisk.stats.last_status);
    trace("boot: cleared bytes", cleared);
    trace("boot: real_nic", (uint32_t)g_real_nic);
    trace("boot: vnic active", g_vnic_active ? 1u : 0u);
    trace("boot: vnic pde", g_vnic_saved_pde);
    trace("boot: rx head flags", g_rx_ring[g_rx_head].flags);
    trace("boot: nic ours", nic_is_ours());
}

static int32_t nd_install(void)
{
    trace("install: creating device", (uint32_t)g_device);
    NTSTATUS status = g_device ? STATUS_SUCCESS : create_device();
    if (NT_SUCCESS(status)) {
        status = start_worker();
    }
    trace("install: device status", (uint32_t)status);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    if (!lock()) {
        return ND_STATUS_INVALID_DEVICE_STATE;
    }
    rcache_invalidate();
    g_server_mac_known = false;
    g_phy_allowed = true;
    bool ok = nic_init();
    g_phy_allowed = false;
    if (!ok) {
        unlock();
        return ND_STATUS_DEVICE_NOT_CONNECTED;
    }
    uint8_t info[16];
    transfer_t t = {.volume = netdisk.volume, .length = sizeof info, .linear = info, .timeout_ms = netdisk.timeout_ms};
    trace("install: info request", 0);
    status = transfer_run(&t, NLU2_OP_INFO, 0);
    trace("install: info status", (uint32_t)status);
    if (NT_SUCCESS(status)) {
        netdisk.disk_size = (uint64_t)get_le32(info) | (uint64_t)get_le32(info + 4) << 32;
        netdisk.disk_crc32 = get_le32(info + 12);
    } else {
        netdisk.disk_size = 0;
    }
    unlock();
    return status;
}

static int32_t nd_uninstall(void)
{
    if (!lock()) {
        return ND_STATUS_INVALID_DEVICE_STATE;
    }
    g_cheat_active = false;
    netdisk.cheat_count = 0;
    hook_title_compat(false);
    if (g_shutdown.NotificationRoutine) {
        HalRegisterShutdownNotification(&g_shutdown, FALSE);
        g_shutdown.NotificationRoutine = NULL;
    }
    release_nic();
    unmap_real_nic();
    if (g_device) {
        IoDeleteDevice(g_device);
        g_device = NULL;
    }
    unlock();
    return STATUS_SUCCESS;
}

static int32_t nd_fetch(uint32_t volume, uint64_t offset, void *buffer, uint32_t length)
{
    if (!lock()) {
        return ND_STATUS_INVALID_DEVICE_STATE;
    }
    int32_t status = read_into(volume, offset, length, buffer, NULL, netdisk.timeout_ms);
    unlock();
    return status;
}

static int32_t nd_select_volume(uint32_t volume, uint32_t op, uint64_t offset, uint32_t timeout)
{
    if (!lock()) {
        return ND_STATUS_INVALID_DEVICE_STATE;
    }
    uint8_t info[16];
    transfer_t t = {.volume = volume, .length = sizeof info, .linear = info, .timeout_ms = timeout};
    int32_t status = transfer_run(&t, op, offset);
    if (NT_SUCCESS(status)) {
        rcache_invalidate();
        netdisk.volume = volume;
        netdisk.disk_size = (uint64_t)get_le32(info) | (uint64_t)get_le32(info + 4) << 32;
        netdisk.disk_crc32 = get_le32(info + 12);
    }
    unlock();
    return status;
}

static int32_t nd_select(uint32_t volume)
{
    return nd_select_volume(volume, NLU2_OP_INFO, 0, netdisk.timeout_ms);
}

static int32_t nd_set_patches(uint32_t volume, uint32_t mask)
{
    uint32_t timeout = netdisk.game_timeout_ms > 30000 ? netdisk.game_timeout_ms : 30000;
    return nd_select_volume(volume, NLU2_OP_SET_PATCH, mask, timeout);
}

static int32_t nd_info(uint32_t volume, uint64_t *size_out)
{
    if (!lock()) {
        return ND_STATUS_INVALID_DEVICE_STATE;
    }
    uint8_t info[16];
    transfer_t t = {.volume = volume, .length = sizeof info, .linear = info, .timeout_ms = netdisk.timeout_ms};
    int32_t status = transfer_run(&t, NLU2_OP_INFO, 0);
    if (NT_SUCCESS(status) && size_out) {
        *size_out = (uint64_t)get_le32(info) | (uint64_t)get_le32(info + 4) << 32;
    }
    unlock();
    return status;
}

static void send_raw_udp(const uint8_t *dst_mac, uint32_t src_ip, uint32_t dst_ip, uint16_t src_port,
                         uint16_t dst_port, const uint8_t *payload, uint32_t payload_len)
{
    uint8_t f[14 + 20 + 8 + 600];
    eth_header(f, dst_mac, 0x0800);
    uint8_t *ip = f + 14;
    uint16_t total = (uint16_t)(20u + 8u + payload_len);
    ip[0] = 0x45;
    ip[1] = 0;
    ip[2] = (uint8_t)(total >> 8);
    ip[3] = (uint8_t)total;
    uint16_t id = (uint16_t)(++g_request_id);
    ip[4] = (uint8_t)(id >> 8);
    ip[5] = (uint8_t)id;
    ip[6] = 0x40;
    ip[7] = 0;
    ip[8] = 64;
    ip[9] = 17;
    ip[10] = 0;
    ip[11] = 0;
    memcpy(ip + 12, &src_ip, 4);
    memcpy(ip + 16, &dst_ip, 4);
    uint16_t sum = ip_checksum(ip, 20);
    ip[10] = (uint8_t)(sum >> 8);
    ip[11] = (uint8_t)sum;
    uint8_t *udp = ip + 20;
    *(uint16_t *)udp = be16(src_port);
    *(uint16_t *)(udp + 2) = be16(dst_port);
    *(uint16_t *)(udp + 4) = be16((uint16_t)(8u + payload_len));
    *(uint16_t *)(udp + 6) = 0;
    memcpy(udp + 8, payload, payload_len);
    tx_send_frame(f, 14u + total);
}

static void dhcp_send_msg(uint8_t msg_type, uint32_t xid, uint32_t req_ip, uint32_t srv_id)
{
    static const uint8_t bcast[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    uint8_t pkt[300];
    memset(pkt, 0, sizeof pkt);
    pkt[0] = 1; /* BOOTREQUEST */
    pkt[1] = 1; /* Ethernet */
    pkt[2] = 6; /* HLEN */
    pkt[4] = (uint8_t)(xid >> 24);
    pkt[5] = (uint8_t)(xid >> 16);
    pkt[6] = (uint8_t)(xid >> 8);
    pkt[7] = (uint8_t)xid;
    pkt[10] = 0x80; /* Broadcast flag */
    memcpy(pkt + 28, netdisk.client_mac, 6);
    pkt[236] = 99;
    pkt[237] = 130;
    pkt[238] = 83;
    pkt[239] = 99;
    uint32_t pos = 240;
    pkt[pos++] = 53;
    pkt[pos++] = 1;
    pkt[pos++] = msg_type;
    if (msg_type == 3 && req_ip) {
        pkt[pos++] = 50;
        pkt[pos++] = 4;
        memcpy(pkt + pos, &req_ip, 4);
        pos += 4;
        if (srv_id) {
            pkt[pos++] = 54;
            pkt[pos++] = 4;
            memcpy(pkt + pos, &srv_id, 4);
            pos += 4;
        }
    }
    pkt[pos++] = 55;
    pkt[pos++] = 2;
    pkt[pos++] = 1; /* Subnet mask */
    pkt[pos++] = 3; /* Router */
    pkt[pos++] = 255;
    send_raw_udp(bcast, 0u, 0xFFFFFFFFu, 68, 67, pkt, sizeof pkt);
}

static bool dhcp_poll_reply(uint32_t xid, uint8_t want_type, uint32_t timeout_ms, uint32_t *out_ip,
                            uint32_t *out_mask, uint32_t *out_gw, uint32_t *out_srv)
{
    ULONG start = KeTickCount;
    while (KeTickCount - start < timeout_ms) {
        for (int budget = 0; budget < RX_COUNT; budget++) {
            volatile descriptor_t *d = &g_rx_ring[g_rx_head];
            uint16_t flags = d->flags;
            if (flags & NV_RX_AVAIL) {
                break;
            }
            bool matched = false;
            if ((flags & NV_RX_DESCRIPTORVALID) && !(flags & NV_RX_ERROR_MASK)) {
                uint32_t length = d->length;
                if ((flags & NV_RX_SUBTRACT1) && length) {
                    length--;
                }
                const uint8_t *f = g_rx_buffers[g_rx_head];
                if (length >= 14u + 20u + 8u + 244u && f[12] == 0x08 && f[13] == 0x00) {
                    const uint8_t *ip = f + 14;
                    uint32_t ihl = (ip[0] & 0x0Fu) * 4u;
                    if ((ip[0] >> 4) == 4 && ip[9] == 17 && ihl >= 20u && 14u + ihl + 8u + 244u <= length) {
                        const uint8_t *udp = ip + ihl;
                        if (be16(*(const uint16_t *)udp) == 67 && be16(*(const uint16_t *)(udp + 2)) == 68) {
                            const uint8_t *b = udp + 8;
                            uint32_t blen = length - (14u + ihl + 8u);
                            uint32_t rxid = ((uint32_t)b[4] << 24) | ((uint32_t)b[5] << 16) |
                                            ((uint32_t)b[6] << 8) | b[7];
                            if (b[0] == 2 && rxid == xid && b[236] == 99 && b[237] == 130 &&
                                b[238] == 83 && b[239] == 99) {
                                uint8_t mtype = 0;
                                uint32_t mask = 0x00FFFFFFu, gw = 0, srv = 0;
                                uint32_t p = 240;
                                while (p < blen) {
                                    uint8_t opt = b[p++];
                                    if (opt == 0) {
                                        continue;
                                    }
                                    if (opt == 255) {
                                        break;
                                    }
                                    if (p >= blen) {
                                        break;
                                    }
                                    uint8_t olen = b[p++];
                                    if (p + olen > blen) {
                                        break;
                                    }
                                    if (opt == 53 && olen >= 1) {
                                        mtype = b[p];
                                    } else if (opt == 1 && olen >= 4) {
                                        memcpy(&mask, b + p, 4);
                                    } else if (opt == 3 && olen >= 4) {
                                        memcpy(&gw, b + p, 4);
                                    } else if (opt == 54 && olen >= 4) {
                                        memcpy(&srv, b + p, 4);
                                    }
                                    p += olen;
                                }
                                if (mtype == want_type) {
                                    uint32_t yi = 0;
                                    memcpy(&yi, b + 16, 4);
                                    if (yi != 0) {
                                        *out_ip = yi;
                                        *out_mask = mask;
                                        *out_gw = gw;
                                        *out_srv = srv;
                                        matched = true;
                                    }
                                }
                            }
                        }
                    }
                }
            }
            rx_give(g_rx_head);
            g_rx_head = (g_rx_head + 1) % RX_COUNT;
            REG(NvRegTxRxControl) = NVREG_TXRXCTL_GET;
            if (matched) {
                return true;
            }
        }
    }
    return false;
}

static bool discover_server_lan(uint32_t *out_server, uint16_t *out_port)
{
    static const uint8_t bcast[6] = {0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    uint8_t req[NLU2_REQUEST_SIZE];
    uint32_t probe_id = ++g_request_id;
    put_le32(req, NLU2_MAGIC);
    put_le32(req + 4, NLU2_OP_DISCOVER);
    put_le32(req + 8, probe_id);
    put_le32(req + 12, 0);
    put_le32(req + 16, 0);
    put_le32(req + 20, 0);
    put_le32(req + 24, 0);
    uint16_t port = netdisk.server_port ? netdisk.server_port : 37100;
    for (int attempt = 0; attempt < 6; attempt++) {
        send_raw_udp(bcast, netdisk.client_ip, 0xFFFFFFFFu, netdisk.client_port, port, req, sizeof req);
        ULONG start = KeTickCount;
        while (KeTickCount - start < 250) {
            for (int budget = 0; budget < RX_COUNT; budget++) {
                volatile descriptor_t *d = &g_rx_ring[g_rx_head];
                uint16_t flags = d->flags;
                if (flags & NV_RX_AVAIL) {
                    break;
                }
                bool found = false;
                if ((flags & NV_RX_DESCRIPTORVALID) && !(flags & NV_RX_ERROR_MASK)) {
                    uint32_t length = d->length;
                    if ((flags & NV_RX_SUBTRACT1) && length) {
                        length--;
                    }
                    const uint8_t *f = g_rx_buffers[g_rx_head];
                    if (length >= 14u + 20u + 8u + 20u && f[12] == 0x08 && f[13] == 0x00) {
                        const uint8_t *ip = f + 14;
                        uint32_t ihl = (ip[0] & 0x0Fu) * 4u;
                        if ((ip[0] >> 4) == 4 && ip[9] == 17 && ihl >= 20u && 14u + ihl + 8u + 20u <= length) {
                            const uint8_t *udp = ip + ihl;
                            uint16_t sport = be16(*(const uint16_t *)udp);
                            uint16_t dport = be16(*(const uint16_t *)(udp + 2));
                            const uint8_t *m = udp + 8;
                            if (dport == netdisk.client_port && get_le32(m) == NLU2_MAGIC &&
                                get_le32(m + 4) == probe_id && get_le32(m + 8) == 0) {
                                uint32_t src_ip = 0;
                                memcpy(&src_ip, ip + 12, 4);
                                *out_server = src_ip;
                                *out_port = sport;
                                memcpy(netdisk.server_mac, f + 6, 6);
                                g_server_mac_known = true;
                                found = true;
                            }
                        }
                    } else if (length >= 14u + 28u && f[12] == 0x08 && f[13] == 0x06) {
                        handle_arp(f + 14);
                    }
                }
                rx_give(g_rx_head);
                g_rx_head = (g_rx_head + 1) % RX_COUNT;
                REG(NvRegTxRxControl) = NVREG_TXRXCTL_GET;
                if (found) {
                    return true;
                }
            }
        }
    }
    return false;
}

static int32_t nd_discover(uint32_t flags, uint32_t *out_ip, uint32_t *out_mask, uint32_t *out_gw,
                           uint32_t *out_server, uint16_t *out_port)
{
    if (!g_device) {
        NTSTATUS s = create_device();
        if (!NT_SUCCESS(s)) {
            return s;
        }
    }
    if (!lock()) {
        return ND_STATUS_INVALID_DEVICE_STATE;
    }
    g_phy_allowed = true;
    bool ok = nic_init();
    g_phy_allowed = false;
    if (!ok) {
        unlock();
        return ND_STATUS_DEVICE_NOT_CONNECTED;
    }
    if (flags & NETDISK_DISC_DHCP) {
        uint32_t xid = 0x584E4400u ^ KeTickCount ^ ((uint32_t)netdisk.client_mac[4] << 8) ^ netdisk.client_mac[5];
        bool got_lease = false;
        for (int attempt = 0; attempt < 3 && !got_lease; attempt++) {
            uint32_t offer_ip = 0, offer_mask = 0, offer_gw = 0, offer_srv = 0;
            dhcp_send_msg(1, xid, 0, 0);
            if (dhcp_poll_reply(xid, 2, 700, &offer_ip, &offer_mask, &offer_gw, &offer_srv)) {
                uint32_t ack_ip = 0, ack_mask = 0, ack_gw = 0, ack_srv = 0;
                dhcp_send_msg(3, xid, offer_ip, offer_srv);
                if (dhcp_poll_reply(xid, 5, 700, &ack_ip, &ack_mask, &ack_gw, &ack_srv)) {
                    netdisk.client_ip = ack_ip;
                    netdisk.netmask = ack_mask ? ack_mask : 0x00FFFFFFu;
                    netdisk.gateway = ack_gw;
                    g_server_mac_known = false;
                    if (out_ip) *out_ip = netdisk.client_ip;
                    if (out_mask) *out_mask = netdisk.netmask;
                    if (out_gw) *out_gw = netdisk.gateway;
                    got_lease = true;
                }
            }
        }
        if (!got_lease) {
            unlock();
            return ND_STATUS_IO_TIMEOUT;
        }
    }
    if (flags & NETDISK_DISC_SERVER) {
        uint32_t srv_ip = 0;
        uint16_t srv_port = netdisk.server_port ? netdisk.server_port : 37100;
        if (!discover_server_lan(&srv_ip, &srv_port)) {
            unlock();
            return ND_STATUS_IO_TIMEOUT;
        }
        netdisk.server_ip = srv_ip;
        netdisk.server_port = srv_port;
        if (out_server) *out_server = srv_ip;
        if (out_port) *out_port = srv_port;
    }
    unlock();
    return STATUS_SUCCESS;
}

static void nd_quiesce(void)
{
    if (!lock()) {
        return;
    }
    release_nic();
    unlock();
}
