#ifndef NETDISK_H
#define NETDISK_H

#include <stdint.h>

#define NETDISK_MAGIC 0x4B53444Eu
#define NETDISK_ABI 7
#define NETDISK_DEVICE_NAME "\\Device\\NetDisk0"

#define NLU2_MAGIC 0x32554C4Eu
#define NLU2_OP_INFO 1u
#define NLU2_OP_READ 2u
#define NLU2_OP_LOG 3u
#define NLU2_OP_SET_PATCH 4u
#define NLU2_OP_DISCOVER 5u
#define NETDISK_DISC_DHCP 1u
#define NETDISK_DISC_SERVER 2u
#define NLU2_MAX_READ 32768u
#define NLU2_CHUNK 1024u
#define NLU2_REQUEST_SIZE 28u
#define NETDISK_CATALOG_VOLUME 0xFFFFFFFFu
#define NETDISK_COVER_VOLUME 0x80000000u
#define NETDISK_CHEATS_VOLUME 0x40000000u
#define NETDISK_MAX_CHEAT_OPS 64u
_Static_assert(NLU2_MAX_READ / NLU2_CHUNK <= 64, "one bitmap word");

enum {
    NETDISK_CHEAT_WRITE8 = 1,
    NETDISK_CHEAT_WRITE16 = 2,
    NETDISK_CHEAT_WRITE32 = 3,
    NETDISK_CHEAT_IF_EQ32 = 4,
    NETDISK_CHEAT_IF_NE32 = 5,
    NETDISK_CHEAT_IF_LT32 = 6,
    NETDISK_CHEAT_IF_GT32 = 7,
    NETDISK_CHEAT_PTR_LOAD = 8,
    NETDISK_CHEAT_PTR_WRITE8 = 9,
    NETDISK_CHEAT_PTR_WRITE16 = 10,
    NETDISK_CHEAT_PTR_WRITE32 = 11,
};

typedef struct __attribute__((packed)) {
    uint8_t op;
    uint8_t pad[3];
    uint32_t addr;
    uint32_t value;
    uint32_t extra;
} netdisk_cheat_op_t;
_Static_assert(sizeof(netdisk_cheat_op_t) == 16, "cheat op ABI");

typedef struct {
    uint32_t boots;
    uint32_t nic_inits;
    uint32_t reads;
    uint64_t read_bytes;
    uint32_t requests;
    uint32_t resends;
    uint32_t failed_reads;
    uint32_t rx_frames;
    uint32_t rx_dropped;
    uint32_t arp_replies;
    uint32_t irql_rejects;
    int32_t last_status;
    uint32_t queries;
    uint32_t last_query_class;
    uint32_t last_query_length;
    uint32_t last_irp_flags;
    uint32_t last_stack[9];
    uint32_t cache_hits;
    uint32_t vnic_traps;
    uint32_t vnic_tx_pkts;
    uint32_t vnic_rx_pkts;
    uint32_t vnic_rx_drops;
} netdisk_stats_t;

typedef struct {
    uint32_t magic;
    uint32_t abi;
    uint32_t image_base;
    uint32_t image_size;
    uint32_t next_boot_target;
    uint32_t build_id;

    uint32_t client_ip;
    uint32_t netmask;
    uint32_t gateway;
    uint32_t server_ip;
    uint16_t server_port;
    uint16_t client_port;
    uint32_t timeout_ms;
    uint32_t game_timeout_ms;
    uint32_t device_on_every_boot;
    uint32_t vnic_disabled;

    uint32_t volume;
    uint64_t disk_size;
    uint32_t disk_crc32;

    int32_t (*install)(void);
    void (*boot_stub)(void);
    int32_t (*read)(uint64_t offset, void *buffer, uint32_t length);
    int32_t (*uninstall)(void);
    int32_t (*fetch)(uint32_t volume, uint64_t offset, void *buffer, uint32_t length);
    int32_t (*select)(uint32_t volume);
    int32_t (*set_patches)(uint32_t volume, uint32_t mask);
    int32_t (*info)(uint32_t volume, uint64_t *size_out);
    int32_t (*discover)(uint32_t flags, uint32_t *out_ip, uint32_t *out_mask, uint32_t *out_gw, uint32_t *out_server,
                        uint16_t *out_port);
    void (*quiesce)(void);
    void (*log)(const char *text, uint32_t value);

    uint8_t client_mac[6];
    uint8_t server_mac[6];
    uint32_t cheat_count;
    netdisk_cheat_op_t cheats[NETDISK_MAX_CHEAT_OPS];
    netdisk_stats_t stats;
} netdisk_t;

#define NETDISK_NEXT_TARGET_OFFSET 16
_Static_assert(__builtin_offsetof(netdisk_t, next_boot_target) == NETDISK_NEXT_TARGET_OFFSET, "boot stub ABI");

#endif
