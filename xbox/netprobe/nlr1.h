#ifndef NLR1_H
#define NLR1_H

#include <stddef.h>
#include <stdint.h>

#define NLR1_MAGIC 0x31524C4Eu
#define NLR1_OP_INFO 1u
#define NLR1_OP_READ 2u
#define NLR1_OP_LOG 3u
#define NLR1_OK 0
#define NLR1_BAD_REQUEST 1
#define NLR1_OUT_OF_RANGE 2
#define NLR1_IO_ERROR 3
#define NLR1_MAX_READ 65536u
#define NLR1_MAX_LOG 4096u
#define NLR1_SECTOR 2048u
#define NLR1_KIND_PATTERN 0u

static inline uint32_t xorshift(uint32_t *state)
{
    uint32_t x = *state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return *state = x;
}

static inline void nlr1_pattern_sector(uint32_t sector, uint8_t out[NLR1_SECTOR])
{
    uint32_t x = sector * 0x9E3779B1u + 0x6D2B79F5u;
    if (x == 0) {
        x = 1;
    }
    for (size_t i = 0; i < NLR1_SECTOR; i += 4) {
        uint32_t w = xorshift(&x);
        out[i] = (uint8_t)w;
        out[i + 1] = (uint8_t)(w >> 8);
        out[i + 2] = (uint8_t)(w >> 16);
        out[i + 3] = (uint8_t)(w >> 24);
    }
}

static inline size_t nlr1_pattern_mismatch(uint64_t offset, const uint8_t *data, size_t length)
{
    uint8_t sector[NLR1_SECTOR];
    uint32_t current = UINT32_MAX;
    for (size_t i = 0; i < length; i++) {
        uint64_t at = offset + i;
        uint32_t s = (uint32_t)(at / NLR1_SECTOR);
        if (s != current) {
            nlr1_pattern_sector(s, sector);
            current = s;
        }
        if (data[i] != sector[at % NLR1_SECTOR]) {
            return i;
        }
    }
    return length;
}

static inline uint32_t nlr1_crc32(uint32_t crc, const uint8_t *data, size_t length)
{
    crc = ~crc;
    for (size_t i = 0; i < length; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) {
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
        }
    }
    return ~crc;
}

static inline void nlr1_put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static inline uint32_t nlr1_get32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static inline void nlr1_request(uint8_t out[24], uint32_t op, uint32_t id, uint32_t length, uint64_t offset)
{
    nlr1_put32(out, NLR1_MAGIC);
    nlr1_put32(out + 4, op);
    nlr1_put32(out + 8, id);
    nlr1_put32(out + 12, length);
    nlr1_put32(out + 16, (uint32_t)offset);
    nlr1_put32(out + 20, (uint32_t)(offset >> 32));
}

#endif
