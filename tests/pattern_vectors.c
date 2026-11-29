#include <stdio.h>
#include "../xbox/netprobe/nlr1.h"

int main(void)
{
    uint8_t s[NLR1_SECTOR];
    uint32_t sectors[] = {0, 1, 2, 4095, 0x12345678u};
    for (size_t i = 0; i < sizeof sectors / sizeof *sectors; i++) {
        nlr1_pattern_sector(sectors[i], s);
        printf("%u %02x%02x%02x%02x %08x\n", sectors[i], s[0], s[1], s[2], s[3], nlr1_crc32(0, s, sizeof s));
    }
    return 0;
}
